"""流程选步与跨运行复用，只在临时目录使用模拟命令和两份文本小样。"""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from planetary_workbench import command_api
from planetary_workbench.command_jobs import CommandJobs
from planetary_workbench.domain import ConflictError, ValidationError
from planetary_workbench.pipeline_worker import run_pipeline
from planetary_workbench.service import WorkbenchService
from test_command_jobs import CommandFixture, XML
from test_pipelines import crop, previous, recipe


class CachedWorker(unittest.TestCase):
    def test_reused_detection_and_match_do_not_access_fresh_command_outcome(self):
        # 刚启动的工作进程没有 outcome；复用分支不应访问它或打印上一条命令的结果。
        cached = [dict(label=key, reuse={"run":"old"}, **{key:{}}) for key in ("yolo","crater")]
        with tempfile.TemporaryDirectory() as root, redirect_stdout(StringIO()):
            state = {}
            worker = SimpleNamespace(run=Path(root), token="test", state=state, save=state.update,
                                     stage=Mock(return_value=(None,[])), publish=Mock(), poll=Mock())
            run_pipeline(worker, {"steps":[*cached,dict(label="CPU",sources=[])]}, Path(root))
            worker.stage.assert_called_once()
            worker.publish.assert_called_once()
            self.assertEqual(state["completed_steps"],3)


@unittest.skipIf(CommandJobs.disabled_reason(), "需要命令隔离")
class ScopedFlow(CommandFixture):
    def setUp(self):
        super().setUp()
        prefix = self.root / "tools"
        xml = prefix / "bin/xml/crop.xml"
        xml.parent.mkdir(parents=True)
        xml.write_text(XML)
        self.tool = prefix / "bin/crop"
        self.tool.write_text("""#!/usr/bin/python3 -B
import sys
from pathlib import Path
args = dict(v.split("=",1) for v in sys.argv[1:])
print("do-crop-" + args["SAMPLE"], flush=True)
if args["SAMPLE"] == "72" and not Path(__file__).with_name("ready").exists():
    sys.exit(7)
Path(args["TO"]).write_bytes(Path(args["FROM"]).read_bytes() + b"@" + args["SAMPLE"].encode())
""")
        self.tool.chmod(0o755)
        self.service.dependencies.configure({"prefix":str(prefix), "isisdata":None})
        self.ids = []
        for name in ("A", "B"):
            path = self.root / (name+".cub")
            path.write_bytes(("IsisCube "+name).encode())
            self.service.catalog.import_path(self.tid, str(path))
            self.ids.append(next(r["id"] for r in self.service.catalog.references(self.tid) if r["path"] == str(path)))
        self.first = crop(dict(kind="each"), "2", "one.cub")
        self.second = crop(previous("one.cub"), "3", "two.cub")
        self.third = crop(previous("two.cub", 1), "4", "three.cub")
        self.flow = recipe(self.first, self.second, self.third)

    def call(self, op, body):
        return command_api.dispatch(self.service, self.tid, ["pipelines",op], "POST", lambda:body)

    def preview(self, steps, flow=None):
        return self.call("preview", dict(recipe=flow or self.flow, ids=self.ids, steps=steps))

    def execute(self, steps, flow=None, ids=None):
        body = dict(recipe=flow or self.flow, ids=ids or self.ids)
        if steps is not None:
            body.update(steps=steps)
        check = self.call("preview", body)
        return self.wait(self.call("start", dict(body, token=check["token"])))

    def test_unrelated_invalid_steps_and_preview_scope_token(self):
        bad = dict(name="not_registered", params={}, bindings={})
        trial = recipe(bad, crop(dict(kind="input", index=1)), crop(previous("out.cub",1), "bad"))
        preview = self.preview([1], trial)
        self.assertEqual(preview["step_numbers"], [2])
        self.assertEqual(preview["unused_inputs"], [0])
        self.assertEqual(preview["step_roles"], ["selected"])
        with self.assertRaises(ValidationError):
            self.preview([2], trial)
        for selected in ([], None, [False], [-1], [0, 0], [3], ["0"], {}):
            with self.subTest(selected=selected), self.assertRaises(ValidationError):
                self.preview(selected)
        check = self.preview([1])
        self.assertEqual(check["step_roles"], ["dependency","selected"]*2)
        with self.assertRaises(ConflictError):
            # 展开相同，但点选不同，不能沿用检查结果。
            self.call("start", dict(recipe=self.flow, ids=self.ids, steps=[0,1], token=check["token"]))
        self.assertEqual(self.jobs.history(self.tid), [])

    def test_explicit_parent_forces_reexecution_but_other_branches_are_omitted(self):
        flow = recipe(self.first, self.second, crop(dict(kind="each"),"15"),
                      crop(previous("two.cub",1),"4","final.cub"))
        original = self.execute(None, flow)
        self.assertEqual(original["status"], "succeeded", original["log"])
        # 跳过无关分支后第二景的展开步号也发生变化，上游只能关联对应的同景文件。
        preview = self.preview([3], flow)
        self.assertEqual(preview["step_numbers"], [1,2,4]*2)
        self.assertEqual(preview["step_roles"], ["reuse","reuse","selected"]*2)
        self.assertEqual(preview["steps"][0]["reuse_run"], original["id"])
        self.assertEqual(preview["steps"][0]["argvs"], [])
        self.assertIn("第 2 景 · 第 2 步", preview["steps"][-1]["sources"][0]["source"])
        self.assertEqual(self.preview([3,0], flow)["step_roles"], ["selected","dependency","selected"]*2)
        run = self.execute([3], flow)
        self.assertEqual(run["status"], "succeeded", run["log"])
        self.assertEqual(run["recipe"], flow)
        self.assertEqual(run["requested_steps"], [3])
        self.assertEqual(run["step_roles"], preview["step_roles"])
        self.assertEqual(run["log"].count("do-crop-"), 2)
        self.assertEqual([item["step_no"] for item in run["outputs"]], [4,4])
        self.assertEqual([Path(item["path"]).read_bytes() for item in run["outputs"]],
                         [b"IsisCube A@2@3@4", b"IsisCube B@2@3@4"])

    def test_changed_result_replans_only_affected_branch(self):
        old = self.execute([0,1])
        self.assertEqual(old["status"], "succeeded", old["log"])
        preview = self.preview([2])
        self.assertEqual(preview["step_roles"], ["reuse","reuse","selected"]*2)
        Path(old["outputs"][1]["path"]).write_bytes(b"corrupt")
        with self.assertRaises(ConflictError):
            self.call("start", dict(recipe=self.flow, ids=self.ids, steps=[2], token=preview["token"]))
        self.assertEqual(self.preview([2])["step_roles"],
                         ["reuse","dependency","selected","reuse","reuse","selected"])
        self.first["params"]["SAMPLE"] = "7"
        self.assertEqual(self.preview([2])["step_roles"], ["dependency","dependency","selected"]*2)
        self.first["params"]["SAMPLE"] = "2"
        self.tool.write_bytes(self.tool.read_bytes()+b"\n")
        self.assertEqual(self.preview([2])["step_roles"], ["dependency","dependency","selected"]*2)

    def test_successive_single_steps_reuse_only_corresponding_files_in_queue_plan(self):
        from planetary_workbench.compute_engine import command_plan
        from planetary_workbench.auditstate import fingerprint

        first = self.execute([0])
        second = self.execute([1])
        self.assertEqual(second["status"], "succeeded", second["log"])
        self.assertEqual(second["step_roles"], ["reuse","selected"]*2)
        check = self.preview([2])
        self.assertEqual(check["reuse_runs"], [first["id"], second["id"], None]*2)
        self.assertEqual(check["bytes"], sum(f["size"] for f in second["outputs"]))
        payload = dict(recipe=self.flow, ids=self.ids, steps=[2], token=check["token"])
        plan = command_plan(self.service, self.tid, "pipeline", payload)
        self.assertEqual(fingerprint(plan), check["token"])
        self.assertEqual([s["path"] for s in plan["sources"]], [f["path"] for f in second["outputs"]])
        with self.assertRaises(ConflictError):
            command_plan(self.service, self.tid, "pipeline", dict(payload, steps=[0,2]))
        # 不能把原来第 1 景的记录套给现在的第 1 景。
        rev = self.call("preview", dict(recipe=self.flow, ids=self.ids[::-1], steps=[2]))
        self.assertNotIn("reuse", rev["step_roles"])

    def test_group_of_one_needs_only_requested_scene_and_keeps_its_position(self):
        group = crop(dict(kind="group", step=0, output="one.cub", index=1),"3","pair.cub")
        flow = recipe(self.first, self.second, group)
        preview = self.preview([2],flow)
        self.assertEqual(preview["step_numbers"], [1,3])
        self.assertEqual(preview["step_roles"], ["dependency","selected"])
        self.assertEqual([s["batch"] for s in preview["steps"]], [2,0])
        run = self.execute([2], flow)
        self.assertEqual(run["status"], "succeeded", run["log"])
        self.assertEqual(Path(run["outputs"][-1]["path"]).read_bytes(), b"IsisCube B@2@3")
        group["bindings"]["FROM"]["index"] = 2
        with self.assertRaises(ValidationError):
            self.preview([2], flow)

    def test_resume_uses_pinned_references(self):
        old = self.execute([0])
        self.assertEqual(old["status"], "succeeded", old["log"])
        self.second["params"]["SAMPLE"] = "72"
        failed = self.execute([1])
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["reuse_runs"][0], old["id"])
        self.assertEqual(failed["completed_steps"], 1)
        # 再次执行同一上游后，旧断点仍应使用原先的绑定。
        self.execute([0])
        self.tool.with_name("ready").touch()
        self.service = WorkbenchService(self.service.store.data_dir)
        self.jobs = self.service.commands
        run = self.wait(self.jobs.resume(self.tid, failed["id"]))
        self.assertEqual(run["status"], "succeeded", run["log"])
        self.assertEqual(run["requested_steps"], [1])
        self.assertEqual(run["reuse_runs"][0], old["id"])
        self.assertEqual(run["reused_steps"], 1)
        self.assertEqual(run["log"].count("do-crop-2"), 0)
