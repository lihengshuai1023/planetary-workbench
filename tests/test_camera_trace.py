"""沿轨姿态曲线与同景不同相机版本的误差边界。"""
import copy
import math
import unittest

import numpy as np

from planetary_workbench.camera_trace import (
    CK, SPK, ANGLES, _angle_residual, _decode, compare,
)


def sample():
    return dict(label_fields=dict(instrument="NACL", target="Moon", product_id="M181058717LE",
                                  observed_at="2026-01-01", stop_time="2026-01-02", samples=5064, lines=1200),
                trace=dict(grid_id="same", tables={CK:{"id":"a"},SPK:{"id":"b"}}),
                isis=dict(requested=2, points=[dict(sample=1,line=1,latitude=89.,longitude=179.99),
                                               dict(sample=2,line=1,latitude=89.,longitude=150.)]),
                checked_at="2026-12-19")


class CameraTraceTests(unittest.TestCase):
    def test_uneven_sampling_sign_and_local_peak(self):
        t = np.array([0.,.01,.02,.05,.08,.11,.13,.21])
        def track(angle):
            q = np.zeros((len(t),4))
            q[:,0], q[:,3] = np.cos(angle*.5), np.sin(angle*.5)
            q[::2] *= -1
            return q
        self.assertLess(_angle_residual(t,track(t*.08))["max_urad"],1e-6)
        a = t*.08
        a[3] += 25e-6
        d = _angle_residual(t,track(a))
        self.assertAlmostEqual(d["max_urad"],25.,places=5)
        self.assertAlmostEqual(d["peak_offset_s"],.05)
        self.assertEqual(len(d["bins"]),64)
        self.assertGreater(d["bins"].count(None),50)

    def test_table_order_size_et_and_unsupported_coefficients(self):
        cols = [dict(NAME=k,TYPE="Double",SIZE="1") for k in ANGLES+("ET",)]
        meta = dict(fields=cols,BYTEORDER="Msb",RECORDS="3")
        a = np.asarray([(1.,0.,0.,0.,t) for t in (123.,124.,126.)],dtype=">f8")
        self.assertEqual(_decode(CK,meta,a.tobytes())["max_dt_s"],2)
        with self.assertRaisesRegex(ValueError,"长度"):
            _decode(CK,meta,a.tobytes()[:-8])
        with self.assertRaisesRegex(ValueError,"多项式"):
            _decode(CK,dict(meta,fields=cols[:3]),a[:,:3].tobytes())
        with self.assertRaisesRegex(ValueError,"递增"):
            _decode(CK,meta,a[::-1].tobytes())
        with self.assertRaisesRegex(ValueError,"四元数"):
            _angle_residual(np.array([0.,1.]),np.zeros((2,4)))

    def test_unknown_is_not_unchanged_and_invalid_points_cannot_appear_exact(self):
        first,second=sample(),sample()
        outcome=compare(first,second)
        self.assertIsNone(outcome["shape_changed"])
        self.assertIsNone(outcome["model_changed"])
        first["trace"]["shape"]=second["trace"]["shape"]="Ellipsoid"
        first["camera_model_packages"]=["one"]
        second["camera_model_packages"]=["two"]
        outcome=compare(first,second)
        self.assertFalse(outcome["shape_changed"])
        self.assertTrue(outcome["model_changed"])
        for value in (float("nan"),95,None,"unknown"):
            second["isis"]["points"][0]["latitude"]=value
            self.assertIsNone(compare(first,second))
        second["isis"]["points"][0]=first["isis"]["points"][1]
        self.assertIsNone(compare(first,second))

    def test_correctly_pairs_matching_points_near_pole_and_seam(self):
        original=sample()
        other=copy.deepcopy(original)
        self.assertEqual(compare(original,other)["rms_m"],0)
        other["label_fields"]["product_id"]="M181058717LC"
        other["isis"]["points"].reverse()
        other["isis"]["points"][0]["error"]="无交点"
        other["isis"]["points"][1]["longitude"]=-179.99
        other["trace"]["tables"][CK]["id"]="new"
        result=compare(original,other)
        self.assertEqual(result["changed"], {CK:True, SPK:False})
        self.assertEqual(result["common"],1)
        self.assertAlmostEqual(result["max_m"],math.radians(.02)*1737400*math.cos(math.radians(89)),places=5)
        other["isis"]["points"][1]["error"]="无交点"
        self.assertIsNone(compare(original,other)["rms_m"])
        for k in ("observed_at","instrument","samples","product_id","stop_time"):
            candidate=copy.deepcopy(original)
            candidate["label_fields"][k]="bad"
            self.assertIsNone(compare(original,candidate))
        other["trace"]["grid_id"]="crop"
        self.assertIsNone(compare(original,other))
