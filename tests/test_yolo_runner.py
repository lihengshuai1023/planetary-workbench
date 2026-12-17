"""不依赖本机模型的切片、坐标和最终检测表回归。"""
import csv
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from planetary_workbench import yolo_runner as runner


class Mask:
    """模拟原图范围内的有效像元，记录检测框触及的行列区间。"""
    def __init__(self, rows, cols, bad=None):
        self.shape = (rows, cols)
        self.bad = bad

    def __getitem__(self, item):
        rows, cols = item
        valid = (not self.bad or self.bad[0] not in range(*rows.indices(self.shape[0]))
                 or self.bad[1] not in range(*cols.indices(self.shape[1])))
        return SimpleNamespace(all=lambda:valid)


class DetectorGeometry(unittest.TestCase):
    limits = SimpleNamespace(min_aspect=0.7, max_aspect=1.43)

    def test_grid_edges_and_large_scale(self):
        tiles = list(runner.windows(1280, 1280, 640, 5000))
        self.assertEqual([sum(t[-1] == index for t in tiles) for index in range(4)], [4,5,0,0])
        self.assertEqual(list(runner.windows(513, 521, 640, 5000)), [(640,0,0,0,0,0)])
        tiles = list(runner.windows(1282, 1024, 640, 1024))
        self.assertIn((640,1280,640,0,0,0), tiles)
        self.assertIn((1024,0,0,0,0,2), tiles)
        self.assertEqual({t[-1] for t in runner.windows(1282,1024,640,0)}, {0,1})

    def test_overlap_must_cross_each_active_seam(self):
        window = (640,320,960,320,320,1)
        mask = Mask(640,640)
        def project(x,y):
            return runner.candidate((x,y,.1,.1),.76312,window,mask,self.limits)
        self.assertEqual(project(.5,.5), (640,1280,64,64,.763))
        self.assertIsNone(project(.4,.5))
        self.assertIsNone(project(.5,.3))

    def test_padding_nodata_and_aspect_are_rejected(self):
        window = (640,640,0,0,0,0)
        mask = Mask(521,513,bad=(310,310))
        def project(x,y,w=.1,h=.1):
            return runner.candidate((x,y,w,h), .85, window, mask, self.limits)
        self.assertEqual(project(.2,.2), (768,128,64,64,.85))
        self.assertIsNone(project(.5,.5))  # 框内存在无效像元
        self.assertIsNone(project(.8,.3))  # 中心仍在影像范围内，右边越过真实边界
        self.assertIsNone(project(.2,.85))
        self.assertIsNone(project(.2,.2,w=.25))

    def test_final_table_rechecks_nodata_deduplicates_and_numbers(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/"input-001.tiff"
            raw = Path(folder)/"raw.csv"
            raw.write_text("id,x,y,w,h,conf,r\n0,10,15,8,10,.8,9\n1,10,15,8,10,.8,9\n"
                           "2,75,33,10,10,.7,10\n3,23,13,12,12,.6,12\n")
            ds = SimpleNamespace(RasterXSize=80, RasterYSize=64, GetRasterBand=lambda index:None)
            def pixels(band,x,y,w,h):
                return None,SimpleNamespace(all=lambda:x+w<80)
            with patch.object(runner, "read_pixels", pixels):
                self.assertEqual(runner.export(path,raw,ds,None,False),2)
            with path.with_suffix(".csv").open() as stream:
                data = list(csv.DictReader(stream))
            self.assertEqual(list(data[0]),runner.COLUMNS)
            self.assertEqual([r["id"] for r in data],["0","1"])
            self.assertEqual([float(r["r"]) for r in data],[9,12])
