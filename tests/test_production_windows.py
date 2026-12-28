"""按研究区反算双景匹配窗口的坐标、裁边和错误路径。"""

import importlib.util
import unittest

from planetary_workbench.domain import ValidationError, rectangle, validate_region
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

    @unittest.skipUnless(importlib.util.find_spec("shapely"),"需要区域依赖")
    def test_sample_points_do_not_include_missing_corners_or_seam_holes(self):
        triangle=validate_region(dict(kind="polygon",vertices=[[0,0],[1,0],[0,1]]))
        samples=ground_points(triangle)
        self.assertGreaterEqual(len(samples),3)
        self.assertTrue(all(lon+lat<=1 for lat,lon in samples))
        seam=validate_region(dict(kind="polygon",vertices=[[179,-1],[-178,-1],[-178,1],[179,1]],
                                  holes=[[[179.5,-.5],[-179.5,-.5],[-179.5,.5],[179.5,.5]]]))
        samples=ground_points(seam)
        self.assertIn((0,181.25),samples)
        self.assertTrue(all(179<=lon<=182 for lat,lon in samples))
        self.assertFalse(any(179.5<lon<180.5 and abs(lat)<.5 for lat,lon in samples))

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

    def test_margin_cannot_create_overlap_but_samples_can_straddle_a_narrow_image(self):
        requested=[(1,0),(2,1),(3,2)]
        def locate(columns):
            text="".join(report(a,b,x,y) for (a,b),x,y in zip(requested,columns,[200,350,440]))
            return parse_window(text+"End\n",requested,225,800,256)
        for outside in ([-40,-45,-50],[225.5,246,256]):
            with self.assertRaisesRegex(ValidationError,"影像外"):
                locate(outside)
        crossing=locate([-10,240,-50])
        self.assertEqual((crossing["window"][2],crossing["inside"]),(225,0))
        self.assertEqual(locate([.5,225.49,225.5])["inside"],2)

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
