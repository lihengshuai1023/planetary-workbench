"""Scope, identity and evidence rules for remeasuring a stereo branch."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from planetary_workbench import production_derived as derived,production_rematch as rem
from planetary_workbench import production_targets,production
from planetary_workbench.domain import ValidationError
from test_production_rasters import AVAILABLE,PREFIX,run_gdal


class RematchTest(unittest.TestCase):
    def setUp(self):
        self.op=dict(id="a"*32,hash="b"*64,pair="c"*16,margin=64,window=[3,5,8,9],
                     strategy="holes",method="asp_bm")
        self.grid=dict(width=60,height=30,resolution_m=2.,extent=[-10.,-20.,110.,40.],
                       mask=dict(type="Polygon",coordinates=[
                           [[-10,-20],[110,-20],[110,40],[-10,40],[-10,-20]],
                           [[40,10],[40,16],[50,16],[50,10],[40,10]]]))
        self.opts=dict(mode=derived.TERRAIN,parent_id="8"*32,pair_ids=[self.op["pair"]],rematch=self.op)

    def test_allow_list_and_exclusive_operations(self):
        self.assertEqual(derived.options(self.opts)["rematch"],self.op)
        for change in [dict(id="123"),dict(hash="?"*64),dict(pair="0"*32),dict(method="test"),
                       dict(margin=-1),dict(margin=True),dict(window=[1,1,1,0]),
                       dict(window=[1.5,2,3,5]),dict(path="other"),dict(strategy=[])]:
            with self.subTest(change=change),self.assertRaises(ValidationError):
                derived.options(dict(self.opts,rematch=self.op|change))
        for change in [dict(mode="final_ortho"),dict(rework=self.op),dict(refresh=self.op)]:
            with self.subTest(change=change),self.assertRaises(ValidationError):
                derived.options(self.opts|change)

    def test_risk_bits_belong_to_parent_and_selected_pair(self):
        pair=self.op["pair"]
        groups=[dict(id="review-"+pair,files=[dict(role="risks")],
                     result=dict(screening=dict(flags=dict(angle=1,sigma=16,no_raster=4)))),
                dict(id="merged",files=[dict(role="risks")],result=dict(fusion=dict(flags=dict(cross_conflict=32))))]
        for kind,expected in (("cross",dict(step="merged",include=32,exclude=0)),
                              ("weak",dict(step="review-"+pair,include=17,exclude=4))):
            op=rem.settings(dict(self.op,strategy=kind),derived.TERRAIN)
            self.assertEqual(rem._target(groups,op),expected)
        with self.assertRaises(ValidationError):
            rem._target(groups,dict(self.op,strategy="outliers"))
        with self.assertRaises(ValidationError):
            rem._target(groups,dict(self.op,pair="0"*16,strategy="cross"))
        with self.assertRaises(ValidationError):
            rem._preview(None,dict(sensor="nac"),self.grid,self.op["window"],"shadowcam",None)

    @unittest.skipUnless(AVAILABLE and PREFIX,"requires a GDAL environment")
    def test_masked_rematch_preserves_unflagged_measurements_and_versions(self):
        import json
        from test_result_view import FIXTURE,SCIENCE
        from planetary_workbench.production_grid import polar_projection
        with tempfile.TemporaryDirectory() as td:
            doc=dict(science=str(SCIENCE),south=polar_projection("south")[:3])
            out=run_gdal(Path(td),PREFIX,FIXTURE+"""
import rematch_raster as mod
g=grid("south",[0,0,527,18])
all_ok=np.ones((18,527),bool)
area=all_ok.copy();area[9,384]=False
flags=np.zeros_like(area,dtype="f4")
flags[9,[0,382,383,384,385,518,526]]=4
flags[9,514]=1
flags[9,515]=4+16
flags[9,516]=4+8
ones=np.ones_like(flags)
def make(name,data,valid=all_ok):
    return entry(g,name,data,valid)["path"]
make("area",area.astype("f4"))
parent={};files=[]
before=area.copy();before[9,383]=False
after=area.copy();after[9,385]=False
for role in mod.ROLES:
    parent[role]=make("prior-"+role,ones*7,before)
    files.append([make("current-"+role,ones*11,after),role])
parent["match_generation"]=make("prev",ones*2,area)
target=dict(risks=make("risk",flags,area),product=parent["product"],include=4,exclude=16)
win=[382,8,140,3]
summary=mod.preview(dict(target=target,grid=g,window=win))
assert summary==dict(pixels=5,valid=4,missing=1),summary
op=dict(old=parent,source="parent",generation=3,strategy="cross",target=dict(target,expected=summary),
        window=win,method="asp_bm")
q=mod.patched(dict(grid=g,patch=op,run_id='test'),dict(files=files,screening={}))
delta=q["rematched"]["delta"]
assert delta["chosen"]==5 and delta["changed_outside"]==0 and delta["lost"]==delta["gained"]==1,delta
selected=np.zeros_like(area);selected[9,[382,383,385,516,518]]=True
for role in mod.ROLES:
    a=tr.aligned("current-"+role+".tif",g).ReadAsArray()
    b=tr.aligned(parent[role],g).ReadAsArray()
    assert np.array_equal(a[~selected],b[~selected]),role
    assert (a[selected&after]==11).all() and a[9,385]<-1e20
versions=tr.aligned("match-generation.tif",g).ReadAsArray()
assert np.array_equal(versions[area],np.where(selected,3,2)[area])
try:mod.choose("cross",area,area,before,after)
except ValueError:pass
else:raise AssertionError("Missing mask accepted")
print("ok")""",json.dumps(doc))
            self.assertEqual(out.strip(),"ok")

    def test_scope_and_halo_use_pixel_edges(self):
        self.assertEqual(rem.extent(self.grid,self.op["window"]),[-4,12,12,30])
        full=[0,0,60,30]
        self.assertEqual(rem._scope(self.grid,self.op),(self.op["window"],[0,0,23,26],full))
        self.assertEqual(rem._scope(self.grid,self.op|dict(strategy="full")),(full,full,full))
        for win in ([25,12,5,3],[4,28,6,4],[60,0,1,1]):
            with self.assertRaises(ValidationError):
                rem._scope(self.grid,self.op|dict(window=win))

    def test_local_branch_runs_once_and_merges_all_groups(self):
        groups=[dict(id="1"*16,indices=[0,1],number=1),dict(id=self.op["pair"],indices=[1,2],number=2)]
        snap=dict(rematch=dict(group=1,method="local_mgm"),groups=groups,options=self.opts,
                  images=[dict(product_id=p) for p in ("A","B","C")])
        steps=derived.steps(snap)
        self.assertEqual([s["kind"] for s in steps],["stereo","dem","terrain_pair","terrain_pair","dem"])
        self.assertIn("parallel_stereo",steps[0]["tools"])
        self.assertEqual(steps[0]["scene_indices"],[1,2])
        self.assertFalse(steps[2]["tools"])
        self.assertEqual(steps[3]["dependencies"],[s["id"] for s in steps[:2]])
        self.assertEqual(steps[-1]["dependencies"],[s["id"] for s in steps[2:4]])

    def test_weight_baseline_does_not_require_rematch_options(self):
        parent=dict(id=self.op["id"],hash=self.op["hash"])
        groups=[dict(id=self.op["pair"])]
        records=[dict(id="review-"+self.op["pair"],kind="terrain_pair",files=[]),
                 dict(id="merged",kind="dem",files=[])]
        old=dict(options=dict(mode=derived.TERRAIN),groups=groups,steps=records)
        state=dict(completed=records,hash=parent["hash"],revision=4)
        with patch("planetary_workbench.production_refresh._run",return_value=(Path(parent["id"]),state,old)), \
                patch.object(production,"inspect_report",side_effect=records):
            _,link=rem._base(None,"task",parent)
        self.assertNotIn("target",link)
        self.assertEqual(set(link["reports"]),{r["id"] for r in records})

    def test_only_offer_baseline_when_algorithm_changed_on_original_inputs(self):
        old=dict(options={k:v for k,v in self.opts.items() if k!="rematch"},algorithm={"a":"v1"})
        plan=old|dict(algorithm={"a":"v2"})
        with patch.object(rem,"_base",return_value=(old,None)):
            with self.assertRaises(rem.RematchBaselineError):
                rem.prepare(None,{"id":"task"},self.opts,plan)
            with self.assertRaisesRegex(ValidationError,"调权基线") as caught:
                rem.prepare(None,{"id":"task"},self.opts,plan|{"weight_source":"different"})
            self.assertNotIsInstance(caught.exception,rem.RematchBaselineError)
            old["rematch"]={"generation":1}
            with self.assertRaisesRegex(ValidationError,"首次重匹配") as caught:
                rem.prepare(None,{"id":"task"},self.opts,plan)
            self.assertNotIsInstance(caught.exception,rem.RematchBaselineError)

    def test_rejects_modified_inputs_before_running_any_match(self):
        old=dict(options={k:v for k,v in self.opts.items() if k!="rematch"},algorithm={"a":"v1"},
                 camera_solution={"id":"p1"},grids={"output":self.grid},upstream="raw")
        with patch.object(rem,"_base",return_value=(old,None)):
            for change in [dict(camera_solution=None),dict(algorithm={"a":"v2"}),dict(upstream="other"),
                           dict(grids={}),dict(targets="other"),dict(images=["new"])]:
                with self.subTest(change=change),self.assertRaises(ValidationError):
                    rem.prepare(None,{"id":"task"},self.opts,old|change)
            with self.assertRaises(ValidationError):
                rem.prepare(None,{"id":"task"},dict(self.opts,min_angle=0),old)

    def test_candidate_dem_not_used_in_target_acceptance(self):
        step=dict(kind="dem",id="local-dem-"+self.op["pair"],label="candidate")
        candidate=dict(step,result=dict(candidate=True,raster=dict(valid_pixels=1,area_pixels=1)))
        snap=dict(targets=dict(version=1,settings={}),steps=[step],images=[])
        self.assertEqual(production_targets.check(snap,[candidate])["results"],[])
        with patch.object(production.Production,"_run",return_value=Path("unused")), \
             patch.object(production,"read_status",return_value=dict(completed=[candidate])), \
             patch.object(production,"snapshot_for",return_value=snap),patch.object(production,"invalid_steps",return_value={}):
            with self.assertRaisesRegex(ValidationError,"含外扩"):
                obj=production.Production.__new__(production.Production)
                obj.register("t","r",candidate["id"])

    @unittest.skipUnless(AVAILABLE and PREFIX,"requires a GDAL environment")
    def test_tiles_include_only_the_core_and_count_loss_separately(self):
        with tempfile.TemporaryDirectory() as td:
            out=run_gdal(Path(td),PREFIX,"""import sys,numpy as np
sys.path.insert(0,sys.argv[1])
import rematch_raster as mod
inside=mod.region([510,511,5,2],[512,510,2,3])
assert np.array_equal(inside,[[0,0,1,1,0]]*2)
area=np.ones_like(inside)
area[0,3]=False
old=np.ones_like(area)
old[:,2]=False
new=np.ones_like(area)
new[:,3]=False
new[1,2]=False
add=mod.choose("holes",area,inside,old,new)
assert add.sum()==1 and add[0,2]
active=mod.choose("replace",area,inside,old,new)
assert active.sum()==3
after=np.where(active,new,old)
heights=np.arange(10).reshape(2,5)
z=heights.copy()
z[0,0]+=2
s=mod.counts()
mod.measure(s,heights,old,z,after,active,area,inside)
d=mod.finish(s)
assert d["gained"]==d["lost"]==1 and d["changed_outside"]==1
assert d["both"]==6 and d["changed"]==3 and d["chosen_valid"]==1
assert d["bias"]==2/6 and d["rmse"]==(4/6)**.5
assert mod.finish(mod.counts())["rmse"] is None
a=np.array([1,1,1,0,0,0,1],bool)
b=np.array([1,0,0,1,1,1,0],bool)
d=mod.conflict_delta(a,b,np.array([1,1,0,0,1,1,1],bool),np.arange(7)<4,np.arange(7)!=5)
assert d==dict(original=3,remaining=1,with_stereo=1,without_stereo=1,new_inside=1,new_outside=1),d
print("ok")""",Path(rem.__file__).parent)
            self.assertEqual(out.strip(),"ok")
