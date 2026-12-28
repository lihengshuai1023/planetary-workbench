"""Control isolation, blocked bilinear support and whole-orbit comparison."""
import csv
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from planetary_workbench import height_check as check, production_derived as derived, joint_adjustment
from planetary_workbench.domain import ValidationError
from planetary_workbench.production_grid import make_grid, polar_projection
from test_production_rasters import run_gdal, PREFIX
from test_meridian_regions import AVAILABLE
import test_laser


def opts():
    return dict(mode="height_check",parent_id="a"*32,step_id="dem",collection="b"*32,reviewed="2"*64)


class Choice(unittest.TestCase):
    def test_incompatible_plan_stops_before_resolving_withheld_points(self):
        from types import SimpleNamespace as NS
        record=dict(id="dem",kind="dem",result=dict(unit="m",height_reference="sphere_1737400"))
        source=dict(grids=dict(output=dict(resolution_m=8)),laser_preflight=dict(
                    compatible=False,collection=None,reviewed=None,message="分组冲突"))
        args=(NS(store=NS(data_dir=Path())),dict(id="t",region={}),{})
        with patch.object(check,"_proof",side_effect=AssertionError("不应读取检查点")) as proof:
            for compatible in (False,True):
                source["laser_preflight"]["compatible"]=compatible
                with self.assertRaisesRegex(ValidationError,"分组冲突"):
                    check.prepare(*args,derived.options(opts()),Path(),dict(completed=[record]),source,{})
            proof.assert_not_called()

    def test_tuning_is_default(self):
        self.assertEqual(derived.options(opts())["purpose"],"tune")
        for change in [dict(confirm_final=True),dict(purpose="check"),dict(purpose="control"),
                       dict(path="x"),dict(step_id="stereo"),dict(reviewed=""),
                       dict(diameter_m=float("nan")),dict(steep_deg=0),dict(alert_m=True)]:
            with self.subTest(change=change),self.assertRaises(ValidationError):
                derived.options(opts()|change)
        self.assertTrue(derived.options(opts()|dict(purpose="check",confirm_final=True))["confirm_final"])


@unittest.skipUnless(AVAILABLE,"需要空间组件")
class Isolation(unittest.TestCase):
    setUp=test_laser.Frozen.setUp
    run_op=test_laser.Frozen.run_op

    def test_control_and_tune_never_reach_final_check(self):
        plan=self.run_op("estimate",self.config)
        meta=self.run_op("acquire",dict(reviewed=plan["reviewed"]))
        body=dict(collection=meta["id"],options=dict(seed=99))
        split=self.run_op("partition",body)
        self.run_op("freeze",dict(body,reviewed=split["reviewed"]))
        settings=derived.options(dict(opts(),collection=meta["id"],reviewed=split["reviewed"],
                                      purpose="check",confirm_final=True))
        grid=make_grid(self.t["region"],20)
        args=(self.root/"state",self.tid,settings,self.t["region"])
        path,frozen,stamp=check._proof(*args,grid)
        self.assertGreater(stamp["n"],0)
        out=self.root/"extracted.csv"
        check.export_points(path,frozen,"check",stamp["n"],out,lambda:None)
        with out.open(newline="") as f:
            rows=list(csv.DictReader(f))
        wanted={r[0] for r in frozen["groups"] if r[1]=="check"}
        self.assertEqual(len(rows),stamp["n"])
        self.assertEqual({int(r["orbit"]) for r in rows},wanted)
        self.assertNotIn("missing",{r["id"] for r in rows})
        self.assertEqual(self.l.history(self.tid)["collections"][0]["core_by_role"]["check"],len(rows))
        for key,val in [("radius_m",1737.4),("proj","moon")]:
            with self.assertRaises(ValidationError):
                check._proof(*args,grid|{key:val})
        state=dict(solution_sha256="h",version="v",network_sha256="n")
        model=dict(laser=stamp.copy())
        cam=dict(binding=dict(state,run_id="r",id="id"),network_sha256="n",surface=dict(kind="radius_cube"))
        with (patch.object(joint_adjustment,"_run"),patch.object(joint_adjustment,"_work"),
              patch.object(joint_adjustment,"_read",return_value=(state,model))):
            source=dict(task_id=self.tid,camera_solution=cam,options={})
            self.assertTrue(any("形状面" in r for r in check._lineage(self.root,source,stamp)))
            model["laser"]["collection"]="x"*32
            with self.assertRaisesRegex(ValidationError,"避免控制轨道"):
                check._lineage(self.root,source,stamp)


FIXTURE=r"""
import json,sys,csv
from pathlib import Path
import numpy as np
from osgeo import gdal
req=json.loads(sys.argv[1])
sys.path.insert(0,req["code"])
import height_residuals as h
gdal.UseExceptions()
grid=req["grid"]
y,x=np.indices((grid["height"],grid["width"]))
z=-.25*x+.5*y+12.
whole=np.ones(z.shape,bool)
whole[8,3]=False
pure=whole.copy()
pure[3,8]=False
for role in ("product","stereo","fill"):
    ds=h.tr.layer(role+".tif",grid,role,"test",gdal.GDT_UInt32 if role=="fill" else gdal.GDT_Float32)
    h.tr.write(ds,0,0,(~pure).astype("u4") if role=="fill" else z,whole if role=="product" else
               pure if role=="stereo" else np.ones(z.shape,bool))
    ds=None
req["files"]={k:k+".tif" for k in ("product","fill","stereo")}
req["layers"]=[dict(role=k) for k in ("product","stereo")]
# Known 3-m bias incl. exact centre beside a void, shared cell, two sides
# of an internal tile edge, true void and invalid positive bilinear weight.
pts=[(2,8),(8,3),(383.25,5),(384.125,6.125),(384.25,6.25),(3,8),(2.25,8),(-.1,5)]
with open("spots.csv","w",newline="") as f:
    w=csv.writer(f)
    w.writerow(["id","x","y","height","cell","lat","orbit","solar","slope"])
    for i,(c,r) in enumerate(pts):
        w.writerow([i,(c+.5)*10,200-(r+.5)*10, -.25*c+.5*r+9.,i, -89,1+i%2,92 if i%2 else 80,25])
req["laser"]=dict(n=len(pts),orbits=2,area=list(range(12)))
result=h.evaluate(req)
r=result["validation"]
a,b=r["layers"]
assert a["stats"]["n"]==5 and b["stats"]["n"]==4
assert a["stats"]["orbits"]==2 and r["n_common"]==4
for k in ("rmse","bias","mae","median","p90","p95","minimum","maximum"):
    assert abs(a["stats"][k]-3)<1.e-8
assert a["stats"]["nmad"]==0 and a["stats"]["exceeded"]==5
assert a["reasons"]==dict(valid=5,outside=0,edge=1,missing_cell=1,missing_neighbour=1),a
assert b["gained"]==1 and b["lost"]==0
assert r["groups"]["interpolation"]["stats"]["n"]==1
assert r["groups"]["steep"]["stats"]["n"]==5
assert r["groups"]["steep"]["valid"]==5 and r["groups"]["steep"]["count"]==len(pts)
assert r["groups"]["gentle"]["valid"]==0
assert r["absolute"]=="not_evaluated" and r["status"]=="correlated"
assert result["raster"]["valid_pixels"]==4
assert gdal.Open("valid-spots.tif").ReadAsArray()[6,384]==2
assert gdal.Open("above-limit.tif").ReadAsArray()[6,384]==2
assert gdal.Open("mean-height-residual.tif").ReadAsArray()[6,384]==3.
req["options"]["diameter_m"]=5.
result=h.evaluate(req)
v=result["validation"]
assert v["quadrature"]==36
assert v["layers"][0]["valid"]==4
assert v["layers"][0]["reasons"]["missing_neighbour"]==2
assert abs(v["layers"][0]["stats"]["rmse"]-3.)<1e-8
assert v["groups"]["interpolation"]["stats"]["n"]==1
assert abs(h.metrics(np.array([-2.,4.]),np.array([1,2]))["rmse"]-10**.5)<1.e-10
assert h.metrics(np.array([]),[]) is None
for k in ("product","stereo"):
    ds=h.tr.layer(k+".tif",grid,"dem","test")
    h.tr.write(ds,0,0,z,np.zeros(z.shape,bool))
    ds=None
r=h.evaluate(req)["validation"]
assert r["status"]=="not_evaluated" and not r["layers"][0]["stats"]
# Polygon cuts through column 384 before its centre, just past a tile edge.
# The actual point at x=3841 is in the AOI, the corresponding centre is not.
ring=[[0,0],[3842,0],[3842,200],[0,200],[0,0]]
grid["mask"]["coordinates"]=[[ring]]
for k,observed in (("product",whole),("stereo",pure)):
    ds=h.tr.layer(k+".tif",grid,"dem","test")
    h.tr.write(ds,0,0,z,observed & (x<384))
    ds=None
pts=[(383.6,5),(383.25,5),(383,5),(3,8),(2.25,8),(-.1,5)]
with open("spots.csv","w",newline="") as f:
    w=csv.writer(f)
    w.writerow(["id","x","y","height","cell","lat","orbit","solar","slope"])
    for i,(c,r) in enumerate(pts):
        w.writerow([i,(c+.5)*10,200-(r+.5)*10, -.25*c+.5*r+9.,i,-89,1+i%2,92,25])
req["laser"]["n"]=len(pts)
req["options"]["diameter_m"]=0.
r=h.evaluate(req)["validation"]
for layer in r["layers"]:
    assert layer["reasons"]==dict(valid=1,outside=0,edge=3,missing_cell=1,missing_neighbour=1),layer
    assert layer["mask_edge"]==dict(centre=1,neighbour=1)
    assert layer["stats"]["n"]==1 and abs(layer["stats"]["bias"]-3.)<1.e-8
    assert sum(layer["reasons"].values())==len(pts)
with open("spot-residuals.csv",encoding="utf-8-sig") as f:
    rows=list(csv.DictReader(f))
    assert [r["product_status"] for r in rows]==["edge","edge","valid","missing_cell","missing_neighbour","edge"]
    assert not any(r["product_height_m"] for r in rows if r["product_status"]!="valid")
req["options"]["diameter_m"]=5.
r=h.evaluate(req)["validation"]
for layer in r["layers"]:
    assert layer["mask_edge"]==dict(centre=1,neighbour=2)
    assert layer["valid"]==0
# A positive-weight footprint meets both a real void and a clipped edge.
# Reversing the offsets must not change its reported cause.
zz=np.ones((3,3))
zz[1,0]=zz[1,2]=np.nan
inside=np.ones_like(zz,dtype=bool)
inside[:,2]=False
p=np.array([1.])
for dx,why in ((.25,h.MASK_NEIGHBOUR),(2.,2)):
    ab=[(-.25,0),(dx,0)]
    for order in (ab,ab[::-1]):
        d,s,flags=h.interpolate(zz,None,p,p,p,p,order,inside)
        assert s[0]==why and np.isnan(d[0]) and flags[0]==255
zz[1,1]=np.nan
assert h.interpolate(zz,None,p,p,p,p,ab,inside)[1][0]==3
print("ok")
"""


@unittest.skipUnless(PREFIX,"需要真实 GDAL 科研环境")
class Blocked(unittest.TestCase):
    def test_footprint_strict_support_and_bias(self):
        name,proj,wkt,_=polar_projection("south")
        ring=[[0,0],[4000,0],[4000,200],[0,200],[0,0]]
        grid=dict(width=400,height=20,wkt=wkt,proj=proj,name=name,radius_m=1737400,
                  extent=[0,0,4000,200],resolution_m=10,mask=dict(coordinates=[[ring]]))
        settings=dict(check.DEFAULTS,purpose="check",confirm_final=True,alert_m=2.)
        req=dict(grid=grid,options=settings,code=str(Path(check.__file__).parent),run_id="test",
                 validation=dict(related=["surface"],repeated=False))
        with tempfile.TemporaryDirectory() as root:
            self.assertEqual(run_gdal(Path(root),PREFIX,FIXTURE,json.dumps(req)).strip(),"ok")

