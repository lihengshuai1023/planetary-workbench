"""只借用归档页夹具，体积请求不能传输影像，也不能改写已有下载计划。"""

import json
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from planetary_workbench import download_manifest as planner, online_search
from planetary_workbench.domain import ValidationError
from planetary_workbench.server import LocalServer
from test_transfers import Body, FIXTURES, RAW_NAME, TransferFixture


class Head(Body):
    def read(self, *args):
        raise AssertionError("查询体积不应读取影像内容")


class ArchiveSizes(TransferFixture):
    def setUp(self):
        super().setUp()
        self.client = self.service.downloads
        self.item = self.search["items"][0]["id"]
        self.links = (FIXTURES / "file_links_shadowcam.html").read_bytes()
        self.request = patch.object(planner, "request", side_effect=self.respond)
        self.network = self.request.start()
        self.addCleanup(self.request.stop)

    def respond(self, url, method="GET", **options):
        if method == "GET":
            return Body(url, self.links)
        self.assertEqual(method, "HEAD")
        self.assertEqual(options["asset_url"], url)
        self.assertIn(url.removeprefix("https:").encode(), self.links)
        return Head(url, total=1800 if url.endswith(".cub") else 100, etag='"v1"')

    def sizes(self, **payload):
        return self.client.sizes(self.tid, self.sid, payload or {"product_id": self.item})

    def cached(self):
        return self.client.cached_sizes(self.tid, self.sid, [self.item])

    def cart(self):
        return self.client.cart(self.tid, self.sid)

    def test_unchecked_estimate_never_becomes_download_length(self):
        doc = self.client.catalog(self.tid, self.sid, self.item)
        raw = next(f for f in doc["files"] if f["filename"] == RAW_NAME)
        self.assertEqual(raw["estimated_bytes"], 3144*83968)
        self.assertIsNone(raw["bytes"])
        self.assertFalse(any("estimated_bytes" in f for f in doc["files"] if f["role"] == "label"))
        cart = self.client.select(self.tid, self.sid, {
            "catalog_id": doc["id"], "expected_revision": 0, "include_labels": True, "file_ids": [raw["id"]]})
        self.assertEqual((cart["known_bytes"],cart["unknown_size_count"]),(0,2))
        self.assertEqual(self.network.call_count, 1)

    def test_exit_stops_scheduling_after_current_group_and_caches_received_headers(self):
        doc = self.client.catalog(self.tid,self.sid,self.item)
        started = threading.Event()
        def slow_header(*args, **kwargs):
            started.set()
            self.assertTrue(self.client.size_stopping.wait(3))
            return self.respond(*args, **kwargs)
        self.network.side_effect = slow_header
        with ThreadPoolExecutor(max_workers=1) as pool:
            query = pool.submit(self.sizes,catalog_id=doc["id"])
            self.assertTrue(started.wait(3))
            self.client.close()
            result = query.result(timeout=3)
        self.assertEqual(result["checked_this_time"],planner.SIZE_WORKERS)
        self.assertEqual(len(self.cached()[self.item]),2)
        with self.assertRaises(ValidationError):
            self.sizes()

    def test_local_api_sizes_and_offline_search_page(self):
        server = LocalServer(self.service)
        server.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f"{server.origin}/api/tasks/{self.tid}/searches/{self.sid}"

        def api(path="", payload=None):
            request = urllib.request.Request(
                base + path, data=json.dumps(payload).encode() if payload is not None else None,
                headers={"Authorization": "Bearer " + server.token, "Content-Type": "application/json"})
            with urllib.request.urlopen(request, timeout=5) as response:
                return json.load(response)

        before = api()["items"][0]
        self.assertNotIn("size_files", before)
        self.network.assert_not_called()
        response = api("/file-sizes", {"product_id": before["id"]})
        self.assertEqual(response["known_bytes"], 3600)
        self.assertEqual(self.network.call_count, 3)
        self.network.side_effect = AssertionError("重新读取检索页不应访问归档")
        after = api()["items"][0]
        self.assertEqual(after["id"], before["id"])
        self.assertEqual({v["filename"]: v["bytes"] for v in after["size_files"]},
                         {RAW_NAME: 1800, "M013049982SC.cub": 1800})
        self.assertEqual(self.cart()["revision"], 0)

    def test_same_scene_requests_share_page_and_main_image_headers_and_persist(self):
        self.assertEqual(self.cached(), {})
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: self.sizes(), range(4)))
        self.assertEqual(self.network.call_count, 3)
        self.assertEqual(sorted(r["checked_this_time"] for r in results), [0, 0, 0, 2])
        self.assertEqual({f["filename"] for f in results[0]["files"]}, {RAW_NAME, "M013049982SC.cub"})
        self.assertTrue(all(r["known_bytes"] == 3600 and r["remaining"] == 0 for r in results))
        cached = self.cached()
        self.assertEqual([v["role"] for v in cached[self.item]], ["raw", "calibrated"])
        self.assertTrue(all(set(v) == {"id", "bytes", "role", "filename"} for v in cached[self.item]))
        self.assertEqual(planner.DownloadPlanning(self.service.searches).cached_sizes(
            self.tid, self.sid, [self.item]), cached)
        with patch.object(planner.time, "time", return_value=time.time() + planner.SIZE_TTL + 30):
            self.assertEqual(self.cached(), {})
        self.assertEqual(self.network.call_count, 3)
        doc = self.client.catalog(self.tid, self.sid, self.item)
        self.assertEqual(sum(f["bytes"] or 0 for f in doc["files"]), 3600)
        with self.service.searches.connection() as db:
            frozen = self.client._catalog(db, self.tid, self.sid, doc["id"])
        self.assertTrue(all(f["bytes"] is None for f in frozen["files"]))
        self.links = self.links.replace(b"/2023/", b"/2024/")
        changed = self.client.catalog(self.tid, self.sid, self.item)
        self.assertTrue(all(f["bytes"] is None for f in changed["files"]))

    def test_catalog_limit_concurrency_and_explicit_reselection_only(self):
        self.plan(labels=True)
        original = self.cart()
        catalog_id = original["files"][0]["origins"][0]["id"]
        lock = threading.Lock()
        active = peak = 0

        def head(url, **kwargs):
            nonlocal active, peak
            self.assertEqual(kwargs.get("method"), "HEAD")
            with lock:
                active += 1
                peak = max(active, peak)
            time.sleep(0.01)
            with lock:
                active -= 1
            return self.respond(url, **kwargs)

        self.network.side_effect = head
        first = self.sizes(catalog_id=catalog_id)
        self.assertEqual(first["checked_this_time"], 20)
        self.assertEqual(first["remaining"], len(first["files"]) - 20)
        self.assertGreater(first["remaining"], 0)
        self.assertTrue(all(f["bytes"] is not None for f in first["files"]
                            if f["filename"] in ("M013049982SE.xml", "M013049982SC.xml")))
        self.assertLessEqual(peak, 3)
        self.assertGreater(peak, 1)
        self.assertEqual(len(self.cached()[self.item]), 2)
        second = self.sizes(catalog_id=catalog_id)
        self.assertEqual(second["checked_this_time"], first["remaining"])
        self.assertEqual(second["unknown_size_count"], 0)
        self.assertEqual(self.network.call_count, len(second["files"]))
        self.assertEqual(self.cart(), original)
        self.assertEqual(self.client.get(self.tid, self.sid, self.manifest["id"]), self.manifest)
        selected = self.client.select(self.tid, self.sid, dict(
            catalog_id=catalog_id, file_ids=[self.file["id"]], include_labels=True,
            expected_revision=original["revision"]))
        self.assertEqual(selected["known_bytes"], 1900)
        self.assertEqual(selected["unknown_size_count"], 0)
        for file in selected["files"]:
            self.assertEqual(file["remote_status"], "reachable_not_verified")
            self.assertEqual(file["etag"], '"v1"')
            self.assertEqual(file["resolved_url"], file["url"])
        self.assertEqual(self.client.get(self.tid, self.sid, self.manifest["id"]), self.manifest)

    def test_batch_reuses_headers_without_silently_modifying_old_entries(self):
        self.service.searches.select(self.tid, self.sid, {"ids": [self.item], "selected": True})
        preview = self.client.batch_preview(self.tid, self.sid)
        payload = dict(variant="raw", include_labels=True, offset=0, count=1, expected_revision=0,
                       selection_sha256=preview["selection_sha256"])
        doc = self.sizes()
        result = self.client.batch(self.tid, self.sid, payload)
        self.assertEqual(result["results"][0]["bytes"], 1800)
        old = self.cart()
        self.assertEqual((old["known_bytes"], old["unknown_size_count"]), (1800, 1))
        for _ in range(2):
            self.sizes(catalog_id=doc["catalog_id"])
        result = self.client.batch(self.tid, self.sid, payload | {"expected_revision": old["revision"]})
        self.assertEqual(result["results"][0]["added"], 0)
        self.assertEqual(self.cart(), old)
        self.client.batch(self.tid, self.sid, payload | {"expected_revision": old["revision"],
                                                         "variant": "calibrated"})
        self.assertEqual(self.cart()["known_bytes"], 3700)
        self.assertEqual(self.cart()["unknown_size_count"], 1)

    def test_reuse_explicit_checks_including_pre_upgrade_cart(self):
        self.plan()
        self.client.check(self.tid, self.sid)
        self.assertEqual(self.cached()[self.item][0]["bytes"], 1800)
        with self.service.searches.connection() as db:
            db.execute("DELETE FROM archive_sizes")
        self.assertEqual(self.cached()[self.item][0]["filename"], RAW_NAME)
        self.network.reset_mock()
        self.assertEqual(self.sizes()["checked_this_time"], 1)
        self.assertEqual(self.network.call_count, 1)
        self.assertTrue(self.network.call_args.args[0].endswith("SC.cub"))

    def test_expired_size_not_reintroduced_after_explicit_reselection(self):
        self.plan()
        checked=self.client.check(self.tid,self.sid)
        saved=self.client.create(self.tid,self.sid,dict(expected_revision=checked["revision"],target_directory=""))
        self.assertEqual(saved["known_bytes"],1800)
        with patch.object(planner.time,"time",return_value=time.time()+planner.SIZE_TTL+1):
            fresh=self.client.catalog(self.tid,self.sid,self.item)
            raw=next(f for f in fresh["files"] if f["filename"]==RAW_NAME)
            self.assertIsNone(raw["bytes"])
            self.assertEqual(self.cart(),{k:v for k,v in checked.items() if k!="checked_this_time"})
            reread=self.client.select(self.tid,self.sid,dict(catalog_id=fresh["id"],file_ids=[raw["id"]],
                expected_revision=checked["revision"],include_labels=False))
        self.assertEqual((reread["known_bytes"],reread["unknown_size_count"]),(0,1))
        self.assertIsNone(reread["files"][0]["bytes"])
        self.assertEqual(self.client.get(self.tid,self.sid,saved["id"]),saved)

    def test_rate_limit_and_missing_length_can_retry_without_guessing(self):
        doc = self.client.catalog(self.tid, self.sid, self.item)

        def unavailable(url, **kwargs):
            if url.endswith("SC.cub"):
                return Head(url, headers={"Content-Length": ""})
            raise urllib.error.HTTPError(url, 429, "busy", {}, None)

        self.network.side_effect = unavailable
        stopped = self.sizes(catalog_id=doc["id"])
        self.assertTrue(stopped["source_busy"])
        self.assertEqual(stopped["checked_this_time"], 3)
        self.assertEqual(stopped["known_bytes"], 0)
        self.assertEqual(self.cached(), {})
        self.network.side_effect = self.respond
        retry = self.sizes()
        self.assertEqual(retry["checked_this_time"], 2)
        self.assertEqual(retry["known_bytes"], 3600)
        self.assertEqual(self.cart()["revision"], 0)

    def test_nac_companion_shares_cache_without_crossing_camera_or_search(self):
        fixture = json.loads((FIXTURES / "ser_lroc.json").read_text())
        with patch.object(online_search, "fetch", return_value=(fixture, "fixture")):
            page, other = [self.service.searches.search(
                self.tid, {"source": "lroc_nac", "use_region": False, "text": "M117027072"}
            ) for _ in range(2)]
        self.sid = page["id"]
        right, left = [v["id"] for v in page["items"]]
        self.links = (FIXTURES / "file_links_lroc.html").read_bytes()
        result = self.sizes(product_id=right)
        self.assertEqual({f["filename"] for f in result["files"]}, {"M117027072RE.IMG", "M117027072RC.IMG"})
        companion = right[:-1] + ("E" if right.endswith("C") else "C")
        cached = self.client.cached_sizes(self.tid, self.sid, [right, companion, left])
        self.assertEqual(cached, {right: cached[right], companion: cached[right]})
        self.assertEqual(self.client.cached_sizes(self.tid, other["id"], [right]), {})
        with self.assertRaises(KeyError):
            self.client.sizes(self.tid, other["id"], {"catalog_id": result["catalog_id"]})
        self.assertEqual(self.network.call_count, 3)

    def test_invalid_inputs_and_invalid_saved_link_never_issue_head(self):
        for payload in (None, {}, {"product_id": self.item, "catalog_id": "x"}, {"catalog_id": " "},
                        {"product_id": []}, {"url": "https://example.org/image.cub"}):
            with self.assertRaises(ValidationError):
                self.client.sizes(self.tid, self.sid, payload)
        with self.assertRaises(KeyError):
            self.sizes(product_id="https://example.org/image.cub")
        self.network.assert_not_called()
        doc = self.client.catalog(self.tid, self.sid, self.item)
        doc["files"][0]["url"] = "https://example.org/image.cub"
        with self.service.searches.connection() as db:
            db.execute("UPDATE file_catalogs SET document=? WHERE id=?", (json.dumps(doc), doc["id"]))
        with self.assertRaises(ValidationError):
            self.sizes(catalog_id=doc["id"])
        self.assertEqual(self.network.call_count, 1)
