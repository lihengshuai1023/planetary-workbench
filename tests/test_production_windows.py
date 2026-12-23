"""按研究区反算双景匹配窗口的坐标、裁边和错误路径。"""

import unittest

from planetary_workbench.domain import ValidationError, rectangle
from planetary_workbench.production_plan import options
from planetary_workbench.stereo_windows import ground_points, parse_window


def report(lat, lon, col, line, error="NULL"):
    return f"""Group = GroundPoint
  Sample = {col}
  Line = {line}
  PlanetocentricLatitude = {lat} <DEGREE>
  PositiveEast180Longitude = {lon} <DEGREE>
  Error = {error}
End_Group
"""


class MatchingWindows(unittest.TestCase):
    def test_points_use_latitude_then_positive_east(self):
        region = rectangle({"west": -5, "east": 5, "south": -89, "north": -88})
        pts = ground_points(region)
        self.assertEqual(len(pts), 25)
        self.assertEqual(pts[0], (-89, 355))
        self.assertIn((-88.5, 0), pts)
        self.assertIn((-88, 5), pts)

    def test_multipolygon_samples_each_exterior(self):
        region = rectangle({"west": -5, "east": 5, "south": -89, "north": -88})
        first = region["geometry"]["coordinates"]
        other = [[[-2, -88.2], [-2, -88.7], [-1, -88.7], [-2, -88.2]]]
        region["geometry"] = {"type": "MultiPolygon", "coordinates": [first, other]}
        self.assertIn((-88.7, 359), ground_points(region))

    def setUp(self):
        self.points = [(-89, 359), (-88, 0), (-89, 1), (-88, 2)]
        self.data = (
            report(-89, -1, 103.5, 850.9)
            + report(-88, 0, 285, 1302)
            + report(-89, 1, 220, 1000)
            + report(-88, 2, 0, 0, '"outside the image"')
            + "End\n"
        )

    def parse(self, text):
        return parse_window(text, self.points, 300, 1800, 64)

    def test_pixel_centers_outward_rounding_and_crop_at_right(self):
        loc = self.parse(self.data)
        self.assertEqual(
            loc,
            {"requested": 4, "projected": 3, "inside": 3, "window": [38, 785, 262, 581], "margin_px": 64},
        )
        loc = self.parse(self.data.replace("103.5", "-22"))
        self.assertEqual(loc["window"][0], 0)
        self.assertEqual(loc["inside"], 2)

    def test_unprojectable_edge_padding_expands_crop_without_fake_hits(self):
        data=self.data.replace("Error =","LocalRadius = 1737400 <meters>\n  Error =")
        def corrected(xyz,points):
            self.assertEqual(len(xyz),3)
            return points,dict(bounds_padding=[(4,100),(203,1664)])
        rec=parse_window(data,self.points,300,1800,64,corrected=corrected)
        self.assertEqual((rec["projected"],rec["inside"]),(3,3))
        self.assertEqual(rec["window"],[0,36,300,1693])
        self.assertNotIn("bounds_padding",rec)

    def test_no_silent_full_image_fallback(self):
        for corrupt in (
            self.data.replace("103.5", "nan"),
            self.data.replace("= -1 ", "= -3 "),
            self.data.replace("Sample = 285", "Sample = 285\nSample = 286"),
            self.data.replace("Error = NULL", 'Error = "missing"', 1),
            self.data + report(0, 0, 1, 1),
            self.data.split("End_Group")[0],
        ):
            with self.subTest(value=corrupt[:45]), self.assertRaises(ValidationError):
                self.parse(corrupt)
        with self.assertRaises(ValidationError):
            parse_window(self.data, self.points, 300, 100, 64)

    def test_window_modes_and_range(self):
        params = {"image_ids": ["L", "R"], "mode": "dem", "resolution_m": 4}
        windows = [[1, 2, 512, 516], [12, 43, 768, 590]]
        self.assertEqual(options(params | {"windows": windows})["windows"], windows)
        self.assertIsNone(options(params)["windows"])
        for margin in (64, 1024, 8192):
            self.assertEqual(options(params | {"auto_margin": margin})["auto_margin"], margin)
        for margin in (True, "123", 16, 64.4, 8193):
            with self.subTest(margin=margin), self.assertRaises(ValidationError):
                options(params | {"auto_margin": margin})
        with self.assertRaises(ValidationError):
            options(params | {"windows": windows, "auto_margin": 64})
        with self.assertRaises(ValidationError):
            options(params | {"mode": "geometry", "auto_margin": 64})
