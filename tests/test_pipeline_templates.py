"""模板检查及 AI 文档导出。只生成命令计划，不运行影像程序。"""
import json
from pathlib import Path
from unittest.mock import patch

from planetary_workbench import asp_library, custom_library, pipeline_templates, pipelines
from planetary_workbench.domain import ValidationError
from test_command_jobs import CommandFixture


class TemplateTests(CommandFixture):
    def setUp(self):
        super().setUp()
        self.prefix = self.root / "tools"
        self.bin = self.prefix / "bin"
        (self.bin / "xml").mkdir(parents=True)
        self.data = self.root / "isisdata"
        self.data.mkdir()
        self.env = {"selected_prefix": str(self.prefix),
                    "auxiliary": [{"name": "ISISDATA", "path": str(self.data)}]}
        for mock in (patch.object(self.service, "environment", return_value=self.env),
                     patch.object(self.jobs, "disabled_reason", return_value=""),
                     patch.object(self.jobs, "_launch", side_effect=AssertionError("禁止执行"))):
            mock.start()
            self.addCleanup(mock.stop)

    def call(self, name, **body):
        return pipelines.dispatch(self.service, self.tid, [name], "POST", lambda: body)

    def binary(self, name):
        path = self.bin / name
        path.write_text("#!/bin/false\n")
        path.chmod(0o755)

    def isis(self, name, extra="", filename=False):
        self.binary(name)
        source = "filename" if filename else "cube"
        (self.bin / "xml" / (name + ".xml")).write_text(
            f'<application name="{name}"><groups><group name="Input">'
            f'<parameter name="FROM"><type>{source}</type><fileMode>input</fileMode></parameter>'
            '<parameter name="TO"><type>cube</type><fileMode>output</fileMode></parameter>'
            + extra + '</group></groups></application>')

    def inputs(self, *names):
        result = []
        for name in names:
            file = self.root / name
            file.write_bytes(b"IsisCube synthetic")
            catalog = self.service.catalog
            catalog.import_path(self.tid, str(file))
            result.append(next(r["id"] for r in catalog.references(self.tid) if r["path"] == str(file)))
        return result

    def templates(self):
        values = self.call("builtins")["items"]
        self.assertEqual(len(set(t["id"] for t in values)), len(values))
        return {t["id"]: t for t in values}

    def test_unavailable_still_editable_and_independent(self):
        templates = self.templates()
        self.assertTrue(all(not t["runnable"] and t["issues"] for t in templates.values()))
        templates["nac-edr"]["recipe"]["steps"][0]["params"]["TO"] = "other.cub"
        nac = self.templates()["nac-edr"]["recipe"]
        example = pipeline_templates._DOCS / "nac-edr.pwf.json"
        self.assertEqual(nac, json.loads(example.read_text()))
        self.assertEqual(pipelines.templates(self.service.store), [])

    def test_sensor_templates_check_data_and_compile_each(self):
        self.isis("lronac2isis", filename=True)
        self.isis("lronaccal", '<parameter name="RADIOMETRICTYPE"><type>string</type></parameter>')
        self.isis("lronacecho")
        self.isis("shadowcam2isis")
        self.isis("shadowcamcal", '<parameter name="RADIANCECORRECTION"><type>boolean</type></parameter>')
        templates = self.templates()
        self.assertIn("闰秒核", templates["nac-edr"]["issues"][0])
        for path in ("base/kernels/lsk/kernels.0001.db", "base/kernels/lsk/naif0012.tls",
                     "lro/calibration/NAC_RadiometricResponsivity.0001.pvl",
                     *("kplo/calibration/" + name for name in pipeline_templates.CAL_FILES)):
            file = self.data / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text("test")
        templates = self.templates()
        for key, suffix, steps in (("nac-edr", "IMG", 3), ("shadowcam-edr", "cub", 2)):
            template = templates[key]
            self.assertTrue(template["runnable"], template["issues"])
            ids = self.inputs("A." + suffix, "B." + suffix)
            calls = pipelines.Flow(self.service, self.tid, template["recipe"]).compile(ids)["steps"]
            self.assertEqual(len(calls), steps * 2)
            for i in (0, steps):
                last = calls[i + steps - 1]
                self.assertEqual(last["outputs"], ["calibrated.cub"])
                self.assertEqual(last["sources"][0]["from_step"], i + steps - 2)

    def test_asp_templates_preserve_input_order_and_outputs(self):
        for name in ("stereo", "point2dem", "mapproject_single", "ipfind", "ipmatch", "hillshade"):
            for binary in asp_library.binaries(name):
                self.binary(binary)
        templates = self.templates()
        left, right, dem = self.inputs("left.cub", "right.cub", "dem.tif")
        for key, ids in (("stereo", [left, right]), ("ortho", [right, dem]), ("features", [left, right]),
                         ("sphere", [left]), ("hillshade", [dem])):
            template = templates[key]
            self.assertTrue(template["runnable"], template["issues"])
            steps = pipelines.Flow(self.service, self.tid, template["recipe"]).compile(ids)["steps"]
            self.assertEqual([s["id"] for s in steps[0]["sources"]], ids)
            if key == "stereo":
                self.assertEqual(steps[1]["sources"][0]["output"], "pair-PC.tif")
                self.assertIn("terrain-DEM.tif", steps[1]["outputs"])
            if key == "ortho":
                self.assertIn("input-002.tif", steps[0]["argv"])
        self.jobs.disabled_reason.return_value = "环境检查未通过"
        self.assertFalse(self.templates()["stereo"]["runnable"])

    def test_diagnose_shows_multiple_independent_and_dependent_issues(self):
        self.isis("crop")
        self.isis("lronaccal")
        step = pipeline_templates._step
        each = dict(FROM={"kind": "each"})
        recipe = dict(title="依赖检查", steps=[
            step("jigsaw", {}),
            step("custom_missing", {}),
            step("lronaccal", each, TO="a.cub"),
            step("crop", each, BAD="2", TO="b.cub"),
            step("crop", dict(FROM={"kind": "step", "step": 2, "output": "wrong.cub"}), TO="c.cub"),
            step("crop", each, TO="ok.cub"),
            step("lronac2isis", {}),
        ])
        result = self.call("diagnose", recipe=recipe)
        self.assertEqual(result["issues"], [])
        items = result["items"]
        self.assertEqual([i["panel"] for i in items],
                         ["control", "custom", "aux", "fields", "fields", "", "setup"])
        self.assertEqual([i["index"] for i in items], list(range(len(items))))
        self.assertIn("wrong.cub", items[4]["issues"][0])
        self.assertIn("上游", items[4]["issues"][1])
        self.assertEqual(items[5]["issues"], [])
        self.assertEqual(pipelines.templates(self.service.store), [])

    def test_diagnose_malformed_step_does_not_hide_other_failures(self):
        self.isis("crop")
        self.jobs.disabled_reason.return_value = "环境检查未通过"
        step = pipeline_templates._step("crop", dict(FROM={"kind": "step", "step": 2, "output": "a.cub"}))
        result = self.call("diagnose", recipe={"steps": [None, step]})
        self.assertIn("环境检查未通过", result["issues"])
        self.assertTrue(any("名称" in issue for issue in result["issues"]))
        self.assertIn("格式", result["items"][0]["issues"][0])
        self.assertIn("之前", result["items"][1]["issues"][0])
        for recipe in ({}, {"steps": []}, {"steps": [step] * (pipelines.MAX_STEPS + 1)}):
            with self.assertRaises(ValidationError):
                self.call("diagnose", recipe=recipe)

    def test_export_guide_and_never_replace(self):
        path = self.root / "使用指南.md"
        result = self.call("export-guide", path=str(path))
        self.assertEqual(result["path"], str(path))
        self.assertEqual(path.read_bytes(), (pipeline_templates._DOCS / "AI_GUIDE.md").read_bytes())
        path.write_text("existing")
        for bad in (str(path), "relative.md", str(path.with_suffix(".json"))):
            with self.assertRaises(ValidationError):
                self.call("export-guide", path=bad)
        self.assertEqual(path.read_text(), "existing")

    def test_kit_examples_are_importable_and_match_guide(self):
        import zipfile
        from planetary_workbench import pipeline_files
        import re
        dest = self.root / "kit.zip"
        self.call("export-kit", path=str(dest))
        with zipfile.ZipFile(dest) as z:
            guide = z.read("AI_GUIDE.md").decode()
            examples = [json.loads(block) for block in re.findall(r"```json\n(.*?)\n```", guide, re.S)]
            self.assertIn(json.loads(z.read("examples/window.pwf.json")), examples)
            self.assertNotIn(str(self.root), z.read("commands.json").decode())
            for name in z.namelist():
                if name.endswith(".pwf.json"):
                    self.assertTrue(pipeline_files._recipe(json.loads(z.read(name)), name))
        with self.assertRaises(ValidationError):
            self.call("export-kit", path=str(dest))

    def test_gdal_pair_uses_local_inputs_only(self):
        for name in ("gdal_translate","gdalwarp"):
            self.binary(name)
        file = self.root / "sample.tif"
        file.write_bytes(b"II*\x00")
        self.service.catalog.import_path(self.tid, str(file))
        ids = [r["id"] for r in self.service.catalog.references(self.tid)]
        first = dict(name="gdal_translate", bindings={"INPUT":{"kind":"each"}},
                     params=dict(OUTPUT="part.tif", COMPRESS="LZW", WINDOW="0 2 10 15", NODATA="-99"))
        second = dict(name="gdalwarp", bindings={"INPUT":{"kind":"step","step":0,"output":"part.tif"}},
                      params=dict(OUTPUT="out.tif", RESOLUTION="1 2", ALIGNED="true",
                                  SRS="+proj=stere +lat_0=-90 +R=1737400 +units=m"))
        recipe = dict(title="分景转换", steps=[first, second])
        preview = self.call("preview",recipe=recipe,ids=ids)
        a,b = [r["argvs"][0] for r in preview["steps"]]
        self.assertEqual(a[a.index("-srcwin")+1:a.index("-srcwin")+5],["0","2","10","15"])
        self.assertIn("COMPRESS=LZW",a)
        self.assertIn("-tap",b)
        self.assertEqual(b[-2:],["input-001.tif","out.tif"])
        for changes in [dict(EXTENT="3 1 2 5"),dict(SRS="EPSG:4326"),dict(OUTPUT="../export.tif"),
                        dict(RESOLUTION="0 0"),dict(RESOLUTION=""),dict(TYPE="Byte --config"),
                        dict(RESAMPLING="invalid"),dict(EXTRA="-overwrite")]:
            bad=dict(recipe,steps=[first,dict(second,params=second["params"]|changes)])
            with self.subTest(changes=changes), self.assertRaises(ValidationError):
                self.call("preview",recipe=bad,ids=ids)

    def test_catalog_contains_command_contracts_no_private_values(self):
        self.isis("crop")
        self.isis("jigsaw")
        self.binary("private")
        custom_library.save(self.service.store, {"replace": False, "spec": {
            "id": "screen", "program": str(self.bin / "private"), "title": "private information",
            "parameters": [{"type": "input", "name": "FILES", "multiple": True},
                           {"type": "string", "name": "SECRET", "preset": "secret_value"}]}})
        path = self.root / "commands.json"
        exported = self.call("export-catalog", path=str(path))
        raw = path.read_text()
        for private in (str(self.root), "private information", "secret_value", self.tid, "argv_prefix"):
            self.assertNotIn(private, raw)
        items = {r["name"]: r for r in json.loads(raw)["commands"]}
        self.assertEqual(len(items), exported["count"])
        self.assertFalse(items["jigsaw"]["runnable"])
        self.assertTrue(items["crop"]["runnable"])
        self.assertTrue(items["custom_screen"]["parameters"][0]["multiple"])
        self.assertFalse(items["gdal_mosaic"]["runnable"])
        self.assertEqual(items["gdal_mosaic"]["parameters"][0]["name"], "blend")
