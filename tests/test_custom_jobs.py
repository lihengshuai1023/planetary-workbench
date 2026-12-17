"""命令接口到后台作业的完整往返，所有自定义定义和工具均使用本地夹具。"""
from pathlib import Path
import sys
import unittest

from planetary_workbench import command_api
from planetary_workbench.command_jobs import CommandJobs
from planetary_workbench.domain import ConflictError, ValidationError
from test_command_jobs import CommandFixture


@unittest.skipIf(CommandJobs.disabled_reason(), "当前 Linux 缺少写入隔离")
class CustomJobs(CommandFixture):
    def setUp(self):
        super().setUp()
        self.service.environment = lambda: {"selected_prefix": None}
        self.script = self.root / "测试 统计.py"
        self.script.write_text("""import sys
from pathlib import Path
a, b, flag, aux, gain, value, out = sys.argv[1:]
assert flag == "--aux" and gain == "--gain"
assert Path(a).read_text() == 'second' and Path(b).read_text() == 'first'
Path(aux).write_text(Path(aux).read_text()+' 已使用')
Path(out).write_text('序号,信息,倍数\\n'+''.join(f'{i},{Path(aux).read_text()},{value}\\n' for i in range(101)), encoding="utf-8-sig")
print('完成统计')
""")
        self.aux = self.root / "地形 参数.csv"
        self.aux.write_text("原值")
        self.spec = dict(id="stats", title="填表", python=sys.executable, program=str(self.script),
                         parameters=[dict(type="input", name="IMAGES", multiple=True, required=True),
                                     dict(type="file", name="AUX", flag="--aux", suffixes=[".csv"], required=True),
                                     dict(type="double", name="GAIN", flag="--gain", minimum=0, preset="1.5"),
                                     dict(type="output", name="OUT", required=True, suffixes=[".csv"])])
        self.name = self.call(["custom"], dict(spec=self.spec, replace=False))["name"]
        ids = []
        for label in ("second", "first"):
            path = self.root / (label+".tif")
            path.write_text(label)
            self.service.catalog.import_path(self.tid, str(path))
            ids.append(next(r["id"] for r in self.service.catalog.references(self.tid) if r["path"]==str(path)))
        self.params = dict(IMAGES=ids, AUX=str(self.aux), OUT="results")
        self.body = dict(name=self.name, params=self.params)

    def call(self, parts, body=None, *, task=None):
        return command_api.dispatch(self.service, task or self.tid, parts, "POST" if body is not None else "GET", lambda:body)

    def test_preview_run_table_and_remove_preserves_records(self):
        self.assertIn(self.name, [c["name"] for c in self.call([])["items"] if c["engine"]=="custom"])
        self.assertEqual(self.call(["detail", self.name])["spec"], self.spec)
        preview = self.call(["preview"], self.body)
        self.assertEqual(preview["argv"], [sys.executable, "-B", str(self.script), "input-001.tif", "input-002.tif",
                                           "--aux", "input-003.csv", "--gain", "1.5", "results.csv"])
        self.assertFalse(self.call(["history"]))
        row = self.wait(self.call(["start"], dict(self.body, token=preview["token"])))
        self.assertEqual(row["status"], "succeeded", row["log"])
        self.assertIn("完成统计", row["log"])
        self.assertEqual(self.aux.read_text(), "原值")
        self.assertEqual([o["name"] for o in row["outputs"]], ["results.csv"])
        action = [row["id"], "table", "results.csv"]
        other = self.service.store.create_task({"name":"其他任务"})["id"]
        with self.assertRaises(KeyError):
            self.call(action, task=other)
        for bad in ("not-listed.csv", "../results.csv", "commands.log"):
            with self.assertRaises(ValidationError):
                self.call([row["id"],"table",bad])
        self.call(["remove-custom"], dict(name=self.name))
        self.assertTrue(self.script.exists())
        table = self.call(action)
        self.assertEqual(table["headers"], ["序号","信息","倍数"])
        self.assertEqual(len(table["rows"]), 100)
        self.assertTrue(table["truncated"])
        self.assertEqual(table["rows"][0], ["0","原值 已使用","1.5"])
        Path(row["outputs"][0]["path"]).write_text("changed")
        with self.assertRaises(ValidationError):
            self.call(action)

    def test_preview_binds_script_attachment_program_and_definition(self):
        for update in (lambda:self.script.write_text("print('changed')"),
                       lambda:self.aux.write_text("变化"),
                       lambda:self.call(["custom"],dict(spec=dict(self.spec, title="新版本"),replace=True))):
            preview = self.call(["preview"], self.body)
            update()
            with self.assertRaises(ConflictError):
                self.call(["start"], dict(self.body,token=preview["token"]))
        self.assertFalse(self.call(["history"]))

    def test_native_copy_without_science_environment_and_register(self):
        native = dict(id="copy", title="复制影像", program="/usr/bin/cp",
                      parameters=[dict(name="IMAGE",type="input", required=True),
                                  dict(name="RESULT",type="output", required=True,suffixes=[".tif"])])
        entry = self.call(["custom"],dict(spec=native,replace=False))
        image = self.root/"source.tif"
        image.write_bytes(b"II*\0test")
        self.service.catalog.import_path(self.tid, str(image))
        record = next(r for r in self.service.catalog.references(self.tid) if r["path"]==str(image))
        state = self.execute(entry["name"], IMAGE=record["id"], RESULT="out.tif")
        self.register(state)
        self.assertEqual(Path(state["outputs"][0]["path"]).read_bytes(), image.read_bytes())

    def test_presets_exclude_paths_and_bad_values(self):
        preset = dict(name=self.name,title="试用")
        self.assertEqual(self.call(["presets"],dict(preset,params={"GAIN":"2"}))[0]["params"], {"GAIN":"2"})
        for params in (self.params, {"AUX":str(self.aux)}, {"GAIN":"-2"}, {"OUT":"out.csv"}):
            with self.assertRaises(ValidationError):
                self.call(["presets"],dict(preset,params=params))
        self.call(["remove-custom"],dict(name=self.name))
        self.assertEqual(self.call(["presets"]), [])

    def test_missing_or_invalid_auxiliary_files_and_bad_results(self):
        for path in (self.root/"none.csv", self.root/"image.tif", self.root):
            with self.assertRaises(ValidationError):
                self.jobs.preview(self.tid,dict(self.body,params=dict(self.params,AUX=str(path))))
        self.script.write_text("print('no outputs')")
        row = self.wait(self.start(self.name,**self.params))
        self.assertEqual(row["status"], "failed")
        self.assertFalse(row["outputs"])
        self.assertIn("results.csv",row["message"])
