"""Compare shots, not the means of cells that can contain multiple returns."""
import csv
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest

from planetary_workbench.result_view import spot_limit

try:
    import numpy as np
    from planetary_workbench import result_spots as rs
except ImportError:
    np=None


class GroupContracts(unittest.TestCase):
    def test_require_frozen_partition_frame_orbit_roles_and_same_sampling(self):
        a=dict(algorithm={"height_residuals.py":"v2"},options=dict(diameter_m=5,alert_m=10),
               laser=dict(collection="test",reviewed="frozen",source="lola",sha256="file",
                          orbit_version="v1",n=20,orbits=5,purpose="tune",frame="MOON_ME"))
        self.assertIsNone(spot_limit(a,a,"product"))
        for field in ("collection","source","sha256","frame","orbit_version","reviewed","n","orbits","purpose"):
            b=deepcopy(a)
            b["laser"][field]="other"
            self.assertTrue(spot_limit(a,b,"product"),field)
        b=deepcopy(a)
        b["options"]["alert_m"]=12
        self.assertTrue(spot_limit(a,b,"above"))
        self.assertIsNone(spot_limit(a,b,"product"))
        b["options"]["diameter_m"]=0
        self.assertTrue(spot_limit(a,b,"product"))
        b=deepcopy(a)
        b["algorithm"].clear()
        self.assertTrue(spot_limit(a,b,"product"))


@unittest.skipUnless(np is not None,"需要 NumPy")
class Paired(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.paths=[Path(tmp.name)/k for k in ("a.csv","b.csv")]
        self.task=dict(tables=[dict(path=p) for p in self.paths],n=6,orbits=2,diameter=0,purpose="tune")

    def write(self,k,errors,source=None,bad=None):
        source=source or ["stereo"]*len(errors)
        with self.paths[k].open("w",newline="",encoding="utf-8-sig") as f:
            writer=csv.writer(f)
            writer.writerow([*rs.IDENTITY,"source","product_status","product_height_m","product_dem_minus_lola_m",
                             "stereo_status","stereo_height_m","stereo_dem_minus_lola_m"])
            for i,(z,kind) in enumerate(zip(errors,source,strict=True)):
                empty=["edge","",""]
                raw=empty if z is None else ["valid",z+22.,z]
                row=[f"id{i}",i//3+100,"product",1,3,1000+i,0,179,-89,80+i,23,22,5 if i<3 else 6,
                     "",.1,45,30,kind if z is not None else "",*raw,*(raw if kind=="stereo" else empty)]
                if bad:
                    bad(i,row)
                writer.writerow(row)

    def test_same_pixel_different_returns_no_pseudo_pairs(self):
        self.write(0,[4,-4,None,8,None,None])
        self.write(1,[2,3,9,None,None,None],["lola","stereo","stereo","stereo","stereo","stereo"])
        result=rs.compare(self.task)
        product,pure=result["layers"]
        self.assertEqual([product[k] for k in ("common","gained","lost","neither")],[2,1,1,2])
        self.assertEqual(product["orbits"],1)
        self.assertEqual(product["better"],2)
        self.assertEqual(product["a"]["rmse"],4)
        self.assertAlmostEqual(product["b"]["rmse"],6.5**.5)
        self.assertEqual(product["a"]["bias"],0)
        self.assertEqual(product["b"]["bias"],2.5)
        self.assertEqual(product["b"]["p95"],2.95)
        self.assertEqual(result["support"]["changed"]["n"],1)
        self.assertEqual(result["support"]["pure"]["n"],1)
        self.assertEqual(pure["common"],1)
        self.assertEqual(result["cells"][0]["best"]["spot"],"id0")
        self.assertEqual(result["cells"][0]["best"]["delta"],-2)
        self.assertIsNone(result["cells"][0]["worst"])
        self.assertIsNone(result["cells"][1]["rmse_a"])

    def test_equal_orbits_not_weighted_by_density(self):
        self.write(0,[2,2,2,None,None,6])
        self.write(1,[1,1,1,None,None,-8])
        item=rs.compare(self.task)["layers"][0]
        self.assertAlmostEqual(item["orbit_rmse_a"],20**.5)
        self.assertAlmostEqual(item["a"]["rmse"],12**.5)
        self.assertEqual((item["orbit_better"],item["orbit_worse"]),(1,1))
        self.assertEqual((item["better"],item["worse"]),(3,1))

    def test_mismatch_not_paired_or_silently_truncated(self):
        z=[1]*6
        self.write(0,z)
        for wrong in (0,1,7,8,9,10,11,16,19,20):
            self.write(1,z,bad=lambda i,row: row.__setitem__(wrong,"998") if i==1 else None)
            with self.assertRaises(ValueError):
                rs.compare(self.task)
        self.write(1,z[:-1])
        with self.assertRaises(ValueError):
            rs.compare(self.task)

    def test_unknown_stays_unknown(self):
        self.write(0,[None]*6)
        self.write(1,[0]*6)
        item=rs.compare(self.task)["layers"][0]
        self.assertEqual(item["common"],0)
        self.assertEqual(item["gained"],6)
        self.assertIsNone(item["a"])
        self.assertIsNone(item["b"])
        self.assertIsNone(item["orbit_rmse_b"])

    def test_large_quantiles_include_partial_last_blocks(self):
        from contextlib import ExitStack
        n=140000
        data=np.linspace(-3,20,n)
        for length in (65536,131072,n):
            with ExitStack() as stack:
                store=rs.Accumulator(stack,n)
                for x in data[:length]:
                    store.append(x,-x)
                for i,values in enumerate((data[:length],-data[:length])):
                    stats=store.metrics(i)
                    self.assertAlmostEqual(stats["median"],np.median(values))
                    self.assertAlmostEqual(stats["p95"],np.percentile(abs(values),95))
                    self.assertAlmostEqual(stats["rmse"],np.mean(values**2)**.5)
                    self.assertAlmostEqual(stats["nmad"],1.4826*np.median(np.abs(values-np.median(values))))

