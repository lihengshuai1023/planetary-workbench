"""Never promote failed pairs, inferred fills or a stale recipe into automatic production."""
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from planetary_workbench import compute_chain as chain,compute_queue as queue
from planetary_workbench.domain import ConflictError, ValidationError,validate_region
from planetary_workbench.production_grid import make_grid
from planetary_workbench.service import WorkbenchService
from test_production_rasters import REGION,AVAILABLE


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

    def test_fixed_sequence_all_settings_validated(self):
        with patch.object(chain,"stamp",return_value="stamp"):
            plan=chain.freeze(None,self.snap,self.recipe)
            self.assertEqual(plan["initial_modes"],[chain.DEM,chain.ORTHO,chain.DOM])
            self.assertEqual(plan["image_count"],3)
            self.assertGreater(plan["estimated_mib"],0)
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
        self.assertFalse(cfg.pop("seam_pairs"))
        self.assertFalse(cfg.pop("guard_edges"))
        self.assertFalse(cfg.pop("transition"))
        self.assertFalse(cfg.pop("halo_guard"))
        self.assertFalse(cfg.pop("seam_tone"))
        self.assertEqual(chain.validate_stage(stage),stage)
        cfg["transition"]=True
        with self.assertRaises(ValidationError):
            chain.validate_stage(stage)
        cfg["blend"]="adaptive"
        self.assertTrue(chain.validate_stage(stage)["settings"]["transition"])
        cfg["seam_tone"]=True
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
        rows[1]["result"]["raster"]["valid_pixels"]=0
        with self.assertRaises(ValidationError):
            chain.connect(case,self.state|dict(completed=rows),stage,0)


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
