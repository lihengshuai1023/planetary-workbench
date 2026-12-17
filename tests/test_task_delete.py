"""仅对临时工作区和模拟下载的 CUB/XML 执行任务删除、还原与清空。"""

import os
from datetime import UTC, datetime
from unittest.mock import patch

from planetary_workbench import task_delete, task_files
from planetary_workbench.domain import ConflictError, ValidationError
from planetary_workbench.production import locked
from planetary_workbench.service import WorkbenchService
import test_data_cleanup
from test_transfers import TransferFixture, Body, RAW, xml_for


class TaskDeleteTests(TransferFixture):
    def setUp(self):
        super().setUp()
        self.store = self.service.store
        self.other = self.store.create_task({"name": "另一个任务"})["id"]
        self.delete = self.service.task_delete
        self.enterContext(patch.dict(os.environ, ISISDATA=str(self.root / "test-isis-data")))
        self.plan(labels=True)
        self.job = self.run_transfer(lambda url, **kw: Body(url, xml_for() if url.endswith(".xml") else RAW))
        self.label = self.output.with_suffix(".xml")
        self.assertEqual(self.job["status"], "completed")

    def preview(self):
        return self.delete.preview(self.tid, {})

    def execute(self, *categories, plan=None):
        return self.delete.execute(self.tid, dict(token=(plan or self.preview())["token"],
                                                  confirm=True, categories=list(categories)))

    def test_unchecked_keeps_all_files_and_references_until_restored_across_restart(self):
        self.manager.import_images(self.tid, self.job["id"], self.service.catalog)
        original = self.store.get_task(self.tid)
        before = self.service.catalog.list(self.tid)
        old = self.preview()
        row = self.execute()
        self.assertEqual(row["moved_count"], 0)
        self.assertFalse(row["can_purge"])
        self.assertEqual(self.output.read_bytes(), RAW)
        self.assertEqual(self.label.read_bytes(), xml_for())
        self.assertFalse((self.output.parent / task_files.TRASH).exists())
        self.assertEqual([v["id"] for v in self.store.list_tasks()], [self.other])
        self.assertIn(original, self.store.list_tasks(include_deleted=True))
        with self.assertRaises(KeyError):
            self.store.get_task(self.tid)
        with self.assertRaises(KeyError):
            self.store.update_task(self.tid, dict(revision=1, task={"name": "rename"}, region=None))
        with self.assertRaises(KeyError):
            self.store.branch(self.tid, 1, "fork")
        with self.assertRaises(ConflictError):
            self.delete.purge(self.tid, dict(confirm=True, deleted_at=row["deleted_at"]))
        service = WorkbenchService(self.store.data_dir)
        other = service.task_delete
        self.assertEqual(other.history(), [row])
        other.restore(self.tid, {"confirm": True})
        self.assertEqual(service.store.get_task(self.tid), original)
        self.assertEqual(service.catalog.list(self.tid), before)
        self.assertEqual(other.history(), [])
        with self.assertRaises(ConflictError):
            self.execute("downloads", plan=old)

    def test_only_selected_type_and_only_unshared_files_are_moved(self):
        helper = test_data_cleanup.DataCleanupTests()
        helper.root = self.store.data_dir
        kernel = helper.kernel()
        shared = helper.kplo_kernel()
        self.service.inventory.record_use([shared, kernel], self.tid)
        self.service.inventory.record_use(shared, self.other)
        local = self.output.parent / "同目录自有影像.cub"
        local.write_bytes(b"local file")
        self.service.catalog.import_path(self.tid, str(local))
        self.delete.execute(self.other, dict(confirm=True, categories=[],
                                              token=self.delete.preview(self.other, {})["token"]))
        preview = self.preview()
        groups = {r["id"]: r for r in preview["categories"]}
        self.assertEqual(groups["local"]["count"], 0)
        self.assertEqual(groups["spice"]["count"], 1)
        self.assertEqual(groups["spice"]["protected_count"], 1)
        row = self.execute("spice", plan=preview)
        self.assertEqual(row["moved_count"], 1)
        self.assertFalse(kernel.exists())
        self.assertTrue(shared.exists())
        self.assertTrue(self.label.exists())
        self.assertEqual(self.output.read_bytes(), RAW)
        self.assertEqual(local.read_bytes(), b"local file")
        self.assertEqual(self.delete.restore(self.tid, dict(confirm=True))["restored_count"], 1)
        self.assertTrue(kernel.is_file())

    def test_cross_task_token_expiry_invalid_categories_and_dangerous_payloads(self):
        preview = self.preview()
        body = dict(confirm=True, token=preview["token"], categories=["downloads"])
        for extra in (dict(paths=[str(self.output)]), dict(confirm=1), dict(confirm=False),
                      dict(categories=["downloads", "downloads"]), dict(categories=["local"]),
                      dict(categories=["anything"]), dict(categories=[{}]), dict(categories="downloads")):
            with self.assertRaises(ValidationError):
                self.delete.execute(self.tid, body | extra)
        with self.assertRaises(ConflictError):
            self.delete.execute(self.other, body)
        with self.assertRaises(ConflictError):
            self.execute("downloads", plan=preview)
        plan = self.preview()
        ticket = self.delete.previews[plan["token"]]
        self.delete.previews[plan["token"]] = (*ticket[:2], datetime.min.replace(tzinfo=UTC), ticket[3])
        with self.assertRaises(ConflictError):
            self.execute("downloads", plan=plan)
        self.assertEqual(self.output.read_bytes(), RAW)
        self.assertEqual(len(self.store.list_tasks()), 2)

    def test_revalidate_revision_new_references_and_changed_file_after_preview(self):
        plan = self.preview()
        self.store.update_task(self.tid, dict(revision=1, task={"name": "renamed"}, region=None))
        with self.assertRaises(ConflictError):
            self.execute("downloads", plan=plan)
        plan = self.preview()
        self.output.write_bytes(b"modified")
        with self.assertRaises(ConflictError):
            self.execute("downloads", plan=plan)
        self.assertEqual(self.output.read_bytes(), b"modified")
        self.assertTrue(self.label.is_file())

    def test_sharing_changed_after_preview_blocks_move_even_if_sharer_is_archived(self):
        plan = self.preview()
        self.service.catalog.import_path(self.other, str(self.output))
        self.delete.execute(self.other, dict(confirm=True, categories=[],
                                              token=self.delete.preview(self.other, {})["token"]))
        with self.assertRaises(ConflictError):
            self.execute("downloads", plan=plan)
        self.assertEqual(self.output.read_bytes(), RAW)
        self.assertEqual(self.label.read_bytes(), xml_for())

    def test_in_progress_jobs_and_slots_block_before_and_after_preview(self):
        plan = self.preview()
        with self.manager.store.connection() as db:
            db.execute("UPDATE download_jobs SET status='running' WHERE id=?", (self.job["id"],))
        with self.assertRaises(ConflictError):
            self.preview()
        with self.assertRaises(ConflictError):
            self.execute(plan=plan)
        with self.manager.store.connection() as db:
            db.execute("UPDATE download_jobs SET status='completed' WHERE id=?", (self.job["id"],))
        for name in ("auxiliary.lock", "commands/slot.lock", "production/production.lock", "control/slot.lock"):
            lock = self.store.data_dir / name
            lock.parent.mkdir(exist_ok=True)
            with locked(lock), self.assertRaises(ConflictError):
                self.execute("downloads", plan=plan)
        self.service.auxiliary.jobs[self.tid] = {"status": "running"}
        with self.assertRaises(ConflictError):
            self.preview()
        self.assertEqual(self.output.read_bytes(), RAW)
        self.assertEqual(self.delete.history(), [])

    def test_partial_move_rollback_and_symlink_trap(self):
        move = task_delete._move
        def failing(entry, batch, *, restore=False):
            if not restore and entry["path"] == str(self.label):
                raise OSError("模拟第二个文件失败")
            return move(entry, batch, restore=restore)
        with patch.object(task_delete, "_move", side_effect=failing), self.assertRaises(ValidationError):
            self.execute("downloads")
        self.assertEqual(self.delete.history(), [])
        self.assertEqual(self.output.read_bytes(), RAW)
        self.assertTrue(self.label.is_file())
        preview = self.preview()
        self.assertEqual(preview["categories"][0]["count"], 2)
        folder = self.output.parent / task_files.TRASH
        folder.rename(self.root / "former-trash")
        trap = self.root / "trap"
        trap.mkdir()
        folder.symlink_to(trap, target_is_directory=True)
        with self.assertRaises((ConflictError, ValidationError)):
            self.execute("downloads", plan=preview)
        self.assertFalse(list(trap.iterdir()))
        self.assertEqual(self.output.read_bytes(), RAW)

    def test_no_overwrite_when_restoring_and_only_original_batch_can_be_purged(self):
        row = self.execute("downloads")
        self.assertFalse(self.output.exists())
        self.assertFalse(self.label.exists())
        self.assertEqual(row["moved_bytes"], len(RAW) + len(xml_for()))
        self.output.write_bytes(b"new download")
        with self.assertRaises(ConflictError):
            self.delete.restore(self.tid, {"confirm": True})
        self.assertEqual(self.output.read_bytes(), b"new download")
        self.assertFalse(self.label.exists())
        self.output.unlink()
        self.assertEqual(self.delete.restore(self.tid, {"confirm": True})["restored_count"], 2)
        self.assertEqual(self.output.read_bytes(), RAW)
        second = self.execute("downloads")
        self.assertEqual(second["moved_count"], 2)
        with self.assertRaises(ConflictError):
            self.delete.purge(self.tid, dict(confirm=True, deleted_at=row["deleted_at"]))
        with self.assertRaises(ValidationError):
            self.delete.purge(self.tid, dict(confirm=1, deleted_at=second["deleted_at"]))
        self.output.write_bytes(b"new download")
        target = next((self.output.parent / task_files.TRASH).rglob(self.output.name))
        other = target.parent / "not-in-archive"
        other.write_bytes(b"other")
        cleaned = self.delete.purge(self.tid, dict(confirm=True, deleted_at=second["deleted_at"]))
        self.assertEqual(cleaned["purged_count"], 2)
        self.assertEqual(cleaned["purged_bytes"], row["moved_bytes"])
        self.assertFalse(target.exists())
        self.assertEqual(other.read_bytes(), b"other")
        self.assertEqual(self.output.read_bytes(), b"new download")
        self.assertFalse(self.delete.history()[0]["can_purge"])
        restored = self.delete.restore(self.tid, dict(confirm=True))
        self.assertEqual(restored["restored_count"], 0)
        self.assertEqual(restored["purged_count"], 2)
        self.assertEqual(self.store.get_task(self.tid)["id"], self.tid)

    def test_restart_after_interrupted_move_can_only_restore_not_purge(self):
        move = task_delete._move

        def interrupt(entry, batch):
            if entry["path"] == str(self.label):
                raise KeyboardInterrupt()
            return move(entry, batch)

        with patch.object(task_delete, "_move", side_effect=interrupt), self.assertRaises(KeyboardInterrupt):
            self.execute("downloads")
        self.assertFalse(self.output.exists())
        self.assertEqual(self.label.read_bytes(), xml_for())
        reopened = WorkbenchService(self.store.data_dir).task_delete
        row, = reopened.history()
        self.assertFalse(row["can_purge"])
        with self.assertRaises(ConflictError):
            reopened.purge(self.tid, dict(confirm=True, deleted_at=row["deleted_at"]))
        restored = reopened.restore(self.tid, dict(confirm=True))
        self.assertEqual(restored["restored_count"], 1)
        self.assertEqual(self.output.read_bytes(), RAW)
        self.assertEqual(self.label.read_bytes(), xml_for())
        self.assertEqual(self.preview()["categories"][0]["count"], 2)

    def test_interrupted_purge_resumes_and_only_unlinks_still_verified_paths(self):
        row = self.execute("downloads")
        request = dict(confirm=True, deleted_at=row["deleted_at"])
        purge = task_delete._purge_file

        def interrupt(entry, batch):
            if entry["path"] == str(self.label):
                raise KeyboardInterrupt()
            purge(entry, batch)

        with patch.object(task_delete, "_purge_file", side_effect=interrupt), self.assertRaises(KeyboardInterrupt):
            self.delete.purge(self.tid, request)
        self.output.write_bytes(b"new download")
        reopened = WorkbenchService(self.store.data_dir).task_delete
        cleaned = reopened.purge(self.tid, request)
        self.assertEqual(cleaned["purged_count"], 2)
        self.assertFalse(list((self.output.parent / task_files.TRASH).rglob(self.label.name)))
        self.assertEqual(self.output.read_bytes(), b"new download")

    def test_refuse_to_purge_modified_trash_or_newly_referenced_files(self):
        row = self.execute("downloads")
        request = dict(confirm=True, deleted_at=row["deleted_at"])
        target = next((self.output.parent / task_files.TRASH).rglob(self.output.name))
        self.service.catalog.import_path(self.other, str(target))
        with self.assertRaises(ValidationError):
            self.delete.purge(self.tid, request)
        self.assertEqual(target.read_bytes(), RAW)
        target.write_bytes(b"changed")
        with self.assertRaises(ConflictError):
            self.delete.purge(self.tid, request)
        self.assertEqual(target.read_bytes(), b"changed")
        self.assertEqual(target.with_suffix(".xml").read_bytes(), xml_for())
