"""NAC 的检索单位是一景，归档追溯和文件选择保留实际产品标识。"""

import csv
import io
import json
import unittest
from unittest.mock import patch

from planetary_workbench import download_manifest, online_search, search_spatial
from planetary_workbench.domain import ValidationError
from test_transfers import Body, FIXTURES, TransferFixture

PREFIX = "luna_lroc_pds_nac_edrcdr:"


class SceneTests(TransferFixture):
    def setUp(self):
        super().setUp()
        self.searches = self.service.searches
        self.planner = self.service.downloads
        self.fixture = json.loads((FIXTURES / "ser_lroc.json").read_text())
        self.links = (FIXTURES / "file_links_lroc.html").read_bytes()

    def load(self, rows=None):
        if rows is not None:
            self.fixture[0].update(data=rows, total_count=len(rows))
        with patch.object(online_search, "fetch", return_value=(self.fixture, "fixture")):
            page = self.searches.search(self.tid, {"source":"lroc_nac", "text":"M", "use_region":False})
        self.sid = page["id"]
        return page

    def test_group_before_review_order_pagination_and_id_filter(self):
        rows = [dict(self.fixture[0]["data"][0], identifier=f"M1463720{i+890:03}L{level}",
                     resolution=110-i, edr_cdr_indicator=level+"DR")
                for level in "CE" for i in range(101)]
        with patch.object(search_spatial, "review", wraps=search_spatial.review) as review:
            first = self.load(rows)
            self.assertEqual(len(review.call_args.args[0]), 101)
        self.assertEqual((first["received"], first["total_loaded"], first["merged_products"]), (202, 101, 101))
        self.assertEqual(first["spatial_review"]["counts"]["not_checked"], 101)
        images = [v["scene_id"] for offset in (0, 50, 100)
                  for v in self.searches.page(self.tid, self.sid, offset, order="resolution")["items"]]
        self.assertEqual(images, [f"M1463720{i+890:03}L" for i in reversed(range(101))])
        for query in ("M1463720990L", "m1463720990le", "M1463720990LC"):
            page = self.searches.page(self.tid, self.sid, q=query)
            self.assertEqual(page["matched"], 1)
            self.assertEqual(page["items"][0]["scene_id"], "M1463720990L")

    def test_singles_camera_separation_and_preserved_raw_metadata(self):
        c, left, _, e = self.fixture[0]["data"]
        single = dict(left, identifier="M1463720990LC")
        unknown = [dict(left, identifier=name) for name in ("TESTC", "TESTE", "M1463720990X")]
        page = self.load([c, left, single, *unknown, dict(e, url="")])
        self.assertEqual([r.get("scene_id", r["product_id"]) for r in page["items"]],
                         ["M117027072R","M117027072L","M1463720990L","TESTC","TESTE","M1463720990X"])
        row = page["items"][0]
        self.assertEqual(row["source_url"], c["url"])
        self.assertNotIn("raw_metadata", row)
        detail = self.searches.detail(self.tid, self.sid, row["id"])
        self.assertEqual(detail["raw_metadata"], c)
        self.assertEqual(detail["related_products"][0]["raw_metadata"]["identifier"], e["identifier"])
        self.assertEqual(self.searches.page(self.tid, self.sid, q="M1463720990LC")["matched"], 1)
        self.assertEqual(self.searches.page(self.tid, self.sid, q="M1463720990LE")["matched"], 0)
        with self.assertRaises(ValidationError):
            self.searches.select(self.tid, self.sid, {"ids":[PREFIX+"M1463720990LE"],"selected":True})

    def test_old_selections_counts_csv_batch_and_deselect(self):
        self.load()
        ids = [PREFIX+"M117027072R"+letter for letter in "CE"]
        with self.searches.connection() as db:
            document = json.loads(db.execute("SELECT document FROM searches WHERE id=?", (self.sid,)).fetchone()[0])
            document["spatial_review"]["counts"]["not_checked"] = 4
            db.execute("UPDATE searches SET selection=?, document=? WHERE id=?",
                       (json.dumps(ids), json.dumps(document), self.sid))
        page = self.searches.page(self.tid, self.sid, order="selected_desc")
        self.assertEqual(page["spatial_review"]["counts"]["not_checked"], 2)
        self.assertEqual(page["selected_count"], 1)
        self.assertTrue(page["items"][0]["selected"])
        self.assertLessEqual(len(page["footprints"]), 1)
        chosen = self.searches.selection(self.tid, self.sid)
        self.assertEqual(chosen["selected_ids"], [page["items"][0]["id"]])
        self.assertEqual(chosen["selection_key"], page["selection_key"])
        self.assertEqual([v["scene"] for v in chosen["items"]], ["M117027072R"])
        rows = list(csv.DictReader(io.StringIO(self.searches.export(self.tid, self.sid).lstrip("\ufeff"))))
        self.assertEqual([v["scene_id"] for v in rows], ["M117027072R"])
        self.assertEqual(set(rows[0]["source_product_ids"].split("|")), {"M117027072RE","M117027072RC"})
        preview = self.planner.batch_preview(self.tid, self.sid)
        self.assertEqual(preview["scene_ids"], ["M117027072R"])
        self.assertEqual(preview["selection_key"], page["selection_key"])
        self.assertEqual(self.searches._record(self.tid, self.sid)[2], set(ids))
        self.assertEqual(self.searches.review_region(self.tid, self.sid)["selected_count"], 1)
        self.searches.select(self.tid, self.sid, {"ids":ids[:1], "selected":False})
        self.assertEqual(self.searches.selection(self.tid, self.sid),
                         dict(selected_ids=[],items=[],offset=0,has_more=False,selection_key=online_search.fingerprint([])))
        self.assertEqual(self.planner.batch_preview(self.tid, self.sid)["ids"], [])

    def test_cdr_only_legacy_selection_review_uses_page_scene_and_full_key(self):
        self.load()
        with self.searches.connection() as db:
            db.execute("UPDATE searches SET selection=? WHERE id=?",
                       (json.dumps([PREFIX+"M117027072RC"]), self.sid))
        page = self.searches.page(self.tid, self.sid, q="not-matched")
        self.assertEqual(len(page["outside_selection"]), 1)
        selection = self.searches.selection(self.tid, self.sid, subset=page["outside_selection"])
        self.assertEqual(selection["selected_ids"], page["outside_selection"])
        self.assertEqual(selection["selection_key"], page["selection_key"])
        preview = self.planner.batch_preview(self.tid, self.sid)
        self.assertEqual(preview["selection_key"], page["selection_key"])
        self.assertEqual(preview["ids"], [PREFIX+"M117027072RC"])
        self.assertEqual(preview["selection_aliases"], {preview["ids"][0]: page["outside_selection"][0]})
        with self.searches.connection() as db:
            raw = self.planner._selection(db, self.tid, self.sid)
        self.assertEqual(preview["selection_sha256"], raw["selection_sha256"])

    def test_cart_existing_under_other_suffix_is_reused(self):
        self.load()
        c, e = [PREFIX+"M117027072R"+letter for letter in "CE"]
        self.searches.select(self.tid, self.sid, {"ids":[e], "selected":True})
        with patch.object(download_manifest, "request", side_effect=lambda url,**kw: Body(url,self.links)):
            old = self.planner.catalog(self.tid, self.sid, c)
            current = self.planner.catalog(self.tid, self.sid, e)
        self.assertEqual(current['related_ids'], [c])
        calibrated = next(v["id"] for v in old["files"] if v["role"] == "calibrated")
        self.planner.select(self.tid, self.sid, {"catalog_id":old["id"],"file_ids":[calibrated],
                                                "include_labels":False,"expected_revision":0})
        preview = self.planner.batch_preview(self.tid, self.sid)
        with patch.object(download_manifest, "request", side_effect=AssertionError("不应重复读取来源页")):
            batch = self.planner.batch(self.tid, self.sid, {"variant":"raw","include_labels":False,
                "selection_sha256":preview["selection_sha256"],"offset":0,"count":1,"expected_revision":1})
        self.assertEqual(batch["results"][0]["filename"], "M117027072RE.IMG")
        cart = self.planner.cart(self.tid, self.sid)
        self.assertEqual((cart["file_count"], list(cart["groups"])), (2,[c]))
        changed = self.planner.select(self.tid, self.sid, {"catalog_id":current["id"],"file_ids":[calibrated],
                                                "include_labels":False,"expected_revision":cart["revision"]})
        self.assertEqual((changed["file_count"], list(changed["groups"])), (1,[e]))
