"""Propagation requires exact frozen inputs, adjacency and immutable settings."""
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
        plan=self.plan|updates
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
