"""合成像元和模拟检测结果，覆盖贴边、接缝、无效区和发布前核对。"""
import base64
from contextlib import chdir
import csv
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from planetary_workbench import yolo_runner as runner, yolo_crater as publish
from planetary_workbench.domain import ValidationError
from test_yolo_runner import Mask

try:
    import numpy as np
    from osgeo import gdal, osr
except ImportError:
    gdal = None


class FrameChecks(unittest.TestCase):
    settings = SimpleNamespace(min_aspect=.7, max_aspect=1.43)

    def box(self, x, y, width=128, height=128, invalid=None):
        return runner.candidate((x/128, y/128, .125, .125), .75, (128,0,0,0,0,0),
                                Mask(height, width, bad=invalid), self.settings)

    def test_full_and_partial_tiles_apply_identical_edge_rules(self):
        for w,h in ((128,128), (115,98)):
            for x,y in ((8,64),(w-8,64),(64,8),(64,h-8)):
                self.assertEqual(self.box(x,y,w,h), (x,y,16.,16.,.75))
            for x,y in ((7,64),(w-7,64),(64,7),(64,h-7)):
                self.assertIsNone(self.box(x,y,w,h))
        for bad in ((55,64),(72,64),(64,55),(64,72)):
            self.assertIsNotNone(self.box(64,64,invalid=bad))
        for bad in ((56,64),(71,64),(64,56),(64,71)):
            self.assertIsNone(self.box(64,64,invalid=bad))
        with self.assertRaisesRegex(ValueError,"置信度"):
            runner.candidate((.5,.5,.125,.125),float("nan"),(128,0,0,0,0,0),Mask(128,128),self.settings)

    def test_rounded_normalized_coordinates_cannot_lose_a_touching_box(self):
        window = (2048,0,0,0,0,0)
        mask = Mask(2048,2048)
        for x in (5,2043):
            box = (x/2048,.5,10/2048,10/2048)
            self.assertEqual(runner.candidate(box,.8,window,mask,self.settings),(x,1024,10,10,.8))
        self.assertIsNone(self.box(7.99,64))

    def test_nms_output_rechecked_and_malformed_rows_not_hidden(self):
        ds = SimpleNamespace(RasterXSize=128, RasterYSize=128, GetRasterBand=lambda i:None)
        with tempfile.TemporaryDirectory() as tmp, patch.object(runner,"read_pixels") as read:
            read.return_value = None, SimpleNamespace(all=lambda:True)
            raw = Path(tmp)/"nms.csv"
            head = "id,x,y,w,h,conf,r\n"
            raw.write_text(head + "0,64,64,16,16,.8,8\n1,125,64,16,16,.7,8\n2,64,4,16,16,.9,8\n")
            self.assertEqual(runner.export(Path(tmp)/"a.tif",raw,ds,None,False),1)
            read.assert_called_once_with(None,56,56,16,16)
            for i,suffix in enumerate(("nan,8", ".5,-8", ".7", ".8,8,extra")):
                raw.write_text(head + "0,64,64,16,16,.8,8\n1,64,64,16,16," + suffix + "\n")
                with self.subTest(suffix=suffix), self.assertRaisesRegex(ValueError,"第 3 行"):
                    runner.export(Path(tmp)/f"bad{i}.tif",raw,ds,None,False)

    def test_truncated_and_corrupt_previews_cannot_be_published(self):
        raw = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"preview.png"
            path.write_bytes(raw)
            publish.check_png(path)
            for broken in (raw[:24],raw[:-1],raw[:44]+bytes([raw[44]^1])+raw[45:],raw[:33]+raw[-12:]):
                path.write_bytes(broken)
                with self.assertRaisesRegex(ValidationError,"PNG"):
                    publish.check_png(path)

    def test_inconsistent_runner_report_is_rejected(self):
        record = dict(local="input-001.tif",name="original.tif",csv="yolo-001.csv",png="")
        job = dict(records=[record], outputs=["yolo-summary.csv"])
        valid = dict(size=[128,128],count=1,device="cpu",before_nms=2)
        for changes in (dict(count=3),dict(size=[128,False]),dict(device="auto"),dict(before_nms=-1)):
            with self.subTest(**changes), tempfile.TemporaryDirectory() as tmp:
                files = Path(tmp)
                (files/".input-001.json").write_text(json.dumps(valid | changes))
                with self.assertRaisesRegex(ValidationError,"尺寸、数量或设备"):
                    publish.finish(files,job,lambda:None)


@unittest.skipIf(gdal is None,"需要可选的 GDAL 与 NumPy")
class RasterChecks(unittest.TestCase):
    def setUp(self):
        if hasattr(gdal,"ExceptionMgr"):
            self.enterContext(gdal.ExceptionMgr())
        if hasattr(osr,"ExceptionMgr"):
            self.enterContext(osr.ExceptionMgr())
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root/"input-001.tif"
        self.settings = SimpleNamespace(stretch="auto",low=1,high=99.5,conf=.3,iou=.7,imgsz=640,
                                        max_det=1000,tile=128,large_tile=0,min_aspect=.7,max_aspect=1.43,
                                        draw=False,device="cpu")

    def raster(self, values, nodata=None, transform=(0,1,0,1000,0,-1)):
        driver = gdal.GetDriverByName("GTiff")
        dtype = gdal.GDT_Byte if values.dtype == np.uint8 else gdal.GDT_Float32
        ds = driver.Create(str(self.path),values.shape[1],values.shape[0],1,dtype)
        ds.SetGeoTransform(transform)
        srs = osr.SpatialReference()
        srs.ImportFromEPSG(3857)
        ds.SetProjection(srs.ExportToWkt())
        band = ds.GetRasterBand(1)
        if nodata is not None:
            band.SetNoDataValue(nodata)
        band.WriteArray(values)
        band = ds = None

    def test_degenerate_sample_cannot_blank_a_textured_float_image(self):
        image = np.full((128,8192),120.,np.float32)
        image[:,::2] = np.arange(128).reshape(-1,1)+130
        self.raster(image)
        ds,limits = runner.image_info(self.path,self.settings)
        self.assertEqual(limits,(120.,257.))
        tile = runner.scaled(*runner.read_pixels(ds.GetRasterBand(1),0,0,128,128),limits)
        self.assertEqual((tile.min(),tile.max()),(1,255))
        self.settings.stretch = "none"
        with self.assertRaisesRegex(ValueError,"8 位"):
            runner.image_info(self.path,self.settings)

    def test_nodata_isis_and_nonfinite_pixels_are_not_contrast(self):
        self.settings.low,self.settings.high = 0,100
        self.raster(np.array([[-3.4e38,np.nan,np.inf,-999,3,13]],np.float32),nodata=-999)
        ds,limits = runner.image_info(self.path,self.settings)
        self.assertEqual(limits,(3.,13.))
        self.assertEqual(runner.scaled(*runner.read_pixels(ds.GetRasterBand(1),0,0,6,1),limits).tolist(),
                         [[0,0,0,0,1,255]])

    def test_singular_affine_is_invalid(self):
        self.raster(np.ones((16,16),np.uint8),transform=(5,2,4,9,1,2))
        with self.assertRaisesRegex(ValueError,"仿射"):
            runner.image_info(self.path,self.settings)

    def test_mock_detector_maps_overlap_to_original_pixels_and_skips_padding(self):
        self.raster(np.tile(np.arange(1,193,dtype=np.uint8),(128,1)))
        ds,limits = runner.image_info(self.path,self.settings)
        self.assertIsNone(limits)
        buffers = [io.StringIO() for _ in runner.LABELS]
        boxes = SimpleNamespace(xywhn=np.array([[.5,.5,.125,.125]]),conf=np.array([.875]))
        detector = SimpleNamespace(model=Mock(return_value=[SimpleNamespace(boxes=boxes)]))
        with patch.object(runner,"notify"):
            self.assertEqual(runner.infer(ds,limits,detector,self.settings,buffers,"test"),2)
        self.assertEqual(detector.model.call_count,3)
        self.assertEqual([s.getvalue().strip() for s in buffers],
                         ["64.0 64.0 16.0 16.0 0.875","128.0 64.0 16.0 16.0 0.875","",""])

    def test_empty_tiles_write_headers_without_model_or_nms(self):
        self.raster(np.zeros((128,128),np.uint8))
        detector = Mock()
        tables = self.root/"tables"
        tables.mkdir()
        with chdir(self.root), patch.object(runner,"notify"):
            runner.detect(self.path,self.settings,detector,tables,"test")
        detector.model.assert_not_called()
        detector.nms_crater.assert_not_called()
        report = json.loads((self.root/".input-001.json").read_text())
        self.assertEqual((report["count"],report["before_nms"]),(0,0))
        with self.path.with_suffix(".csv").open() as stream:
            self.assertEqual(list(csv.reader(stream)),[runner.COLUMNS])

    def test_nms_failure_after_detection_is_not_an_empty_success(self):
        self.raster(np.tile(np.arange(1,129,dtype=np.uint8),(128,1)))
        boxes = SimpleNamespace(xywhn=np.array([[.5,.5,.125,.125]]),conf=np.array([.875]))
        detector = SimpleNamespace(model=Mock(return_value=[SimpleNamespace(boxes=boxes)]),
                                   nms_crater=Mock(side_effect=ValueError("bad NMS")))
        tables = self.root/"tables"
        tables.mkdir()
        with chdir(self.root), patch.object(runner,"notify"), self.assertRaisesRegex(ValueError,"bad NMS"):
            runner.detect(self.path,self.settings,detector,tables,"test")
        self.assertFalse((self.root/".input-001.json").exists())
        self.assertFalse(self.path.with_suffix(".csv").exists())
