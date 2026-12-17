"""极区矩形的投影坐标、远端外接经纬范围和保存一致性。"""

import math
import tempfile
import unittest

from planetary_workbench.domain import ValidationError, validate_region
from planetary_workbench.polar_rectangle import lonlat
from planetary_workbench.store import TaskStore


class PolarRectangleTests(unittest.TestCase):
    def test_polar_bounds_include_middle_of_edge_and_pole(self):
        for pole, sign in (("south", -1), ("north", 1)):
            def box(extent):
                return validate_region({"kind": "polar_rectangle", "pole": pole, "extent": extent})

            self.assertEqual(lonlat(0, 0, pole), [0, sign * 90])
            polar = box([-23254.15683, -43505.40642, 36825.12644, 22844.04238])
            bounds = polar["bounds"]
            self.assertEqual([bounds["west"], bounds["east"]], [-180, 180])
            self.assertEqual(bounds[pole], sign * 90)
            self.assertAlmostEqual(bounds["north" if sign < 0 else "south"], sign * 88.120483917, places=7)
            self.assertEqual(polar["geometry"]["type"], "Polygon")
            right = box([2000, -3000, 4000, 1000])
            self.assertAlmostEqual(right["bounds"][pole], lonlat(2000, 0, pole)[1])
            self.assertGreater(right["bounds"]["west"], 0)
            self.assertLess(right["bounds"]["east"], 180)
            # 接缝外接范围需覆盖两侧，轮廓本身不能从 0° 穿过。
            seam = box([-100, min(sign * 500, sign * 1000), 150, max(sign * 500, sign * 1000)])
            self.assertEqual(seam["geometry"]["type"], "MultiPolygon")
            for part in seam["geometry"]["coordinates"]:
                self.assertEqual(part[0][0], part[0][-1])
                self.assertTrue(all(abs(lon) > 150 for lon, _ in part[0]))

    def test_invalid_plane_coordinates(self):
        for pole, extent in [
            ("equator", [0, 0, 1, 1]), ("south", None), ("south", [0, 0, 4]),
            ("north", [0, 1, 2, 1]), ("north", [5, 1, 1, 2]), ("north", [0, 0, True, 1]),
            ("south", [0, 0, math.nan, 1]), ("north", [0, 0, math.inf, 1]),
            ("south", [0, 0, 3e6, 3e6]),
        ]:
            with self.subTest(extent=extent), self.assertRaises(ValidationError):
                validate_region(dict(kind="polar_rectangle", pole=pole, extent=extent))

    def test_exact_extent_persists_even_if_display_fields_are_rounded(self):
        with tempfile.TemporaryDirectory() as folder:
            store = TaskStore(folder)
            task = store.create_task({"name": "极地矩形"})
            draft = {"kind": "polar_rectangle", "pole": "south",
                     "extent": [-1526.879565, -485.284686, 1713.8273, 53.456765]}
            request = {"task": {"name": task["name"]}, "region": draft, "revision": task["revision"]}
            saved = store.update_task(task["id"], request)
            self.assertEqual(saved["region"]["extent"], draft["extent"])
            self.assertEqual(store.update_task(task["id"], request | {"revision": saved["revision"]}), saved)
            self.assertEqual(store.get_task(task["id"]), saved)
