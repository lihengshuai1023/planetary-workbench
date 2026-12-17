"""跨页选择仅使用 SER 元数据和真实官方页链接夹具。"""

import json
import urllib.error
from unittest.mock import patch

from planetary_workbench import download_manifest as planner, online_search
from planetary_workbench.domain import ConflictError, ValidationError
from test_transfers import Body, FIXTURES, RAW_NAME, TransferFixture


class BatchPlanningTests(TransferFixture):
    def setUp(self):
        super().setUp()
        self.client = self.service.downloads
        self.searches = self.service.searches
        self.select([self.search["items"][0]["id"]])
        self.links = (FIXTURES / "file_links_shadowcam.html").read_bytes()

    def select(self, ids, value=True):
        return self.searches.select(self.tid, self.sid, {"ids": ids, "selected": value})

    def batch_payload(self, **options):
        preview = self.client.batch_preview(self.tid, self.sid)
        return {
            "variant": "raw",
            "include_labels": True,
            "offset": 0,
            "count": len(preview["ids"]),
            "expected_revision": self.cart()["revision"],
            "selection_sha256": preview["selection_sha256"],
        } | options

    def batch(self, payload):
        return self.client.batch(self.tid, self.sid, payload)

    def cart(self):
        return self.client.cart(self.tid, self.sid)

    def respond(self, url, **kwargs):
        return Body(url, self.links)

    def test_exact_main_files_and_labels_retain_manual_selections_and_old_snapshot(self):
        self.plan(("M013049982SE_hist.csv",))
        with patch.object(planner, "request", side_effect=AssertionError("已有经核对的来源快照")):
            for variant, filename in [
                ("raw", RAW_NAME),
                ("calibrated", "M013049982SC.cub"),
                ("map_projected", "M013049982S_map_raw.tif"),
                ("browse", "M013049982SC_browse.png"),
            ]:
                result = self.batch(self.batch_payload(variant=variant))
                self.assertEqual(result["results"][0]["filename"], filename)
                self.assertEqual(result["results"][0]["added"], 2)
                repeated = self.batch(self.batch_payload(variant=variant))
                self.assertEqual(repeated["revision"], result["revision"])
                self.assertEqual(repeated["results"][0]["added"], 0)
        cart = self.cart()
        self.assertEqual(cart["file_count"], 9)
        with self.assertRaises(ConflictError):
            self.client.clear_cart(self.tid, self.sid, {"expected_revision": 1})
        cleared = self.client.clear_cart(self.tid, self.sid, {"expected_revision": cart["revision"]})
        self.assertEqual(cleared["file_count"], 0)
        self.assertGreater(cleared["revision"], cart["revision"])
        self.assertEqual(self.client.get(self.tid, self.sid, self.manifest["id"]), self.manifest)
        self.assertEqual(self.searches.page(self.tid, self.sid)["selected_count"], 1)

    def test_lroc_same_camera_source_pages_deduplicate_keep_provenance_and_skip_missing(self):
        fixture = json.loads((FIXTURES / "ser_lroc.json").read_text())
        with patch.object(online_search, "fetch", return_value=(fixture, "fixture")):
            page = self.searches.search(
                self.tid, {"source": "lroc_nac", "use_region": False, "text": "M117027072"}
            )
        self.sid = page["id"]
        self.select([item["id"] for item in page["items"]])
        self.links = (FIXTURES / "file_links_lroc.html").read_bytes()
        self.assertEqual([row['scene_id'] for row in page['items']], ['M117027072R', 'M117027072L'])
        with patch.object(planner, "request", side_effect=self.respond) as request:
            result = self.batch(self.batch_payload(variant="calibrated"))
        self.assertEqual(request.call_count, 2)
        self.assertEqual(sum("error" in r for r in result["results"]), 1)
        self.assertEqual(len(result["results"]), 2)
        self.assertFalse(result["results"][-1]["label_listed"])
        cart = self.cart()
        self.assertEqual(cart["file_count"], 1)
        self.assertEqual(cart["files"][0]["filename"], "M117027072RC.IMG")
        self.assertEqual(len(cart["files"][0]["origins"]), 1)
        self.assertIn(cart["files"][0]["origins"][0]["product_id"], {row['id'] for row in page['items']})

    def test_cross_page_subset_and_throttling_preserve_earlier_products(self):
        fixture = json.loads((FIXTURES / "ser_shadowcam.json").read_text())
        row = fixture[0]["data"][0]
        fixture[0].update(
            total_count=53,
            data=[
                dict(row, identifier=f"M{i:09d}SE", url=f"/mds/shadowcam_published/{i}") for i in range(53)
            ],
        )
        with patch.object(online_search, "fetch", return_value=(fixture, "fixture")):
            page = self.searches.search(self.tid, {"use_region": False, "text": "M"})
        self.sid = page["id"]
        for found in (page, self.searches.page(self.tid, self.sid, 50)):
            self.select([item["id"] for item in found["items"]])

        def limited(url, **kw):
            number = int(url.rsplit("/", 1)[1])
            if number == 51:
                raise urllib.error.HTTPError(url, 429, "rate limit", {}, None)
            return Body(url, self.links.replace(b"M013049982", f"M{number:09d}".encode()))

        with patch.object(planner, "request", side_effect=limited) as request:
            result = self.batch(self.batch_payload(offset=49, count=4, include_labels=False))
        self.assertEqual(request.call_count, 3)
        self.assertIn("429", result["stopped"])
        self.assertEqual(self.cart()["file_count"], 2)
        self.assertEqual(
            [v["filename"] for v in result["results"]], ["M000000049SE.cub", "M000000050SE.cub"]
        )

    def test_snapshot_and_revision_checked_both_before_and_after_page_request(self):
        payload = self.batch_payload()

        def deselect(url, **kwargs):
            self.select([self.search["items"][0]["id"]], False)
            return self.respond(url)

        with patch.object(planner, "request", side_effect=deselect) as request:
            for _ in range(2):
                with self.assertRaises(ConflictError):
                    self.batch(payload)
            self.assertEqual(request.call_count, 1)
        self.assertFalse(self.cart()["files"])
        with self.searches.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM file_catalogs").fetchone()[0], 0)
        self.select([self.search["items"][0]["id"]])

        def select_manual(url, **kw):
            self.plan(("M013049982SE_hist.csv",))
            return self.respond(url)

        with patch.object(planner, "request", side_effect=select_manual):
            with self.assertRaises(ConflictError):
                self.batch(payload)
        self.assertEqual(self.cart()["files"][0]["filename"], "M013049982SE_hist.csv")

    def test_invalid_arguments_and_cross_task_rejected_before_fetch(self):
        payload = self.batch_payload()
        other = self.service.store.create_task({"name": "other"})["id"]
        with patch.object(planner, "request", side_effect=AssertionError("不应联网")):
            for invalid in [
                {"offset": 1},
                {"offset": -1},
                {"count": 0},
                {"count": True},
                {"count": 6},
                {"variant": "url"},
                {"variant": []},
                {"url": "x"},
                {"include_labels": 1},
            ]:
                with self.subTest(invalid=invalid), self.assertRaises(ValidationError):
                    self.batch(payload | invalid)
            with self.assertRaises(KeyError):
                self.client.batch(other, self.sid, payload)
            with self.assertRaises(KeyError):
                self.client.batch_preview(other, self.sid)
            with self.client.batch_lock, self.assertRaises(ConflictError):
                self.batch(payload)
