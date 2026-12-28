"""Data-centre cleanup never touches the workstation's actual auxiliary directories."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from planetary_workbench import data_inventory, task_delete, task_files
from planetary_workbench.domain import ValidationError, ConflictError
from planetary_workbench.service import WorkbenchService
from test_data_inventory import write


class KernelTrashTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.work = self.root / "state"
        self.service = WorkbenchService(self.work)
        self.tid = self.service.store.create_task({"name":"高程续算"})["id"]
        self.isis = self.root / "ISIS_DATA"
        write(self.work / "dependencies/profile.json", {"isisdata":str(self.isis)})
        self.base = write(self.isis / "base/kernels/spk/de405.bsp", b"DAF/SPK" + bytes(1200))
        self.ck = write(self.isis / "kplo/kernels/ck/kplo_sc_20230101_20230201_v03.bc", b"DAF/CK" + bytes(1024))
        self.spk = write(self.isis / "lro/kernels/spk/lrorg_2023001_2023006_v01.bsp", b"DAF/SPK" + bytes(1024))
        self.manager = self.service.kernel_trash
        self.inventory = self.service.inventory
        self.ckid = data_inventory._key(self.ck)
        self.selection = {"ids":[self.ckid]}
        self.assertTrue(self.inventory.refresh()["complete"])

    def pause(self):
        run = self.work / "production" / self.tid / ("a"*32)
        write(run / "snapshot.json", {"environment":{"isisdata":str(self.isis),"auxiliary":{"kplo/kernels/ck":{}}}})
        write(run / "state.json", {"status":"paused","completed":[]})
        return run

    def move(self):
        plan = self.manager.preview(self.selection)
        self.assertEqual(plan["eligible_count"],1)
        report = self.manager.move({"token":plan["token"],"confirm":True})
        self.assertEqual(report["trashed_count"],1)
        self.assertEqual(report["released_bytes"],0)
        self.assertFalse(self.ck.exists())
        return {"id":report["id"],"confirm":True}

    def test_separate_preview_confirm_move_restart_restore_and_purge(self):
        all_ids = {"ids":[r[0] for r in self.inventory.page(include_ids=True)["matches"]]}
        self.assertEqual(self.service.cleanup.preview(all_ids)["eligible_count"],0)
        self.assertEqual(self.manager.preview(all_ids)["eligible_count"],2)
        batch = self.move()
        self.assertEqual(self.inventory.page(cleanup="kernel")["matched"],1)
        new = WorkbenchService(self.work)
        self.assertEqual(new.cleanup.history()[0]["id"],batch["id"])
        self.assertEqual(new.kernel_trash.restore(batch)["restored_count"],1)
        self.assertTrue(self.ck.is_file())
        with self.assertRaises(ConflictError):
            new.kernel_trash.purge(batch)
        batch = self.move()
        report = self.manager.purge(batch)
        self.assertGreater(report["released_bytes"],0)
        self.assertEqual(report["removed_count"],1)
        self.assertTrue(self.base.is_file() and self.spk.is_file())
        self.assertFalse(self.ck.exists())
        with self.assertRaises(ConflictError):
            self.manager.restore(batch)

    def test_completed_directory_does_not_prevent_restoring_an_unused_kernel(self):
        run = self.pause()
        write(run / "state.json", {"status":"succeeded","completed":[]})
        self.inventory.refresh()
        self.assertEqual(self.manager.restore(self.move())["restored_count"],1)
        self.assertEqual(self.manager.purge(self.move())["removed_count"],1)

    def test_new_task_reference_blocks_purge_but_accepts_restoration(self):
        batch = self.move()
        with data_inventory._connection(self.inventory.path) as db:
            db.execute("INSERT INTO activity_tasks VALUES (?,?)",(self.ckid,self.tid))
        self.assertEqual(self.manager.purge(batch)["removed_count"],0)
        self.assertEqual(self.manager.restore(batch)["restored_count"],1)
        self.assertTrue(self.ck.exists())

    def test_directory_dependency_overrides_manual_unlock_and_blocks_pending_move(self):
        plan = self.manager.preview(self.selection)
        self.pause()
        report = self.manager.move({"token":plan["token"],"confirm":True})
        self.assertEqual(report["skipped_count"],1)
        self.assertTrue(self.ck.is_file())
        self.inventory.set_locked({**self.selection,"locked":True})
        self.assertEqual(self.inventory.page(cleanup="locked")["matched"],1)
        self.inventory.set_locked({**self.selection,"locked":False})
        retired = self.inventory.page(instrument="ShadowCam",cleanup="protected",include_ids=True)
        self.assertEqual(retired["matches"],[(self.ckid,"protected")])
        self.assertIn("高程续算",retired["items"][0]["cleanup_hint"])
        link, = retired["items"][0]["resume_links"]
        self.assertEqual((link["task_id"],link["run_id"]),(self.tid,"a"*32))
        self.assertIn("已暂停",self.service.cleanup.preview(self.selection)["items"][0]["reason"])
        self.assertEqual(self.manager.preview(self.selection)["eligible_count"],0)
        self.assertEqual(self.inventory.page(cleanup="kernel")["matched"],1)

    def test_races_protections_and_invalid_header(self):
        for action in ("lock","usage","write"):
            plan = self.manager.preview(self.selection)
            if action=="lock":
                self.inventory.set_locked({**self.selection,"locked":True})
            elif action=="usage":
                self.inventory.record_use([self.ck])
            else:
                self.ck.write_bytes(b"wrong file")
            payload = {"token":plan["token"],"confirm":True}
            self.assertEqual(self.manager.move(payload)["trashed_count"],0)
            self.assertTrue(self.ck.exists())
            with self.assertRaises(ConflictError):
                self.manager.move(payload)
            self.inventory.set_locked({**self.selection,"locked":False})
        self.assertEqual(self.manager.preview(self.selection)["eligible_count"],0)
        self.ck.write_bytes(b"DAF/CK")
        os.link(self.ck, self.root / "other")
        self.inventory.refresh()
        self.assertEqual(self.manager.preview(self.selection)["eligible_count"],0)

    def test_no_overwrite_or_purge_of_replaced_trash(self):
        batch = self.move()
        self.ck.write_bytes(b"new")
        report = self.manager.restore(batch)
        self.assertEqual(report["trashed_count"],1)
        self.assertEqual(self.ck.read_bytes(),b"new")
        _, location = task_delete._paths(report["items"][0],batch["id"])
        location.write_bytes(b"unrelated")
        self.assertEqual(self.manager.purge(batch)["removed_count"],0)
        self.assertEqual(location.read_bytes(),b"unrelated")

    def test_interruption_can_only_restore(self):
        plan = self.manager.preview(self.selection)
        with patch("planetary_workbench.data_kernel_trash._save",side_effect=RuntimeError("interrupted")):
            with self.assertRaises(RuntimeError):
                self.manager.move({"token":plan["token"],"confirm":True})
        self.assertFalse(self.ck.exists())
        new = WorkbenchService(self.work)
        batch = {"id":new.cleanup.history()[0]["id"],"confirm":True}
        with self.assertRaises(ValidationError):
            new.kernel_trash.purge(batch)
        self.assertEqual(new.kernel_trash.restore(batch)["restored_count"],1)
        self.assertTrue(self.ck.is_file())

    def test_interrupted_move_with_failed_undo_keeps_a_restore_receipt(self):
        plan = self.manager.preview({"ids": [self.ckid, data_inventory._key(self.spk)]})
        rename = task_delete._rename

        def no_undo(source, dest, name):
            if name == self.ck.name and not self.ck.exists():
                raise OSError("还原位置暂不可用")
            return rename(source, dest, name)

        with patch.object(task_delete, "_rename", side_effect=no_undo), \
                patch.object(os, "fsync", side_effect=OSError("目录同步中断")):
            receipt = self.manager.move({"token": plan["token"], "confirm": True})
        self.assertFalse(self.ck.exists())
        self.assertTrue(self.spk.exists())
        self.assertEqual((receipt["status"], receipt["skipped_count"]), ("running", 1))
        pending, = [item for item in receipt["items"] if item["status"] == "pending"]
        self.assertIn("还原", pending["reason"])
        self.assertTrue(all("_rollback" not in item for item in receipt["items"]))
        args = {"id": receipt["id"], "confirm": True}
        restarted = WorkbenchService(self.work).kernel_trash
        with self.assertRaises(ValidationError):
            restarted.purge(args)
        self.ck.write_bytes(b"new file")
        self.assertEqual(restarted.restore(args)["restored_count"], 0)
        self.assertEqual(self.ck.read_bytes(), b"new file")
        self.ck.rename(self.root / "new-file")
        restored = restarted.restore(args)
        self.assertEqual((restored["status"], restored["restored_count"]), ("completed", 1))
        self.assertEqual(self.ck.read_bytes(), b"DAF/CK" + bytes(1024))

    def test_restore_sync_failure_allows_retry_only_for_verified_rollback(self):
        args = self.move()
        with patch.object(os, "fsync", side_effect=OSError("目录同步中断")):
            failed = self.manager.restore(args)
        self.assertEqual((failed["restored_count"], failed["trashed_count"]), (0, 1))
        self.assertNotIn("_rollback", failed["items"][0])
        self.assertFalse(self.ck.exists())
        restarted = WorkbenchService(self.work).kernel_trash
        self.assertEqual(restarted.restore(args)["restored_count"], 1)
        self.assertEqual(self.ck.read_bytes(), b"DAF/CK" + bytes(1024))
        args = self.move()
        with patch.object(os, "fsync", side_effect=OSError("目录同步中断")):
            failed = self.manager.restore(args)
        _, stored = task_delete._paths(failed["items"][0], args["id"])
        replacement = self.root / "unrelated"
        replacement.write_bytes(stored.read_bytes())
        replacement.replace(stored)
        self.assertEqual(restarted.restore(args)["restored_count"], 0)
        self.assertEqual(restarted.purge(args)["removed_count"], 0)
        self.assertFalse(self.ck.exists())
        self.assertTrue(stored.exists())

    def test_aborted_restore_must_be_reconciled_before_any_permanent_cleanup(self):
        args = self.move()
        rename = task_delete._rename

        def no_undo(source, dest, name):
            if self.ck.exists():
                raise OSError("回收目录临时不可写")
            return rename(source, dest, name)

        with patch.object(task_delete, "_rename", side_effect=no_undo), \
                patch.object(os, "fsync", side_effect=OSError("目录同步中断")):
            failed = self.manager.restore(args)
        self.assertEqual(failed["status"], "running")
        self.assertEqual(self.ck.read_bytes(), b"DAF/CK" + bytes(1024))
        restarted = WorkbenchService(self.work).kernel_trash
        with self.assertRaises(ValidationError):
            restarted.purge(args)
        settled = restarted.restore(args)
        self.assertEqual((settled["restored_count"], settled["released_bytes"]), (1, 0))

    def test_purge_reports_unlinked_item_when_sync_fails_after_unlink(self):
        args = self.move()
        with patch.object(os, "fsync", side_effect=OSError("目录同步中断")):
            report = self.manager.purge(args)
        self.assertEqual((report["removed_count"], report["trashed_count"]), (1, 0))
        self.assertIn("同步", report["items"][0]["reason"])
        self.assertNotIn("_purged", report["items"][0])
        self.assertEqual(report["released_bytes"], 0)
        with self.assertRaises(ConflictError):
            WorkbenchService(self.work).kernel_trash.restore(args)

    def test_purge_rollback_keeps_authenticated_file_restorable(self):
        args = self.move()
        unlink = os.unlink
        calls = 0

        def cannot_remove(name, **kwargs):
            nonlocal calls
            if name == self.ck.name:
                calls += 1
                if calls == 1:
                    raise OSError("临时无法清除")
            return unlink(name, **kwargs)

        with patch.object(os, "unlink", side_effect=cannot_remove):
            report = self.manager.purge(args)
        self.assertEqual((report["removed_count"], report["trashed_count"]), (0, 1))
        self.assertNotIn("_rollback", report["items"][0])
        restored = WorkbenchService(self.work).kernel_trash.restore(args)
        self.assertEqual(restored["restored_count"], 1)
        self.assertEqual(self.ck.read_bytes(), b"DAF/CK" + bytes(1024))

    def test_expired_token_and_post_move_index_failure(self):
        plan = self.manager.preview(self.selection)
        args = {"token": plan["token"], "confirm": True}
        with patch("planetary_workbench.data_kernel_trash.time.monotonic", return_value=float("inf")):
            with self.assertRaisesRegex(ConflictError, "失效"):
                self.manager.move(args)
        self.assertTrue(self.ck.exists())
        self.assertEqual(self.service.cleanup.history(), [])
        args["token"] = self.manager.preview(self.selection)["token"]
        with patch.object(self.inventory, "refresh", side_effect=OSError("索引不可写")):
            receipt = self.manager.move(args)
        self.assertEqual(receipt["trashed_count"], 1)
        self.assertIn("索引不可写", receipt["refresh_warning"])
        self.assertFalse(self.ck.exists())
        self.assertEqual(self.manager.restore({"id": receipt["id"], "confirm": True})["restored_count"], 1)

    def test_interrupted_move_preserves_new_names_and_restores_independent_files(self):
        plan = self.manager.preview({"ids": [self.ckid, data_inventory._key(self.spk)]})
        with patch("planetary_workbench.data_kernel_trash._save", side_effect=RuntimeError("interrupted")):
            with self.assertRaises(RuntimeError):
                self.manager.move({"token": plan["token"], "confirm": True})
        self.ck.write_bytes(b"unrelated content")
        new = WorkbenchService(self.work)
        batch = {"id": new.cleanup.history()[0]["id"], "confirm": True}
        receipt = new.kernel_trash.restore(batch)
        self.assertEqual((receipt["restored_count"], receipt["trashed_count"]), (1, 1))
        self.assertTrue(self.spk.is_file())
        self.assertEqual(self.ck.read_bytes(), b"unrelated content")
        self.ck.rename(self.root/"unrelated")
        self.assertEqual(new.kernel_trash.restore(batch)["restored_count"], 2)
        self.assertTrue(self.ck.read_bytes().startswith(b"DAF/CK"))

    def test_interrupted_restore_reconciles_only_the_actual_original(self):
        batch = self.move()
        with patch("planetary_workbench.data_kernel_trash._save", side_effect=RuntimeError("interrupted")):
            with self.assertRaises(RuntimeError):
                self.manager.restore(batch)
        new = WorkbenchService(self.work)
        saved = self.ck.rename(self.root/"saved")
        self.ck.write_bytes(saved.read_bytes())
        self.assertEqual(new.kernel_trash.restore(batch)["restored_count"], 0)
        self.ck.rename(self.root/"duplicate")
        saved.rename(self.ck)
        receipt = new.kernel_trash.restore(batch)
        self.assertEqual((receipt["restored_count"], receipt["trashed_count"]), (1, 0))
        self.assertEqual(receipt["released_bytes"], 0)
        with self.assertRaises(ConflictError):
            new.kernel_trash.purge(batch)

    def test_interrupted_purge_does_not_count_missing_files_as_released(self):
        batch = self.move()
        with patch("planetary_workbench.data_kernel_trash._save", side_effect=RuntimeError("interrupted")):
            with self.assertRaises(RuntimeError):
                self.manager.purge(batch)
        receipt = WorkbenchService(self.work).kernel_trash.purge(batch)
        self.assertEqual((receipt["removed_count"], receipt["trashed_count"], receipt["released_bytes"]), (0, 0, 0))
        self.assertEqual(receipt["skipped_count"], 1)
        self.assertIn("无法核实", receipt["items"][0]["reason"])

    def test_unavailable_batch_can_be_retried(self):
        batch = self.move()
        item = self.service.cleanup.history(batch["id"])["items"][0]
        _, trash = task_delete._paths(item, batch["id"])
        moved = trash.parent.rename(self.root/"offline")
        receipt = self.manager.restore(batch)
        self.assertEqual((receipt["trashed_count"], receipt["restored_count"]), (1, 0))
        moved.rename(trash.parent)
        self.assertEqual(self.manager.restore(batch)["restored_count"], 1)

    def test_preview_selection_and_cross_action_confirmations(self):
        with self.assertRaises(ValidationError):
            self.manager.preview(dict(path=str(self.ck)))
        plan = self.manager.preview(self.selection)
        for wrong in ({"token":plan["token"]},{"token":plan["token"],"confirm":1},
                      {"token":plan["token"],"confirm":True,"ids":[self.ckid]}):
            with self.assertRaises(ValidationError):
                self.manager.move(wrong)
        with self.assertRaises(ConflictError):
            self.service.cleanup.execute({"token":plan["token"],"confirm":True})
        self.assertTrue(self.ck.is_file())

    def interrupt_purge(self, *, crash=False):
        args = self.move()
        unlink = os.unlink

        def cannot_remove(name, **kwargs):
            if name == self.ck.name:
                if crash:
                    raise KeyboardInterrupt
                raise OSError("文件清除中断")
            return unlink(name, **kwargs)

        with patch.object(os, "unlink", side_effect=cannot_remove), \
                patch.object(os, "link", side_effect=OSError("撤销失败")):
            if crash:
                with self.assertRaises(KeyboardInterrupt):
                    self.manager.purge(args)
            else:
                receipt = self.manager.purge(args)
                self.assertEqual((receipt["status"], receipt["removed_count"], receipt["released_bytes"]),
                                 ("running", 0, 0))
        item = self.service.cleanup.history(args["id"])["items"][0]
        folder = self.ck.parent / task_files.TRASH / args["id"]
        path, = folder.glob(".cleanup-*/" + self.ck.name)
        self.assertEqual(path.read_bytes(), b"DAF/CK" + bytes(1024))
        self.assertNotIn("_rollback", item)
        return args, path

    def test_interrupted_purge_rechecks_temporary_locations_before_counting_missing(self):
        args, path = self.interrupt_purge(crash=True)
        restarted = WorkbenchService(self.work).kernel_trash
        receipt = restarted.purge(args)
        self.assertEqual((receipt["status"], receipt["skipped_count"], receipt["released_bytes"]),
                         ("running", 0, 0))
        self.assertIn("还原", receipt["items"][0]["reason"])
        with self.assertRaises(ValidationError):
            restarted.purge(args)
        self.ck.write_bytes(b"other")
        blocked = restarted.restore(args)
        self.assertEqual((blocked["restored_count"], blocked["status"]), (0, "running"))
        self.assertTrue(path.exists())
        self.assertEqual(self.ck.read_bytes(), b"other")
        self.ck.rename(self.root / "other")
        with patch.object(os, "fsync", side_effect=OSError("同步未完成")):
            self.assertEqual(restarted.restore(args)["restored_count"], 0)
        self.assertTrue(path.exists())
        self.assertFalse(self.ck.exists())
        self.assertEqual(WorkbenchService(self.work).kernel_trash.restore(args)["restored_count"], 1)
        self.assertEqual(self.ck.read_bytes(), b"DAF/CK" + bytes(1024))

    def test_isolated_kernel_keeps_receipt_until_exact_item_can_be_reviewed(self):
        args, path = self.interrupt_purge()
        restarted = WorkbenchService(self.work).kernel_trash
        with self.assertRaises(ValidationError):
            restarted.purge(args)
        saved = path.rename(self.root / "different")
        missing = restarted.restore(args)
        self.assertEqual((missing["status"], missing["skipped_count"]), ("running", 0))
        path.symlink_to(saved)
        self.assertEqual(restarted.restore(args)["restored_count"], 0)
        path.unlink()
        path.write_bytes(saved.read_bytes())
        self.assertEqual(restarted.restore(args)["restored_count"], 0)
        self.assertFalse(self.ck.exists())
        self.assertTrue(saved.exists() and path.exists())

    def test_recover_only_one_kernel_and_preserve_other_isolated_items(self):
        args, path = self.interrupt_purge()
        unrelated = path.parent.parent / (".cleanup-" + "7"*32) / self.spk.name
        unrelated.parent.mkdir()
        unrelated.write_bytes(b"unrelated")
        new = WorkbenchService(self.work)
        touched = new.inventory
        touched.refresh()
        key = data_inventory._key(path)
        with data_inventory._connection(touched.path) as db:
            db.execute("INSERT INTO activity_tasks VALUES (?,?)", (key,self.tid))
        self.assertEqual(new.kernel_trash.restore(args)["restored_count"], 0)
        self.assertTrue(path.exists())
        with data_inventory._connection(touched.path) as db:
            db.execute("DELETE FROM activity_tasks WHERE id=? AND task_id=?", (key,self.tid))
        receipt = new.kernel_trash.restore(args)
        self.assertEqual((receipt["restored_count"], receipt["removed_count"], receipt["released_bytes"]),
                         (1, 0, 0))
        self.assertEqual(self.ck.read_bytes(), b"DAF/CK" + bytes(1024))
        self.assertEqual(unrelated.read_bytes(), b"unrelated")
