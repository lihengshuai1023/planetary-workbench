"""合成掩膜与月球极区小网格，不读取任何影像。"""
import importlib.util
import json
import math
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from planetary_workbench import coverage_grid as cg, partitions
from planetary_workbench.domain import ValidationError, validate_region


def sample_grid(w, h, scale, mask=None):
    import numpy as np

    grid = object.__new__(cg.Grid)
    grid.key, grid.proj = "synthetic", "test"
    grid.w, grid.h, grid.scale = w, h, scale
    grid.extent = [-70., 500.-h*scale, w*scale-70., 500.]
    grid.inside = cg.pack(mask if mask is not None else np.ones((h, w), bool))
    grid.n = grid.inside.bit_count()
    grid.bytes = (w*h+7)//8
    grid.area = SimpleNamespace(area=grid.n*scale**2)
    return grid


class OptionsTests(unittest.TestCase):
    def test_validate_and_reopen(self):
        settings = dict(mode="size", size_km=30, workers=3, batch_size=25,
                        edits=[dict(action="split", ids=["R1C2"])])
        defaults = partitions.validate()
        self.assertEqual(partitions.validate(defaults), defaults)
        opts = partitions.validate(settings)
        self.assertEqual(partitions.validate(json.loads(json.dumps(opts))), opts)
        settings["edits"][0]["ids"].clear()
        self.assertEqual(opts["edits"][0]["ids"], ["R1C2"])
        for params in (
            [], {"mode": "other"}, {"rows": True}, {"cols": 0}, {"size_km": float("inf")},
            {"overlap_m": -1}, {"sample_m": float("nan")}, {"batch_size": 1001},
            {"workers": 5}, {"memory_mb": 32}, {"edits": [{}]},
            {"edits": [{"action": "merge", "ids": ["a", "a"]}]},
            {"edits": [{"action": "split", "ids": [[]]}]}, {"unknown": 1},
        ):
            with self.subTest(params=params), self.assertRaises(ValidationError):
                partitions.validate(params)


@unittest.skipUnless(importlib.util.find_spec("numpy"), "分区需要 NumPy")
class PartitionTests(unittest.TestCase):
    def setUp(self):
        self.host = dict(cpu=4, ram_mib=4096, available_mib=1024)
        hardware = patch.object(partitions, "capacity", return_value=self.host)
        hardware.start()
        self.addCleanup(hardware.stop)

    def check_plan(self, plan):
        import numpy as np

        grid = plan.grid
        inside = grid.expand(grid.inside)
        count = np.zeros(inside.shape, int)
        for tile in plan.tiles:
            x, y, w, h = tile["window"]
            x0, y0, width, height = tile["read"]
            self.assertTrue(0 <= x0 <= x < x+w <= x0+width <= grid.w)
            self.assertTrue(0 <= y0 <= y < y+h <= y0+height <= grid.h)
            self.assertGreater(tile["cells"], 0)
            self.assertEqual(tile["cells"], inside[y:y+h, x:x+w].sum())
            count[y:y+h, x:x+w] += 1
        self.assertTrue(np.all(count <= 1))
        self.assertTrue(np.all(count[inside] == 1))
        desc = json.loads(json.dumps(plan.description(), allow_nan=False))
        self.assertEqual(desc["tiles"], plan.tiles)
        self.assertEqual(desc["count"], len(plan.tiles))

    def test_auto_polar_and_small(self):
        grid = sample_grid(24, 12, 10)
        self.assertEqual(len(partitions.build(grid).tiles), 1)
        large = partitions.build(sample_grid(384, 384, 2600))
        self.assertEqual((large.rows, large.cols), (11, 11))
        self.check_plan(large)

    @unittest.skipUnless(all(importlib.util.find_spec(m) for m in ("shapely", "pyproj")), "需要极区投影")
    def test_south_pole_omits_empty_corners(self):
        region = validate_region(dict(kind="rectangle", bounds=dict(west=-180, east=180, south=-90, north=-75)))
        plan = partitions.build(cg.Grid(region))
        self.assertGreater(len(plan.tiles), 1)
        self.assertLess(len(plan.tiles), plan.rows*plan.cols)
        self.check_plan(plan)

    @unittest.skipUnless(all(importlib.util.find_spec(m) for m in ("shapely", "pyproj")), "需要极区投影")
    def test_wide_polar_sector_uses_longitude_span_not_short_complement(self):
        region = validate_region(dict(kind="rectangle", bounds=dict(west=-180, east=15, south=-90, north=-75)))
        grid = cg.Grid(region)
        plan = partitions.build(grid, minimum_pad=8)
        area = cg.RADIUS**2 * math.radians(195) * (1-math.sin(math.radians(75)))
        self.assertAlmostEqual(grid.area.area/area, 1, delta=1e-5)
        self.assertAlmostEqual(sum(t["cells"] for t in plan.tiles)*grid.scale**2/area, 1, delta=.01)
        self.assertGreater(len(plan.tiles), 1)
        self.check_plan(plan)

    def test_fixed_size_last_pixel_read_overlap_and_empty_hole(self):
        import numpy as np

        mask = np.ones((13, 17), bool)
        mask[4:8, 4:8] = False
        mask[9:12, 1:3] = False
        grid = sample_grid(17, 13, 125, mask)
        plan = partitions.build(grid, dict(mode="size", size_km=.5, overlap_m=126))
        self.assertEqual(plan.overlap_px, 2)
        self.assertEqual((plan.rows, plan.cols), (4, 5))
        self.assertNotIn("R2C2", [t["id"] for t in plan.tiles])
        self.assertEqual(plan.tiles[0]["extent"], [-70, 0, 430, 500])
        self.assertEqual(plan.tiles[0]["read"], [0, 0, 6, 6])
        self.assertEqual(plan.tiles[-1]["window"], [16, 12, 1, 1])
        self.assertEqual(plan.tiles[-1]["read"], [14, 10, 3, 3])
        self.check_plan(plan)

    def test_manual_edit_roundtrip(self):
        grid = sample_grid(13, 11, 100)
        opts = dict(mode="grid", rows=2, cols=3, edits=[
            dict(action="split", ids=["R1C1", "R2C3"]),
            dict(action="merge", ids=["R1C1.4", "R1C1.1", "R1C1.3", "R1C1.2"]),
            dict(action="merge", ids=["M2", "R1C2"]),
        ])
        plan = partitions.build(grid, opts)
        self.assertEqual(plan.tiles[0]["id"], "M3")
        self.assertEqual(plan.tiles[0]["window"], [0, 0, 8, 5])
        self.assertEqual(partitions.build(grid, plan.options).tiles, plan.tiles)
        self.check_plan(plan)
        for edit in [dict(action="merge", ids=["R1C1", "R2C2"]),
                     dict(action="split", ids=["R1C1.1"]),
                     dict(action="merge", ids=["R1C2"])]:
            with self.subTest(edit=edit), self.assertRaises(ValidationError):
                partitions.build(grid, opts | dict(edits=[edit]))

    def test_required_halo_is_not_an_excessive_user_overlap(self):
        grid = sample_grid(31, 31, 100)
        opts = dict(mode="grid", rows=11, cols=11)
        plan = partitions.build(grid, opts, minimum_pad=8)
        self.assertEqual(plan.overlap_px, 8)
        self.assertEqual(plan.description()["minimum_pad"], 8)
        self.assertEqual(plan.tiles[0]["read"], [0, 0, 10, 10])
        self.check_plan(plan)
        self.assertEqual(partitions.build(grid, opts | dict(overlap_m=1), minimum_pad=8).tiles, plan.tiles)
        with self.assertRaisesRegex(ValidationError, "外扩"):
            partitions.build(grid, opts | dict(overlap_m=3000), minimum_pad=8)

    def test_memory_budget_and_limits(self):
        grid = sample_grid(384, 384, 10)
        plan = partitions.build(grid, dict(memory_mb=64, workers=4))
        self.assertGreater(len(plan.tiles), 1)
        self.assertLessEqual(plan.memory_mb_estimate, 64)
        self.assertEqual(plan.workers, 1)
        self.check_plan(plan)
        self.host["cpu"] = 2
        self.assertEqual(partitions.build(grid, dict(mode="grid", workers=4)).workers, 2)
        for opts in (dict(memory_mb=64, mode="grid", rows=1, cols=1),
                     dict(mode="grid", rows=128, cols=128), dict(mode="grid", rows=33, cols=33),
                     dict(mode="grid", rows=16, cols=16, overlap_m=100000)):
            with self.subTest(opts=opts), self.assertRaises(ValidationError):
                partitions.build(grid, opts)
        self.host["available_mib"] = 0
        with self.assertRaisesRegex(ValidationError, "内存"):
            partitions.build(grid)
