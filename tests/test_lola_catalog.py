"""只用模拟的 PDS 目录和小型 PDS3 标签，不读取实际 DEM。"""

import io
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from planetary_workbench import lola_catalog as lola
from planetary_workbench.domain import ValidationError, rectangle
from planetary_workbench.meridian_regions import wrapped_rectangle
from planetary_workbench.polar_rectangle import rectangle as polar_rectangle


def label(polar=False, *, side=30336, latitude=87.5, mpp=5):
    """精简的整图标签。极区 LBL 通过 FILE_NAME 与 ^IMAGE 定位，不一定有 PRODUCT_ID。"""
    if polar:
        name = f"LDEM_{'875' if latitude == 87.5 else latitude}S_{mpp}M"
        width = height = side
        lon, lat, north, scale = 0, -90, -latitude, mpp
        projection = f'''MAP_PROJECTION_TYPE = "POLAR STEREOGRAPHIC"
KEYWORD_LATITUDE_TYPE = PLANETOCENTRIC
MAP_RESOLUTION = {30323.35/mpp:.6g} <pix/deg>'''
    else:
        name, width, height = "LDEM_128", 46080, 23040
        lon, lat, north, scale = 180, 0, 90, 236.901
        projection = '''MAP_PROJECTION_TYPE = "SIMPLE CYLINDRICAL"
WESTERNMOST_LONGITUDE = 0 <deg>
EASTERNMOST_LONGITUDE = 360 <deg>
MAP_RESOLUTION = 128 <pix/deg>'''
    return f'''PDS_VERSION_ID = PDS3
DATA_SET_ID = "LRO-L-LOLA-4-GDR-V1.0"
INSTRUMENT_ID = "LOLA"
TARGET_NAME = MOON
OBJECT = UNCOMPRESSED_FILE
FILE_NAME = "{name}.IMG"
RECORD_TYPE = FIXED_LENGTH
FILE_RECORDS = {height}
RECORD_BYTES = {width*2}
^IMAGE = "{name}.IMG"
OBJECT = IMAGE
NAME = HEIGHT
LINES = {height}
LINE_SAMPLES = {width}
SAMPLE_TYPE = LSB_INTEGER
SAMPLE_BITS = 16
UNIT = METER
SCALING_FACTOR = 0.5
OFFSET = 1737400.
END_OBJECT = IMAGE
END_OBJECT = UNCOMPRESSED_FILE
OBJECT = IMAGE_MAP_PROJECTION
{projection}
A_AXIS_RADIUS = 1737.4 <km>
B_AXIS_RADIUS = 1737.4 <km>
C_AXIS_RADIUS = 1737.4 <km>
POSITIVE_LONGITUDE_DIRECTION = EAST
CENTER_LATITUDE = {lat} <deg>
CENTER_LONGITUDE = {lon} <deg>
LINE_FIRST_PIXEL = 1
LINE_LAST_PIXEL = {height}
SAMPLE_FIRST_PIXEL = 1
SAMPLE_LAST_PIXEL = {width}
MAP_PROJECTION_ROTATION = 0.0
MAP_SCALE = {scale} <m/pix>
MAXIMUM_LATITUDE = {north} <deg>
MINIMUM_LATITUDE = -90 <deg>
LINE_PROJECTION_OFFSET = {(height-1)/2} <pix>
SAMPLE_PROJECTION_OFFSET = {(width-1)/2} <pix>
COORDINATE_SYSTEM_NAME = "MEAN EARTH/POLAR AXIS OF DE421"
END_OBJECT = IMAGE_MAP_PROJECTION
END
'''.encode("ascii")


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.region = polar_rectangle("south", [-500, -500, 1000, 2000])
        self.equator = rectangle(dict(west=-10, east=10, south=-2, north=2))

    def test_known_grid_sizes_and_region_scope(self):
        rows = list(lola._available(self.region))
        self.assertEqual(len(rows), 23)
        self.assertEqual(sum(r["pole"] == "south" for r in rows), 19)
        self.assertEqual(lola.candidate(self.region, "LDEM_875S_5M")["bytes"], 1840545792)
        self.assertEqual(lola.candidate(self.region, "LDEM_75S_240M")["bytes"], 29062688)
        self.assertEqual(lola.candidate(self.region, "LDEM_128")["bytes"], 2123366400)
        self.assertEqual({r["ppd"] for r in lola._available(self.equator)}, {4, 16, 64, 128})
        seam = wrapped_rectangle(dict(west=175, east=-178, south=83, north=88))
        self.assertEqual(lola.candidate(seam, "LDEM_80N_20M")["pole"], "north")
        with self.assertRaises(ValidationError):
            lola.candidate(seam, "LDEM_85N_10M")
        # 标称 85° 在经度 0 处有约 33 米超出实际投影整图。
        edge = rectangle(dict(west=-20, east=20, south=85, north=87))
        with self.assertRaises(ValidationError):
            lola.candidate(edge, "LDEM_85N_10M")

    def test_only_available_complete_pairs_and_sorting(self):
        def listing(url, limit):
            self.assertIn(url, lola.DIRECTORIES.values())
            path = urlsplit(url).path
            files = ["ldem_128", "ldem_512_45n_90n_000_090"] if "cylindrical" in url else [
                "ldem_85s_10m", "ldem_875s_10m", "ldem_875n_5m", "ldec_875s_5m"]
            links = [f'<A HREF="{path}{name}.{ext}">{name}.{ext}</A>'
                     for name in files for ext in ("img", "lbl")]
            # 主文件缺失或仅在外站可见，不应列为可下载。
            links += ['<a href="ldem_875s_5m.lbl">标签</a>',
                      '<a href="https://example.com/ldem_875s_5m.img">影像</a>']
            return "<br>".join(links).encode()

        with patch.object(lola, "_read", side_effect=listing) as read:
            result = lola.search(self.region)
            self.assertEqual([r["id"] for r in result["items"]], ["LDEM_875S_10M", "LDEM_85S_10M", "LDEM_128"])
            self.assertEqual(read.call_count, 2)
            self.assertEqual(result["warnings"], [])

    def test_reject_unknown_or_wrong_region_before_network(self):
        with patch.object(lola, "request") as request:
            for name in ("LDEM_875N_5M", "LDEC_128", "LDEM_../4", "LDEM_90S_5M", None):
                with self.assertRaises(ValidationError):
                    lola.product(self.region, name)
            with self.assertRaises(ValidationError):
                lola.search(None)
            request.assert_not_called()

    def test_partial_directory_failure_is_reported(self):
        def read(url, limit):
            if "cylindrical" in url:
                raise TimeoutError()
            return b'<a href="ldem_80s_20m.img">img</a><a href="ldem_80s_20m.lbl">lbl</a>'

        with patch.object(lola, "_read", side_effect=read):
            result = lola.search(self.region)
            self.assertEqual(len(result["items"]), 1)
            self.assertIn("全球", result["warnings"][0])
            with self.assertRaisesRegex(ValidationError, "全球"):
                lola.search(self.equator)

    def test_binary_headers_are_moon_meters_above_reference_sphere(self):
        with patch.object(lola, "_read", return_value=label()) as read:
            row = lola.product(self.equator, "LDEM_128")
            read.assert_called_once_with(row["label_url"], 64*1024)
            self.assertEqual(row["geotransform"], [0, 1/128, 0, 90, 0, -1/128])
        with patch.object(lola, "_read", return_value=label(True)):
            row = lola.product(self.region, "LDEM_875S_5M")
            self.assertEqual(row["geotransform"], [-75840, 5, 0, 75840, 0, -5])
            self.assertIn("Moon_South_Polar", row["wkt"])
            self.assertEqual((row["dtype"], row["scale"], row["offset"], row["nodata"]), ("<i2", 0.5, 0, None))

    def test_mismatched_labels_never_reach_image_download(self):
        for old, new in (
            (b"MOON", b"MARS"), (b"LSB_INTEGER", b"MSB_INTEGER"), (b"METER", b"KILOMETER"),
            (b"1737400.", b"1738000."), (b"0.5\n", b"0.25\n"), (b"236.901", b"23.6901"),
            (b"46080", b"23040"), (b"LDEM_128.IMG", b"OTHER.IMG"),
            (b"NAME = HEIGHT", b"NAME = HEIGHT\nMISSING_CONSTANT = 0"),
            (b"NAME = HEIGHT", b"NAME = HEIGHT\nNAME = COUNTS"),
            (b"23039.5", b"23040.5"), (b"180 <deg>", b"0 <deg>"),
        ):
            with self.subTest(old=old), patch.object(lola, "_read", return_value=label().replace(old, new)):
                with self.assertRaises(ValidationError):
                    lola.product(self.equator, "LDEM_128")

    def test_bounded_metadata_read_and_redirect(self):
        for status, url, content in ((302, "other", b"x"), (200, "other", b"x"), (200, "url", b"long")):
            response = io.BytesIO(content)
            response.geturl = lambda: url
            response.status = status
            with patch.object(lola, "request", return_value=response), self.assertRaises(ValidationError):
                lola._read("url", 3)
