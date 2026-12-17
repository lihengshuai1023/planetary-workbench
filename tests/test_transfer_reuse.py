"""跨清单、任务和下载批次复用已核实文件，始终在临时目录运行。"""

import hashlib
import json
from unittest.mock import patch

from planetary_workbench import archive_files, online_search, transfer_worker
from planetary_workbench.service import WorkbenchService
from test_transfers import Body, FIXTURES, RAW, RAW_NAME, TransferFixture, xml_for


class ReuseTests(TransferFixture):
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
