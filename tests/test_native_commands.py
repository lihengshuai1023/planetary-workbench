"""控制网、定标和内核的离线接口测试。只用临时目录及合成命令。"""
from pathlib import Path
import unittest
from unittest.mock import patch

from planetary_workbench import command_api, command_library, compute_engine, pipelines
from planetary_workbench.command_jobs import CommandJobs
from planetary_workbench.domain import ConflictError, ValidationError
from planetary_workbench.service import WorkbenchService
from test_command_jobs import CommandFixture


def field(name, kind="filename", mode="input", default=None):
    options = "" if default is None else f"<default><item>{default}</item></default>"
    mode = f"<fileMode>{mode}</fileMode>" if mode else ""
    return f'<parameter name="{name}"><type>{kind}</type>{mode}{options}</parameter>'


class NativeCommands(CommandFixture):
    def setUp(self):
        super().setUp()
        self.prefix = self.root / "tools"
        self.bin = self.prefix / "bin"
        (self.bin / "xml").mkdir(parents=True)
        self.service.dependencies.configure({"prefix": str(self.prefix), "isisdata": None})
        self.image = self.local("camera.cub")
        self.model = self.local("radius.cub")
        self.tool("cubeatt", field("FROM", "cube") + field("TO", "cube", "output"),
                  'Path(a["TO"].split("+")[0]).write_bytes(Path(a["FROM"]).read_bytes())')
        self.tool("editlab", field("FROM") + field("VALUE", "string", "") + field("KEYWORD", "string", ""),
                  'open(a["FROM"], "a").write(a["VALUE"])')
        self.tool("spiceinit", field("FROM", "cube") + field("CK") + field("SPK") +
                  field("WEB", "boolean", "", "false") + field("MODEL", "cube") +
                  field("URL", "string", "", "https://example.invalid") + field("PORT", "integer", "", "443"),
                  """
assert a['WEB']=='false'
for k in ('MODEL','CK','SPK'):
    p=Path(a[k])
    assert p.is_absolute() and p.read_bytes()
    try:
        p.write_bytes(b'disallowed')
    except PermissionError:
        continue
    raise AssertionError('write outside workspace')
open(a['FROM'],'a').write(a['MODEL'])
""")
        for tool in ("cnetpvl2bin", "cnetbin2pvl"):
            self.tool(tool, field("FROM") + field("TO", mode="output"),
                      'assert not Path(a["FROM"]).is_absolute()\n'
                      'Path(a["TO"]).write_bytes(Path(a["FROM"]).read_bytes()+b".ok")')
        self.tool("cnetcheck", field("FROMLIST") + field("CNET") + field("PREFIX", "string", "output"),
                  """
files=Path(a['FROMLIST']).read_text().splitlines()
assert files==['input-001.cub','input-002.cub']
assert all(Path(p).is_file() for p in files)
assert Path(a['CNET']).read_bytes()==b'network.ok'
Path(a['PREFIX']+'Island.1').write_text('1')
""")

    def local(self, name):
        file = self.root / name
        file.write_bytes(b"IsisCube synthetic")
        self.service.catalog.import_path(self.tid, str(file))
        return next(r["id"] for r in self.service.catalog.references(self.tid) if r["path"] == str(file))

    def tool(self, name, fields, code):
        (self.bin / "xml" / (name + ".xml")).write_text(
            f'<application name="{name}"><groups><group name="Input">{fields}</group></groups></application>')
        path = self.bin / name
        path.write_text("#!/usr/bin/python3 -B\nimport sys\nfrom pathlib import Path\n"
                        "a=dict(s.split('=',1) for s in sys.argv[1:])\n" + code + "\n")
        path.chmod(0o755)

    def plan(self, name, **values):
        with patch.object(self.jobs, "disabled_reason", return_value=""):
            return self.jobs._plan(self.tid, dict(name=name, params=values))

    def flow(self, steps, ids):
        body = dict(recipe=dict(title="微型合成测试", steps=steps), ids=ids)

        def call(op, **other):
            return pipelines.dispatch(self.service, self.tid, [op], "POST", lambda: dict(body, **other))

        preview = call("preview")
        state = self.wait(call("start", token=preview["token"]))
        self.assertEqual(state["status"], "succeeded", (state["message"], state["log"][-200:]))
        return preview["steps"], {o["original_name"]: Path(o["path"]).read_bytes() for o in state["outputs"]}

    def spices(self):
        ck, spk = self.root / "attitude.bc", self.root / "orbit.bsp"
        ck.write_bytes(b"test clock")
        spk.write_bytes(b"test orbit")
        return dict(CK=str(ck), SPK=str(spk), WEB="no")

    def test_isis_output_options_and_negative_numbers_are_narrowly_scoped(self):
        plan = self.plan("cubeatt", FROM=self.image, TO="radius.cub+real+tile")
        self.assertIn("TO=radius.cub+Real+Tile", plan["argv"])
        self.assertEqual(plan["outputs"], ["radius.cub"])
        for bad in ("../a.cub+Tile", "a.cub+Tile+Tile", "a.cub+Tile+bad", "a.cub+Real+Tile/rel",
                    "a.cub+Tile -help", "file.tif+Tile", "input-001.cub+Tile"):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                self.plan("cubeatt", FROM=self.image, TO=bad)
        with self.assertRaises(ValidationError):
            self.plan("cnetpvl2bin", FROM=str(self.root / "n.pvl"), TO="out.cub+Tile")
        for value in ("-85.338795106661451", "-1.23e-5"):
            a = self.plan("editlab", FROM=self.image, KEYWORD="Low", VALUE=value)
            self.assertIn("VALUE=" + value, a["argv"])
        for key, value in (("KEYWORD", "-10"), ("VALUE", "-help"), ("VALUE", "-3 ./s"),
                           ("VALUE", "-2e999"), ("VALUE", "-nan"), ("VALUE", "-1\n")):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                args = {"KEYWORD": "Low", "VALUE": "-90", key: value}
                self.plan("editlab", FROM=self.image, **args)

    @unittest.skipIf(CommandJobs.disabled_reason(), "需要写入隔离")
    def test_each_declared_output_requires_a_distinct_result(self):
        fields = field("FROM", "cube") + field("MAGNITUDE", "cube", "output") + field("PHASE", "cube", "output")
        self.tool("fft", fields, "Path(a['PHASE']).write_bytes(Path(a['FROM']).read_bytes())")
        outputs = dict(MAGNITUDE="demo.cub", PHASE="demo-phase.cub")
        state = self.wait(self.start("fft", FROM=self.image, **outputs))
        self.assertEqual(state["status"], "failed", state)
        self.assertIn("demo.cub", state["message"])
        self.assertFalse(state["outputs"])
        # 兼容自动追加扩展名和按分片生成多份文件的 ISIS 工具。
        self.tool("fft", fields, """
for name in ("demo-phase.1.cub", "demo-phase.2.cub", "demo_001.cub"):
    Path(name).write_bytes(Path(a["FROM"]).read_bytes())
""")
        self.assertEqual(len(self.execute("fft", FROM=self.image, **outputs)["outputs"]), 3)

    @unittest.skipIf(CommandJobs.disabled_reason(), "需要写入隔离")
    def test_unicode_task_library_keeps_isis_temp_files_private_for_commands_and_steps(self):
        self.service = WorkbenchService(self.root / "中文 任务库")
        self.service.dependencies.configure({"prefix": str(self.prefix), "isisdata": None})
        self.jobs = self.service.commands
        self.tid = self.service.store.create_task({"name": "定标"})["id"]
        image = self.local("含 空格.cub")
        # shadowcamcal 根据 TMPDIR 自行生成中间影像，即便 FROM 和 TO 都是英文短文件名。
        self.tool("shadowcamcal", field("FROM", "cube") + field("TO", "cube", "output"), """
import os
tmp = Path(os.environ["TMPDIR"])
assert not str(Path.cwd()).isascii() and str(tmp).isascii() and tmp.is_absolute()
work = Path.cwd().parent
for name in ("HOME", "TMPDIR", "XDG_CACHE_HOME", "XDG_CONFIG_HOME"):
    assert Path(os.environ[name]).samefile(work)
assert Path(os.environ["SPICEQL_CACHE_DIR"]).samefile(work / "spiceql-cache")
(tmp / "temp.load.shc_cal.cub").write_bytes(b"private")
try:
    (tmp / ".." / "outside-worker").write_bytes(b"must fail")
except PermissionError:
    pass
else:
    raise AssertionError("写入越过命令工作目录")
assert Path(a["FROM"]).parent == Path(".") and Path(a["TO"]).parent == Path(".")
Path(a["TO"]).write_bytes(Path(a["FROM"]).read_bytes() + b".cal")
""")
        run = self.execute("shadowcamcal", FROM=image, TO="one.cub")
        self.assertEqual([o["name"] for o in run["outputs"]], ["one.cub"])
        _, outputs = self.flow([
            dict(name="shadowcamcal", params={"TO": "a.cub"}, bindings={"FROM": {"kind": "each"}}),
            dict(name="cubeatt", params={"TO": "b.cub"}, bindings={"FROM": dict(kind="step", step=0, output="a.cub")})
        ], [image])
        self.assertEqual(outputs, {"a.cub": b"IsisCube synthetic.cal", "b.cub": b"IsisCube synthetic.cal"})
        self.assertEqual((self.root / "含 空格.cub").read_bytes(), b"IsisCube synthetic")

    @unittest.skipIf(CommandJobs.disabled_reason(), "需要写入隔离")
    def test_tile_output_binds_real_filename_and_editlab_only_changes_copy(self):
        calls, outputs = self.flow([
            dict(name="cubeatt", params={"TO": "a.cub+Tile"}, bindings=dict(FROM={"kind": "each"})),
            dict(name="editlab", params=dict(KEYWORD="Low", VALUE="-90"),
                 bindings=dict(FROM={"kind": "step", "step": 0, "output": "a.cub"}))
        ], [self.image])
        self.assertEqual(calls[0]["outputs"], ["a.cub"])
        self.assertIn("TO=a.cub+Tile", calls[0]["argvs"][0])
        self.assertEqual(outputs["input-001.cub"], b"IsisCube synthetic-90")
        self.assertEqual(outputs["a.cub"], (self.root / "camera.cub").read_bytes())

    def test_local_kernel_options_require_persistent_files_and_keep_network_off(self):
        params = dict(self.spices(), FROM=self.image, MODEL=self.model)
        plan = self.plan("spiceinit", **params)
        self.assertIn("WEB=false", plan["argv"])
        self.assertEqual([s.get("reference") for s in plan["sources"]], [None, "CK", "SPK", "MODEL"])
        link = self.root / "link.bc"
        link.symlink_to(params["CK"])
        for change in (dict(CK="relative.bc"), dict(CK=str(link)), dict(CK=params["SPK"]), dict(CK="/dev/zero"),
                       dict(CK="/var/../bad.bc"), dict(SPK="/not-a-file.bsp"), dict(WEB="YES"), dict(WEB="1"),
                       dict(PORT="80"), dict(URL="updated"), dict(MODEL=str(self.root / "radius.cub"))):
            with self.subTest(change=change), self.assertRaises(ValidationError):
                self.plan("spiceinit", **(params | change))
        with patch.object(self.jobs, "disabled_reason", return_value=""):
            token = self.jobs.preview(self.tid, dict(name="spiceinit", params=params))["token"]
            Path(params["CK"]).write_bytes(b"changed")
            with self.assertRaises(ConflictError):
                self.jobs.start(self.tid, dict(name="spiceinit", params=params, token=token))

    def web_schema(self, url="https://astrogeology.usgs.gov/apis/ale/v0.9.1/spiceserver/"):
        self.tool("spiceinit", field("FROM", "cube") + """
            <parameter name="WEB"><type>boolean</type><default><item>false</item></default>
              <inclusions><item>URL</item><item>PORT</item></inclusions>
              <exclusions><item>ATTACH</item><item>CK</item></exclusions>
            </parameter>
            <parameter name="CK"><type>filename</type><internalDefault>none</internalDefault></parameter>
            <parameter name="SPK"><type>filename</type><internalDefault>none</internalDefault></parameter>
            """ + field("ATTACH", "boolean", "", "true") + field("URL", "string", "", url) +
            field("PORT", "integer", "", "443"), "raise AssertionError('preview only')")

    def test_spice_web_single_command_preview_start_and_queue(self):
        self.web_schema()
        with patch.object(self.jobs, "disabled_reason", return_value=""), patch.object(self.jobs, "_launch") as launch:
            info = command_api.dispatch(self.service, self.tid, ["detail", "spiceinit"], "GET", None)
            fields = {p["name"]: p for p in info["parameters"]}
            self.assertTrue(fields["WEB"]["single_command_only"])
            self.assertFalse(fields["WEB"]["blocked"] or fields["WEB"]["disabled"])
            self.assertTrue(fields["URL"]["blocked"] and fields["PORT"]["blocked"])
            body = dict(name="spiceinit", params=dict(FROM=self.image))
            offline = self.jobs.preview(self.tid, body)
            self.assertNotIn("WEB=true", offline["argv"])
            body["params"].update(WEB="YES", ATTACH="true")
            preview = self.jobs.preview(self.tid, body)
            self.assertEqual(preview["argv"][1:], ["FROM=input-001.cub", "WEB=true"])
            self.assertIn("运行时将联网", preview["summary"])
            with self.assertRaises(ConflictError):
                self.jobs.start(self.tid, dict(body, token=offline["token"]))
            launch.assert_not_called()
            payload = dict(body, token=preview["token"])
            self.jobs.start(self.tid, payload)
            self.assertEqual(launch.call_args.args[1], compute_engine.command_plan(self.service, self.tid, "command", payload))
            self.assertIn("发送影像标签", compute_engine.outline("command", launch.call_args.args[1]))
            self.assertEqual(launch.call_args.args[1]["params"], {"FROM": self.image, "WEB": "true"})

    def test_spice_web_guards_and_flow_isolation(self):
        self.web_schema()
        params = dict(FROM=self.image, WEB="true")
        for change in (dict(URL="other"), dict(PORT="8080"), dict(ATTACH="no"),
                       dict(CK="/tmp/test.bc"), dict(SPK="/tmp/test.bsp")):
            with self.subTest(change=change), self.assertRaisesRegex(ValidationError, "WEB|URL|PORT"):
                self.plan("spiceinit", **(params | change))
        step = dict(name="spiceinit", params=dict(WEB="yes"), bindings={"FROM": {"kind": "each"}})
        with self.assertRaisesRegex(ValidationError, "WEB"):
            pipelines.Flow(self.service, self.tid, dict(title="离线", steps=[step]))
        with self.assertRaises(ValidationError):
            command_api.presets(self.service.store, self.prefix, "save",
                                dict(name="spiceinit", title="不能自动联网", params=step["params"]))
        for url in ("https://example.invalid/", "https://astrogeology.usgs.gov.example.invalid/"):
            self.web_schema(url)
            with self.assertRaisesRegex(ValidationError, "WEB"):
                self.plan("spiceinit", **params)

    @unittest.skipIf(CommandJobs.disabled_reason(), "需要写入隔离")
    def test_camera_update_uses_persistent_read_only_references(self):
        cubes = dict(FROM=dict(kind="input", index=0), MODEL=dict(kind="input", index=1))
        step = dict(name="spiceinit", params=self.spices(), bindings=cubes)
        _, outputs = self.flow([step], [self.image, self.model])
        self.assertEqual(outputs["input-001.cub"], b"IsisCube synthetic" + str(self.root / "radius.cub").encode())
        self.assertEqual((self.root / "camera.cub").read_bytes(), b"IsisCube synthetic")
        cubes["MODEL"] = dict(kind="step", step=0, output="test.cub")
        first = dict(name="cubeatt", params={"TO": "test.cub"}, bindings=dict(FROM=dict(kind="input", index=1)))
        with self.assertRaisesRegex(ValidationError, "长期"):
            pipelines.Flow(self.service, self.tid, dict(title="无临时模型", steps=[first, step])).compile(
                [self.image, self.model])

    def test_each_and_group_exclude_radius_without_renumbering(self):
        self.tool("automos", field("FROMLIST")+field("MOSAIC", "cube", "output"), "")
        ids = [self.image, self.model, self.local("second.cub")]
        recipe = dict(title="影像与地形分开", steps=[
            dict(name="spiceinit", params=self.spices(),
                 bindings=dict(FROM=dict(kind="each"), MODEL=dict(kind="input", index=1))),
            dict(name="automos", params=dict(MOSAIC="m.cub"),
                 bindings=dict(FROMLIST=dict(kind="group", step=0, output="input-001.cub")))])
        with patch.object(self.jobs, "disabled_reason", return_value=""):
            plan = pipelines.Flow(self.service, self.tid, recipe).compile(ids)
            self.assertEqual([r["batch"] for r in plan["steps"]], [1, 3, 0])
            self.assertEqual(plan["model_inputs"], [1])
            self.assertEqual([s["from_step"] for s in plan["steps"][-1]["sources"]], [0, 1])
            with self.assertRaisesRegex(ValidationError, "半径模型"):
                self.plan("spiceinit", FROM=self.image, MODEL=self.image, **self.spices())

    def test_control_interfaces_guard_file_types_and_do_not_enable_jigsaw(self):
        path = self.root / "inputs.net"
        path.write_bytes(b"network")
        self.tool("jigsaw", field("FROM"), "")
        self.assertFalse(command_library.detail(self.prefix, "jigsaw")["runnable"])
        self.tool("cnetpvl2bin", field("FROM"), "")
        self.assertFalse(command_library.detail(self.prefix, "cnetpvl2bin")["runnable"])
        valid = dict(CNET=str(path), PREFIX="qa_", FROMLIST=[self.image])
        for change in (dict(PREFIX="../bad"), dict(PREFIX="two words"), dict(CNET=str(self.root/"camera.cub")),
                       dict(FROMLIST=[self.local("a.img")]), dict(FROMLIST=str(path))):
            with self.subTest(change=change), self.assertRaises(ValidationError):
                self.plan("cnetcheck", **(valid | change))
        self.assertEqual(self.plan("cnetbin2pvl", FROM=str(path), TO="human")["outputs"], ["human.pvl"])

    @unittest.skipIf(CommandJobs.disabled_reason(), "需要写入隔离")
    def test_control_network_roundtrip_and_check_reuse_one_generated_file(self):
        original = self.root / "points.pvl"
        original.write_bytes(b"network")
        previous = dict(kind="step", step=0, output="network.net")
        steps, outputs = self.flow([
            dict(name="cnetpvl2bin", params=dict(FROM=str(original), TO="network.net"), bindings={}),
            dict(name="cnetcheck", params=dict(PREFIX="qa_"), bindings=dict(FROMLIST={"kind": "all"}, CNET=previous)),
            dict(name="cnetbin2pvl", params=dict(TO="reverse.pvl"), bindings=dict(FROM=previous)),
        ], [self.image, self.model])
        self.assertIn("CNET=input-003.net", steps[1]["argvs"][0])
        self.assertEqual(outputs, {"network.net": b"network.ok", "qa_Island.1": b"1",
                                   "reverse.pvl": b"network.ok.ok"})
        self.assertEqual(original.read_bytes(), b"network")
