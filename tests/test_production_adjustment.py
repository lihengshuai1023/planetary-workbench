"""双景相对平差只在明确选择时启用，两个正射分支复用同一次相机修正。"""

import unittest
from types import SimpleNamespace

from planetary_workbench.domain import ValidationError
from planetary_workbench.production_plan import options, processing_steps
from planetary_workbench.production_tools import dem
from planetary_workbench.relative_adjustment import parse_correction, parse_residuals


class RelativeAdjustment(unittest.TestCase):
    def setUp(self):
        self.options = {
            "mode": "stereo_dom",
            "image_ids": ["one", "two"],
            "resolution_m": 2,
            "dem_resolution_m": 4,
            "auto_margin": 384,
        }
        self.images = [
            {"product_id": key, "level": "calibrated", "attached_camera": True}
            for key in self.options["image_ids"]
        ]

    def test_camera_corrections_are_used_on_both_branches(self):
        original = processing_steps(options(self.options), self.images)
        self.assertNotIn("bundle", [s["id"] for s in original])
        graph = {s["id"]: s for s in processing_steps(options(self.options | {"bundle": True}), self.images)}
        self.assertEqual(graph["bundle"]["dependencies"], ["camera-01", "camera-02"])
        self.assertEqual(graph["bundle"]["tools"], ["crop", "campt", "bundle_adjust"])
        self.assertEqual(graph["stereo"]["dependencies"], ["bundle"])
        self.assertEqual(graph["dem"]["dependencies"], ["stereo"])
        for step in ("ortho-01", "ortho-02"):
            self.assertEqual(graph[step]["dependencies"], ["bundle", "dem"])
        with self.assertRaises(ValidationError):
            options(self.options | {"bundle": 1})
        with self.assertRaises(ValidationError):
            options({"image_ids": ["one"], "mode": "camera", "bundle": True})

    def test_corrections_require_three_coordinates_and_a_unit_quaternion(self):
        self.assertEqual(parse_correction("0 1 2\n1 0 0 0")["translation_m"], [0, 1, 2])
        for text in ("0 0 0\n1 1 0 0", "inf 1 0\n1 0 0 0", "0 1\n1 0 0 0", "0 0 0\n1 0 0 0\n3"):
            with self.subTest(text=text), self.assertRaises(ValidationError):
                parse_correction(text)

    def test_stats_reject_nonfinite_values_and_insufficient_or_ambiguous_observations(self):
        text = "# camera, mean, median, count\nleft.cub, 0.2, 0.1, 463\nright.cub, 0.4, 0.3, 463"
        self.assertAlmostEqual(parse_residuals(text)["right.cub"]["median_px"], 0.3)
        for bad in (
            text.replace("0.2", "nan"),
            text.replace("463", "3"),
            text.replace("463", "34", 1),
            text.replace("right", "left"),
            text.replace("0.1", "-1"),
            "",
        ):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                parse_residuals(bad)

    def test_absent_local_points_cannot_produce_terrain(self):
        state = {
            "completed": [{"id": "stereo", "result": {"cloud": {"inside_points": 0, "valid_pixels": 5000}}}]
        }
        with self.assertRaisesRegex(ValidationError, "匹配点全部落在研究区外"):
            dem(SimpleNamespace(state=state, grid={}, plan={"grids": {}}))
