"""极区矩形导出应保留原生米制边界，不能靠四个经纬角点重新连线。"""

import base64
import copy
import io
import json
import struct
import unittest
import zipfile

from planetary_workbench.domain import MOON_CRS, MOON_PROJECTED_INPUT, ValidationError, validate_region
from planetary_workbench.importers import import_geojson
from planetary_workbench.polar_rectangle import ring
from planetary_workbench.region_export import export_region
from planetary_workbench.shapefiles import import_shape, inspect
from test_shapefiles import AVAILABLE


def task(pole, extent):
    region = validate_region({"kind": "polar_rectangle", "pole": pole, "extent": extent})
    return {"id": "pilot", "name": "极区框选", "revision": 7, "region": region}


def samples():
    for pole in ("north", "south"):
        yield task(pole, [-23370.25, -43490, 36800.75, 26400])  # 包含极点
        yield task(pole, [0, 0, 25000, 5000])                 # 极点为顶点
        y = 31500 if pole == "north" else -31500
        yield task(pole, [-1100, y, 500, y + 1800])           # 跨接缝，不包极


def encoded(components):
    return [{"name": name, "data": base64.b64encode(data).decode()} for name, data in components.items()]


class PolarExportTests(unittest.TestCase):
    def assert_same_box(self, original, restored):
        for key in ("kind", "pole", "extent", "geometry", "bounds"):
            self.assertEqual(original[key], restored[key])
        draft = {k: restored[k] for k in ("kind", "pole", "extent", "source", "source_coordinate_system",
                                         "import_provenance") if k in restored}
        self.assertEqual(validate_region(draft), restored)

    def test_json_reimport_preserves_exact_extent_and_hemisphere(self):
        for sample in samples():
            with self.subTest(pole=sample["region"]["pole"], extent=sample["region"]["extent"]):
                before = copy.deepcopy(sample)
                feature = json.loads(export_region(sample, "json"))
                self.assertEqual(feature["properties"]["polar_rectangle"]["units"], "m")
                restored = import_geojson(feature, MOON_CRS)
                self.assert_same_box(sample["region"], restored)
                self.assertEqual(sample, before)

    def test_json_modified_parameters_or_display_geometry_disagree(self):
        sample = next(samples())
        for key, value in (("pole", "south"), ("extent", [0, 0, 30, 40]),
                           ("units", "km"), ("central_meridian", 15), ("scale_factor", True)):
            feature = json.loads(export_region(sample, "json"))
            feature["properties"]["polar_rectangle"][key] = value
            with self.subTest(key=key), self.assertRaises(ValidationError):
                import_geojson(feature, MOON_CRS)
        feature = json.loads(export_region(sample, "json"))
        feature["geometry"]["coordinates"][0][1][0] += .1
        with self.assertRaises(ValidationError):
            import_geojson(feature, MOON_CRS)

    @unittest.skipUnless(AVAILABLE, "需要 SHP 依赖")
    def test_shp_preserves_original_four_xy_corners_and_checks_prj(self):
        import shapefile

        for sample in samples():
            region = sample["region"]
            with self.subTest(pole=region["pole"], extent=region["extent"]):
                data = export_region(sample, "shp")
                with zipfile.ZipFile(io.BytesIO(data)) as archive:
                    with shapefile.Reader(shp=io.BytesIO(archive.read("moon-region.shp"))) as reader:
                        vertices = [list(p) for p in reader.shape(0).points]
                self.assertEqual(vertices, list(reversed(ring(region["extent"]))))
                files = encoded({"moon-region.zip": data})
                preview = inspect(files)
                self.assertEqual(preview["input_kind"], "projected")
                self.assertTrue(preview["features"][0]["eligible"])
                with self.assertRaises(ValidationError):
                    import_shape(files, 0, MOON_CRS)
                restored = import_shape(files, 0, MOON_PROJECTED_INPUT)
                self.assert_same_box(region, restored)
                self.assertFalse(restored["import_provenance"]["geometry_edited"])
                self.assertEqual(restored["import_provenance"]["conversion"]["edge_model"],
                                 "native_polar_rectangle")

    @unittest.skipUnless(AVAILABLE, "需要 SHP 依赖")
    def test_shp_inconsistent_corner_pole_or_checksum_rejected(self):
        with zipfile.ZipFile(io.BytesIO(export_region(next(samples()), "shp"))) as archive:
            original = {name: archive.read(name) for name in archive.namelist()}
        shape = bytearray(original["moon-region.shp"])
        # A single Polygon record starts its five XY pairs at byte 156.
        struct.pack_into("<d", shape, 156 + 16, -11000)
        for changes in ({"moon-region.shp": shape},
                        {"moon-region.dbf": original["moon-region.dbf"].replace(b"north", b"south")},
                        {"moon-region.shp": bytes(shape).replace(struct.pack("<d", -23370.25),
                                                                 struct.pack("<d", -11000))}):
            files = encoded(original | changes)
            self.assertFalse(inspect(files)["features"][0]["eligible"])
            with self.assertRaises(ValidationError):
                import_shape(files, 0, MOON_PROJECTED_INPUT)
