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

    def test_only_selected_retry_rebuilds_its_own_steps(self):
        self.broken={self.d1,self.s2}
        first,second=self.run_and_check("failed")
        self.assertEqual("failed",second["status"])
        self.broken.clear();self.called.clear()
        self.ctx.state.update(retry_pair=first["id"],pending_errors=self.ctx.state["branch_errors"])
        self.assertEqual(self.run_and_check("partial")[0]["status"],"succeeded")
        self.assertEqual(self.called,[self.d1])
        self.assertEqual(self.ctx.state["branch_errors"][self.s2],"window outside")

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

