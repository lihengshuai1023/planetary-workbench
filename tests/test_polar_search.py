"""极地地图矩形的检索边界、离线足迹复核与球面面积。"""

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from planetary_workbench import online_search, polar_coverage, search_spatial
from planetary_workbench.domain import validate_region
from planetary_workbench.store import TaskStore
from test_search_spatial import box


def rectangle(pole, extent):
    return {"kind": "polar_rectangle", "pole": pole, "extent": extent}


@unittest.skipUnless(importlib.util.find_spec("shapely"), "轮廓复核需 Shapely")
class PolarRectangleSearchTests(unittest.TestCase):
    def test_centered_rectangle_both_poles_and_meridian_bisector(self):
        for pole, sign in (("north", 1), ("south", -1)):
            with self.subTest(pole=pole):
                region = validate_region(rectangle(pole, [-10_000, -10_000, 10_000, 10_000]))
                # 全部包含、沿 0°–180° 经线平分、远离，以及相反半球的源轮廓。
                footprints = [
                    {"type": "Polygon", "coordinates": [[[lon, sign * 89] for lon in lons]]}
                    for lons in ((45, 135, -135, -45, 45), (0, 90, 180, 0))
                ]
                footprints.extend([box(10, sign * 84, 11, sign * 85), box(0, -sign * 70, 3, -sign * 71)])
                rows, stats = search_spatial.review([{"footprint": item} for item in footprints], region)
                self.assertEqual(stats["method"], polar_coverage.RECTANGLE_METHOD)
                self.assertEqual(stats["pole"], pole)
                self.assertEqual(stats["study_edges"], "polar_stereographic_linear_m")
                self.assertEqual(stats["counts"], dict(intersects=2, disjoint=1, touches=0, not_checked=1))
                for row, expected in zip(rows, (100, 50, 0)):
                    self.assertAlmostEqual(row["region_relation"]["coverage_percent"], expected)
                self.assertNotIn("coverage_percent", rows[-1]["region_relation"])

    def test_crossing_seam_does_not_add_strip_at_zero_longitude(self):
        for pole, sign in (("north", 1), ("south", -1)):
            ends = sorted([sign * 50_000, sign * 80_000])
            region = validate_region(rectangle(pole, [-5_000, ends[0], 5_000, ends[1]]))
            items = [{"footprint": box(w, sign * 87, e, sign * 89)} for w, e in [(170, -170), (-10, 10)]]
            rows, stats = search_spatial.review(items, region)
            self.assertEqual([item["region_relation"]["coverage_percent"] for item in rows], [100, 0])
            # 经纬度浏览副本不能控制极区矩形的复核或摘要。
            copy = dict(region, geometry=box(0, 2, 20, 3))
            identical, other = search_spatial.review(items, copy)
            self.assertEqual(identical, rows)
            self.assertEqual(stats["region_geometry_sha256"], other["region_geometry_sha256"])
            copy["extent"] = [1, ends[0], 5_000, ends[1]]
            _, altered = search_spatial.review(items, copy)
            self.assertNotEqual(other["region_geometry_sha256"], altered["region_geometry_sha256"])

    def test_south_pole_screen_extent_and_frozen_search(self):
        # 用户极区四角反算的米制范围，跨 ±180° 并包含南极点。
        x0, y0, x1, y1 = -23_254.15683, -43_505.40642, 36_825.12644, 22_844.04238
        draft = rectangle("south", [x0, y0, x1, y1])
        response = json.loads((Path(__file__).parent / "fixtures/ser_shadowcam.json").read_text())
        with tempfile.TemporaryDirectory() as temp:
            store = TaskStore(temp)
            tid = store.create_task({"name": "南极框选"})["id"]
            client = online_search.OnlineSearch(store)
            with patch.object(online_search, "fetch", return_value=(response, "fixture")) as fetch:
                page = client.search(tid, {"region": draft})
            params = json.loads(parse_qs(urlsplit(fetch.call_args.args[0]).query)["MDS_SEARCH"][0])
            query = params["query"]["common-geography-pgg_search"]
            self.assertEqual([float(value) for value in query.split(",")][:3], [-180, 180, -90])
            self.assertIsNone(store.get_task(tid)["region"])
            self.assertEqual(page["region_snapshot"]["extent"], draft["extent"])
            details = page["items"][0]["region_relation"]
            self.assertEqual(details["status"], "intersects")
            self.assertGreater(details["coverage_percent"], 0)
            self.assertLess(details["coverage_percent"], 100)
            # 独立积分极地立体投影反算的面积缩放因子。
            n = 64
            dx, dy = (x1 - x0) / n, (y1 - y0) / n
            area = sum(
                dx * dy / (1 + ((x0 + (i + 0.5) * dx)**2 + (y0 + (j + 0.5) * dy)**2) / (4 * 1737400**2))**2
                for i in range(n) for j in range(n)
            )
            self.assertAlmostEqual(page["spatial_review"]["study_area_m2"] / area, 1, delta=1e-6)
            with patch.object(online_search, "fetch", side_effect=AssertionError("离线复核禁止联网")):
                reopened = online_search.OnlineSearch(store).review_region(tid, page["id"])
            self.assertEqual(reopened["items"][0]["region_relation"], details)

    def test_invalid_projected_extent_never_falls_back_to_geographic_preview(self):
        for extent in ([1000, 0, -1000, 2000], [0, 0, 4_000_000, 4_000_000]):
            region = dict(rectangle("south", extent), geometry=box(1, -86, 5, -83))
            items, summary = search_spatial.review([{"footprint": box(1, -86, 5, -83)}], region)
            self.assertEqual(items[0]["region_relation"]["status"], "not_checked")
            self.assertNotIn("study_area_m2", summary)
