"""逐景登记只消费已发布的步骤。临时库不启动实算或联网。"""

from contextlib import ExitStack
from pathlib import Path
import json
import tempfile
import unittest
from unittest.mock import patch

from planetary_workbench import production, production_registration as registration
from planetary_workbench.archive_files import attrs
from planetary_workbench.auditstate import atomic_json, fingerprint
from planetary_workbench.domain import ConflictError, ValidationError
from planetary_workbench.production import digest, locked
from planetary_workbench.production_plan import build_steps
from planetary_workbench.service import WorkbenchService
from planetary_workbench.store import now
from planetary_workbench.workflow_follow import ensure
from test_production import shadow


class AutomaticRegistration(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.service = WorkbenchService(root / "任务库")
        self.tid = self.service.store.create_task({"name": "离线三景", "goal": "stereo_dem"})["id"]
        self.jobs = self.service.production
        self.catalog = self.service.catalog
        self.ensure = self.enterContext(patch("planetary_workbench.workflow_follow.ensure"))
        self.enterContext(patch.object(self.jobs, "_launch", side_effect=AssertionError("禁止启动实算")))
        self.rid = "1" * 32
        self.run = self.service.store.data_dir / "production" / self.tid / self.rid
        (self.run / "results").mkdir(parents=True)
        # 模拟计算一直持有名额和进程锁，避免 read_status 将活跃任务归为中断。
        self.compute_locks = self.enterContext(ExitStack())
        self.compute_locks.enter_context(locked(self.run.parents[1] / "production.lock"))
        self.compute_locks.enter_context(locked(self.run / "worker.lock"))
        images = []
        for i in range(3):
            scene = f"M01314280{i + 1}SE"
            path = shadow(root / f"{scene}-calibrated.cub", scene, raw=False)
            self.catalog.import_references(self.tid, {path: attrs(path.stat())})
            pid = next(r["id"] for r in self.catalog.references(self.tid) if r["path"] == str(path))
            images.append(dict(id=pid, product_id=scene, path=str(path), attrs=attrs(path.stat()),
                               level="calibrated", sensor="shadowcam", attached_camera=False))
        self.source = images[0]["id"]
        self.catalog.select_one(self.tid, self.source, True)
        self.steps = build_steps("camera", images)
        snapshot = dict(task_id=self.tid, revision=1, options=dict(mode="camera"), title="相机",
                        images=images, steps=self.steps)
        atomic_json(self.run / "snapshot.json", snapshot)
        self.state = dict(id=self.rid, task_id=self.tid, revision=1, count=len(self.steps), title="相机",
                          created_at=now(), updated_at=now(), hash=fingerprint(snapshot), attempt=1,
                          input_hashes={r["id"]: digest(Path(r["path"])) for r in images},
                          completed=[], status="running")
        self.save()

    def save(self, **changes):
        self.state.update(changes)
        atomic_json(self.run / "state.json", self.state)

    def publish(self, *, valid=8, bad_digest=False, **metadata):
        step = self.steps[len(self.state["completed"])]
        folder = self.run / "results" / step["id"]
        folder.mkdir()
        product = shadow(folder / "camera.cub", f"M01314280{step['index'] + 1}SE", raw=False)
        file = dict(role="product", name=product.name, attrs=attrs(product.stat()), size=product.stat().st_size,
                    sha256="0" * 64 if bad_digest else digest(product))
        report = dict(id=step["id"], kind=step["kind"], label=step["label"], files=[file],
                      inputs=self.state["input_hashes"], parents={}, plan_hash=self.state["hash"],
                      result=dict(raster=dict(width=3072, height=8, valid_pixels=valid), **metadata))
        atomic_json(folder / "step.json", report)
        self.state["completed"].append(report)
        self.save()
        return step["id"]

    def request(self, enabled=True, prior=None, **changes):
        body = dict(enabled=enabled, prior=prior, hash=self.state["hash"], attempt=self.state["attempt"])
        return registration.request(self.service, self.tid, self.rid, {**body, **changes})

    def detail(self):
        return self.jobs.detail(self.tid, self.rid)

    def menu(self):
        return self.jobs.list(self.tid)["items"][0]

    def advance(self, count):
        """按一景或多景轮询，主计算状态及其文件始终不应被登记更新。"""
        path = self.run / "state.json"
        original = (attrs(path.stat()), path.read_bytes())
        for _ in range(len(self.steps) + 2):
            pending = registration.pending(self.service)
            if not pending:
                break
            self.assertEqual(len(pending), 1)
            registration.advance(self.service, pending[0])
            status = self.detail()["auto_register"]
            if status["processed"] >= count and self.state["status"] == "running":
                break
        self.assertEqual((attrs(path.stat()), path.read_bytes()), original)
        self.assertFalse((self.run / "request.json").exists())
        result = self.detail()["auto_register"]
        self.assertEqual(result["processed"], count, result)
        return result

    def test_default_adds_each_scene_without_changing_original_selection(self):
        self.jobs.on_started(self.run, self.state)
        first = self.detail()["auto_register"]
        self.assertTrue(first["active"])
        self.ensure.assert_called_once_with(self.service)
        self.jobs.on_started(self.run, self.state)
        self.assertEqual(self.detail()["auto_register"]["receipt"], first["receipt"])
        step = self.publish()
        self.assertEqual(self.advance(1)["added"], 1)
        self.assertEqual(self.detail()["registered_steps"], [step])
        self.save(status="paused")
        self.advance(1)
        self.save(status="running", attempt=2, active_step="camera-02")
        self.jobs.on_started(self.run, self.state)
        self.assertNotEqual(self.detail()["auto_register"]["receipt"], first["receipt"])
        self.publish()
        self.save(status="succeeded")
        self.assertEqual(self.advance(2)["added"], 1)
        rows = self.catalog.list(self.tid)
        self.assertEqual(len(rows), 5)
        self.assertEqual([i["id"] for i in rows if i["selected"]], [self.source])

    def test_user_pause_of_automatic_registration_survives_retries(self):
        self.jobs.on_started(self.run, self.state)
        self.request(False, self.detail()["auto_register"]["receipt"])
        self.publish()
        self.save(attempt=2)
        self.jobs.on_started(self.run, self.state)
        self.assertFalse(registration.pending(self.service))
        self.assertNotIn("auto_register", self.detail())
        self.assertFalse(self.detail()["registered_steps"])
        self.assertTrue(self.request()["active"])

    def test_automatic_entry_excludes_trial_and_cannot_be_replayed(self):
        snapshot = json.loads((self.run / "snapshot.json").read_text())
        for option in ("trial", "trial_pairs"):
            sample = dict(snapshot, options=dict(snapshot["options"], **{option:{}}))
            atomic_json(self.run / "snapshot.json", sample)
            self.save(hash=fingerprint(sample))
            self.jobs.on_started(self.run, self.state)
            self.assertFalse(registration.pending(self.service))
        atomic_json(self.run / "snapshot.json", snapshot)
        self.save(hash=fingerprint(snapshot), attempt=2)
        self.jobs.on_started(self.run, self.state)
        self.assertEqual(registration.pending(self.service)[0]["attempt"], 2)
        self.jobs.on_started(self.run, dict(self.state,attempt=1))
        self.assertEqual(registration.pending(self.service)[0]["attempt"], 2)

    def test_running_backlog_new_steps_and_manual_registration(self):
        first = self.publish()
        known = self.jobs.register(self.tid, self.rid, first)["product_id"]
        self.catalog.select_one(self.tid, known, True)
        second = self.publish()
        self.assertNotIn("auto_register", self.menu())
        self.assertNotIn("auto_register", self.detail())
        self.assertFalse(registration.pending(self.service))
        started = self.request()
        self.assertTrue(started["active"])
        self.ensure.assert_called()
        self.assertEqual(self.menu()["auto_register"]["receipt"], started["receipt"])
        running = self.advance(2)
        self.assertTrue(running["active"])
        self.assertEqual(running["added"], 1)
        self.assertEqual(self.detail()["registered_steps"], [first, second])
        # 下一次轮询仍等计算，不重新导入已登记景。
        self.assertEqual(self.advance(2)["added"], 1)
        third = self.publish()
        self.save(status="succeeded")
        done = self.advance(3)
        self.assertEqual((done["status"], done["added"], done["failed"]), ("done", 2, 0))
        self.assertFalse(done["active"])
        self.assertFalse(registration.pending(self.service))
        self.assertEqual(self.detail()["registered_steps"], [first, second, third])
        self.assertEqual({r["id"] for r in self.catalog.references(self.tid) if r["selected"]},
                         {self.source, known})
        products = [p["metadata"]["production_source"] for p in self.catalog.list(self.tid)
                    if "production_source" in p["metadata"]]
        self.assertEqual({(p["run_id"], p["step"]) for p in products},
                         {(self.rid, s) for s in (first, second, third)})

    def test_unlink_is_not_undone_by_next_poll_or_reopen(self):
        self.publish()
        self.request()
        self.assertEqual(self.advance(1)["added"], 1)
        saved = next(row for row in self.catalog.references(self.tid)
                     if Path(row["path"]).is_relative_to(self.run))
        self.catalog.unlink(self.tid, [saved["id"]])
        self.service = WorkbenchService(self.service.store.data_dir)
        self.jobs = self.service.production
        self.assertEqual(self.advance(1)["added"], 1)
        self.assertEqual(self.detail()["registered_steps"], [])
        self.assertEqual(self.detail()["removed_steps"], [self.state["completed"][0]["id"]])
        second = self.publish()
        self.assertEqual(self.advance(2)["added"], 2)
        self.assertEqual(self.detail()["registered_steps"], [second])

    def test_workflow_waiter_does_not_reinsert_removed_result_after_reopen(self):
        from planetary_workbench import workflow_follow as follow
        from planetary_workbench.workflow_board import board
        selected = [r["id"] for r in self.catalog.references(self.tid)]
        self.catalog.mark_ids(self.tid, selected, True)
        self.jobs.on_started(self.run, self.state)
        first = self.publish()
        self.request(False, self.advance(1)["receipt"])
        saved = next(r for r in self.catalog.references(self.tid) if Path(r["path"]).is_relative_to(self.run))
        self.assertFalse(saved["selected"])
        hand = board(self.service, self.tid, {})["path"]["handoff"]
        self.assertTrue(hand and hand["pending"])
        item = follow.request(self.service, self.tid, dict(action="start", focus="auto", key=hand["key"],
                                                           prior=None, confirm=True))
        self.catalog.unlink(self.tid, [saved["id"]])
        self.publish()
        self.publish()
        self.save(status="succeeded")
        service = WorkbenchService(self.service.store.data_dir)
        record = board(service, self.tid, {})
        self.assertEqual(record["lineage"][0]["removed_cameras"], 1)
        self.assertIsNone(record["path"]["handoff"])
        self.assertEqual(self.detail()["removed_steps"], [first])
        follow.advance(service, item)
        response = follow.current(service, self.tid)
        self.assertEqual(response["status"], "blocked", response["message"])
        self.assertIn("移除", response["message"])
        self.assertFalse(self.detail()["registered_steps"])
        self.assertCountEqual([i["id"] for i in self.catalog.references(self.tid) if i["selected"]], selected)
        self.assertEqual(self.jobs.register(self.tid, self.rid, first)["product_id"], saved["id"])
        self.assertEqual(self.detail()["registered_steps"], [first])
        self.assertEqual(self.detail()["removed_steps"], [])
        self.assertNotIn("removed_cameras", board(service, self.tid, {})["lineage"][0])
        # The removal history cannot block normal reuse after an explicit restore.
        self.assertFalse(self.jobs.register(self.tid, self.rid, first, preserve_removals=True)["linked"])

    def test_foreground_camera_handoff_rechecks_unlink_in_write_transaction(self):
        first = self.publish()
        self.save(status="succeeded")
        peer = WorkbenchService(self.service.store.data_dir)
        original = self.catalog.import_references

        def unlink(*args, **kwargs):
            pid = peer.production.register(self.tid, self.rid, first)["product_id"]
            peer.catalog.unlink(self.tid, [pid])
            return original(*args, **kwargs)

        with patch.object(self.catalog, "import_references", side_effect=unlink):
            with self.assertRaisesRegex(ConflictError, "移除"):
                self.jobs.register(self.tid, self.rid, first, preserve_removals=True)
        self.assertFalse(self.detail()["registered_steps"])
        self.assertEqual(len(self.catalog.references(self.tid)), 3)

    def test_separate_registration_worker_finishes_without_ui_or_compute_slot(self):
        from planetary_workbench.compute_worker import wake
        first = self.publish()
        self.request()
        self.save(status="paused")
        root = self.service.store.data_dir
        wake(root, [], follow=True)
        with locked(root / "workflow-follow.lock", grace=8):
            result = self.detail()
            self.assertEqual(result["status"], "paused")
            self.assertEqual(result["auto_register"]["status"], "done")
            self.assertEqual(result["registered_steps"], [first])
            self.assertFalse(registration.pending(self.service))
            self.assertFalse((root / "dispatch.lock").exists())

    def test_other_window_unlinks_between_verification_and_commit(self):
        first = self.publish()
        self.request()
        peer = WorkbenchService(self.service.store.data_dir)
        original = self.catalog.import_references

        def unlink(*args, **kwargs):
            pid = peer.production.register(self.tid, self.rid, first)["product_id"]
            peer.catalog.unlink(self.tid, [pid])
            return original(*args, **kwargs)

        with patch.object(self.catalog, "import_references", side_effect=unlink) as add:
            registration.advance(self.service, registration.pending(self.service)[0])
            add.assert_called_once()
        self.assertFalse(self.detail()["registered_steps"])
        self.assertEqual(self.detail()["auto_register"]["added"], 0)

    def test_cancel_old_poll_and_stale_requests_cannot_claim_new_authorization(self):
        first = self.request()
        stale, = registration.pending(self.service)
        self.publish()
        off = self.request(False, first["receipt"])
        self.assertEqual(off["status"], "cancelled")
        self.assertFalse(off["active"])
        self.assertFalse(registration.pending(self.service))
        newer = self.request(prior=off["receipt"])
        self.assertNotEqual(first["receipt"], newer["receipt"])
        with self.assertRaises(ConflictError):
            self.request(False, first["receipt"])
        registration.advance(self.service, stale)
        self.assertEqual(self.detail()["auto_register"]["receipt"], newer["receipt"])
        self.assertFalse(self.detail()["registered_steps"])
        self.assertEqual(self.advance(1)["added"], 1)

    def test_cancel_during_digest_prevents_late_commit(self):
        self.publish()
        current = self.request()
        pending, = registration.pending(self.service)

        def cancel(path, *args, **kwargs):
            value = digest(path, *args, **kwargs)
            self.request(False, current["receipt"])
            return value

        with patch("planetary_workbench.production.digest", side_effect=cancel) as check:
            registration.advance(self.service, pending)
            check.assert_called_once()
        self.assertEqual(self.detail()["auto_register"]["status"], "cancelled")
        self.assertFalse(self.detail()["registered_steps"])
        self.assertFalse(registration.pending(self.service))
        self.assertEqual(self.detail()["status"], "running")

    def test_waiting_registration_protects_task_after_worker_releases_slot(self):
        self.request()
        self.publish()
        self.save(status="failed", error="合成计算异常")
        self.compute_locks.close()
        with self.assertRaisesRegex(ConflictError, "自动登记"):
            self.service.task_delete.preview(self.tid, {})
        self.advance(1)
        self.assertFalse(registration.pending(self.service))
        self.assertEqual(self.detail()["status"], "failed")
        self.assertEqual(self.detail()["error"], "合成计算异常")

    def test_invalid_and_empty_results_do_not_block_valid_sibling(self):
        self.request()
        wrong = self.publish(bad_digest=True)
        empty = self.publish(valid=0)
        good = self.publish()
        self.save(status="succeeded")
        report = self.advance(3)
        self.assertFalse(report["active"])
        self.assertEqual(report["failed"], 2)
        issues = {e["step"]: e["error"] for e in report["errors"]}
        self.assertIn("SHA-256", issues[wrong])
        self.assertIn("有效像元", issues[empty])
        brief = self.menu()["auto_register"]
        self.assertEqual((brief["processed"], brief["added"], brief["failed"]), (3, 1, 2))
        self.assertNotIn("errors", brief)
        self.assertEqual(report["added"], 1)
        self.assertEqual(self.detail()["registered_steps"], [good])
        self.assertEqual(self.detail()["status"], "succeeded")

    def test_failed_launcher_is_separate_and_authorization_can_be_retried(self):
        # 仅模拟登记进程启动失败，计算进程仍持有锁。
        first = self.publish()
        with patch("planetary_workbench.workflow_follow.wake", side_effect=OSError("模拟启动失败")):
            self.request()
            ensure(self.service)
        result = self.detail()
        blocked = result["auto_register"]
        self.assertEqual((result["status"], blocked["status"]), ("running", "blocked"))
        self.assertFalse(result["registered_steps"])
        self.request(prior=blocked["receipt"])
        self.advance(1)
        self.assertEqual(self.detail()["registered_steps"], [first])

    def test_separate_adjustment_candidate_and_replaced_file_not_auto_registered(self):
        adjustment = self.publish(camera_method="asp_translation")
        candidate = self.publish(candidate=True)
        missing = self.publish()
        (self.run / "results" / missing / "camera.cub").write_bytes(b"replaced")
        self.save(status="succeeded")
        self.request()
        result = self.advance(3)
        causes = {item["step"]: item["error"] for item in result["errors"]}
        self.assertIn("底片", causes[adjustment])
        self.assertIn("候选", causes[candidate])
        self.assertIn("变化", causes[missing])
        self.assertEqual((result["added"], result["failed"]), (0, 3))
        self.assertEqual(len(self.catalog.references(self.tid)), 3)

    def test_other_attempt_hash_and_task_are_not_authorized(self):
        other = self.service.store.create_task({"name": "其他任务"})["id"]
        with self.assertRaises((KeyError, ValidationError, ConflictError)):
            registration.request(self.service, other, self.rid, dict(
                enabled=True, prior=None, hash=self.state["hash"], attempt=1))
        with self.assertRaises(ConflictError):
            self.request(hash="0" * 64)
        with self.assertRaises(ConflictError):
            self.request(attempt=2)
        self.assertFalse(registration.pending(self.service))
        self.request()
        self.publish()
        self.save(attempt=2)
        item, = registration.pending(self.service)
        registration.advance(self.service, item)
        self.assertFalse(self.detail()["registered_steps"])
        self.assertFalse(self.catalog.references(other))
        self.assertFalse(registration.pending(self.service))

    def test_late_enable_cannot_overwrite_authorization_of_new_attempt(self):
        original = production.snapshot_for
        newer = {}

        def after_check(run, state):
            snapshot = original(run, state)
            if state["attempt"] == 1:
                # 旧请求已读取运行快照，尚未提交。另一窗口抢先重试并开启新一轮登记。
                self.save(attempt=2)
                newer.update(self.request())
            return snapshot

        with patch.object(production, "snapshot_for", side_effect=after_check):
            with self.assertRaises(ConflictError):
                self.request()
        self.assertEqual(self.detail()["auto_register"]["receipt"], newer["receipt"])
        self.assertEqual([r["attempt"] for r in registration.pending(self.service)], [2])

    def test_retry_waits_for_recheck_and_lost_worker_does_not_rewrite_state(self):
        first = self.publish()
        self.save(attempt=2, active_step=None)
        self.request()
        waiting = self.advance(0)
        self.assertTrue(waiting["active"])
        self.assertFalse(self.detail()["registered_steps"])
        self.save(active_step=self.steps[1]["id"])
        self.assertEqual(self.advance(1)["added"], 1)
        self.assertEqual(self.detail()["registered_steps"], [first])
        # 不主动调用 jobs.detail()，它本身会核实并标记进程意外退出。
        self.compute_locks.close()
        path = self.run / "state.json"
        original = (attrs(path.stat()), path.read_bytes())
        registration.advance(self.service, registration.pending(self.service)[0])
        self.assertFalse(registration.pending(self.service))
        self.assertEqual((attrs(path.stat()), path.read_bytes()), original)


if __name__ == "__main__":
    unittest.main()
