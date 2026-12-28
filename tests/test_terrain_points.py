"""Small synthetic south-pole clouds. Never read live imagery or survey data."""
import json
import os
from pathlib import Path
import tempfile
import unittest

from planetary_workbench.domain import ValidationError
from planetary_workbench.production_grid import polar_projection
from planetary_workbench.terrain_fusion import DEFAULTS,point_bytes,settings
from planetary_workbench import delivery_plan
from test_production_rasters import run_gdal

PREFIX=os.environ.get("PLANETARY_TEST_GDAL_PREFIX")
SCRIPT=r"""
from pathlib import Path
import json,sys,os
import numpy as np
from osgeo import gdal
gdal.UseExceptions()
req=json.loads(sys.argv[1])
sys.path.insert(0,req.pop("source"))
import terrain_points as tp
import terrain_raster as tr
import terrain_merge as tm
import terrain_model as mathmodel
import production_raster as geo
grid=req["grid"]
H,W=grid["height"],grid["width"]
def matrix(x,y):
    return 3*np.sin(.36*x)+2*np.cos(.29*y)+.05*x+.12*y
def save(name,v):
    d=tr.layer(name,grid,"dem","test",unit="m")
    tr.write(d,0,0,v,np.ones(v.shape,bool))
    return str(Path(name).absolute())
def stub(r,d):
    return np.broadcast_to(np.array([24.,1.])[:,None,None],(2,H,W)),{}
tr.geometry=stub
def pair(i,shift=0.):
    name=str(i)
    Path(name).mkdir()
    os.chdir(name)
    y,x=(np.indices((H*4,W*4))+.5)/4-.5
    h=matrix(x-shift,y-shift)+i*.8
    if not i:
        h[0,0]+=250
    raw=mathmodel.xyz(grid,y,x,h)
    origin=np.array([0.,0.,-1737400.])
    raw-=origin
    cloud=gdal.GetDriverByName("GTiff").Create("cloud.tif",4*W,4*H,4,gdal.GDT_Float64)
    cloud.SetMetadataItem("POINT_OFFSET","0 0 -1737400")
    err=np.ones_like(h)*.2
    err[3,1]=11.
    for band,v in enumerate([*raw.transpose(2,0,1),err],1):
        cloud.GetRasterBand(band).WriteArray(v)
    cloud=None
    iy,ix=np.indices((H,W))
    paths=dict(stereo="cloud.tif",dem=save("input.tif",matrix(ix-shift,iy-shift)+i*.8),
        direct_count=save("count.tif",np.full((H,W),16)),error=save("err.tif",np.full((H,W),.2)))
    group=dict(id=str(i),sensor=("nac","shadowcam")[i],observations=["A","B"],number=i+1)
    out=tr.review(dict(req,group=group,files=paths,cell_pixels=4))
    assert out["screening"]["counts"]["robust_reject"]==1-i,out
    assert out["screening"]["counts"]["ray_or_lr"]==1,out
    paths={role:str(Path(file).absolute()) for file,role in out["files"]}
    assert len(np.loadtxt(paths["screened_points"],skiprows=1,delimiter=","))==16*H*W-2+i
    os.chdir("..")
    return dict(group,files=paths,pixels=out["raster"]["valid_pixels"])
req["groups"]=[pair(0),pair(1,.25)]
output=tm.merge(req)
result=output["fusion"]
assert result["cloud"]["xy_applied"]==1,result["registration"]
counts=gdal.Open("cloud_counts.tif")
assert counts.RasterCount==2
assert counts.GetRasterBand(1).DataType==gdal.GDT_UInt32
assert counts.GetRasterBand(1).GetNoDataValue()==4294967295
counts=None
fit=result["registration"][1]
assert np.allclose(fit["move_m"],[-2.5,2.5],atol=.15),fit
assert fit["after_xyz"]["mae"]<fit["before_xyz"]["mae"]
assert abs(fit["correction_m"]+.8)<.02
table=np.loadtxt(tp.JOINT,delimiter=",",skiprows=1)
assert len(table)==result["cloud"]["points"]
k=table[:,2].astype(int)*W+table[:,1].astype(int)
weights=np.bincount(k,weights=table[:,3]).reshape(H,W)
height=np.bincount(k,weights=table[:,3]*table[:,6]).reshape(H,W)
assert np.allclose(weights,1,rtol=1.e-6)
assert np.allclose(height,gdal.Open("stereo-DEM.tif").ReadAsArray(),atol=1e-5)
assert np.array_equal(np.bincount(k).reshape(H,W),gdal.Open("support-points.tif").ReadAsArray())
assert not list(Path.cwd().glob("projected-points-*"))
# A conflict cell must select *all* raw cells that reach it after the fitted
# move, even though the conflict cell itself receives zero contribution.
import rematch_raster as repair
import shutil
parent=req["groups"][1]["files"]
origin_file=str(Path("cloud_origins.tif").absolute())
Path("rematch").mkdir()
os.chdir("rematch")
flag=np.zeros((H,W))
flag[9,7]=4
save("area.tif",np.ones_like(flag))
core=[7,9,1,1]
target=dict(origins=origin_file,origin_band=2,pair="1",move_m=fit["move_m"],product=parent["product"],
            risks=save("risk.tif",flag),include=4,exclude=0)
review=repair.preview(dict(target=target,grid=grid,window=core))
assert review["pixels"]==4 and review["outside"]==3 and review["supported_targets"]==1,review
assert review["source_window"]==[7,9,2,2],review
assert repair.preview(dict(target=target,grid=grid,window=[7,9,2,2]))["outside"]==0
# Split the inverse mapping right through the 2x2 source footprint.
ds=repair._origins(target,grid)
risks=tr.aligned(target["risks"],grid)
for start in (7,8):
    chosen,total,used=repair._inverse((start,9,1,2),grid,core,target,risks,None,ds)
    assert chosen.all() and total==used==int(start==7)
ds=risks=None
files=[]
for role in repair.ROLES:
    name="new-"+role+".tif"
    shutil.copyfile(parent[role],name)
    files.append([name,role])
files.append([tp.SCREEN,"screened_points"])
points=np.loadtxt(parent["screened_points"],delimiter=",",skiprows=1)
points[:,7]=1
tp.screen_table()
with open(tp.SCREEN,"a") as stream:
    np.savetxt(stream,points,fmt=tp.FORMAT)
patch=dict(old=parent,source="old",window=core,target=dict(target,expected=review),
           generation=1,method="asp_bm",strategy="cross")
out=repair.patched(dict(grid=grid,options=req["options"],patch=patch,run_id="test"),
                   dict(files=files,screening=dict(counts=dict(screened_points=100))))
versions=tr.aligned("match-generation.tif",grid).ReadAsArray()
assert (versions[9:11,7:9]==1).all() and (versions==1).sum()==4
assert out["screening"]["counts"]["screened_points"]==100
assert out["rematched"]["screened_points"]==len(points)
assert np.loadtxt(tp.SCREEN,delimiter=",",skiprows=1)[:,7].sum()==64
os.chdir("..")
# Native and union floating-point divisions disagree exactly at this edge.
assert np.floor(.3/.1)+1==3 and np.floor(.4/.1)==4
edge_grid=dict(extent=[-.4,0,.1,.1],resolution_m=.1,width=5,height=1)
with open("edge.csv","w") as fp:
    fp.write(tp.HEADER+"\n")
    np.savetxt(fp,[[0,.05,0,.1,np.nan,0,0,0,10,1,.5,0,3,0]],fmt=tp.FORMAT)
assert int(next(tp.blocks("edge.csv",edge_grid))[1][1][0])==3
# A purely vertical benefit, lost support and a degraded check set all
# disqualify the XY shift, even when the fitted plane appears reliable.
cells=np.arange(200).reshape(10,20)
fixed=np.zeros((3,10,20))
moving=fixed+.34
group=req["groups"][0]
original=tp.redistribute
try:
    tp.redistribute=lambda g,*a: (dict(g),100)
    for sampled,reason in ((moving,"no_xy_gain"),(moving+1,"no_gain"),(moving*np.nan,"lost_support")):
        bad=dict(status="no_improvement",correction_m=0.,dx_m=1.8,dy_m=0.,
                 horizontal="estimated",condition=10,plane_bias_m=.34)
        kept=tp.test_shift(group,bad,grid,fixed,moving,cells,cells>=0,1,0,req["options"],None,
                           lambda *a:sampled.copy())
        assert kept is group and bad["xy_check"]==reason and not bad.get("move_m"),bad
finally:
    tp.redistribute=original
# Training looks perfect, but the held-out spatial cells disagree by 13 m.
idx=cells.ravel()
trial=mathmodel.registration(np.where(idx%5==0,13.,0.),np.sin(idx),np.cos(idx),idx,10,10,True)
assert trial["status"]=="no_improvement" and trial["offset_m"]==0,trial
two=[dict(camera_id=i,source_run=str(i),source_number=i) for i in (1,2)]
try:
    tm.check_group_alignment(two,[dict(status="anchor"),trial],bias_limit=10.)
except ValueError as exc:
    assert "留出区" in str(exc),exc
else:
    raise AssertionError("Cross-camera holdout bias should have stopped fusion")
# Changing a single point's source generation cannot discard all other records.
source=req["groups"][0]["files"]["screened_points"]
old=np.loadtxt(source,delimiter=",",skiprows=1)
old[:,7]=1
tp.screen_table()
with open(tp.SCREEN,"a") as f:
    np.savetxt(f,old,fmt=tp.FORMAT)
v=np.zeros((H,W))
v[1,1]=1
tp.replace_generation(source,save("version.tif",v),grid,1)
mixed=np.loadtxt(tp.SCREEN,delimiter=",",skiprows=1)
assert len(mixed)==len(old) and mixed[:,7].sum()==16
# All flat and single-aspect overlaps: no horizontal movement.
for slope in [0,.2]:
    x=np.linspace(-1,1,240)
    y=np.zeros_like(x)
    fit=mathmodel.registration(x,slope*x,y,np.arange(len(x)),10,10,True)
    assert fit["horizontal"] in ("degenerate","flat")
    assert tp.test_shift({},fit,grid,None,None,None,None,1,0,req["options"],None,None)=={}
    assert not fit.get("move_m")
print(json.dumps(result["cloud"]))
"""


class PointFusion(unittest.TestCase):
    def test_point_evidence_in_report_without_attachment_paths(self):
        from types import SimpleNamespace
        from planetary_workbench import delivery_present, result_report
        pair=dict(id="A",number=3,indices=[1,0],sensor="nac",files=dict(data="/tmp/private"))
        fusion=dict(stereo=dict(valid_pixels=2),cloud=dict(points=5,contributing_pairs=1,
            table="/tmp/private.csv",xy_applied=1),pairs=[dict(id="A",band=1,number=3,pixels=2,weight=2,points=5)],
            registration=[dict(id="A",move_m=[-.2,.1],correction_m=-1.)])
        snap=dict(options=dict(mode="terrain_fusion",point_fusion=True),images=[dict(product_id="B"),dict(product_id="A")],
            upstream=dict(id="parent"),revision=2,groups=[pair],steps=[dict(id="merged",kind="dem")],
            camera_solution=dict(binding=dict(id="cam")))
        state=dict(status="succeeded",hash="a"*64,
                   completed=[dict(id="merged",result=dict(fusion=fusion),files=[])])
        report=result_report.execution(SimpleNamespace(snap=snap,state=state,version=1,invalid={},rid="run",grids={}))
        self.assertTrue(report["parameters"]["point_fusion"])
        source=report["group_sources"][0]
        self.assertEqual((source["source_number"],source["source_pair"],source["products"],source["camera_id"]),
                         (3,"A",["A","B"],"cam"))
        self.assertEqual(report["history"][0]["kind"],"dem")
        self.assertNotIn("ray_geometry",report["history"][0]["results"])
        self.assertNotIn("height_orbits",report["history"][0]["results"])
        summary=report["history"][0]["results"]["fusion"]
        self.assertNotIn("/tmp",json.dumps(report))
        part=delivery_present._point_summary(report,summary)
        self.assertEqual(part["rows"][0][:4],["1","3","5","2"])
        self.assertIn("纯立体",part["note"])

    def test_joint_table_limit_uses_actual_area_bound_when_available(self):
        grid=dict(width=1,height=1)
        with self.assertRaisesRegex(ValidationError,"24 GiB"):
            point_bytes(grid,[110_000_000])
        self.assertGreater(point_bytes(grid,[110_000_000],[4]),0)

    def test_permissions(self):
        opts=dict(pair_ids=["a"*16],mode="terrain_fusion",parent_id="f"*32)
        self.assertNotIn("point_fusion",settings(opts))
        for invalid in (dict(align="xyz"),dict(point_fusion=1)):
            with self.assertRaises(ValidationError):
                settings(dict(opts,**invalid))
        self.assertTrue(settings(dict(opts,point_fusion=True,align="xyz"))["point_fusion"])
        with self.assertRaises(ValidationError):
            delivery_plan.options(dict(joint_points=True),dict(type="elevation"))

    @unittest.skipUnless(PREFIX,"需要 GDAL 环境")
    def test_real_points_and_xy(self):
        name,proj,wkt,_=polar_projection("south")
        grid=dict(width=40,height=32,wkt=wkt,proj=proj,name=name,radius_m=1737400,
            extent=[-200,-160,200,160],resolution_m=10,
            mask=dict(type="MultiPolygon",coordinates=[[[[-200,-160],[200,-160],[200,160],[-200,160],[-200,-160]]]]))
        req=dict(grid=grid,source=str(Path(__file__).resolve().parents[1]/"planetary_workbench"),run_id="test",
                 options=dict(DEFAULTS,point_fusion=True,align="xyz",maximum_ray_error=2))
        with tempfile.TemporaryDirectory() as root:
            result=json.loads(run_gdal(Path(root),PREFIX,SCRIPT,json.dumps(req)))
        self.assertEqual(result["contributing_pairs"],2)
        self.assertEqual(result["xy_applied"],1)
