"""离线检查流程包，所有附件均为临时文本，禁止执行包内代码。"""
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from planetary_workbench import pipeline_audit, pipeline_files, pipelines
from planetary_workbench.domain import ValidationError


class CommandAudit(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        self.path = base / "流程包.zip"
        self.service = SimpleNamespace(environment=lambda: {"selected_prefix": str(base)})
        (base / "bin/xml").mkdir(parents=True)
        for name in ("crop", "gdal_translate", "gdalwarp", "point2dem"):
            tool = base / "bin" / name
            tool.touch(mode=0o700)
        (base / "bin/xml/crop.xml").write_text("""<application name="crop"><groups><group name="Input">
            <parameter name="FROM"><type>cube</type><fileMode>input</fileMode></parameter>
            <parameter name="TO"><type>cube</type><fileMode>output</fileMode></parameter>
            <parameter name="LINE"><type>integer</type><default><item>1</item></default></parameter>
            </group></groups></application>""")

    def package(self, steps, scripts=None):
        rows = [dict({"id": f"S{i}", "params": {}, "inputs": {}, "outputs": {}}, **s)
                for i, s in enumerate(steps)]
        draft = dict(format="pwf-draft", version=1, title="离线", steps=rows,
                     inputs=[], issues=[], fragments=[], targets=[])
        with zipfile.ZipFile(self.path, "w") as z:
            z.writestr("workflow.draft.json", json.dumps(draft))
            for key, text in (scripts or {}).items():
                z.writestr("scripts/" + key, text)
        return pipeline_files._read(str(self.path))[0]

    def inspect(self, *args):
        pack = self.package(*args)
        original = self.path.read_bytes()
        with patch("subprocess.Popen", side_effect=AssertionError("严禁运行命令")):
            result = pipelines.dispatch(self.service, "task", ["audit"], "POST", lambda: {"source": pack["source"]})
        self.assertEqual(original, self.path.read_bytes())
        json.dumps(result, ensure_ascii=False).encode("utf-8")
        return result

    def test_draft_nested_argv_and_native_fields_without_inventing_links(self):
        result = self.inspect([
            dict(argv=["python3", "a.py"], params={"internal": {"crop_argv": [
                "$ISISROOT/bin/crop", "from={id}.cub", "to=subset.cub+Tile", "line=8", "bogus=900"]}}),
            dict(argv=["point2dem", "a-PC.tif", "-o", "terrain", "--tr", "4", "--errorimage",
                       "--datum=D_MOON", "--not-a-real-option"]),
            dict(argv=["gdalwarp", "-of", "GTiff", "-tr", "2", "2", "-tap", "-ot", "Float32",
                       "-co", "TILED=YES", "-co", "COMPRESS=DEFLATE", "-dstnodata", "-999",
                       "/not/read/terrain.tif", "new.tif"]),
            dict(argv=["gdal_translate", "-srcwin", "0", "0", "4", "6", "a.tif", "b.tif"]),
        ])
        crop, dem, warp, translate = result["items"]
        self.assertFalse(result["truncated"])
        self.assertEqual(crop["candidate"], dict(name="crop", params={"TO": "subset.cub+Tile", "LINE": "8"},
                                                 bindings={}))
        self.assertTrue(crop["dynamic"])
        self.assertEqual(crop["source"], "params.internal.crop_argv")
        self.assertIn("BOGUS", str(crop["issues"]))
        self.assertIn("FROM", str(crop["issues"]))
        self.assertEqual(dem["engine"], "ASP")
        self.assertEqual(dem["candidate"]["params"],
                         dict(OUTPUT="terrain", TR="4", ERRORIMAGE="true", DATUM="D_MOON"))
        self.assertIn("--not-a-real-option", str(dem["issues"]))
        self.assertEqual(warp["candidate"]["params"], dict(RESOLUTION="2 2", ALIGNED="true",
                         TYPE="Float32", TILED="true", COMPRESS="DEFLATE", NODATA="-999", OUTPUT="new.tif"))
        self.assertEqual(translate["candidate"]["params"], dict(WINDOW="0 0 4 6", OUTPUT="b.tif"))
        for item in result["items"]:
            self.assertEqual(item["candidate"]["bindings"], {})
            self.assertEqual(item["evidence"], "draft")

    def test_python_sources_no_execution_no_help_or_branch_promoted(self):
        script = """import subprocess as sp
from subprocess import check_call as launch
raise RuntimeError("该文件不得执行")
launch([C["isisroot"]+"/bin/crop", "from="+str(path), f"to={dest}.cub", "line=8"])
sp.run(["bundle_adjust", "--help"])
sp.Popen(args=["gdal_translate", "-ot", "Float32", "in.tif", "out.tif"])
sp.run(["crop", "line=3"], shell=True)
def other_branch():
    cmd("lronaccal", ["from="+str(src), "radiometrictype=IOF"], p)
def planned():
    args=[str(isis/"bin/crop"), "from="+str(src), "line=5"]
    sp.check_output(args)
sp.call("crop from=test.cub to=out.cub", shell=True)
print("mapproject /a /b /c")
"""
        result = self.inspect([dict(source="scripts/job.py", argv=["crop", "line=1"])], {"job.py": script})
        self.assertEqual(result["files_scanned"], 1)
        _, crop, help_call, gdal, shell, other, planned, command = result["items"]
        self.assertEqual((crop["evidence"], crop["step_id"], crop["line"]), ("source", "S0", 4))
        self.assertEqual(crop["candidate"]["params"], {"LINE": "8"})
        self.assertTrue(crop["dynamic"])
        self.assertEqual(help_call["evidence"], "help")
        self.assertIsNone(help_call["candidate"])
        self.assertEqual(gdal["candidate"]["params"]["TYPE"], "Float32")
        self.assertIsNone(shell["candidate"])
        self.assertEqual(other["step_id"], "")
        self.assertEqual(planned["candidate"]["params"]["LINE"], "5")
        self.assertTrue(planned["dynamic"])
        self.assertEqual(command["name"], "crop")
        self.assertIsNone(command["candidate"])

    def test_unsafe_values_unknown_tools_and_read_only_commands(self):
        result = self.inspect([
            dict(argv=["crop", "line=9", "line=10", "to=/tmp/unsafe.cub", "from=/a/b.cub"]),
            dict(argv=["jigsaw", "update=yes"]), dict(argv=["/tmp/external-tool", "--do-not-run"]),
            dict(argv=["gdalwarp", "-t_srs", "EPSG:4326", "in.tif", "out.tif"]),
        ])
        crop, jigsaw, warp = result["items"]
        self.assertEqual(crop["candidate"]["params"], {})
        self.assertIn("重复", str(crop["issues"]))
        self.assertIsNone(jigsaw["candidate"])
        self.assertNotIn("SRS", warp["candidate"]["params"])
        self.assertIn("月球", str(warp["issues"]))

    def test_changed_file_rejected_limits_and_partial_recovery(self):
        pack = self.package([dict(argv=["crop"])])
        self.path.write_bytes(self.path.read_bytes() + b"X")
        with self.assertRaisesRegex(ValidationError, "变化"):
            pipeline_audit.audit(self.service, "task", pack)
        result = self.inspect([{}], {"bad.py": "if(",
                                     "huge.py": "#" * (pipeline_audit._MAX_SCRIPT + 1),
                                     "good.py": "import subprocess; subprocess.run(['crop'])"})
        self.assertTrue(result["truncated"])
        self.assertEqual(len(result["warnings"]), 2)
        self.assertEqual(result["items"][0]["name"], "crop")
        with patch.object(pipeline_audit, "_MAX_ITEMS", 1):
            result = self.inspect([dict(params={"subcalls": [["crop"], ["point2dem"]]})])
        self.assertTrue(result["truncated"])
        self.assertEqual(len(result["items"]), 1)
