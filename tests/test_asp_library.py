"""ASP 图形表单、命令作业与同任务成果复用，使用独立临时环境。"""
import unittest
from pathlib import Path

from planetary_workbench import asp_library, asp_schema, command_api, command_library
from planetary_workbench.command_jobs import CommandJobs
from planetary_workbench.domain import ValidationError
from test_command_jobs import CommandFixture


class AspLibrary(CommandFixture):
    def setUp(self):
        super().setUp()
        self.prefix = self.root / "tools"
        (self.prefix / "bin").mkdir(parents=True)
        self.service.dependencies.configure({"prefix": str(self.prefix), "isisdata": None})

    def tool(self, name, code="raise AssertionError()"):
        script = self.prefix / "bin" / name
        script.write_text("#!/usr/bin/python3 -B\nfrom pathlib import Path\nimport sys\n" + code + "\n")
        script.chmod(0o755)

    def image(self, name, task=None):
        path = self.root / name
        path.write_bytes(b"IsisCube sample " + name.encode())
        task = task or self.tid
        self.service.catalog.import_path(task, str(path))
        return next(v["id"] for v in self.service.catalog.references(task) if v["path"] == str(path))

    def get(self, *parts):
        return command_api.dispatch(self.service, self.tid, list(parts), "GET", None)

    def test_catalog_and_documentation_only(self):
        self.tool("parallel_stereo")
        self.tool("cam2map4stereo.py")
        self.tool("point2dem")
        self.tool("lronacjitreg")
        items = self.get()["items"]
        self.assertEqual({i["engine"] for i in items}, {"ASP", "ISIS", "GDAL", "custom", "workflow"})
        raster = [i for i in items if i["engine"] == "GDAL"]
        self.assertEqual({i["name"] for i in raster}, {"gdal_translate", "gdalwarp"})
        self.assertTrue(all(not i["runnable"] and i["reason"] for i in raster))
        self.assertEqual(len({i["name"] for i in items}), len(items))
        self.assertIn("stereo_tri", asp_library.detail(self.prefix, "parallel_stereo")["reason"])
        self.assertTrue(asp_library.detail(self.prefix, "point2dem")["runnable"])
        for name in ("cam2map4stereo.py", "lronacjitreg"):
            item = self.get("detail", name)
            self.assertTrue(item["reason"] and item["parameters"] and item["brief"])
            self.assertFalse(item["runnable"])
            with self.assertRaises(ValidationError):
                asp_library.compile_args(name, {})
        docs = self.prefix / "docs/tools"
        docs.mkdir(parents=True)
        page = docs / "point2dem.rst"
        page.write_text("--tr <value>\n    Resolution explanation.\n\n--test-extra <x>\n    Only for reference.\n")
        definition = command_library.detail(self.prefix, "point2dem")
        fields = {p["name"]: p for p in definition["parameters"]}
        self.assertIn("Resolution explanation", fields["TR"]["description"])
        self.assertTrue(fields["--test-extra"]["blocked"])
        with self.assertRaises(ValidationError):
            asp_schema.validate(definition, {"--test-extra": "1"}, partial=True)
        outside = self.root / "outside.rst"
        page.rename(outside)
        page.symlink_to(outside)
        self.assertNotIn("--test-extra", {p["name"] for p in self.get("detail", "point2dem")["parameters"]})

    def test_presets_and_validation(self):
        self.tool("mapproject_single")
        def save(**params):
            return command_api.presets(self.service.store, self.prefix, "save",
                                       {"name": "mapproject_single", "title": "月球", "params": params})
        values = {"TR": "4", "T_SRS": "+proj=stere +lat_0=-90 +R=1737400 +units=m"}
        self.assertEqual(save(**values)[0]["params"], values)
        for invalid in ({"TR":"-1"}, {"T_SRS":"+proj=eqc +R=1737400 +grids=file"},
                        {"T_SRS":"@path"}, {"IMAGE": "a"}, {"OUTPUT": "bad.tif"},
                        {"ADJUSTMENTS":"f"*32}, {"--threads":"123"}):
            with self.subTest(invalid=invalid), self.assertRaises(ValidationError):
                save(**invalid)
        image = self.image("first.cub")
        for name, params in (("stereo", dict(LEFT=image, RIGHT=image, OUTPUT="out")),
                             ("bundle_adjust", dict(IMAGES=[image,image], OUTPUT="out"))):
            with self.assertRaisesRegex(ValidationError, "不同|重复"):
                asp_schema.validate(asp_library.detail(None, name), params)

    def test_correlation_quality_and_sfs(self):
        inputs = dict(LEFT="left.tif", RIGHT="right.tif", DISPARITY="d.tif", OUTPUT="quality")
        for metric in ("ncc", "stddev"):
            args, targets = asp_library.compile_args("corr_eval", dict(inputs, METRIC=metric))
            self.assertEqual(args[:4], ["left.tif", "right.tif", "d.tif", "quality"])
            self.assertEqual(targets, [f"quality-{metric}.tif"])
        inputs = dict(IMAGES=["left.cub"], DEM="terrain.tif", OUTPUT="refine", ADJUSTMENTS="a"*32)
        with self.assertRaisesRegex(ValidationError, "多幅影像"):
            asp_library.compile_args("sfs", dict(inputs, FLOAT_EXPOSURE="true"))
        args, targets = asp_library.compile_args("sfs", inputs)
        self.assertEqual(args[:2], ["--bundle-adjust-prefix", "adjusted"])
        self.assertEqual(targets, ["refine-DEM-final.tif"])

    @unittest.skipIf(CommandJobs.disabled_reason(), "当前 Linux 缺少写入隔离")
    def test_orb_features_subset_with_reordering_and_missing_matches(self):
        self.tool("ipfind", """
for p in Path().glob("*.tif"):
    p.with_suffix(".vwip").write_bytes(p.read_bytes())
""")
        self.tool("ipmatch", """
assert sys.argv[1:3] == ["--distance-metric", "Hamming"]
for p in Path().glob("*.tif"):
    assert p.with_suffix(".vwip").read_bytes() == p.read_bytes()
""")
        ids = [self.image(name+".tif") for name in ("a", "b", "c")]
        features = self.execute("ipfind", IMAGES=ids, METHOD="ORB")
        state = self.wait(self.start("ipmatch", IMAGES=[ids[2], ids[0]], FEATURES=features["id"], OUTPUT="pts"))
        self.assertEqual(state["status"], "failed")
        self.assertIn("特征点数量", state["message"])
        self.assertIn("pts-input-001__input-002.match", state["message"])

    @unittest.skipIf(CommandJobs.disabled_reason(), "当前 Linux 缺少写入隔离")
    def test_adjustment_order_task_ownership_and_changed_result(self):
        self.tool("bundle_adjust", """
prefix = sys.argv[sys.argv.index("-o")+1]
for p in Path().glob("*.cub"):
    Path(prefix+"-"+p.stem+".adjust").write_bytes(p.read_bytes())
""")
        self.tool("mapproject_single", """
assert sys.argv[1:3] == ["--bundle-adjust-prefix", "adjusted"]
Path(sys.argv[-1]).write_bytes(b"II*\\0"+Path("adjusted-input-001.adjust").read_bytes())
""")
        left = self.image("left.cub")
        right = self.image("right.cub")
        prior = self.execute("bundle_adjust", IMAGES=[left, right], OUTPUT="solve")
        definition = self.get("detail", "mapproject_single")
        field = next(p for p in definition["parameters"] if p["name"] == "ADJUSTMENTS")
        self.assertEqual(field["options"], [prior["id"]])
        params = dict(IMAGE=right, OUTPUT="ortho", ADJUSTMENTS=prior["id"])
        result = self.execute("mapproject_single", **params)
        self.assertEqual(result["outputs"][0]["name"], "ortho.tif")
        self.assertEqual(Path(result["outputs"][0]["path"]).read_bytes(),
                         b"II*\0" + (self.root / "right.cub").read_bytes())
        body = {"name": "mapproject_single", "params": params}
        with self.assertRaisesRegex(ValidationError, "输入不一致"):
            self.jobs.preview(self.tid, {**body, "params": {**params, "IMAGE": self.image("other.cub")}})
        second = self.service.store.create_task({"name": "另一个任务"})["id"]
        other = self.image("second.cub", second)
        with self.assertRaises((KeyError, ValidationError)):
            self.jobs.preview(second, {**body, "params": {**params, "IMAGE": other}})
        preview = self.jobs.preview(self.tid, body)
        Path(next(o["path"] for o in prior["outputs"] if "002" in o["name"])).write_bytes(b"modified")
        with self.assertRaisesRegex(ValidationError, "已变更"):
            self.jobs.start(self.tid, {**body, "token": preview["token"]})

    @unittest.skipIf(CommandJobs.disabled_reason(), "当前 Linux 缺少写入隔离")
    def test_missing_output_or_invalid_raster_fails_even_on_exit_zero(self):
        first = self.image("a.tif")
        second = self.image("b.tif")
        for filename in ("bad-log-123.txt", "bad-diff.tif"):
            self.tool("geodiff", f"Path({filename!r}).write_text('no image')")
            state = self.wait(self.start("geodiff", DEM1=first, DEM2=second, OUTPUT="bad"))
            self.assertEqual(state["status"], "failed")
            self.assertIn("bad-diff.tif", state["message"])
            self.assertFalse(state["outputs"])
