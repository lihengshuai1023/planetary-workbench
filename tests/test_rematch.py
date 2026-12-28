"""Scope, identity and evidence rules for remeasuring a stereo branch."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from planetary_workbench import production_derived as derived,production_rematch as rem
from planetary_workbench import production_targets,production,production_refresh as refresh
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
        fusion=groups[-1]["result"]["fusion"]
        fusion.update(registration=[dict(id=pair,status="adjusted_xyz",move_m=[-.2,.4])],
                      pairs=[dict(id=pair,band=2)])
        with self.assertRaisesRegex(ValidationError,"原始量测"):
            rem._target(groups,dict(self.op,strategy="cross"))
        groups[-1]["files"].append(dict(role="cloud_origins"))
        hit=rem._target(groups,dict(self.op,strategy="cross"))
        self.assertEqual((hit["origin_band"],hit["pair"]),(2,pair))
        self.assertNotIn("origin_band",rem._target(groups,dict(self.op,strategy="weak")))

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
subset=area.copy();subset[:,400:]=False;subset[9,383]=False
domain=make("component",ones,subset)
limited=mod.preview(dict(target=dict(target,domain=domain),grid=g,window=win))
assert limited==dict(pixels=2,valid=2,missing=0),limited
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
files=[[make("second-"+role,ones*20,area),role] for role in mod.ROLES]
change=dict(op,domain=domain,target=dict(target,expected=limited))
q=mod.patched(dict(grid=g,patch=change,run_id='other'),dict(files=files,screening={}))
assert q["rematched"]["delta"]["chosen"]==2
z=tr.aligned("second-product.tif",g).ReadAsArray()
assert (z==20).sum()==2 and z[9,518]==7 and z[9,383]<-1e20
# Re-registration may alter another tile even when the pair changed locally.
layers=("product","stereo","fill","risks","support")
baseline={k:make("old-"+k,ones,area) for k in layers}
rise=ones.copy()
rise[7,4]=2
rise[8,522]=2
files=[[make("new-"+k,rise if k=="product" else ones,after if k=="risks" else area),k] for k in layers]
report=mod.change(dict(grid=g,patch=dict(old=baseline,source="old",window=win)),dict(files=files))
assert report["rematch_delta"]["product"]["changed_outside"]==2
extent=report["rematch_extent"]["roles"]
assert extent["product"]==dict(inspected=18*527,changed=2,window=[4,7,519,2]),extent
assert extent["risks"]["window"]==[385,9,1,1] and extent["stereo"]["window"] is None
try:mod.choose("cross",area,area,before,after)
except ValueError:pass
else:raise AssertionError("Missing mask accepted")
print("ok")""",json.dumps(doc))
            self.assertEqual(out.strip(),"ok")

    def test_only_direct_and_verified_grid_comparison_can_narrow_refresh(self):
        complete=dict(inspected=1800,window=None,changed=0)
        roles=dict(stereo=complete,product=complete,fill=dict(complete,window=[49,19,1,1],changed=1),
                   risks=dict(complete,window=[0,0,2,1],changed=2))
        report=dict(rematch_extent=dict(source="prior",version=1,roles=roles))
        check=lambda role:refresh._changed_inputs(report,"prior",self.grid,role)
        self.assertEqual(check("product")["window"],[0,0,50,20])
        self.assertEqual(check("stereo")["window"],[0,0,2,1])
        self.assertIsNone(refresh._changed_inputs(report,"other",self.grid,"product"))
        self.assertIsNone(refresh._changed_inputs({},"prior",self.grid,"product"))
        for bad in [dict(inspected=1700),dict(window=[0,0,61,1]),dict(window=None),
                    dict(changed=0),dict(window=[0,0,1,1]),dict(window=[-1,1,2,2])]:
            with self.subTest(bad=bad),patch.dict(roles["risks"],bad):
                self.assertIsNone(check("product"))
        roles["risks"]=complete
        self.assertIsNone(check("stereo")["window"])
        merged=dict(id="merged",result=report)
        parent=dict(id="prior",hash="old")
        source=dict(rematch=dict(source=parent))
        plan=dict(task_id="t",upstream=dict(reports=dict(merged=refresh.fingerprint(merged))),
                  grids=dict(dem=self.grid),options=dict(surface="product"))
        with patch.object(refresh,"_run",return_value=(None,dict(completed=[merged]),None)):
            self.assertEqual(refresh._rematch_bounds(None,source,plan,parent)["window"],[49,19,1,1])
            self.assertIsNone(refresh._rematch_bounds(None,source,plan,dict(parent,id="ancestor")))
            merged["result"]={}
            with self.assertRaises(ValidationError):
                refresh._rematch_bounds(None,source,plan,parent)

    def test_scope_and_halo_use_pixel_edges(self):
        self.assertEqual(rem.extent(self.grid,self.op["window"]),[-4,12,12,30])
        full=[0,0,60,30]
        self.assertEqual(rem._scope(self.grid,self.op),(self.op["window"],[0,0,23,26],full))
        self.assertEqual(rem._scope(self.grid,self.op|dict(strategy="full")),(full,full,full))
        for win in ([25,12,5,3],[4,28,6,4],[60,0,1,1]):
            with self.assertRaises(ValidationError):
                rem._scope(self.grid,self.op|dict(window=win))

    def test_refresh_uses_measured_change_instead_of_requested_window(self):
        grid=dict(self.grid,width=384,extent=[-10.,-20.,758.,40.],proj="moon",radius_m=1737400,
                  tiling=dict(edge=128))
        previous=dict(id="a",hash="first",reports=dict(merged="original"))
        common=dict(task_id="t",region={},images=["camera"],camera_solution="same",algorithm={},
                    grids=dict(dem=grid,output=grid),environment={})
        opts=dict(parent_id="a",surface="product",trace_m=0,mode=derived.ORTHO)
        prior=dict(common,options=opts,upstream=previous)
        upstream=dict(options=self.opts,rematch=dict(source=previous,affected=[0,0,384,30],core=[5,1,1,1]))
        record=dict(result=dict(terrain_support=dict(verified=True,kernel=4)),
                    started_at="2026-01-01T00:00:00",finished_at="2026-01-01T00:01:00")
        def prepare(change,policy="auto"):
            current=dict(opts,parent_id="b",refresh=dict(id="old-ortho",policy=policy))
            plan=dict(common,options=current,warnings=[])
            with patch.object(refresh,"_outputs",return_value=(prior,[record],{})), \
                 patch.object(refresh,"_rematch_bounds",return_value=change):
                refresh.prepare(None,upstream,plan)
            return plan["refresh"]
        change=dict(window=[125,12,1,1])
        result=prepare(change)
        self.assertEqual(result["project"],[120,7,11,11])
        self.assertEqual(result["recompute"],2)
        self.assertFalse(result["full_replay"])
        self.assertEqual(prepare(None)["recompute"],3)
        self.assertTrue(prepare(change,"whole")["full_replay"])
        record["result"]["terrain_support"]["verified"]=False
        self.assertTrue(prepare(change)["full_replay"])

    def test_component_uses_own_cameras_and_native_core(self):
        grid=dict(self.grid,radius_m=1737400,proj="p")
        native=dict(grid,width=30,extent=[50.,-20.,110.,40.],
                    mask=dict(type="Polygon",coordinates=[[[50,-20],[110,-20],[110,40],[50,40],[50,-20]],
                                                           [[60,10],[60,16],[70,16],[70,10],[60,10]]]))
        with self.assertRaisesRegex(ValidationError,"没有交集"):
            rem._group_scope(grid,self.op,native)
        with self.assertRaisesRegex(ValidationError,"没有交集"):
            rem._group_scope(grid,dict(self.op,window=[36,13,2,2]),native)
        op=dict(self.op,window=[20,4,12,8])
        self.assertEqual(rem._group_scope(grid,op,native)[0],[30,4,2,8])
        self.assertEqual(rem._group_scope(grid,dict(op,strategy="full"),native)[0],[30,0,30,30])
        parts=[dict(binding=dict(id=i),indices=[i*2,i*2+1],network_sha256=str(i)) for i in range(2)]
        snap=dict(geometry={},camera_solution=dict(components=parts,updated=list("abcd"),surface={}))
        pair=dict(indices=[3,2],camera_id=1)
        self.assertEqual(rem._solution(snap,pair)["updated"],["d","c"])
        with self.assertRaisesRegex(ValidationError,"同版相机"):
            rem._solution(snap,dict(pair,indices=[1,2]))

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
