"""Data-centre cleanup never touches the workstation's actual auxiliary directories."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from planetary_workbench import data_inventory, task_delete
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
