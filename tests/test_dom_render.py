"""Controlled cross-instrument checks on registered lunar rasters."""

import json
import os
from pathlib import Path
import tempfile
import unittest

from planetary_workbench import dom_fusion
from planetary_workbench.domain import ValidationError
from planetary_workbench.production_grid import polar_projection
from test_production_rasters import run_gdal

PREFIX=os.environ.get("PLANETARY_TEST_GDAL_PREFIX")
SCIENCE=Path(__file__).resolve().parents[1]/"planetary_workbench"


class SettingsTest(unittest.TestCase):
    def test_lock_must_refer_to_selected_source_and_simple_polygon(self):
        raw=dict(mode="dom_fusion",parent_id="a"*32,ortho_ids=["ortho-1"])
        lock=dict(action="lock",step="ortho-1",vertices=[[0,0],[1,0],[0,1]])
        given=dom_fusion.settings(dict(raw,rules=[lock]))
        self.assertFalse(given["fallback"])
        self.assertNotIn('transition',dom_fusion.settings(dict(raw,transition=False)))
        for rule in (dict(lock,step=23),dict(lock,step="ortho-9"),dict(lock,action="erase"),
                     dict(lock,vertices=[[0,0],[1,0],[1.1,1]]),
                     dict(lock,vertices=[[0,0],[1,1],[1,0],[0,1]])):
            with self.assertRaises(ValidationError):
                dom_fusion.settings(dict(raw,rules=[rule]))
        self.assertNotIn("halo_guard",dom_fusion.settings(dict(raw,halo_guard=False)))
        self.assertNotIn("seam_tone",dom_fusion.settings(dict(raw,seam_tone=False)))
        for change in (dict(seam_tone=True),dict(transition=True,blend="adaptive",seam_tone=1),
                       dict(transition=True,blend="adaptive",seam_tone=True,halo_guard=True),
                       dict(halo_guard=True),dict(halo_guard="yes",blend="adaptive",transition=True),dict(guard_edges=True),dict(guard_edges=1,blend="adaptive"),dict(guard_edges=True,blend="adaptive",seam_cost=0),dict(sun_guided="yes"),dict(seam_pairs=True),dict(seam_pairs='yes',blend='adaptive'),dict(transition=True),dict(transition=1,blend='adaptive'),dict(feather_px=1.5),dict(fallback=1),dict(blend="mean"),
                       dict(ortho_ids=["ortho-2"]*2),dict(ortho_ids=["../../test"]),
                       dict(max_shift_px=float("nan")),dict(path="/tmp")):
            with self.assertRaises(ValidationError):
                dom_fusion.settings(dict(raw,**change))


CODE=r"""
import json, os, sys
from pathlib import Path
import numpy as np
from osgeo import gdal
from scipy import ndimage as ndi

gdal.UseExceptions()
req=json.loads(sys.argv[1])
sys.path.insert(0,req.pop("science"))
import dom_render as renderer
import terrain_raster as tr
import dom_model as model

if req["options"].get("guard_edges"):
    # A natural step in both views incurs only the low avoidance cost. A
    # similarly sized artificial jump between flat exposures costs more.
    for slope in (.06,-.06):
        natural=model.edge_penalty(slope,0.,slope,0.,True)
        artificial=model.edge_penalty(slope,0.,0.,slope,True)
        assert natural<artificial
        assert artificial==model.edge_penalty(0.,slope,slope,0.,True)
        assert artificial==model.edge_penalty(slope,0.,slope,0.,False)
        assert 0<=artificial<=model.EDGE_RULE["cap"]
grid=req["grid"]
y,x=np.indices((grid["height"],grid["width"]))
v=ndi.gaussian_filter(np.random.default_rng(23).normal(size=x.shape),1.7).astype("f4")-.5
base=Path.cwd()
data=[]
grouped=req.pop("grouped",False)
for i,series in enumerate(("nac-iof","shadowcam-radiance","shadowcam-radiance")):
    sensor,unit=series.split("-")
    z=v.copy()
    if i:
        z=z*40+100+i
    if i==2:
        z[:,256:384]=np.roll(z[:,256:384],3,axis=1)
    z[15:40,400:430]=3.
    ok=~((x>166)&(x<174)&(y>40)&(y<60))
    if i==0:
        ok &= x<495
    elif req["options"].get("transition"):
        # One strip requiring NAC and another requiring ShadowCam. A different
        # intensity scale alone need not make the selector change sensor.
        ok&=~((x>182)&(x<214))
    data.append(np.where(ok,z,np.nan))
    path=base/("scene%d.tif"%i)
    run_id="b"*32 if grouped and i==1 else "parent"
    ds=tr.layer(str(path),grid,"ortho",run_id,unit=unit)
    ds.SetMetadataItem("SOURCE_PRODUCT_ID","P%d"%i)
    tr.write(ds,0,0,z,ok)
    ds=None
    support=base/("flags%d.tif"%i)
    ds=tr.layer(str(support),grid,"support_flags",run_id,gdal.GDT_UInt32)
    flags=np.zeros_like(x)
    flags[40:50,120:130]=8
    flags[52:54,120:130]=512
    tr.write(ds,0,0,flags,ok)
    ds=None
    # Two ShadowCam entries share one observation.
    req["scenes"].append(dict(step="ortho-%d"%i,product="P%d"%i,sensor=sensor,observation="same",
                            unit=unit,series=series,files=dict(product=str(path),support=str(support))))
    if grouped:
        step="ortho-0" if i==1 else "ortho-%d"%i
        req["scenes"][-1].update(source_run=run_id,source_step=step,step=(run_id+":" if i==1 else "")+step)

    if req["options"].get("sun_guided"):
        solar=base/("sun%d.tif"%i)
        ds=tr.layer(str(solar),grid,"illumination",run_id,gdal.GDT_UInt32)
        light=np.where(y<118,1,2)
        light[32:48,:]=4
        light[50:60,:]=3
        if i>0:
            light[88:99,:]=2
        tr.write(ds,0,0,light,ok)
        ds=None
        req["scenes"][-1]["files"]["illumination"]=str(solar)

def inspect(name):
    ds=gdal.Open(name)
    a=ds.ReadAsArray().astype(float)
    a[a==ds.GetRasterBand(1).GetNoDataValue()]=np.nan
    return a

def run(name,edge,**kw):
    folder=base/name
    folder.mkdir()
    os.chdir(folder)
    doc=dict(req,options=dict(req["options"],**kw))
    result=renderer.render(doc,edge=edge)
    layers={k:inspect(f) for f,k in result["files"] if f.endswith(".tif")}
    run.records={r:str(folder/f) for f,r in result["files"] if r!="preview"}
    return result["display"],layers

report,a=run("large",512)
if grouped:
    assert report["sources"][1]["step"]=="b"*32+":ortho-0"
    bad=dict(req["scenes"][1],source_run="parent")
    try:
        model.Image(bad,req)
    except ValueError as e:
        assert "所属运行" in str(e)
    else:
        raise AssertionError("a different source run was accepted")
parent=run.records
report2,b=run("small",79)
assert report["counts"]==report2["counts"]
assert report["registration"]["measured"]>0 and report["registration"]["risk"]>0
assert report["counts"]["mixed"]>0
assert np.nanmax(a["observations"])==2
assert np.nanmax(a["count"])==3
for role in a:
    np.testing.assert_array_equal(a[role],b[role],err_msg=role)
np.testing.assert_array_equal(a["nac-iof"][5:45,55:85],v[5:45,55:85])
for i in range(1,3):
    use=a["shadowcam-radiance_source"]==i+1
    np.testing.assert_array_equal(a["shadowcam-radiance"][use],data[i][use])
assert np.isnan(a["product"][50,170])
assert not a["observations"][50,170]
assert np.isnan(a["product"][52,124])
assert np.isnan(a["product"][30,414])
assert np.isnan(a["product"][70,100])
assert a["support"][48,123]==8
w=a["weights"].reshape(3,3,*x.shape)
valid=np.isfinite(a["product"])
np.testing.assert_allclose(w.sum(axis=0)[:,valid],1.,atol=1.e-6)
assert np.isnan(w[:,:,~valid]).all()
if req["options"]["blend"]=="adaptive":
    refinement=report["refinement"]
    assert refinement==report2["refinement"],(refinement,report2["refinement"])
    assert np.array_equal(np.isfinite(a["coarse"]),valid)
    assert np.array_equal(np.isfinite(a["coarse_source"]),valid)
    assert refinement["changed_pixels"]==np.sum(a["coarse_source"][valid]!=a["source"][valid])
    for stage in ("coarse","refined","mixed"):
        n=lambda k:refinement[k][stage]["n"]
        assert n("final")==n("retained")+n("added")==report["appearance"]["seams"]["before"]["n"]
        assert n("initial")==n("retained")+n("removed")
        assert n("union")==n("initial")+n("added")
        assert n("union")+n("interior")==sum((valid[:,1:]&valid[:,:-1]).ravel())+sum((valid[1:]&valid[:-1]).ravel())
else:
    assert "coarse" not in a and "refinement" not in report
if req["options"].get("seam_pairs"):
    assert report["seam_pairs"]==report2["seam_pairs"]
    mixed=a["seam_code"]==1
    assert mixed.sum()==report["counts"]["mixed"]
    assert not np.any(mixed&(a["source"]==a["partner"]))
    assert np.all((a["seam_shift"][mixed]>=0)&(a["seam_shift"][mixed]<=1.))
    assert np.all(a["seam_gradient"][mixed]>=.4)
    assert np.all(np.count_nonzero(w[:,2,mixed],axis=0)==1)
    assert np.all(np.count_nonzero(w[:,0,mixed],axis=0)==2)
    assert np.all(np.count_nonzero(w[:,1,mixed],axis=0)==2)
else:
    assert (np.count_nonzero(w[:,:,60,324],axis=0)==1).all()
    assert int(a["risk"][60,324])&renderer.FLAGS["displacement"]
    assert (np.count_nonzero(w[:,:,60,85],axis=0)>1).all()
if req["options"].get("sun_guided"):
    assert sum(report["solar"]["counts"].values())==int(valid.sum())
    assert report["solar"]==report2["solar"]
    light=a["illumination"]
    assert np.array_equal(np.isfinite(light),valid)
    assert all(v>0 for v in report["solar"]["counts"].values())
    assert np.all((light[mixed]==1)|(light[mixed]==2))
    assert not mixed[32:48].any() and not mixed[50:60].any()
    assert ((a["seam_code"]==10)&valid).any()
    assert not np.any(valid&(light==4)&(a["tone_shift"]!=0))
    assert report["transition"]["protections"]["shadow_edge"]>0
# A node response must agree with the locally registered radiance and source IDs.
sys.path.insert(0,str(Path(renderer.__file__).resolve().parents[1]))
from planetary_workbench import node_validate
from planetary_workbench.domain import ValidationError
win=(0,0,grid["width"],grid["height"])
open_sources=[model.Image(item,req) for item in req["scenes"]]
tiles={key:gdal.Open(name) for key,name in parent.items() if name.endswith(".tif")}
node_validate.check_display(win,tiles,valid,a["product"],open_sources)
for role in ("nac-iof","weights","source")+(("illumination",) if "illumination" in a else ())+(("unadjusted","tone_shift","tone_guard") if 'unadjusted' in a else ()):
    wrong=tiles.copy()
    wrong[role]=gdal.GetDriverByName("MEM").CreateCopy("",tiles[role])
    band=wrong[role].GetRasterBand(1)
    band.WriteArray(np.array([[8192.]],dtype="f4"),60,10)
    try:
        node_validate.check_display(win,wrong,valid,a["product"],open_sources)
    except ValidationError:
        pass
    else:
        raise AssertionError("undetected change to "+role)
    band=wrong=None
if req["options"].get("source_review"):
    review_roles={"source_review","source_signal","alternative_source"}
    assert report["source_review"]==report2["source_review"]
    off,plain=run("original",128,source_review=False)
    assert "source_review" not in off
    assert a.keys()-plain.keys()==review_roles
    assert report["counts"]==off["counts"]
    for key in plain:
        np.testing.assert_array_equal(a[key],plain[key],err_msg=key)
    node_validate.check_source_review(req,tiles,report,open_sources)
    for role in sorted(review_roles):
        wrong=tiles.copy()
        wrong[role]=gdal.GetDriverByName("MEM").CreateCopy("",tiles[role])
        wrong[role].GetRasterBand(1).WriteArray(np.array([[8192.]],dtype="f4"),60,10)
        try:
            node_validate.check_source_review(req,wrong,report,open_sources)
        except ValidationError:
            pass
        else:
            raise AssertionError("undetected change to "+role)
    wrong=None
guided=req["options"].get("seam_tone")
if req["options"].get("halo_guard") or guided:
    for im,row in zip(open_sources,report["sources"]):
        im.tone={k:row[k] for k in ("zero","range")}
        im.stats=row
        im.offset=row["offset"]
    node_validate.check_transition(req,tiles,dict(transition=report["transition"]),open_sources)
    for k in ("tone_shift" if guided else "tone_initial","tone_review"):
        tampered=tiles.copy()
        tampered[k]=gdal.GetDriverByName("MEM").CreateCopy("",tiles[k])
        tampered[k].GetRasterBand(1).WriteArray(np.array([[8192.]],dtype="f4"),60,10)
        try:
            node_validate.check_transition(req,tampered,dict(transition=report["transition"]),open_sources)
        except ValidationError:
            pass
        else:
            raise AssertionError("modified "+k)
tiles=None
# Rebuild the display directly from all stored weights and display parameters.
rebuilt=np.zeros_like(v)
for i,meta in enumerate(report["sources"]):
    image=model.Image(req["scenes"][i],req)
    image.tone=meta
    image.stats=meta
    image.offset=meta["offset"]
    z,ok,flags,_=image.read((0,0,grid["width"],grid["height"]))
    tone,usable,_,_=image.quality(z,ok,flags)
    comp=renderer.components(tone,usable,req["options"]["feather_px"])
    rebuilt+=np.sum(w[i]*comp,axis=0)
expected=255*np.clip(rebuilt[valid],0,1)
if "unadjusted" in a:
    np.testing.assert_allclose(a["unadjusted"][valid],expected,atol=.00012)
    assert np.all(np.abs(a["tone_shift"][valid])<=10)
    assert report["transition"]["edges"]>0 and report["transition"]["max_increase"]<=1.5001
    assert report["transition"]["valid"]==valid.sum()
    assert not np.any(valid&(a["tone_guard"]>0)&(a["tone_shift"]!=0))
    assert report["transition"]==report2["transition"]
    if req["options"].get("halo_guard"):
        from dom_profiles import FLAGS,HALO
        r=report["transition"]
        assert r["version"]==2 and r["parameters"]["halo_px"]==HALO
        assert r["profile_filter"]["flags"]==FLAGS and r["profile_filter"]["guided"]==req["options"].get("sun_guided")
        for name,bit in FLAGS.items():
            assert int(((a["tone_review"][valid].astype("u4")&bit)!=0).sum())==r["profile_filter"]["counts"][name]
        _,v1=run("legacy",128,halo_guard=False)
        np.testing.assert_array_equal(v1["tone_shift"],a["tone_initial"])
        np.testing.assert_array_equal(v1["tone_guard"],a["tone_guard"])
        assert np.all(np.abs(a["tone_shift"][valid])<=np.abs(a["tone_initial"][valid]))
        assert np.all(a["tone_initial"][valid]*a["tone_shift"][valid]>=0.)
        for name in ("weights","source","risk","unadjusted","baseline","nac-iof","shadowcam-radiance"):
            np.testing.assert_array_equal(v1[name],a[name],err_msg=name)
    if guided:
        from dom_seam_tone import FLAGS,HALO
        r=report["transition"]
        assert r["version"]==3 and r["parameters"]["halo_px"]==HALO
        assert r["profile_filter"]["parent"]=="unadjusted" and "initial" not in r["profile_filter"]
        assert "tone_initial" not in a
        assert not np.any(np.abs(a["tone_shift"][valid])>3.20001)
        for name,bit in FLAGS.items():
            assert int(((a["tone_review"][valid].astype("u4")&bit)!=0).sum())==r["profile_filter"]["counts"][name]
        if req["options"].get("sun_guided"):
            assert not np.any(a["tone_shift"][valid & (a["illumination"]>=3)])
    _,original=run("disabled",128,transition=False,halo_guard=False,seam_tone=False)
    for role in original:
        np.testing.assert_array_equal(a["unadjusted" if role=="product" else role],original[role])
    expected=np.clip(expected+a["tone_shift"][valid],0,255)
np.testing.assert_allclose(a["product"][valid],expected,atol=.00012)

def box(step,action,x0,x1):
    return dict(action=action,step="ortho-"+str(step),vertices=[[x0,0],[x1,0],[x1,1],[x0,1]])
test,c=run("manual",89,fallback=True,rules=[box(0,"lock",.1,.25),box(0,"exclude",.25,.35),box(0,"lock",.95,1)])
assert c["source"][60,79]==1 and c["source"][60,132]!=1
assert np.isnan(c["product"][50,505]) and np.isnan(c["product"][50,170])
assert c["fallback"][30,414]==1 and not c["observations"][30,414]
assert c["fallback"][52,124]==1 and c["source"][52,124]==1
assert test["eligible"]["valid_pixels"]<report["eligible"]["valid_pixels"]
assert test["counts"]["manual"]>0
assert test["counts"]["fallback"]>0
# Compare local re-render with a full renderer using exactly the same frozen
# global transfer, registration evidence and source masks.
def revise(name,full):
    folder=base/name
    folder.mkdir()
    os.chdir(folder)
    operation=dict(files=parent,statistics=report,edits=[box(0,"exclude",.25,.35)],
                   window=[128,0,52,256],affected=[24,0,260,256],tiled=[0,0,384,256],
                   edge=128,blocks=8,recompute=8 if full else 6,full_replay=full)
    info=renderer.render(dict(req,rework=operation),edge=128)
    assert info["rework"]["unchanged_tiles"]>=2 and info["rework"]["verified"]==8
    assert info["rework"]["changed"]>0
    impact=info["rework"]["seam_edit"]
    assert impact["step"]=="ortho-0" and impact["selected"]["primary_after"]==0,impact
    output={k:inspect(f) for f,k in info["files"] if f.endswith(".tif")}
    selected=(x+.5>=.25*grid["width"])&(x+.5<.35*grid["width"])
    visible=np.isfinite(a["source"])&np.isfinite(output["source"])
    common=selected&visible
    import result_seams as seams
    window_test=dict(grid=dict(grid,mask=dict(grid["mask"],type="MultiPolygon")),window=operation["window"],
                     rule=operation["edits"][0],scene=1,sources=len(req["scenes"]),ortho=req["scenes"][0]["files"]["product"],
                     weights=parent["weights"],layers={k:parent[k] for k in ("source","product","count")})
    old=seams.preview(window_test)
    used=selected&np.any(w[0]>0,axis=0)
    assert old["weights"]["contributing"]==np.count_nonzero(used),old
    assert old["weights"]["secondary"]==np.count_nonzero(used&(a["source"]!=1)),old
    assert old["weights"]["detail"]==np.count_nonzero(selected&(w[0,2]>0)),old
    assert old["primary"]==impact["selected"]["primary_before"]==np.count_nonzero(selected&(a["source"]==1)),impact
    assert impact["selected"]["switched"]==np.count_nonzero(common&(a["source"]!=output["source"])),impact
    assert impact["selected"]["changed"]==np.count_nonzero(common&(a["product"]!=output["product"])),impact
    assert impact["surrounding"]["changed"]==np.count_nonzero(~selected&visible&(a["product"]!=output["product"])),impact
    return output
tile,full=revise("edit",False),revise("whole",True)
for k in full:
    assert np.array_equal(tile[k],full[k],equal_nan=True),k
# Terrain-only changes must recompute local support and carry the mask to
# the display without changing an unrelated tile. Compare to a native replay.
for i,scene in enumerate(req["scenes"]):
    path=base/("support-new-"+str(i)+".tif")
    ds=gdal.GetDriverByName("GTiff").CreateCopy(str(path),gdal.Open(scene["files"]["support"]))
    ds.GetRasterBand(1).WriteArray(np.full((10,12),16,"u4"),20,38)
    ds=None
    scene["files"]["support"]=str(path)
def replay(name,change=False):
    folder=base/name
    folder.mkdir()
    os.chdir(folder)
    stats=dict(report,sources=[dict(s) for s in report["sources"]])
    if change:
        stats["sources"][0]["noise"]+=.17
    operation=dict(files=parent,statistics=stats,window=[20,38,12,10],project=[0,0,256,256],
                   affected=[0,0,256,256],tiled=[0,0,256,256],reasons=[],
                   edge=128,blocks=8,recompute=4,full_replay=False)
    result=renderer.render(dict(req,refresh=operation),edge=128)
    r=result["refresh"]
    assert r["verified"]==8 and r["changed_layers"]["support"]>=1,r
    assert bool(r["full_replay"])==change,r
    assert r["recomputed"]==(8 if change else 4)
    return {k:inspect(f) for f,k in result["files"] if f.endswith(".tif")}
local=replay("local")
other=replay("remeasure",True)
_,all_again=run("new-replay",128)
for key in local:
    np.testing.assert_array_equal(local[key],all_again[key],err_msg=key)
    np.testing.assert_array_equal(other[key],all_again[key],err_msg=key)
print(json.dumps(report["counts"]))
"""


@unittest.skipUnless(PREFIX,"需要可用的 GDAL 科研环境")
class DisplayTest(unittest.TestCase):
    def test_real_geo_tiffs(self):
        self.compare("multiscale")

    def test_two_runs_with_same_step_and_distinct_original_tiffs(self):
        self.compare("multiscale",grouped=True)

    def test_adaptive_full_tiles_locks_and_rework(self):
        self.compare("adaptive")

    def test_transition_tiles_protection_and_local_replay(self):
        self.compare("adaptive",True)

    def test_adjoining_pair_approval_tiles_and_weight_replay(self):
        self.compare("adaptive",True,True)

    def test_illumination_selection_and_protection(self):
        self.compare("adaptive",True,True,True)

    def test_guard_edge_tiles_and_local_replay(self):
        self.compare("adaptive",True,True,True,True)

    def test_band_limits_with_and_without_illumination(self):
        for sun in (True,False):
            with self.subTest(sun=sun):
                self.compare("adaptive",transition=True,seam_pairs=sun,sun_guided=sun,halo_guard=True)

    def test_direct_guidance_no_initial_offset_and_replay(self):
        for sun in (True,False):
            with self.subTest(sun=sun):
                self.compare("adaptive",transition=True,seam_pairs=sun,sun_guided=sun,seam_tone=True)

    def test_source_review_layers_replay_and_no_pixel_changes(self):
        self.compare("adaptive",source_review=True)

    def compare(self,blend,transition=False,seam_pairs=False,sun_guided=False,guard_edges=False,
                halo_guard=False,seam_tone=False,source_review=False,grouped=False):
        name,proj,wkt,_=polar_projection("south")
        def ring(x,y,w,h):
            return [[u-256,128-v] for u,v in [(x,y),(x+w,y),(x+w,y+h),(x,y+h),(x,y)]]
        grid=dict(width=512,height=256,wkt=wkt,proj=proj,name=name,radius_m=1737400,
                  extent=[-256,-128,256,128],resolution_m=1,
                  mask=dict(coordinates=[[ring(1,1,510,254),ring(100,70,10,10)]]))
        req=dict(grid=grid,science=str(SCIENCE),run_id="fixture",scenes=[],grouped=grouped,
                 options=dict(dom_fusion.DEFAULTS,blend=blend,rules=[],transition=transition,seam_pairs=seam_pairs,
                              sun_guided=sun_guided,guard_edges=guard_edges,halo_guard=halo_guard,seam_tone=seam_tone,
                              source_review=source_review,parent_id="parent"))
        with tempfile.TemporaryDirectory() as root:
            summary=json.loads(run_gdal(Path(root),PREFIX,CODE,json.dumps(req),timeout=150))
            self.assertGreater(summary["mixed"],0)
            self.assertEqual(summary["fallback"],0)

