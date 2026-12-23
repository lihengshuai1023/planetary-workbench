"""Synthetic, independently prescribed offsets. These are not lunar truth."""
import math
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from planetary_workbench import planar_check as xy
from planetary_workbench.domain import ValidationError
from test_production_rasters import PREFIX,AVAILABLE,prepare,run_gdal,wait_for

HEADER="id,lon_deg,lat_deg,sigma_xy_m,column,row,light\n"
ROW="E01,0.005,0.005,0.5,1,1,shadow\n"


class RecordTest(unittest.TestCase):
    def test_parse_incomplete_location_and_aliases(self):
        rows=xy.records("\ufeff"+HEADER+ROW+"E02,-0.004,0,.2,,,",False)
        self.assertIsNone(rows[1]["column"])
        self.assertEqual(rows[0]["light"],"shadow")
        for data in [HEADER+"E02,-0.004,0,.2,1,,",HEADER+"=bad,0,0,.3,1,2,",
                     HEADER+"a,0,-90,1,,,\nb,99,-90,1,,,", HEADER+"x,180,0,.2,,,\ny,-180,0,.2,,,",
                     HEADER+"a,0,0,1,2,3,\nb,0,1,1,2,3,",HEADER+ROW+"e01,-.01,0,.3,,,",
                     HEADER+ROW+"extra,invalid,1",HEADER+ROW.replace(".005","nan",1)]:
            with self.subTest(data=data),self.assertRaises(ValidationError):
                xy.records(data,False)
        self.assertEqual(xy.records("id,ref_column,ref_row,column,row\nA,0,0,1.5,5",True)[0]["column"],1.5)

    def test_pairs_use_exact_same_points_pole_and_robust_stats(self):
        a=dict(id="e1",status="ok",lon_deg=7,lat_deg=90,sigma_xy_m=.2,east_m=None,north_m=None,radial_m=5)
        left=dict(purpose="tune",frame=xy.survey.FRAME,source="a",rows=[a,{**a,"id":"b"},{**a,"id":"c"}])
        right={**left,"rows":[{**a,"radial_m":2},{**a,"id":"b","sigma_xy_m":3},{**a,"id":"d"}]}
        pair=xy.compare(left,right)
        self.assertEqual((pair["count"],pair["mismatch"]),(1,1))
        self.assertEqual(pair["current"]["radial"]["rmse"],2)
        self.assertEqual(pair["previous"]["east"]["n"],0)
        s=xy._stats([-2,-1,0,1,2])
        self.assertAlmostEqual(s["rmse"],math.sqrt(2))
        self.assertAlmostEqual(s["nmad"],1.4826)


SPHERICAL=r"""
import sys,json
import numpy as np
sys.path.insert(0,sys.argv[1])
import planar_samples as samples
def tested(grid, base, end, expected):
    # Numerically prescribed projected endpoints, independent of the inverse.
    orig=samples._measure
    try:
        samples._measure=lambda *args: [dict(status='ok',ll=end)]
        p=samples.sample(dict(entry=dict(grid=grid),measured=[],context={},reference=[base]))[0]
    finally:
        samples._measure=orig
    assert p['status']=='ok',p
    if expected is None:
        assert p['east_m'] is None and p['north_m'] is None and p['radial_m']>0,p
    else:
        assert abs(p['east_m']-expected[0])<1e-5 and abs(p['north_m']-expected[1])<1e-5, p
for sign in [1,-1]:
    g=dict(proj=f'+proj=stere +lat_0={sign*90} +lon_0=0 +k=1 +R=1737400 +units=m +no_defs',
           mask=dict(type='Polygon',coordinates=[[[-40000,-40000],[40000,-40000],[40000,40000],[-40000,40000],[-40000,-40000]]]))
    tested(g,[43,sign*90],[0,sign*89.8],None)
    tested(g,[79,sign*89.9],[79,sign*89.901],[0,sign*np.pi*1737400/180000])
g['proj']='+proj=eqc +lon_0=180 +lat_ts=0 +R=1737400 +units=m +no_defs'
tested(g,[179.99,0],[-179.99,0],[np.pi*1737400/9000,0])
print("OK")
"""


@unittest.skipUnless(PREFIX and AVAILABLE,"需安装 GDAL 科研环境与区域依赖")
class RegisteredTest(unittest.TestCase):
    def test_spherical(self):
        science=Path(__file__).resolve().parents[1]/"planetary_workbench"
        with tempfile.TemporaryDirectory() as wd:
            self.assertIn("OK",run_gdal(Path(wd),PREFIX,SPHERICAL,science))

    def setUp(self):
        wd=tempfile.TemporaryDirectory()
        self.addCleanup(wd.cleanup)
        self.service,self.tid,self.ids=prepare(Path(wd.name),PREFIX)
        self.reader=self.service.results
        self.addCleanup(self.reader.close)
        self.a=self.build("first")
        self.grid=self.a["grids"]["output"]
        self.spec=dict(layer=self.a["layers"][0]["id"],version=self.a["version"])

    def build(self,blend):
        jobs=self.service.production
        opts=dict(mode="mosaic",image_ids=self.ids,resolution_m=30,confirm_ortho=True,blend=blend)
        plan=jobs.plan(self.tid,opts)
        rid=jobs.start(self.tid,dict(options=opts,hash=plan["hash"]))["id"]
        state=wait_for(jobs,self.tid,rid,timeout=25)
        self.assertEqual(state["status"],"succeeded")
        return self.reader.request(self.tid,rid,"layers",{})

    def call(self,name,**args):
        return self.reader.request(self.tid,self.a["run"],"xy_"+name,self.spec|args)

    def test_registration_ledger_and_reuse(self):
        x0,y0,x1,y1=self.grid["extent"]
        c,r=(120-x0)/30-.5,(y1-120)/30-.5
        ref=math.degrees(120/1737400)
        q=dict(id="test",lon_deg=ref,lat_deg=ref,sigma_xy_m=.5,column=c+.1,row=r-4/30,light="light")
        rows=[q,dict(q,id="hole",lon_deg=0,lat_deg=0,column=c+1),
              dict(q,id="missing",lon_deg=-ref,column=None,row=None),dict(q,id="off",lat_deg=-ref,row=-12)]
        spec=dict(purpose="dependent",source="模拟已知差",rows=rows,limit_m=4,frame=xy.survey.FRAME)
        self.assertEqual(self.call("setup")["history"],[])
        one=self.call("run",**spec)
        p=one["rows"][0]
        for k,x in (("east_m",3),("north_m",4),("radial_m",5)):
            self.assertAlmostEqual(p[k],x,places=5)
        self.assertEqual(one["stats"]["over"],1)
        self.assertEqual([p["status"] for p in one["rows"]],["ok","ref_outside","unmeasured","off_image"])
        self.assertEqual(one["evidence"],"dependent")
        self.assertEqual(self.call("run",**spec)["id"],one["id"])
        self.assertEqual(self.call("read",id=one["id"]),one)
        for extra in [dict(confirm=True),dict(purpose="check"),dict(frame="Earth"),dict(version="wrong"),
                      dict(path="/tmp/file"),dict(source="../\n"),dict(rows=[dict(q,row=None)])]:
            with self.subTest(extra=str(extra)), self.assertRaises(ValidationError):
                self.call("run",**(spec|extra))
        with patch.object(xy,"_network",return_value=({},[])):
            check=spec|dict(purpose="check",confirm=True)
            other=self.call("run",**check)
            self.assertEqual(other["evidence"],"dependent")
            self.assertTrue(other["reasons"])
            untouched=check|dict(rows=[dict(q,id="other",lat_deg=ref*.95)])
            held=self.call("run",**untouched)
            self.assertEqual(held["evidence"],"external_samples")
            self.assertEqual(held["area_accuracy"],"not_evaluated")
            repeat=self.call("run",**(untouched|dict(limit_m=3)))
            self.assertEqual(repeat["evidence"],"dependent")
            with self.assertRaises(ValidationError):
                self.call("run",**(untouched|dict(purpose="tune",confirm=False)))
        self.assertEqual(self.call("compare",id=other["id"],previous=one["id"])["count"],1)
        self.assertEqual(len(self.call("setup")["history"]),4)

    def test_relative_reads_both_versions(self):
        b=self.build("mean")
        x0,_,_,y1=self.grid["extent"]
        c,r=(120-x0)/30-.5,(y1-120)/30-.5
        spec=dict(purpose="relative",peer=dict(run=b["run"],version=b["version"],layer=b["layers"][0]["id"]),
                  rows=[dict(id="a",column=c,row=r,ref_column=c-1,ref_row=r)])
        data=self.call("run",**spec)
        self.assertAlmostEqual(data["stats"]["east"]["mean"],30,places=5)
        self.assertEqual(data["evidence"],"relative")
        self.assertNotEqual(data["rows"][0]["image"]["value"],data["rows"][0]["ref"]["value"])
        with self.assertRaises(ValidationError):
            self.call("run",**(spec|dict(peer=dict(run=self.a["run"],**self.spec))))
        with self.assertRaises(ValidationError):
            self.reader.request(self.tid,b["run"],"xy_read",dict(id=data["id"],version=b["version"],layer=self.spec["layer"]))

