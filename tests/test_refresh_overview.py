"""Miniature immutable runs, two camera groups and an in-memory job queue."""
from contextlib import nullcontext
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase

from planetary_workbench import final_ortho, dom_fusion, refresh_overview as review
from planetary_workbench.archive_files import attrs
from planetary_workbench.auditstate import fingerprint, atomic_json
from planetary_workbench.domain import ValidationError
from planetary_workbench.production import digest
from planetary_workbench.result_view import ResultView


class Overview(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE compute_orders(id,task_id,status,meta,payload)")
        self.task = dict(id="test",revision=9,region={"name":"A"})
        self.production = SimpleNamespace(store=SimpleNamespace(data_dir=self.root,
            get_task=lambda key:self.task,connection=lambda:nullcontext(self.db)))
        self.grid = dict(width=2048,height=2048,resolution_m=10,extent=[0.,0.,20480.,20480.],
                         proj="lunar",radius_m=1737400)
        self.images = [dict(id="im"+key,product_id="P"+key) for key in "AB"]
        self.groups = [dict(indices=[i],binding=dict(id=k*32,version="v"+k,run_id="n"+k,
                        solution_sha256=k*64),network_sha256=k*64) for i,k in enumerate("ab")]
        self.full = dict(components=self.groups,surface=dict(radius=1737400),
                         updated=[dict(image_id=v["id"],index=i) for i,v in enumerate(self.images)])
        self.original = self.terrain("1")
        self.edited = self.terrain("2",self.original)
        self.left = self.ortho("3",self.original,0)
        self.right = self.ortho("4",self.original,1)

    def record(self, code, mode, result, opts, status="succeeded", **data):
        kind,step = {review.TERRAIN:("dem","merged"),review.ORTHO:("ortho","ortho-1"),
                     review.DISPLAY:("dom_fusion","display")}[mode]
        base = self.root/"production"/"test"/(code*32)
        folder = base/"results"/step
        folder.mkdir(parents=True)
        spec = dict(id=step,kind=kind,label="sample",dependencies=[])
        version = int(code,16)
        snap = dict(task_id="test",revision=version,title=mode+" "+code,options=dict(opts,mode=mode),
                    region={"name":"A"},steps=[spec],**data)
        state = dict(task_id="test",revision=version,id=base.name,count=1,completed=[],hash=fingerprint(snap),
                     status=status,updated_at="2026-01-"+str(version).zfill(2),input_hashes={})
        path = folder/"tiny.tif"
        path.write_bytes(b"fixture"+code.encode())
        file = dict(name=path.name,role="product",size=path.stat().st_size,attrs=attrs(path.stat()),sha256=digest(path))
        report = dict(spec,plan_hash=state["hash"],inputs={},parents={},files=[file],result=result)
        if status=="succeeded":
            state["completed"] = [report]
        atomic_json(folder/"step.json",report)
        atomic_json(base/"snapshot.json",snap)
        atomic_json(base/"state.json",state)
        return dict(id=base.name,revision=version,hash=state["hash"],reports={step:fingerprint(report)},
                    files=[dict(step=step,role="product",sha256=file["sha256"])])

    def terrain(self,code,parent=None,stereo=False):
        data = dict(images=self.images,camera_solution=self.full,grids=dict(output=self.grid))
        if parent:
            data["rematch" if stereo else "rework"] = dict(source=parent,affected=[20,20,12,12],core=[20,20,12,12])
        return self.record(code,review.TERRAIN,{}, {}, **data)

    def refresh(self,ref):
        return dict(source=ref,affected=[17,17,20,20],window=[20,20,12,12],full_replay=False,
                    blocks=16,recompute=1,reasons=[])

    def ortho(self,code,parent,index,prior=None,*,status="succeeded",camera=None,verified=True,surface="product"):
        sol = dict(self.groups[index],surface=self.full["surface"],updated=[self.full["updated"][index]])
        del sol["indices"]
        if camera:
            sol["binding"] = camera
        data = dict(camera_solution=sol,images=[self.images[index]],upstream=parent,
                    algorithm=final_ortho.signatures(),grids=dict(output=self.grid,dem=self.grid))
        opts = dict(parent_id=parent["id"],surface=surface,resolution_m=10,trace_m=0,image_ids=[self.images[index]["id"]])
        if prior:
            data["refresh"] = self.refresh(prior)
            opts["refresh"] = dict(id=prior["id"],hash=prior["hash"],policy="auto")
        return self.record(code,review.ORTHO,dict(terrain_support=dict(verified=verified,kernel=4)),
                           opts,status,**data)

    def display(self,code,left,right=None,prior=None):
        scene = dict(step="ortho-1",product="PA",source_run=left["id"],source_step="ortho-1",
                     files=dict(product="ortho-1/product"))
        scripts = list(dom_fusion.SCRIPTS)
        data = dict(upstream=left,binding=self.groups[0]["binding"],grids=dict(output=self.grid),
                    scenes=[scene],series=["nac-iof"])
        opts = dict(parent_id=left["id"],ortho_ids=["ortho-1"],rules=[],blend="best",balance=False,feather_px=2)
        if right:
            scripts.append("dom_groups.py")
            data.update(additional_parents=[right],ortho_bindings=[g["binding"] for g in self.groups],binding=None)
            key = right["id"]+":ortho-1"
            data["scenes"].append(dict(scene,step=key,product="PB",source_run=right["id"],
                                       files=dict(product=right["id"]+"/ortho-1/product")))
            opts["ortho_runs"] = [dict(id=right["id"],hash=right["hash"])]
            opts["ortho_ids"].append(key)
            opts["rules"].append(dict(step=key,action="lock"))
        if prior:
            data["refresh"] = self.refresh(prior)
            opts["refresh"] = dict(id=prior["id"],hash=prior["hash"],policy="auto")
        data["algorithm"] = {k:digest(Path(dom_fusion.__file__).with_name(k)) for k in scripts}
        display = dict(patch_version=1,filter_method="stencil",edge_px=512,cell_px=8,
                       registration=dict(block_px=128),sources=[])
        return self.record(code,review.DISPLAY,dict(display=display),opts,**data)

    def query(self, record=None):
        r = record or self.edited
        data = ResultView.request(SimpleNamespace(production=self.production),"test",r["id"],"downstream",
                                  dict(hash=r["hash"],overview=True))
        self.assertFalse(data["overview"]["issues"])
        self.rows = {r["id"][0]:r for r in data["overview"]["rows"]}
        return data

    def test_grouped_updates_require_every_camera_and_keep_order_and_manual_seam(self):
        old = self.display("5",self.left,self.right)
        data = self.query()
        self.assertEqual(data["overview"]["counts"],{"pending":2,"waiting":1})
        self.assertEqual(self.rows["5"]["missing"],[self.left["id"],self.right["id"]])
        self.assertFalse(self.rows["3"]["scope"]["full"])
        a = self.ortho("6",self.edited,0,self.left)
        self.query(a)
        self.assertEqual(self.rows["3"]["state"],"done")
        self.assertEqual(self.rows["5"]["missing"],[self.right["id"]])
        b = self.ortho("7",self.edited,1,self.right)
        data = self.query(b)
        self.assertEqual(self.rows["5"]["state"],"pending")
        self.assertFalse(self.rows["5"]["scope"]["full"])
        self.assertEqual(self.rows["5"]["anchor"]["id"],b["id"])
        opts = data["items"][0]["options"]
        self.assertEqual(opts["parent_id"],a["id"])
        self.assertEqual(opts["ortho_ids"],["ortho-1",b["id"]+":ortho-1"])
        self.assertEqual(opts["rules"][0]["step"],opts["ortho_ids"][1])
        new = self.display("8",a,b,old)
        before = {p:p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        self.assertEqual(self.query()["overview"]["counts"],{"done":3})
        self.assertEqual(self.rows["5"]["result"]["id"],new["id"])
        self.assertEqual(before,{p:p.read_bytes() for p in self.root.rglob("*") if p.is_file()})

    def test_other_version_wrong_camera_and_file_changes(self):
        self.ortho("5",dict(self.original,revision=88),0)
        self.ortho("6",self.original,1,camera=dict(self.groups[1]["binding"],version="other"))
        self.ortho("7",self.original,1,verified=False)
        self.ortho("8",self.original,1,surface="stereo")
        self.ortho("9",dict(self.original,id="0"*32),0)
        self.query()
        self.assertEqual(self.rows["5"]["state"],"blocked")
        self.assertEqual(self.rows["6"]["state"],"blocked")
        self.assertTrue(self.rows["7"]["scope"]["full"])
        self.assertIn("邻域",self.rows["7"]["scope"]["reasons"][0])
        self.assertEqual(self.rows["8"]["state"],"unaffected")
        self.assertNotIn("9",self.rows)
        self.ortho("a",self.edited,0,self.left)
        next((self.root/"production"/"test"/("a"*32)).rglob("tiny.tif")).unlink()
        self.query()
        self.assertEqual(self.rows["3"]["invalid"]["id"],"a"*32)
        self.assertNotEqual(self.rows["3"]["state"],"done")
        self.task["region"]={"name":"new"}
        self.assertFalse(self.query()["items"])
        with self.assertRaises(ValidationError):
            self.query(dict(self.edited,hash="other"))

    def test_not_launched_active_and_held_orders_no_duplicate_submission(self):
        self.ortho("5",self.edited,0,self.left,status="running")
        payload = dict(options=dict(refresh=dict(id=self.right["id"],hash=self.right["hash"]),parent_id=self.edited["id"]))
        self.db.execute("INSERT INTO compute_orders VALUES(?,?,?,?,?)",
                        ("q","test","held",json.dumps(dict(engine="production")),json.dumps(payload)))
        data = self.query()
        self.assertFalse(data["items"])
        self.assertEqual(self.rows["3"]["state"],"running")
        self.assertEqual(self.rows["4"]["order"]["id"],"q")
        self.assertEqual(self.rows["4"]["state"],"queued")

    def test_rematch_without_verified_height_window_requires_full_replay(self):
        self.ortho("5",self.original,1,surface="stereo")
        other = self.terrain("6",self.original,True)
        self.query(other)
        self.assertTrue(self.rows["5"]["scope"]["full"])
        self.assertIn("逐格对照",self.rows["5"]["scope"]["reasons"][0])

    def test_multi_generation_and_explicit_ortho_do_not_regress_to_pending(self):
        old = self.display("5",self.left)
        mid = self.ortho("6",self.edited,0,self.left)
        recent = self.terrain("7",self.edited)
        first = self.ortho("8",recent,0,mid)
        second = self.ortho("9",recent,0,mid)
        data = self.query(first)
        self.assertEqual(self.rows["3"]["state"],"done")
        self.assertEqual(self.rows["3"]["generations"],2)
        self.assertEqual(self.rows["6"]["result"]["id"],first["id"])
        self.assertEqual(data["items"][0]["options"]["parent_id"],first["id"])
        self.display("a",second,prior=old)
        self.query(recent)
        self.assertEqual(self.rows["5"]["state"],"done")
        self.assertEqual(self.rows["5"]["result"]["id"],"a"*32)

    def test_failed_attempt_and_changed_report_are_never_done(self):
        self.ortho("5",self.edited,0,self.left,status="failed")
        stale = dict(self.right,reports={"ortho-1":"outdated"})
        self.ortho("6",self.edited,1,stale)
        self.query()
        self.assertEqual(self.rows["3"]["state"],"retry")
        self.assertEqual(self.rows["4"]["state"],"pending")
        self.assertTrue(self.rows["4"]["basis_changed"])
