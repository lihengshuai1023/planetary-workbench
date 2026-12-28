"""Grid edges, component paging, real support and registered-only queries."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock,patch

from planetary_workbench import result_issues
from planetary_workbench.auditstate import fingerprint
from planetary_workbench.domain import ValidationError
from planetary_workbench.production_grid import polar_projection
from planetary_workbench.result_issues import PRIMARY,scope
from test_production_rasters import run_gdal,AVAILABLE,PREFIX
from test_result_view import SCIENCE,FIXTURE


NATIVE=FIXTURE+r"""
import result_diagnostics as rd
import ortho_support as sup

def case(name,data,ctx,win=None,terrain=None,kernel=None,flags=None):
    d=Path(name)
    d.mkdir()
    g=data["grid"]
    step=dict(work=dict(path=name,win=win or [0,0,g["width"],g["height"]]),entry=data,
              context=ctx,terrain=terrain,kernel=kernel,bits=doc["bits"],flags=flags or {},targets={})
    return step,rd.diagnose(step)
# Two irregular components cross a block edge and an inner exclusion ring.
g=grid("south",[0,0,559,76])
g["mask"]["coordinates"][0].append([[280,20],[290,20],[290,27],[280,27],[280,20]])
ok=np.ones((76,559),bool)
z=np.zeros(ok.shape,"f4")
z[50,14]=90
ok[31,492:529]=False
ok[32,512]=False
ok[37,0:6]=False
ok[4,5:175:2]=False
ok[52,278:291]=False
q=entry(g,"a",z,ok); q["layer"]["kind"]="dem"
m=np.ones_like(ok)
pts=entry(g,"count",np.ones_like(z),m)
params,qa=case("primary",q,dict(direct_count=pts))
assert qa["missing"]==38+6+85+3,qa
assert qa["pixels"]==559*76-70
assert qa["gap"]["interior"]==86,qa["gap"]
assert qa["gap"]["largest"]==38
assert qa["gap"]["count"]==89
assert qa["totals"]["spike"]==5 and qa["valid_risk"]==5
assert qa["totals"]["rejected"]==qa["missing"]
assert qa["totals"]["no_points"]==0
assert qa["review"]["rejected"]["pixels"]==qa["missing"]
# A real zero, a masked count and two populated cells at a DEM void.
mini=grid("south",[0,0,7,7])
mini_z=np.zeros((7,7),"f4")
mini_mask=np.ones((7,7),bool);mini_mask[3,1:5]=False
mini_dem=entry(mini,"hit_dem",mini_z,mini_mask)
mini_dem["layer"]["kind"]="dem"
mini_n=np.ones((7,7),"f4");mini_n[3,1:5]=[16,23,0,99];mini_n[2,2]=0
mini_ok=np.ones((7,7),bool);mini_ok[3,4]=False
hits=entry(mini,"hit_support",mini_n,mini_ok)
simple,measured=case("partial_support",mini_dem,dict(direct_count=hits))
assert measured["direct_unknown"]==1
assert [measured["totals"][k] for k in ("rejected","indirect","no_points","unknown")]==[2,1,1,1]
assert "ungridded_ray_m" not in measured
ray_data=np.full((7,7),99,dtype="f4")
ray_data[3,1:5]=[.25,.75,20,25]
ray=entry(mini,"rays",ray_data,single_ok:=np.ones((7,7),bool))
_,measured_ray=case("rays_whole",mini_dem,dict(direct_count=hits,ray_error=ray))
assert measured_ray["ungridded_ray_m"]==dict(n=2,minimum=.25,maximum=.75)
assert measured_ray["totals"]==measured["totals"]
single_ok[3,2]=False
partial=entry(mini,"rays_partial",ray_data,single_ok)
_,partial_ray=case("rays_subset",mini_dem,dict(direct_count=hits,ray_error=partial))
assert partial_ray["ungridded_ray_m"]==dict(n=1,minimum=.25,maximum=.25)
_,local=case("rays_window",mini_dem,dict(direct_count=hits,ray_error=ray),win=[2,2,3,3])
assert local["ungridded_ray_m"]==dict(n=1,minimum=.75,maximum=.75)
hit=rd.page(dict(simple,review="rejected",page=0))["items"][0]
assert (hit["pixels"],hit["metric"],hit["row"],hit["col"])==(2,23,3,2),hit
single=np.ones((7,7),bool)
low=entry(mini,"one_support",single.astype("f4"),single)
many=entry(mini,"two_support",single.astype("f4")*2,single)
strict=dict(simple,context=dict(valid_pairs=many,disjoint=low),targets=dict(repeat=2,repeat_basis="disjoint"),
            work=dict(path="disjoint_check",win=[0,0,7,7]))
Path("disjoint_check").mkdir()
assert rd.diagnose(strict)["totals"]["weak"]==45
Path("old_check").mkdir()
old=dict(strict,restore_v2=True,work=dict(path="old_check",win=[0,0,7,7]))
assert rd.diagnose(old)["totals"]["weak"]==0
Path("missing_check").mkdir()
absent=dict(strict,context=dict(valid_pairs=many),work=dict(path="missing_check",win=[0,0,7,7]))
a=rd.diagnose(absent)
assert a["totals"]["weak"]==0 and a["totals"]["unverified"]==45
assert qa["peaks"][0]["delta"]==90
point=tuple(map(float,rr.coordinates(g,173,4)))
found=rd.page(dict(params,point=point,page=0))
assert found["hit_page"]==1 and found["hit"] in found["items"]
assert found["hit_bits"]==doc["bits"]["rejected"]
assert found["hit"]["compactness"]==1 and found["hit"]["equivalent_width_m"]==1
large=rd.page(dict(params,page=0,point=None))["items"][0]
assert large["perimeter_m"]==78 and large["potential"]==38 and large["equivalent_width_m"]==1
assert large["box_fraction"]<.6
import delivery_vectors as dv, csv
from osgeo import ogr
folder=Path("shapes")
folder.mkdir()
legend={k:[k,k] for k in doc["bits"]}
largest=dv.table(Path("primary"),g,doc["bits"],folder,legend)[0]
assert largest["gap_id"]==large["id"]
assert next(dv.gaps(Path("primary"),g,doc["bits"],sampled=True))["potential"] is None
with (folder/"gaps.csv").open(encoding="utf-8-sig") as handle:
    saved=next(csv.DictReader(handle))
dv.write(folder,Path("primary"),params,qa)
ds=ogr.Open(str(folder/"quality.gpkg"))
gaps=ds.GetLayerByName("gaps")
gaps.SetAttributeFilter("gap_id="+str(large["id"]))
feature=gaps.GetNextFeature()
for key in ("perimeter_m","equivalent_width_m","compactness","box_fraction","potential"):
    assert feature.GetField(key)==float(saved[key])==largest[key]==large[key],key
ds=None
for sort in ["width","gain"]:
    assert rd.page(dict(params,point=point,page=0,sort=sort))["hit"]==found["hit"]
def send(params,win,**filters):
    g=params["entry"]["grid"]
    return rd.transfer(dict(entry=params["entry"],window=win,voids=False,destination=dict(g,spacing=1.),
                            target=dict(work=params["work"],**filters)))["pixels"]
assert send(params,[0,0,559,76],gap=found["hit"]["id"])==1
assert send(params,[0,0,559,76],bit=doc["bits"]["spike"])==5
assert send(params,[0,0,559,76],bit=doc["bits"]["rejected"])==qa["missing"]
assert send(params,[510,31,8,3],bit=doc["bits"]["rejected"])==9
import base64,zlib
coarse=dict(g,spacing=10.,width=56,height=8)
transfer=rd.transfer(dict(entry=q,window=[510,31,8,3],voids=False,destination=coarse,population=True,
                          target=dict(work=params["work"],bit=doc["bits"]["rejected"]),reasons=doc["bits"]))
counts=np.frombuffer(zlib.decompress(base64.b64decode(transfer["population"])),dtype="<u4")
assert counts.max()==counts.sum()==9 and transfer["causes"]==dict(rejected=9)
assert send(params,[0,0,559,76],gap=found["hit"]["id"],require=doc["bits"]["rejected"])==1
assert send(params,[0,0,559,76],gap=found["hit"]["id"],require=doc["bits"]["centre"])==0
clipped,_=case("clip_spike",q,{},win=[7,39,92,21])
assert send(clipped,[10,46,9,9],bit=doc["bits"]["spike"])==5
looked=rd.page(dict(params,gap_id=found["hit"]["id"],page=0))
assert looked["hit"]==found["hit"] and looked["items"]==found["items"] and looked["page"]==1
for i in (0,90,-1):
    try:
        rd.page(dict(params,gap_id=i,page=0))
    except ValueError:
        pass
    else:
        raise AssertionError(i)
miss=rd.page(dict(params,point=(285.,21.),page=1))
assert not miss["inside"] and not miss["hit_bits"] and not miss["hit"]
assert rd.page(dict(params,point=(-.1,11.),page=0))["outside"]
assert rd.overlay(dict(params,tile=[1,0],scale=2,issue_bit=0)).startswith(b"\x89PNG")
partial,pt=case("partial",q,{},[500,17,50,44])
assert pt["clipped"] and pt["gap"]["interior"]==0 and pt["missing"]==30
assert rd.page(dict(partial,point=(465.,34.),page=0))["outside"]
# A padded surface supports the outer edge of the AOI. Two independent
# holes affect a common set of destination pixels only when both restored.
g=grid("south",[0,0,29,29])
dg=grid("south",[-5,-5,34,34])
m=np.ones((39,39),bool)
m[18,18]=False
m[18,20]=False
dem=entry(dg,"pad",m.astype("f4"),m)
tag,_=sup.evidence(g,dg,(0,0,29,29),4,rr.dataset(dem))
ok=(tag&131)==0
o=entry(g,"ortho",np.full(ok.shape,-1),ok)
o["layer"].update(kind="ortho",type="image")
raw,b=case("ortho-old",o,{},terrain=dem)
assert b["kernel"]==4 and not b["kernel_verified"],b
assert b["totals"]["centre"]==2 and b["totals"]["neighbour"]==22
assert b["support"]["separate"]==16 and b["support"]["combined"]==24,b
assert b["gap"]["potential"]==24
assert rd.page(dict(raw,point=tuple(map(float,rr.coordinates(g,13,13))),page=0))["hit_bits"]==1
_,bounded=case("small",o,{},[0,0,9,9],dem)
assert bounded["kernel"]==4 and bounded["missing"]==0
_,a=case("measured",o,{},terrain=dem,kernel=4)
assert a["kernel_verified"] and a["gap"]==b["gap"]
# An additional camera omission makes the sampling rule unknowable.
ok[1,1]=False
q=entry(g,"extra",np.zeros_like(ok),ok)
q["layer"].update(kind="ortho",type="image")
_,c=case("uncertain",q,{},terrain=dem)
assert c["kernel"] is None and c["totals"]["neighbour"]==0 and c["totals"]["unknown"]==23
assert c["totals"]["centre"]==2
assert c["gap"]["potential"]==0
assert c["near_missing_height"]==22 and "near_missing_height" not in a and "near_missing_height" not in b
# A clipped window must still use DEM pixels outside its display boundary.
_,patch=case("one-adjacent",q,{},[12,12,1,1],dem)
assert patch["totals"]["unknown"]==patch["near_missing_height"]==1
_,far=case("one-far",q,{},[1,1,1,1],dem)
assert far["totals"]["unknown"]==1 and "near_missing_height" not in far
# Larger unknown void comes first by area, smaller supported square by width and gain.
cover=np.ones((29,29),bool)
cover[2,1:12]=False
cover[5:8,5:8]=False
de=entry(g,"two-voids",np.zeros_like(cover),cover)
de["layer"]["kind"]="dem"
direct=np.zeros(cover.shape,"f4");direct[5:8,5:8]=1
mix,_=case("sort-voids",de,dict(direct_count=entry(g,"direct",direct,np.ones_like(cover))))
for ordering,n in [("area",11),("width",9),("gain",9)]:
    hit=rd.page(dict(mix,point=None,page=0,sort=ordering))["items"][0]
    assert hit["pixels"]==n and hit["potential"]==(9 if n==9 else 0),hit
# A cross-camera conflict remains a void even when it has a review candidate.
# The extreme and a valid same-source conflict are both locatable.
g=grid("south",[0,0,1100,18])
z=np.zeros((18,1100),"f4"); valid=np.ones_like(z,bool)
risk=z.copy(); dz=z.copy(); codes=z.copy()
risk[8,5::64]=4; dz[8,5::64]=11; dz[8,517]=-34; codes[8,517]=5
risk[9,517]=1; risk[10,518]=2; risk[11,518]=4;dz[11,518]=14
q=entry(g,"mixed",z,risk!=4);q["layer"]["kind"]="dem"
ctx=dict(risks=entry(g,"flags",risk,valid),difference=entry(g,"delta",dz,valid),
         decision=entry(g,"decide",codes,valid))
ctx["decision"]["layer"]["decisions"]=dict(unresolved=3,candidate_shadowcam=5)
signs=dict(cross_conflict=4,nac_conflict=1,shadowcam_conflict=2)
raw,a=case("merged",q,ctx,flags=signs)
assert a["review"]["cross"]["pixels"]==19 and a["missing"]==19,a
assert a["review"]["cross"]["windows"]==18 and a["review"]["nac"]["pixels"]==1
assert a["review"]["shadowcam"]["windows"]==1 and a["valid_risk"]==2
first=rd.page(dict(raw,review="cross",page=0))
item=first["items"][0]
assert (item["metric"],item["code"],item["row"],item["col"])==(-34.,5,8,517),item
assert item["bounds"]==[512,0,64,18] and item["pixels"]==2
assert item["decisions"]["candidate_shadowcam"]==item["decisions"]["unknown"]==1
assert item["representative"]=="candidate_shadowcam"
assert a["review"]["cross"]["decisions"]["unknown"]==18
assert send(raw,item["bounds"],bit=doc["bits"]["conflict"])==4
assert send(raw,item["bounds"],risk=ctx["risks"],bit=signs["cross_conflict"])==2
last=rd.page(dict(raw,review="cross",page=12))
assert last["page"]==1 and last["items"][-1]["number"]==18
assert sum(k["pixels"] for k in first["items"]+last["items"])==19
assert a["missing_conflicts"]==19
# A single 64x64 box contains three conflict types. The displayed alpha
# must select exactly the grid cells that can go into a scoped revision.
for kind,n in (("cross",2),("shadowcam",1),("nac",1),("all",4)):
    selector=a["review"][kind]["overlay_bit"] if kind!="all" else doc["bits"]["conflict"]
    png=rd.overlay(dict(raw,tile=[512//rr.TILE,0],scale=1,issue_bit=selector))
    gdal.FileFromMemBuffer("/vsimem/merged.png",png)
    rgba=gdal.Open("/vsimem/merged.png").ReadAsArray()[:,:,:64]
    gdal.Unlink("/vsimem/merged.png")
    assert np.count_nonzero(rgba[3])==n and np.all(rgba[0][rgba[3]>0]==246),kind
    if kind!="all":
        assert np.array_equal(rgba[3,:18,:]>0, (risk[:,512:576].astype("u4")&signs[kind+"_conflict"])!=0)
probe=rd.page(dict(raw,point=tuple(map(float,rr.coordinates(g,517,8))),page=0))
assert probe["hit_bits"]==probe["hit"]["bits"]==doc["bits"]["conflict"],probe
import csv
import delivery_vectors as dv
export=Path("portable");export.mkdir()
ctx["decision"]["layer"]["codes"]={"5":"ShadowCam 候选 · 未采用"}
dv.site_table(Path("merged"),g,a,ctx,export)
with (export/"review-sites.csv").open(encoding="utf-8-sig") as f:
    rows=list(csv.DictReader(f))
assert len(rows)==20 and rows[17]["site_id"]=="cross-18",rows[-3:]
assert rows[0]["metric"]=="-34.0" and rows[0]["missing"]=="1" and rows[0]["verdict"].endswith("未采用")
assert rows[0]["win_candidate_shadowcam"]==rows[0]["win_unknown"]=="1" and rows[0]["code"]=="5"
assert rows[0]["win_accepted"]=="0" and rows[-1]["win_unknown"]==""
assert rows[-1]["metric"]=="" and rows[-1]["missing"]=="0"
assert a["sample_sites"][0]["site_id"]=="cross-1"
assert (float(rows[0]["x_m"]),float(rows[0]["y_m"]))==(517.5,9.5)
result=dv.write(export,Path("merged"),raw,a)
assert result["review_sites"]==20 and result["aoi"]==1,result
piece,sub=case("masked",q,dict(risks=ctx["risks"]),[500,3,22,9],flags=signs)
site=rd.page(dict(piece,review="cross",page=0))["items"][0]
assert site["metric"] is None and site["bounds"]==[512,3,10,9]
assert sub["review"]["cross"]["pixels"]==2
assert site["decisions"]["unknown"]==2
assert site["representative"]=="unknown"
ambiguous=dict(ctx["decision"],layer=dict(ctx["decision"]["layer"],decisions=dict(unresolved=5,candidate_shadowcam=5)))
piece,sub=case("ambiguous",q,dict(ctx,decision=ambiguous),[500,3,22,9],flags=signs)
site=rd.page(dict(piece,review="cross",page=0))["items"][0]
assert site["code"]==5 and site["decisions"]["unknown"]==2 and site["representative"]=="unknown"
# Window evidence is limited to the selected conflict mask. A retained
# elevation can have zero direct points. Do not turn unknown counts into 0.
from result_pair_window import evaluate as pair_window
import copy
pflags=dict(no_raster=128,angle=4,sigma=256,unknown_geometry=2,isolated_spike=16,dispersion=64,ray_or_lr=8)
test=z.copy();test[8,517]=4|16|8;test[11,518]=128|4|16
pts=z.copy();pts[9,517]=1
pair=dict(id="A",product=entry(g,"height-a",z,test!=148),risks=entry(g,"screen-a",test,valid),
          flags=pflags,points=entry(g,"hits-a",pts,valid))
legacy=dict(id="B",product=entry(g,"height-b",z,valid))
req=dict(grid=g,window=item["bounds"],region="cross",mask=ctx["risks"],bit=4,pairs=[pair,legacy])
ans=pair_window(req)
assert "conflicts" not in ans
ev=dict(difference=ctx["difference"],decision=ctx["decision"],nac_reason=pair["risks"])
ev["nac_reason"]["layer"]["bits"]={"8":"互检风险","16":"局部突变"}
mix=dict(req,evidence=ev,decisions=dict(unresolved=3,candidate_shadowcam=5))
detail=pair_window(mix)["conflicts"]
assert detail["decisions"]==[dict(kind="candidate_shadowcam",cells=1,row=8,column=517,delta=-34)]
assert detail["unknown"]==1 and detail["difference"]["median"]==-10
assert detail["reasons"]["nac"]["items"][0]["cells"]==2
assert "shadowcam" not in detail["reasons"]
ra,rb=ans["pairs"]
assert ans["total"]==2 and ra["valid"]==ra["missing"]==ra["indirect"]==ra["weak"]==ra["abnormal"]==1,ans
assert ra["direct"]==0 and ra["no_raster"]==1 and ra["evidence_unknown"]==0
assert rb["direct"] is None and rb["weak"] is None and rb["points_unknown"]==rb["evidence_unknown"]==2
whole=pair_window(dict(req,region="area"))
assert whole["total"]==64*18 and whole["pairs"][0]["direct"]==1
clipped=copy.deepcopy(g)
clipped["mask"]["coordinates"][0].append([[517,9],[518,9],[518,10],[517,10],[517,9]])
assert pair_window(dict(req,grid=clipped))["total"]==1
single=pair_window(dict(mix,grid=clipped))["conflicts"]
assert not single["decisions"] and single["difference"]["median"]==14 and single["unknown"]==1
# Seam on a 512-pixel processing edge, with a hole and a valid negative shift.
tone=z.copy();tone[:,512:]=82;tone[4,512]=140
label=z+1;label[:,512:]=2
g["mask"]["coordinates"][0].append([[511,1],[513,1],[513,3],[511,3],[511,1]])
label[5,512]=0
tone[6,512]=48
ok=valid.copy();ok[7,512]=False
q=entry(g,"dom",tone,ok);q["layer"].update(kind="dom_fusion",type="image")
code=z.copy();code[4,511]=3
shift=z.copy();shift[4,511]=-2.25
ctx=dict(source=entry(g,"primary-source",label,valid),risk=entry(g,"dom-risk",z,valid),
         seam_code=entry(g,"seam-check",code,valid),seam_shift=entry(g,"seam-shift",shift,valid))
raw,a=case("seams",q,ctx,flags=dict(displacement=1,disagreement=2,registration_unknown=4))
assert a["review"]["seam"]["pixels"]==26 and a["totals"]["seam"]==26,a
assert a["review"]["registration"]["pixels"]==1
first=rd.page(dict(raw,review="seam",page=0))["items"]
assert [(v["row"],v["col"],v["metric"]) for v in first]==[(4,511,140),(4,512,140)],first
before=tone.copy()
before[4,512]=151
ctx["unadjusted"]=entry(g,"tone-before",before,ok)
def neighbours(col,row):
    return rr.probe(dict(entry=q,context=ctx,point=rr.coordinates(g,col,row)))["seam_neighbours"]
adj=neighbours(511,4)
assert adj==[dict(row=4,column=512,primary=1,other=2,value=140.,delta=140.,before=151.)],adj
assert neighbours(512,4)[0]["before"]==-151.
assert not neighbours(511,5) and not neighbours(511,7)
outside=rr.probe(dict(entry=q,context=ctx,point=rr.coordinates(g,511,16)))
assert not outside["inside"] and not outside.get("seam_neighbours")
assert not neighbours(0,0) and not neighbours(1099,4)
assert rr.seam_neighbours(q,{},511,4)==[]
del ctx["unadjusted"]
assert "before" not in neighbours(511,4)[0]
reg=rd.page(dict(raw,review="registration",page=0))["items"][0]
assert reg["metric"]==-2.25 and reg["code"]==3
assert np.array_equal(rd.seam_jump(q,ctx["source"],(510,3,4,8)),
                      rd.seam_jump(q,ctx["source"],(0,0,1100,18))[3:11,510:514])
print("done")
"""


SCREEN=FIXTURE+r"""
import result_diagnostics as rd
g=grid("south",[0,0,3,3])
valid=np.ones((3,3),bool)
valid[1,:2]=False
values=np.ones((3,3),"f4")
dem=entry(g,"dem",values,valid)
values[:]=0
values[1,1]=2
values[1,0]=values[0,2]=values[0,0]=1
counts=entry(g,"hits",values,np.ones_like(valid))
# At the south pole these rays land at (row, col) (1,1) twice,
# (1,0), (0,2), (0,0). The last two cells already have DEM values.
with gdal.GetDriverByName("GTiff").Create("points.tif",5,1,4,gdal.GDT_Float32) as ds:
    for i,band in enumerate(([1.5]*3+[2.5]*2,[1.5,1.5,.5,2.5,.5],[-1737400.]*5,[.32,.45,.25,8.,6.]),1):
        ds.GetRasterBand(i).WriteArray(np.array([band],"f4"))
st=Path("points.tif").stat()
cloud=dict(path="points.tif",attrs=[st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns])
req=dict(entry=dem,direct=counts,cloud=cloud,inside=5,shape=[1,5],cutoff=.25)
known=rd.screening(req)
assert known["points"]==3 and known["cells"]==2 and known["all_above"]==1
assert known["near"]==1 and known["above"]==2
legacy=rd.screening(dict(req,cutoff=None))
assert legacy["minimum"]==known["minimum"]==.25 and abs(legacy["maximum"]-.45)<1e-6
assert legacy["points"]==3 and legacy["cells"]==2
assert all(legacy[k] is None for k in ("near","above","all_above","tolerance","cutoff"))
for diff in (dict(inside=4),dict(shape=[5,1]),dict(shape=[4096,3073]),dict(cutoff=0),
             dict(cutoff=False),dict(cutoff=float("inf"))):
    try:
        rd.screening({**req,**diff})
        raise AssertionError(diff)
    except ValueError:
        pass
print("done")
"""


HEIGHT=FIXTURE+r"""
import result_diagnostics as rd
import delivery_raster as dr

g=grid("south",[0,0,5,3])
g["mask"]["coordinates"][0][0]=[[0,.7],[0,3],[5,3],[5,.7],[0,.7]]
values=np.ones((3,5),"f4")
valid=np.zeros_like(values,bool)
valid[0,:2]=True
product=entry(g,"residual",values,valid)
product["layer"].update(kind="height_check",type="residual",range=[-2,2])
above=entry(g,"above",values,valid)
counts=np.zeros_like(values)
counts[0]=[1,2,3,0,1]
counts[1]=[0,1,0,-1,.5]
counts[2]=1  # The grid centres of this row are outside the AOI.
known=np.ones_like(valid)
known[0,4]=False
candidates=entry(g,"candidates",counts,known)

def check(name,ctx,expected):
    folder=Path(name)
    folder.mkdir()
    step=dict(entry=product,context=ctx,work=dict(path=name,win=[0,0,5,3]),
              kernel=None,bits=doc["bits"],flags={},targets={})
    r=rd.diagnose(step)
    assert (r["pixels"],r["valid"],r["missing"])==(10,2,8)
    actual={k:v for k,v in r["totals"].items() if v}
    assert actual==expected,(name,actual)
    return np.fromfile(folder/"bits",dtype="u4").reshape(3,5)

bits=doc["bits"]
base=dict(untested=3,spot_failed=2,unknown=3)
no_alert=check("no-alert",dict(candidates=candidates),base)
assert no_alert[0].tolist()==[0,0,bits["spot_failed"],bits["untested"],bits["unknown"]]
assert not no_alert[2].any()
alerts=check("alerts",dict(above=above,candidates=candidates),dict(base,over=2))
assert np.array_equal(no_alert[~valid],alerts[~valid])
check("above-only",dict(above=above),dict(over=2,unknown=8))
check("no-context",{},dict(unknown=8))
# Failed samples must still be visible on the delivery map without an alert threshold.
dr.preview(product,Path("."),Path("no-alert"),reasons=bits)
rgb=gdal.Open("issues.png").ReadAsArray()[:3].transpose(1,2,0)
assert np.all(rgb[0,2]==[246,185,62]) and np.all(rgb[0,3]==[197,209,225])
print("done")
"""


class DiagnosisTest(unittest.TestCase):
    @unittest.skipUnless(PREFIX,"需要 GDAL 科研环境")
    def test_cloud_range_never_infers_a_missing_cutoff(self):
        doc=dict(science=str(SCIENCE),south=polar_projection("south")[:3])
        with tempfile.TemporaryDirectory() as wd:
            self.assertIn("done",run_gdal(Path(wd),PREFIX,SCREEN,json.dumps(doc)))

    def test_window(self):
        grid=dict(extent=[1.,1.,7.,9.],width=3,height=4,resolution_m=2.)
        self.assertEqual(scope(grid,[-2.,6.9,3.,10.]),[0,0,1,2])
        for x in ([1.,-2.,3.,-1.],[1,1,0,float('nan')],[1,3,"A",8]):
            with self.assertRaises(ValidationError):
                scope(grid,x)

    def test_only_sample_diagnostics_invalidate_old_windows(self):
        views,book=Mock(),Mock(tid="t",rid="r",version="v")
        views.analysis.run.return_value={}
        store=result_issues.IssueStore(views)
        self.addCleanup(store.close)
        win=[0,0,3,2]
        with (patch.object(store,"_verify"),
              patch.object(result_issues,"evidence",return_value=({"entry":{},"context":{}},[]))):
            for kind in ("height_check","dem","ortho"):
                book.layer.return_value={"kind":kind}
                book.entry.return_value={"layer":book.layer.return_value}
                key=kind+"/product"
                identity=[book.tid,book.rid,book.version,key,win]
                old,prior=[fingerprint([*identity,n]) for n in (2,3)]
                if kind=="height_check":
                    for previous in (old,prior):
                        with self.assertRaises(ValidationError):
                            store.ensure_window(book,key,win,previous)
                    views.analysis.run.assert_not_called()
                    token=store.ensure_window(book,key,win)
                    self.assertEqual(store.ensure_window(book,key,win,token),token)
                    views.analysis.run.assert_called_once()
                else:
                    token=store.ensure_window(book,key,win,prior)
                    self.assertEqual(token,prior)
                    self.assertEqual(store.ensure_window(book,key,win,old),old)
                    self.assertTrue(views.analysis.run.call_args.args[1]["restore_v2"])
                reason=store.page(book,key,token,{})["reasons"]["unknown"]
                self.assertEqual(reason["bit"],PRIMARY["unknown"])
                if kind=="height_check":
                    self.assertIn("逐点高差表",reason["advice"])
                else:
                    self.assertEqual(reason["advice"],result_issues.REASONS["unknown"][2])

    @unittest.skipUnless(PREFIX,"需要 GDAL 科研环境")
    def test_height_check_optional_limit_and_missing_candidates(self):
        doc=dict(science=str(SCIENCE),south=polar_projection("south")[:3],bits=PRIMARY)
        with tempfile.TemporaryDirectory() as wd:
            self.assertIn("done",run_gdal(Path(wd),PREFIX,HEIGHT,json.dumps(doc)))

    @unittest.skipUnless(PREFIX and AVAILABLE,"需要 GDAL 科研环境与区域依赖")
    def test_missing_and_evidence(self):
        doc=dict(science=str(SCIENCE),south=polar_projection("south")[:3],bits=PRIMARY)
        with tempfile.TemporaryDirectory() as wd:
            self.assertIn("done",run_gdal(Path(wd),PREFIX,NATIVE,json.dumps(doc)))
