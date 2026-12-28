"""A tiny two-camera baseline, frozen tune/check orbits and replayable reports."""
from contextlib import closing
from copy import deepcopy
import csv
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from planetary_workbench import (height_check, joint_adjustment, laser_points, production,
    production_derived as derived, terrain_fusion, terrain_prior as prior)
from planetary_workbench.archive_files import attrs
from planetary_workbench.auditstate import fingerprint
from planetary_workbench.domain import ValidationError


def write_run(folder,snap,emit):
    snap.update(task_id="t",revision=1,region="tiny")
    done=[]
    state=dict(id=folder.name,task_id="t",status="succeeded",hash=fingerprint(snap),revision=1,
               count=len(snap["steps"]),completed=done,created_at="2026-01-01",input_hashes={})
    for step in snap["steps"]:
        out=folder/"results"/step["id"]
        out.mkdir(parents=True)
        files=[]
        for role,filename in emit(out):
            files.append(dict(role=role,name=filename.name,size=filename.stat().st_size,
                              attrs=attrs(filename.stat()),sha256=production.digest(filename)))
        rec=dict(id=step["id"],kind=step["kind"],label=step["label"],plan_hash=state["hash"],
                 inputs={},parents=production.parent_hashes(step,done),files=files,result=dict(validation=dict(purpose="tune")))
        (out/"step.json").write_text(json.dumps(rec))
        done.append(rec)
    (folder/"snapshot.json").write_text(json.dumps(snap))
    (folder/"state.json").write_text(json.dumps(state))
    return state


class GroupPrior(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.runs=self.root/"production"/"t"
        self.base=self.runs/("d"*32)
        self.trial=self.runs/("e"*32)
        self.run=self.runs/("f"*32)
        self.spots=self.root/"laser"/"t"
        self.spots.mkdir(parents=True)
        self.split=dict(collection="9"*32,reviewed="8"*64,source="7"*64,sha256="6"*64)
        self.solution=dict(components=[dict(indices=[2*i,2*i+1],binding=dict(id=str(i),
            solution_sha256="v",version=1,run_id="a"),network_sha256="n",laser_split=self.split)
            for i in range(2)],surface=dict(kind="sphere"))
        grid=dict(width=4,height=4,proj="moon",resolution_m=10,radius_m=1737400)
        self.parent="a"*32
        other=dict(id="b"*32,hash="c"*64,pair_ids=["1"*16])
        options=derived.options(dict(mode=derived.TERRAIN,parent_id=self.parent,pair_ids=["0"*16],
            additional_runs=[other],point_fusion=True,align="xyz"))
        groups=[dict(id=str(i+2)*16,source_run=rid,source_pair=str(i)*16,indices=[2*i,2*i+1],
                     camera_id=str(i),sensor=sensor,cloud_pixels=20,number=i+1)
                for i,(rid,sensor) in enumerate(((self.parent,"nac"),(other["id"],"shadowcam")))]
        self.plan=dict(options=options,groups=groups,grids=dict(output=grid),cell_pixels=16,
            camera_solution=self.solution,geometry=dict(height_code={"height_camera.cpp":"sampler"}),
            algorithm={"terrain_points.py":"point"},upstream=dict(id=self.parent,hash="a"*64),
            additional_parents=[dict(id=other["id"],hash=other["hash"],reports={"s":"report"})],
            source_grids={self.parent:grid,other["id"]:grid},images=[dict(product_id=str(i)) for i in range(4)])
        self.plan["steps"]=terrain_fusion.steps(self.plan)
        self.opts=derived.options(dict(options,weighting="tune",weight_base=self.base.name,tune_run=self.trial.name))
        def products(out):
            roles=["product","stereo","shadowcam","nac","fill"] if out.name=="merged" else ["product","mean-ray"]
            for role in roles:
                f=out/(role+".tif")
                f.write_bytes(b"tiny")
                yield role,f
        self.state=write_run(self.base,self.plan,products)
        merged=self.state["completed"][-1]
        link=derived.freeze_parent(self.base,self.state,[merged],
              [derived.registered(self.base,merged,f["role"]) for f in merged["files"]])
        rows=[(str(orbit)+"-"+str(i),orbit,1,i,2.,1.,0.) for orbit in range(1,6) for i in range(4)]
        with closing(sqlite3.connect(self.spots/"spots.db")) as db:
            db.execute("CREATE TABLE spots(id,orbit,core,cell,x,y,height)")
            db.executemany("INSERT INTO spots VALUES (?,?,?,?,?,?,?)",rows)
            db.commit()
        area=dict(proj="moon",radius_m=1737400,bounds=[],cells=4)
        meta=dict(frame="MOON_ME",region_hash=fingerprint("tiny"),area=area,id=self.split["collection"],
            source_hash=self.split["source"],sha256=self.split["sha256"],kind="ode",name="tiny",
            stats=dict(declared=0,unflagged=0))
        self.partition=dict(groups=[[i,role,4,4] for i,role in enumerate(("control","tune","tune","tune","check"),1)],
            summary=dict(tune=dict(core=12,cells=[1])),reviewed=self.split["reviewed"],created="today")
        self.enterContext(patch.object(height_check.laser,"partition",return_value=(self.spots,meta,self.partition)))
        opts=height_check.settings(dict(mode=derived.HEIGHT,parent_id=self.base.name,step_id="merged",
            collection=meta["id"],reviewed=self.partition["reviewed"]))
        _,_,laser=height_check._proof(self.root,"t",opts,"tiny",grid)
        self.inspect=dict(options=opts,upstream=link,grids=dict(output=grid),laser=laser,
            validation=dict(camera=None,components=self.solution["components"]),
            layers=[dict(role=r) for r in ("nac","shadowcam","stereo")],
            steps=[dict(id="check",kind="height_check",label="tune",dependencies=[])])
        def spots(out):
            p=out/"report.csv"
            p.write_text("summary")
            yield "product",p
            p=out/"spots.csv"
            with p.open("w",newline="") as stream:
                writer=csv.writer(stream)
                writer.writerow(("id","orbit","core","cell","x","y","height","stereo_status","nac_status",
                                 "shadowcam_status","nac_dem_minus_lola_m","shadowcam_dem_minus_lola_m"))
                writer.writerows(r+("valid","valid","valid",2.,-1.) for r in rows if r[1] in (2,3,4))
            yield "spots",p
        write_run(self.trial,self.inspect,spots)
        self.enterContext(patch.object(derived,"parent",return_value=(self.base,self.state,self.plan,{})))
        self.enterContext(patch.object(joint_adjustment,"_run",return_value=self.root))
        self.enterContext(patch.object(joint_adjustment,"_work",side_effect=lambda root,k:k))
        self.control=self.enterContext(patch.object(joint_adjustment,"_read",return_value=(
            dict(solution_sha256="v",version=1,network_sha256="n"),dict(laser=self.split))))

    def test_freeze_and_readback(self):
        with patch.object(laser_points,"readonly",side_effect=AssertionError("目录不应读取点表")):
            entries=prior.catalog(self.root,"t",self.parent)
            self.assertEqual([e["id"] for e in entries],[self.base.name])
            self.assertEqual([e["id"] for e in entries[0]["trials"]],[self.trial.name])
        source=prior.freeze(self.root,"t",self.opts,self.plan)
        self.assertAlmostEqual(source["prior"],1/3)
        self.assertEqual((source["tune"]["points"],source["tune"]["orbits"]),(12,3))
        self.assertEqual([x.args[0] for x in self.control.call_args_list],["0","1"])
        plan=dict(self.plan,weight_source=source,options=self.opts)
        for full in (False,True):
            prior.verify(self.run,plan,full,lambda:None)
        source["prior"]=.5
        with self.assertRaisesRegex(ValidationError,"变化"):
            prior.verify(self.run,plan,True,lambda:None)
        source["prior"]=1/3
        changed=deepcopy(self.state)
        changed["completed"][0]["result"]["changed"]=True
        (self.base/"state.json").write_text(json.dumps(changed))
        with self.assertRaisesRegex(ValidationError,"报告"):
            prior.verify(self.run,plan,False,lambda:None)

    def test_combinations_and_cloud_settings_must_match(self):
        opts=deepcopy(self.opts)
        opts.pop("tune_run")
        opts["weighting"]="local"
        local=prior.freeze(self.root,"t",opts,self.plan)
        self.assertEqual(local["prior"],.5)
        self.assertNotIn("tune",local)
        with patch.object(laser_points,"readonly",side_effect=AssertionError("异组不应读取点表")):
            for k,v in [("additional_runs",[]),("point_fusion",False),("align","vertical"),("pair_ids",["9"*16])]:
                with self.subTest(k=k),self.assertRaisesRegex(ValidationError,"基线不一致"):
                    prior.freeze(self.root,"t",self.opts|{k:v},self.plan)
            for branch,k in [("groups","cloud_pixels"),("groups","camera_id"),("additional_parents","reports")]:
                bad=deepcopy(self.plan)
                bad[branch][-1][k]="changed"
                with self.subTest(k=k),self.assertRaisesRegex(ValidationError,"基线不一致"):
                    prior.freeze(self.root,"t",self.opts,bad)
            for k,v in [("source_grids",{}),("algorithm",{}),("camera_solution",{"binding":{"id":"0"}})]:
                with self.subTest(k=k),self.assertRaisesRegex(ValidationError,"基线不一致"):
                    prior.freeze(self.root,"t",self.opts,self.plan|{k:v})

    def test_reject_incompatible_cameras_check_orbits_and_changed_trial(self):
        def save(trial):
            state=production.document(self.trial/"state.json")
            state["hash"]=fingerprint(trial)
            (self.trial/"snapshot.json").write_text(json.dumps(trial))
            (self.trial/"state.json").write_text(json.dumps(state))
        with patch.object(laser_points,"readonly",side_effect=AssertionError("不能打开错误分组点表")):
            for branch,k,v in [("options","purpose","check"),("options","external",True),("laser","source","changed"),
                               ("upstream","reports",{"merged":"other"}),("validation","components",[])]:
                trial=deepcopy(self.inspect)
                trial[branch][k]=v
                save(trial)
                with self.subTest(k=k):
                    self.assertFalse(prior.catalog(self.root,"t",self.parent)[0]["trials"])
                    with self.assertRaisesRegex(ValidationError,"调参验证组"):
                        prior.freeze(self.root,"t",self.opts,self.plan)
            save(self.inspect)
            self.partition["groups"].append([2,"check",1,1])
            with self.assertRaisesRegex(ValidationError,"整轨隔离"):
                prior.freeze(self.root,"t",self.opts,self.plan)
            self.partition["groups"].pop()
            self.control.side_effect=[self.control.return_value,(self.control.return_value[0],
                                       dict(laser=dict(self.split,source="other")))]
            with self.assertRaisesRegex(ValidationError,"控制轨道"):
                prior.freeze(self.root,"t",self.opts,self.plan)
