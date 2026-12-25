import importlib.util
import json
import math
import struct
import unittest
from pathlib import Path

from planetary_workbench.search_window import Window, needs_local


def bounds(west, south, east, north):
    return dict(west=west, south=south, east=east, north=north)


def quad(a, b, c, d):
    data = struct.pack("<BIII", 1, 3, 1, 5)
    data += b"".join(struct.pack("<dd", *point) for point in (a, b, c, d, a))
    return {"pgg_search": data.hex()}


def box(west, south, east, north):
    return quad((west, south), (east, south), (east, north), (west, north))


class SearchWindowTests(unittest.TestCase):
    def test_polar_or_wide_only(self):
        self.assertFalse(needs_local(None))
        self.assertFalse(needs_local(bounds(-1, 0, 5, 12)))
        self.assertFalse(needs_local(bounds(170, -1, -175, 1)))
        self.assertTrue(needs_local(bounds(20, 60, 21, 61)))
        self.assertTrue(needs_local(bounds(20, -65, 21, -60)))
        self.assertTrue(needs_local(bounds(-10, -90, 5, -40)))
        self.assertTrue(needs_local(bounds(-10, 10, 5, 90)))
        self.assertTrue(needs_local(bounds(-90, 0, 90, 1)))
        self.assertTrue(needs_local(bounds(15, -4, -15, 5)))

    def test_real_ser_srid_and_long_arc_reaching_into_polar_strip(self):
        source = Path(__file__).parent / "fixtures" / "ser_shadowcam.json"
        row = json.loads(source.read_text())[0]["data"][0]
        self.assertIs(Window(bounds(-180, -90, 180, -89)).intersects(row), True)
        self.assertIs(Window(bounds(-180, 80, 180, 90)).intersects(row), False)
        # M018922382SE 的四个角点都在南纬 87.6° 以北，但长边经过该南极窗口。
        footprint = quad((104.995128, -87.496954), (100.894012, -87.553049),
                         (-108.404145, -87.252163), (-112.138243, -87.201602))
        self.assertIs(Window(bounds(126, -89.01, 132, -88.92)).intersects(footprint), True)
        self.assertIs(Window(bounds(-10, -89.01, 0, -88.92)).intersects(footprint), False)

    def test_extremum_between_vertices_both_poles_and_annulus(self):
        apex = math.degrees(math.atan2(math.tan(math.radians(85)), .5))
        for sign in (-1, 1):
            arc = box(-60, sign*84, 60, sign*85)

            def window(w, s, e, n):
                low, high = sorted([s*sign, n*sign])
                return Window(bounds(w, low, e, high))

            self.assertIs(window(-180, apex, 180, 90).intersects(arc), True)
            self.assertIs(window(-180, apex+.001, 180, 90).intersects(arc), False)
            self.assertIs(window(-1, apex-.01, 1, 90).intersects(arc), True)
            self.assertIs(window(49, apex-.01, 60, 90).intersects(arc), False)
            self.assertIs(window(-180, 80, 180, 81).intersects(arc), False)
            self.assertIs(window(-180, 86, 180, 86.1).intersects(arc), True)
            polar = quad(*[(lon, 80*sign) for lon in (-135, -45, 45, 135)])
            self.assertIs(window(-180, 89, 180, 90).intersects(polar), True)
            self.assertIs(window(172, 89, -170, 90).intersects(polar), True)
            # 足迹沿 0°/180° 的边经过极点，与另一扇区仅在极点相交。
            pole_edge = quad((0, sign*80), (180, sign*80), (150, sign*78), (30, sign*78))
            self.assertIs(window(-100, 89, -80, 90).intersects(pole_edge), True)
            self.assertIs(window(-100, 89, -80, 89.5).intersects(pole_edge), False)
            # 两条沿相同经圈折返，不能将退化轮廓当作区外。
            self.assertIsNone(window(-10, 89, 10, 90).intersects(box(0, 80*sign, 180, 81*sign)))

    def test_wrap_disjoint_containment_and_touches(self):
        seam = box(178, -4, -178, 4)
        self.assertIs(Window(bounds(179, -1, -179, 1)).intersects(seam), True)
        self.assertIs(Window(bounds(-100, -8, 100, 8)).intersects(seam), False)
        self.assertIs(Window(bounds(178, -8, -178, 8)).intersects(box(-2, -2, 2, 2)), False)
        self.assertIs(Window(bounds(179, -1, -179, 1)).intersects(box(177, 0, 179, 2)), True)
        self.assertIs(Window(bounds(-180, -1, -175, 1)).intersects(box(177, -1, 180, 1)), True)
        self.assertIs(Window(bounds(-90, -1, 90, 1)).intersects(box(0, -5, 1, 5)), True)
        self.assertIs(Window(bounds(-120, -1, 120, 1)).intersects(box(89, -5, 91, 5)), True)
        self.assertIs(Window(bounds(10, -1, -10, 1)).intersects(box(-5, -5, 5, 5)), False)
        # 经纬外接框相交，斜向条带本身并未进入窗口。
        strip = quad((173, 0), (174, 0), (-178, 5), (-179, 5))
        self.assertIs(Window(bounds(179, 0, -179, 1)).intersects(strip), False)
        self.assertIs(Window(bounds(179, 3, -179, 4)).intersects(strip), True)

    @unittest.skipUnless(importlib.util.find_spec("shapely"), "多环和多部件需 Shapely")
    def test_hole_and_multiple_parts(self):
        from shapely.geometry import MultiPolygon, Polygon
        def ring(lat):
            return [(lon, lat) for lon in (-135, -45, 45, 135)]

        belt = Polygon(ring(80), [ring(87)])
        other = Polygon([(1, 0), (2, 0), (1, 1)])
        raw = {"pgg_search": MultiPolygon([belt, other]).wkb_hex}
        self.assertIs(Window(bounds(-180, 89, 180, 90)).intersects(raw), False)
        self.assertIs(Window(bounds(4, 85, 9, 86)).intersects(raw), True)
        self.assertIs(Window(bounds(-170, -5, 50, 5)).intersects(raw), True)

    def test_missing_damaged_out_of_range_and_crossed_rings_are_unknown(self):
        window = Window(bounds(0, 60, 3, 63))
        crossed = quad((1, 61), (2, 62), (1, 62), (2, 61))
        for invalid in (None, {}, {"pgg_search": "not hex"}, {"pgg_search": "0103"},
                        {"pgg_search": "00"*150000}, box(1, -99, 2, -85),
                        box(0, 0, math.nan, 1), crossed):
            self.assertIsNone(window.intersects(invalid))
