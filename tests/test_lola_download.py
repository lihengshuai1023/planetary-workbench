"""只使用临时目录、微型模拟 IMG 数据及替代的 GDAL 转换器。"""

import hashlib
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from planetary_workbench import lola_catalog, lola_download, reference_import
from planetary_workbench.domain import ConflictError, ValidationError
from planetary_workbench.service import WorkbenchService
from test_transfers import Body


DATA = b"\x02\x00" * 12
TIFF = b"simulated elevation"
URL = "https://pds-geosciences.wustl.edu/lro/lro-l-lola-3-rdr-v1/lrolol_1xxx/data/lola_gdr/cylindrical/img/ldem_128.img"
ROW = dict(id="LDEM_128", url=URL, bytes=len(DATA), width=4, height=3)
PRODUCT = dict(ROW, label="PDS sample label", scale=0.5, offset=0, label_url=URL[:-3]+"lbl")


class LolaDownloadsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.service = WorkbenchService(self.root / "state")
        self.manager = self.service.lola
        task = self.service.store.create_task({"name": "模拟地形"})
        self.tid = task["id"]
        self.saved = self.service.store.update_task(self.tid, {
            "revision": task["revision"], "task": {"name": task["name"]},
            "bounds": dict(west=-4, east=5, south=-70, north=-65),
        })
        self.folder = self.root / "地形 01"
        self.payload = dict(revision=self.saved["revision"], product_id="LDEM_128", directory=str(self.folder))
        self.tif = self.folder / "LDEM_128.tif"
        self.record = self.folder / "LDEM_128.lola.json"
        self.candidate = self.enterContext(patch.object(lola_catalog, "candidate", return_value=ROW))
        self.product = self.enterContext(patch.object(lola_catalog, "product", return_value=PRODUCT))
        self.environment = self.enterContext(patch.object(reference_import, "check_lola_environment"))
        self.convert = self.enterContext(patch.object(reference_import, "convert_lola", side_effect=self.convert_fixture))
        self.ingest = self.enterContext(patch.object(reference_import, "import_dem", return_value={"candidate":True}))
        self.http = self.enterContext(patch.object(lola_download, "request", return_value=Body(URL, DATA)))
        self.addCleanup(self.manager.close)

    def convert_fixture(self, service, product, src, dst, stopped):
        self.assertIs(service, self.service)
        self.assertEqual(product, PRODUCT)
        self.assertEqual(src.read_bytes(), DATA)
        self.assertFalse(stopped())
        self.assertFalse(dst.exists())
        dst.write_bytes(TIFF)

    def wait(self):
        job = self.manager.jobs[self.tid]
        job.thread.join(5)
        status = self.manager.status(self.tid)
        self.assertFalse(status["running"])
        return status

    def execute(self):
        self.manager.start(self.tid, self.payload)
        return self.wait()

    def test_conversion_reuse_and_tampering(self):
        self.assertEqual(self.manager.status(self.tid), {"running":False})
        result = self.execute()
        self.assertNotIn("error", result)
        self.assertEqual(result["received"], len(DATA))
        self.assertEqual(result["total"], len(DATA))
        self.assertTrue(result["candidate"]["candidate"])
        self.assertFalse(result["reused"])
        self.candidate.assert_called_with(self.saved["region"], ROW["id"])
        self.product.assert_called_with(self.saved["region"], ROW["id"])
        self.ingest.assert_called_once_with(self.service, self.tid, str(self.tif))
        self.assertEqual(self.tif.read_bytes(), TIFF)
        self.assertEqual(set(self.folder.iterdir()), {self.tif,self.record})
        metadata = json.loads(self.record.read_text())
        self.assertEqual(metadata["source_sha256"], hashlib.sha256(DATA).hexdigest())
        self.assertEqual(metadata["tiff_sha256"], hashlib.sha256(TIFF).hexdigest())
        self.assertEqual(metadata["product"], PRODUCT)
        self.assertTrue(self.execute()["reused"])
        self.tif.write_bytes(b"!" * len(TIFF))
        self.assertIn("同名文件", self.execute()["error"])
        self.assertEqual(self.tif.read_bytes(), b"!" * len(TIFF))
        self.assertEqual(self.ingest.call_count, 2)
        self.convert.assert_called_once()
        self.http.assert_called_once()
        self.assertEqual(self.saved, self.service.store.get_task(self.tid))

    def test_invalid_scope_and_destination(self):
        for update in ({"url":URL}, {"directory":"../bad"}, {"revision":True},
                       {"product_id":"../LDEM_4"}, {"directory":"/tmp/../var"}):
            with self.assertRaises(ValidationError):
                self.manager.start(self.tid, {**self.payload, **update})
        with self.assertRaises(ConflictError):
            self.manager.start(self.tid, {**self.payload, "revision":self.saved["revision"]-1})
        self.folder.symlink_to(self.root, target_is_directory=True)
        self.assertIn("error", self.execute())
        self.http.assert_not_called()

    def test_default_destination_and_gdal_preflight(self):
        self.payload["directory"] = ""
        self.environment.side_effect = ValidationError("缺少 GDAL")
        self.assertIn("GDAL", self.execute()["error"])
        self.http.assert_not_called()
        self.environment.side_effect = None
        result = self.execute()
        self.assertEqual(Path(result["path"]), self.root / "state/reference-dem/LOLA/LDEM_128.tif")
        self.assertTrue(Path(result["path"]).is_file())

    def test_no_overwrite_or_out_of_space_download(self):
        self.folder.mkdir()
        self.tif.write_bytes(b"existing")
        self.assertIn("同名文件", self.execute()["error"])
        self.assertEqual(self.tif.read_bytes(), b"existing")
        self.payload["directory"] = ""
        with patch.object(lola_download.os, "fstatvfs") as space:
            space.return_value.f_bavail = 0
            space.return_value.f_frsize = 4096
            self.assertIn("磁盘空间", self.execute()["error"])
        self.http.assert_not_called()

    def test_wrong_response_or_mismatched_label_never_published(self):
        self.product.return_value = dict(PRODUCT, url="https://example.org/path.img")
        self.assertIn("不一致", self.execute()["error"])
        self.http.assert_not_called()
        self.product.return_value = PRODUCT
        for body in (Body(URL, DATA[:-1], total=len(DATA)), Body(URL, DATA+b"!", total=len(DATA)),
                     Body(URL, DATA, total=len(DATA)+1), Body("https://example.org", DATA),
                     Body(URL, DATA, headers={"Content-Type":"text/html"})):
            self.http.return_value = body
            self.assertIn("error", self.execute())
            self.assertFalse(list(self.folder.iterdir()))
        self.convert.assert_not_called()
        self.ingest.assert_not_called()

    def test_stop_mid_stream_and_no_duplicate_transfer(self):
        ready = threading.Event()
        release = threading.Event()

        class Delayed(Body):
            def read1(self, n):
                if self.tell():
                    ready.set()
                    release.wait(3)
                return super().read1(4)

        self.http.return_value = Delayed(URL, DATA)
        job = self.manager.start(self.tid, self.payload)
        try:
            self.assertTrue(ready.wait(2))
            self.assertEqual(self.manager.status(self.tid)["received"], 4)
            with self.assertRaises(ConflictError):
                self.manager.start(self.tid, self.payload)
            with self.assertRaises(ConflictError):
                self.manager.stop(self.tid, {"id":"stale"})
            self.assertTrue(self.manager.stop(self.tid, {"id":job["id"]})["stopping"])
        finally:
            release.set()
        self.assertTrue(self.wait()["cancelled"])
        self.assertFalse(list(self.folder.iterdir()))
        self.ingest.assert_not_called()
        self.convert.assert_not_called()

    def test_conversion_failure_keeps_no_partial_output(self):
        self.convert.side_effect = ValidationError("转换失败")
        self.assertIn("转换失败", self.execute()["error"])
        self.assertFalse(list(self.folder.iterdir()))
        self.ingest.assert_not_called()

    def test_connection_failure_suggests_retry_without_leaving_partial_files(self):
        self.http.side_effect = TimeoutError("timed out")
        self.assertIn("检查网络并重新下载", self.execute()["error"])
        self.assertFalse(list(self.folder.iterdir()))
        self.ingest.assert_not_called()

    def test_shutdown_cancels_conversion_and_removes_temporary_image(self):
        ready = threading.Event()

        def slow(*args):
            ready.set()
            self.assertTrue(self.manager.jobs[self.tid].stop.wait(3))
            raise ValidationError("已取消 LOLA DEM 转换")

        self.convert.side_effect = slow
        self.manager.start(self.tid, self.payload)
        self.assertTrue(ready.wait(3))
        self.manager.close()
        self.assertTrue(self.manager.status(self.tid)["cancelled"])
        self.assertFalse(list(self.folder.iterdir()))
        self.ingest.assert_not_called()

    def test_task_changed_while_converting_does_not_bind(self):
        def change(*args):
            self.convert_fixture(*args)
            self.service.store.update_task(self.tid, {
                "revision": self.saved["revision"], "task": {"name":"另一范围"}, "bounds":None,
            })

        self.convert.side_effect = change
        self.assertIn("任务已更改", self.execute()["error"])
        self.assertTrue(self.tif.is_file())
        self.ingest.assert_not_called()
