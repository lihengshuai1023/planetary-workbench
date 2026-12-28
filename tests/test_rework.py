"""A scoped repair must not change the saved task, masks or source imagery."""
import json
import tempfile
from pathlib import Path
import unittest

from planetary_workbench import production_derived as derived,production_rework as revision
from planetary_workbench import coverage_grid as cg,effective_coverage as ec,selection_repair as sr
from planetary_workbench.domain import ValidationError
from test_production_rasters import prepare,AVAILABLE,wait_for,PREFIX,run_gdal
from test_stereo_pairs import search
from test_effective_selection import examples


class EditTest(unittest.TestCase):
    def test_raster_bounds_and_actions(self):
        frame=dict(width=1100,height=220)
        self.assertEqual(revision.grow(frame,[1000,42,100,85],73),[927,0,173,200])
        self.assertEqual(revision._tiles(frame,[927,0,173,200],512),([512,0,588,220],2))
        raw=dict(id="5"*32,hash="a"*64,window=[3,6,1,2],action="interpolate",diameter_m=12)
        opts=dict(mode=derived.TERRAIN,parent_id="a"*32,pair_ids=["1"*16])
        self.assertEqual(derived.options(dict(opts,rework=raw))["rework"],raw)
        for data in (dict(raw,path="/tmp"),dict(raw,action="erase"),dict(raw,diameter_m=True),
                     dict(raw,hash="a"),dict(raw,window=[1,-1,1,1]),dict(raw,window=[.5,0,1,2]),
                     dict(raw,id="../v"),dict(raw,window=[0,0,0,0])):
            with self.assertRaises(ValidationError):
                derived.options(dict(opts,rework=data))

    def test_freehand_seam_is_bounded_by_original_pixel_edges(self):
        op=dict(id="1"*32,hash="2"*64,window=[2,3,6,6],action="exclude",step="ortho-1",
                vertices=[[2,3],[8,3],[5,6],[8,9],[2,9]])
        options=dict(mode=derived.DISPLAY,parent_id="4"*32,ortho_ids=["ortho-1","ortho-2"],rework=op)
        self.assertEqual(derived.options(options)["rework"],op)
        edit=revision._edit(op["window"],dict(width=10,height=12),op)
        self.assertEqual(edit["vertices"],[[.2,.25],[.8,.25],[.5,.5],[.8,.75],[.2,.75]])
        for bad in [dict(window=[2,3,5,6]),dict(vertices=[[2,3],[8,9],[2,9],[8,3]]),
                    dict(vertices=op["vertices"]+[[2,3]]),dict(vertices=[[2,3],[8,3],[2.0,9]]),
                    dict(vertices=[[True,3],[8,3],[2,9]]),dict(vertices=None),dict(vertices=[[2,3],[8,9]])]:
            with self.assertRaises(ValidationError):
                derived.options(dict(options,rework=dict(op,**bad)))
        with self.assertRaises(ValidationError):
            revision.settings(dict(op,action="clear"),derived.TERRAIN)

    @unittest.skipUnless(PREFIX and AVAILABLE,"需要 GDAL 和空间库")
    def test_polygon_support_with_hole_and_negative_radiance(self):
        from test_result_view import SCIENCE,FIXTURE
        from planetary_workbench.production_grid import polar_projection
        data=dict(science=str(SCIENCE),south=polar_projection("south")[:3])
        with tempfile.TemporaryDirectory() as td:
            out=run_gdal(Path(td),PREFIX,FIXTURE+"""
import result_seams as seams
g=grid("south",[0,0,530,22])
g["mask"]["coordinates"][0].append([[506,15],[510,15],[510,16],[506,16],[506,15]])
vertices=[[x/530,y/22] for x,y in [[500,2],[526,2],[526,12],[514,12],[514,18],[500,18]]]
known=np.ones((22,530),bool)
ortho=known.copy()
ortho[4,503:505]=False
ortho[6,508]=False  # Inside excluded ring.
ortho[15,519]=False # In bounding rectangle but outside the hand-drawn area.
old=known.copy();old[7,503]=False
ones=np.ones_like(old,dtype="f4")
src=2*ones;src[4,503:505]=1
n=ones*2;n[10,511]=1;n[10,520]=1;n[6,508]=1
def write(name,z,valid=known):
    return entry(g,name,z,valid)["path"]
req=dict(grid=g,scene=2,ortho=write("ortho",-.12*ones,ortho),window=[500,2,26,16],
         layers=dict(source=write("labels",src,old),count=write("count",n),product=write("dom",ones,old)))
size=26*10+14*6-4
for action in ("lock","exclude"):
    val=seams.preview(dict(req,rule=dict(action=action,vertices=vertices)))
    assert val==dict(area=size,displayed=size-1,available=size-2,primary=size-3,loss=2),val
compare=dict(action="source_window",vertices=vertices,inputs=[
    dict(step="a",ortho=req["ortho"]),dict(step="b",ortho=write("b",ones,known))])
first,second=seams.compare_inputs(dict(req,**compare))["items"]
assert first["primary"]==2 and first["lock_loss"]==2 and first["exclude_loss"]==0,first
assert second["primary"]==size-3 and second["exclude_loss"]==2 and second["lock_loss"]==0,second
assert "weights" not in second
req["layers"].pop("count")
assert seams.compare_inputs(dict(req,**compare))["items"][0]["exclude_loss"] is None
assert seams.preview(dict(req,rule=dict(action="exclude",vertices=vertices)))["loss"] is None
# There are two deliberate changes outside the hand-drawn shape, but within
# its bounding rectangle. A source can also change with identical display DN.
import rework_raster as patch
before=old&rr.area_for(g,[0,0,530,22])
after=before.copy()
after[7,503]=True
after[10,511]=after[15,520]=False
label=src.copy()
label[9,503]=label[15,519]=1
data=ones.copy()
data[9,512]=2
data[16,516]=3
u=write("edited",data,after);v=write("chosen",label,after)
op=dict(files=dict(source=write("sources",src,before),product=write("display",ones,before)),
        affected=[498,1,30,20],recompute=2,full_replay=False,blocks=2,edge=512,
        support=val,edits=[dict(step="ortho-test",action="exclude",vertices=vertices)],
        statistics=dict(sources=[dict(step="ortho-test",id=2,product="TEST")]))
def audit():
    return patch.audit(dict(grid=g,rework=op),[[u,"product"],[v,"source"]])
result=audit()
record=result["seam_edit"]
assert result["verified"]==2 and result["changed"]==2
assert [record["selected"][k] for k in ("switched","gained","lost","changed")]==[1,1,1,1],record
assert [record["surrounding"][k] for k in ("switched","gained","lost","changed")]==[1,0,1,1],record
assert record["selected"]["primary_before"]==val["primary"]
op["support"]=dict(val,primary=val["primary"]-1)
try: audit()
except ValueError as err: assert "原主景数量" in str(err),err
else: raise AssertionError("stale preview accepted")
print("ok")""",json.dumps(data))
            self.assertEqual(out.strip(),"ok")

    def test_scoped_diagnosis_excludes_holdout_and_out_of_bounds(self):
        data=dict(run="1"*32,hash="2"*64,step="merged",window=[5,7,10,6],voids=False,avoid=True)
        ref=dict(token="a"*64,window=[4,6,11,7])
        sr.settings(dict(data,diagnosis=dict(ref,gap=1)))
        sr.settings(dict(data,diagnosis=dict(ref,gap=1,terrain=True)))
        sr.settings(dict(data,diagnosis=dict(ref,reason="cross")))
        for invalid in (dict(reason="over"),dict(reason="untested"),dict(reason="unverified"),dict(gap=1,terrain=1),
                        dict(reason=[]),dict(gap=0),dict(gap=True),dict(gap=1,reason="weak"),
                        dict(reason="weak",window=[2,3,8,8]),dict(reason="seam",path="raw")):
            with self.assertRaises(ValidationError):
                sr.settings(dict(data,diagnosis=dict(ref,**invalid)))
        with self.assertRaises(ValidationError):
            sr.settings(dict(data,diagnosis=dict(ref,gap=1),voids=True))

    def test_repair_uses_selected_product_not_whole_batch_or_untried_reserve(self):
        images=[dict(product_id=f"M11702707{k}RE") for k in range(4)]
        primary=dict(indices=[2,0])
        reserve=dict(indices=[2,1], backup_for="original")
        plan=dict(images=images, steps=[dict(id="dem-A",kind="dem",pair=primary),
                                        dict(id="dem-B",kind="dem",pair=reserve)])
        self.assertEqual(sr.attempted(plan,"dem-A","stereo"),{"M117027070R+M117027072R"})
        self.assertEqual(sr.attempted(plan,"dem-B","single"),{"M117027071R","M117027072R"})
        plan.update(groups=[primary,dict(indices=[3,0])],
                    steps=[dict(id="local",kind="dem",scene_indices=[3,0]),
                           dict(id="review",kind="terrain_pair",group=1),dict(id="merged",kind="dem")])
        for key in ("local","review"):
            self.assertEqual(sr.attempted(plan,key,"precision"),{"M117027070R+M117027073R"})
            self.assertEqual(sr.attempted(plan,key,"single"),{"M117027070R","M117027073R"})
        self.assertEqual(len(sr.attempted(plan,"merged","stereo")),2)

    def test_prior_pair_does_not_exclude_each_partner(self):
        images=[dict(product_id=f"M11702707{k}RE") for k in range(3)]
        stages=[dict(id="merged",kind="dem"),dict(id="review",kind="terrain_pair",group=1)]
        plan=dict(steps=stages,images=images,groups=[dict(indices=[0,1]),dict(indices=[2,0])])
        self.assertEqual(sr.attempted(plan,"merged","precision"),{"M117027070R+M117027071R","M117027070R+M117027072R"})
        self.assertEqual(sr.attempted(plan,"review","stereo"),{"M117027070R+M117027072R"})
        self.assertEqual(len(sr.attempted(plan,"merged","single")),3)

    @unittest.skipUnless(PREFIX and AVAILABLE,"需要 GDAL 和空间库")
    def test_original_masks_are_reused_only_over_selected_support(self):
        with tempfile.TemporaryDirectory() as wd:
            service,tid,ids=prepare(Path(wd),PREFIX)
            self.addCleanup(service.results.close)
            self.addCleanup(service.downloads.close)
            opts=dict(mode="mosaic",image_ids=ids,resolution_m=30,confirm_ortho=True,blend="first")
            doc=service.production.plan(tid,opts)
            run=service.production.start(tid,dict(options=opts,hash=doc["hash"]))
            final=wait_for(service.production,tid,run["id"],timeout=25)
            self.assertEqual(final["status"],"succeeded")
            sid=search(service,tid,list(examples()))["id"]
            task=service.store.get_task(tid)
            grid=cg.Grid(task["region"])
            upper=grid.inside&((1<<(grid.w*grid.h//2))-1)
            for raw,bits in zip(examples(),[upper,grid.inside&~upper]):
                ec.save(service.searches,tid,grid,raw["identifier"][:-1],dict(status="estimated",
                        source="test",sample_m=2),bits,None,dict(texture=bits,signal=bits))
            src=dict(run=run["id"],step=final["completed"][-1]["id"],hash=doc["hash"],
                     voids=False,window=[2,2,6,4],avoid=True)
            from test_production import nac
            from unittest.mock import patch
            from planetary_workbench.selection_apply import saved
            original=nac(Path(wd)/"M117027072RE.IMG",product="M117027072RE")
            service.catalog.import_path(tid,str(original))
            def recommend(**mods):
                return service.smart.run(tid,sid,dict(repair=dict(src,**mods)))
            local=recommend()
            self.assertEqual(local["grid"]["repair"]["original_pixels"],24)
            self.assertEqual(local["plans"][0]["repair_outlook"]["covered"],24)
            self.assertEqual(local["plans"][0]["groups"][0]["gain_pixels"],24)
            self.assertEqual(local["grid"]["key"],grid.key)
            self.assertLess(local["grid"]["cells"],grid.n//4)
            self.assertEqual(local["plans"][0]["coverage"],100)
            self.assertEqual(local["plans"][0]["count"],1)
            self.assertEqual(local["plans"][0]["items"][0]["scene"],"M117027072R")
            with patch.object(service.downloads,"_discover",side_effect=AssertionError("本地不得联网")):
                plan=service.smart.apply(tid,sid,dict(token=local["token"],strategy="local"))
                self.assertIsNone(plan["manifest_id"])
                self.assertEqual(len(plan["input_ids"]),1)
                restored=saved(service,tid,refresh=True)
            self.assertEqual(restored["snapshot"]["repair_outlook"]["local"],24)
            self.assertEqual(restored["groups"][0]["gain_pixels"],24)
            self.assertEqual(recommend(window=[3,16,6,3])["plans"][0]["items"][0]["scene"],"M117027073R")
            self.assertEqual(service.smart.run(tid,sid,{})["plans"][0]["count"],2)
            self.assertEqual(task,service.store.get_task(tid))
            for change in (dict(hash="a"*64),dict(window=[10,9,1,1]),dict(step="../x"),
                           dict(voids=True),dict(window=[100,0,2,4]),dict(avoid="yes")):
                with self.assertRaises(ValidationError):
                    recommend(**change)

