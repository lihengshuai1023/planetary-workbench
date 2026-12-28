"""所有中断、替换和清理实验均使用独立临时作业。"""
import errno
import fcntl
import json
import os
from pathlib import Path
from unittest.mock import Mock, patch
import subprocess
import sys
import tempfile
import time
import unittest
import uuid

from planetary_workbench import run_scratch
from planetary_workbench.auditstate import atomic_json
from planetary_workbench.data_cleanup import DataCleanup
from planetary_workbench.data_inventory import DataInventory, _key
from planetary_workbench.store import TaskStore


def lost(root, task, area="commands"):
    run = root / area / task / uuid.uuid4().hex
    run.mkdir(parents=True, mode=0o700)
    (run / "worker.lock").touch()
    atomic_json(run / run_scratch.PLANS[area], {"task_id": task, "steps": []})
    atomic_json(run / "state.json", dict(id=run.name, task_id=task, status="running"))
    for kind in ["pending", "results", "cache"]:
        (run / kind).mkdir()
        (run / kind / "keep.tif").write_bytes(b"important-" + kind.encode())
    returned = subprocess.run([sys.executable, "-B", "-c", """
import os, sys
from pathlib import Path
from planetary_workbench.run_scratch import workspace
with workspace(Path(sys.argv[1])) as (folder, lease):
    path = Path(folder) / "files" / "input-001.cub"
    path.parent.mkdir()
    path.write_bytes(b"IsisCube " + b"z" * 16384)
    print(path, flush=True)
    os._exit(23)
""", str(run)], cwd=Path(__file__).resolve().parents[1], timeout=12, stdout=subprocess.PIPE)
    assert returned.returncode == 23
    path = Path(returned.stdout.decode().strip())
    atomic_json(run / "state.json", dict(id=run.name, task_id=task, status="interrupted"))
    return run, path


class WriteFailureTests(unittest.TestCase):
    def test_distinguishes_quota_from_free_space(self):
        hint = run_scratch.storage_hint
        self.assertIn("配额", hint(OSError(errno.EDQUOT, "quota")))
        self.assertIn("配额", hint(tool_log="_tiffSeekProc: Disk quota exceeded."))
        self.assertIn("空间", hint(OSError(errno.ENOSPC, "full")))
        self.assertNotIn("配额", hint(tool_log="GDAL: No space left on device"))
        self.assertFalse(hint(OSError(errno.EACCES, "permission denied")))
        self.assertFalse(hint(tool_log="TIFFReadDirectory:Failed to read"))

    def test_production_preserves_failure_when_logging_exceeds_quota(self):
        from planetary_workbench.production_worker import Worker
        with tempfile.TemporaryDirectory() as root:
            worker = Worker.__new__(Worker)
            worker.run = Path(root)
            worker.state = {"attempt": 1, "hash": "test", "completed": [{"id": "camera-01"}]}
            worker.inputs = Mock(side_effect=OSError(errno.EDQUOT, "quota"))
            worker.log = Mock(side_effect=[None, OSError(errno.ENOSPC, "full")])
            with patch("planetary_workbench.production_worker.traceback.print_exc",
                       side_effect=OSError(errno.ENOSPC, "cannot log")):
                worker.run_pipeline()
            saved = json.loads((worker.run / "state.json").read_text())
            self.assertEqual(saved["status"], "failed")
            self.assertIn("配额", saved["error"])
            self.assertEqual(saved["completed"], [{"id": "camera-01"}])

    def test_command_preserves_space_error_when_log_is_full(self):
        from planetary_workbench.command_jobs import Worker
        with tempfile.TemporaryDirectory() as root:
            worker = Worker.__new__(Worker)
            worker.run = Path(root)
            worker.state = {"status": "queued"}
            worker.step_label = "检查"
            with patch("planetary_workbench.command_jobs.document", side_effect=OSError(errno.ENOSPC, "full")), \
                    patch("builtins.print", side_effect=OSError(errno.ENOSPC, "cannot log")):
                worker.run_command()
            saved = json.loads((worker.run / "state.json").read_text())
            self.assertEqual(saved["status"], "failed")
            self.assertIn("检查 · 磁盘空间", saved["message"])


class Scratch(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.store = TaskStore(self.root)
        self.task = self.store.create_task({"name":"旧作业"})["id"]
        self.inventory = DataInventory(self.store)
        self.cleanup = DataCleanup(self.inventory)
        self.run, self.path = lost(self.root, self.task)

    def scan(self):
        summary = self.inventory.refresh()
        self.assertTrue(summary["complete"], summary)
        return self.cleanup.recommendations()

    def preview(self):
        self.assertEqual([i["path"] for i in self.scan()["scratch"]], [str(self.path)])
        body = self.cleanup.preview({"ids":[_key(self.path)]})
        self.assertEqual(body["eligible_count"], 1, body)
        return {"token": body["token"], "confirm": True}

    def test_unmanaged_step_keeps_temporary_lifetime_and_no_cleanup_grant(self):
        target = self.root / "standalone"
        target.mkdir()
        with run_scratch.workspace(target) as (folder, lease):
            partial = Path(folder) / "intermediate.cub"
            partial.write_bytes(b"standalone")
            self.assertEqual(lease, ())
            self.assertIsNone(run_scratch.workspace_for(self.root, partial))
            self.assertFalse(run_scratch._marker(Path(folder)).exists())
        self.assertFalse(partial.exists())
        # An invalid managed area is not allowed to fall back to this mode.
        (self.run / "worker.lock").rename(self.run / "worker.old")
        with self.assertRaises(FileNotFoundError), run_scratch.workspace(self.run):
            self.fail("工作进程锁缺失")

    def test_confirm_selective_with_valid_lease_and_order(self):
        other, image = lost(self.root, self.task, "production")
        unowned = self.run / "working-abcdefgh"
        unowned.mkdir()
        (unowned / "user.txt").write_text("not ours")
        advice = self.scan()
        self.assertEqual(advice["count"], 0)
        self.assertEqual(advice["scratch_count"], 2)
        items = [i["id"] for i in advice["scratch"]]
        self.assertEqual(set(items), {_key(self.path), _key(image)})
        ids = items + [_key(unowned / "user.txt"), _key(other / "cache" / "keep.tif")]
        plan = self.cleanup.preview({"ids":ids})
        self.assertTrue(image.exists() and self.path.exists())
        self.assertEqual(plan["eligible_count"], 2, plan)
        report = self.cleanup.execute({"token":plan["token"], "confirm":True})
        self.assertEqual(report["removed_count"], 2, report)
        self.assertGreater(report["released_bytes"], 0)
        self.assertFalse(image.exists() or self.path.exists())
        for run in (self.run, other):
            for name in ("pending", "results", "cache"):
                self.assertTrue((run / name / "keep.tif").is_file())
        self.assertTrue((unowned / "user.txt").is_file())
        self.assertEqual(self.scan()["scratch_count"], 0)

    def test_lease_worker_and_file_lock_rechecked(self):
        for lock in (self.run / "worker.lock", run_scratch._marker(self.path.parents[1]), self.path):
            with self.subTest(lock=lock):
                payload = self.preview()
                with lock.open("rb") as stream:
                    fcntl.flock(stream, fcntl.LOCK_SH)
                    self.assertEqual(self.cleanup.execute(payload)["removed_count"], 0)
                self.assertTrue(self.path.exists())

    def test_manual_lock_and_new_template_after_preview(self):
        payload = self.preview()
        self.inventory.set_locked({"ids":[_key(self.path)],"locked":True})
        self.assertEqual(self.cleanup.execute(payload)["removed_count"], 0)
        self.inventory.set_locked({"ids":[_key(self.path)],"locked":False})
        payload = self.preview()
        from planetary_workbench.pipelines import edit
        recipe = {"title":"新方案","steps":[{"params":{"CSV_DIR":str(self.path.parent)}}]}
        edit(self.store, {"id":"","version":0,"recipe":recipe}, recipe)
        self.assertEqual(self.cleanup.execute(payload)["removed_count"], 0)
        self.assertEqual(self.scan()["scratch"], [])
        self.assertTrue(self.path.exists())

    def test_no_late_files_or_replacements(self):
        payload = self.preview()
        time.sleep(.01)
        self.path.write_text("replacement")
        self.path.with_name("late.tif").write_text("after")
        self.assertEqual(self.cleanup.execute(payload)["removed_count"], 0)
        self.assertEqual(self.scan()["scratch"], [])
        self.assertEqual(self.path.read_text(), "replacement")

    def test_no_links_or_changed_proof(self):
        payload = self.preview()
        marker = run_scratch._marker(self.path.parents[1])
        saved = marker.with_name("original")
        marker.rename(saved)
        marker.symlink_to(saved)
        self.assertEqual(self.cleanup.execute(payload)["removed_count"], 0)
        self.assertTrue(self.path.exists())
        self.assertEqual(self.scan()["scratch"], [])

    def test_normal_exit_temporaries_do_not_accumulate(self):
        initial = set(self.run.iterdir())
        with run_scratch.workspace(self.run) as (folder, fds):
            self.assertTrue(os.fstat(fds[0]))
            (Path(folder) / "scratch.tmp").write_text("a")
        self.assertEqual(set(self.run.iterdir()), initial)

