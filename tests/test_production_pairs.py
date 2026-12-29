"""Exercise real dispatch, publication and recovery with tiny synthetic products."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from planetary_workbench import production_pairs as pairs, production as jobs
from planetary_workbench.archive_files import attrs
from planetary_workbench.auditstate import fingerprint
from planetary_workbench.domain import ValidationError
from planetary_workbench.production_checkpoints import _root, binding, clear
from planetary_workbench.production_plan import options,processing_steps
from planetary_workbench.production_worker import Worker,STAGES,Stop


def make(rows=None,**values):
    conf=dict(mode="dem",resolution_m=5,auto_margin=80,image_ids=["a","b","c"],
              pairs=rows if rows is not None else [dict(left="b",right="c"),dict(left="a",right="b")],
              camera_solution=dict(id="0"*32,run_id="a"*32,version="1"*32,solution_sha256="2"*64))
    return options({**conf,**values})


def image(key,sensor="nac",obs=None):
    return dict(id=key,sensor=sensor,observation=obs or key,start=key,
                product_id=key+"LE",level="calibrated",attached_camera=True)


class Grouping(unittest.TestCase):
    def test_single_window_only_recommends_a_finished_comparison(self):
        from types import SimpleNamespace
        for batch in (False,True):
            for case in ("pending","last_pending","failed","only","tied","faster","finished","missing"):
                with self.subTest(batch=batch,case=case):
                    methods=["asp_bm"] if case=="only" else ["asp_bm","asp_mgm"]
                    if case=="last_pending":
                        methods.append("local_mgm")
                    trial=dict(zone="center",width_m=256,methods=methods)
                    opts=make(trial=trial,trial_pairs=[0]) if batch else options(dict(
                        mode="dem",resolution_m=5,auto_margin=80,image_ids=["a","b"],trial=trial))
                    steps=processing_steps(opts,[image(k) for k in opts["image_ids"]])
                    plan=dict(options=opts,steps=steps)
                    state=dict(completed=[])
                    for step in steps:
                        if step["kind"]!="trial":
                            continue
                        method=step["method"]
                        other=method=="asp_mgm"
                        if other and case=="pending" or method=="local_mgm":
                            continue
                        cloud=dict(direct_percent=91 if other and case in ("finished","last_pending") else 70,inside_points=40)
                        if other and case=="missing":
                            del cloud["direct_percent"]
                        row=dict(method=method,success=not (other and case=="failed"),
                                 seconds=1 if other and case=="faster" else 2,cloud=cloud)
                        state["completed"].append(dict(id=step["id"],kind="trial",result=dict(trial=row)))
                    result=pairs.trials(plan,state,{})
                    if batch:
                        result=result["groups"][0]
                    self.assertEqual(result["pending"],case in ("pending","last_pending"))
                    self.assertEqual(result["tied"],case=="tied")
                    self.assertEqual(result["method"],"asp_mgm" if case in ("finished","faster") else None)
                    self.assertEqual(result["eligible"],2 if case in ("tied","finished","faster","last_pending") else 1)
                    self.assertIn("asp_bm",[r["method"] for r in result["ranking"]])
                    if batch and not result["pending"]:
                        ctx=SimpleNamespace(plan=plan,state=state,opts=opts)
                        self.assertEqual(pairs._trial_outcome(ctx,{})["status"],"succeeded")

    def test_selected_group_keeps_current_region_scene_and_role(self):
        from planetary_workbench import coverage_grid as cg
        from planetary_workbench.domain import ConflictError
        import sqlite3,json
        from contextlib import closing
        keys=["M117027072R","M117027073R","M117027074L"]
        images=[dict(image(k),product_id=s+"C") for k,s in zip("abc",keys)]
        doc=dict(version=2,region_key=cg.key({}),groups=[dict(key="p",scenes=keys[1:])],
                 backups=[dict(primary="p",scenes=keys[:2],below=70)])
        with tempfile.TemporaryDirectory() as d:
            with closing(sqlite3.connect(Path(d)/"search.sqlite3")) as db,db:
                db.execute("CREATE TABLE smart_plans(task_id,document)")
                db.execute("CREATE TABLE effective_settings(task_id,area,options)")
                db.execute("INSERT INTO smart_plans VALUES(?,?)",("t",json.dumps(doc)))
            opts=make([dict(left="c",right="b"),dict(left="a",right="b",backup_for=0,backup_below=70)],
                      selection_version=2)
            pairs.verify_selection(Path(d),"t",images,opts,{})
            region={"area":"east"}
            with closing(sqlite3.connect(Path(d)/"search.sqlite3")) as db,db:
                db.execute("INSERT INTO effective_settings VALUES(?,?,?)",("t",cg.key(region,version=2),'{"sample_m":5}'))
                db.execute("UPDATE smart_plans SET document=?",(json.dumps(dict(doc,region_key=cg.key(region,5,version=2))),))
            with self.assertRaises(ConflictError):
                pairs.verify_selection(Path(d),"t",images,opts,region)
            with closing(sqlite3.connect(Path(d)/"search.sqlite3")) as db,db:
                db.execute("UPDATE smart_plans SET document=?",(json.dumps(dict(doc,region_key=cg.key(region,5))),))
            pairs.verify_selection(Path(d),"t",images,opts,region)
            with closing(sqlite3.connect(Path(d)/"search.sqlite3")) as db,db:
                db.execute("UPDATE smart_plans SET document=?",(json.dumps(doc),))
            for o,r in [(dict(opts,selection_version=3),{}),(opts,{"different":1}),(make(selection_version=2),{})]:
                with self.assertRaises(ConflictError):
                    pairs.verify_selection(Path(d),"t",images,o,r)
            images[0]["product_id"]=keys[0][:-1]+"LE"
            with self.assertRaises(ConflictError):
                pairs.verify_selection(Path(d),"t",images,opts,{})

    def test_validation(self):
        raw=make()
        self.assertEqual(raw,options(raw))
        a,b=raw["pairs"]
        for case in (dict(pairs=[]),dict(pairs=[a]),dict(pairs=[a,b,dict(left="b",right="a")]),
                     dict(pairs=[a,dict(b,backup_for=True)]),dict(pairs=[a,dict(b,backup_for=1)]),
                     dict(pairs=[a,dict(b,backup_for=0,backup_below=float("nan"))]),
                     dict(pairs=[a,dict(b,backup_below=25)]),dict(pairs=[a,dict(b,other="x")]),
                     dict(pairs=[a,dict(b,left="x")]),dict(camera_solution=None),dict(bundle=True),
                     dict(mode="stereo_dom",dem_resolution_m=10),dict(auto_margin=None),
                     dict(trial=dict(zone="area",methods=["asp_bm"])),dict(image_ids=["a","a","b"])):
            with self.subTest(case=case),self.assertRaises(ValidationError):
                options({**raw,**case})
        self.assertEqual(make([a,dict(b,backup_for=0)])["pairs"][1]["backup_below"],0.)
        for wrong in [image("b","shadowcam"),image("b",obs="a"),dict(image("b"),start="c")]:
            with self.assertRaises(ValidationError):
                processing_steps(raw,[image("a"),wrong,image("c")])

    def test_two_sensors_same_exposure_not_cross_source(self):
        rows=[dict(left="b",right="a"),dict(left="d",right="c")]
        opts=make(rows,image_ids=list("abcd"),matching="map_mgm",map_spacing_m=4)
        images=[image(k,"shadowcam" if k in "cd" else "nac") for k in "abcd"]
        grouped=processing_steps(opts,images)
        self.assertEqual(8,len(grouped))
        self.assertEqual(["camera-02","camera-01"],grouped[4]["dependencies"])
        self.assertIn("parallel_stereo",grouped[4]["tools"])
        self.assertIn("mapproject_single",grouped[6]["tools"])
        self.assertEqual([s["pair"]["sensor"] for s in grouped if s["kind"]=="dem"],["nac","shadowcam"])
        self.assertEqual(grouped[4]["pair"]["id"],pairs.identify(make([dict(left='a',right='b')],image_ids=['a','b']),images[:2])[0]["id"])

    def test_subsequence_rejects_reorder_duplicate_or_unknown(self):
        snap=dict(options=make(),steps=[dict(id=k) for k in "abc"])
        self.assertEqual(pairs.match_steps(snap,[dict(id="b")]),[dict(id="b")])
        for ids in ("ba","aa","ax"):
            with self.assertRaises(ValidationError):
                pairs.match_steps(snap,[dict(id=k) for k in ids])

    def test_backup_confidence_limits_and_trial_choices(self):
        a,b=make()["pairs"]
        cfg=make([a,dict(b,backup_for=0)],pair_methods=["asp_bm","asp_mgm"],
                 backup_limits=dict(max_gap_m2=25,min_direct=30,max_p95_m=2,max_lr_px=.5))
        self.assertEqual(options(cfg),cfg)
        steps=processing_steps(cfg,[image(k) for k in "abc"])
        p=steps[-1]["pair"]
        self.assertIn("parallel_stereo",steps[-2]["tools"])
        primary=p["backup_for"]
        raster=dict(coverage_percent=70,largest_gap_m2=25)
        cloud=dict(region_cells=10,occupied_cells=3,intersection_m=dict(p95=2),
                   disparity=dict(left_right_px=dict(mean=.5)))
        records={"dem-"+primary:dict(result=dict(raster=raster)),"stereo-"+primary:dict(result=dict(cloud=cloud))}
        self.assertTrue(pairs.standby(p,records,cfg["backup_limits"]))
        raster["largest_gap_m2"]=26
        cloud.update(disparity={},occupied_cells=2,intersection_m=dict(p95=3))
        reason=pairs.trigger(p,records,cfg["backup_limits"])
        for word in ("最大无值缺口","直接落点覆盖率","P95","左右差均值未知"):
            self.assertIn(word,reason)
        for value in (dict(backup_limits=dict(max_gap_m2=-1)),dict(backup_limits=dict(min_direct=True)),
                      dict(backup_limits=dict(nope=2)),dict(pair_methods=["asp_mgm"]),
                      dict(pair_methods=[None,"unknown"])):
            with self.assertRaises(ValidationError):
                options({**cfg,**value})
        trial=dict(zone="center",methods=["asp_mgm"])
        for picks in ([],[1,1],[2],[True]):
            with self.assertRaises(ValidationError):
                make(trial_pairs=picks,trial=trial)
        only=processing_steps(make(trial_pairs=[1],trial=trial),[image(k) for k in "abc"])
        self.assertEqual([s["kind"] for s in only],["camera","camera","trial_site","trial"])
        self.assertEqual(only[-1]["pair"]["number"],2)


class BranchTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.called=[]
        self.broken=set()
        self.coverage=55
        self.pause=None
        stages=patch.dict(STAGES,{k:self.stage for k in ("camera","stereo","dem")})
        stages.start();self.addCleanup(stages.stop)
        env=patch("planetary_workbench.production_worker.isolated_environment",return_value={})
        env.start();self.addCleanup(env.stop)
        self.prepare(make())

    def prepare(self,opts):
        ctx=Worker.__new__(Worker)
        ctx.run=self.root/("run-"+str(len(list(self.root.iterdir()))))
        (ctx.run/"results").mkdir(parents=True)
        images=[]
        for k in opts["image_ids"]:
            src=ctx.run/(k+".cub")
            src.write_bytes(k.encode())
            images.append(dict(image(k),attrs=attrs(src.stat()),path=str(src)))
        ctx.opts=opts
        ctx.plan=dict(options=opts,images=images,steps=processing_steps(opts,images),
                      camera_solution=dict(updated=[dict(image_id=k) for k in opts["image_ids"]]))
        ctx.state=dict(hash=fingerprint(ctx.plan),completed=[],input_hashes={k:k for k in opts["image_ids"]})
        ctx.env=dict(prefix="unused",isisdata="unused")
        ctx.poll=lambda *a: None
        ctx.verify_environment=lambda:None
        ctx.sources=images
        self.ctx=ctx
        self.s1,self.d1,self.s2,self.d2=[s["id"] for s in ctx.plan["steps"][-4:]]

    def stage(self,ctx):
        step=ctx.step
        k=step["id"]
        self.called.append(k)
        if step.get("pair"):
            i,j=step["pair"]["indices"]
            self.assertEqual(ctx.opts["image_ids"],["abc"[i],"abc"[j]])
            self.assertEqual(ctx.opts["image_ids"],[c["image_id"] for c in ctx.plan["camera_solution"]["updated"]])
        if k in self.broken:
            raise ValidationError("window outside")
        if k==self.pause:
            ctx.save(checkpoint=dict(kind="stereo",label=k,completed=1,total=5,reused=0,bytes=20))
            raise Stop("pause")
        (ctx.work/"tiny").write_bytes(k.encode())
        ctx.deliver("tiny","file.tif")
        if step["kind"]=="dem":
            return dict(raster=dict(coverage_percent=self.coverage))
        return dict(cloud=dict(inside_points=123)) if step["kind"]=="stereo" else {}

    def run_and_check(self,expected):
        self.assertEqual(expected,pairs.run(self.ctx)["status"])
        self.assertEqual({},jobs.invalid_steps(self.ctx.run,self.ctx.state,self.ctx.plan))
        self.assertEqual(self.ctx.opts["image_ids"],list("abc"))
        return pairs.status(self.ctx.plan,self.ctx.state,{})

    def test_failure_does_not_discard_later_pair(self):
        self.broken={self.s1}
        x,y=self.run_and_check("partial")
        self.assertEqual(["failed","succeeded"],[x["status"],y["status"]])
        self.assertIsNone(x["coverage"])
        self.assertEqual(y["inside"],123)
        self.assertTrue(y["shared"])
        self.assertTrue(x["message"].startswith("window"))
        self.assertNotIn(self.d1,self.called)
        before=self.ctx.state["completed"][-2:]
        self.called.clear();self.broken.clear()
        self.ctx.state.update(retry_pair=x["id"],pending_errors=self.ctx.state["branch_errors"])
        self.run_and_check("succeeded")
        self.assertEqual(self.called,[self.s1,self.d1])
        self.assertEqual(self.ctx.state["completed"][-2:],before)

    def test_single_trial_without_points_is_not_success(self):
        # Run the actual dispatcher and preserve its small per-method reports.
        for second in (False,True):
            with self.subTest(other_worked=second):
                self.prepare(options(dict(mode="dem",resolution_m=5,auto_margin=80,image_ids=["a","b"],
                    trial=dict(zone="center",width_m=300,methods=["asp_bm","asp_mgm"]))))
                ctx=self.ctx
                ctx.state.update(attempt=1,count=len(ctx.plan["steps"]))
                ctx.inputs=lambda:None
                def test_method(worker):
                    self.stage(worker)
                    if worker.step["kind"]=="trial_site":
                        return dict(site=dict(width=300))
                    method=worker.step["method"]
                    return dict(trial=dict(method=method,success=method=="asp_mgm" and second,
                        cloud=dict(direct_percent=50,disparity={},intersection_m=dict(p95=1)),seconds=1))
                with patch.dict(STAGES,dict(trial_site=test_method,trial=test_method)):
                    ctx.run_pipeline()
                self.assertEqual(ctx.state["status"],"succeeded" if second else "failed",ctx.state.get("error"))
                self.assertEqual(len(ctx.state["completed"]),ctx.state["count"])
                self.assertIn("1/2" if second else "0/2",ctx.state["activity"])
                if not second:self.assertIn("窗口",ctx.state["error"])
                from planetary_workbench.stereo_trial import compare
                ranking=compare(ctx.state["completed"],{})
                self.assertEqual(ranking["method"],"asp_mgm" if second else None)

    def test_real_dispatch_keeps_trial_rankings_separate(self):
        from planetary_workbench.stereo_trial import current_site
        a,b=make()["pairs"]
        self.prepare(make([a,dict(b,backup_for=0)],trial=dict(zone="center",width_m=300,
                                                             methods=["asp_bm","asp_mgm"])))
        def trial(ctx):
            self.stage(ctx)
            n=ctx.step["pair"]["number"]
            if ctx.step["kind"]=="trial_site":
                return dict(site=dict(number=n))
            self.assertEqual(current_site(ctx)["number"],n)
            method=ctx.step["method"]
            good=(n==1)==(method=="asp_bm")
            cloud=dict(direct_percent=80 if good else 45,disparity={},intersection_m=dict(p95=1))
            return dict(trial=dict(success=True,seconds=2,method=method,cloud=cloud))
        with patch.dict(STAGES,dict(trial_site=trial,trial=trial)):
            self.run_and_check("succeeded")
        groups=pairs.trials(self.ctx.plan,self.ctx.state,{})["groups"]
        self.assertEqual([g["method"] for g in groups],["asp_bm","asp_mgm"])
        self.assertEqual(len(self.called),9)
        self.assertFalse(any(k.startswith("dem-") for k in self.called))

    def window_stage(self,worker):
        from planetary_workbench.stereo_trial import current_site
        self.stage(worker)
        step=worker.step
        number=step.get("pair",{}).get("number",1)
        zone=step["zone"]
        if step["kind"]=="trial_site":
            x=100*worker.opts["trial"]["zones"].index(zone)
            return dict(site=dict(extent=[x,0,x+100,100],zone=zone,number=number))
        site=current_site(worker)
        self.assertEqual((site["zone"],site["number"]),(zone,number))
        if step["kind"]=="bundle":
            return dict(extent=site["extent"])
        if worker.opts["bundle"]:
            parent=next(s for s in worker.state["completed"] if s["id"]==step["dependencies"][0])
            self.assertEqual(parent["result"]["extent"],site["extent"])
        method=step["method"]
        direct=70 if (method=="asp_bm")==bool(number==1) else 60
        return dict(trial=dict(success=True,seconds=1,method=method,
                    cloud=dict(direct_percent=direct,disparity={},intersection_m=dict(p95=1))))

    def test_single_pair_multi_window_dispatch_pauses_and_resumes_failed_site_only(self):
        opts=options(dict(mode="dem",resolution_m=5,auto_margin=80,image_ids=["a","b"],bundle=True,
                          trial=dict(zones=["center","dark","weak"],methods=["asp_bm","asp_mgm"])))
        self.prepare(opts)
        ctx=self.ctx
        ctx.inputs=lambda:None
        ctx.state.update(attempt=1,count=len(ctx.plan["steps"]))
        stages=dict.fromkeys(("trial","trial_site","bundle"),self.window_stage)
        self.broken={"trial-site-dark"}
        with patch.dict(STAGES,stages):
            ctx.run_pipeline()
            self.assertEqual(ctx.state["status"],"partial",ctx.state.get("error"))
            self.assertEqual(jobs.invalid_steps(ctx.run,ctx.state,ctx.plan),{})
            rows=pairs.trials(ctx.plan,ctx.state,{})
            self.assertEqual(rows["method"],"asp_bm")
            self.assertEqual(rows["usable"],2)
            self.assertEqual(rows["windows"][1]["status"],"failed")
            self.assertIn("window outside",rows["windows"][1]["reason"])
            self.assertNotIn("trial-asp_mgm-dark",self.called)
            preserved=list(ctx.state["completed"])
            self.called.clear()
            self.broken.clear()
            self.pause="trial-asp_mgm-dark"
            ctx.run_pipeline()
            self.assertEqual(ctx.state["status"],"paused")
            self.assertEqual(self.called,["trial-site-dark","bundle-dark","trial-asp_bm-dark",self.pause])
            self.called.clear()
            self.pause=None
            ctx.run_pipeline()
            self.assertEqual(ctx.state["status"],"succeeded",ctx.state.get("error"))
            self.assertEqual(self.called,["trial-asp_mgm-dark"])
            self.assertTrue(all(row in ctx.state["completed"] for row in preserved))
            self.assertEqual(jobs.invalid_steps(ctx.run,ctx.state,ctx.plan),{})
            self.assertEqual(pairs.trials(ctx.plan,ctx.state,{})["usable"],3)
            (ctx.run/"results"/"trial-site-center"/"file.tif").write_bytes(b"bad")
            self.assertEqual(set(jobs.invalid_steps(ctx.run,ctx.state,ctx.plan)),
                             {"trial-site-center","bundle-center","trial-asp_bm-center","trial-asp_mgm-center"})
            self.called.clear()
            ctx.run_pipeline()
            self.assertEqual(ctx.state["status"],"succeeded",ctx.state.get("error"))
            self.assertEqual(self.called,["trial-site-center","bundle-center","trial-asp_bm-center","trial-asp_mgm-center"])

    def test_multi_pair_window_failure_and_recovery_do_not_cross_cameras(self):
        a,b=make()["pairs"]
        self.prepare(make([a,dict(b,backup_for=0)],trial=dict(zones=["flat","steep","weak"],
                                                           methods=["asp_bm","asp_mgm"])))
        plan=self.ctx.plan
        groups=[s for s in plan["steps"] if s["kind"]=="trial"]
        self.assertEqual(len(groups),12)
        key=groups[0]["id"]
        self.broken={key}
        with patch.dict(STAGES,dict(trial_site=self.window_stage,trial=self.window_stage)):
            self.run_and_check("partial")
            data=pairs.trials(plan,self.ctx.state,{})["groups"]
            self.assertEqual([r["method"] for r in data],["asp_mgm","asp_mgm"])
            self.assertEqual(data[0]["windows"][0]["status"],"partial")
            self.assertEqual(data[1]["windows"][0]["status"],"ready")
            self.called.clear()
            self.broken.clear()
            self.run_and_check("succeeded")
            self.assertEqual(self.called,[key])
            data=pairs.trials(plan,self.ctx.state,{})["groups"]
            self.assertEqual([r["method"] for r in data],["asp_bm","asp_mgm"])

    def test_multi_window_fatal_source_change_interrupts_remaining_sites(self):
        self.prepare(make(trial=dict(zones=["weak","dark"],methods=["asp_bm"])))
        def damage(worker):
            self.called.append(worker.step["id"])
            Path(worker.plan["images"][0]["path"]).write_bytes(b"changed")
            raise ValidationError("outside")
        with patch.dict(STAGES,dict(trial_site=damage)),self.assertRaises(ValidationError):
            pairs.run(self.ctx)
        self.assertEqual(sum(k.startswith("trial-site") for k in self.called),1)

    def test_missing_requested_evidence_enables_backup_and_keeps_reason(self):
        a,b=make()["pairs"]
        self.prepare(make([a,dict(b,backup_for=0)],backup_limits=dict(min_direct=20)))
        self.ctx.plan["camera_review"]=dict(details=[dict(key="main"),dict(key="spare")],
            alternatives=[dict(key="main",critical_percent=20)],backups=[dict(primary="main",key="spare",
            replace_percent=80,remaining_loss=4,shared=["b"])])
        primary,backup=self.run_and_check("succeeded")
        self.assertIn("直接落点覆盖率未知",backup["trigger"])
        self.assertEqual(backup["status"],"succeeded")
        self.assertEqual(backup["backup_forecast"],dict(critical=20,replacement=80,remaining=4,shared=True))
        self.assertNotIn("backup_forecast",primary)

    def test_only_selected_retry_rebuilds_its_own_steps(self):
        self.broken={self.d1,self.s2}
        first,second=self.run_and_check("failed")
        self.assertEqual("failed",second["status"])
        self.broken.clear();self.called.clear()
        self.ctx.state.update(retry_pair=first["id"],pending_errors=self.ctx.state["branch_errors"])
        self.assertEqual(self.run_and_check("partial")[0]["status"],"succeeded")
        self.assertEqual(self.called,[self.d1])
        self.assertEqual(self.ctx.state["branch_errors"][self.s2],"window outside")

    def test_resume_during_targeted_retry_stays_on_that_pair(self):
        from types import SimpleNamespace
        from planetary_workbench.auditstate import atomic_json
        # Keep both production.lock and worker.lock under this temporary root.
        self.root=self.root/"runs"
        self.root.mkdir()
        for state in ("paused","cancelled","interrupted","failed"):
            with self.subTest(state=state):
                self.prepare(make())
                ctx=self.ctx
                ctx.plan.update(task_id=ctx.run.parent.name,revision=1)
                digest=fingerprint(ctx.plan)
                atomic_json(ctx.run/"snapshot.json",ctx.plan)
                ctx.state.update(hash=digest,count=len(ctx.plan["steps"]),revision=1,attempt=2,
                                 task_id=ctx.run.parent.name,id=ctx.run.name)
                self.broken={self.s1,self.s2}
                first,_=self.run_and_check("failed")
                self.broken.clear()
                ctx.state.update(retry_pair=first["id"],pending_errors=ctx.state["branch_errors"])
                self.pause=self.s1
                with self.assertRaises(Stop):
                    pairs.run(ctx)
                self.pause=None
                ctx.save(status=state)
                service=SimpleNamespace(_run=lambda *args:ctx.run,catalog=None,
                    dependencies=SimpleNamespace(report=lambda:{}),
                    _launch=lambda path,data,*args:ctx.state.update(data))
                with patch.object(jobs,"make_plan",return_value=dict(hash=digest,runnable=True)):
                    jobs.Production.control(service,"task","id","resume")
                self.called.clear()
                ctx.inputs=lambda:None
                ctx.run_pipeline()
                self.assertEqual(self.called,[self.s1,self.d1])
                self.assertEqual(ctx.state["status"],"partial")
                self.assertIsNone(ctx.state.get("retry_pair"))
                self.assertEqual(ctx.state["branch_errors"][self.s2],"window outside")

    def test_stop_before_final_worker_commit_retains_target(self):
        self.broken={self.s1,self.s2}
        first,_=self.run_and_check("failed")
        self.broken.clear()
        ctx=self.ctx
        ctx.state.update(attempt=2,count=len(ctx.plan["steps"]),retry_pair=first["id"],
                         pending_errors=ctx.state["branch_errors"])
        ctx.inputs=lambda:None
        def stop_at_commit(*args):
            if (ctx.run/"control.lock").exists():
                raise Stop("pause")
        ctx.poll=stop_at_commit
        ctx.run_pipeline()
        saved=jobs.document(ctx.run/"state.json")
        self.assertEqual(saved["status"],"paused")
        self.assertEqual(saved["retry_pair"],first["id"])
        self.assertEqual(saved["branch_errors"][self.s2],"window outside")
        self.assertIn(self.d1,[r["id"] for r in saved["completed"]])

    def test_terminal_worker_never_shows_a_running_pair(self):
        ctx=self.ctx
        ctx.state.update(active_step=self.s1,status="running")
        self.assertEqual(pairs.status(ctx.plan,ctx.state,{})[0]["status"],"running")
        for state in ("interrupted","failed"):
            ctx.state.update(status=state,error="worker stopped")
            first,other=pairs.status(ctx.plan,ctx.state,{})
            self.assertNotEqual(first["status"],"running")
            self.assertIn("worker stopped",first["message"])
            self.assertEqual(other["status"],"pending")

    def test_standby_distinguishes_failed_camera_and_stale_primary(self):
        a,b=make()["pairs"]
        self.prepare(make([a,dict(b,backup_for=0,backup_below=50)]))
        self.broken={"camera-01"}
        _,backup=self.run_and_check("partial")
        self.assertEqual(backup["status"],"standby")
        self.assertIn("window outside",backup["message"])
        ctx=self.ctx
        ctx.state["backup_spatial"][backup["id"]]=dict(satisfied=True)
        _,stale=pairs.status(ctx.plan,ctx.state,{self.d1:"changed"})
        self.assertNotIn("spatial",stale)
        self.assertIn("失效",stale["message"])

    def test_camera_failure_names_the_scene_and_recovers_only_its_pair(self):
        self.broken={"camera-01"}
        first,second=self.run_and_check("partial")
        self.assertEqual(first["status"],"succeeded")
        self.assertEqual(second["status"],"failed")
        self.assertIn(self.ctx.plan["steps"][0]["label"],second["message"])
        self.assertIn("window outside",second["message"])
        preserved=self.ctx.state["completed"][:]
        self.called.clear()
        self.broken.clear()
        self.ctx.state.update(retry_pair=second["id"],pending_errors=self.ctx.state["branch_errors"])
        self.run_and_check("succeeded")
        self.assertEqual(self.called,["camera-01",self.s2,self.d2])
        self.assertTrue(all(r in self.ctx.state["completed"] for r in preserved))

    def test_standby_threshold_and_primary_failure(self):
        a,b=make()["pairs"]
        for pct,failed,enabled in ((55,False,False),(55.01,False,True),(0,True,True)):
            self.prepare(make([a,dict(b,backup_for=0,backup_below=pct)]))
            self.broken={self.s1} if failed else set()
            rows=self.run_and_check("partial" if failed else "succeeded")
            self.assertEqual(rows[1]["status"],"succeeded" if enabled else "standby")
            self.assertEqual(rows[1]["coverage"],55 if enabled else None)
            self.assertEqual(len(self.ctx.state["standby"]),0 if enabled else 2)

    def test_pause_keeps_branch_and_checkpoint_key(self):
        self.pause=self.s2
        with self.assertRaises(Stop):
            pairs.run(self.ctx)
        self.assertEqual(self.ctx.state["checkpoint"]["step_id"],self.s2)
        self.assertEqual(set(self.ctx.state["branch_checkpoints"]),{self.s2})
        self.assertEqual(len(self.ctx.plan["images"]),3)
        self.pause=None;self.called.clear()
        self.run_and_check("succeeded")
        self.assertEqual(self.called,[self.s2,self.d2])
        self.assertFalse(self.ctx.state["branch_checkpoints"])

    def test_checkpoint_directories_and_bindings_independent(self):
        self.run_and_check("succeeded")
        keys=[]
        for i in (3,5):
            self.ctx.step=self.ctx.plan["steps"][i]
            self.ctx.branch=self.ctx.step["id"]
            keys.append(binding(self.ctx,["same"]))
            (_root(self.ctx,"stereo")/"tiny").write_text("checkpoint")
        self.assertNotEqual(*keys)
        clear(self.ctx,"stereo")
        self.assertTrue((self.ctx.run/"checkpoints"/self.s1/"tiny").is_file())
        self.assertFalse((self.ctx.run/"checkpoints"/self.s2).exists())

    def test_broken_output_invalidates_only_its_dependents(self):
        self.run_and_check("succeeded")
        bad=self.ctx.run/"results"/self.s1/"file.tif"
        bad.write_bytes(b"bad")
        invalid=jobs.invalid_steps(self.ctx.run,self.ctx.state,self.ctx.plan)
        self.assertEqual(set(invalid),{self.s1,self.d1})
        self.assertEqual(pairs.status(self.ctx.plan,self.ctx.state,invalid)[0]["status"],"invalid")
        self.called.clear()
        self.run_and_check("succeeded")
        self.assertEqual(self.called,[self.s1,self.d1])
        self.assertEqual(len(list((self.ctx.run/"superseded").glob("*/*/file.tif"))),2)
        self.called.clear()
        (self.ctx.run/"results"/"camera-02"/"file.tif").unlink()
        self.run_and_check("succeeded")
        self.assertEqual(self.called,["camera-02",self.s1,self.d1,self.s2,self.d2])

    def test_crash_after_rename_before_state_save(self):
        self.run_and_check("succeeded")
        self.ctx.state["completed"].pop()
        self.called.clear()
        self.run_and_check("succeeded")
        self.assertEqual(self.called,[])

    def test_invalid_adjustment_order_is_not_silently_applied(self):
        self.ctx.plan["camera_solution"]["updated"].reverse()
        with self.assertRaises(ValidationError):
            with pairs.view(self.ctx,self.ctx.plan["steps"][3]):
                self.fail("unexpected execution")
        self.assertEqual(self.ctx.opts["image_ids"],list("abc"))

