"""Retrying a stereo pair from an edited DEM must not lose or promote decisions."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from planetary_workbench import delivery_present,production_rematch as rem, rematch_edits, result_report
from planetary_workbench.domain import ValidationError
from planetary_workbench.production_grid import polar_projection
from planetary_workbench.terrain_fusion import DEFAULTS
from test_production_rasters import PREFIX,run_gdal
from test_result_view import FIXTURE,SCIENCE


class RematchEdits(unittest.TestCase):
    def setUp(self):
        self.orig=dict(id="a"*32,hash="a"*64,revision=1,reports={"merged":"first"},
             files=[dict(step="merged",role=k,path="old-"+k+".tif",sha256=k) for k in
                    ("product","source","fill","stereo","support","risks")])
        self.current=dict(self.orig,id="b"*32,hash="b"*64,revision=2,reports={"merged":"next"},
             files=[dict(f,path="new-"+f["role"]+".tif") for f in self.orig["files"]])
        self.record=dict(result=dict(rework=dict(verified=1,blocks=1,changed_layers={"product":1})))
        self.op=dict(id=self.orig["id"],hash=self.orig["hash"],action="revoke",sensor="shadowcam",
                     window=[6,8,5,6],reason="private")
        self.base=dict(options=dict(mode="terrain_fusion"),camera_solution=dict(id="verified"),
                       grids=dict(output=dict(width=60,height=60)),algorithm={"terrain_raster.py":"same"})
        self.child=dict(self.base,options=dict(self.base["options"],rework=self.op),
                        rework=dict(action=self.op["action"],window=self.op["window"],source=self.orig))
        self.args=dict(id=self.current["id"],hash=self.current["hash"],method="asp_bm")

    def collect(self):
        def source(root,tid,op):
            if op["id"]==self.orig["id"]:
                return self.base,dict(result={}),self.orig
            return self.child,self.record,self.current
        with patch.object(rematch_edits,"_source",side_effect=source), \
             patch("planetary_workbench.production_refresh._run",return_value=(None,None,self.base)), \
             patch.object(rem,"_records",return_value=(self.base,self.orig)):
            return rematch_edits.collect(None,"task",self.args)

    def test_preserves_edited_parent_and_distinct_measurements(self):
        old,link=self.collect()
        self.assertEqual(link["id"],self.current["id"])
        self.assertEqual(link["measurements"]["id"],self.orig["id"])
        self.assertNotIn("rework",old)
        self.assertEqual(link["edits"]["records"][0]["action"],"revoke")
        plan=dict(old,rematch=dict(source=link,core=[3,7,1,2]),estimate=1,warnings=[])
        rematch_edits.configure(plan,DEFAULTS)
        self.assertTrue(plan["rematch"]["edit_preview"][0]["overlap"])
        self.assertEqual(plan["estimate"],1+60*60*24)
        self.assertEqual({f["role"] for f in link["files"] if f["step"]=="before-1"},{"source","fill","product"})
        report=dict(rematch_edits=dict(version=1,kept=1,pending=0,rows=[dict(self.op,kept=1,pending=0,issues=[])]))
        data=result_report.assessment(report)
        self.assertNotIn("private",json.dumps(data))
        run=dict(id="b"*32,evaluation=[],plan_sha256="c"*64,history=[dict(id="merged",kind="dem",results=data)])
        sections=delivery_present.details(dict(primary=dict(step="merged"),executions=[run],repeat_note="",files=[]))
        row=next(s for s in sections if s["title"]=="重匹配后的历史修改复核")
        self.assertEqual(row["rows"][0][:4],["1","撤回采纳","1","0"])
        report["rematch_edits"]["inherited_from"]="a"*32
        run["history"][0]["results"]=result_report.assessment(report)
        sections=delivery_present.details(dict(primary=dict(step="merged"),executions=[run],repeat_note="",files=[]))
        row=next(s for s in sections if s["title"]=="重匹配后的历史修改复核")
        self.assertIn("上次重匹配 aaaaaaaa",row["note"])

    def test_rejects_changed_support_chain_and_grid(self):
        for change in (dict(camera_solution={}),dict(groups=[]),dict(grids={}),dict(weight_source={}),
                       dict(algorithm={"terrain_raster.py":"another"})):
            with self.subTest(change=change),patch.dict(self.child,change),self.assertRaises(ValidationError):
                self.collect()
        with patch.dict(self.current["files"][-1],sha256="replaced"),self.assertRaisesRegex(ValidationError,"依据"):
            self.collect()
        with patch.dict(self.record["result"]["rework"],verified=0),self.assertRaisesRegex(ValidationError,"核验"):
            self.collect()
        with patch.dict(self.child["rework"],source=dict(self.orig,hash="changed")),self.assertRaises(ValidationError):
            self.collect()

    @unittest.skipUnless(PREFIX,"需要 GDAL 科研环境")
    def test_replay_only_actually_changed_pixels_verify_full_halo_and_carry_pending(self):
        doc=dict(science=str(SCIENCE),south=polar_projection("south")[:3],opts=dict(DEFAULTS,weighting="local"))
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(run_gdal(Path(td),PREFIX,FIXTURE+SCENE,json.dumps(doc)).strip(),"ok")


    @unittest.skipUnless(PREFIX,"需要 GDAL 科研环境")
    def test_input_identity_and_full_width_audit(self):
        doc=dict(science=str(SCIENCE),south=polar_projection("south")[:3])
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(run_gdal(Path(td),PREFIX,FIXTURE+AUDIT,json.dumps(doc)).strip(),"ok")


AUDIT=r"""
import os,shutil
import rework_raster as edits
g=grid("south",[0,0,416,20])
z=np.full((20,416),3.,dtype="f4")
source=entry(g,"parent",z,np.ones_like(z,bool))["path"]
shutil.copyfile(source,"child.tif")
registry={"product":source}
req=dict(grid=g,rework=dict(files=registry,affected=[8,4,2,2],edge=384,blocks=2,recompute=1,full_replay=False))
def check_bindings():
    identity=edits._source_identity(registry)
    original={"product":tr.aligned(source,g)}
    return lambda:edits.audit(req,[["child.tif","product"]],original=original,identity=identity)
def reject(check,word):
    try:check()
    except ValueError as error:assert word in str(error),error
    else:raise AssertionError(word)
def mutate(path):
    ds=gdal.Open(path,gdal.GA_Update)
    ds.GetRasterBand(1).WriteArray(np.array([[4]],dtype="f4"),414,10)
    ds.FlushCache()
    ds=None

ready=check_bindings()
r=ready()
assert r['verified']==r['unchanged_tiles']==2
mutate("child.tif")
reject(ready,"影响范围之外")
shutil.copyfile(source,"child.tif")
old=os.stat(source)
shutil.copyfile(source,"new.tif")
os.replace("new.tif",source)
os.utime(source,ns=(old.st_atime_ns,old.st_mtime_ns))
reject(ready,"原始图层已变化")
ready=check_bindings()
mutate(source)
os.utime(source,ns=(old.st_atime_ns,old.st_mtime_ns))
reject(ready,"原始图层已变化")
# Also refuse a source replacement after the first audited tile.
shutil.copyfile("child.tif",source)
ready=check_bindings()
tiles=tr.tiles
def during(*args,**kwargs):
    for index,part in enumerate(tiles(*args,**kwargs)):
        yield part
        if not index:
            shutil.copyfile(source,"replacement.tif")
            os.replace("replacement.tif",source)
tr.tiles=during
reject(ready,"原始图层已变化")
print("ok")
"""

SCENE=r"""
import os
import terrain_merge as tm,terrain_review as review,rework_raster as patch,rematch_raster as rem
g=grid("south",[0,0,416,20])
opts=doc["opts"]
y,x=np.indices((20,416))
plane=np.ones_like(x,dtype="f4")*7
void=(y==8)&np.isin(x,[12,35,58,80,383,402])
fault=(x>=111)&(x<=114)&(y==8)
root=Path.cwd()
def data(src,k):
    return tr.aligned(src[k],g).ReadAsArray()
def registry(rec):
    return {role:str(Path(name).resolve()) for name,role in rec["files"] if name.endswith(".tif")}
def folder(name):
    path=root/name
    path.mkdir()
    os.chdir(path)
# Recreate independent files for every group/attempt. Only the fixture
# encoding is shared, never an inode, open dataset or measured result.
templates={}
def groups(changed):
    pairs=[]
    for i,sensor in enumerate(["nac","shadowcam","shadowcam"]):
        z=plane.copy()
        z[void]=np.nan
        n=np.full_like(x,5)
        if not i:
            z[fault]+=25
            n[fault]=1
            if changed:
                z[8,12]=6
                z[8,384]+=5
                z[8,113]+=2
        paths={}
        for role,val in dict(product=z,quality=1,accepted=n,angle=24,sigma=2,risks=0,
                         scatter=.01,**{"mean-ray":.01,"mean-lr":.1}).items():
            path=Path(str(i)+role+".tif")
            values=np.broadcast_to(val,x.shape)
            key=(role,values.dtype.str,values.shape,values.tobytes())
            if key in templates:
                assert not path.exists()
                path.write_bytes(templates[key])
            else:
                ds=tr.layer(str(path),g,"dem" if role=="product" else role,"fixture")
                tr.write(ds,0,0,values,np.ones_like(x,bool))
                ds=None
                templates[key]=path.read_bytes()
            paths[role]=str(path.resolve())
        pairs.append(dict(id=str(i),number=i,sensor=sensor,observations=["A",str(i)],files=paths))
    return pairs
tm.registrations=lambda req,ref:[dict(id=a["id"],status="anchor",correction_m=0.) for a in req["groups"]]
source=groups(False)
report=tm.merge(dict(grid=g,groups=source,run_id="base",options=opts))
base=registry(report)
assert report["fusion"]["weighting"]["counts"]["candidate_shadowcam"]==4,report["fusion"]["weighting"]
ref=entry(g,"ref",plane+17,np.ones_like(x,bool))["path"]
ref=str(Path(ref).resolve())
frames=[]
rows=[]
def run(op):
    global report
    old=registry(report)
    frames.append(old)
    folder("edit"+str(len(frames)))
    win=op["window"]
    r=dict(files=old,statistics=report["fusion"],action=op["action"],affected=win,window=win,
           edge=384,blocks=2,recompute=1 if win[0]+win[2]<=384 else 2,halo=6,full_replay=False)
    if report.get("rematch_edits"):
        r["rematch_edits"]=dict(report["rematch_edits"],inherited_from="original")
    if op["action"] in ("accept","revoke"):
        r["conflict_edit"]=review.preview(dict(grid=g,layers=old,operation=op))
    report=patch.repair_heights(dict(grid=g,run_id="edit",options=dict(opts,rework=op),rework=r,reference=ref))
    rows.append(dict(op,id=str(len(frames)),halo=6,expected=report["rework"]["changed_layers"]))
    return registry(report)
run(dict(action="interpolate",diameter_m=3,window=[6,4,384,8]))
run(dict(action="clear",window=[34,7,2,3]))
run(dict(action="lola",window=[57,7,2,3]))
run(dict(action="accept",sensor="shadowcam",window=[111,8,4,1]))
edited=run(dict(action="revoke",sensor="shadowcam",window=[111,8,1,1]))
assert data(edited,"fill")[8,[12,35,58,80,383,402,111,112]].tolist()==[1,0,2,1,1,0,0,4]
def retry(label,changed,previous=edited,prior=None,original=source):
    folder(label)
    pairs=groups(changed)
    req=dict(grid=g,groups=pairs,run_id=label,options=opts,reference=ref)
    rec=tm.merge(dict(req,reference=None))
    if changed:
        # New fusion risk independent of the stereo branch, no height inserted.
        ds=gdal.Open("fusion-risks.tif",gdal.GA_Update)
        ds.GetRasterBand(1).WriteArray(np.array([[4]],"u4"),80,8)
        ds=None
    current=registry(rec)
    baseline={k:data(current,k) for k in ("stereo","risks","support","valid_pairs","points")}
    edits=dict(inherited=len(rows) if prior else 0,records=rows,before=[] if prior else frames,
               pair_before=original[0]["files"],pair_after=pairs[0]["files"],
               prior=[{k:r[k] for k in ("kept","pending")} for r in prior["rows"]] if prior else [])
    req["patch"]=dict(old=previous,source="previous",window=[12,8,1,1],edits=edits)
    rec=rem.change(req,rec)
    after=registry(rec)
    for k,z in baseline.items():
        np.testing.assert_array_equal(data(after,k),z)
    return rec,after,pairs
same,kept,_=retry("same",False)
for k in ("product","source","fill"):
    np.testing.assert_array_equal(data(kept,k),data(edited,k))
info=same["rematch_edits"]
assert (info["kept"],info["pending"])==(9,0),info
assert data(kept,"edit_index")[8,[12,35,58,80,383,402,111,112]].tolist()==[1,2,3,1,1,0,5,4]
assert same["fusion"]["reviewed"]["shadowcam"]==3
assert same["rematch_extent"]["roles"]["product"]["window"] is None
rerun,after,pairs=retry("new",True)
result=rerun["rematch_edits"]
state=data(after,"edit_review")[8]
assert state[12]==2 and state[35]==state[58]==1 and state[80]==3,state[[12,35,58,80]]
assert state[383]==6 and state[402]==0,state[[383,402]]
assert np.all(state[111:115]>1),state[111:115]
updated_product=data(after,"product")
assert updated_product[8,12]==6 and updated_product[8,58]==24
assert updated_product[8,383]<-1e25
assert result["pending"]==7 and result["kept"]==2,result
assert rerun["rematch_delta"]["product"]["changed_outside"]>0
again,retained,_=retry("next",True,after,result,pairs)
for key in ("product","source","fill","edit_review"):
    np.testing.assert_array_equal(data(retained,key),data(after,key))
assert not list(Path.cwd().glob("carry-*"))
assert again["rematch_edits"]==result
assert data(edited,"fill")[8,383]==1

# Check the last band's registered evidence. Identical aggregate heights
# cannot prove the component clouds and their actual pixel support agree.
import rematch_protect as protect,delivery_raster as delivery
for role in ("cloud_heights","cloud_counts","cloud_origins"):
    paths=[]
    for index in (0,1):
        name=role+str(index)+".tif"
        ds=tm.weight_map(pairs,g,"fixture",name=name,kind=role)
        for band in range(1,4):
            a=plane.copy()
            if index and band==3:
                a[8,384]+=1
            ds.GetRasterBand(band).WriteArray(a)
        ds=None
        paths.append({role:name})
    evidence=protect._evidence(*paths,g,[role])
    diff=protect._different(evidence,[383,7,3,3])
    assert diff.sum()==1 and diff[1,1]

# Frame reuse is local to one restore. A path replaced underneath it must
# never reuse a stale read-only handle, even when modification times match.
read_frame=protect._frame_reader(g)
path=Path("test-frame.tif")
import shutil
shutil.copyfile(retained["source"],path)
first=read_frame(path)
assert first is read_frame(path)
assert first is not protect._frame_reader(g)(path)
updated=path.with_suffix(".tmp")
shutil.copyfile(retained["fill"],updated)
os.utime(updated,ns=(path.stat().st_atime_ns,path.stat().st_mtime_ns))
updated.replace(path)
assert first is not read_frame(path)
np.testing.assert_array_equal(read_frame(path).ReadAsArray(),data(retained,"fill"))
for name in ("hard-link","soft-link"):
    p=Path(name)
    if name=="hard-link":
        os.link(path,p)
    else:
        p.symlink_to(path)
    try:
        protect._local_file(p)
    except ValueError:
        pass
    else:
        raise AssertionError(name)
    p.unlink()

# Real categorical GeoTIFF / COG export and read-back, never public paths.
for role in ("edit_index","edit_review"):
    path=Path(retained[role])
    st=path.stat()
    e=dict(path=str(path),attrs=[st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns],grid=g,band=1,
           layer=dict(sha256=role,bands=1,type="category",role=role,id=role,unit="code"))
    for cog in (False,True):
        target=Path("portable")/(role+str(cog)+".tif")
        outcome=delivery.copy_map(e,target,Path("internal"),cog)
        assert outcome["resampling"]==("nearest" if cog else None)
        np.testing.assert_array_equal(gdal.Open(str(target)).ReadAsArray(),data(retained,role))

# Editing a cell again preserves the two immutable rematch status layers.
report=again
post=run(dict(action="clear",window=[58,8,1,1]))
assert report["rematch_edits"]==dict(result,inherited_from="original")
assert data(post,"fill")[8,58]==0
for role in ("edit_index","edit_review","stereo","support","valid_pairs"):
    np.testing.assert_array_equal(data(retained,role),data(post,role))
print("ok")
"""
