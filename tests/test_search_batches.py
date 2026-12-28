"""用按 UTC 闭区间查询、每次最多返回 5000 条的离线 SER 验证自动分批。"""

import csv
import hashlib
import io
import json
import importlib.util
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from planetary_workbench import online_search, download_manifest, search_batches
from planetary_workbench.catalog import Catalog
from planetary_workbench.domain import ValidationError
from planetary_workbench.store import TaskStore
from test_transfers import Body, FIXTURES


class Portal:
    def __init__(self, rows, *, ignore_time=False, unavailable=False, limit=5000):
        self.limit = limit
        self.rows = [(datetime.fromisoformat(r["start_time"]), r) for r in rows]
        self.ignore_time = ignore_time
        self.unavailable = unavailable
        self.queries = []

    def __call__(self, url):
        params = json.loads(parse_qs(urlsplit(url).query)["MDS_SEARCH"][0])
        dataset, = params["datasets"]
        query = params["query"]
        self.queries.append(query)
        if len(self.queries) > 128:
            raise AssertionError("分批没有收敛")
        if self.unavailable and len(self.queries) > 1:
            raise ValidationError("SER 检索网络失败")
        rows = self.rows
        period = query.get(dataset + "-timestamptz-start_time")
        if period and not self.ignore_time:
            mode, start, end = period.split(",")
            lower, upper = datetime.fromisoformat(start), datetime.fromisoformat(end)
            if mode != "rng" or lower > upper:
                raise AssertionError(period)
            rows = [(ts, row) for ts, row in rows if lower <= ts <= upper]
        level = query.get(dataset + "-selectval-edr_cdr_indicator")
        if level:
            rows = [(ts, row) for ts, row in rows
                    if row.get("edr_cdr_indicator", row["identifier"][-1]+"DR") == level]
        result = [{"dataset": dataset, "total_count": str(len(rows)),
                   "data": [row for _, row in rows[:self.limit]]}]
        return result, hashlib.sha256(json.dumps(result).encode()).hexdigest()


def shadowcam_rows():
    start = datetime(2023, 1, 1, tzinfo=timezone.utc)
    rows = [{"identifier": f"M{i:09d}SE", "start_time": (start + timedelta(hours=6*i)).isoformat(),
             "resolution": 1 + i / 10000} for i in range(5053)]
    # 首次响应没有最早和最晚的记录，不能用首批样本的时间范围代替用户条件。
    return rows[20:5020:2] + rows[21:5020:2] + rows[:20] + rows[5020:]


class BatchedSearchTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = TaskStore(folder.name)
        self.tid = self.store.create_task({"name": "自动分批"})["id"]
        self.search = online_search.OnlineSearch(self.store)

    def run_search(self, portal, **criteria):
        with patch.object(online_search, "fetch", side_effect=portal):
            page = self.search.search(self.tid, {"source": "shadowcam", "text": "M",
                                                "use_region": False, **criteria})
        self.sid = page["id"]
        self.assertGreater(len(portal.queries), 1)
        return page

    def test_open_dates_global_sort_tail_selection_export_and_reopen(self):
        rows = shadowcam_rows()
        for row in rows:
            row.update(lines=int(row["identifier"][1:-2])+1, line_samples=3144)
        portal = Portal(rows)
        region = {"kind": "rectangle", "bounds": {"west": -80, "east": -77, "south": -88, "north": -87}}
        result = self.run_search(portal, use_region=True, region=region, max_resolution=2)
        self.assertFalse(result["truncated"])
        self.assertEqual((result["total_reported"], result["total_loaded"], result["matched"]), (5053,) * 3)
        for query in portal.queries:
            self.assertEqual(query["common-tsvector-text_search"], "M")
            self.assertNotIn("common-geography-pgg_search",query)
            self.assertEqual(result["criteria"]["bounds"], region["bounds"])
            self.assertEqual(query["luna_shadowcam_pds-float8-resolution"], "rng,0,2")
        with patch.object(online_search, "fetch", side_effect=AssertionError("离线操作不应重新检索")):
            last = self.search.page(self.tid, self.sid, offset=5050, order="resolution_asc")
            self.assertFalse(last["has_more"])
            self.assertEqual([r["product_id"] for r in last["items"]],
                             ["M000005050SE", "M000005051SE", "M000005052SE"])
            sizes = self.search.page(self.tid, self.sid, offset=5050, order="size_desc")
            self.assertEqual([r["size_estimates"]["raw"] for r in sizes["items"]], [9432,6288,3144])
            # 模拟升级前的按景索引。首次按大小排序也应能从记录中读取维度。
            with self.search.connection() as db:
                db.execute("ALTER TABLE search_scenes DROP COLUMN min_bytes")
            old = online_search.OnlineSearch(self.store)
            self.assertEqual(old.page(self.tid,self.sid,order="size_desc")["items"][0]["product_id"],"M000005052SE")
            latest = self.search.page(self.tid, self.sid, order="newest")["items"][0]
            self.assertEqual(latest["id"], last["items"][-1]["id"])
            self.assertEqual(self.search.detail(self.tid, self.sid, latest["id"])["raw_metadata"]["identifier"],
                             latest["product_id"])
            selected = [next(row for row in result["items"] if row["id"] != latest["id"]), latest]
            self.search.select(self.tid, self.sid, {"ids": [v["id"] for v in selected], "selected": True})
            reopened = online_search.OnlineSearch(self.store)
            self.assertEqual([r["id"] for r in reopened.history(self.tid)], [self.sid])
            reviewed = reopened.review_region(self.tid, self.sid)
            self.assertEqual(sum(reviewed["spatial_review"]["counts"].values()), 5053)
            self.assertEqual(reviewed["selected_count"], 2)
            self.assertEqual(reviewed["region_snapshot"], result["region_snapshot"])
            found = reopened.page(self.tid, self.sid, q=latest["product_id"])
            self.assertEqual(found["matched"], 1)
            self.assertTrue(found["items"][0]["selected"])
            exported = list(csv.DictReader(io.StringIO(reopened.export(self.tid, self.sid).lstrip("\ufeff"))))
            self.assertCountEqual([r["product_id"] for r in exported], [v["product_id"] for v in selected])

    def test_single_day_nac_pairing_preserves_both_camera_sides_and_microsecond_edges(self):
        day = datetime(2024, 2, 29, tzinfo=timezone.utc)
        rows = []
        for level in ("EDR", "CDR"):
            for i in range(3105):
                stamp = day + timedelta(microseconds=(i // 2) * 86_399_999_999 // 1552)
                rows.append({"identifier": f"M146372{i // 2:04d}{'LR'[i % 2]}{level[0]}",
                             "start_time": stamp.isoformat(" "), "edr_cdr_indicator": level})
        rows.extend([{"identifier": "EARLIER", "start_time": (day - timedelta(microseconds=1)).isoformat()},
                     {"identifier": "LATER", "start_time": (day + timedelta(days=1)).isoformat()}])
        portal = Portal(rows, limit=2000)
        page = self.run_search(portal, source="lroc_nac", start_date="2024-02-29", end_date="2024-02-29")
        self.assertTrue(all(q.get("luna_lroc_pds_nac_edrcdr-selectval-edr_cdr_indicator")=="EDR"
                            for q in portal.queries))
        self.assertFalse(page["truncated"])
        self.assertEqual((page["total_reported"], page["total_loaded"], page["matched"]), (3105, 3105, 3105))
        self.assertEqual(sum(page["spatial_review"]["counts"].values()), 3105)
        pair = self.search.page(self.tid, self.sid, q="M1463720000")
        self.assertCountEqual([r["scene_id"] for r in pair["items"]], ["M1463720000L", "M1463720000R"])
        last = self.search.page(self.tid, self.sid, q="M1463721552LC")
        self.assertEqual(last["matched"], 1)
        self.assertEqual(last["items"][0]["product_ids"], ["M1463721552LE"])
        chosen = page["items"] + last["items"]
        ids = [v["id"] for v in chosen]
        self.search.select(self.tid, self.sid, {"ids":list(reversed(ids)),"selected":True})
        first = self.search.selection(self.tid, self.sid)
        tail = self.search.selection(self.tid, self.sid, 50)
        self.assertEqual((first["has_more"], tail["has_more"]), (True,False))
        self.assertEqual([v["id"] for v in first["items"]], ids[:50])
        self.assertEqual([v["id"] for v in tail["items"]], ids[50:])
        self.assertEqual(first["selected_ids"], ids)
        self.assertEqual(tail["selected_ids"], ids)
        self.assertIsNone(tail["items"][0]["footprint"])
        planner = download_manifest.DownloadPlanning(self.search)
        snap = planner.batch_preview(self.tid, self.sid)
        self.assertEqual(snap["selection_key"], first["selection_key"])
        self.assertNotIn("selection_aliases", snap)
        # 旧索引只保存 CDR 号时，批量顺序仍用原始产品，筛选外提示跟随当前按景索引。
        legacy = ids[-1][:-1]+"C"
        with self.search.connection() as db:
            db.execute("UPDATE searches SET selection=? WHERE id=?", (json.dumps([legacy]), self.sid))
        filtered = self.search.page(self.tid, self.sid, q="M1463720000")
        snap = planner.batch_preview(self.tid, self.sid)
        self.assertEqual(snap["selection_key"], filtered["selection_key"])
        self.assertEqual(snap["ids"], [legacy])
        self.assertEqual(snap["selection_aliases"], {legacy: filtered["outside_selection"][0]})

    def test_partial_response_stays_incomplete_on_network_error_or_ignored_date(self):
        for options in ({"unavailable": True}, {"ignore_time": True}):
            with self.subTest(**options):
                result = self.run_search(Portal(shadowcam_rows(), **options))
                self.assertTrue(result["truncated"])
                self.assertEqual((result["total_reported"], result["total_loaded"]), (5053, 5000))
                restored = online_search.OnlineSearch(self.store).page(self.tid, self.sid)
                self.assertTrue(restored["truncated"])
                self.assertEqual(restored["matched"], 5000)

    @unittest.skipUnless(importlib.util.find_spec('shapely'), '需要极区复核依赖')
    def test_historical_retry_preserves_polar_snapshot_selection_and_manifest_sources(self):
        from shapely.geometry import Polygon
        ref = json.loads((FIXTURES/"ser_shadowcam.json").read_text())[0]["data"][0]
        rows = [ref, dict(ref, identifier="M000000001SE", start_time="2023-10-11T00:00:00Z",
                          pgg_search=Polygon([(lon,-86) for lon in (45,135,-135,-45)]).wkb_hex)]
        region = dict(kind="polar_rectangle", pole="south", extent=[-23254,-43505,36825,22844])
        old = self.run_search(Portal(rows, unavailable=True, limit=1), region=region, use_region=True)
        self.assertTrue(old["truncated"])
        item = old["items"][0]
        self.search.select(self.tid, old["id"], {"ids":[item["id"]],"selected":True})
        with patch.object(online_search, "fetch", side_effect=Portal(rows, limit=1)):
            page = self.search.complete(self.tid, old["id"])
        self.assertNotEqual(old["id"], page["id"])
        self.assertFalse(page["truncated"])
        self.assertEqual(page["region_snapshot"], old["region_snapshot"])
        self.assertEqual((page["selected_count"],len(page["footprints"])),(1,1))
        self.assertEqual(self.search.page(self.tid, old["id"])["matched"],1)
        sid = page["id"]
        self.assertEqual(self.search.selection(self.tid,sid)["items"][0]["footprint"]["pole"],"south")
        local = Catalog(self.store,self.search)
        img = self.store.data_dir/"M000000001SE.IMG"
        img.write_bytes(b"fixture")
        local.import_path(self.tid,str(img))
        local.select_all(self.tid,True)
        footprint, = local.footprints(self.tid,sid)
        self.assertEqual(footprint["metadata"]["search_id"],sid)
        self.assertEqual(footprint["metadata"]["footprint"]["pole"],"south")
        results = self.search.page(self.tid, sid, order="coverage_desc", relation="intersects", min_coverage=50)
        self.assertEqual(results["matched"],1)
        self.assertEqual(results["items"][0]["product_id"], "M000000001SE")
        self.assertEqual(self.search.page(self.tid,sid,order="selected_asc")["items"][-1]["id"],item["id"])
        planner = download_manifest.DownloadPlanning(self.search)
        snap = planner.batch_preview(self.tid,sid)
        with patch.object(download_manifest, "request",
                          return_value=Body(item["source_url"],(FIXTURES/"file_links_shadowcam.html").read_bytes())):
            plan=planner.batch(self.tid,sid,dict(variant="raw",include_labels=True,expected_revision=0,
                               selection_sha256=snap["selection_sha256"],count=1,offset=0))
        manifest=planner.create(self.tid,sid,dict(target_directory="",expected_revision=plan["revision"]))
        self.assertEqual(manifest["file_count"],2)
        self.assertEqual(len(manifest["query_batches"]),page["batch_count"])
        self.assertFalse(manifest["search_incomplete"])

    def test_oversize_first_response_and_dense_time_cluster(self):
        rows = shadowcam_rows()[:6]
        for n,row in enumerate(rows):
            row["start_time"] = f"2012-10-11T12:00:00.{n:06}Z"
        options=dict(source='shadowcam',start_date="2010-01-01",end_date="2025-12-31",use_region=False)
        portal = Portal(rows, limit=2)
        with patch.object(online_search,"fetch",side_effect=portal):
            page = self.search.search(self.tid, options)
        self.assertEqual((page["truncated"],page["total_loaded"]),(False,6))
        portal = Portal(rows)
        def oversized(url):
            data = portal(url)
            if len(portal.queries)==1:
                raise search_batches.ResponseTooLarge("oversize")
            return data
        with patch.object(online_search,"fetch",side_effect=oversized):
            page = self.search.search(self.tid, options)
        self.assertEqual((page["truncated"],page["total_reported"],page["total_loaded"]),(False,6,6))
