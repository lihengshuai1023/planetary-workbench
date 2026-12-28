"""原像像元分类、边缘、通道边界及相邻块状态。"""
import unittest

import numpy as np

from planetary_workbench.sensor_quality import CubeQuality, SPECIAL, patch_values, special_counts


class SensorDiagnostics(unittest.TestCase):
    def test_rejects_partial_duplicate_and_out_of_bounds_blocks(self):
        a = np.zeros((128,128),dtype="f4")
        valid = np.ones_like(a,bool)
        qa = CubeQuality(128,128,"nac","iof")
        for x,y,data,mask in [(0,0,a[:1],valid[:1]),(-128,0,a,valid),(0,128,a,valid),
                              (0,0,a,valid.astype("uint8"))]:
            with self.assertRaises(ValueError):
                qa.feed(x,y,data,mask)
        qa.feed(0,0,a,valid)
        with self.assertRaisesRegex(ValueError,"重复"):
            qa.feed(0,0,a,~valid)
        self.assertEqual(qa.report()[0]["special"]["other"],0)

    def test_scaled_cdr_strips_match_full_width_blocks_without_holding_a_scene(self):
        # 只检查首尾两格，不分配整幅 9 亿像元的影像。
        width,height = 5064,703*256+145
        part = CubeQuality(width,height,"nac","iof")
        full = CubeQuality(width,height,"nac","iof")
        self.assertEqual(part.edge,256)
        for y in (0,height//256*256):
            h = min(height-y,256)
            a = np.zeros((h,width),dtype="f4")
            a[:,1::2] = 3.
            a[-1,-1] = np.uint32(0xff7ffffe).view("f4")
            valid = a>=0
            for offset in range(0,h,128):
                part.feed(0,y+offset,a[offset:offset+128],valid[offset:offset+128])
            self.assertIsNone(part.pending)
            full.feed(0,y,a,valid)
        self.assertEqual(part.cells,full.cells)
        self.assertEqual(part.counts.tolist(),[0,0,0,2,0,0])
        part.feed(0,256,a[:128],valid[:128])
        with self.assertRaisesRegex(ValueError,"相邻"):
            part.feed(0,512,a[:128],valid[:128])
        with self.assertRaisesRegex(ValueError,"不完整"):
            part.report()

    def test_exact_codes_and_dark_pixels(self):
        for order in ("<", ">"):
            specials = np.arange(0xff7ffffb, 0xff800000, dtype="u4").view("f4")
            a = np.array([*specials, np.nan, np.inf, -1., 0., .05], dtype=order+"f4")
            good = np.isfinite(a) & (np.abs(a) < 1e29)
            self.assertEqual(special_counts(a, good), (1,1,1,1,1,2))
            self.assertEqual(a[good].shape[0], 3)
        # 非 Real 的 CUB 不能根据数值近似推定 ISIS 原因
        self.assertEqual(special_counts(a.astype(float), good), (0,0,0,0,0,7))

    def test_no_data_and_edge_cells(self):
        rng = np.random.default_rng(18)
        for n in range(20,29):
            a = rng.normal(size=(n,n+1))
            self.assertGreater(patch_values(a,np.ones_like(a,bool))[0],0)
        qa = CubeQuality(515,203,"nac","iof")
        a = np.zeros((203,515),dtype="f4")
        a[:,512:] = np.uint32(0xff7ffffb).view("f4")
        for x in (0,512):
            block = a[:,x:x+512]
            qa.feed(x,0,block,block==0)
        summary,report = qa.report()
        self.assertEqual(summary["special"]["null"],609)
        self.assertEqual(report["cells"][-1], [225,0,0,0,0,0,None,None,None])
        self.assertEqual(summary["texture"],0)
        self.assertIsNone(summary["columns"])

    def test_shadowcam_boundary_only_with_correct_neighbour(self):
        qa = CubeQuality(3072,128,"shadowcam","radiance")
        for x in range(0,3072,512):
            a = np.full((128,512), x/256, dtype="f4")
            valid = np.ones_like(a,bool)
            if x == 512:
                valid[:,-1] = False
            qa.feed(x,0,a,valid)
        summary,report = qa.report()
        self.assertEqual(summary["column_delta"],2)
        self.assertEqual([r[-1] for r in report["cells"][::4]],[None,2,None,2,2,2])
        self.assertIsNone(report["cells"][3][-1])
        self.assertEqual(summary["special"]["other"],128)

    def test_nac_odd_even_and_missing_blocks(self):
        a = np.zeros((60,5064),dtype="f4")
        a[:,1::2] = -3.
        qa = CubeQuality(5064,60,"nac","radiance")
        with self.assertRaisesRegex(ValueError,"不完整"):
            qa.report()
        qa.feed(0,0,a,np.ones_like(a,bool))
        summary,report = qa.report()
        self.assertEqual(list(summary["special"]),[*SPECIAL,"other"])
        self.assertEqual(summary["column_delta"],3)
        self.assertEqual(report["cells"][-1][-1],-3)
