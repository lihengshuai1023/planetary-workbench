"""用临时目录、模拟头部和极小的合成数组验证参考地形入口，不读取真实科学数据。"""

import importlib.util
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

from planetary_workbench.domain import ValidationError
from planetary_workbench.production_grid import polar_projection
from planetary_workbench.reference_import import check_lola_environment, convert_lola, import_dem, list_dems
from planetary_workbench.service import WorkbenchService
from test_reference_dem import AVAILABLE, HEADER, WKT


class ReferenceFixture(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.service = WorkbenchService(self.root / "state")
        self.catalog = self.service.catalog
        task = self.service.store.create_task({"name": "参考地形"})
        self.tid = task["id"]
        self.task = self.service.store.update_task(self.tid, {
            "task": {"name": task["name"]}, "revision": task["revision"],
            "bounds": {"west": 10.001, "east": 10.02, "south": -80.015, "north": -80.001},
        })
        self.dem = self.root / "z地形.TIFF"
        self.service.environment = lambda: {"selected_prefix": sys.prefix}


@unittest.skipUnless(AVAILABLE, "需要区域坐标依赖")
class ReferenceImportTests(ReferenceFixture):
    def register(self, path, header=HEADER):
        with patch("planetary_workbench.reference_import._prefix", return_value="/mock"), \
                patch("planetary_workbench.raster_metadata.probe_raster", return_value=header):
            return import_dem(self.service, self.tid, str(path))

    def test_single_dem_on_second_page_uses_task_scope_and_keeps_selection_and_binding(self):
        for i in range(101):
            (self.root / f"a{i:03}.img").write_bytes(b"mock")
        self.catalog.import_path(self.tid, str(self.root))
        first = self.catalog.page(self.tid)["items"][0]
        self.catalog.select_one(self.tid, first["id"], True)
        self.dem.write_bytes(b"fixture")
        entry = self.register(self.dem)
        self.assertTrue(entry["candidate"])
        self.assertEqual(entry["pixel_unit"], "degree")
        self.assertFalse(entry["bound"])
        self.assertEqual(entry["coverage"]["status"], "boundary_samples_inside")
        self.assertEqual(self.service.store.get_task(self.tid), self.task)
        self.assertNotIn(entry["id"], [row["id"] for row in self.catalog.page(self.tid)["items"]])
        self.assertEqual(list_dems(self.service, self.tid), [entry])
        other = self.service.store.create_task({"name": "另一个任务"})
        self.assertEqual(list_dems(self.service, other["id"]), [])
        ref = {"product_id": entry["id"], "height_units": "m", "height_reference": "sphere_1737400"}
        bound = self.service.store.update_task(self.tid, {
            "task": {"name": self.task["name"], "reference_dem": ref},
            "revision": self.task["revision"], "bounds": self.task["region"]["bounds"],
        })
        self.assertEqual(self.register(self.dem)["id"], entry["id"])
        another = self.root / "other.tif"
        another.write_bytes(b"other")
        result = self.register(another, HEADER | {"geotransform": [120, .01, 0, 30, 0, -.01]})
        self.assertEqual(result["coverage"]["status"], "boundary_samples_outside")
        self.assertEqual(self.service.store.get_task(self.tid), bound)
        options = list_dems(self.service, self.tid)
        self.assertEqual([item["bound"] for item in options], [True, False])
        self.assertEqual([p["id"] for p in self.catalog.list(self.tid) if p["selected"]], [first["id"]])
        json.dumps(options, allow_nan=False)

    def test_buffer_choice_must_match_preserved_run_task_and_files(self):
        from planetary_workbench.archive_files import attrs
        from planetary_workbench.auditstate import fingerprint
        from planetary_workbench.production import digest
        other = self.service.store.create_task({"name": "提供原 DEM 的任务"})
        base = self.service.store.data_dir / "production" / other["id"] / ("a"*32)
        folder = base / "results" / "dem"
        folder.mkdir(parents=True)
        main = folder / "terrain-DEM.tif"
        extra = folder / "interpolation-DEM.tif"
        main.write_bytes(b"mock product")
        extra.write_bytes(b"mock buffer")
        entry = self.register(main)
        self.assertIn("边缘可能缺值", entry["edge_warning"])
        self.assertNotIn("buffer", entry)  # 同目录、同名仍然缺少运行依据。
        files = [dict(role=role,name=src.name,size=src.stat().st_size,sha256=digest(src),attrs=attrs(src.stat()))
                 for src,role in [(main,"product"),(extra,"interpolation")]]
        step = dict(id="dem",kind="dem",label="立体地形",dependencies=[],index=None)
        snap = dict(task_id=other["id"],revision=1,options=dict(mode="stereo_dom"),images=[],steps=[step])
        report = dict(step,files=files,inputs={},parents={},plan_hash=fingerprint(snap))
        state = dict(id=base.name,task_id=other["id"],count=1,hash=fingerprint(snap),revision=1,
                     status="succeeded",completed=[report],input_hashes={})
        for filename,record in ((base/"snapshot.json",snap),(base/"state.json",state),(folder/"step.json",report)):
            filename.write_text(json.dumps(record))
        option, = list_dems(self.service,self.tid)
        link=option["buffer"]
        self.assertEqual(link["path"],str(extra))
        with self.assertRaisesRegex(ValidationError,"已变化"):
            import_dem(self.service,other["id"],main,buffer_token=link["token"])
        with self.assertRaisesRegex(ValidationError,"已变化"):
            import_dem(self.service,self.tid,main,buffer_token="stale")
        with patch("planetary_workbench.reference_import._prefix",return_value="/mock"), \
                patch("planetary_workbench.raster_metadata.probe_raster",return_value=HEADER):
            accepted=import_dem(self.service,self.tid,main,buffer_token=link["token"])
        self.assertEqual(accepted["path"],str(extra))
        self.assertEqual(self.service.store.get_task(self.tid),self.task)
        self.assertFalse(any(p["selected"] for p in self.catalog.list(self.tid)))
        extra.write_bytes(b"changed")
        self.assertFalse(any("buffer" in item for item in list_dems(self.service,self.tid)))
        with self.assertRaisesRegex(ValidationError,"已变化"):
            import_dem(self.service,self.tid,main,buffer_token=link["token"])

    def test_changed_file_and_invalid_raster_cannot_masquerade_as_candidates(self):
        self.dem.write_bytes(b"fixture")
        invalid = self.register(self.dem, HEADER | {"band_count": 3})
        self.assertFalse(invalid["candidate"])
        self.assertIn("单波段", str(invalid["blockers"]))
        self.assertEqual(list_dems(self.service, self.tid), [])
        self.assertTrue(self.register(self.dem)["candidate"])
        self.dem.write_bytes(b"modified")
        item, = list_dems(self.service, self.tid)
        self.assertFalse(item["candidate"])
        self.assertIn("重新导入", str(item["blockers"]))

    def test_rejects_ordinary_footage_directories_and_missing_files_before_indexing(self):
        photo = self.root / "camera.img"
        photo.write_bytes(b"fixture")
        for path in [None, {}, "relative.tif", "/bad\0.tif", self.root, photo, self.dem]:
            with self.subTest(path=path), self.assertRaises(ValidationError):
                import_dem(self.service, self.tid, path)
        self.assertEqual(self.catalog.list(self.tid), [])

    def test_dem_suffix_with_trailing_space_cannot_use_an_adjacent_tiff(self):
        padded = self.dem.with_name(self.dem.name + " ")
        padded.write_bytes(b"not a supported suffix")
        self.dem.write_bytes(b"other")
        with self.assertRaisesRegex(ValidationError, "空白"):
            self.register(padded)
        self.assertFalse(self.catalog.list(self.tid))

    def test_empty_dem_does_not_reach_catalog_or_probe(self):
        self.dem.touch()
        with self.assertRaisesRegex(ValidationError, "空文件"):
            self.register(self.dem)
        self.assertFalse(self.catalog.list(self.tid))

    def test_contradictory_height_tags_block_import_history_and_bound_use(self):
        from planetary_workbench.raster_metadata import reference_status
        self.dem.write_bytes(b"fixture")
        for unit, tags, marker in (("km", {}, "km"), ("Feet", {}, "Feet"),
                                   ("m", {"workbench_unit":"cm"}, "cm"),
                                   ("m", {"height_reference":"sphere_1738000"}, "1738000")):
            with self.subTest(unit=unit, tags=tags):
                header=HEADER|tags|{"bands":[HEADER["bands"][0]|{"unit":unit}]}
                entry=self.register(self.dem,header)
                self.assertFalse(entry["candidate"])
                self.assertIn(marker,str(entry["blockers"]))
                history,=list_dems(self.service,self.tid)
                self.assertFalse(history["candidate"])
                task=self.task|{"reference_dem":dict(product_id=entry["id"],height_units="m",
                                                      height_reference="sphere_1737400")}
                status=reference_status(task,self.catalog.detail(self.tid,entry["id"]))
                self.assertFalse(status["preparation_ready"])
                self.assertIn(marker,str(status["blockers"]))

    def test_unknown_or_missing_height_tags_still_allow_explicit_declaration(self):
        band=HEADER["bands"][0].copy()
        band.pop("unit")
        self.dem.write_bytes(b"fixture")
        for tags in ({},{"unit":""},{"unit":"unknown"},{"unit":"metre"}):
            with self.subTest(tags=tags):
                entry=self.register(self.dem,HEADER|{"bands":[band|tags]})
                self.assertTrue(entry["candidate"])
                self.assertFalse(entry["bound"])
        for tag in ({"scale":0.5},{"offset":1737400}):
            entry=self.register(self.dem,HEADER|{"bands":[band|tag|{"unit":"m"}]})
            self.assertFalse(entry["candidate"])
            self.assertIn("比例/偏移",str(entry["blockers"]))

    def test_replacement_preserving_size_and_mtime_changes_review_identity(self):
        from planetary_workbench.archive_files import attrs
        from planetary_workbench.auditstate import fingerprint
        self.dem.write_bytes(b"first")
        signed=HEADER|{"file_version":fingerprint(attrs(self.dem.lstat()))}
        before=self.register(self.dem,signed)
        self.assertTrue(before["candidate"])
        original=self.dem.stat()
        replacement=self.root/"replacement.tiff"
        replacement.write_bytes(b"other")
        os.utime(replacement,ns=(original.st_atime_ns,original.st_mtime_ns))
        replacement.replace(self.dem)
        after,=list_dems(self.service,self.tid)
        self.assertEqual(after["id"],before["id"])
        self.assertNotEqual(after["file_version"],before["file_version"])
        self.assertFalse(after["candidate"])
        self.assertIn("重新导入",str(after["blockers"]))
        self.assertTrue(self.register(self.dem)["candidate"])

    def test_latest_failed_probe_supersedes_previously_accepted_header(self):
        from planetary_workbench.raster_metadata import RasterReadError
        self.dem.write_bytes(b"terrain")
        candidate=self.register(self.dem)
        for failure in (RasterReadError("无法打开栅格"),ValidationError("检查工具不可用")):
            with patch("planetary_workbench.raster_metadata.probe_raster",side_effect=failure), self.assertRaises(ValidationError):
                self.catalog.inspect_raster(self.tid,candidate["id"],"/mock")
            failed,=list_dems(self.service,self.tid)
            self.assertFalse(failed["candidate"])
            self.assertIn("重新检查",str(failed["blockers"]))
        self.assertTrue(self.register(self.dem)["candidate"])
        self.assertTrue(list_dems(self.service,self.tid)[0]["candidate"])


@unittest.skipUnless(AVAILABLE, "需要区域坐标依赖")
class LolaConversionTests(ReferenceFixture):
    def setUp(self):
        super().setUp()
        self.img = self.root / "source.img"
        self.img.write_bytes(struct.pack("<8h", -3, 7, -32768, 0, -1, 400, 33, 4))
        self.product = dict(id="LDEM_TEST", width=4, height=2, kind="polar", bytes=16,
                            scale=.5, offset=0., nodata=-32768, dtype="<i2",
                            wkt=polar_projection("south")[2], geotransform=[-20, 10, 0, 10, 0, -10])

    def test_refuses_bad_source_cancel_and_overwrite(self):
        with patch("planetary_workbench.reference_import._prefix", return_value="/mock"), \
                patch("planetary_workbench.reference_import._run") as run:
            for change in ({"bytes": 20}, {"dtype": "<u2"}, {"offset": 1737400}, {"wkt": WKT}):
                with self.subTest(change=change), self.assertRaises(ValidationError):
                    convert_lola(self.service, self.product | change, self.img, self.dem, lambda: False)
            with self.assertRaisesRegex(ValidationError, "已取消"):
                convert_lola(self.service, self.product, self.img, self.dem, lambda: True)
            self.assertFalse(self.dem.exists())
            self.dem.write_bytes(b"keep")
            with self.assertRaisesRegex(ValidationError, "未覆盖"):
                convert_lola(self.service, self.product, self.img, self.dem, lambda: False)
            self.assertEqual(self.dem.read_bytes(), b"keep")
            run.assert_not_called()

    @unittest.skipUnless(importlib.util.find_spec("osgeo") and importlib.util.find_spec("numpy")
                         and (Path(sys.prefix) / "bin/python").is_file(), "需要当前环境中有 GDAL 和 NumPy")
    def test_tiny_real_geotiff_has_relative_metres_nodata_and_correct_longitudes(self):
        from osgeo import gdal
        if hasattr(gdal, "ExceptionMgr"):
            self.enterContext(gdal.ExceptionMgr())
        self.assertEqual(check_lola_environment(self.service), sys.prefix)
        convert_lola(self.service, self.product, self.img, self.dem, lambda: False)
        product = import_dem(self.service, self.tid, self.dem)
        self.assertTrue(product["candidate"])
        self.assertEqual(product["geotransform"], self.product["geotransform"])
        self.assertEqual(product["pixel_unit"], "m")
        self.assertEqual(product["band"]["unit"], "m")
        self.assertEqual(product["height_reference"], "sphere_1737400")
        raster = gdal.Open(str(self.dem))
        self.assertEqual(raster.GetMetadataItem("HEIGHT_REFERENCE"), "sphere_1737400")
        self.assertEqual(struct.unpack("8f", raster.ReadRaster()),
                         (-1.5, 3.5, product["band"]["nodata"], 0, -.5, 200, 16.5, 2))
        raster = None
        globe = self.root / "globe.tif"
        spec = self.product | {"kind": "global", "geotransform": [0, 90, 0, 90, 0, -90],
                               "nodata": None, "wkt": WKT}
        convert_lola(self.service, spec, self.img, globe, lambda: False)
        entry = import_dem(self.service, self.tid, globe)
        self.assertEqual(entry["coverage"]["status"], "boundary_samples_inside")
        self.assertEqual(entry["geotransform"], [-180, 90, 0, 90, 0, -90])
        self.assertEqual(entry["pixel_unit"], "degree")
        self.assertEqual(entry["band"]["unit"], "m")
        self.assertIsNone(entry["band"]["nodata"])
        raster = gdal.Open(str(globe))
        self.assertEqual(struct.unpack("8f", raster.ReadRaster()), (-16384, 0, -1.5, 3.5, 16.5, 2, -.5, 200))
        bad = self.root / "invalid.tif"
        with self.assertRaisesRegex(ValidationError, "超出标签"):
            convert_lola(self.service, spec | {"minimum": -30000}, self.img, bad, lambda: False)
        self.assertFalse(bad.exists())
