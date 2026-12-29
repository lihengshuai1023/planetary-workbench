"""Offline USGS range tests using the real task, transfer and publication paths."""
import hashlib
import io
from pathlib import Path
import re
import tempfile
import threading
import unittest
from unittest.mock import patch
import urllib.error

from planetary_workbench import callisto_catalog as catalog, callisto_ranges as ranges
from planetary_workbench import download_manifest, download_network, transfer_worker
from planetary_workbench.callisto import Callisto


DATA = bytes(range(251)) * 97
ETAG = '"version-1"'


class MosaicTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.api = Callisto(Path(folder) / "state")
        self.enterContext(patch.multiple(catalog, USGS_SIZE=len(DATA), USGS_SHA256=hashlib.sha256(DATA).hexdigest()))
        self.enterContext(patch.multiple(ranges, FIRST=256, PIECE=1024))
        self.task = self.api.dispatch("POST", ["tasks"], {"name": "USGS"})["id"]
        manifest = self.post("manifests", {"ids": ["usgs"]})["manifests"][0]
        root = Path(folder) / "downloads"
        self.path = root / manifest["files"][0]["relative_path"]
        self.options = dict(manifest_id=manifest["id"], target_directory=str(root), confirm=True)
        self.enterContext(patch.object(self.api.transfers, "_spawn",
                                      side_effect=lambda job, lock: transfer_worker.execute(self.api.transfers.store, job)))
        self.http = self.enterContext(patch.object(download_manifest, "request", side_effect=self.range_response))

    def post(self, action, payload=None):
        return self.api.dispatch("POST", ["tasks", self.task, *action.split("/")], payload or {})

    def download(self):
        return self.post("downloads", self.options)["downloads"][0]

    def range_response(self, url, *, headers, **kw):
        self.assertIn(url, (catalog.USGS, catalog.USGS_OBJECT))
        self.assertEqual(headers["Accept-Encoding"], "identity")
        a, b = re.fullmatch(r"bytes=(\d+)-(\d*)", headers["Range"]).groups()
        start, end = int(a), int(b or len(DATA)-1)
        if start and b:
            self.assertEqual(url, catalog.USGS_OBJECT)
            self.assertEqual(headers["If-Match"], ETAG)
        stream = io.BytesIO(DATA[start:end+1])
        stream.status = 206
        stream.geturl = lambda: catalog.USGS_OBJECT
        stream.headers = {"Content-Range": f"bytes {start}-{end}/{len(DATA)}", "Content-Length": str(end-start+1),
                          "ETag": ETAG}
        return stream

    def test_concurrent_ranges_reassemble_and_retry_only_failed_piece(self):
        rendezvous = threading.Barrier(2, timeout=3)
        first = True

        def serve(url, **kw):
            nonlocal first
            if kw["headers"]["Range"] in ("bytes=256-1279", "bytes=1280-2303"):
                rendezvous.wait()
            if kw["headers"]["Range"] == "bytes=2304-3327" and first:
                first = False
                raise TimeoutError()
            return self.range_response(url, **kw)

        self.http.side_effect = serve
        job = self.download()
        self.assertEqual(job["status"], "completed", job.get("error"))
        self.assertEqual(self.path.read_bytes(), DATA)
        file = job["files"][0]
        self.assertEqual(file["connection_retries"], 1)
        self.assertEqual(file["sha256"], catalog.USGS_SHA256)
        self.assertIn("分段", file["download_method"])
        self.assertNotIn("range_connections", file)

    def pause_after_first_piece(self):
        checkpoint = self.api.transfers.store.checkpoint

        def pause(job, state):
            checkpoint(job, state)
            if state.get("range_connections") is not None and state["downloaded_bytes"] == ranges.FIRST:
                raise transfer_worker.Stopped("pause")

        with patch.object(self.api.transfers.store, "checkpoint", pause):
            job = self.download()
        self.assertEqual(job["status"], "paused")
        self.assertFalse(self.path.exists())
        self.assertEqual(job["downloaded_bytes"], ranges.FIRST)
        self.http.reset_mock()
        return job["id"]

    def test_direct_mode_reaches_every_range_and_fallback(self):
        self.options["network"] = "direct"
        seen = []

        def limited(url, **kw):
            seen.append((url, bool(download_network.handlers())))
            if "If-Match" in kw["headers"]:
                raise urllib.error.HTTPError(url, 416, "No range", {}, None)
            return self.range_response(url, **kw)

        self.http.side_effect = limited
        job = self.download()
        self.assertEqual(job["status"], "completed", job.get("error"))
        self.assertTrue(all(active for url, active in seen))
        self.assertGreaterEqual(len(seen), 3)
        self.assertEqual((seen[0][0], seen[-1][0]), (catalog.USGS_OBJECT, catalog.USGS))
        self.assertEqual(self.path.read_bytes(), DATA)
        self.assertFalse(download_network.handlers())

    def test_pause_and_resume_from_verified_prefix(self):
        job = self.pause_after_first_piece()
        result = self.post("downloads/" + job + "/resume")["downloads"][0]
        self.assertEqual(result["status"], "completed", result.get("error"))
        self.assertEqual(self.http.call_args_list[0].kwargs["headers"]["Range"], "bytes=256-511")
        self.assertEqual(self.path.read_bytes(), DATA)

    def test_modified_checkpoint_not_overwritten(self):
        job = self.pause_after_first_piece()
        checkpoint = next(self.path.parent.glob("*.part"))
        changed = b"!" * ranges.FIRST
        checkpoint.write_bytes(changed)
        result = self.post("downloads/" + job + "/resume")["downloads"][0]
        self.assertEqual(result["status"], "failed")
        self.assertIn("断点摘要", result["error"])
        self.http.assert_not_called()
        self.assertEqual(checkpoint.read_bytes(), changed)

    def test_no_support_uses_original_download(self):
        def full(url, **kw):
            stream = io.BytesIO(DATA)
            stream.status = 200
            stream.geturl = lambda: catalog.USGS_OBJECT
            stream.headers = {"Content-Length": str(len(DATA)), "ETag": ETAG}
            return stream

        self.http.side_effect = full
        result = self.download()
        self.assertEqual(result["status"], "completed", result.get("error"))
        self.assertEqual(self.http.call_count, 2)
        self.assertEqual([c.args[0] for c in self.http.call_args_list], [catalog.USGS_OBJECT, catalog.USGS])
        self.assertNotIn("Range", self.http.call_args.kwargs["headers"])
        self.assertEqual(result["files"][0]["download_method"], "内置下载")
        self.assertEqual(self.path.read_bytes(), DATA)

    def test_range_unavailable_after_first_piece_uses_contiguous_checkpoint(self):
        def limited(url, **kw):
            if "If-Match" in kw["headers"]:
                raise urllib.error.HTTPError(url, 416, "No range", {}, None)
            return self.range_response(url, **kw)

        self.http.side_effect = limited
        job = self.download()
        self.assertEqual(job["status"], "completed", job.get("error"))
        self.assertEqual(job["files"][0]["download_method"], "内置下载")
        self.assertEqual(self.http.call_args.kwargs["headers"]["Range"], "bytes=256-")
        self.assertEqual(self.path.read_bytes(), DATA)

    def test_different_versions_bounds_and_servers_are_rejected(self):
        for bad in ("ETag", "Content-Range", "Content-Length", "URL"):
            def altered(url, **kw):
                stream = self.range_response(url, **kw)
                if kw["headers"]["Range"] == "bytes=256-1279":
                    if bad == "URL":
                        stream.geturl = lambda: catalog.USGS_OBJECT + ".other"
                    else:
                        stream.headers[bad] = '"version-2"'
                return stream

            with self.subTest(bad=bad):
                self.http.side_effect = altered
                self.assertEqual(self.download()["status"], "failed")
                self.assertFalse(self.path.exists())

    def test_corrupt_piece_discards_whole_prefix_before_retry(self):
        def corrupt(url, **kw):
            stream = self.range_response(url, **kw)
            if kw["headers"]["Range"] == "bytes=256-1279":
                stream.write(b"!")
                stream.seek(0)
            return stream

        self.http.side_effect = corrupt
        bad = self.download()
        self.assertEqual(bad["status"], "failed")
        self.assertIn("SHA-256", bad["error"])
        self.assertEqual(bad["downloaded_bytes"], 0)
        self.assertEqual(next(self.path.parent.glob("*.part")).stat().st_size, 0)
        self.assertFalse(self.path.exists())
        self.http.reset_mock()
        self.http.side_effect = self.range_response
        result = self.post("downloads/" + bad["id"] + "/retry")["downloads"][0]
        self.assertEqual(result["status"], "completed", result.get("error"))
        self.assertEqual(self.http.call_args_list[0].kwargs["headers"]["Range"], "bytes=0-255")
        self.assertEqual(self.path.read_bytes(), DATA)

    def test_rate_limit_not_followed_by_a_new_request(self):
        self.http.side_effect = urllib.error.HTTPError(catalog.USGS, 429, "Too many requests", {}, None)
        job = self.download()
        self.assertEqual(job["status"], "failed")
        self.assertIn("429", job["error"])
        self.http.assert_called_once()
        self.assertFalse(self.path.exists())

    def test_503_stops_after_current_wave_without_retry(self):
        def limited(url, **kw):
            if "If-Match" in kw["headers"]:
                raise urllib.error.HTTPError(url, 503, "Busy", {}, None)
            return self.range_response(url, **kw)

        self.http.side_effect = limited
        job = self.download()
        self.assertEqual(job["status"], "failed")
        self.assertIn("503", job["error"])
        self.assertLessEqual(self.http.call_count, 1+ranges.CONNECTIONS)
        self.assertEqual(job["downloaded_bytes"], ranges.FIRST)
        self.assertFalse(self.path.exists())
