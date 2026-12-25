"""仅用合成足迹和栅格元数据复核整景面积采样。"""

import importlib.util
import math
import unittest

from planetary_workbench.domain import ValidationError
from planetary_workbench.scene_sampling import samples


def raster(sign=-1):
    return dict(proj=f"+proj=gnom +R=1737400 +lat_0={sign * 90} +lon_0=0 +units=m",
                transform=[-20000, 20, 0, 20000, 0, -20], levels=[dict(width=2000, height=2000)])


def ring(info, vertices):
    from pyproj import Proj
    projection = Proj(info["proj"])
    return [projection(x, y, inverse=True) for x, y in vertices + vertices[:1]]


def box(info, h):
    return ring(info, [(-h, -h), (h, -h), (h, h), (-h, h)])


def area(points):
    from pyproj import Geod
    return abs(Geod(a=1737400, f=0).polygon_area_perimeter(*zip(*points))[0])


@unittest.skipUnless(all(importlib.util.find_spec(k) for k in ("numpy", "shapely", "pyproj")),
                     "需要等面积投影依赖")
class SceneSamplingTests(unittest.TestCase):
    def test_poles_holes_and_padding(self):
        import numpy as np
        for sign in (-1, 1):
            with self.subTest(sign=sign):
                info = raster(sign)
                outer, hole = box(info, 10000), box(info, 5000)
                footprint = dict(type="Polygon", coordinates=[outer, hole])
                cols, rows, scale, total = samples(footprint, info)
                self.assertEqual(cols.shape, rows.shape)
                self.assertEqual(cols.ndim, 1)
                self.assertEqual(cols.dtype.kind, "f")
                self.assertEqual(rows.dtype.kind, "f")
                radius = np.maximum(abs(cols - 1000), abs(rows - 1000))
                self.assertTrue(((radius <= 500) & (radius >= 250)).all())
                self.assertAlmostEqual(total / (area(outer) - area(hole)), 1, delta=1e-7)
                self.assertAlmostEqual(len(cols) * scale**2 / total, 1, delta=.01)
                # 左半幅有值。分母排除了图框留白和中空部分。
                self.assertAlmostEqual((cols < 1000).mean(), .5, delta=.002)

    def test_antimeridian_parts_rejoin(self):
        info = dict(raster(), transform=[-200000, 10, 0, 200000, 0, -10],
                    levels=[dict(width=40000, height=40000)])
        left = [(178, -85), (180, -85), (180, -87), (178, -87), (178, -85)]
        right = [(-x, y) for x, y in left]
        outline = dict(type="MultiPolygon", coordinates=[[left], [right]])
        cols, rows, _, total = samples(outline, info)
        self.assertAlmostEqual(total / (area(left) + area(right)), 1, delta=1e-7)
        self.assertAlmostEqual((cols < 20000).mean(), .5, delta=.002)
        self.assertTrue((rows > 20000).all())
        with self.assertRaises(ValidationError):
            samples(dict(outline, coordinates=[[left], [left]]), info)

    def test_equirectangular_raster_unwraps_on_either_branch(self):
        import numpy as np
        outline = dict(type="Polygon", coordinates=[[(179.9, -.1), (-179.8, -.1), (-179.8, .1),
                                                     (179.9, .1), (179.9, -.1)]])
        results = []
        for sign in (-1, 1):
            info = dict(proj="+proj=eqc +R=1737400 +units=m",
                        transform=[sign * math.pi * 1737400 - 10000, 100, 0, 5000, 0, -100],
                        levels=[dict(width=200, height=100)])
            cols, rows, *_ = samples(outline, info)
            results.append((cols, rows))
            self.assertAlmostEqual(cols.mean(), 100 + math.radians(.05) * 1737400 / 100, places=5)
        np.testing.assert_allclose(*results, atol=1e-8)

    def test_thin_inclined_scene_uses_rotated_sampling_grid(self):
        info = raster()
        edge = ring(info, [(-15000, -15000), (-14950, -15050), (15000, 15000), (14950, 15050)])
        cols, rows, _, total = samples(dict(type="Polygon", coordinates=[edge]), info)
        self.assertLessEqual(len(cols), 120000)
        self.assertGreater(len(cols), 100000)
        self.assertTrue((abs(cols + rows - 2000) < 5).all())
        self.assertAlmostEqual(total / area(edge), 1, delta=1e-7)

    def test_crop_including_a_cut_between_samples_is_unknown(self):
        info = raster()
        outline = dict(type="Polygon", coordinates=[box(info, 10000)])
        for width in (1000, 1499):
            with self.subTest(width=width), self.assertRaisesRegex(ValidationError, "裁切"):
                samples(outline, dict(info, levels=[dict(width=width, height=2000)]))
        cols, rows, *_ = samples(outline, dict(info, levels=[dict(width=1500, height=1500)]))
        self.assertLess(cols.max(), 1500)
        self.assertLess(rows.max(), 1500)

    def test_production_grid_and_mask_must_cover_whole_scene(self):
        import numpy as np
        from planetary_workbench.domain import validate_region
        from planetary_workbench.production_grid import make_grid

        region = validate_region(dict(kind="polar_rectangle", pole="south", extent=[-20000, -20000, 20000, 20000]))
        grid = make_grid(region, 20)
        info = dict(raster(), proj=grid["proj"].replace("+k=1", "+lat_ts=-90"))
        outer = box(info, 10000)
        outline = dict(type="Polygon", coordinates=[outer])
        full = samples(outline, info)
        clipped = samples(outline, dict(info, clip_grid=grid))
        np.testing.assert_array_equal(full[0], clipped[0])
        np.testing.assert_array_equal(full[1], clipped[1])
        for change in (dict(width=1999), dict(extent=[-20001, -20000, 19999, 20000]),
                       dict(proj=grid["proj"].replace("+lon_0=0", "+lon_0=1"))):
            with self.subTest(change=change), self.assertRaisesRegex(ValidationError, "网格"):
                samples(outline, dict(info, clip_grid=dict(grid, **change)))
        with self.assertRaisesRegex(ValidationError, "掩膜"):
            samples(outline, dict(info, clip_grid=dict(grid, mask=None)))
        # 掩膜内有小洞，即使未碰到采样点也不能计为已知缺测。
        grid["mask"]["coordinates"][0].append([[-10, -10], [-10, 10], [10, 10], [10, -10], [-10, -10]])
        with self.assertRaisesRegex(ValidationError, "孔洞"):
            samples(outline, dict(info, clip_grid=grid))
        # 洞完全落在原始足迹的孔内时，无需据此拒绝整景。
        samples(dict(type="Polygon", coordinates=[outer, box(info, 1000)]), dict(info, clip_grid=grid))

    def test_require_lunar_registration_and_representative_footprint(self):
        info = raster()
        outline = dict(type="Polygon", coordinates=[box(info, 10000)])
        for change in (dict(proj=None), dict(proj="EPSG:3857"), dict(levels=[]),
                       dict(transform=None), dict(transform=[0, 0, 0, 0, 0, 0])):
            with self.subTest(change=change), self.assertRaises(ValidationError):
                samples(outline, dict(info, **change))
        with self.assertRaises(ValidationError):
            samples(None, info)
        narrow = ring(info, [(-15000, -1), (15000, -1), (15000, 1), (-15000, 1)])
        with self.assertRaisesRegex(ValidationError, "采样不足"):
            samples(dict(type="Polygon", coordinates=[narrow]), info)


if __name__ == "__main__":
    unittest.main()
