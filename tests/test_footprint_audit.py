"""小型临时检索库。所有网络入口使用目录或标签桩，禁止访问影像。"""

import importlib.util
import json
import tempfile
import unittest
from unittest.mock import patch

from planetary_workbench import footprint_audit, footprint_labels, online_search, stereo_pairs
from planetary_workbench.domain import ValidationError
from planetary_workbench.store import TaskStore
from test_search_batches import Portal
from test_search_window import box, quad

SOUTH = dict(kind="rectangle", bounds=dict(west=-180, east=180, south=-90, north=-85))
STRIP = box(178, -87, -179, -86)
BOUNDS = dict(west=77.22656, east=89.06289, south=-87.83056, north=-86.05776)


def row(number, prefix="M", suffix="SE", **changes):
    product = f"{prefix}{number:09d}{suffix}"
    return dict(identifier=product, start_time=f"2023-02-25T08:00:{number % 60:02d}Z",
                image_name=product[:-1], url=f"/mds/shadowcam_published/{number}", **changes)


@unittest.skipUnless(importlib.util.find_spec("shapely"), "足迹检查需要 Shapely")
class FootprintAuditTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = TaskStore(tmp.name)
        self.task = self.store.create_task({"name": "离线核验"})["id"]
        self.searches = online_search.OnlineSearch(self.store)
        self.look = self.enterContext(patch.object(footprint_labels, "lookup",
                                      side_effect=AssertionError("非预期标签请求")))
        self.enterContext(patch("planetary_workbench.download_manifest.request",
                                side_effect=AssertionError("禁止下载文件")))
        self.enterContext(patch.object(online_search, "metadata_request", side_effect=AssertionError("禁止联网")))

    def search(self, rows, limit=100, **options):
        with patch.object(online_search, "fetch", side_effect=Portal(rows, limit=limit)):
            return self.searches.search(self.task, {"region": SOUTH, **options})

    def old(self, rows, limit):
        # 模拟核验功能加入前，保留原始记录与待核验计数。
        with patch.object(footprint_audit.Audit, "apply", side_effect=lambda groups: groups), \
                patch.object(footprint_audit.Audit, "finish"):
            page = self.search(rows, limit)
        self.searches.select(self.task, page["id"], dict(selected=True, ids=[r["id"] for r in page["items"]]))
        return self.searches.page(self.task, page["id"])

    def test_targets_and_moon_named_calibration_both_stores(self):
        for limit in (100, 2):
            with self.subTest(limit=limit):
                page = self.search([row(1, "C"), row(2, "E"), row(3, "S"),
                                    row(4, text_search="calibration", **STRIP), row(5, "X")], limit)
                self.assertEqual((page["catalog_received"], page["received"], page["total_loaded"]), (5, 2, 2))
                self.assertEqual(page["window_unknown"], 1)
                check = page["footprint_audit"]
                self.assertEqual([check[k] for k in ("excluded", "calibration", "earth", "star", "checked")],
                                 [3, 1, 1, 1, 5])
                self.assertEqual(page["spatial_review"]["counts"]["intersects"], 1)
                self.assertEqual(self.searches.page(self.task,page["id"],relation="footprint_pending")["matched"],1)
                self.assertEqual(self.searches.history(self.task)[0]["footprint_audit"], check)
        self.look.assert_not_called()

    def test_legacy_recheck_only_failed_product_preserves_history_and_selection(self):
        for limit in (100, 1):
            with self.subTest(limit=limit):
                rows = [row(8, "E"), row(9), row(10, **STRIP)]
                old = self.old(rows, limit)
                sid = old["id"]
                self.assertNotIn("footprint_audit", old)
                self.assertEqual(old["selected_count"],3)
                # 前次循环的核验来自单景补查。原始未知记录不能因此变为真值。
                portal = Portal([row(9, **STRIP)])
                with patch.object(online_search, "fetch", side_effect=portal):
                    new = self.searches.verify_footprints(self.task, sid)
                self.assertNotEqual(new["id"],sid)
                self.assertEqual(new["region_snapshot"],old["region_snapshot"])
                self.assertEqual(new.get("storage") == "scenes", limit==1)
                self.assertEqual((new["total_loaded"],new["selected_count"],len(new["footprints"])),(2,2,2))
                self.assertEqual(new["footprint_audit"]["recovered"],1)
                self.assertEqual(new["footprint_audit"]["deselected"],1)
                self.assertEqual(new["window_unknown"],0)
                self.assertEqual(len(portal.queries),1)
                self.assertEqual(portal.queries[0]["common-tsvector-text_search"],rows[1]["identifier"])
                self.assertEqual(self.searches.page(self.task,sid),old)
                self.assertGreater(new["items"][0]["region_relation"]["coverage_percent"],0)
                self.assertEqual(self.searches.detail(self.task,new["id"],new["items"][0]["id"])["raw_metadata"],rows[1])
                reviewed = self.searches.review_region(self.task, new["id"])
                self.assertEqual(reviewed["spatial_review"]["counts"]["intersects"],2)
                self.assertEqual(reviewed["items"][0]["footprint_audit"]["status"],"recovered")
        self.look.assert_not_called()

    def test_pending_label_never_becomes_a_footprint(self):
        self.look.side_effect = None
        self.look.return_value = dict(bounds=BOUNDS, version="6.0", url="https://example.invalid/label.xml")
        broken = row(17677937, center_longitude=82.720159, center_latitude=-86.94383,
                     **quad((78.627897,-87.661882),(77.304508,-87.824741),
                            (85.24696,-86.215687),(85.695188,-86.047713)))
        p = self.search([broken])
        self.assertEqual(p["footprint_audit"]["bounds_only"],1)
        entry = p["items"][0]
        self.assertEqual(entry["footprint_audit"]["bounds"],BOUNDS)
        self.assertIsNone(entry["footprint"])
        self.assertNotIn("coverage_percent",entry["region_relation"])
        stored = self.searches.detail(self.task,p["id"],entry["id"])
        self.assertIsNone(stereo_pairs.compact(stored)["footprint"])
        self.assertIsNone(stereo_pairs.selection_item(stored)["footprint"])
        self.assertEqual(self.searches.page(self.task,p["id"],min_coverage=0)["matched"],0)
        with patch.object(online_search, "fetch", side_effect=Portal([broken])):
            p2 = self.searches.verify_footprints(self.task, p["id"])
        self.assertEqual(self.look.call_count,1)
        self.assertEqual(p2["window_unknown"],1)

    def test_crossing_estimate_has_provenance_and_cannot_enter_stereo(self):
        broken = row(1, center_longitude=0, center_latitude=-87,
                     **quad((-1,-88),(1,-86),(1,-88),(-1,-86)))
        self.look.side_effect = footprint_labels.MissingLabel("HTTP 404")
        for limit in (100,1):
            with self.subTest(limit=limit):
                page = self.search([broken,row(2, **STRIP)],limit)
                self.assertEqual((page["footprint_audit"]["estimated"],page["window_unknown"]),(1,0))
                sid = page["id"]
                estimated = self.searches.page(self.task,sid,relation="footprint_estimated")
                self.assertEqual(estimated["matched"],1)
                item = estimated["items"][0]
                self.assertGreater(item["region_relation"]["coverage_percent"], 0)
                self.assertEqual(item["footprint_status"],"estimated")
                self.assertIsNone(stereo_pairs.compact(item)["footprint"])
                self.searches.select_matching(self.task,sid,dict(operation="add",filters={"relation":"footprint_estimated"}))
                self.assertTrue(self.searches.page(self.task,sid)["footprints"][0]["metadata"]["footprint_estimated"])
                self.assertEqual(self.searches.selection(self.task,sid)["items"][0]["footprint_audit"]["status"],"estimated")
                with patch.object(online_search, "fetch",side_effect=Portal([broken])):
                    copy = self.searches.verify_footprints(self.task,sid)
                self.assertEqual(copy["footprint_audit"]["estimated"],1)
                self.assertEqual(copy["footprint_audit"]["recovered"],0)

    def test_local_history_same_camera_and_time_only(self):
        self.search([row(5,**STRIP),row(6,**STRIP)],limit=1)
        self.look.side_effect = footprint_labels.MissingLabel("HTTP 404")
        page = self.search([row(5),row(6)|{"start_time":"2023-02-25T01:00:01Z"}])
        self.assertEqual(page["footprint_audit"]["recovered"],1)
        self.assertEqual(page["footprint_audit"]["remaining"],1)
        self.assertEqual(self.look.call_count,1)
        # 模拟旧版返回的 E/C 混合记录，仍能从另一产品恢复同景足迹。
        old_url = online_search.query_url
        with patch.object(online_search, "query_url", side_effect=lambda c,*a:old_url(c|{"_legacy_mixed":True},*a)):
            page = self.search([row(12,suffix="RE"),row(12,suffix="RC",**STRIP),
                                row(12,suffix="LE"),row(13,"C",suffix="SE")],source="lroc_nac")
        self.assertEqual((page["total_loaded"], page["footprint_audit"]["excluded"]),(3,0))
        self.assertEqual(page["footprint_audit"]["recovered"],1)
        self.assertEqual(page["window_unknown"],2)

    def test_unavailable_does_not_drop_records_or_retry_every_scene(self):
        self.look.side_effect = footprint_labels.SourceUnavailable("暂时失败")
        page = self.search([row(7),row(8),row(9)],limit=2)
        self.assertEqual(self.look.call_count,1)
        self.assertEqual(page["footprint_audit"]["errors"],3)
        self.assertEqual(page["window_unknown"],3)
        self.assertEqual(page["total_loaded"],3)

    def test_registered_label_is_checked_against_file_and_task(self):
        from planetary_workbench.labels import metadata_signature
        from planetary_workbench.search_spatial import raw_outline
        candidate = row(11)
        path = self.store.data_dir / (candidate["identifier"]+".cub")
        path.write_bytes(b"fixture")
        info = path.stat()
        fields = dict(instrument="ShadowCam", target="Moon", observed_at=candidate["start_time"],
                      product_id=candidate["identifier"], footprint=raw_outline(STRIP))
        with self.store.connection() as db:
            db.execute("""INSERT INTO products(id,path,size,mtime_ns,metadata_signature,metadata,indexed_at)
                          VALUES(?,?,?,?,?,?,?)""",
                       ("local",str(path),info.st_size,info.st_mtime_ns,metadata_signature(path),
                        json.dumps(dict(label_metadata=dict(fields=fields))),"fixture"))
            db.execute("INSERT INTO task_products VALUES (?,?,0)",(self.task,"local"))
        pages=[self.search([candidate]),self.search([candidate,row(12,**STRIP)],limit=1)]
        for page in pages:
            self.assertEqual(page["items"][0]["footprint_audit"]["local_product_id"],"local")
            self.assertEqual(page["footprint_audit"]["recovered"],1)
            checked=self.searches.verify_footprints(self.task,page["id"])
            self.assertEqual(checked["items"][0]["footprint_audit"]["local_product_id"],"local")
        self.look.assert_not_called()
        self.look.side_effect = footprint_labels.MissingLabel("HTTP 404")
        path.write_bytes(b"changed fixture")
        self.assertEqual(self.search([candidate])["window_unknown"],1)
        for page in pages:
            with patch.object(online_search,"fetch",side_effect=Portal([candidate])):
                checked=self.searches.verify_footprints(self.task,page["id"])
            item=checked["items"][0]
            self.assertEqual(item["footprint_audit"]["status"],"pending")
            self.assertIsNone(item["footprint"])
            self.assertNotIn("coverage_percent",item["region_relation"])
            self.assertEqual(self.searches.page(self.task,page["id"]),page)

    def test_official_vertices_and_source_still_separate(self):
        from planetary_workbench.search_spatial import raw_outline
        self.look.side_effect = None
        self.look.return_value = dict(geometry=raw_outline(STRIP),version="6.0",url="https://example.invalid/label.xml")
        page = self.search([row(1)])
        self.assertEqual(page["footprint_audit"]["recovered"],1)
        self.assertEqual(page["items"][0]["footprint_audit"]["version"],"6.0")
        self.assertEqual(page["spatial_review"]["counts"]["intersects"],1)
        self.assertNotIn("pgg_search",self.searches.detail(self.task,page["id"],page["items"][0]["id"])["raw_metadata"])

    def test_combined_filter_counts_after_exclusion_and_no_cross_camera(self):
        first = Portal([row(10, "S"),row(1,**STRIP)],limit=1)
        second = Portal([row(2,suffix="RE",**STRIP),row(2,suffix="RC",**STRIP)])
        with patch.object(online_search, "fetch", side_effect=lambda url:
                          (first if "luna_shadowcam_pds" in url else second)(url)):
            page = self.searches.search(self.task,dict(source="combined",region=SOUTH))
        self.assertEqual((page["catalog_received"],page["received"],page["total_loaded"]),(3,2,2))
        self.assertEqual(page["source_counts"],{"shadowcam":1,"lroc_nac":1})
        self.assertEqual(page["footprint_audit"]["checked"],3)
        self.assertEqual(page["footprint_audit"]["excluded"],1)
        new = self.searches.verify_footprints(self.task,page["id"])
        self.assertEqual((new["total_loaded"], new["received"], new["merged_products"]),(2,2,0))
        self.assertEqual(new["footprint_audit"]["excluded"],1)

    def test_stop_or_wrong_task_no_partial_snapshot(self):
        old = self.old([row(18),row(19)],1)
        other = self.store.create_task({"name":"其他"})["id"]
        with self.assertRaises(KeyError):
            self.searches.verify_footprints(other,old["id"])
        def stop(_):
            progress = self.searches.progress(self.task)
            self.assertEqual(progress["stage"],"verify_footprints")
            self.searches.progress(self.task,progress["request_id"])
            return Portal([row(18,**STRIP)])(_)
        with patch.object(online_search,"fetch",side_effect=stop),self.assertRaisesRegex(ValidationError,"停止"):
            self.searches.verify_footprints(self.task,old["id"])
        self.assertFalse(self.searches.progress(self.task)["running"])
        self.assertEqual(self.searches.page(self.task,old["id"]),old)
        self.assertEqual(len(self.searches.history(self.task)),1)

    def test_only_confirmed_outside_removed_and_truncation_preserved(self):
        old = self.old([row(18),row(19)],1)
        self.look.side_effect = footprint_labels.MissingLabel("HTTP 404")
        with self.searches.connection() as db:
            db.execute("UPDATE searches SET document=json_set(document,'$.truncated',1) WHERE id=?",(old["id"],))
        with patch.object(online_search, "fetch", side_effect=Portal(
                [row(18,**box(0,10,10,20)),row(19,**STRIP)|{"start_time":"2023-02-25T07:00:00Z"}])):
            page = self.searches.verify_footprints(self.task, old["id"])
        self.assertEqual((page["footprint_audit"]["outside"],page["total_loaded"],page["window_unknown"]),(1,1,1))
        self.assertTrue(page["truncated"])
        self.assertTrue(page["items"][0]["selected"])
        self.assertEqual(page["items"][0]["product_id"],row(19)["identifier"])

