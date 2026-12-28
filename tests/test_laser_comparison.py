"""Offline single-orbit comparison, clipping and role isolation."""
from contextlib import closing
from copy import deepcopy
import csv
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from planetary_workbench import (height_check, height_solution, laser, laser_points,
    laser_split, production_derived, terrain_prior)
from planetary_workbench.auditstate import atomic_json, fingerprint
from planetary_workbench.domain import ConflictError, ValidationError
from planetary_workbench.production_grid import make_grid
from planetary_workbench.service import WorkbenchService
from test_meridian_regions import AVAILABLE
from test_production_rasters import PREFIX, run_gdal
import test_laser


COMPARE={"comparison_only":True}


@unittest.skipUnless(AVAILABLE,"需要本地空间组件")
class Comparison(unittest.TestCase):
    run_op=test_laser.Frozen.run_op

    def setUp(self):
        test_laser.Frozen.setUp(self)
        self.enterContext(patch("planetary_workbench.laser_sources.request",side_effect=AssertionError("离线测试")))
        self.state=self.root/"state"
        self.base=self.l._root(self.tid,True)
        self.grid=make_grid(self.t["region"],100)

    def data(self,rows,buffer=0,*,indexed=False):
        self.file.write_text("point_id,longitude,latitude,height_m,orbit,quality,utc,channel\n"+rows)
        opts=dict(self.config,buffer_m=buffer)
        if indexed:
            opts["nrb"]=str(self.nrb)
        plan=self.run_op("estimate",opts)
        meta=self.run_op("acquire",dict(reviewed=plan["reviewed"]))
        self.body=dict(collection=meta["id"],options=COMPARE)
        self.path=self.base/"datasets"/meta["id"]
        return meta

    def single(self):
        return self.data("a,0,0,10,,0,2009-07-18T06:12:59Z,1\n"
                         "b,0.01,0,10,,0,2009-07-18T06:12:59Z,2\n"
                         "bad,0.02,0,200,,1,2009-07-18T06:12:59Z,3\n"
                         "pending,0,0.03,100,,0,,\n",indexed=True)

    def freeze(self):
        preview=self.run_op("partition",self.body)
        return self.run_op("freeze",dict(self.body,reviewed=preview["reviewed"]))

    def options(self,frozen,**changes):
        return height_check.settings(dict(mode="height_check",parent_id="b"*32,step_id="dem",
                                  collection=frozen["collection"],reviewed=frozen["reviewed"],**changes))

    def test_single_orbit_explicit_preview_and_freeze(self):
        meta=self.single()
        self.assertEqual(meta["stats"]["core_orbits"],1)
        self.assertEqual(meta["stats"]["unassigned"],1)
        regular=dict(self.body,options={})
        with self.assertRaisesRegex(ValidationError,"仅作高程对照"):
            laser._partition(self.base,self.t,regular,self.job,False)
        normal=self.run_op("partition",dict(regular,options=dict(tune=0,check=0)))
        self.assertEqual(normal["groups"],[[285,"control",2,2]])
        self.assertEqual(normal["options"],dict(tune=0,check=0,seed=42,manual={}))
        preview=self.run_op("partition",self.body)
        self.assertEqual(preview["groups"],[[285,"tune",2,2]])
        self.assertEqual(preview["rules"],laser_split.COMPARISON)
        self.assertNotIn("created",preview)
        self.assertIsNone(self.l.view(self.tid,dict(collection=meta["id"]))["frozen"])
        for stale in (None,normal["reviewed"]):
            with self.assertRaises(ConflictError):
                laser._partition(self.base,self.t,dict(self.body,reviewed=stale),self.job,True)
        self.assertFalse((self.path/"frozen.json").exists())
        saved=self.freeze()
        self.assertEqual(saved["reviewed"],preview["reviewed"])
        other=WorkbenchService(self.state).laser
        self.assertEqual(other.view(self.tid,dict(collection=meta["id"]))["frozen"],saved)
        hist=other.history(self.tid)["collections"][0]
        self.assertTrue(hist["comparison_only"])
        self.assertEqual(hist["core_by_role"],dict(control=0,tune=2,check=0))
        self.assertEqual(hist["core_orbits_by_role"]["tune"],1)
        with self.assertRaises(ConflictError):
            laser._partition(self.base,self.t,regular,self.job,False)

    def test_manual_overrides_and_buffer_only_cannot_enable_comparison(self):
        for extra in (dict(seed=4),dict(tune=100),dict(check=0),dict(manual={"1":"omit"}),
                      dict(manual={"1":"control"}),dict(comparison_only=1),dict(comparison_only="yes")):
            with self.subTest(extra=extra),self.assertRaises(ValidationError):
                laser_split.parameters(COMPARE|extra)
        self.data("buffer,0.101,0,10,5,0,,\nunknown,0,0,15,,0,,\n",100)
        with self.assertRaisesRegex(ValidationError,"区内没有带轨号"):
            laser._partition(self.base,self.t,self.body,self.job,False)

    def test_core_count_excludes_pure_buffer_and_keeps_mixed_tracks(self):
        meta=self.data("".join(f"in{i},{i*.002},0,12,{i},0,,\n" for i in range(1,12))+
                       "cross,0.101,0,11,2,0,,\nonly1,0.101,0,14,12,0,,\nonly2,-0.101,0,15,13,0,,\n",100)
        self.assertEqual((meta["stats"]["orbits"],meta["stats"]["core_orbits"]),(13,11))
        manual={str(i):"control" if i<4 else "check" if i<=6 else "tune" for i in range(1,14)}
        self.body["options"]=dict(manual=manual)
        ordinary=self.freeze()
        item=self.l.history(self.tid)["collections"][0]
        self.assertFalse(item["comparison_only"])
        self.assertEqual(item["core_orbits_by_role"],dict(control=3,check=3,tune=5,omit=0))
        self.assertEqual(ordinary["summary"]["control"]["points"],4)
        self.assertEqual(ordinary["summary"]["tune"]["orbits"],7)
        self.assertNotIn("comparison_only",ordinary["options"])
        self.assertEqual(item["core_by_role"],dict(control=3,check=3,tune=5))
        self.assertEqual(self.l.view(self.tid,dict(collection=meta["id"]))["frozen"],ordinary)

    def test_only_tune_is_readable_and_no_weight_fit(self):
        self.single()
        frozen=self.freeze()
        opts=self.options(frozen)
        _,_,stamp=height_check._proof(self.state,self.tid,opts,self.t["region"],self.grid)
        self.assertTrue(stamp["comparison_only"])
        self.assertEqual((stamp["purpose"],stamp["n"],stamp["orbits"]),("tune",2,1))
        final=self.options(frozen,purpose="check",confirm_final=True)
        with self.assertRaisesRegex(ValidationError,"仅作高程对照"):
            height_check._proof(self.state,self.tid,final,self.t["region"],self.grid)
        with self.assertRaisesRegex(ValidationError,"对照"):
            height_check._expose(self.state,self.path,stamp["source"],
                                 dict(assessment="d"*64,repeated=False),"bad")
        self.assertFalse((self.path/"final-inspection.json").exists())
        _,meta=laser.dataset(self.base,frozen["collection"])
        with self.assertRaisesRegex(ValidationError,"0 条控制轨道"):
            height_solution.evidence(meta,frozen,self.t["region"],dict(min_orbits=2,min_points=4))
        with closing(laser_points.readonly(self.path/"spots.db")) as db:
            for role in ("control","check"):
                with self.assertRaisesRegex(ValidationError,"对照"):
                    list(laser_split.selected(db,frozen,role))
            with self.assertRaisesRegex(ValidationError,"拟合"):
                list(terrain_prior._rows(self.root/"unused.csv",db,frozen,2,lambda:None))
        snap=dict(options=dict(opts,step_id="merged"),laser=stamp,
                  layers=[dict(role=k) for k in ("shadowcam","nac","stereo")])
        self.assertFalse(terrain_prior._is_tuning(snap))
        with patch.object(terrain_prior,"_read",return_value=({},snap)),self.assertRaisesRegex(ValidationError,"对照"):
            terrain_prior._tuning(self.root,{}, {},lambda:None,False)
        snap["laser"]=dict(stamp)
        snap["laser"].pop("comparison_only")
        self.assertTrue(terrain_prior._is_tuning(snap))

    def test_copy_compared_after_a_real_holdout_keeps_the_first_receipt(self):
        rows="a,.01,0,11,7,0,,\nb,.02,0,12,8,0,,\nc,.03,0,14,9,0,,\n"
        first=self.data(rows)
        self.body["options"]=dict(manual={"7":"control","8":"tune","9":"check"})
        self.freeze()
        height_check._expose(self.state,self.path,first["source_hash"],
                             dict(assessment="a"*64,repeated=False),"original")
        receipt=self.path/"final-inspection.json"
        before=receipt.read_bytes()
        self.file=self.root/"comparison.csv"
        self.config["path"]=str(self.file)
        copy=self.data(rows)
        self.assertNotEqual(first["source_hash"],copy["source_hash"])
        self.freeze()
        listing=self.run_op("find-local",dict(revision=2,buffer_m=0))
        row=next(r for r in listing["items"] if r["collection"]==copy["id"])
        self.assertTrue(row["checked"] and row["comparison_only"])
        self.assertEqual(receipt.read_bytes(),before)
        self.assertFalse((self.path/"final-inspection.json").exists())

    def test_cropping_inherits_restrictions_and_rejects_relabel(self):
        self.data("a,.01,0,11,7,0,,\nb,.08,0,12,8,0,,\n")
        frozen=self.freeze()
        self.tid=self.app.store.create_task(dict(name="复用对照"))["id"]
        child=self.app.store.update_task(self.tid,dict(task=dict(name="复用对照"),revision=1,
                  bounds=dict(west=-.03,east=.03,south=-.03,north=.03)))
        request=dict(revision=2,buffer_m=0)
        item=self.run_op("find-local",request)["items"][0]
        self.assertTrue(item["comparison_only"])
        payload=dict(request,**{k:item[k] for k in ("origin","collection","reviewed")})
        saved=self.run_op("reuse",payload)
        self.assertEqual(saved,self.run_op("reuse",payload))
        clip=self.l.view(self.tid,dict(collection=saved["id"]))["frozen"]
        self.assertEqual(clip["groups"],[[7,"tune",1,1]])
        self.assertEqual(clip["inherited"],frozen["reviewed"])
        self.assertTrue(laser_split.comparison_only(clip))
        root=self.l._root(self.tid)
        folder,meta=laser.dataset(root,saved["id"])
        with closing(laser_points.readonly(folder/"spots.db")) as db,self.assertRaises(ValidationError):
            laser_split.group(db,meta,{},inherit=frozen)
        with self.assertRaises(ConflictError):
            laser._partition(root,child,dict(collection=saved["id"],options={}),self.job,False)
        changed=deepcopy(clip)
        changed["options"]=laser_split.parameters({})
        changed["reviewed"]=fingerprint({k:v for k,v in changed.items() if k not in ("reviewed","warnings","created")})
        atomic_json(folder/"frozen.json",changed)
        with self.assertRaisesRegex(ValidationError,"裁剪点集"):
            laser.partition(root,saved["id"],changed["reviewed"])

    @unittest.skipUnless(PREFIX,"需要本机 GDAL")
    def test_comparison_runs_twice_and_does_not_consume_final_receipt(self):
        self.single()
        frozen=self.freeze()
        opts=self.options(frozen)
        source=dict(task_id=self.tid,grids=dict(dem=self.grid),options={})
        result=dict(unit="m",height_reference="sphere_1737400")
        state=dict(status="succeeded",completed=[dict(id="dem",kind="dem",result=result)])
        spec=dict(id="m",role="product",sha256="a"*64)
        with (patch.object(production_derived,"registered",return_value=spec),
              patch.object(production_derived,"freeze_parent",return_value=dict(files=[spec]))):
            plan=height_check.prepare(SimpleNamespace(store=self.app.store),self.t,{},opts,self.root,state,source,[])
        plan.update(options=opts,task_id=self.tid,region=self.t["region"])
        self.assertTrue(plan["laser"]["comparison_only"])
        self.assertIn("仅作高程对照",plan["title"])
        self.assertFalse(plan["validation"]["repeated"])
        for code in ("c","d"):
            run=self.state/"production"/self.tid/(code*32)
            work=run/"work"
            work.mkdir(parents=True)
            ctx=SimpleNamespace(plan=plan,run=run,work=work,opts=opts,save=lambda **kw:None,poll=lambda:None)
            payload,_=height_check.request(ctx,{"m":"dem.tif"})
            with (work/"spots.csv").open(newline="") as f:
                pts=list(csv.DictReader(f))
            self.assertEqual([p["orbit"] for p in pts],["285","285"])
        self.assertFalse((self.state/"laser"/".inspections").exists())
        self.assertFalse((self.path/"final-inspection.json").exists())
        req=dict(payload,grid=self.grid,options=opts,run_id=run.name,code=str(Path(height_check.__file__).parent))
        code="""
import json,sys
import numpy as np
from osgeo import gdal
gdal.UseExceptions()
req=json.loads(sys.argv[1])
sys.path.insert(0,req["code"])
import height_residuals as h
g=req["grid"]
ds=h.tr.layer("dem.tif",g,"dem","test")
z=np.full((g["height"],g["width"]),13.)
h.tr.write(ds,0,0,z,np.ones_like(z,bool))
ds=None
print(json.dumps(h.evaluate(req)["validation"]))
"""
        report=json.loads(run_gdal(work,PREFIX,code,json.dumps(req)))
        self.assertEqual((report["status"],report["absolute"]),("tuning","not_evaluated"))
        self.assertEqual(report["role"],"仅作高程对照")
        self.assertEqual(report["layers"][0]["stats"]["orbits"],1)
        self.assertAlmostEqual(report["layers"][0]["stats"]["rmse"],3)
