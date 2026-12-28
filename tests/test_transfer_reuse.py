"""跨清单、任务和下载批次复用已核实文件，始终在临时目录运行。"""

import hashlib
import json
import os
from unittest.mock import patch

from planetary_workbench import archive_files, online_search, transfer_worker
from planetary_workbench.domain import ValidationError
from planetary_workbench.service import WorkbenchService
from test_transfers import Body, FIXTURES, RAW, RAW_NAME, TransferFixture, xml_for


class ReuseTests(TransferFixture):
    def _paused_before_reuse(self):
        self.plan((RAW_NAME, "M013049982SE_hist.csv"))

        def pause(url, **kwargs):
            self.manager.action(self.tid, self.manager.list(self.tid)[0]["id"], "pause")
            return Body(url, RAW[:12000], total=len(RAW))

        paused = self.run_transfer(pause)
        self.assertEqual(paused["status"], "paused")
        part = next(self.output.parent.glob("*.part"))
        self.plan()
        other = self.run_transfer(lambda url, **kw: Body(url))
        self.assertEqual(other["status"], "completed")
        failed = self.run_transfer(lambda url, **kw: Body(url, b""), paused)
        self.assertEqual((failed["status"], failed["reused_count"]), ("failed", 1))
        self.assertEqual(failed["files"][0]["retained_bytes"], 12000)
        self.assertNotIn("retained_checkpoint", failed["files"][0])
        self.assertEqual(part.read_bytes(), RAW[:12000])
        return failed, part

    def test_reused_copy_moved_before_retry_keeps_own_checkpoint(self):
        failed, part = self._paused_before_reuse()
        self.service.inventory.refresh()
        rows = self.service.inventory.page(stage="复用前断点")["items"]
        self.assertEqual([(x["path"], x["protected"]) for x in rows], [(str(part), True)])
        self.assertEqual(self.service.inventory.page(stage="下载中")["matched"], 0)
        self.output.rename(self.root / "moved")

        def retry(url, headers, **kwargs):
            if url.endswith(".cub"):
                self.assertEqual(headers.get("Range"), "bytes=12000-")
                return Body(url, RAW[12000:], offset=12000)
            return Body(url, b"ID,COUNT\n1,1")

        done = self.run_transfer(retry, failed, "retry")
        self.assertEqual((done["status"], done["reused_count"]), ("completed", 0))
        self.assertNotIn("retained_bytes", done["files"][0])
        self.assertEqual(done["files"][0]["resumed_bytes"], 12000)
        self.assertFalse(part.exists())
        self.assertEqual(self.output.read_bytes(), RAW)
        self.assertEqual((self.root / "moved").read_bytes(), RAW)

    def test_reused_copy_moved_does_not_authorize_changed_checkpoint(self):
        failed, part = self._paused_before_reuse()
        self.output.rename(self.root / "moved")
        part.write_bytes(b"X" * 12000)
        retried = self.run_transfer(lambda url, **kw: Body(url, b"ID,COUNT\n1,1"), failed, "retry")
        self.assertEqual(retried["status"], "failed")
        self.assertIn("断点摘要不符", retried["error"])
        self.assertTrue(all(not call.args[0].endswith(".cub") for call in self.http.call_args_list))
        self.assertEqual(part.read_bytes(), b"X" * 12000)
        self.assertFalse(self.output.exists())

    def test_offline_verification_after_reuse_leaves_checkpoint_alone(self):
        failed, part = self._paused_before_reuse()
        done = self.run_transfer(lambda url, **kw: Body(url, b"ID,COUNT\n1,1"), failed, "retry")
        self.assertEqual(done["status"], "completed")
        self.output.rename(self.root / "moved")
        verified = self.run_transfer(AssertionError("离线复核不应补取"), done, "verify")
        self.assertEqual(verified["status"], "failed")
        self.http.assert_not_called()
        self.assertEqual(verified["files"][0]["retained_bytes"], 12000)
        self.assertEqual(part.read_bytes(), RAW[:12000])
        part.rename(self.root / "old-part")
        fresh = self.manager.get(self.tid, done["id"])
        self.assertNotIn("retained_bytes", fresh["files"][0])

    def switch_search(self, source):
        name = "ser_lroc.json" if source == "lroc_nac" else "ser_shadowcam.json"
        response = json.loads((FIXTURES / name).read_text())
        with patch.object(online_search, "fetch", return_value=(response, "fixture")):
            self.search = self.service.searches.search(
                self.tid, {"source": source, "use_region": False, "text": "M"}
            )
        self.sid = self.search["id"]

    def test_other_task_after_reopen_reuses_label_and_image_then_verifies_and_imports(self):
        self.plan(labels=True)
        first = self.run_transfer(lambda url, **k: Body(url, xml_for() if url.endswith(".xml") else RAW))
        self.assertEqual(first["reused_count"], 0)
        before = archive_files.attrs(self.output.stat())
        self.service = WorkbenchService(self.root / "state")
        self.manager = self.service.transfers
        self.tid = self.service.store.create_task({"name": "second"})["id"]
        self.switch_search("shadowcam")
        self.plan(labels=True)
        done = self.run_transfer(AssertionError("已核实的文件不应重新联网"))
        self.http.assert_not_called()
        self.assertEqual((done["status"], done["reused_count"], done["completed_count"]), ("completed", 2, 2))
        self.assertNotEqual(done["manifest_id"], first["manifest_id"])
        self.assertEqual(self.manager.list(self.tid)[0]["reused_count"], 2)
        self.assertEqual([v["verification"] for v in done["files"]], ["history_sha256", "pds4_md5"])
        self.assertEqual(archive_files.attrs(self.output.stat()), before)
        self.assertTrue(all(f["reused"] for f in done["files"]))
        verified = self.run_transfer(AssertionError("离线复核不联网"), done, "verify")
        self.http.assert_not_called()
        self.assertEqual((verified["status"], verified["reused_count"]), ("completed", 2))
        self.assertEqual(self.manager.import_images(self.tid, done["id"], self.service.catalog)["linked"], 1)

    def test_lroc_reused_raw_does_not_suppress_calibrated_file(self):
        self.switch_search("lroc_nac")
        product = next(f for f in self.search["items"] if f["product_id"].endswith(("RE", "RC")))
        self.search["items"] = [product]
        raw, calibrated = "M117027072RE.IMG", "M117027072RC.IMG"

        def image(url, **kwargs):
            return Body(url, b"PDS_VERSION_ID = PDS3\n" + url.encode())

        self.plan((raw,))
        self.assertEqual(self.run_transfer(image)["status"], "completed")
        self.plan((raw, calibrated))
        done = self.run_transfer(image)
        self.assertEqual((done["status"], done["reused_count"]), ("completed", 1))
        self.assertEqual(self.http.call_count, 1)
        self.assertTrue(self.http.call_args.args[0].endswith(calibrated))
        self.assertEqual([f["filename"] for f in done["files"] if f["reused"]], [raw])

    def test_corrupt_duplicate_never_overwritten_or_counted_and_other_items_continue(self):
        self.plan()
        self.run_transfer(lambda url, **k: Body(url))
        changed = RAW[:-1] + b"!"
        self.output.write_bytes(changed)
        other = "M013049982SE_hist.csv"
        self.plan((RAW_NAME, other))
        partial = self.run_transfer(lambda url, **k: Body(url, b"ID,COUNT\n1,1"))
        self.assertEqual((partial["status"], partial["completed_count"], partial["reused_count"]), ("failed", 1, 0))
        self.assertIn("SHA-256", partial["error"])
        self.assertEqual(self.http.call_count, 1)
        self.assertTrue(self.http.call_args.args[0].endswith(other))
        self.assertEqual(self.output.read_bytes(), changed)
        self.output.write_bytes(RAW)
        fixed = self.run_transfer(AssertionError("重试时两份已有文件均不必下载"), partial, "retry")
        self.http.assert_not_called()
        self.assertEqual((fixed["status"], fixed["reused_count"]), ("completed", 1))

    def test_size_mismatch_rejected_and_successes_of_interrupted_batch_reused(self):
        other = "M013049982SE_hist.csv"
        self.plan((RAW_NAME, other))
        self.output.parent.mkdir(parents=True)
        self.output.write_bytes(RAW[:75])
        failed = self.run_transfer(lambda url, **k: Body(url, b"ID,COUNT\n1,1"))
        self.assertEqual((failed["status"], failed["completed_count"]), ("failed", 1))
        self.output.rename(self.root / "old")
        self.plan((RAW_NAME, other))
        done = self.run_transfer(lambda url, **k: Body(url))
        self.assertEqual((done["status"], done["reused_count"]), ("completed", 1))
        self.assertEqual(self.http.call_count, 1)
        self.assertTrue(self.http.call_args.args[0].endswith(RAW_NAME))
        self.output.write_bytes(RAW[:-1])
        bad = self.run_transfer(AssertionError("不覆盖截断文件"))
        self.http.assert_not_called()
        self.assertIn("大小", bad["error"])
        self.assertEqual((bad["status"], bad["reused_count"]), ("failed", 1))
        self.assertEqual(self.output.read_bytes(), RAW[:-1])

    def test_without_history_approved_label_can_verify_data_but_name_size_or_bad_md5_cannot(self):
        self.plan(labels=True)
        self.output.parent.mkdir(parents=True)
        self.output.write_bytes(RAW)
        blocked = self.run_transfer(
            AssertionError("同名不覆盖"), payload=self.payload | {"file_ids": [self.file["id"]]}
        )
        self.http.assert_not_called()
        self.assertEqual((blocked["status"], blocked["reused_count"]), ("failed", 0))
        self.output.write_bytes(RAW[:-1] + b"!")
        blocked = self.run_transfer(lambda url, **k: Body(url, xml_for()))
        self.assertEqual(self.http.call_count, 1)
        self.assertTrue(self.http.call_args.args[0].endswith(".xml"))
        self.assertIn("MD5", blocked["error"])
        self.output.write_bytes(RAW)
        fixed = self.run_transfer(AssertionError("已核实的 XML 与实际文件匹配"), blocked, "retry")
        self.http.assert_not_called()
        self.assertEqual((fixed["status"], fixed["reused_count"]), ("completed", 1))
        self.assertEqual(fixed["files"][-1]["sha256"], hashlib.sha256(RAW).hexdigest())
        self.assertEqual(fixed["files"][-1]["verification"], "pds4_md5")

    def test_new_manifest_version_mismatch_different_target_and_symlink(self):
        self.plan()
        self.run_transfer(lambda url, **k: Body(url))
        different = self.run_transfer(
            lambda url, **k: Body(url), payload=self.payload | {"target_directory": str(self.root / "other")}
        )
        self.assertEqual((different["status"], different["reused_count"]), ("completed", 0))
        self.assertEqual(self.http.call_count, 1)
        new_version = {"etag": '"new"', "bytes": len(RAW)}
        with patch("planetary_workbench.download_manifest.check_file", return_value=new_version):
            cart = self.service.downloads.check(self.tid, self.sid)
        changed = self.service.downloads.create(
            self.tid, self.sid, {"target_directory": "", "expected_revision": cart["revision"]}
        )
        conflict = self.run_transfer(
            AssertionError("版本不符时不可覆盖"), payload=self.payload | {"manifest_id": changed["id"]}
        )
        self.http.assert_not_called()
        self.assertIn("版本", conflict["error"])
        self.output.rename(self.root / "origin")
        self.output.symlink_to(self.root / "origin")
        conflict = self.run_transfer(AssertionError("链接不可复用"))
        self.http.assert_not_called()
        self.assertEqual((conflict["status"], conflict["reused_count"]), ("failed", 0))
        self.assertTrue(self.output.is_symlink())

    def test_retry_of_older_batch_provides_the_latest_verified_version(self):
        self.plan()
        failed = self.run_transfer(lambda url, **k: Body(url, b"<html>error</html>"))
        self.assertEqual(failed["status"], "failed")
        newer = self.run_transfer(lambda url, **k: Body(url))
        self.assertEqual(newer["status"], "completed")
        self.output.rename(self.root / "first-version")
        changed = RAW[:-1] + b"!"
        recovered = self.run_transfer(lambda url, **k: Body(url, changed, etag='"second"'), failed, "retry")
        self.assertEqual(recovered["status"], "completed")
        report = self.service.local_files.scan(self.tid, self.sid, self.manifest["id"])
        self.assertEqual(report["candidates"][self.file["id"]][0]["basis"], "download_record")
        reused = self.run_transfer(AssertionError("复用刚刚成功重试的文件，不应联网"))
        self.http.assert_not_called()
        self.assertEqual((reused["status"], reused["reused_count"]), ("completed", 1))
        self.assertEqual(reused["files"][0]["sha256"], recovered["files"][0]["sha256"])
        self.assertEqual(self.output.read_bytes(), changed)

    def test_reuse_does_not_reset_smart_network_backoff(self):
        self.plan(labels=True)
        first = self.run_transfer(lambda url, **k: Body(url, xml_for() if url.endswith(".xml") else RAW))
        self.assertEqual(first["status"], "completed")
        with patch.object(transfer_worker.shutil, "which", return_value="aria2c"), \
                patch.object(transfer_worker.download_tuning.Tuning, "result") as tune:
            reused = self.run_transfer(AssertionError("只读复用"), payload=self.payload | {"engine": "aria2-auto"})
        self.assertEqual((reused["status"], reused["reused_count"]), ("completed", 2))
        tune.assert_not_called()
        self.http.assert_not_called()

    def test_replacement_during_hash_does_not_publish_success(self):
        self.plan()
        self.run_transfer(lambda url, **k: Body(url))
        original = transfer_worker.hash_stream

        def replace(*args):
            digest = original(*args)
            self.output.rename(self.root / "before")
            self.output.write_bytes(RAW)
            return digest

        with patch.object(transfer_worker, "hash_stream", replace):
            conflict = self.run_transfer(AssertionError("复核期间发生替换"))
        self.http.assert_not_called()
        self.assertEqual((conflict["status"], conflict["reused_count"]), ("failed", 0))

    def test_change_after_hash_cannot_be_registered_as_verified_content(self):
        self.plan()
        publish = archive_files.publish

        def sync_after_publish(*args):
            publish(*args)
            self.output.write_bytes(RAW + b"changed")

        with patch.object(archive_files, "publish", sync_after_publish):
            failed = self.run_transfer(lambda url, **kw: Body(url))
        self.assertEqual((failed["status"], failed["completed_count"]), ("failed", 0))
        self.assertNotIn("registration", failed["files"][0])
        with self.assertRaises(ValidationError):
            self.manager.import_images(self.tid, failed["id"], self.service.catalog)
        self.assertEqual(self.output.read_bytes(), RAW + b"changed")

        self.output.write_bytes(RAW)
        restored = self.run_transfer(AssertionError("核对恢复的文件时不联网"), failed)
        self.assertEqual(restored["status"], "completed")
        verify = transfer_worker.Transfer.verify

        def sync_after_check(*args):
            result = verify(*args)
            before = self.output.stat()
            self.output.write_bytes(RAW[:-1] + b"!")
            os.utime(self.output, ns=(before.st_atime_ns, before.st_mtime_ns + 2_000_000_000))
            return result

        with patch.object(transfer_worker.Transfer, "verify", sync_after_check):
            checked = self.run_transfer(AssertionError("离线复核不联网"), restored, "verify")
        self.http.assert_not_called()
        self.assertEqual(checked["status"], "failed")
        self.assertNotIn("registration", checked["files"][0])
        self.output.write_bytes(RAW)
        recovered = self.run_transfer(AssertionError("重试离线复核不联网"), checked, "retry")
        self.assertEqual((recovered["status"], recovered["files"][0]["registration"]), ("completed", "ready"))

    def test_metadata_change_allows_recheck_but_identical_size_replacement_does_not(self):
        self.plan()
        job = self.run_transfer(lambda url, **kw: Body(url))
        before = self.output.stat()
        os.utime(self.output, ns=(before.st_atime_ns, before.st_mtime_ns + 2_000_000_000))
        self.assertEqual(self.manager.get(self.tid, job["id"])["files"][0]["registration"], "changed")
        checked = self.run_transfer(AssertionError("仅修改时间变化，离线复核可恢复"), job, "verify")
        self.assertEqual((checked["status"], checked["files"][0]["registration"]), ("completed", "ready"))
        old = self.output.rename(self.root / "old")
        self.output.write_bytes(RAW)
        replacement = self.run_transfer(AssertionError("替换文件时不能联网"), checked, "verify")
        self.assertEqual(replacement["status"], "failed")
        self.assertNotIn("registration", replacement["files"][0])
        self.output.rename(self.root / "new")
        old.rename(self.output)
        fixed = self.run_transfer(AssertionError("恢复原文件后可以重试离线复核"), replacement, "retry")
        self.assertEqual(fixed["status"], "completed")
