"""Manual conflict decisions on a small synthetic, registered terrain stack."""
import json
from pathlib import Path
import tempfile
import unittest

from planetary_workbench import production_derived as derived,production_rework as edit
from planetary_workbench.domain import ValidationError
from planetary_workbench.production_grid import polar_projection
from planetary_workbench.terrain_fusion import DEFAULTS
from test_production_rasters import PREFIX,run_gdal
from test_result_view import FIXTURE,SCIENCE


class ConflictReview(unittest.TestCase):
    def test_source_and_reason_are_required(self):
        change=dict(action="accept",id="a"*32,hash="0"*64,sensor="nac",window=[2,2,3,4],reason="核对另一侧落点")
        options=dict(mode=derived.TERRAIN,parent_id="b"*32,pair_ids=["1"*16,"2"*16],weighting="local")
        for action in ("accept","revoke"):
            op=dict(change,action=action)
            self.assertEqual(derived.options(dict(options,rework=op))["rework"],op)
        for bad in (dict(sensor="all"),dict(reason=" "),dict(reason=1),dict(reason="a"*181),
                    dict(action="clear"),dict(path="/tmp"),dict(window=[2,1,0,2])):
            with self.assertRaises(ValidationError):
                edit.settings(dict(change,**bad),derived.TERRAIN)
        with self.assertRaises(ValidationError):
            edit.settings(change,derived.DISPLAY)

    @unittest.skipUnless(PREFIX,"需要 GDAL 科研环境")
    def test_manual_scope_provenance_withdrawal_and_holdout(self):
        req=dict(science=str(SCIENCE),south=polar_projection("south")[:3],
                 options=dict(DEFAULTS,weighting="local"))
        with tempfile.TemporaryDirectory() as root:
            self.assertEqual(run_gdal(Path(root),PREFIX,FIXTURE+SCENE,json.dumps(req)).strip(),"ok")
            from planetary_workbench.archive_files import attrs
            grid=json.loads((Path(root)/"grid.json").read_text())
            files=[]
            for role,name in dict(product="final-DEM",stereo="stereo-DEM",source="final-source",
                                  fill="fill-mask",risks="fusion-risks").items():
                path=(Path(root)/(name+".tif")).resolve()
                files.append(dict(role=role,path=str(path),attrs=attrs(path.stat())))
            preview=dict(recompute=1,edge=384,halo=6)
            plan=dict(grids=dict(output=grid),rework=preview,warnings=[])
            op=dict(action="interpolate",window=[4,3,8,6],diameter_m=3)
            edit._fill_preview(plan,dict(files=files),op,PREFIX,15.)
            self.assertEqual(preview.pop("fill_preview")["gained"],1)
            preview["recompute"]=13
            edit._fill_preview(plan,dict(files=files),op,PREFIX,15.)
            self.assertNotIn("fill_preview",preview)
            self.assertIn("未逐格预演",plan["warnings"][-1])
            preview["recompute"]=1
            files[0]["attrs"]=[]
            with self.assertRaises(ValidationError):
                edit._fill_preview(plan,dict(files=files),op,PREFIX,15.)


SCENE=r"""
import os
import terrain_merge as tm,terrain_review as review,rework_raster as patch
import height_residuals as laser,ortho_support as ortho
g=grid("south",[0,0,20,14])
Path("grid.json").write_text(json.dumps(g))
opts=doc["options"]
y,x=np.indices((14,20))
base=x*.1+y*.05
fault=(x>=8)&(x<=11)&(y>=6)&(y<8)
groups=[]
for i,sensor in enumerate(["nac","shadowcam","shadowcam"]):
    h=base.copy()
    h[4,4]=np.nan
    n=5*np.ones_like(x)
    if not i:
        h[fault]+=25
        n[fault]=1
    files={}
    for role,val in dict(product=h,quality=1,accepted=n,angle=24,sigma=2,risks=0,
            scatter=.01,**{"mean-ray":.01,"mean-lr":.1}).items():
        path=Path(str(i)+role+".tif")
        ds=tr.layer(str(path),g,"dem" if role=="product" else role,"fixture")
        tr.write(ds,0,0,np.broadcast_to(val,x.shape),np.ones_like(x,bool))
        ds=None
        files[role]=str(path.resolve())
    groups.append(dict(id=str(i),number=i,sensor=sensor,observations=["A",str(i)],files=files))
# Registration is a fixed assumption of this fixture, not an accuracy result.
tm.registrations=lambda req,ref: [dict(id=a["id"],status="anchor",correction_m=0.) for a in groups]
result=tm.merge(dict(grid=g,groups=groups,run_id="source",options=opts))
assert result["fusion"]["weighting"]["counts"]["candidate_shadowcam"]==8
def registry(r):
    return {role:str(Path(name).resolve()) for name,role in r["files"] if name.endswith(".tif")}
def data(files,role):
    return gdal.Open(files[role]).ReadAsArray()
original=registry(result)
win=[9,6,2,2]
op=dict(action="accept",sensor="shadowcam",window=win,reason="核对")
def preview(files,op):
    return review.preview(dict(grid=g,layers=files,operation=op))
def run(folder,report,files,op,reference=None):
    Path(folder).mkdir()
    os.chdir(folder)
    w=op["window"]
    r=dict(files=files,statistics=report["fusion"],action=op["action"],affected=w,window=w,
           edge=10,blocks=4,recompute=2,halo=6 if "diameter_m" in op else 0,full_replay=False)
    if op["action"] in ("accept","revoke"):
        r["conflict_edit"]=preview(files,op)
    else:
        import result_worker
        r["fill_preview"]=result_worker.request(dict(action="terrain_fill_preview",grid=g,operation=op,
            layers=files,edge=r["edge"],halo=r["halo"],reference=reference,conflict_m=opts["conflict_m"]))
    q=dict(grid=g,run_id=folder,options=dict(opts,rework=op),rework=r,reference=reference)
    out=patch.repair_heights(q)
    if "fill_preview" in r:
        out["preview_counts"]=r["fill_preview"]
    return out,registry(out)
assert preview(original,dict(op,sensor="nac"))["change"]==0
assert preview(original,op)["change"]==4
edited,accepted=run("accept",result,original,op)
assert edited["fusion"]["reviewed"]==dict(nac=0,shadowcam=4)
assert edited["fusion"]["stereo"]==result["fusion"]["stereo"]
assert edited["raster"]["valid_pixels"]==result["raster"]["valid_pixels"]+4
assert edited["rework"]["changed_layers"]==dict(product=4,source=4,fill=4)
assert data(accepted,"source")[6,9]==7 and data(accepted,"fill")[6,9]==4
assert data(accepted,"product")[6,9]==data(original,"shadowcam")[6,9]
assert data(accepted,"product")[6,8]==data(original,"product")[6,8]
assert data(original,"source")[6,9]==0
assert preview(accepted,op)["change"]==0
z=tm.read(tr.aligned(accepted["product"],g),[0,0,20,14])
one=np.array([1.])
_,status,s=laser.interpolate(z,data(accepted,"fill"),9*one,6*one,one,one,[(0.,0.)])
assert s[0]==4 and laser.FILL[s[0]]=="reviewed" and status[0]==0
tag,_=ortho.evidence(g,g,win,1,*[tr.aligned(accepted[k],g) for k in ("product","fill","risks")])
assert np.all(tag==ortho.FLAGS["reviewed_height"]|ortho.FLAGS["terrain_risk"])
same,cleared=run("clear",edited,accepted,dict(action="clear",window=win))
assert not same["rework"]["changed_layers"]
back,revoked=run("revoke",same,cleared,dict(op,action="revoke"))
assert back["rework"]["lost"]==4 and back["fusion"]["reviewed"]==dict(nac=0,shadowcam=0)
for role in original:
    np.testing.assert_array_equal(data(original,role),data(revoked,role),err_msg=role)
w=[4,3,8,6]
filled,f=run("interpolate",edited,accepted,dict(action="interpolate",window=w,diameter_m=3))
assert filled["preview_counts"]==dict(area=48,void=9,protected=8,previous_fill=0,
        gained=1,lost=0,changed=0,retagged=0),filled["preview_counts"]
assert data(f,"fill")[4,4]==1
ds=tr.layer("reference.tif",g,"dem","fixture",unit="m")
tr.write(ds,0,0,base+10,np.ones_like(x,bool))
ds=None
ref,rf=run("replace",filled,f,dict(action="lola",window=w),str(Path("reference.tif").resolve()))
assert ref["preview_counts"]==dict(area=48,void=9,protected=8,previous_fill=1,
        gained=0,lost=0,changed=1,retagged=1),ref["preview_counts"]
assert data(rf,"fill")[4,4]==2 and data(rf,"fill")[6,9]==4
final,cl=run("remove",ref,rf,dict(action="clear",window=w))
assert final["preview_counts"]["lost"]==1
np.testing.assert_array_equal(data(accepted,"product"),data(cl,"product"))
try:
    preview(dict(original,candidate=original["nac"]),op)
except ValueError:
    pass
else:
    raise AssertionError("wrong sensor candidate accepted")
print("ok")
"""
