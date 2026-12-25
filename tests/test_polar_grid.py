"""极地视图矩形的输出边界、立体窗口采样和 DEM 覆盖检查。"""

import math
import unittest
from unittest.mock import patch

from planetary_workbench.dem_coverage import boundary_coverage
from planetary_workbench.domain import ValidationError, validate_region
from planetary_workbench.production_grid import GridLimitError, make_grid, polar_projection, projection
from planetary_workbench.stereo_windows import ground_points
from test_projected_regions import polar_crs
from test_shapefiles import AVAILABLE, WKT


def box(pole, extent):
    return validate_region({"kind": "polar_rectangle", "pole": pole, "extent": extent})


class PolarGridTests(unittest.TestCase):
    @unittest.skipUnless(AVAILABLE, "等面积网格需要 Shapely 与 PyProj")
    def test_all_longitudes_make_disk_or_annulus_without_seam(self):
        from shapely.geometry import Point, shape
        from planetary_workbench.coverage_grid import Grid

        for sign in (1, -1):
            for inner in (90, 85):
                with self.subTest(sign=sign, inner=inner):
                    s, n = sorted([sign * 80, sign * inner])
                    region = validate_region(dict(kind="rectangle", bounds=dict(west=-180, east=180, south=s, north=n)))
                    grid = make_grid(region, 1000)
                    mask = shape(grid["mask"])
                    self.assertTrue(mask.is_valid)
                    self.assertEqual(mask.contains(Point(0, 0)), inner == 90)
                    self.assertTrue(mask.contains(Point(0, sign * 220000)))
                    self.assertTrue(mask.contains(Point(0, -sign * 220000)))
                    sampling = Grid(region)
                    expected = 2*math.pi*1737400**2*(math.sin(math.radians(n))-math.sin(math.radians(s)))
                    self.assertAlmostEqual(sampling.area.area/expected, 1, delta=2e-6)
                    self.assertEqual(sampling.area.contains(Point(0, 0)), inner == 90)
                    with self.assertRaisesRegex(ValidationError, "输出网格"):
                        make_grid(region, 1)

    def test_mask_matches_drawn_box_and_grid_snaps_outward(self):
        x0, y0, x1, y1 = extent = [-23201.5, -43507.25, 36800.1, 22814.7]
        for pole in ("south", "north"):
            with self.subTest(pole=pole):
                grid = make_grid(box(pole, extent), 10)
                self.assertEqual(grid["name"], f"Moon_{pole.title()}_Polar")
                self.assertEqual(grid["extent"], [-23210, -43510, 36810, 22820])
                self.assertEqual((grid["width"], grid["height"]), (6002, 6633))
                ring = [[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]
                self.assertEqual(grid["mask"], {"type": "MultiPolygon", "coordinates": [[ring]]})
                project = polar_projection(pole)[3]
                center = ((x0 + x1) / 2, (y0 + y1) / 2)
                self.assertLess(math.dist(project(*grid["center_lonlat"]), center), 1e-6)

    def test_polar_grid_still_checks_output_budget(self):
        with self.assertRaisesRegex(ValidationError, "输出网格"):
            make_grid(box("south", [-30000, -30000, 30000, 30000]), 2)

    def test_grid_advice_accounts_for_area_edge_and_outward_rounding(self):
        for region in (
            box("south", [-40062, -27004, 40062, 27004]),
            box("north", [-90000, 12000, 120000, 12096]),
            # 6 m/px would give 10,000 × 10,000 without the offset, but 10,001 × 10,001 after snapping.
            box("south", [2, 2, 60002, 60002]),
            validate_region(dict(kind="rectangle", bounds=dict(west=1, east=15, south=-86, north=-80))),
        ):
            with self.subTest(region=region.get("extent")):
                with self.assertRaisesRegex(GridLimitError, "影像米/像元") as failure:
                    make_grid(region, 2, kind="image")
                advice = failure.exception.issue["suggestion"]
                self.assertGreater(advice["resolution_m"], 2)
                trial = make_grid(region, advice["resolution_m"])
                self.assertEqual({k: trial[k] for k in advice}, advice)

    def test_grid_advice_does_not_offer_a_value_outside_allowed_range(self):
        with patch("planetary_workbench.production_grid.MAX_RESOLUTION", 4):
            with self.assertRaisesRegex(GridLimitError, "缩小范围") as failure:
                make_grid(box("north", [-40062, -27004, 40062, 27004]), 2, kind="dem")
            self.assertIsNone(failure.exception.issue["suggestion"])

    def test_camera_samples_follow_projected_axes_and_skip_exact_pole(self):
        for pole, y in (("north", 50000), ("south", -50000)):
            for mid in (0, y):
                with self.subTest(pole=pole, center_y=mid):
                    region = box(pole, [-800, mid - 400, 800, mid + 400])
                    samples = ground_points(region)
                    self.assertTrue(all(abs(lat) < 90 and 0 <= lon < 360 for lat, lon in samples))
                    project = polar_projection(pole)[3]
                    actual = {tuple(round(v, 5) for v in project(lon, lat)) for lat, lon in samples}
                    expected = {(i * 400, mid + j * 200) for i in range(-2, 3) for j in range(-2, 3)}
                    expected.discard((0, 0))
                    self.assertEqual(actual, expected)


@unittest.skipUnless(AVAILABLE, "覆盖检查需要 PyProj")
class PolarDemTests(unittest.TestCase):
    def test_projected_dem_contains_exact_edges_or_identifies_outside_point(self):
        for pole, sign in (("north", 1), ("south", -1)):
            for mid in (0, 50000 * sign):
                with self.subTest(pole=pole, center_y=mid):
                    region = box(pole, [-800, mid - 400, 800, mid + 400])
                    header = {"width": 160, "height": 80, "wkt": polar_crs(sign).to_wkt(),
                              "geotransform": [-800, 10, 0, mid + 400, 0, -10]}
                    result = boundary_coverage(region, header)
                    self.assertEqual(result["status"], "boundary_samples_inside", result)
                    self.assertAlmostEqual(result["minimum_sampled_margin_pixels"], 0, places=7)
                    self.assertEqual(boundary_coverage(region, header, 4)["status"], "not_checked")
                    clipped = boundary_coverage(region, header | {"width": 158})
                    self.assertEqual(clipped["status"], "boundary_samples_outside")
                    self.assertGreater(clipped["first_outside"]["column"], 158)

    def test_global_dem_must_also_include_the_pole_inside_the_box(self):
        region = box("south", [-10000, -10000, 10000, 10000])
        for west in (-180, 0):
            with self.subTest(west=west):
                header = {"width": 36000, "height": 1000, "wkt": WKT,
                          "geotransform": [west, .01, 0, -80, 0, -.01]}
                result = boundary_coverage(region, header)
                self.assertEqual(result["status"], "boundary_samples_inside", result)
                clipped = boundary_coverage(region, header | {"height": 999})
                self.assertEqual(clipped["status"], "boundary_samples_outside")
                self.assertEqual(clipped["first_outside"]["latitude"], -90)

    def test_full_equirectangular_dem_wraps_but_clipped_dem_fails(self):
        region = box("north", [-10000, -10000, 10000, 10000])
        wkt = projection(dict(west=-10, east=10, south=25, north=35))[2]
        dy = math.pi * 1737400 / 180
        dx = dy * math.cos(math.radians(30))
        header = {"width": 360, "height": 180, "wkt": wkt,
                  "geotransform": [-180 * dx, dx, 0, 90 * dy, 0, -dy]}
        self.assertEqual(boundary_coverage(region, header)["status"], "boundary_samples_inside")
        self.assertEqual(boundary_coverage(region, header | {"width": 340})["status"],
                         "boundary_samples_outside")
