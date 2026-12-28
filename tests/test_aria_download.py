"""Offline transport and publication checks, using only a loopback archive."""
import re
import shutil
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from planetary_workbench import aria_download, download_network, transfer_worker
from test_transfers import Body, RAW, RAW_NAME, TransferFixture, xml_for


class AriaTest(TransferFixture):
    def test_dual_cub_pause_resume_and_labels(self):
        names = (RAW_NAME, RAW_NAME.replace("SE.", "SC."))
        self.plan(names, labels=True)
        barrier = threading.Barrier(2, timeout=5)
        clients = []
        pause = True

        def label(url, **kwargs):
            self.assertTrue(url.endswith(".xml"))
            return Body(url, xml_for(filename=url.split("/")[-1].replace(".xml", ".cub")))

        def client(worker, exe, directory, url, count, state):
            self.assertEqual(len(worker.labels), 2)
            self.assertEqual(count, "6")
            self.assertTrue(download_network.handlers())
            clients.append(state["filename"])
            barrier.wait()
            if pause:
                raise transfer_worker.Stopped("pause")
            with open(f"/proc/self/fd/{directory}/image", "wb") as stream:
                stream.write(RAW)

        with patch.object(shutil, "which", return_value="aria2c"), patch.object(aria_download, "run_client", client):
            job = self.run_transfer(label, payload=self.payload | {"engine": "aria2-6", "network": "direct"})
            self.assertEqual(job["status"], "paused", job.get("error"))
            self.assertEqual([f["status"] for f in job["files"]], ["completed"]*2 + ["paused"]*2)
            self.assertCountEqual(clients, names)
            self.assertFalse(self.output.exists())
            pause = False
            done = self.run_transfer(None, previous=job)
        self.assertEqual(done["status"], "completed", done.get("error"))
        self.assertCountEqual(clients, names * 2)
        self.http.assert_not_called()
        for f in done["files"][2:]:
            self.assertEqual(f["verification"], "pds4_md5")
            self.assertEqual((self.target / f["relative_path"]).read_bytes(), RAW)
        self.assertFalse(list(self.target.rglob("*.pieces")))

    def test_high_speed_without_label_uses_builtin(self):
        self.plan()
        with patch.object(aria_download, "run_client") as client:
            job = self.run_transfer(lambda url, **kw: Body(url), payload=self.payload | {"engine": "aria2-6"})
        self.assertEqual(job["status"], "completed", job.get("error"))
        self.assertEqual(job["files"][0]["download_method"], "内置下载")
        client.assert_not_called()

    def test_absent_binary(self):
        self.plan(labels=True)
        with patch.object(shutil, "which", return_value=None):
            done = self.run_transfer(lambda url, **kw: Body(url, xml_for() if url.endswith(".xml") else RAW),
                                     payload=self.payload | {"engine": "aria2-2"})
        self.assertEqual(done["status"], "completed")
        self.assertEqual(done["files"][1]["download_method"], "内置下载")

    def test_corruption(self):
        self.plan(labels=True)
        def corrupt(worker, exe, directory, url, count, state):
            with open(f"/proc/self/fd/{directory}/image", "wb") as stream:
                stream.write(RAW[:-1] + b"!")
        with patch.object(shutil, "which", return_value="aria2c"), patch.object(aria_download, "run_client", corrupt):
            job = self.run_transfer(lambda url, **kw: Body(url, xml_for()),
                                    payload=self.payload | {"engine": "aria2-4"})
        self.assertEqual(job["status"], "failed")
        self.assertIn("MD5", job["files"][1]["error"])
        self.assertFalse(self.output.exists())

    def loopback(self, data, ranges, delay=.012, sent=None):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                value = self.headers.get("Range")
                start, end = 0, len(data)-1
                if value:
                    a, b = re.fullmatch(r"bytes=(\d+)-(\d*)", value).groups()
                    start, end = int(a), int(b or end)
                    ranges.append(start)
                self.send_response(206 if value else 200)
                if value:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
                self.send_header("Content-Length", str(end-start+1))
                self.send_header("Accept-Ranges", "bytes")
                self.end_headers()
                try:
                    for i in range(start, end+1, 32768):
                        block = data[i:min(i+32768, end+1)]
                        self.wfile.write(block)
                        if sent is not None:
                            sent.append(len(block))
                        time.sleep(delay)
                except ConnectionError:
                    pass
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        client = aria_download.run_client
        def local(worker, exe, directory, url, count, state):
            client(worker, exe, directory, f"http://127.0.0.1:{server.server_port}/{state['filename']}", count, state)
        return patch.object(aria_download, "run_client", local)

    @unittest.skipUnless(shutil.which("aria2c"), "aria2c unavailable")
    def test_loopback_parallel_progress(self):
        names = (RAW_NAME, RAW_NAME.replace("SE.", "SC."))
        self.plan(names, labels=True)
        data = RAW * 520
        samples = {}
        checkpoint = self.manager.store.checkpoint

        def observe(job_id, state):
            checkpoint(job_id, state)
            if state.get("aria_speed", 0) > 0:
                samples[state["filename"]] = state["aria_connections"]

        def label(url, **kwargs):
            return Body(url, xml_for(data, url.split("/")[-1].replace(".xml", ".cub")))

        with self.loopback(data, [], delay=.04), patch.object(self.manager.store, "checkpoint", observe):
            job = self.run_transfer(label, payload=self.payload | {"engine": "aria2-6"})
        self.assertEqual(job["status"], "completed", job.get("error"))
        self.assertCountEqual(samples, names)
        self.assertTrue(all(0 < n <= 6 for n in samples.values()))
        for f in job["files"][2:]:
            self.assertEqual(f["verification"], "pds4_md5")
            self.assertNotIn("aria_speed", f)

    @unittest.skipUnless(shutil.which("aria2c"), "aria2c unavailable")
    def test_loopback_resume_fixed_as_smart(self):
        self.plan(labels=True)
        data = RAW * 540
        ranges = []
        sent = []

        def pause(worker, force=False):
            if ranges and time.monotonic() - start > 1.1:
                raise transfer_worker.Stopped("pause")

        with self.loopback(data, ranges, delay=.02, sent=sent):
            start = time.monotonic()
            with patch.object(transfer_worker.Transfer, "poll", pause):
                old = self.run_transfer(lambda url, **kw: Body(url, xml_for(data)),
                                        payload=self.payload | {"engine": "aria2-6"})
            self.assertEqual(old["status"], "paused", old.get("error"))
            self.assertTrue(list(self.target.rglob("image.aria2")))
            ranges.clear()
            sent.clear()
            with patch.object(self.manager, "_spawn", side_effect=lambda jid, lock:
                              transfer_worker.execute(self.manager.store, jid)):
                done = self.manager.action(self.tid, old["id"], "resume", engine="aria2-auto")
            self.assertEqual(done["status"], "completed", done.get("error"))
            self.assertEqual(old["id"], done["id"])
            self.assertTrue(any(ranges))
            self.assertLess(sum(sent), len(data))
            self.assertEqual(done["files"][1]["engine"], "aria2-auto")
            self.assertEqual(done["files"][1]["verification"], "pds4_md5")
            self.assertEqual(self.output.read_bytes(), data)
            self.assertFalse(list(self.target.rglob("*.pieces")))

    @unittest.skipUnless(shutil.which("aria2c"), "aria2c unavailable")
    def test_loopback_resume(self):
        self.plan(labels=True)
        data = RAW * 320
        ranges = []

        def pause(worker, force=False):
            if ranges and time.monotonic()-start > .65:
                raise transfer_worker.Stopped("pause")
        with self.loopback(data, ranges):
            start = time.monotonic()
            with patch.object(transfer_worker.Transfer, "poll", pause):
                job = self.run_transfer(lambda url, **kw: Body(url, xml_for(data)),
                                        payload=self.payload | {"engine": "aria2-2"})
            self.assertEqual(job["status"], "paused", job.get("error"))
            self.assertFalse(self.output.exists())
            self.assertTrue(any(ranges))
            ranges.clear()
            done = self.run_transfer(None, previous=job)
            self.assertEqual(done["status"], "completed", done.get("error"))
            self.assertTrue(any(ranges))
            self.assertEqual(self.output.read_bytes(), data)
            self.assertEqual(done["files"][1]["verification"], "pds4_md5")
            self.assertFalse(list(self.output.parent.glob("*.pieces")))
