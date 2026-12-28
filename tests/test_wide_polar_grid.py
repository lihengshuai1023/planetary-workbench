"""宽极区研究区的共用边界与输出格网。仅计算几何，不读写影像。"""

import copy
import importlib.util
import math
import unittest

from planetary_workbench.coverage_grid import Grid
from planetary_workbench.dem_coverage import boundary_coverage
from planetary_workbench.domain import ValidationError, rectangle, validate_region
from planetary_workbench.meridian_regions import geographic_rectangle
from planetary_workbench.production_grid import RADIUS, make_grid, projection, tiles
from planetary_workbench.search_spatial import review


def sector(sign, west=-180, east=15, outer=75, inner=90):
    south, north = sorted((sign * outer, sign * inner))
    return validate_region(dict(kind="rectangle",
                                bounds=dict(west=west, east=east, south=south, north=north)))


class LegacyRectangleTests(unittest.TestCase):
    def test_only_the_original_bounds_representation_is_recognised(self):
        modern = sector(-1)
        old = rectangle(modern["bounds"])
        unchanged = copy.deepcopy(old)
        self.assertTrue(geographic_rectangle(old))
        self.assertTrue(geographic_rectangle(modern))
        self.assertEqual(make_grid(old, 1000), make_grid(modern, 1000))
        self.assertEqual(old, unchanged)
        for changes in (dict(kind="polygon"), dict(kind=None), dict(source="map_edit"),
                        dict(geometry=None), dict(coordinate_system={}), dict(bounds={}),
                        dict(bounds=old["bounds"] | {"west": -179}), dict(parts=[])):
            with self.subTest(changes=changes):
                self.assertFalse(geographic_rectangle(old | changes))
        with self.assertRaisesRegex(ValidationError, "跨越半周"):
            make_grid(old | {"bounds": old["bounds"] | {"west": -179}}, 1000)


@unittest.skipUnless(all(importlib.util.find_spec(k) for k in ("shapely", "numpy", "pyproj")),
                     "分区投影需要 Shapely、NumPy 和 PyProj")
class WidePolarTests(unittest.TestCase):
    def test_legacy_sectors_touching_either_pole_match_current_review_and_grid(self):
        for sign in (-1, 1):
            for west in (-180, -20):
                with self.subTest(sign=sign, west=west):
                    modern = sector(sign, west=west)
                    old = rectangle(modern["bounds"])
                    area = review([], modern)[1]["study_area_m2"]
                    self.assertGreater(area, 0)
                    self.assertEqual(review([], old)[1]["study_area_m2"], area)
                    self.assertEqual(Grid(old).area.area, Grid(modern).area.area)
                    self.assertNotIn("kind", old)

    def test_wide_sector_and_wrapped_annulus_preserve_long_arc(self):
        from shapely.geometry import Point, shape

        for sign in (1, -1):
            for west, east, inner, inside, outside in [
                (-180, 15, 90, -90, 45),   # 截图，195° 经度范围
                (25, -120, 85, 170, -30),  # 跨接缝，内侧留空
                (-10, -30, 90, 180, -20),  # 两端均为负经度
            ]:
                with self.subTest(sign=sign, west=west, east=east):
                    region = sector(sign, west, east, inner=inner)
                    self.assertEqual(validate_region(region), region)
                    grid = make_grid(region, 1000)
                    self.assertEqual(grid["center_lonlat"], [0, sign * 90])
                    mask = shape(grid["mask"])
                    self.assertTrue(mask.is_valid)
                    project = projection(region["bounds"])[3]
                    self.assertTrue(mask.contains(Point(project(inside, sign * 80))))
                    self.assertFalse(mask.covers(Point(project(outside, sign * 80))))
                    self.assertEqual(mask.covers(Point(0, 0)), inner == 90)

                    width = math.radians((east-west) % 360)
                    area = RADIUS**2 * width * (math.sin(math.radians(inner))-math.sin(math.radians(75)))
                    sampling = Grid(region)
                    self.assertAlmostEqual(sampling.area.area/area, 1, delta=2e-6)
                    self.assertAlmostEqual(review([],region)[1]["study_area_m2"]/area, 1, delta=2e-6)
                    self.assertTrue(sampling.area.contains(Point(sampling.forward.transform(inside, sign * 80))))

    def test_tile_core_matches_single_grid_and_reference_dem_sees_curved_edge(self):
        import numpy as np
        from shapely import intersects_xy
        from shapely.geometry import shape

        region = sector(-1)
        full = make_grid(region, 1000)
        plan = make_grid(region, 1000, tile_size=256)
        self.assertEqual(full, {k:v for k,v in plan.items() if k != "tiling"})
        west, _, _, north = full["extent"]
        # An empty corner of the enclosing rectangle need not be scheduled.
        # Compare every centre on the curved sector, not just total area.
        yy,xx=np.ogrid[:full["height"],:full["width"]]
        inside=intersects_xy(shape(full["mask"]),west+(xx+.5)*1000,north-(yy+.5)*1000)
        counts=np.zeros(inside.shape,dtype=np.uint16)
        for tile in tiles(plan):
            x,y,w,h=tile["window"]
            counts[y:y+h,x:x+w]+=1
        self.assertTrue(inside.any())
        self.assertTrue(np.all(counts[inside]==1))
        self.assertTrue(np.all(counts<=1))
        self.assertTrue(np.any(counts==0))
        self.assertEqual(int((counts==0).sum()),42900)
        # Old dense snapshots retain the former rectangular core coverage.
        dense=dict(plan,tiling=dict(edge=256))
        self.assertEqual(sum(t["window"][2]*t["window"][3] for t in tiles(dense)),
                         full["width"]*full["height"])
        header = dict(width=full["width"], height=full["height"], wkt=full["wkt"],
                      geotransform=[west,1000,0,north,0,-1000])
        self.assertEqual(boundary_coverage(region,header)["status"], "boundary_samples_inside")
        # 四角仍在栅格中，但长弧西侧越过了裁剪后的左边界。
        clipped = dict(header, geotransform=[west+10000,1000,0,north,0,-1000])
        result = boundary_coverage(region,clipped)
        self.assertEqual(result["status"], "boundary_samples_outside")
        self.assertLess(result["first_outside"]["column"], 0)
        self.assertEqual(boundary_coverage(region,header,4)["status"], "not_checked")

    def test_limits_still_apply(self):
        with self.assertRaisesRegex(ValidationError, "分块合并"):
            make_grid(sector(-1), 1, tile_size=8192)
        with self.assertRaisesRegex(ValidationError, "经度跨度"):
            make_grid(sector(-1,outer=0,inner=25), 1000)
        with self.assertRaisesRegex(ValidationError, "跨缝矩形"):
            sector(1,25,-120,0,22)
