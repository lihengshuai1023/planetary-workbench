import copy
import csv
import importlib.util
import io
import json
import math
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from planetary_workbench import online_search, polar_coverage, search_spatial
from planetary_workbench.domain import ValidationError
from planetary_workbench.service import WorkbenchService
from test_search_spatial import box

REGION = {"geometry": box(126, -89.01, 132, -88.92)}
# ShadowCam M018922382SE 的四个源顶点，按原顺序保留。
CORNERS = [
    [104.995128, -87.496954],
    [100.894012, -87.553049],
    [-108.404145, -87.252163],
    [-112.138243, -87.201602],
]
OUTLINE = {"type": "Polygon", "coordinates": [CORNERS + [CORNERS[0]]]}


@unittest.skipUnless(importlib.util.find_spec("shapely"), "需 Shapely")
class PolarTests(unittest.TestCase):
    def test_frozen_legacy_wkb_recovered_without_planar_repair(self):
        from shapely.geometry import shape

        raw = {"pgg_search": shape(OUTLINE).wkb_hex}
        self.assertIsNone(online_search.footprint(raw)[0])
        item = {"footprint": None, "raw_metadata": raw}
        before = copy.deepcopy(item)
        result, stats = search_spatial.review([item], REGION)
        self.assertEqual(stats["method"], polar_coverage.METHOD)
        self.assertEqual(result[0]["region_relation"]["status"], "intersects")
        self.assertGreater(result[0]["region_relation"]["coverage_percent"], 0)
        self.assertEqual(result[0]["footprint"]["pole"], "south")
        self.assertEqual(before, item)
        self.assertEqual(result[0]["raw_metadata"], raw)

    def test_both_poles_and_seam_with_known_spherical_area(self):
        for sign in (1, -1):
            region = {"geometry": box(178.3, 85 * sign, 179.2, 86 * sign)}
            items = [
                {"footprint": box(175, 84 * sign, -175, 87 * sign)},
                {"footprint": box(-20, 84 * sign, 20, 87 * sign)},
            ]
            result, stats = search_spatial.review(items, region)
            self.assertEqual(stats["pole"], "north" if sign > 0 else "south")
            self.assertEqual([v["region_relation"]["coverage_percent"] for v in result], [100, 0])
            exact = (
                1737400**2 * math.radians(0.9) * (math.sin(math.radians(86)) - math.sin(math.radians(85)))
            )
            self.assertAlmostEqual(stats["study_area_m2"] / exact, 1, delta=0.00001)

    def test_holes_multiple_parts_touch_and_unresolved_are_distinct(self):
        left = box(-8, -85, -4, -82)["coordinates"] + box(-7, -84, -5, -83)["coordinates"]
        right = box(4, -85, 8, -82)["coordinates"] + box(5, -84, 7, -83)["coordinates"]
        region = {"geometry": {"type": "MultiPolygon", "coordinates": [left, right]}}
        outlines = [
            box(-10, -86, -2, -81),
            box(-6.9, -83.9, -5.1, -83.1),
            box(8, -82, 9, -81),
            box(0, 50, 1, 51),
            None,
            {"type": "Polygon", "coordinates": [[[0, -85], [2, -83], [0, -83], [2, -85], [0, -85]]]},
        ]
        result, stats = search_spatial.review([{"footprint": g} for g in outlines], region)
        self.assertEqual(stats["counts"], dict(intersects=1, disjoint=1, touches=1, not_checked=3))
        self.assertAlmostEqual(result[0]["region_relation"]["coverage_percent"], 50)
        self.assertEqual(result[2]["region_relation"]["coverage_percent"], 0)
        self.assertNotIn("coverage_percent", result[-1]["region_relation"])
        self.assertTrue(search_spatial.matches(result[2], "touches"))

    @unittest.skipUnless(importlib.util.find_spec("pyproj"), "参照计算需 PyProj")
    def test_independent_projection_and_spherical_area_agree(self):
        from pyproj import Geod, Proj
        from shapely.geometry import Polygon

        for sign in (1, -1):
            projection = Proj(proj="gnom", R=1737400, lat_0=90 * sign, lon_0=0)
            ring = [(x, sign * abs(y)) for x, y in CORNERS]
            polygon = Polygon([polar_coverage.project(p, sign) for p in ring])
            for p in ring:
                self.assertLess(math.dist(projection(*p), polar_coverage.project(p, sign)), 1e-6)
            area, _ = Geod(a=1737400, f=0).polygon_area_perimeter(*zip(*ring))
            self.assertAlmostEqual(polar_coverage.spherical_area(polygon) / abs(area), 1, delta=1e-9)

    def test_budget_failure_does_not_imply_zero_coverage(self):
        for settings in ({"max_vertices": 4}, {"max_seconds": 0, "clock": iter([0, 1]).__next__}):
            items, _ = search_spatial.review([{"footprint": OUTLINE}], REGION, **settings)
            self.assertEqual(items[0]["region_relation"]["status"], "not_checked")
            self.assertNotIn("coverage_percent", items[0]["region_relation"])

    def test_order_minimum_export_and_reopening_keep_unfiltered_selection(self):
        from shapely.geometry import shape

        fixture = Path(__file__).parent / "fixtures/ser_shadowcam.json"
        response = json.loads(fixture.read_text())
        rows = response[0]["data"]
        rows[:] = [
            dict(rows[0], identifier=f"M{i:09d}SE", pgg_search=shape(g).wkb_hex if g else "")
            for i, g in enumerate([None, box(0, -82, 1, -81), OUTLINE, box(124, -89.2, 135, -88.6)])
        ]
        response[0]["total_count"] = len(rows)
        with tempfile.TemporaryDirectory() as scratch:
            service = WorkbenchService(scratch)
            tid = service.store.create_task({"name": "极区检索"})["id"]
            client = service.searches
            draft = {
                "kind": "rectangle",
                "bounds": {"west": 126, "south": -89.01, "east": 132, "north": -88.92},
            }
            with patch.object(online_search, "fetch", return_value=(response, "fixture")):
                # 查询框需同时包含区外样本，覆盖率仍以原研究区为分母。
                page = client.search(tid, {"region": draft, "query_bounds":
                                           dict(west=-180, east=180, south=-90, north=-80)})
            sid = page["id"]
            client.select(tid, sid, {"ids": [v["id"] for v in page["items"]], "selected": True})
            client.review_region(tid, sid)
            page = online_search.OnlineSearch(service.store).page(tid, sid, min_coverage=1, order="coverage")
            self.assertEqual(page["selected_count"], 4)
            self.assertEqual(page["matched"], 2)
            self.assertEqual(page["items"][0]["region_relation"]["coverage_percent"], 100)
            self.assertEqual(len(client.page(tid, sid, min_coverage=0)["items"]), 3)
            rows = list(csv.DictReader(io.StringIO(client.export(tid, sid).lstrip("\ufeff"))))
            self.assertEqual(len(rows), 4)
            self.assertEqual(rows[0]["estimated_study_coverage_percent"], "")
            self.assertEqual(float(rows[-1]["estimated_study_coverage_percent"]), 100)
            for kwargs in ({"min_coverage": -1}, {"min_coverage": math.nan}, {"order": "bad"}):
                with self.assertRaises(ValidationError):
                    client.page(tid, sid, **kwargs)


if __name__ == "__main__":
    unittest.main()
