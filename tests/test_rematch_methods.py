"""Small frozen-plan tests. No real tasks, cameras, command executions or network."""
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from planetary_workbench import custom_library, height_check, production
from planetary_workbench import production_derived as derived, production_rematch as rem
from planetary_workbench import rematch_methods, stereo_custom
from planetary_workbench.archive_files import attrs
from planetary_workbench.domain import ValidationError
from planetary_workbench.store import TaskStore


class LocalMethods(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path=Path(temp.name)
        self.catalog=SimpleNamespace(store=TaskStore(self.path/"db"))
        self.op=dict(id="a"*32,hash="b"*64,pair="c"*16,margin=64,window=[450,101,8,9],
                     strategy="holes",method="map_bm",map_spacing_m=2.)
        self.grid=dict(width=1600,height=900,resolution_m=2.,extent=[0.,0.,3200.,1800.],proj="moon",
                       mask=dict(type="Polygon",coordinates=[[[0,0],[3200,0],[3200,1800],[0,1800],[0,0]]]))
        self.image=[dict(id=str(i),size=100,lines=80,samples=100,product_id=str(i),camera_sha256="verified")
                    for i in range(3)]
        ref=self.path/"地形样本.tif"
        ref.write_bytes(b"fixture")
        self.ref=dict(id="surface",name=ref.name,attrs=attrs(ref.stat()),path=str(ref),
                      size=ref.stat().st_size,height_reference="sphere_1737400")
        self.base=dict(mode=derived.TERRAIN,parent_id="8"*32,pair_ids=[self.op["pair"]])

    def build(self,op=None,prior=None):
        opts=derived.options(dict(self.base,rematch=op or self.op))
        plan=dict(options=opts,images=self.image,grids=dict(output=self.grid),reference=prior,
                  groups=[dict(number=1,id=self.op["pair"],indices=[2,0])],geometry={},
                  camera_solution=dict(binding={},surface={},updated=[dict(image_id=v["id"]) for v in self.image]),
                  warnings=[],estimate=0,algorithm={})
        old=dict(plan,options=derived.options(self.base))
        link=dict(id=self.op["id"],files=[])
        with patch.object(rem,"_base",return_value=(old,link)),patch.object(production,"directory"), \
             patch.object(production,"read_status",return_value=dict(completed=[])), \
             patch.object(derived,"resolve_reference",return_value=self.ref):
            rem.prepare(self.path,{"id":"t"},opts,plan,catalog=self.catalog)
        plan["steps"]=derived.steps(plan)
        return plan

    def context(self,plan):
        calls=[]
        def command(*args):
            calls.append(args)
            if args[0]=="python":
                self.assertTrue(args[-1].endswith("map_headers.py"))
                (self.path/"headers.json").write_text((self.path/"mapping.json").read_text())
        return SimpleNamespace(plan=plan,opts=plan["options"],grid=self.grid,step=plan["steps"][0],work=self.path,
             input=lambda v,n:calls.append((v["id"],n)),command=command,deliver=lambda *args:None,
             copy=lambda src,name,sha:shutil.copyfile(src,self.path/name),calls=calls)

    def test_method_specific_keys_and_limits(self):
        for raw in (dict(self.op,method="asp_bm"),dict(self.op,map_spacing_m=0),dict(self.op,map_spacing_m=True),
                    dict(self.op,custom_match={}),dict(self.op,method="custom"),dict(self.op,reference="/tmp/ref.tif")):
            with self.subTest(raw=raw),self.assertRaises(ValidationError):
                rem.settings(raw,derived.TERRAIN)
        with self.assertRaisesRegex(ValidationError,"预投影网格过大"):
            self.build(dict(self.op,method="map_mgm",strategy="full",map_spacing_m=.1))
        with self.assertRaisesRegex(ValidationError,"地形不一致"):
            self.build(prior=dict(self.ref,attrs=[]))

    def test_projection_does_not_enable_reference_filling(self):
        plan=self.build()
        self.assertIsNone(plan["reference"])
        self.assertFalse(plan["options"]["use_lola"])
        self.assertEqual(plan["steps"][0]["tools"],["mapproject_single","stereo","python"])
        change=plan["rematch"]
        self.assertEqual(change["projection"]["grid"]["width"],8+2*(rem.HALO+64))
        self.assertNotIn("path",json.dumps(change["history"]))
        evidence=dict(kind="rdr",declared=False,unflagged=False)
        reasons=height_check._lineage(None,dict(options={},rematch=change),evidence)
        self.assertTrue(any("预投影" in t for t in reasons))
        ctx=SimpleNamespace(plan=dict(plan,upstream={}),sources=[],state=dict(input_hashes={}),run=None,poll=None)
        with patch.object(derived,"verify_parent"):
            derived.prepare(ctx)
            derived.prepare(ctx)
        self.assertEqual(ctx.sources,[self.ref])
        self.assertIn("base_version",ctx.state["input_hashes"])
        self.assertGreater(plan["estimate"],self.native()["estimate"])
        output=self.build(prior=dict(self.ref,reference_sha256="trusted"))
        self.assertIs(output["rematch"]["projection"]["reference"],output["reference"])
        rematch_methods.verify(plan,False,None)
        Path(self.ref["path"]).write_bytes(b"changed-reference")
        with self.assertRaises(ValidationError):
            rematch_methods.verify(plan,False,None)

    def native(self):
        return self.build(dict({k:v for k,v in self.op.items() if k!="map_spacing_m"},method="asp_bm"))

    def test_local_projection_preserves_full_validation_grid_and_one_camera_prefix(self):
        for translated in (True,False):
            plan=self.build(dict(self.op,method="map_mgm"))
            ctx=self.context(plan)
            if translated:
                for ref in plan["camera_solution"]["updated"]:
                    name=self.path/(ref["image_id"]+".adjust")
                    name.write_text("0 0 0 1 0 0 0")
                    ref.update(correction="asp_translation",adjust_path=str(name),
                               adjustment=dict(translation_m=[0.,0.,0.],sha256=production.digest(name)))
            with patch("planetary_workbench.height_solution.verify_adjustment",side_effect=lambda path,ref:path), \
                 patch("planetary_workbench.production_tools._validate",return_value={}) as validate, \
                 patch("planetary_workbench.production_checkpoints.run_stereo",return_value=0) as run:
                out=rem.execute(ctx)
            self.assertEqual(ctx.calls[:3],[("2","left.cub"),("0","right.cub"),("surface","terrain.tif")])
            self.assertEqual([row[0] for row in ctx.calls[3:]],["mapproject_single","mapproject_single","python"])
            self.assertEqual(run.call_args.args[1],"parallel_stereo")
            args=run.call_args.args[2]
            self.assertEqual(args[-6:],["mleft.tif","mright.tif","left.cub","right.cub","pair/run","terrain.tif"])
            self.assertEqual(args[args.index("--alignment-method")+1],"none")
            for argv in [ctx.calls[3],ctx.calls[4],args]:
                self.assertEqual(argv.count("--bundle-adjust-prefix"),int(translated))
            self.assertEqual(out["mapping"]["bundle"],translated)
            self.assertIs(validate.call_args.kwargs["grid"],self.grid)
            self.assertLess(out["mapping"]["grid"]["width"],self.grid["width"])
            plan["rematch"]["projection"]["grid"]["width"]+=1
            with self.assertRaisesRegex(ValidationError,"冻结方案"):
                rem._Pair(ctx)

    def test_registered_matcher_only_and_unchanged_program(self):
        spec=stereo_custom.example(self.path)
        spec.update(python=sys.executable,prefix="")
        custom_library.save(self.catalog.store,dict(spec=spec,replace=True))
        d=stereo_custom.available(self.catalog.store,"")[0]
        raw=dict(name=d["name"],spec_id=d["spec_id"],lr_px=1.5,params={"RADIUS":"48"})
        op=dict({k:v for k,v in self.op.items() if k!="map_spacing_m"},method="custom",custom_match=raw)
        with patch("planetary_workbench.command_jobs.CommandJobs.disabled_reason",return_value=""):
            plan=self.build(op)
            with self.assertRaisesRegex(ValidationError,"变化"):
                self.build(dict(op,custom_match=dict(raw,spec_id="0"*64)))
        self.assertEqual(plan["steps"][0]["tools"],["campt","stereo","python"])
        self.assertEqual(plan["matcher"]["lr_px"],1.5)
        self.assertNotIn("argv",json.dumps(plan["rematch"]["history"]))
        self.assertGreater(plan["estimate"],self.native()["estimate"])
        ctx=self.context(plan)
        with patch("planetary_workbench.relative_adjustment.pair_windows",return_value=([[0,0,100,80]]*2,[])) as locate, \
             patch("planetary_workbench.production_tools._validate",return_value={}), \
             patch.object(stereo_custom,"run",return_value=(1,{"accepted":4})) as run:
            out=rem.execute(ctx)
            self.assertEqual(out["crosscheck"]["accepted"],4)
            pair,tool,argv,trial=run.call_args.args
            self.assertFalse(trial)
            self.assertEqual(tool,"stereo")
            self.assertEqual(pair.opts["custom_match"],raw)
            self.assertIn("--left-image-crop-win",argv)
            self.assertNotIn("--bundle-adjust-prefix",argv)
            locate.return_value=([[0,0,5200,5200]]*2,[])
            with self.assertRaisesRegex(ValidationError,"2500"):
                rem.execute(ctx)
        sha=plan["matcher"]["sha256"]
        sha[next(iter(sha))]="0"*64
        with self.assertRaisesRegex(ValidationError,"程序内容已变化"):
            rematch_methods.verify(plan,True,lambda:None)
