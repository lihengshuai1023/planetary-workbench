"""Propagation requires exact frozen inputs, adjacency and immutable settings."""
from copy import deepcopy
import unittest
from unittest.mock import patch

from planetary_workbench import production_derived as derived
from planetary_workbench import production_refresh as mod
from planetary_workbench.domain import ValidationError


def grid(dim,step):
    extent=dim*step/2
    return dict(proj="polar",radius_m=1737400,resolution_m=step,width=dim,height=dim,
                extent=[-extent,-extent,extent,extent])


class RefreshTest(unittest.TestCase):
    def setUp(self):
        self.link=dict(id="2"*32,hash="3"*64,policy="auto")
        self.parent=dict(id="0"*32,hash="1"*64,reports={"merged":"step"})
        self.opts=dict(mode="final_ortho",resolution_m=4,trace_m=200,image_ids=["A","B"],
                       surface="product",parent_id="f"*32,refresh=self.link)
        self.old=dict(options=dict({k:v for k,v in self.opts.items() if k!="refresh"},parent_id=self.parent["id"]),
                      images=["a","b"],camera_solution={"id":"s"},environment={"version":1},region={"id":"A"},
                      upstream=self.parent,grids=dict(dem=grid(1024,10),output=grid(2560,4)),
                      algorithm={"ortho_support.py":"v1"})
        self.plan=dict(self.old,options=self.opts,algorithm=self.old["algorithm"].copy(),task_id="t",warnings=[])
        self.records=[dict(started_at="2025-01-01T20:00:00Z",finished_at="2025-01-01T20:01:00Z",
                  result={"terrain_support":dict(kernel=4,verified=True,trace=dict(cell=12))}) for _ in range(2)]

    def test_exact_options_and_no_arbitrary_refresh_inputs(self):
        self.assertEqual(derived.options(self.opts),self.opts)
        for a in [dict(id="../x"),dict(hash="B"*64),dict(policy="fast"),dict(files=["abc"])]:
            with self.subTest(a=a),self.assertRaises(ValidationError):
                derived.options(dict(self.opts,refresh=self.link|a))
        with self.assertRaises(ValidationError):
            derived.options(dict(self.opts,refresh=self.link|{"policy":"retain"}))
        one=derived.options(dict(mode="dom_fusion",parent_id=self.opts["parent_id"],ortho_ids=["ortho-1"],
                                 refresh=self.link|{"policy":"retain"}))
        self.assertEqual(one["refresh"]["policy"],"retain")
        for a in [dict(terrain="x"),dict(rework={}),dict(mode="height_check"),dict(surface="radius")]:
            with self.assertRaises(ValidationError):
                derived.options(self.opts|a)

    def test_projection_margin_and_visibility(self):
        q=dict(window=[465,268,5,10])
        reasons=[]
        mod._projection(self.plan,q,self.old,self.records,reasons)
        self.assertFalse(reasons)
        self.assertEqual(q["halo"],4)
        self.assertEqual(q["sight"],39)
        self.assertEqual(q["project"],[1151,659,35,47])
        self.assertGreater(q["affected"][2],q["project"][2])
        self.assertLess(q["affected"][0],q["project"][0])
        self.records[0]["result"]["terrain_support"]["verified"]=False
        mod._projection(self.plan,q,self.old,self.records,reasons)
        self.assertTrue(reasons)

    def test_sun_only_support_extends_over_terrain(self):
        self.opts.update(trace_m=0,sun_m=400)
        for record in self.records:
            record["result"]["terrain_support"].update(trace=None,solar=dict(cell=8))
        op=dict(window=[220,172,15,9])
        reasons=[]
        mod._projection(self.plan,op,self.old,self.records,reasons)
        self.assertFalse(reasons)
        self.assertEqual(op["sight"],61)
        self.assertGreater(op["affected"][2],op["project"][2])

    def test_clip_and_noncoincident_grid_origins(self):
        g=grid(9,3)
        projected=grid(8,4)
        self.assertEqual(mod.scale_window([0,0,9,9],g,projected,0),[0,0,8,8])
        self.assertEqual(mod.scale_window([4,4,1,1],g,projected,1),[1,1,6,6])
        for change in [dict(radius_m=1700000),dict(proj="other")]:
            with self.assertRaises(ValidationError):
                mod.scale_window([0,0,1,1],g,projected|change,1)

    def prepare(self,**updates):
        # prepare records script versions and warnings in the plan.
        plan=deepcopy(self.plan|updates)
        source=dict(options=dict(mode=derived.TERRAIN),rework=dict(source=self.parent,affected=[205,193,9,6]))
        with patch.object(mod,"_outputs",return_value=(self.old,self.records,self.link)):
            mod.prepare(None,source,plan)
        return plan["refresh"]

    def test_local_policy_and_full_fallback(self):
        local=self.prepare()
        self.assertEqual(local["recompute"],2)
        self.assertEqual(local["blocks"],25)
        self.assertFalse(local["full_replay"])
        for diff in [dict(environment={"version":2}),dict(algorithm={"ortho_support.py":"v2"}),
                     dict(options=dict(self.opts,refresh=dict(self.link,policy="whole")))]:
            q=self.prepare(**diff)
            self.assertTrue(q["full_replay"])
            self.assertEqual(q["recompute"],q["blocks"])
            self.assertTrue(q["reasons"])

    def test_pure_stereo_refresh_follows_rematched_ancestor_and_checks_camera(self):
        self.old["options"]["surface"]="stereo"
        self.opts["surface"]="stereo"
        intermediate=dict(id="a"*32,hash="b"*64,reports={"merged":"m"})
        common=dict(options=dict(mode=derived.TERRAIN),region=self.old["region"],
                    grids=grid(1024,10),camera_solution={"id":"s"})
        source=common|dict(rework=dict(source=intermediate,affected=[3,4,2,5]))
        changed=common|dict(rematch=dict(source=self.parent,affected=[0,0,1024,1024]))
        with patch.object(mod,"_outputs",return_value=(self.old,self.records,self.link)):
            with patch.object(mod,"_run",return_value=(None,None,changed)):
                mod.prepare(None,source,self.plan)
                info=self.plan["refresh"]
                self.assertTrue(info["stereo_changed"] and info["full_replay"])
                self.assertEqual(info["window"],[0,0,1024,1024])
                self.assertEqual(info["recompute"],info["blocks"])
            with patch.object(mod,"_run",return_value=(None,None,changed|dict(camera_solution=None))):
                with self.assertRaises(ValidationError):
                    mod.prepare(None,source,self.plan)
            with self.assertRaises(ValidationError):
                self.prepare()

    def test_changed_geometry_code_requires_whole_replay_with_same_runtime_and_solution(self):
        prior=dict(prefix="env",files=[{"path":"libisis.so","size":1024}],
                   height_code={"height_native.py":"a"*64})
        self.old["geometry"]=prior
        self.assertFalse(self.prepare(geometry=prior)["full_replay"])
        current=dict(prior,height_code={"height_native.py":"b"*64})
        update=self.prepare(geometry=current)
        self.assertTrue(update["full_replay"])
        self.assertEqual(update["recompute"],update["blocks"])
        self.assertEqual(update["affected"],[0,0,2560,2560])
        self.assertIn("通视",update["reasons"][0])
        with self.assertRaisesRegex(ValidationError,"相机解"):
            self.prepare(geometry=current,camera_solution={"id":"changed"})
        with self.assertRaisesRegex(ValidationError,"底片"):
            self.prepare(geometry=current,images=["b","a"])
        for env in (None,dict(current,prefix="other"),dict(current,files=[]),dict(current,height_code={})):
            with self.subTest(geometry=env), self.assertRaisesRegex(ValidationError,"环境"):
                self.prepare(geometry=env)

    def test_camera_grid_and_parameter_changes_refuse_mixed_results(self):
        for diff in [dict(images=["b","a"]),dict(camera_solution={"id":"other"}),
                     dict(region={"id":"B"}),dict(options=dict(self.opts,trace_m=0)),
                     dict(grids=dict(dem=grid(1100,10),output=grid(2560,4)))]:
            with self.subTest(diff=diff),self.assertRaises(ValidationError):
                self.prepare(**diff)

    def test_latent_seam_edits_propagated_once(self):
        rule=dict(action="lock",step="ortho-1",vertices=[[0,0],[1,0],[1,1]])
        old=dict(options=dict(mode=derived.DISPLAY,refresh=self.link,rework=self.link,rules=[rule]),
                 rework=dict(edits=[dict(rule,action="exclude")]))
        options=mod._options(old,"replacement")
        self.assertFalse(set(options)&{"refresh","rework"})
        self.assertEqual(options["parent_id"],"replacement")
        self.assertEqual([r["action"] for r in options["rules"]],["lock","exclude"])
        self.assertEqual(len(old["options"]["rules"]),1)

    def test_refresh_from_second_group_requires_both_orthos_and_remaps_seams(self):
        def link(k):
            return dict(id=k*32,hash=k*64,reports={"ortho-1":k})
        a,b,c,d=map(link,"abcd")
        step=b["id"]+":ortho-1"
        rule=dict(step=step,action="lock",vertices=[[0,0],[1,0],[0,1]])
        opts=derived.options(dict(parent_id=a["id"],mode="dom_fusion",ortho_ids=["ortho-1",step],
                                 ortho_runs=[dict(id=b["id"],hash=b["hash"])],rules=[rule]))
        def scenes(first,second):
            return [dict(product=name,step=key+"ortho-1",source_run=src["id"],source_step="ortho-1",
                         files=dict(product=prefix+"ortho-1/product"),terrain_sha256=first["hash"])
                    for name,src,key,prefix in (("left",first,"",""),("right",second,second["id"]+":",second["id"]+"/"))]
        old=dict(options=opts,upstream=a,additional_parents=[b],scenes=scenes(a,b),region={},
                 rework=dict(edits=[dict(rule,action="exclude")]),ortho_bindings=["one","two"],
                 series=["nac-iof"],grids=dict(output=grid(4096,2)),environment={},algorithm={})
        ref=dict(id="e"*32,hash="0"*64)
        paths={c["id"]: (a,[10,20,15,18]),d["id"]:(b,[120,15,25,20])}
        candidates=[dict(r,refs=[paths[r["id"]][0]],time=1) for r in (d,c)]
        source=dict(upstream=ref,key=c["id"])
        def choose(replacements):
            return mod._group_choices(source,d["id"],replacements,[({"id":self.link["id"]},old)])
        items,missing=choose(candidates[:1])
        self.assertEqual(items,[])
        self.assertEqual(missing[0]["missing"],[a["id"]])
        items,missing=choose(candidates)
        self.assertEqual(missing,[])
        options=items[0]["options"]
        self.assertEqual(options["parent_id"],c["id"])
        self.assertEqual(options["ortho_ids"],["ortho-1",d["id"]+":ortho-1"])
        self.assertEqual([v["step"] for v in options["rules"]],[d["id"]+":ortho-1"]*2)
        self.assertEqual(old["options"]["rules"],[rule])
        plan=dict(old,task_id="task",options=dict(options,refresh=self.link),warnings=[],
                  upstream=c,additional_parents=[d],scenes=scenes(c,d),algorithm={})
        record=dict(self.records[0],result=dict(display=dict(patch_version=1,filter_method="stencil",edge_px=512,
                    registration=dict(block_px=32),cell_px=8,sources=old["scenes"])))
        with (patch.object(mod,"_outputs",return_value=(old,[record],self.link)),
              patch.object(mod,"_run",return_value=(None,None,dict(source,key=d["id"]))),
              patch("planetary_workbench.dom_groups.common",return_value="same"),
              patch.object(mod,"_parents",side_effect=lambda root,tid,s:iter([paths[s["key"]]]))):
            mod.prepare(None,source,plan)
            op=plan["refresh"]
            self.assertEqual(op["window"],[10,15,135,23])
            self.assertEqual(op["statistics"]["sources"][1]["step"],d["id"]+":ortho-1")
            self.assertEqual(record["result"]["display"]["sources"][1]["step"],step)
            self.assertFalse(op["full_replay"])
            plan["ortho_bindings"]=["one","wrong"]
            with self.assertRaisesRegex(ValidationError,"相机"):
                mod.prepare(None,source,plan)
            b["reports"]={"ortho-1":"changed"}
            paths[d["id"]]=(link("b"),[120,15,25,20])
            with self.assertRaisesRegex(ValidationError,"追溯"):
                mod.prepare(None,source,plan)
