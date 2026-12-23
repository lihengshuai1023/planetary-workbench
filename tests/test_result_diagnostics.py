"""Grid edges, component paging, real support and registered-only queries."""
import json
from pathlib import Path
import tempfile
import unittest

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
assert qa["peaks"][0]["delta"]==90
point=tuple(map(float,rr.coordinates(g,173,4)))
found=rd.page(dict(params,point=point,page=0))
assert found["hit_page"]==1 and found["hit"] in found["items"]
assert found["hit_bits"]==doc["bits"]["rejected"]
def send(params,win,**filters):
    g=params["entry"]["grid"]
    return rd.transfer(dict(entry=params["entry"],window=win,voids=False,destination=dict(g,spacing=1.),
                            target=dict(work=params["work"],**filters)))["pixels"]
assert send(params,[0,0,559,76],gap=found["hit"]["id"])==1
assert send(params,[0,0,559,76],bit=doc["bits"]["spike"])==5
assert send(params,[0,0,559,76],bit=doc["bits"]["rejected"])==qa["missing"]
assert send(params,[510,31,8,3],bit=doc["bits"]["rejected"])==9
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
signs=dict(cross_conflict=4,nac_conflict=1,shadowcam_conflict=2)
raw,a=case("merged",q,ctx,flags=signs)
assert a["review"]["cross"]["pixels"]==19 and a["missing"]==19,a
assert a["review"]["cross"]["windows"]==18 and a["review"]["nac"]["pixels"]==1
assert a["review"]["shadowcam"]["windows"]==1 and a["valid_risk"]==2
first=rd.page(dict(raw,review="cross",page=0))
item=first["items"][0]
assert (item["metric"],item["code"],item["row"],item["col"])==(-34.,5,8,517),item
assert item["bounds"]==[512,0,64,18] and item["pixels"]==2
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
assert rows[-1]["metric"]=="" and rows[-1]["missing"]=="0"
assert a["sample_sites"][0]["site_id"]=="cross-1"
assert (float(rows[0]["x_m"]),float(rows[0]["y_m"]))==(517.5,9.5)
result=dv.write(export,Path("merged"),raw,a)
assert result["review_sites"]==20 and result["aoi"]==1,result
piece,sub=case("masked",q,dict(risks=ctx["risks"]),[500,3,22,9],flags=signs)
site=rd.page(dict(piece,review="cross",page=0))["items"][0]
assert site["metric"] is None and site["bounds"]==[512,3,10,9]
assert sub["review"]["cross"]["pixels"]==2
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


class DiagnosisTest(unittest.TestCase):
    def test_window(self):
        grid=dict(extent=[1.,1.,7.,9.],width=3,height=4,resolution_m=2.)
        self.assertEqual(scope(grid,[-2.,6.9,3.,10.]),[0,0,1,2])
        for x in ([1.,-2.,3.,-1.],[1,1,0,float('nan')],[1,3,"A",8]):
            with self.assertRaises(ValidationError):
                scope(grid,x)

    @unittest.skipUnless(PREFIX and AVAILABLE,"需要 GDAL 科研环境与区域依赖")
    def test_missing_and_evidence(self):
        doc=dict(science=str(SCIENCE),south=polar_projection("south")[:3],bits=PRIMARY)
        with tempfile.TemporaryDirectory() as wd:
            self.assertIn("done",run_gdal(Path(wd),PREFIX,NATIVE,json.dumps(doc)))
