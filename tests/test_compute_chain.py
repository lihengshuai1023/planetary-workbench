"""Never promote failed pairs, inferred fills or a stale recipe into automatic production."""
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from planetary_workbench import compute_chain as chain,compute_queue as queue
from planetary_workbench import compute_worker, height_native
from planetary_workbench.archive_files import attrs
from planetary_workbench.auditstate import atomic_json, fingerprint
from planetary_workbench.domain import ConflictError, ValidationError,validate_region
from planetary_workbench.production_grid import make_grid
from planetary_workbench.service import WorkbenchService
from test_production_rasters import REGION,AVAILABLE
from test_compute_recovery import HOST


@unittest.skipUnless(AVAILABLE,"geospatial libraries")
class ChainTest(unittest.TestCase):
    def setUp(self):
        self.images=[dict(size=20000,samples=240,lines=300,id=k) for k in "ABC"]
        region=validate_region(REGION)
        self.snap=dict(region=region,images=self.images,camera_solution=dict(binding="frozen"),
                       options=dict(mode="dem",pairs=[1,2]),grids=dict(output=make_grid(region,30)))
        self.recipe=chain.template(self.snap)
        self.state=dict(id="c"*32,status="succeeded")

    def test_camera_review_defaults_keep_model_together_without_overwriting_explicit_choices(self):
        model=dict(min_angle=13, pixel_sigma=.8, position_sigma=2., rmse=7.)
        src=self.snap|dict(camera_review=dict(options=model))
        terrain=chain.template(src)["stages"][0]["settings"]
        self.assertEqual([terrain[k] for k in ("min_angle","pixel_sigma","position_sigma","maximum_sigma")],
                         [13,.8,2.,7.])
        self.assertNotIn("fill_lola",terrain)
        for position in (None,1500.):
            model["position_sigma"]=position
            fields=chain.template(src)["stages"][0]["settings"]
            self.assertIsNone(fields["maximum_sigma"])
            self.assertEqual(fields["pixel_sigma"],self.recipe["stages"][0]["settings"]["pixel_sigma"])
        self.assertEqual(self.recipe["stages"][0]["settings"]["min_angle"],0.)

    def test_chain_stops_on_weak_support_without_counting_fills(self):
        from planetary_workbench.production_targets import support_goal,check
        opts=dict(dem_m=5,vertical_m=3,repeat=2,repeat_basis="disjoint",max_gap_m2=25,coverage=75)
        snap=dict(self.snap,options=dict(mode=chain.DEM),targets=dict(settings=opts,version=3),
                  steps=[dict(id="merged",kind="dem",label="融合")])
        rule=support_goal(snap)["support_goal"]
        self.assertEqual(rule,dict(basis="disjoint",repeat=2))
        pure=dict(area_pixels=100,valid_pixels=100,resolution_m=5,largest_gap_m2=0)
        f=dict(stereo=pure,histogram=dict(disjoint=[0,20,80],pairs=[0,0,100]))
        state=dict(self.state,completed=[dict(id="merged",result=dict(fusion=f,raster=pure))])
        def advance():
            chain.connect(snap,state,self.recipe["stages"][1],0)
        with self.assertRaisesRegex(ValidationError,"连续支撑缺口.*未核验"):
            advance()
        pure.update(support_gap=dict(rule,missing_pixels=20,largest_gap_m2=50))
        report=check(snap,state["completed"])["results"][0]
        self.assertEqual(report["largest_gap_m2"],0)
        self.assertEqual(report["largest_support_gap_m2"],50)
        self.assertFalse(report["gap_ok"])
        with self.assertRaisesRegex(ValidationError,"连续支撑缺口.*50"):
            advance()
        pure["support_gap"]["largest_gap_m2"]=25
        advance()
        opts["coverage"]=81
        with self.assertRaisesRegex(ValidationError,"互不共景.*80%"):
            advance()

    def test_follow_tile_size_frozen_at_final_resolution(self):
        snap=dict(self.snap,grids=dict(output=make_grid(self.snap["region"],30,tile_size=256)))
        stage=self.recipe["stages"][1]["settings"]
        stage.update(tile_size="parent",resolution_m=15)
        with patch.object(chain,"stamp",return_value="stamp"):
            plan=chain.freeze(None,snap,self.recipe)
            self.assertEqual(plan["stages"][1]["settings"]["tile_size"],512)
            stage["resolution_m"]=7.5
            self.assertEqual(chain.freeze(None,snap,self.recipe)["stages"][1]["settings"]["tile_size"],1024)
            self.assertEqual(stage["tile_size"],"parent")
            with self.assertRaises(ValidationError):
                chain.freeze(None,self.snap,self.recipe)

    def test_fixed_sequence_all_settings_validated(self):
        with patch.object(chain,"stamp",return_value="stamp"):
            plan=chain.freeze(None,self.snap,self.recipe)
            self.assertEqual(plan["initial_modes"],[chain.DEM,chain.ORTHO,chain.DOM])
            self.assertEqual(plan["image_count"],3)
            self.assertGreater(plan["estimated_mib"],0)
            self.assertEqual(plan["pause_before"],[])
            saved=chain.freeze(None,self.snap,dict(self.recipe,pause_before=[chain.DOM,chain.ORTHO]))
            self.assertEqual(saved["pause_before"],[chain.ORTHO,chain.DOM])
            for keys in (None,["other"],[chain.ORTHO,chain.ORTHO],chain.ORTHO):
                with self.assertRaises(ValidationError):
                    chain.freeze(None,self.snap,dict(self.recipe,pause_before=keys))
            for i,value in ((0,dict(pair_ids=["a"*16])),(0,dict(fill_lola=True)),(0,dict(min_points=-1)),
                            (1,dict(image_ids=["bad"])),(1,dict(surface="external")),(2,dict(balance=1)),
                            (2,dict(purpose="check"))):
                bad=deepcopy(self.recipe)
                bad["stages"][i]["settings"].update(value)
                with self.subTest(i=i,value=value),self.assertRaises(ValidationError):
                    chain.freeze(None,self.snap,bad)
            with self.assertRaises(ValidationError):
                chain.freeze(None,self.snap,self.recipe|dict(stages=self.recipe["stages"][1:]))
            with self.assertRaises(ValidationError):
                chain.freeze(None,self.snap,dict(self.recipe,coverage=float("nan")))

    def test_transition_is_explicit_and_legacy_recipe_still_loads(self):
        stage=self.recipe["stages"][-1]
        cfg=stage["settings"]
        self.assertFalse(cfg.pop("source_review"))
        self.assertFalse(cfg.pop("seam_pairs"))
        self.assertFalse(cfg.pop("guard_edges"))
        self.assertFalse(cfg.pop("transition"))
        self.assertFalse(cfg.pop("halo_guard"))
        self.assertFalse(cfg.pop("seam_tone"))
        self.assertFalse(cfg.pop("protect_peaks"))
        self.assertEqual(chain.validate_stage(stage),stage)
        cfg["transition"]=True
        with self.assertRaises(ValidationError):
            chain.validate_stage(stage)
        cfg["blend"]="adaptive"
        self.assertTrue(chain.validate_stage(stage)["settings"]["transition"])
        cfg["protect_peaks"]=True
        with self.assertRaises(ValidationError):
            chain.validate_stage(stage)
        cfg["seam_tone"]=True
        self.assertTrue(chain.validate_stage(stage)["settings"]["protect_peaks"])
        cfg.pop("protect_peaks")
        self.assertTrue(chain.validate_stage(stage)["settings"]["seam_tone"])
        cfg["halo_guard"]=True
        with self.assertRaises(ValidationError):
            chain.validate_stage(stage)
        cfg.pop("seam_tone")
        self.assertTrue(chain.validate_stage(stage)["settings"]["halo_guard"])
        with self.assertRaises(ValidationError):
            chain.validate_stage(dict(stage,settings=dict(cfg,transition=False)))
        cfg["seam_pairs"]=True
        self.assertTrue(chain.validate_stage(stage)["settings"]["seam_pairs"])
        cfg["guard_edges"]=True
        self.assertTrue(chain.validate_stage(stage)["settings"]["guard_edges"])

    def test_one_ortho_cannot_preapprove_a_two_image_seam_review(self):
        snap=dict(self.snap,options=dict(mode="ortho"),images=self.images[:1])
        recipe=chain.template(snap)
        recipe["stages"][0]["settings"].update(blend="adaptive",seam_pairs=True)
        with self.assertRaisesRegex(ValidationError,"至少需要两景"):
            chain.freeze(None,snap,recipe)

    def test_sun_requires_matching_ortho_evidence(self):
        with patch.object(chain,"stamp",return_value="stamp"):
            before=chain.freeze(None,self.snap,self.recipe)
            self.recipe["stages"][2]["settings"]["sun_guided"]=True
            with self.assertRaises(ValidationError):
                chain.freeze(None,self.snap,self.recipe)
            for distance in [10,19000]:
                self.recipe["stages"][1]["settings"]["sun_m"]=distance
                with self.assertRaises(ValidationError):
                    chain.freeze(None,self.snap,self.recipe)
            self.recipe["stages"][1]["settings"]["sun_m"]=450
            now=chain.freeze(None,self.snap,self.recipe)
            self.assertGreaterEqual(now["estimated_mib"],before["estimated_mib"])
            self.assertTrue(now["stages"][2]["settings"]["sun_guided"])
            # Old queues never requested solar data.
            self.recipe["stages"][2]["settings"].pop("sun_guided")
            self.recipe["stages"][1]["settings"].pop("sun_m")
            chain.freeze(None,self.snap,self.recipe)

    def test_no_backfill_or_arbitrary_source_handoff(self):
        summit=dict(kind="dem",id="merged",result=dict(raster=dict(valid_pixels=100,coverage_percent=100),
                    fusion=dict(stereo=dict(valid_pixels=33,coverage_percent=33))))
        state=self.state|dict(completed=[summit])
        snap=self.snap|dict(options={"mode":chain.DEM})
        stage=self.recipe["stages"][1]
        opts=chain.connect(snap,state,stage,33)
        self.assertEqual(opts["image_ids"],["A","B","C"])
        self.assertEqual(opts["parent_id"],state["id"])
        for change,minimum in (({},34),(dict(status="partial"),1)):
            with self.assertRaises(ValidationError):
                chain.connect(snap,state|change,stage,minimum)
        summit["result"]["fusion"]["stereo"].update(area_pixels=100000001,valid_pixels=100000000,coverage_percent=100.)
        with self.assertRaises(ValidationError):
            chain.connect(snap,state,stage,100)
        summit["result"]["fusion"]["stereo"]["valid_pixels"]=0
        with self.assertRaises(ValidationError):
            chain.connect(snap,state,stage,0)

    def test_report_pure_coverage_and_minimum_without_counting_fill(self):
        pure=dict(valid_pixels=167897,area_pixels=299750,coverage_percent=56.01234)
        record=dict(id="merged",result=dict(fusion=dict(stereo=pure),raster=dict(
            valid_pixels=167920,area_pixels=299750,coverage_percent=56.02002)))
        snap=self.snap|dict(options={"mode":chain.DEM})
        resolve=lambda p:chain.connect(snap,dict(self.state,completed=[record]),self.recipe["stages"][1],p)
        self.assertEqual(resolve(56.01234)["image_ids"],["A","B","C"])
        with self.assertRaises(ValidationError) as ctx:
            resolve(56.02002)
        for text in ("167897", "299750", "56.01234", "56.02002", "补缺"):
            self.assertIn(text,str(ctx.exception))
        pure.update(valid_pixels=100000000,area_pixels=100000001,coverage_percent=100.)
        with self.assertRaisesRegex(ValidationError,"99[.]999999"):
            resolve(100)
        for invalid in (dict(valid_pixels=True),dict(valid_pixels=-1),dict(area_pixels=0),
                        dict(area_pixels=1),dict(area_pixels=True),dict(area_pixels=float("nan"))):
            record["result"]["fusion"]["stereo"]=dict(pure,**invalid)
            with self.assertRaises(ValidationError):
                resolve(0)

    def test_actual_stereo_and_ortho_outputs_only(self):
        rows=[dict(id="0"*16,status="succeeded"),dict(id="1"*16,status="standby")]
        with patch("planetary_workbench.production_pairs.status",return_value=rows):
            stage=self.recipe["stages"][0]
            self.assertEqual(chain.connect(self.snap,self.state,stage,0)["pair_ids"],["0"*16])
            rows[-1]["status"]="failed"
            with self.assertRaises(ValidationError):
                chain.connect(self.snap,self.state,stage,0)
        case=self.snap|dict(options=dict(mode=chain.ORTHO))
        rows=[dict(kind="ortho",id="ortho-"+str(i),result=dict(raster=dict(valid_pixels=i))) for i in (1,2)]
        stage=self.recipe["stages"][-1]
        opts=chain.connect(case,self.state|dict(completed=rows),stage,0)
        self.assertEqual(opts["ortho_ids"],["ortho-1","ortho-2"])
        with self.assertRaises(ValidationError):
            chain.connect(dict(case,steps=[None]),dict(self.state,completed=rows),stage,0)
        rows[1]["result"]["raster"]["valid_pixels"]=0
        with self.assertRaises(ValidationError):
            chain.connect(case,self.state|dict(completed=rows),stage,0)

    def test_standby_pair_does_not_require_an_output(self):
        steps=[]
        for digit in "01":
            pair=dict(id=digit*16,sensor="nac",observations=["A",digit])
            if digit=="1":
                pair["backup_for"]="0"*16
            steps.extend([dict(id="stereo-"+digit,kind="stereo",pair=pair,dependencies=[]),
                          dict(id="dem-"+digit,kind="dem",pair=pair,dependencies=["stereo-"+digit])])
        snap=dict(self.snap,steps=steps)
        state=dict(self.state,completed=[dict(s,result={}) for s in steps[:2]],standby=["stereo-1","dem-1"])
        self.assertTrue(chain.engine.complete_production(snap,state,4))
        for run,unused in ((2,3),(3,2)):
            mixed=dict(state,completed=state["completed"]+[steps[run]],standby=[steps[unused]["id"]])
            self.assertFalse(chain.engine.complete_production(snap,mixed,4))
        previous=dict(id="bundle-1",kind="bundle",pair=steps[2]["pair"],dependencies=[])
        saved=dict(state,completed=state["completed"]+[previous])
        self.assertTrue(chain.engine.complete_production(dict(snap,steps=[previous,*steps]),saved,5))
        opts=chain.connect(snap,state,self.recipe["stages"][0],0)
        self.assertEqual(opts["pair_ids"],["0"*16])
        trial=dict(snap,options=dict(snap["options"],trial={"methods":["test"]}))
        self.assertEqual(chain.choices(trial),[])


class ChildPlanning(unittest.TestCase):
    """Real queue, approvals, source reports and derived plan. Never start a worker."""
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        svc=self.svc=WorkbenchService(self.root/"state")
        self.q=svc.compute
        self.q.ensure=lambda:None
        self.loop=compute_worker.Dispatcher(self.q)
        self.tid=svc.store.create_task({"name":"接续来源"})["id"]
        self.tool=self.root/"bin/python"
        self.tool.parent.mkdir()
        self.tool.write_bytes(b"fixture")
        self.tool.chmod(0o755)
        self.report=dict(selected_prefix=str(self.root),packages=[],auxiliary=[])
        svc.dependencies.report=lambda:self.report
        capacity=patch.object(chain.res,"capacity",return_value=HOST)
        capacity.start()
        self.addCleanup(capacity.stop)
        images,steps=[],[]
        for i in range(2):
            src=self.root/f"input-{i}.cub"
            src.write_bytes(b"image")
            images.append(dict(id=str(i),path=str(src),attrs=attrs(src.stat()),size=5,
                               product_id=f"image{i}",sensor="nac",unit="iof",observation=f"scene-{i}"))
            steps.append(dict(id=f"ortho-{i+1}",kind="ortho",label=f"正射 {i}",index=i,dependencies=[]))
        snap=dict(task_id=self.tid,revision=1,options=dict(mode="ortho"),region=None,images=images,
                  grids=dict(output=dict(width=128,height=128,resolution_m=2)),steps=steps)
        token=fingerprint(snap)
        spec=dict(cpu=1,gpu=False,ram_mib=2048,scratch_mib=512)
        info=dict(title="正射",engine="production",mode="ortho",minimum=spec,token=token,shared=True,revision=1,steps=2)
        with self.q.write() as db:
            self.key=queue.create(db,self.tid,info,dict(options=snap["options"],hash=token),spec,1)["id"]
        parent=dict(hash=token,snapshot=snap,runnable=True)
        with patch.object(svc.production,"plan",return_value=parent):
            opts=dict(id=self.key)
            opts["recipe"]=self.q.request(self.tid,"chain_defaults",opts)["defaults"]
            opts["hash"]=self.q.request(self.tid,"chain_check",opts)["hash"]
            approval=self.q.request(self.tid,"chain_save",opts)["chain_approval"]
        self.q.update(self.tid,dict(action="start",id=self.key,chain_approval=approval))
        claimed=self.loop.admit(HOST)
        self.running_stamp=queue.order_stamp(claimed)
        self.run=self.q.root/"production"/self.tid/claimed["run_id"]
        self.state=dict(hash=token,id=claimed["run_id"],task_id=self.tid,compute=claimed["allocation"],
                        status="succeeded",completed=[],count=2,input_hashes={},revision=1)
        for step in steps:
            folder=self.run/"results"/step["id"]
            folder.mkdir(parents=True)
            path=folder/"product.tif"
            path.write_bytes(b"raster")
            file=dict(role="product",name=path.name,size=6,attrs=attrs(path.stat()),sha256=chain.production.digest(path))
            rec=dict(step,plan_hash=token,inputs={},parents={},files=[file],
                     result=dict(unit="iof",surface="DEM",raster=dict(valid_pixels=100)))
            self.state["completed"].append(rec)
            atomic_json(folder/"step.json",rec)
        atomic_json(self.run/"snapshot.json",snap)
        self.write()
        self.loop.inspect(claimed)
        self.job=self.row()
        self.assertEqual(self.job["status"],"linking")

    def write(self):
        atomic_json(self.run/"state.json",self.state)

    def row(self,key=None):
        with self.q.store.connection() as db:
            return queue.entry(db,key or self.key,True)

    def test_block_retry_hold_restart_and_cancel_keep_one_correct_child(self):
        with patch.object(self.svc.production,"plan",side_effect=ValidationError("空间不足")):
            chain.advance(self.q,self.job)
        self.assertIn("空间不足",self.row()["message"])
        self.q.update(self.tid,dict(action="continue",id=self.key))
        link=self.row()
        chain.advance(self.q,self.job)  # A late reply from before the retry is no longer the current request.
        self.assertEqual(self.row(),link)
        chain.advance(self.q,link)
        chain.advance(self.q,link)
        parent=self.row()
        key=parent["successor"]
        child=self.row(key)
        self.assertEqual((parent["status"],child["status"],child["precursor"]),("succeeded","ready",self.key))
        with self.assertRaisesRegex(ConflictError,"下一阶段已加入队列"):
            self.q.update(self.tid,dict(id=self.key,action="cancel",order_stamp=self.running_stamp))
        opts=child["payload"]["options"]
        self.assertEqual((opts["parent_id"],opts["ortho_ids"]),(self.run.name,["ortho-1","ortho-2"]))
        with self.assertRaises(ConflictError):
            self.q.batch(self.tid,dict(action="hold",ids=[key,self.key]))
        self.assertEqual(self.row(key)["status"],"ready")
        self.q.batch(self.tid,dict(action="hold",ids=[key]))
        self.assertIsNone(self.loop.admit(HOST))
        self.q.batch(self.tid,dict(action="start",ids=[key]))
        first=self.loop.admit(HOST)
        self.loop.release_if_stopped(first,ValidationError("模拟启动失败"))
        self.q.update(self.tid,dict(action="retry",id=key))
        second=self.loop.admit(HOST)
        with self.assertRaises(ConflictError):
            self.q.update(self.tid,dict(action="cancel",id=key,attempt=first["attempts"]))
        self.q.update(self.tid,dict(action="cancel",id=key,attempt=second["attempts"]))
        self.assertTrue(self.loop.release_if_stopped(second))
        self.assertEqual(self.row(key)["status"],"cancelled")
        self.assertEqual(self.row(),parent)
        with self.q.store.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM compute_orders").fetchone()[0],2)
            self.assertEqual(db.execute("SELECT count(*) FROM compute_inputs WHERE order_id=?",(key,)).fetchone()[0],2)

    def test_missing_planned_ortho_does_not_silently_shrink_fusion(self):
        self.state["completed"].pop()
        self.write()
        with self.assertRaises(ValidationError):
            chain.prepare_child(self.q,self.job)

    def test_stop_confirmation_crossing_completion_applies_only_to_same_automatic_link(self):
        stop=dict(id=self.key,attempt=self.job["attempts"],order_stamp=self.running_stamp)
        with self.assertRaises(ConflictError):
            self.q.update(self.tid,dict(stop,action="cancel",order_stamp="another-ticket"))
        self.q.update(self.tid,dict(stop,action="pause"))
        chain.advance(self.q,self.job)
        self.assertEqual(self.row()["status"],"blocked")
        self.q.update(self.tid,dict(id=self.key,action="continue"))
        with self.assertRaises(ConflictError):
            self.q.update(self.tid,dict(stop,action="cancel"))
        self.assertEqual(self.row()["status"],"linking")

    def test_cancel_from_running_dialog_wins_if_link_not_yet_committed(self):
        self.during_plan(lambda:self.q.update(self.tid,dict(id=self.key,action="cancel",
                         attempt=self.job["attempts"],order_stamp=self.running_stamp)))
        parent=self.row()
        self.assertEqual(parent["status"],"succeeded")
        self.assertNotIn("successor",parent)
        self.assertIsNone(self.loop.admit(HOST))

    def test_cancel_a_paused_link_keeps_the_completed_parent_only(self):
        self.q.update(self.tid,dict(id=self.key,action="pause",order_stamp=queue.order_stamp(self.job)))
        self.q.update(self.tid,dict(id=self.key,action="cancel",order_stamp=queue.order_stamp(self.row())))
        chain.advance(self.q,self.job)
        self.assertEqual(self.row()["status"],"succeeded")
        self.assertNotIn("successor",self.row())
        self.assertTrue((self.run/"results"/"ortho-1"/"product.tif").is_file())
        with self.assertRaises(ConflictError):
            self.q.update(self.tid,dict(id=self.key,action="continue"))

    def test_link_rechecks_branch_state_after_restart(self):
        for change in (dict(branch_errors={"ortho-1":"failed"}),dict(standby=["ortho-1"])):
            with self.subTest(change=change):
                atomic_json(self.run/"state.json",dict(self.state,**change))
                with self.assertRaises(ValidationError):
                    chain.prepare_child(self.q,self.job)

    def test_inconsistent_branch_state_during_planning_blocks_automatic_launch(self):
        self.during_plan(lambda:atomic_json(self.run/"state.json",dict(self.state,branch_errors={"ortho-2":"失败"})))
        self.assertEqual(self.row()["status"],"blocked")
        self.assertNotIn("successor",self.row())

    def test_failed_binding_check_is_read_only(self):
        self.state["compute"]["id"]="other-order"
        self.write()
        with self.assertRaises(ConflictError):
            chain.prepare_child(self.q,self.job)
        self.state["status"]="running"
        self.write()
        with self.assertRaises(ConflictError):
            chain.prepare_child(self.q,self.job)
        self.assertEqual(chain.production.document(self.run/"state.json"),self.state)

    def during_plan(self,change):
        original=self.svc.production.plan
        def build(tid,opts):
            self.svc.production.plan=original
            change()
            return original(tid,opts)
        self.svc.production.plan=build
        chain.advance(self.q,self.job)

    def test_task_saved_during_planning_is_not_approved_by_old_chain(self):
        self.during_plan(lambda:self.q.store.update_task(self.tid,dict(task=dict(name="新版本"),revision=1,bounds=None)))
        self.assertEqual(self.row()["status"],"blocked")

    def test_tool_replaced_during_planning(self):
        self.during_plan(lambda:self.tool.write_bytes(b"new version"))
        self.assertEqual(self.row()["status"],"blocked")

    def test_run_taken_over_while_planning(self):
        def reassign():
            self.state["compute"]["ticket"]="another-ticket"
            self.write()
        self.during_plan(reassign)
        self.assertEqual(self.row()["status"],"blocked")
        self.assertEqual(chain.production.document(self.run/"state.json"),self.state)

    def test_changed_source_after_freeze_never_becomes_a_child(self):
        (self.root/"input-1.cub").write_bytes(b"other")
        chain.advance(self.q,self.job)
        parent=self.row()
        self.assertEqual(parent["status"],"blocked")
        self.assertNotIn("successor",parent)

    def test_validity_report_changed_during_planning(self):
        def swap():
            first=self.state["completed"][0]
            first["result"]["raster"]["valid_pixels"]=0
            atomic_json(self.run/"results"/first["id"]/"step.json",first)
            self.write()
        self.during_plan(swap)
        self.assertEqual(self.row()["status"],"blocked")

    def test_cancel_and_remove_during_planning_does_not_abort_dispatch(self):
        def stop():
            for action in ("cancel","remove"):
                self.q.update(self.tid,dict(id=self.key,action=action))
        self.during_plan(stop)
        with self.q.store.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM compute_orders").fetchone()[0],0)

    def test_stamp_matches_tool_availability_and_fusion_camera_runtime(self):
        self.tool.chmod(0o644)
        with self.assertRaises(ValidationError):
            chain.stamp(self.svc,[chain.DOM])
        self.tool.chmod(0o755)
        for tool in ("mapproject_single","campt"):
            path=self.tool.parent/tool
            path.write_bytes(b"fixture")
            path.chmod(0o755)
        # Ordinary final ortho does not require the optional tracing environment.
        basic=chain.stamp(self.svc,[chain.ORTHO])
        self.assertTrue(basic)
        self.report["auxiliary"]=[dict(name="ISISDATA",path=str(self.root))]
        for name in ("bin/getsn","include/isis/Camera.h","include/asp/IsisIO/IsisCameraModel.h",
                     "include/vw/Camera/CameraModel.h",*(f"lib/lib{k}.so" for k in height_native.LIBS)):
            path=self.root/name
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_bytes(b"fixture")
        with patch("planetary_workbench.camera_native.shutil.which",return_value=str(self.tool)):
            before=chain.stamp(self.svc,[chain.DEM])
            traced=chain.stamp(self.svc,[chain.ORTHO],trace=True)
            (self.root/"lib/libAspCamera.so").write_bytes(b"new version")
            self.assertNotEqual(before,chain.stamp(self.svc,[chain.DEM]))
            self.assertNotEqual(traced,chain.stamp(self.svc,[chain.ORTHO],trace=True))


class HandoffTest(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.q=WorkbenchService(Path(tmp.name)).compute
        self.tid=self.q.store.create_task(dict(name="接续版本"))["id"]
        self.spec=dict(ram_mib=512,scratch_mib=1,gpu=False,cpu=1)
        self.info=dict(engine="production",mode=chain.ORTHO,minimum=self.spec,token="1"*64,revision=1)
        with self.q.write() as db:
            job=queue.create(db,self.tid,self.info,{},self.spec,1)
            self.job=queue.save(db,job,status="linking",chain=dict(stages=[]))
            self.assertTrue(queue.pending(db,self.tid))

    def test_review_checkpoint_survives_replay_and_refuses_bulk_start(self):
        with self.q.write() as db:
            queue.save(db,self.job,chain=dict(stages=[],pause_before=[chain.ORTHO]),run_id="a"*32)
        deferred=(dict(self.info,token="2"*64),{"hash":"2"*64},dict(precursor=self.job["id"]))
        with patch.object(chain,"prepare_child",return_value=deferred):
            chain.advance(self.q,self.job)
            chain.advance(self.q,self.job)
        with self.q.store.connection() as db:
            first=queue.entry(db,self.job["id"])
            child=queue.entry(db,first["successor"])
            self.assertEqual((child["status"],child["review_source"]),("held","a"*32))
            self.assertTrue(child["manual_review"])
        with patch.object(self.q,"ensure") as ensure:
            with self.assertRaises(ConflictError):
                self.q.batch(self.tid,dict(action="start",ids=[child["id"]]))
            ensure.assert_not_called()
            with self.assertRaisesRegex(ConflictError,"复核设置已变化"):
                self.q.update(self.tid,dict(action="start",id=child["id"]))
            active=self.q.update(self.tid,dict(action="start",id=child["id"],
                                               chain_approval=queue.public(child)["chain_approval"]))
            self.assertEqual(active["status"],"ready")
            self.assertFalse(active["manual_review"])
            ensure.assert_called_once()
            # Before launch, deferring an individually reviewed stage must not
            # silently turn it into a regular bulk-start candidate.
            self.q.batch(self.tid,dict(action="hold",ids=[child["id"]]))
            with self.assertRaises(ConflictError):
                self.q.batch(self.tid,dict(action="start",ids=[child["id"]]))
            with self.q.store.connection() as db:
                self.assertTrue(queue.entry(db,child["id"])["manual_review"])

    def test_changing_a_review_point_invalidates_an_open_confirmation(self):
        with self.q.write() as db:
            old=queue.save(db,self.job,status="held",chain=dict(stages=[],pause_before=[chain.DOM]))
            token=queue.public(old)["chain_approval"]
            changed=queue.save(db,old,chain=dict(stages=[],pause_before=[]))
            current=queue.public(changed)["chain_approval"]
        key=changed["id"]
        with patch.object(self.q,"ensure") as ensure:
            with self.assertRaisesRegex(ConflictError,"复核设置已变化"):
                self.q.batch(self.tid,dict(action="start",ids=[key],chains={key:token}))
            with self.assertRaisesRegex(ConflictError,"复核设置已变化"):
                self.q.update(self.tid,dict(action="start",id=key,chain_approval=token))
            ensure.assert_not_called()
            self.q.batch(self.tid,dict(action="start",ids=[key],chains={key:current}))
            ensure.assert_called_once()

    def test_clear_must_match_reviewed_chain(self):
        key=self.job["id"]
        with self.q.write() as db:
            before=queue.public(queue.save(db,self.job,status="held"))["chain_approval"]
            latest=queue.public(queue.save(db,self.job,status="held",chain=dict(stages=[],pause_before=[chain.ORTHO])))
        with self.assertRaisesRegex(ConflictError,"接续设置已变化"):
            chain.configure(self.q,self.tid,"chain_clear",dict(id=key,prior=before))
        result=chain.configure(self.q,self.tid,"chain_clear",dict(id=key,prior=latest["chain_approval"]))
        self.assertFalse(result.get("chain"))

    def test_one_successor_even_if_replayed_after_restart(self):
        deferred=(dict(self.info,token="2"*64),{"hash":"2"*64},dict(precursor=self.job["id"]))
        with patch.object(chain,"prepare_child",return_value=deferred):
            chain.advance(self.q,self.job)
            chain.advance(self.q,self.job)
        with self.q.store.connection() as db:
            first=queue.entry(db,self.job["id"])
            child=queue.entry(db,first["successor"])
            self.assertEqual(first["status"],"succeeded")
            self.assertEqual((child["status"],child["precursor"]),("ready",first["id"]))
            self.assertEqual(db.execute("SELECT count(*) FROM compute_orders").fetchone()[0],2)

    def test_cancel_during_handoff_and_frozen_source_failure(self):
        with patch.object(chain,"prepare_child",side_effect=ConflictError("版本变化")):
            chain.advance(self.q,self.job)
        with self.q.store.connection() as db:
            self.assertEqual(queue.entry(db,self.job["id"])["status"],"blocked")
        with patch.object(self.q,"ensure"):
            self.q.update(self.tid,dict(action="continue",id=self.job["id"]))
            self.q.update(self.tid,dict(action="cancel",id=self.job["id"]))
        with patch.object(chain,"prepare_child",return_value=(self.info,{},{}) ):
            chain.advance(self.q,self.job)
        with self.q.store.connection() as db:
            self.assertEqual(queue.entry(db,self.job["id"])["status"],"succeeded")
            self.assertFalse(queue.pending(db,self.tid))
            self.assertEqual(db.execute("SELECT count(*) FROM compute_orders").fetchone()[0],1)
