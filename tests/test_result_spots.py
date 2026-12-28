"""Compare shots, not the means of cells that can contain multiple returns."""
import csv
import math
from copy import deepcopy
from pathlib import Path
import shutil
import subprocess
import tempfile
from types import SimpleNamespace
import unittest

from planetary_workbench.result_view import ResultView, spot_limit

try:
    import numpy as np
    from planetary_workbench import result_spots as rs
except ImportError:
    np=None


@unittest.skipUnless(shutil.which("node"),"需要 Node 检查同点对照显示与导出")
class SpotPresentation(unittest.TestCase):
    def test_group_label_and_summary_csv(self):
        subprocess.run(["node",str(Path(__file__).with_name("result_spots.cjs"))],check=True,timeout=10)


class GroupContracts(unittest.TestCase):
    def test_comparison_only_requires_both_frozen_groups_and_no_use_conflict(self):
        a=dict(algorithm={"height_residuals.py":"v2"},options=dict(diameter_m=0,purpose="tune"),
               laser=dict(collection="test",reviewed="frozen",source="lola",sha256="file",kind="csv",
                          orbit_version="v1",n=6,orbits=2,purpose="tune",frame="MOON_ME",comparison_only=True))
        self.assertIsNone(spot_limit(a,a,"product"))
        legacy=deepcopy(a)
        del legacy["laser"]["comparison_only"]
        self.assertIsNone(spot_limit(legacy,legacy,"product"))
        for x in (False,1,"true",None):
            b=deepcopy(a)
            b["laser"]["comparison_only"]=x
            self.assertTrue(spot_limit(a,b,"product"))
            self.assertTrue(spot_limit(b,a,"product"))
            if x is not False:
                self.assertTrue(spot_limit(b,b,"product"))
        self.assertTrue(spot_limit(a,legacy,"product"))
        b=deepcopy(a)
        b["laser"]["kind"]="rdr"
        self.assertTrue(spot_limit(a,b,"product"))
        for source,key,x in (("options","purpose","check"),("laser","purpose","check"),("options","external",True)):
            b=deepcopy(a)
            b[source][key]=x
            self.assertTrue(spot_limit(b,b,"product"))

    def test_external_version_and_instrument_must_match(self):
        a=dict(algorithm={"height_residuals.py":"v2","height_external.py":"h1"},
               options=dict(diameter_m=0,alert_m=10,external=True),
               laser=dict(kind="external",collection="test",reviewed="frozen",source="survey",sha256="file",
                          orbit_version="v1",n=20,orbits=5,purpose="check",frame="MOON_ME_DE421"))
        self.assertIsNone(spot_limit(a,a,"product"))
        flagged=deepcopy(a)
        flagged["laser"]["comparison_only"]=True
        self.assertTrue(spot_limit(flagged,flagged,"product"))
        for field,key,value in [("laser","kind","csv"),("options","external",False),
                                ("options","diameter_m",4),("algorithm","height_external.py","h2")]:
            b=deepcopy(a)
            b[field][key]=value
            self.assertTrue(spot_limit(a,b,"product"))
            self.assertTrue(spot_limit(b,a,"product"))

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

    def test_paired_request_preserves_the_frozen_use_but_not_fitting_rights(self):
        for i in (0,1):
            self.write(i,[1+i]*6)
        raw=[p.read_bytes() for p in self.paths]
        layer=dict(type="residual",kind="height_check",role="product",step="residuals",unit="m")
        grid=dict(proj="same",radius_m=1737400,width=2,height=2,resolution_m=1,mask={},extent=[0,0,2,2])
        def book(i):
            proof=dict(collection="set",reviewed="frozen",source="lola",sha256="file",kind="csv",
                       orbit_version="v1",n=6,orbits=2,purpose="tune",frame="MOON_ME",comparison_only=True)
            snap=dict(laser=proof,options=dict(purpose="tune",diameter_m=0),algorithm={"height_residuals.py":"v"})
            record=dict(result=dict(validation=dict(status="tuning",purpose="tune")))
            return SimpleNamespace(snap=snap,steps={"residuals":record},file=lambda *_:None,verify=lambda:None,
                entry=lambda *_,**kw:dict(layer=layer,grid=grid),spot_table=lambda _:self.task["tables"][i])
        a,b=book(0),book(1)
        frozen=deepcopy([a.snap,b.snap])
        view=ResultView.__new__(ResultView)
        view.books=SimpleNamespace(get=lambda tid,rid,version:a if rid=="a" else b)
        view.prefix=lambda:"unused"
        def run(_,req,seconds):
            if "spot_warning" in req:
                self.assertFalse(req["numeric"])
                self.assertNotIn("spots",req)
                return {"spot_warning":req["spot_warning"]}
            return {"spots":rs.compare(req["spots"])}
        view.analysis=SimpleNamespace(run=run)
        def request():
            spec=dict(version="old",layer="residuals/product")
            return view.request("task","a","compare",dict(spec,peer=dict(spec,run="b")))
        result=request()["spots"]
        self.assertIs(result.get("comparison_only"),True)
        self.assertEqual(result["purpose"],"tune")
        self.assertEqual(result["layers"][0]["common"],6)
        self.assertEqual(frozen,[a.snap,b.snap])
        self.assertEqual(raw,[p.read_bytes() for p in self.paths])
        report=b.steps["residuals"]["result"]["validation"]
        self.assertEqual(result["sampling_source"],"snapshot")
        report["quadrature"]=36
        self.assertIn("spot_warning",request())
        report["diameter_m"]=0
        self.assertIn("spot_warning",request())
        report["quadrature"]=1
        self.assertEqual(request()["spots"]["sampling_source"],"snapshot")
        for item in (a,b):
            item.snap["options"]["diameter_m"]=5.
        for bad in (0, None, True, "5", float("nan"), 201):
            report["diameter_m"]=bad
            self.assertIn("直径",request()["spot_warning"])
        report["diameter_m"]=5
        self.assertIn("spot_warning",request())
        report["quadrature"]=36
        self.assertEqual(request()["spots"]["sampling_source"],"snapshot")
        a.steps["residuals"]["result"]["validation"]["diameter_m"]=5.
        self.assertEqual(request()["spots"]["sampling_source"],"matched")
        del report["quadrature"]
        for item in (a,b):
            item.snap["options"]["diameter_m"]=0
            del item.steps["residuals"]["result"]["validation"]["diameter_m"]
        for status in ("reused",None):
            report["status"]=status
            self.assertIn("spot_warning",request())
        report["status"]="tuning"
        del b.snap["laser"]["comparison_only"]
        self.assertIn("spot_warning",request())
        del a.snap["laser"]["comparison_only"]
        legacy=request()["spots"]
        self.assertFalse(legacy.get("comparison_only"))
        self.assertEqual(result["layers"],legacy["layers"])

    def test_readonly_worker_checks_source_against_csv_and_purpose(self):
        for i in (0,1):
            self.write(i,[i]*6)
        for changes in [dict(external=True),dict(comparison_only=1),dict(comparison_only=True,purpose="check"),
                        dict(comparison_only="false"),dict(purpose=None)]:
            with self.subTest(changes=changes),self.assertRaises(ValueError):
                rs.compare(dict(self.task,**changes))
        self.assertEqual(rs.compare(dict(self.task,purpose="check"))["purpose"],"check")
        for p in self.paths:
            text=p.read_text(encoding="utf-8-sig").replace("id,orbit,product,","id,group_index,group,")
            p.write_text(text.replace("_dem_minus_lola_m","_dem_minus_external_m"),encoding="utf-8-sig")
        legacy=rs.compare(dict(self.task,purpose="check"))
        self.assertTrue(legacy["external"])
        self.assertFalse(legacy["comparison_only"])
        with self.assertRaisesRegex(ValueError,"用途"):
            rs.compare(dict(self.task,comparison_only=True))

    def test_equal_orbits_not_weighted_by_density(self):
        self.write(0,[2,2,2,None,None,6])
        self.write(1,[1,1,1,None,None,-8])
        item=rs.compare(self.task)["layers"][0]
        self.assertAlmostEqual(item["orbit_rmse_a"],20**.5)
        self.assertAlmostEqual(item["a"]["rmse"],12**.5)
        self.assertEqual((item["orbit_better"],item["orbit_worse"]),(1,1))
        self.assertEqual((item["better"],item["worse"]),(3,1))
        self.assertEqual(item["orbit_rows"],[
            dict(orbit=100,common=3,bias_a=2.,bias_b=1.,rmse_a=2.,rmse_b=1.),
            dict(orbit=101,common=1,bias_a=6.,bias_b=-8.,rmse_a=6.,rmse_b=8.)])
        self.assertNotIn("orbit_rows",rs.compare(self.task,brief=True)["layers"][0])

    def test_orbit_detail_requires_common_values_and_never_truncates(self):
        self.write(0,[None,0,3,None,-2,1])
        self.write(1,[3,5,None,None,4,-2])
        product,stereo=rs.compare(self.task)["layers"]
        self.assertEqual([r["orbit"] for r in product["orbit_rows"]],[101,100])
        main,other=product["orbit_rows"]
        self.assertEqual((main["common"],main["bias_a"],main["bias_b"]),(2,-.5,1.))
        self.assertAlmostEqual(main["rmse_a"],math.sqrt(2.5))
        self.assertAlmostEqual(main["rmse_b"],math.sqrt(10.))
        self.assertEqual((other["common"],other["bias_a"],other["rmse_b"]),(1,0.,5.))
        self.assertNotIn("orbit_rows",stereo)
        self.write(1,[None,None,None,None,-2,0])
        self.assertNotIn("orbit_rows",rs.compare(self.task)["layers"][0])
        for n in (64,65):
            for k in (0,1):
                self.write(k,list(range(n)),bad=lambda i,row:row.__setitem__(1,i+1))
            row=rs.compare(dict(self.task,n=n,orbits=n))["layers"][0]
            self.assertEqual(row["orbits"],n)
            self.assertEqual(len(row.get("orbit_rows",[])),64 if n==64 else 0)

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

