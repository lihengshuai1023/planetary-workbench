"""极地地图矩形的检索边界、离线足迹复核与球面面积。"""

import importlib.util
import json
import math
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
    def test_longitude_caps_bands_and_sectors(self):
        for sign in (1, -1):
            for outer, inner, west, east in [(80, 90, -180, 180), (60, 63, -180, 180),
                                             (80, 90, -120, 120), (80, 90, -20, 20)]:
                with self.subTest(sign=sign, lat=outer, west=west):
                    s, n = sorted([sign * outer, sign * inner])
                    region = validate_region(dict(kind="rectangle", bounds=dict(west=west, east=east, south=s, north=n)))
                    lat = sign * (outer + inner) / 2
                    items = [{"footprint": box(w, lat, e, lat + .1)} for w, e in [(179, -179), (-1, 1)]]
                    items.append({"footprint": box(-1, 88 * sign, 1, 89 * sign)})
                    rows, stats = search_spatial.review(items, region)
                    expected = polar_coverage.RADIUS**2 * math.radians(east-west) * (
                        math.sin(math.radians(n)) - math.sin(math.radians(s)))
                    self.assertAlmostEqual(stats["study_area_m2"]/expected, 1, delta=2e-6)
                    self.assertEqual(stats["counts"]["not_checked"], 0)
                    self.assertEqual([v["region_relation"]["coverage_percent"] > 0 for v in rows],
                                     [east == 180, True, inner == 90])

    def test_restore_legacy_footprints_before_explicit_offline_review(self):
        from shapely.geometry import Polygon
        from test_search_batches import Portal

        template = json.loads((Path(__file__).parent / "fixtures/ser_shadowcam.json").read_text())[0]["data"][0]
        strip = Polygon([(-176.93, -84.95), (-175.72, -84.96), (174.94, -87.96), (172.11, -87.93)])
        self.assertFalse(strip.is_valid)  # 经纬平面看似自交
        rows = [dict(template, identifier=f"M{i:09d}SE", pgg_search=strip.wkb_hex if i else "bad",
                     start_time=f"2023-01-01T00:00:{i:02d}Z") for i in range(52)]
        cap = dict(kind="rectangle", bounds=dict(west=-180, east=180, south=-90, north=-80))
        for indexed in (False, True):
            with self.subTest(indexed=indexed), tempfile.TemporaryDirectory() as folder:
                store = TaskStore(folder)
                tid = store.create_task({"name": "旧极区检索"})["id"]
                client = online_search.OnlineSearch(store)
                # 模拟旧版未能复核极区快照的两种存储方式。
                old_review = search_spatial.review
                with patch.object(online_search, "fetch", side_effect=Portal(rows, limit=30 if indexed else 100)), \
                        patch.object(search_spatial, "review", side_effect=lambda items, _: old_review(items, None)):
                    page = client.search(tid, {"region": cap})
                sid = page["id"]
                self.assertEqual(page.get("storage") == "scenes", indexed)
                self.assertIsNone(page["items"][0]["footprint"])
                with patch.object(online_search, "fetch", side_effect=AssertionError("不得联网")):
                    tail = client.page(tid, sid, offset=50)["items"][-1]
                    self.assertEqual(tail["footprint"]["pole"], "south")
                    self.assertEqual(tail["region_relation"]["status"], "not_checked")
                    self.assertIsNone(client.detail(tid, sid, tail["id"])["footprint"])
                    client.select(tid, sid, {"ids": [tail["id"]], "selected": True})
                    self.assertEqual(client.page(tid, sid)["footprints"][0]["metadata"]["footprint"], tail["footprint"])
                    self.assertEqual(client.selection(tid, sid)["items"][0]["footprint"], tail["footprint"])
                    refreshed = client.review_region(tid, sid)
                    self.assertEqual(refreshed["spatial_review"]["counts"]["intersects"], 51)
                    self.assertEqual(refreshed["selected_count"], 1)
                    self.assertEqual(client.page(tid, sid, min_coverage=0)["matched"], 51)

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
            self.assertNotIn("common-geography-pgg_search", params["query"])
            self.assertIn("luna_shadowcam_pds-timestamptz-start_time", params["query"])
            self.assertEqual([page["criteria"]["bounds"][k] for k in ("west","east","south")], [-180, 180, -90])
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
