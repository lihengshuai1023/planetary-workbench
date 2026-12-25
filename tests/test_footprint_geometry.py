import copy
import importlib.util
import itertools
import json
import math
import unittest
from pathlib import Path

from planetary_workbench.footprint_geometry import check, repair
from planetary_workbench.search_spatial import raw_outline


def ring(points):
    return [*points, points[0]]


def polygon(points):
    return {"type": "Polygon", "coordinates": [ring(points)]}


def center(lon, lat):
    return {"center_longitude": lon, "center_latitude": lat}


def bounds(west, east, south, north):
    return {"west": west, "east": east, "south": south, "north": north}


class FootprintGeometryTests(unittest.TestCase):
    @unittest.skipUnless(importlib.util.find_spec("shapely"), "WKB 解码需 Shapely")
    def test_shadowcam_polar_strip(self):
        fixture = Path(__file__).parent / "fixtures" / "ser_shadowcam.json"
        raw = json.loads(fixture.read_text())[0]["data"][0]
        outline = raw_outline(raw)
        self.assertTrue(check(outline))
        self.assertIsNone(repair(outline, raw))

    def test_only_uncross_misordered_corners_including_poles_and_seam(self):
        for corners, raw in (
            ([(-1, -1), (1, -1), (1, 1), (-1, 1)], center(0, 0)),
            ([(179, -1), (-179, -1), (-179, 1), (179, 1)], center("180", "0")),
            ([(x, 89) for x in (-135, -45, 45, 135)], center(0, 90)),
            ([(x, -89) for x in (-135, -45, 45, 135)], center(270, -90)),
        ):
            for order in itertools.permutations(range(4)):
                with self.subTest(raw=raw, order=order):
                    outline = polygon([corners[i] for i in order])
                    original = copy.deepcopy(outline)
                    valid = all(abs(a-b) != 2 for a, b in itertools.pairwise(ring(order)))
                    self.assertIs(check(outline), valid)
                    fixed = repair(outline, raw)
                    self.assertEqual(outline, original)
                    if valid:
                        self.assertIsNone(fixed)
                    else:
                        self.assertIs(check(fixed), True)
                        self.assertCountEqual(map(tuple, fixed["coordinates"][0][:-1]), corners)
                        self.assertIsNone(repair(fixed, raw))

    @unittest.skipUnless(importlib.util.find_spec("shapely"), "多环、非凸及多部件需 Shapely")
    def test_holes_concavity_and_multipart_topology(self):
        polar = polygon([(lon, -80) for lon in (-135, -45, 45, 135)])
        hole = ring([(lon, -86) for lon in (-135, -45, 45, 135)])
        island = polygon([(lon, -88) for lon in (-135, -45, 45, 135)])
        multi = {"type": "MultiPolygon", "coordinates": [polar["coordinates"], island["coordinates"]]}
        self.assertFalse(check(multi))
        polar["coordinates"].append(hole)
        self.assertTrue(check(polar))
        self.assertTrue(check(multi))
        self.assertIsNone(repair(multi, center(0, -90)))
        self.assertIsNone(repair(polar, center(0, -90)))
        polar["coordinates"][1] = ring([(lon, -78) for lon in (-135, -45, 45, 135)])
        self.assertFalse(check(polar))
        concave = polygon([(179, 0), (-179, 0), (180, .4), (180, 2)])
        self.assertTrue(check(concave))
        self.assertIsNone(repair(concave, center(180, 1)))

    def test_malformed_and_degenerate_outlines_are_not_reconstructed(self):
        for outline in (
            None, {}, {"type": "LineString", "coordinates": [[0, 0], [1, 1]]},
            {"type": "Polygon", "coordinates": [[(0, 0), (2, 2), (0, 2), (2, 0)]]},
            polygon([(0, 0), (2, 2), (0, 2), (2, False)]),
            polygon([(0, 0), (2, 2), (0, math.nan), (2, 0)]),
            polygon([(0, 0), (2, 2), (0, 92), (2, 0)]),
            polygon([(0, 0), (2, 2), (0, 2), (181, 0)]),
            polygon([(0, 0), (2, 2), (2, 2), (2, 0)]),
            polygon([(0, 85), (0, 90), (23, 90), (23, 85)]),
            polygon([(180, 2), (-180, 2), (-179, 3), (179, 3)]),
            polygon([(12, 80), (12, 81), (12, 82), (12, 83)]),
            polygon([(0, 80), (180, 80), (180, 81), (0, 81)]),
            polygon([(0, 0), (180, 0), (1, 1), (0, 1)]),
            polygon([(0, 0), (2, 2), (0, 2), (2, 0), (1, 0)]),
        ):
            with self.subTest(outline=outline):
                self.assertIs(check(outline), False)
                self.assertIsNone(repair(outline, center(1, 1), bounds(0, 2, 0, 2)))

    def test_repair_needs_corroborating_center_and_no_contradictory_bounds(self):
        crossed = polygon([(179, -1), (-179, 1), (-179, -1), (179, 1)])
        label = bounds(179.01, -179.01, -.99, .99)
        for raw in (None, {}, center(180, None), center(True, 0), center(180, math.inf),
                    center(-181, 0), center(0, 0), center(179, 0), center(180, -2)):
            self.assertIsNone(repair(crossed, raw, label))
        raw = center(-180, 0)
        for valid in (label, bounds(179, 181, -1, 1), bounds(-180, 180, -1, 1)):
            self.assertTrue(check(repair(crossed, raw, valid)))
        for wrong in ({}, bounds(0, 2, -1, 1), bounds(179, 180, -1, 1),
                      bounds(179, -179, 0, 1), bounds(179, math.nan, -1, 1)):
            self.assertIsNone(repair(crossed, raw, wrong))

    def test_shadowcam_crossed_corners_whose_center_is_outside_all_valid_orders(self):
        # 这三景重排后，报告中心仍在四角以外。后两景在心射面上几乎共线。
        for scene, corners, raw, label in (
            ("M032312050SE", [(-162.152723, -81.252601), (-162.245864, -81.080372),
                              (-163.715087, -85.802231), (-165.997296, -85.770034)],
             center(-164.460103, -83.509754), bounds(-166.73022, -160.03110, -85.80868, -81.08861)),
            ("M017677937SE", [(78.627897, -87.661882), (77.304508, -87.824741),
                              (85.24696, -86.215687), (85.695188, -86.047713)],
             center(82.720159, -86.94383), bounds(77.22656, 89.06289, -87.83056, -86.05776)),
            ("M014686667SE", [(-18.2496, -89.309238), (-27.803909, -89.455515),
                              (-163.410126, -85.489738), (-163.224047, -85.669456)],
             center(-157.681276, -88.018107), bounds(-177.6324, -17.451, -89.28967, -85.51467)),
        ):
            with self.subTest(scene=scene):
                outline = polygon(corners)
                self.assertFalse(check(outline))
                self.assertIsNone(repair(outline, raw))
                self.assertIsNone(repair(outline, raw, label))
