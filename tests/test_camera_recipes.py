"""Handoff of historical settings is opt-in and independent of the old files."""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from planetary_workbench import camera_recipes as recipes, compute_chain as chain
from planetary_workbench.auditstate import atomic_json, fingerprint


class Recipes(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.tid="f"*32
        self.images=[dict(id=c) for c in "ABC"]
        self.original=dict(id="1"*32)
        self.old=dict(binding=self.original)
        self.dem=dict(mode="dem",image_ids=list("ABC"),resolution_m=10.,
                      pairs=[dict(left="A",right="B"),dict(left="B",right="C")])
        self.ids=["1"*16,"2"*16]
        status=patch("planetary_workbench.production_pairs.status",
                     return_value=[dict(status="succeeded",id=k) for k in self.ids])
        status.start()
        self.addCleanup(status.stop)
        self.batch,self.source=self.save("a",self.dem)
        self.now=deepcopy(self.source)
        self.now.update(camera_solution=dict(binding=dict(id="2"*32)),
                        camera_change=dict(source=self.batch["id"],hash=self.batch["hash"],previous=self.original))
        self.fusion=dict(mode=chain.DEM,pair_ids=self.ids,min_angle=12.,min_points=0,conflict_m=10.)
        self.ortho=dict(mode=chain.ORTHO,image_ids=list("ABC"),surface="product",tile_size=512,
                        trace_m=120.,resolution_m=2.)
        self.dom=dict(mode=chain.DOM,ortho_ids=["ortho-1","ortho-2","ortho-3"],blend="adaptive",transition=True)

    def save(self,code,options,parent=None,*,binding=None):
        folder=self.root/"production"/self.tid/(code*32)
        folder.mkdir(parents=True)
        reports=[]
        if options["mode"]==chain.DEM:
            reports=[dict(id="merged",kind="dem",result=dict(fusion=dict(stereo=dict(valid_pixels=12,area_pixels=20))))]
        elif options["mode"]==chain.ORTHO:
            reports=[dict(kind="ortho",id=f"ortho-{i+1}",result=dict(raster=dict(valid_pixels=25))) for i in range(3)]
        fields=dict(region=None,grids=dict(output=dict(resolution_m=10)),images=self.images,
                    camera_solution=dict(binding=binding or self.original))
        if parent:
            fields.update(upstream={k:parent[k] for k in ("id","revision","hash")})
            options=dict(options,parent_id=parent["id"])
        steps=[dict(id=r["id"],kind=r["kind"]) for r in reports]
        snap=dict(task_id=self.tid,revision=1,steps=steps,options=options,title=code,**fields)
        state=dict(id=folder.name,task_id=self.tid,status="succeeded",revision=1,count=len(reports),
                   completed=reports,created_at="2026-10-13",hash=fingerprint(snap))
        atomic_json(folder/"snapshot.json",snap)
        atomic_json(folder/"state.json",state)
        return state,snap

    def test_recover_actual_size_only_when_recorded(self):
        state,parent=self.save("b",self.fusion,self.batch)
        opts=dict(self.ortho,follow_tiles=True)
        del opts["tile_size"]
        _,child=self.save("c",opts,state)
        self.assertIsNone(recipes.stage(parent,state,child))
        child["grids"]["output"]["tiling"]=dict(edge=2048)
        saved=recipes.stage(parent,state,child)
        self.assertEqual(saved["settings"]["tile_size"],2048)
        self.assertNotIn("follow_tiles",saved["settings"])

    def test_damaged_ortho_step_or_partial_run_cannot_offer_dom_recipe(self):
        a,_=self.save("b",self.fusion,self.batch)
        b,snap=self.save("c",self.ortho,a)
        self.save("d",self.dom,b)
        for invalid in ([None]*3,snap["steps"][:-1],[snap["steps"][0]]*3):
            folder=self.root/"production"/self.tid/b["id"]
            broken=dict(snap,steps=invalid)
            state=dict(b,hash=fingerprint(broken))
            atomic_json(folder/"snapshot.json",broken)
            atomic_json(folder/"state.json",state)
            child=self.root/"production"/self.tid/("d"*32)
            ch=json.loads((child/"snapshot.json").read_text())
            ch["upstream"]["hash"]=state["hash"]
            meta=json.loads((child/"state.json").read_text())
            atomic_json(child/"snapshot.json",ch)
            atomic_json(child/"state.json",dict(meta,hash=fingerprint(ch)))
            history=recipes.previous(self.root,self.tid,self.now)
            self.assertNotIn("d"*32,[v["id"] for v in history["items"]])
            self.assertGreater(history["omitted"],0)

    def test_recover_only_verified_parameters_no_paths_no_holdout_sun_optional(self):
        a,_=self.save("b",self.fusion,self.batch)
        b,_=self.save("c",self.ortho,a)
        c,_=self.save("d",dict(self.dom,source_review=True),b)
        self.save("e",dict(mode="height_check",purpose="check"),a)
        data=recipes.previous(self.root,self.tid,self.now)
        self.assertEqual([v["id"] for v in data["items"]],[c["id"],b["id"],a["id"]])
        stages=data["items"][0]["stages"]
        self.assertEqual([s["mode"] for s in stages],[chain.DEM,chain.ORTHO,chain.DOM])
        for stage in stages:
            self.assertFalse(set(stage["settings"]) & {"path","parent_id","pair_ids","image_ids","ortho_ids","camera_solution"})
        first,second,last=[t["settings"] for t in stages]
        self.assertEqual(first["min_points"],0)
        self.assertEqual(first["min_angle"],12)
        self.assertEqual(second["surface"],"stereo")
        self.assertEqual(second["sun_m"],0)
        self.assertTrue(last["transition"])
        self.assertTrue(last["source_review"])
        self.assertEqual(data["omitted"],0)

    def test_manual_inputs_and_non_reproducible_links_exclude_descendants(self):
        a,_=self.save("b",dict(self.fusion,interpolate_m=20),self.batch)
        self.save("c",self.ortho,a)
        self.save("d",dict(self.fusion,pair_ids=self.ids[:1]),self.batch)
        self.save("e",dict(self.fusion,weighting="tune"),self.batch)
        self.save("f",self.fusion,self.batch,binding=dict(id="3"*32))
        b,_=self.save("1",self.fusion,self.batch)
        c,_=self.save("2",self.ortho,b)
        self.save("3",dict(self.dom,rules=[{"action":"exclude"}]),c)
        self.save("4",dict(self.dom,ortho_ids=self.dom["ortho_ids"][:2]),c)
        data=recipes.previous(self.root,self.tid,self.now)
        self.assertEqual([v["id"] for v in data["items"]],[c["id"],b["id"]])
        self.assertEqual(data["omitted"],7)

    def test_changed_pair_members_or_grid_do_not_offer_settings(self):
        self.save("b",self.fusion,self.batch)
        for delta in [dict(pairs=list(reversed(self.dem["pairs"]))),dict(image_ids=["B","A"]),dict(resolution_m=5.)]:
            now=dict(self.now,options=self.now["options"]|delta)
            self.assertFalse(recipes.previous(self.root,self.tid,now)["items"])
        self.assertIsNone(recipes.previous(self.root,self.tid,self.source))
        now=dict(self.now,region={"coordinates":[2,3]},output_scope="images",task_region=None)
        self.assertFalse(recipes.previous(self.root,self.tid,now)["items"])

