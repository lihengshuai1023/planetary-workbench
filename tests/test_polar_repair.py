"""只模拟 SER 目录。不读取、下载或修改任何实际影像。"""
import json
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from planetary_workbench import online_search as search
from planetary_workbench.domain import ValidationError
from planetary_workbench.store import TaskStore
from test_search_batches import Portal
from test_search_window import box

CAP = dict(west=-180, east=180, south=-90, north=-75)
DAY = dict(start_date="2024-04-05", end_date="2024-04-05")


def image(number, lon, lat, kind="SE"):
    return dict(identifier=f"M{number:09d}{kind}", start_time=f"2024-04-05T{number:02d}:00:00Z",
                **box(lon, lat, lon+1, lat+1))


class PolarRepairTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = TaskStore(folder.name)
        self.task = self.store.create_task({"name": "极区补查"})["id"]
        self.client = search.OnlineSearch(self.store)
        self.payload = dict(use_region=False, query_bounds=CAP, **DAY)

    def test_local_after_dedup_and_unknown_retained(self):
        rows = [image(1, 40, 20), image(2, 151, -87), image(3, -75, -81), image(4, 110, 75),
                image(15, 179, -83), image(22, 0, 10) | {"pgg_search": None}]
        portal = Portal(rows, limit=2)
        with patch.object(search, "fetch", side_effect=portal):
            result = self.client.search(self.task, self.payload)
        self.assertGreater(len(portal.queries), 1)
        self.assertTrue(all("common-geography-pgg_search" not in q for q in portal.queries))
        self.assertFalse(result["truncated"])
        self.assertFalse(result["needs_repair"])
        self.assertEqual(result["catalog_received"], result["catalog_total"])
        self.assertEqual((result["catalog_total"],result["received"],result["window_unknown"]), (6,4,1))
        self.assertEqual({i["product_id"] for i in result["items"]}, {rows[i]["identifier"] for i in (1,2,4,5)})
        self.assertEqual(result["criteria"]["bounds"], CAP)
        with self.assertRaises(ValidationError):
            self.client.complete(self.task, result["id"])

    def test_untruncated_old_index_expanded_study_and_nac_variants(self):
        rows = [image(2, 179, -82,"LC"), image(11, 179, -82,"RE")]
        payload = dict(source="lroc_nac", region=dict(kind="rectangle", bounds=CAP | {"east":15}),
                       rim_m=100000, **DAY)
        with patch.object(search.search_window, "needs_local", return_value=False), \
             patch.object(search,"fetch",side_effect=Portal(rows,limit=1)):
            old = self.client.search(self.task,payload)
        self.assertEqual(old["storage"],"scenes")
        self.assertFalse(old["truncated"])
        sid=old["id"]
        self.client.select(self.task,sid,dict(ids=[i["id"] for i in old["items"]],selected=True))
        self.assertTrue(self.client.page(self.task,sid)["needs_repair"])
        self.assertTrue(self.client.history(self.task)[0]["needs_repair"])
        original = self.client._record(self.task,sid)
        more = rows + [image(2,179,-82,"LE"), image(2,179,-82,"RE"), image(12,77,-74,"LE"),
                       image(12,77,-74,"LC"), image(4,10,33,"RE")]
        # 同一观测时刻有三个产品，子批至少能容纳这三条。
        portal=Portal(more,limit=3)
        with patch.object(search,"fetch",side_effect=portal):
            page = self.client.complete(self.task,sid)
        self.assertEqual(page["criteria"],old["criteria"])
        self.assertEqual(page["region_snapshot"],old["region_snapshot"])
        self.assertEqual((page["previous_count"],page["added_count"],page["missing_count"]),(2,2,0))
        self.assertEqual((page["selected_count"],page["total_loaded"],page["received"]),(2,4,6))
        self.assertFalse(page["truncated"])
        self.assertEqual(page["completed_from"],sid)
        self.assertEqual(self.client.history(self.task)[0]["added_count"],2)
        self.assertNotEqual(sid,page["id"])
        self.assertEqual(self.client.select_additions(self.task,page["id"]),{"selected_count":2})
        selected=self.client.page(self.task,page["id"],order="selected_desc")["items"][:2]
        self.assertEqual({i["scene_id"] for i in selected},{"M000000002R","M000000012L"})
        self.assertTrue(all(i["selected"] for i in selected))
        self.assertEqual(tuple(self.client._record(self.task,sid)[0]),tuple(original[0]))
        with self.assertRaises(ValidationError):
            self.client.select_additions(self.task,sid)

    def test_combined_uses_only_date_windows_and_counts_before_scene_merge(self):
        portals = {"shadowcam":Portal([image(1,121,-84),image(4,11,70)],limit=1),
                   "lroc_nac":Portal([image(6,25,-83,"LE"),image(6,25,-83,"LC"),image(3,61,66,"RE")],limit=2)}
        def fetch(url):
            dataset,=json.loads(parse_qs(urlsplit(url).query)["MDS_SEARCH"][0])["datasets"]
            return portals["shadowcam" if dataset==search.DATASETS["shadowcam"][0] else "lroc_nac"](url)
        with patch.object(search,"fetch",side_effect=fetch):
            page=self.client.search(self.task,self.payload | dict(source="combined"))
        self.assertEqual(page["source_counts"],{"shadowcam":1,"lroc_nac":2})
        self.assertEqual((page["catalog_total"],page["catalog_received"],page["total_loaded"]),(5,5,2))
        self.assertTrue(all("common-geography-pgg_search" not in q for p in portals.values() for q in p.queries))

    def test_truncation_even_when_all_initial_records_outside_and_cancel_before_publish(self):
        rows = [image(1,18,7),image(2,28,-84)]
        with patch.object(search, "fetch", side_effect=Portal(rows,limit=1,unavailable=True)):
            page=self.client.search(self.task,self.payload)
        self.assertTrue(page["truncated"])
        self.assertEqual(page["total_loaded"],0)
        self.assertIsNone(page["total_reported"])
        self.assertEqual((page["catalog_received"],page["catalog_total"]),(1,2))
        def stop(url):
            progress=self.client.progress(self.task)
            self.client.progress(self.task,progress["request_id"])
            return Portal(rows)(url)
        with patch.object(search, "fetch", side_effect=stop),self.assertRaisesRegex(ValidationError,"停止"):
            self.client.complete(self.task,page["id"])
        self.assertEqual(len(self.client.history(self.task)),1)
        with patch.object(search, "fetch", side_effect=Portal(rows)):
            repaired=self.client.complete(self.task,page["id"])
        self.assertEqual((repaired["added_count"],repaired["total_loaded"]),(1,1))
        self.assertFalse(repaired["truncated"])

    def test_retry_does_not_mark_original_scenes_new_or_drop_missing_checks(self):
        rows = [image(1,179,-85),image(8,179,-82),image(17,20,-83)]
        with patch.object(search.search_window,"needs_local",return_value=False), \
             patch.object(search,"fetch",side_effect=Portal(rows[:2])):
            old=self.client.search(self.task,self.payload)
        self.client.select(self.task,old["id"],dict(ids=[i["id"] for i in old["items"]],selected=True))
        with patch.object(search,"fetch",side_effect=Portal(rows,limit=1,unavailable=True)):
            partial=self.client.complete(self.task,old["id"])
        self.assertEqual((partial["truncated"],partial["missing_selected"]),(True,1))
        self.client.select(self.task,partial["id"],dict(ids=[partial["items"][0]["id"]],selected=False))
        with patch.object(search,"fetch",side_effect=Portal(rows)):
            result=self.client.complete(self.task,partial["id"])
        self.assertEqual((result["completed_from"],result["retried_from"]),(old["id"],partial["id"]))
        self.assertEqual(result["added_count"],1)
        self.assertEqual([i["product_id"] for i in result["items"] if i["selected"]],[rows[1]["identifier"]])
        self.client.select_additions(self.task,result["id"])
        self.assertEqual(self.client.selection(self.task,result["id"])["selected_ids"],[result["items"][2]["id"]])
