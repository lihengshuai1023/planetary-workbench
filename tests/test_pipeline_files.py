"""离线测试流程文件进出，使用临时目录和短文本，不启动命令或真实生产。"""

import hashlib
import json
from pathlib import Path
import re
import stat
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import warnings
import zipfile

from planetary_workbench import command_api
from planetary_workbench.domain import ValidationError
from planetary_workbench.service import WorkbenchService
from planetary_workbench.store import TaskStore
from test_command_jobs import XML

_GUIDE = Path(__file__).resolve().parent.parent / "docs" / "workflows"


class PipelineFiles(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "临时 交接"
        self.root.mkdir()
        store = TaskStore(self.root / "state")
        self.service = SimpleNamespace(store=store, commands=None)
        self.task = store.create_task({"name": "临时流程"})["id"]
        self.recipe = json.loads((_GUIDE / "nac-edr.pwf.json").read_text())
        examples = re.findall(r"```json\n(.*?)\n```", (_GUIDE / "AI_GUIDE.md").read_text(), re.S)
        self.draft = next(v for v in map(json.loads, examples) if v.get("format") == "pwf-draft")
        self.package = str(self.root / "第一份.pwf.zip")

    def api(self, op, **body):
        return command_api.dispatch(self.service, self.task, ["pipelines", op], "POST", lambda: body)

    def manual_zip(self, rows):
        with warnings.catch_warnings(), zipfile.ZipFile(self.package, "w", zipfile.ZIP_DEFLATED) as archive:
            warnings.filterwarnings("ignore", "Duplicate name")
            archive.writestr("workflow.pwf.json", json.dumps(self.recipe))
            for name, data in rows:
                archive.writestr(name, data)

    def test_json_and_missing_implementations_roundtrip_without_execution(self):
        self.recipe["steps"][1]["name"] = "custom_not_here"
        with patch("subprocess.Popen", side_effect=AssertionError("禁止执行")):
            for key, data in (("recipe", self.recipe), ("draft", self.draft)):
                dest = str(self.root / (key+".json"))
                result = self.api("write-file", path=dest, **{key: data})
                self.assertEqual(result["sha256"], hashlib.sha256(Path(dest).read_bytes()).hexdigest())
                info = self.api("read-file", path=dest)
                self.assertEqual(info[key], data)
                self.assertEqual(info["files"], [])
                self.assertFalse(info["verified"])
                with self.assertRaisesRegex(ValidationError, "已存在"):
                    self.api("write-file", path=dest, recipe=self.recipe)
                self.assertEqual(json.loads(Path(dest).read_text()), data)

    def test_output_directory_with_trailing_space_avoids_sibling(self):
        target = self.root / "导出 "
        neighbor = self.root / "导出"
        target.mkdir()
        neighbor.mkdir()
        output = target / "检查.pwf.json"
        self.api("write-file", path=str(output), recipe=self.recipe)
        self.assertEqual(self.api("read-file", path=str(output))["recipe"], self.recipe)
        self.assertEqual(list(neighbor.iterdir()), [])
        with self.assertRaises(ValidationError):
            self.api("read-file", path=str(output) + " ")

    def test_archive_preserves_independent_fragments_and_original_unmodified_attachments(self):
        tool = self.root / "mix.py"
        tool.write_text('raise AssertionError("do not execute")')
        spec = self.root / "mix.interface.json"
        spec.write_text('{"id":"mix", "entry":"scripts/mix.py"}')
        self.draft["steps"][0].update(source="scripts/mix.py", interface="commands/mix.interface.json")
        self.api("write-file", path=self.package, draft=self.draft,
                 fragments=[{"file": "fragments/01.pwf.json", "recipe": self.recipe}],
                 attachments=[{"path": str(tool), "file": "scripts/mix.py"},
                              {"path": str(spec), "file": "commands/mix.interface.json"}])
        old = self.api("read-file", path=self.package)
        self.assertTrue(old["verified"])
        self.assertEqual(old["warnings"], [])
        self.assertEqual(old["draft"], self.draft)
        self.assertEqual(old["fragments"][0]["recipe"], self.recipe)
        self.assertEqual(old["interfaces"][0]["data"]["id"], "mix")
        self.assertEqual(old["readme"], "README.md")
        self.assertEqual(len(old["manifest"]["files"]), len(old["files"]) - 1)
        self.draft["title"] = "修订版"
        dest = str(self.root/"修订版.zip")
        self.api("write-file", path=dest, source=old["source"], draft=self.draft)
        new = self.api("read-file", path=dest)
        self.assertTrue(new["verified"])
        self.assertEqual(new["draft"], self.draft)
        self.assertEqual(new["fragments"], old["fragments"])
        self.assertEqual(new["interfaces"], old["interfaces"])
        self.assertEqual(self.api("read-file", path=self.package), old)
        result = self.api("read-member", source=new["source"], file="scripts/mix.py")
        self.assertEqual(result["text"], tool.read_text())
        single = self.api("extract-member", source=new["source"], directory=str(self.root), file="scripts/mix.py")
        script = Path(single["path"])
        self.assertEqual(script.read_bytes(), tool.read_bytes())
        self.assertFalse(script.stat().st_mode & 0o111)
        self.assertFalse((Path(single["directory"])/"commands").exists())
        extracted = self.api("extract-member", source=new["source"], directory=str(self.root), file="")
        folder = Path(extracted["directory"])
        self.assertNotEqual(single["directory"], str(folder))
        self.assertEqual(sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file()),
                         sorted(i["path"] for i in new["files"]))
        for entry in new["files"]:
            content = (folder / entry["path"]).read_bytes()
            self.assertEqual(hashlib.sha256(content).hexdigest(), entry["sha256"])

    def test_edit_only_a_fragment_in_standard_package(self):
        file = "fragments/01.pwf.json"
        fragment = dict(self.recipe, title="局部步骤")
        self.api("write-file", path=self.package, recipe=self.recipe, fragments=[dict(file=file, recipe=fragment)])
        package = self.api("read-file", path=self.package)
        edits = [dict(file=file, recipe=dict(fragment, title="修改片段"))]
        dest = str(self.root / "调整片段.zip")
        self.api("write-file", path=dest, source=package["source"], fragments=edits)
        changed = self.api("read-file", path=dest)
        self.assertTrue(changed["verified"])
        self.assertEqual(changed["fragments"], edits)
        self.assertEqual(changed["recipe"], self.recipe)
        self.assertEqual(self.api("read-file", path=self.package), package)

    def test_changed_source_blocks_view_extraction_and_reexport(self):
        self.api("write-file", path=self.package, recipe=self.recipe)
        old = self.api("read-file", path=self.package)
        self.assertTrue(old["verified"])
        self.assertEqual(old["recipe"], self.recipe)
        with zipfile.ZipFile(self.package, "a") as pack:
            pack.writestr("scripts/new.py", "pass")
        self.assertFalse(self.api("read-file", path=self.package)["verified"])
        before = set(self.root.iterdir())
        for op, options in (("read-member", {"file": "README.md"}),
                            ("extract-member", {"file": "", "directory": str(self.root)}),
                            ("write-file", {"path": str(self.root/"copy.zip"), "recipe": self.recipe})):
            with self.assertRaisesRegex(ValidationError, "变化"):
                self.api(op, source=old["source"], **options)
        self.assertEqual(set(self.root.iterdir()), before)

    def test_package_fragment_to_actual_preview_and_export_no_launch(self):
        self.service = service = WorkbenchService(self.root / "temporary-store")
        self.task = service.store.create_task({"name": "小样核对"})["id"]
        tools = self.root / "tools"
        (tools / "bin/xml").mkdir(parents=True)
        (tools / "bin/xml/crop.xml").write_text(XML)
        binary = tools / "bin/crop"
        binary.write_text("#!/bin/false\n")
        binary.chmod(0o755)
        image = self.root / "input.cub"
        image.write_bytes(b"IsisCube synthetic")
        service.catalog.import_path(self.task, str(image))
        ids = [r["id"] for r in service.catalog.references(self.task)]
        part = dict(title="小样步骤", steps=[
            dict(name="crop", params={"TO":"a.cub", "SAMPLE":"2"}, bindings={"FROM":{"kind":"each"}}),
            dict(name="crop", params={"TO":"b.cub"}, bindings={"FROM":{"kind":"step","step":0,"output":"a.cub"}})])
        with (patch.object(service, "environment", return_value={"selected_prefix": str(tools)}),
              patch.object(service.commands, "disabled_reason", return_value=""),
              patch.object(service.commands, "_launch", side_effect=AssertionError("禁止启动")),
              patch("subprocess.Popen", side_effect=AssertionError("禁止执行"))):
            self.api("write-file", path=self.package, draft=self.draft,
                     fragments=[dict(file="fragments/01.pwf.json", recipe=part)])
            info = self.api("read-file", path=self.package)
            recipe = info["fragments"][0]["recipe"]
            preview = self.api("preview", recipe=recipe, ids=ids)
            self.assertEqual([r["outputs"] for r in preview["steps"]], [["a.cub"], ["b.cub"]])
            self.assertIn("a.cub", preview["steps"][1]["sources"][0]["source"])
            recipe["steps"][0]["params"]["SAMPLE"] = "3"
            exported = str(self.root / "new.zip")
            self.api("write-file", path=exported, draft=info["draft"], source=info["source"],
                     fragments=info["fragments"])
            revised = self.api("read-file", path=exported)
            self.assertEqual(revised["draft"], self.draft)
            second = self.api("preview", recipe=revised["fragments"][0]["recipe"], ids=ids)
            self.assertNotEqual(preview["token"], second["token"])
            self.assertEqual(self.api("read-file", path=self.package)["fragments"][0]["recipe"], part)
            self.assertEqual(service.commands.history(self.task), [])
            with self.assertRaises(ValidationError):
                self.api("preview", recipe=info["draft"], ids=ids)
            recipe["steps"][0]["name"] = "custom_arbitrary"
            with self.assertRaises(ValidationError):
                self.api("preview", recipe=recipe, ids=ids)

    def test_manifest_incomplete_or_inconsistent(self):
        self.manual_zip([])
        info = self.api("read-file", path=self.package)
        self.assertFalse(info["verified"])
        self.assertTrue(info["warnings"])
        row = dict(path="workflow.pwf.json", bytes=None, sha256=None)
        for corrupt in (None, {"sha256":"a"*64}, {"bytes": 1}, {"path": "unknown.py"}):
            self.manual_zip([("manifest.json", json.dumps({"files":[{**row, **(corrupt or {})}]}))])
            if corrupt:
                with self.assertRaises(ValidationError):
                    self.api("read-file", path=self.package)
            else:
                self.assertFalse(self.api("read-file", path=self.package)["verified"])

    def test_reject_links_ambiguous_paths_and_large_members(self):
        symlink = zipfile.ZipInfo("scripts/script.py")
        symlink.create_system = 3
        symlink.external_attr = (stat.S_IFLNK | 0o777) << 16
        bad = [("scripts/../other", "x"), ("/etc/item", "x"), ("scripts//other","x"),
               ("scripts\\file","x"), ("C:/foo", "x"), ("scripts/./foo", "x"), ("workflow.pwf.json","{}"),
               ("WORKFLOW.PWF.JSON","{}"), ("workflow.pwf.json/child","x"), (symlink, "/tmp/custom")]
        for item in bad:
            with self.subTest(item=item[0]), self.assertRaises(ValidationError):
                self.manual_zip([item])
                self.api("read-file", path=self.package)
        with patch("planetary_workbench.pipeline_archive.MAX_MEMBER", 2048):
            self.manual_zip([("large.txt", "a"*2049)])
            with self.assertRaisesRegex(ValidationError, "8 MiB"):
                self.api("read-file", path=self.package)

    def test_reject_bad_json_upload_and_invalid_links(self):
        dest = self.root / "bad.json"
        for text in ('{"title":"a","title":"b"}', '{"n":NaN}', '{"n":1e9999}', r'{"n":"\ud800"}', 'null'):
            dest.write_text(text)
            with self.assertRaises(ValidationError):
                self.api("read-file", path=str(dest))
        dest.unlink()
        for value in (True, "0", -1, 1):
            self.recipe["steps"][1]["bindings"]["FROM"]["step"] = value
            with self.assertRaisesRegex(ValidationError, "前面步骤"):
                self.api("write-file", path=str(dest), recipe=self.recipe)
            self.assertFalse(dest.exists())
        self.draft["steps"][1]["id"] = self.draft["steps"][0]["id"]
        with self.assertRaisesRegex(ValidationError, "编号缺失或重复"):
            self.api("write-file", path=str(dest), draft=self.draft)

    def test_existing_link_and_mislabelled_file_are_never_opened(self):
        orig = self.root / "original.py"
        orig.write_text("pass")
        alias = self.root / "alias.py"
        alias.symlink_to(orig)
        for file, name in ((alias, "scripts/tool.py"), (orig, "scripts/tool.txt"), (orig, "../tool.py")):
            with self.assertRaises(ValidationError):
                self.api("write-file", path=self.package, recipe=self.recipe, attachments=[dict(path=str(file),file=name)])
        self.assertFalse(Path(self.package).exists())
        linked = self.root / "redirect"
        linked.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(ValidationError):
            self.api("write-file", path=str(linked/"bad.json"), recipe=self.recipe)
        self.assertFalse((self.root/"bad.json").exists())
        self.api("write-file", path=self.package, recipe=self.recipe)
        old = self.api("read-file", path=self.package)
        for folder in (linked, self.root / "missing"):
            with self.assertRaises(ValidationError):
                self.api("extract-member", source=old["source"], file="", directory=str(folder))
        self.assertFalse((self.root / "missing").exists())
        self.assertFalse(list(self.root.glob("pwf-*")))
        self.assertEqual(orig.read_text(), "pass")
