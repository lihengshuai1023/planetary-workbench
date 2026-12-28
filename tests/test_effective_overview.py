"""主地图有效区汇总，离线检索及临时缓存。"""
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from planetary_workbench import coverage_grid as cg, effective_coverage as ec, online_search
from planetary_workbench.archive_files import attrs
from planetary_workbench.domain import ValidationError
from planetary_workbench.service import WorkbenchService
from test_production_rasters import REGION
from test_stereo_pairs import rows, search


@unittest.skipUnless(all(importlib.util.find_spec(k) for k in ("numpy", "shapely", "pyproj", "PIL")),
                     "需要等面积网格与图像依赖")
class EffectiveOverviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.svc = WorkbenchService(self.root / "state")
        self.tid = self.svc.store.create_task({"name": "有效区概览"})["id"]
        self.svc.store.update_task(self.tid, {"revision": 1, "task": {"name": "有效区概览"}, "region": REGION})
        self.grid = cg.Grid(self.svc.store.get_task(self.tid)["region"])
        self.half = self.grid.inside & ((1 << (self.grid.w * self.grid.h // 2)) - 1)
        page = search(self.svc, self.tid)
        self.sid = page["id"]
        self.ids = [item["id"] for item in page["items"]]
        self.a, self.b = map(ec.scene_id, self.ids)

    def view(self, scope="all", **body):
        with patch.object(online_search, "fetch", side_effect=AssertionError("查看概览不应联网")), \
                patch.object(ec, "analyze", side_effect=AssertionError("查看概览不应启动分析")):
            data = self.svc.effective.view(self.tid, self.sid, dict(overview=True, scope=scope, **body))
        json.dumps(data, allow_nan=False)
        return data

    def save(self, scene, bits=None, status="estimated", **meta):
        ec.save(self.svc.searches, self.tid, self.grid, scene, dict(status=status, **meta), bits)

    def test_same_scene_two_products_and_disjoint_masks(self):
        self.save(self.a, self.half)
        self.save(self.b, self.grid.inside ^ self.half)
        report = self.view()
        self.assertEqual((report["total"], report["known"]), (2, 2))
        self.assertGreaterEqual(report["partition_estimate"]["count"], 1)
        self.assertGreater(report["partition_estimate"]["memory_mb"], 0)
        with patch("planetary_workbench.effective_partitions.plan_grid", side_effect=ValidationError("预算不足")):
            limited = self.view()
        self.assertEqual(limited["partition_estimate"]["error"], "预算不足")
        self.assertEqual(limited["coverage"], report["coverage"])
        self.assertEqual((report["coverage"], report["overlap"]), (100, 0))
        self.assertEqual(report["layers"]["valid"], cg.overlay(self.grid, self.grid.inside, ec.PALETTE["valid"]))
        self.assertEqual(self.view("page", ids=self.ids[::-1])["items"][0]["id"], self.ids[-1])
        self.assertEqual(self.view("page", ids=[self.ids[0]])["coverage"], self.grid.percent(self.half))
        self.save(self.a, self.grid.inside)
        report = self.view()
        repeated = self.grid.inside ^ self.half
        self.assertEqual(report["overlap"], self.grid.percent(repeated))
        self.assertEqual(report["layers"]["common"], cg.overlay(self.grid, repeated, ec.PALETTE["common"]))
        self.assertEqual(self.svc.effective.view(self.tid, self.sid, {"ids": self.ids})["common"], report["overlap"])

    def test_pending_unknown_failed_zero_and_cache_revalidation(self):
        self.assertEqual(self.view()["pending"], 2)
        self.save(self.a, status="unknown", reason="无投影")
        self.save(self.b, status="failed", reason="读取异常")
        report = self.view()
        self.assertEqual((report["unknown"], report["failed"], report["pending"]), (1, 1, 0))
        self.assertEqual((report["coverage"], report["overlap"], report["layers"]), (None, None, {}))
        local = self.root / "sample.tif"
        local.write_bytes(b"fixture")
        self.save(self.b, 0, local_path=str(local), local_attrs=attrs(local.stat()))
        report = self.view()
        self.assertEqual((report["coverage"], report["overlap"], report["known"]), (0, 0, 1))
        self.assertEqual(report["items"][0]["scene"], self.b)
        self.assertNotIn("local_path", report["items"][0]["meta"])
        local.write_bytes(b"changed")
        self.assertEqual(self.view()["pending"], 1)
        self.save(self.a, coverage=50)
        report = self.view()
        self.assertIsNone(report["coverage"])
        self.assertEqual(report["failed"], 1)
        self.svc.store.update_task(self.tid, {"revision": 2, "task": {"name": "新区"}, "region": dict(REGION, holes=[])})
        self.assertEqual(self.view()["pending"], 2)

    def test_indexed_selection_across_pages_and_polar_outline(self):
        from shapely.geometry import Polygon
        strip = Polygon([(-176.93, -84.95), (-175.72, -84.96), (174.94, -87.96), (172.11, -87.93)])
        records = [dict(identifier=f"M{100000000+i}SE", pgg_search=strip.wkb_hex) for i in range(52)]
        cap = dict(kind="rectangle", bounds=dict(west=-180, east=180, south=-90, north=-80))
        fixtures = [([dict(dataset=online_search.DATASETS[k][0], total_count=len(data), data=data)], "fixture")
                    for k, data in (("shadowcam", records), ("lroc_nac", []))]
        with patch.object(online_search, "fetch", side_effect=fixtures):
            page = self.svc.searches.search(self.tid, {"source": "combined", "region": cap})
        self.sid = page["id"]
        self.assertEqual(page["storage"], "scenes")
        self.grid = cg.Grid(page["region_snapshot"])
        for i, row in enumerate(records):
            self.save(ec.scene_id(row["identifier"]), self.grid.inside if i == 51 else 0)
        self.assertEqual(self.view("selected")["total"], 0)
        first = page["items"][0]["id"]
        last = self.svc.searches.page(self.tid, self.sid, 50)["items"][-1]["id"]
        self.svc.searches.select(self.tid, self.sid, {"ids": [last, first], "selected": True})
        chosen = self.view("selected")
        self.assertEqual([row["id"] for row in chosen["items"]], [first, last])
        self.assertEqual(chosen["items"][1]["footprint"]["pole"], "south")
        self.assertNotIn("raw_metadata", chosen["items"][1])
        self.assertEqual(self.view("page", ids=[last])["coverage"], 100)
        report = self.view()
        self.assertEqual((report["known"], report["coverage"], report["overlap"], len(report["items"])),
                         (52, 100, 0, 50))

    def test_wrong_scope_cannot_select_arbitrary_cache(self):
        for scope, ids in [("other", []), ("page", []), ("selected", self.ids), ("all", [self.ids[0]]),
                           ("page", self.ids * 26), ("page", ["luna_shadowcam_pds:M000000001SE"])]:
            with self.subTest(scope=scope), self.assertRaises(ValidationError):
                self.view(scope, ids=ids)
        other = self.svc.store.create_task({"name": "另一个任务"})["id"]
        with self.assertRaises(KeyError):
            self.svc.effective.view(other, self.sid, {"overview": True, "scope": "all"})


if __name__ == "__main__":
    unittest.main()
