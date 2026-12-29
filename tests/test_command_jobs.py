"""命令作业只用临时库和合成影像，不调用用户项目中的实算作业。"""

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from planetary_workbench.auditstate import atomic_json
from planetary_workbench.command_jobs import CommandJobs
from planetary_workbench.domain import ConflictError, ValidationError
from planetary_workbench.production import ACTIVE, document, locked
from planetary_workbench.service import WorkbenchService


PREFIX = os.environ.get("PLANETARY_TEST_ISIS_PREFIX")
DATA = os.environ.get("PLANETARY_TEST_ISISDATA")
XML = """<application name="crop"><groups><group name="Input">
<parameter name="FROM"><type>cube</type><fileMode>input</fileMode></parameter>
<parameter name="TO"><type>cube</type><fileMode>output</fileMode></parameter>
<parameter name="SAMPLE"><type>integer</type><default><item>1</item></default></parameter>
</group></groups></application>"""


class CommandFixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.service = WorkbenchService(self.root / "state")
        self.tid = self.service.store.create_task({"name": "命令作业"})["id"]
        self.jobs = self.service.commands

    def start(self, name, **params):
        body = {"name": name, "params": params}
        preview = self.jobs.preview(self.tid, body)
        return self.jobs.start(self.tid, body | {"token": preview["token"]})

    def wait(self, run, marker=None):
        end = time.monotonic() + 20
        while time.monotonic() < end:
            state = next(item for item in self.jobs.history(self.tid) if item["id"] == run["id"])
            if marker and marker in state["log"] or (state["status"] not in ACTIVE and
                                                     not state.get("auto_register", {}).get("active")):
                return state
            time.sleep(0.04)
        self.fail(state)

    def execute(self, name, **params):
        state = self.wait(self.start(name, **params))
        self.assertEqual(state["status"], "succeeded", (state["message"], state["log"][-800:]))
        return state

    def register(self, state):
        output, = state["outputs"]
        self.assertTrue(output["importable"])
        self.jobs.register(self.tid, state["id"], {"name": output["name"]})
        return next(r["id"] for r in self.service.catalog.references(self.tid) if r["path"] == output["path"])


@unittest.skipIf(CommandJobs.disabled_reason(), "当前 Linux 缺少写入隔离")
class CommandJobTests(CommandFixture):
    def setUp(self):
        super().setUp()
        self.prefix = self.root / "tools"
        self.tool = self.prefix / "bin/crop"
        self.xml = self.prefix / "bin/xml/crop.xml"
        self.xml.parent.mkdir(parents=True)
        self.xml.write_text(XML)
        self.source = self.root / "输入 ; 影像.cub"
        self.source.write_bytes(b"IsisCube raw")
        self.service.catalog.import_path(self.tid, str(self.source))
        self.product = self.service.catalog.references(self.tid)[0]["id"]
        self.body = {"name": "crop", "params": {"FROM": self.product, "TO": "out.cub"}}
        self.service.dependencies.configure({"prefix": str(self.prefix), "isisdata": None})
        self.script("target.write_bytes(source.read_bytes()+b' cropped')")

    def script(self, code):
        self.tool.write_text("""#!/usr/bin/python3 -B
import sys,time
from pathlib import Path
args = dict(a.split('=',1) for a in sys.argv[1:])
source, target = Path(args['FROM']), Path(args['TO'])
print('processing',source.name,flush=True)
""" + code + "\n")
        self.tool.chmod(0o755)

    def test_publish_cleans_workspace_before_showing_success(self):
        # Inspect the precise moment cleanup starts. Polling a fast worker
        # sometimes misses the window between the two filesystem updates.
        from contextlib import contextmanager
        from planetary_workbench import command_jobs as jobs

        for fail_cleanup in (False, True):
            with self.subTest(fail_cleanup=fail_cleanup), tempfile.TemporaryDirectory() as folder:
                run = Path(folder) / "task" / "run"
                run.mkdir(parents=True)
                plan = dict(task_id="task", engine="fixture", argv=[])
                atomic_json(run / "plan.json", plan)
                atomic_json(run / "state.json", dict(id="run", status="queued", argv=[]))
                worker = jobs.Worker(run, jobs.fingerprint(plan))
                observed = []

                @contextmanager
                def scratch(base):
                    with tempfile.TemporaryDirectory(prefix="working-", dir=base) as temp:
                        yield temp, ()
                        observed.append(document(run / "state.json")["status"])
                    if fail_cleanup:
                        raise PermissionError("simulated cleanup error")

                def stage(plan, work):
                    target = work / "publish"
                    target.mkdir()
                    (target / "sample").write_bytes(b"done")
                    return target, [dict(name="sample")]

                with patch.object(jobs, "workspace", scratch), patch.object(worker, "poll"), \
                        patch.object(worker, "stage", stage):
                    worker.run_command()
                self.assertEqual(observed, ["running"])
                self.assertEqual((run / "results" / "sample").read_bytes(), b"done")
                final = document(run / "state.json")
                self.assertEqual(final["status"], "succeeded")
                self.assertEqual("临时文件" in final["message"], fail_cleanup)
                self.assertEqual(final["outputs"], [dict(name="sample")])
                self.assertFalse(list(run.glob("working-*")))

    def test_preview_launch_history_and_registration(self):
        preview = self.jobs.preview(self.tid, self.body)
        self.assertEqual(preview["argv"], [str(self.tool), "FROM=input-001.cub", "TO=out.cub"])
        self.assertEqual(self.jobs.history(self.tid), [])
        state = self.execute("crop", **self.body["params"])
        self.assertIn("processing", state["log"])
        self.assertEqual(Path(state["log_path"]).read_text(), state["log"])
        output, = state["outputs"]
        path = Path(output["path"])
        self.assertEqual(path.read_bytes(), b"IsisCube raw cropped")
        self.assertEqual(self.source.read_bytes(), b"IsisCube raw")
        self.assertFalse(list(path.parents[1].glob("working-*")))
        inventory = self.service.inventory
        inventory.refresh()
        original = inventory.page(q=str(self.source), task_id=self.tid)["items"][0]
        self.assertEqual(original["use_count"], 1)
        self.assertEqual(inventory.page(stage="命令库", kind="result", task_id=self.tid)["items"][0]["path"], str(path))
        self.assertEqual((state["auto_register"]["added"], state["auto_register"]["failed"]), (1, 0))
        self.assertTrue(output["registered"])
        local = self.service.catalog.detail(self.tid, output["product_id"])
        self.assertFalse(local["selected"])
        self.assertEqual(local["metadata"]["command_source"]["sha256"], output["sha256"])
        self.assertNotIn("registered", document(path.parents[1] / "state.json")["outputs"][0])
        self.register(state)
        self.assertEqual(len(self.service.catalog.references(self.tid)), 2)
        other = self.service.store.create_task({"name": "其他任务"})["id"]
        self.assertEqual(self.jobs.history(other), [])
        with self.assertRaises(KeyError):
            self.jobs.register(other, state["id"], {"name": output["name"]})
        path.write_bytes(b"changed")
        with self.assertRaises(ValidationError):
            self.register(state)

    def test_preview_token_binds_parameters_tool_input_and_revision(self):
        def run_after(change, body=None):
            preview = self.jobs.preview(self.tid, self.body)
            change()
            with self.assertRaises((ConflictError, ValidationError)):
                self.jobs.start(self.tid, (body or self.body) | {"token": preview["token"]})

        run_after(lambda: None, {"name": "crop", "params": self.body["params"] | {"SAMPLE": "2"}})
        run_after(lambda: self.tool.touch())
        run_after(lambda: self.service.store.update_task(
            self.tid, {"revision": 1, "task": {"name": "新版本"}, "bounds": None}
        ))
        run_after(lambda: self.source.write_bytes(b"new content"))
        self.assertEqual(self.jobs.history(self.tid), [])

    def test_reject_commands_paths_and_unregistered_inputs(self):
        for name, params in (
            ("../crop", self.body["params"]), ("other", self.body["params"]),
            ("crop", {"FROM": str(self.source), "TO": "x.cub"}),
            ("crop", {"FROM": self.product, "TO": "../x.cub"}),
            ("crop", {"FROM": self.product, "TO": "input-001.cub"}),
            ("crop", {"FROM": self.product, "TO": "x.cub", "EXTRA": "--shell"}),
        ):
            with self.subTest(name=name, params=params), self.assertRaises(ValidationError):
                self.jobs.preview(self.tid, {"name": name, "params": params})
        with patch("planetary_workbench.command_jobs._landlock_version", return_value=0):
            with self.assertRaisesRegex(ValidationError, "Landlock"):
                self.jobs.preview(self.tid, self.body)

    def test_external_write_is_denied_and_failed_jobs_never_publish(self):
        self.script(f"target.write_bytes(b'partial')\nPath({str(self.source)!r}).write_bytes(b'bad')")
        state = self.wait(self.start("crop", **self.body["params"]))
        self.assertEqual(state["status"], "failed")
        self.assertEqual(self.source.read_bytes(), b"IsisCube raw")
        self.assertIn("PermissionError", state["log"])
        self.assertEqual(state["outputs"], [])
        self.assertFalse((Path(state["log_path"]).parent / "results").exists())

    def test_missing_empty_or_linked_output_fails_closed(self):
        for code in ("pass", "target.touch()", "target.symlink_to(source)"):
            self.script(code)
            state = self.wait(self.start("crop", **self.body["params"]))
            self.assertEqual(state["status"], "failed", state)
            self.assertEqual(state["outputs"], [])

    def test_live_log_lock_cancel_and_worker_loss(self):
        self.script("target.write_bytes(b'partial')\ntime.sleep(20)")
        run = self.start("crop", **self.body["params"])
        current = self.wait(run, marker="processing")
        self.assertEqual(current["status"], "running")
        with self.assertRaises(ConflictError):
            self.start("crop", **self.body["params"])
        self.jobs.cancel(self.tid, run["id"])
        state = self.wait(run)
        self.assertEqual(state["status"], "cancelled")
        self.assertEqual(state["outputs"], [])
        path = Path(state["log_path"]).parent / "state.json"
        # 终态原子发布后，后台进程可能仍在释放文件锁。先等它完全退出再模拟中断。
        with locked(path.parent / "worker.lock", grace=3):
            atomic_json(path, {**document(path), "status": "running"})
        self.assertEqual(self.jobs.history(self.tid)[0]["status"], "interrupted")


@unittest.skipUnless(PREFIX and not CommandJobs.disabled_reason(), "需要 ISIS 和系统写入隔离")
class RealCommandTests(CommandFixture):
    def test_real_isis_create_report_crop_edit_multifile_and_list(self):
        self.service.dependencies.configure({"prefix": PREFIX, "isisdata": DATA})
        make = self.execute("makecube", TO="source.cub", SAMPLES="64", LINES="64", BANDS="1", VALUE="7.25")
        image = self.register(make)
        source = Path(make["outputs"][0]["path"])
        self.assertEqual(self.jobs.results_directory(self.tid,make["id"]),source.parent)
        before = source.read_bytes()
        stats = self.execute("stats", FROM=image)
        self.assertEqual(stats["outputs"], [])
        self.assertIn("7.25", stats["log"])
        stats = self.execute("stats", FROM=image, TO="report.txt")
        self.assertIn("7.25", Path(stats["outputs"][0]["path"]).read_text())
        self.assertFalse(stats["outputs"][0]["importable"])
        cropped = self.execute("crop", FROM=image, TO="cropped.cub", NSAMPLES="32", NLINES="32")
        self.assertIn("32", cropped["log"])
        self.register(cropped)
        edited = self.execute("editlab", FROM=image, OPTIONS="ADDG", GRPNAME="Demo")
        self.assertIn(b"Demo", Path(edited["outputs"][0]["path"]).read_bytes())
        self.assertEqual(source.read_bytes(), before)
        both = self.register(self.execute("algebra", FROM=image, FROM2=image, TO="both.cub", OPERATOR="ADD"))
        self.assertIn("14.5", self.execute("stats", FROM=both)["log"])
        fft = self.execute("fft", FROM=image, MAGNITUDE="a.cub", PHASE="b.cub")
        self.assertEqual([f["name"] for f in fft["outputs"]], ["a.cub", "b.cub"])
        self.register(self.execute("cubeit", FROMLIST=[image, both], TO="pair.cub"))
