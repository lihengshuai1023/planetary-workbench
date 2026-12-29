"""Tiny isolated cross-run checks. No external imagery, matching, or camera programs."""
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from planetary_workbench import (production_derived as derived, production_scope,
                                  pair_survey, terrain_fusion, terrain_groups as tg)
from planetary_workbench.domain import ValidationError,validate_region
from planetary_workbench.production_grid import make_grid
from test_production_scope import selection
from test_production_rasters import REGION,PREFIX,run_gdal,AVAILABLE


def options():
    return dict(mode="terrain_fusion",parent_id="a"*32,pair_ids=["0"*16],
                additional_runs=[dict(id="b"*32,hash="c"*64,pair_ids=["1"*16])])


def cameras(root,tid,binding,ids,**kw):
    return dict(binding=binding,network_sha256="abc",surface=dict(kind="sphere"),
                updated=[dict(image_id=k,path=k) for k in ids])


def part(rid,keys,grid,sol="x"):
    return dict(upstream=dict(id=rid*32),camera_solution=cameras(None,None,dict(id=sol),keys),
                groups=[dict(id="pair",sensor="nac",number=1,observations=list(keys),indices=[0,1],
                             files=dict(dem="step/product"))],
                images=[dict(id=k,product_id=k,observation=k.upper(),sensor="nac",
                             instrument="NACL" if k.isupper() else "NACR") for k in keys],grids=dict(output=grid),
                estimate=2000000,cell_pixels=8,algorithm={},warnings=[])


class GroupInputs(unittest.TestCase):
    def test_pair_counts_use_the_frozen_stack_length(self):
        import numpy as np
        from planetary_workbench import terrain_model
        try:
            from planetary_workbench.production_raster import support_gap
        except ImportError:
            self.skipTest("GDAL")
        def cell(value):
            return SimpleNamespace(RasterXSize=1,RasterYSize=1,ReadAsArray=lambda *args:np.array([[value]]))
        for n in (240,241,256,257):
            o=options()
            ids=[f"{i:016x}" for i in range(n)]
            o["pair_ids"]=ids[:128]
            o["additional_runs"][0]["pair_ids"]=ids[128:256]
            if n>256:
                o["additional_runs"].append(dict(id="d"*32,hash="e"*64,pair_ids=ids[256:]))
                with self.assertRaisesRegex(ValidationError,"256"):
                    tg.validate(o)
                continue
            tg.validate(o)
            edges=[(i//16,16+i%16) for i in range(n)]
            count=terrain_model.support_counts(np.ones((n,1,1),bool),edges,{})[0,0,0]
            req=dict(groups=ids,grid=dict(resolution_m=2),support_goal=dict(basis="pairs",repeat=2))
            self.assertEqual(support_gap(req,cell(1),cell(count))["missing_pixels"],0)
            for bad in (n+1,-1,1.5,float("nan")):
                with self.assertRaisesRegex(ValueError,"支撑次数"):
                    support_gap(req,cell(1),cell(bad))
        obs=dict(req,sources=["a"],support_goal=dict(basis="observations",repeat=2))
        with self.assertRaisesRegex(ValueError,"支撑次数"):
            support_gap(obs,cell(1),cell(2))

    def test_preflight_checks_split_identity_without_reading_check_points(self):
        self.assertIsNone(tg.check_splits({}))
        split=dict(collection="a"*32,reviewed="b"*64,source="c"*64,sha256="d"*64)
        parts=[dict(binding=dict(id=i),laser_split=split) for i in ("x","y")]
        self.assertTrue(tg.check_splits(parts[0])["compatible"])
        self.assertTrue(tg.check_splits({},dict(split,purpose="tune"))["compatible"])
        self.assertFalse(tg.check_splits(parts[0],dict(split,source="other"))["compatible"])
        self.assertTrue(tg.check_splits(dict(components=parts))["compatible"])
        for k in split:
            parts[1]["laser_split"]={**split,k:"other"}
            preflight=tg.check_splits(dict(components=parts))
            self.assertFalse(preflight["compatible"])
            self.assertIsNone(preflight["collection"])
            self.assertIn("外部检核点",preflight["message"])

    def test_only_registered_run_keys(self):
        o=options()
        self.assertEqual(derived.options(o)["additional_runs"],o["additional_runs"])
        r=o["additional_runs"][0]
        for items in ([],[r,r],[dict(r,path="/tmp")],[dict(r,pair_ids=[])],
                      [dict(r,id=o["parent_id"])],[dict(r,hash=None)]):
            with self.subTest(items=items),self.assertRaises(ValidationError):
                derived.options(dict(o,additional_runs=items))

    def test_identity_and_shared_cameras(self):
        g=dict(width=8,height=8,extent=[0,0,80,80],radius_m=1737400,proj="moon",resolution_m=10)
        branch=(Path("test"),dict(hash="c"*64),dict(region="r"),{})
        def combine(keys="BC",sol="x",duplicate=False):
            parts=[part("a","AB",g),part("b",keys,g,sol)]
            if duplicate:
                parts[1]["images"][0]["instrument"]="NACL"
            for p in parts:
                p["groups"][0]["observations"]=[im["observation"] for im in p["images"]]
            with patch.object(terrain_fusion,"prepare",side_effect=parts),patch.object(derived,"parent",return_value=branch),\
                    patch("planetary_workbench.joint_adjustment.frozen",side_effect=cameras):
                return tg.prepare(SimpleNamespace(store=SimpleNamespace(data_dir=None)),dict(region="r",id="t"),
                                  {},derived.options(options()),*branch)
        data=combine()
        self.assertEqual(len(data["images"]),3)
        self.assertEqual(data["groups"][1]["indices"],[1,2])
        self.assertTrue(data["groups"][1]["files"]["dem"].startswith("b"*32+"/"))
        self.assertNotEqual(data["groups"][0]["id"],data["groups"][1]["id"])
        self.assertEqual(len(data["additional_parents"]),1)
        self.assertEqual(data["estimate"],2000000+8*8*36)
        self.assertEqual(len(combine("ab")["images"]),4)
        with self.assertRaisesRegex(ValidationError,"同一相机曝光"):
            combine("aC","y",duplicate=True)
        with self.assertRaisesRegex(ValidationError,"重复"):
            combine("BA")
        with self.assertRaisesRegex(ValidationError,"共用影像"):
            combine("BD","y")
        data=combine("CD","y")
        self.assertEqual(len(data["camera_solution"]["components"]),2)
        branch[1]["hash"]="d"*64
        with self.assertRaisesRegex(ValidationError,"已变更"):
            combine()
        with self.assertRaisesRegex(ValidationError,"格网错位"):
            tg.offset(g,dict(g,extent=[.5,0,80.5,80]))

    def test_verify_every_parent(self):
        snap=dict(upstream={"id":"a"},additional_parents=[dict(id="b")],options=dict(mode="terrain_fusion"))
        with patch.object(derived,"_verify_link",side_effect=[None,ValidationError("changed")]) as check:
            with self.assertRaisesRegex(ValidationError,"changed"):
                derived.verify_parent(Path("run"),snap,full=True)
            self.assertEqual([c.args[2]["id"] for c in check.call_args_list],["a","b"])

    def test_prepare_two_sensors_preserves_same_named_files_and_checks_both_heights(self):
        task=dict(region="r",id="t")
        data=SimpleNamespace(store=SimpleNamespace(data_dir=None))
        grid=dict(width=8,height=8,extent=[0,0,80,80],radius_m=1737400,proj="moon",resolution_m=10)
        def source(index,keys,sensor):
            rid="ab"[index]*32
            snap=part("ab"[index],keys,grid)
            for im in snap["images"]:
                im.update(sensor=sensor,size=100,level="calibrated",attached_camera=True,original={})
                if sensor=="shadowcam":
                    im.update(instrument="SHADOWCAM")
            pair=dict(snap["groups"][0],id=str(index)*16,sensor=sensor)
            steps=[dict(id="s",kind="stereo"),dict(id="d",kind="dem",dependencies=["s"],pair=pair)]
            snap.update(steps=steps,task_id="t",options=dict(mode="dem",pairs=[pair]),region="r")
            stereo=dict(id="s",kind="stereo",result=dict(cloud=dict(area_pixels=64)),files=[])
            dem=dict(id="d",kind="dem",parents={"s":derived.fingerprint(stereo)},
                     result=dict(height_reference="sphere_1737400",unit="m"))
            return Path(rid),dict(id=rid,hash="c"*64,revision=1,completed=[stereo,dem]),snap,{}
        first=source(0,"AB","nac")
        second=source(1,"CD","shadowcam")
        opts=derived.options(dict(options(),weighting="local"))
        def file(path,step,role):
            return dict(id=step["id"]+"/"+role,path=str(path/role))
        with (patch.object(derived,"parent",return_value=second),patch.object(derived,"registered",side_effect=file),
              patch.object(derived,"check_source"),patch("planetary_workbench.height_native.describe",return_value={}),
              patch("planetary_workbench.joint_adjustment.frozen",side_effect=cameras)):
            result=terrain_fusion.prepare(data,task,{},opts,*first)
            self.assertEqual([g["files"]["dem"] for g in result["groups"]],["d/product","b"*32+"/d/product"])
            self.assertIn("terrain_weighting.py",result["algorithm"])
            self.assertEqual(len(terrain_fusion.steps(result)),3)
            self.assertEqual(result["groups"][1]["indices"],[2,3])
            details=tg.overview(second[2],dict(second[1],created_at="now",status="partial"),details=True)
            self.assertEqual(details["pairs"][0]["reports"],result["additional_parents"][0]["reports"])
            self.assertEqual(details["binding"],second[2]["camera_solution"]["binding"])
            tune=derived.options(dict(opts,weight_base="e"*32,tune_run="f"*32,weighting="tune",
                                      point_fusion=True,align="xyz"))
            laser=dict(collection="q",reviewed="r",source="s",sha256="h")
            weight=dict(source=dict(files=[dict(size=17)]),prior=.25,tune=dict(
                prior=.25,orbits=3,points=12,fallback=False,laser=laser))
            with patch("planetary_workbench.terrain_prior.freeze",return_value=weight) as freeze:
                trial=terrain_fusion.prepare(data,task,{},tune,*first)
                freeze.assert_called_once_with(None,"t",tune,trial)
            self.assertEqual(trial["estimate"],result["estimate"]+terrain_fusion.point_bytes(grid,[64,64])+17)
            self.assertEqual(trial["weight_source"],weight)
            self.assertEqual(trial["laser_preflight"]["reviewed"],"r")
            self.assertIn("0.2500","".join(trial["warnings"]))
            second[1]["completed"][1]["result"]["raster"]=dict(valid_pixels=0)
            retried=tg.overview(second[2],dict(second[1],created_at="now",status="succeeded"),details=True)
            self.assertEqual(retried["hash"],details["hash"])
            self.assertNotEqual(retried["pairs"][0]["reports"],details["pairs"][0]["reports"])
            with self.assertRaisesRegex(ValidationError,"没有有效像元"):
                terrain_fusion.prepare(data,task,{},opts,*first)
            second[1]["completed"][1]["result"]["raster"]=dict(valid_pixels=2,coverage_percent=0)
            second[1]["completed"][1]["result"]["unit"]="km"
            with self.assertRaisesRegex(ValidationError,"高程基准"):
                terrain_fusion.prepare(data,task,{},opts,*first)

    @unittest.skipUnless(AVAILABLE,"需要区域库")
    def test_partition_camera_comparison(self):
        from planetary_workbench.pair_geometry import Cells
        from planetary_workbench.selection_scope import restrict
        from planetary_workbench.coverage_grid import Grid
        r=validate_region(REGION)
        scope=production_scope.validate(selection(r,["R1C1"]))
        base=Grid(r)
        sub,_,_=restrict(base,scope)
        self.assertLess(sub.n,base.n)
        cells=Cells(sub,8)
        self.assertEqual(cells.weight.sum(),sub.n)
        self.assertEqual(cells.mask(cells.weight>0),sub.inside)
        doc=dict(options=dict(partition_scope=scope),groups=[dict(scenes=["A","B"])])
        self.assertIsNone(pair_survey.comparison(None,None,{},doc))

    @unittest.skipUnless(PREFIX and AVAILABLE,"需要 GDAL 环境")
    def test_two_disjoint_clipped_grids(self):
        region=validate_region(REGION)
        grids=[make_grid(region,20,partition_scope=selection(region,[key])) for key in ("R1C1","R1C2")]
        union=tg.union_grid(region,grids)
        req=dict(grid=union,options=terrain_fusion.DEFAULTS,run_id="test",reference=None,
                 sources=[dict(native_grid=g,offset=tg.offset(union,g)) for g in grids],
                 science=str(Path(tg.__file__).resolve().parent))
        with tempfile.TemporaryDirectory() as root:
            self.assertIn("passed",run_gdal(Path(root),PREFIX,JOIN,json.dumps(req)))


JOIN=r"""
import json,sys,os
from pathlib import Path
import numpy as np
from osgeo import gdal
gdal.UseExceptions()
req=json.loads(sys.argv[1])
sys.path.insert(0,req.pop("science"))
import terrain_raster as tr,terrain_merge as tm
root=Path.cwd()
groups=req["groups"]=[]
req["group_scopes"]=[]
for i,src in enumerate(req.pop("sources")):
    child=root/str(i)
    child.mkdir()
    os.chdir(child)
    grid=src["native_grid"]
    req["group_scopes"].append(dict(grid=grid,offset=src["offset"],run="group"+str(i)))
    shape=(grid["height"],grid["width"])
    files={}
    for role,value in (("direct_count",0),("dem",10+i),("error",.03)):
        name=role+".tif"
        out=tr.layer(name,grid,role,"test",unit="m" if role=="dem" else None)
        tr.write(out,0,0,np.full(shape,value),np.ones(shape,bool))
        out=None
        files[role]=name
    tr.geometry=lambda r,d:(np.ones((2,*shape)),{})
    tr.points_by_tile=lambda r:False
    g=dict(id=str(i),camera_id="cam",source_run="group"+str(i),source_number=1,source_pair="AB",
           number=1+i,sensor="nac",observations=["a","b"])
    row=tr.review(dict(req,**src,files=files,cell_pixels=1,group=g))
    groups.append(dict(g,files={role:str(child/f) for f,role in row["files"] if role!="preview"},
                       pixels=row["raster"]["valid_pixels"]))
    os.chdir(root)
result=tm.merge(req)
f=result["fusion"]
assert f["stereo"]["valid_pixels"]==sum(g["pixels"] for g in groups)==f["stereo"]["area_pixels"], f
assert f["histogram"]["pairs"][1]==f["stereo"]["area_pixels"]
for g in groups:
    q=f["group_support"][g["source_run"]]
    assert q["area_pixels"]==g["pixels"]==q["pairs"][1]==q["disjoint"][1], q
assert [g["source_run"] for g in f["pairs"]]==["group0","group1"]
ds=gdal.Open("final-DEM.tif")
arr=ds.ReadAsArray()
assert set(arr[arr!=ds.GetRasterBand(1).GetNoDataValue()])=={10,11}
groups[1]["camera_id"]="different"
try:
    tm.check_group_alignment(groups,f["registration"])
except ValueError as e:
    assert "配准" in str(e)
else:
    raise AssertionError("different camera solutions without common evidence")
print("passed")
"""
