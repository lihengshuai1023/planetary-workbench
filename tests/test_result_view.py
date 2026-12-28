import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from planetary_workbench.domain import ValidationError
from planetary_workbench.production_grid import polar_projection,projection
from planetary_workbench.result_view import compatible, comparison_grid
from test_production_rasters import prepare,run_gdal,AVAILABLE,PREFIX,wait_for

SCIENCE=Path(__file__).resolve().parents[1]/"planetary_workbench"


@unittest.skipUnless(shutil.which("node"), "需要 Node 检查成果交接与异步响应")
class ResultHandoffTest(unittest.TestCase):
    def test_layer_change_review_and_delivery(self):
        subprocess.run(["node", str(Path(__file__).with_name("result_handoff.cjs"))],
                       check=True, timeout=15)


class ComparisonTest(unittest.TestCase):
    def test_product_titles_identify_single_rasters_only(self):
        from planetary_workbench.result_index import _description
        def item(kind, label, role="product"):
            return _description({"images": [], "grids": {}}, dict(id=kind, kind=kind, label=label),
                                {"result": {}}, dict(role=role, sha256="1"*64, size=1, name="test.tif"))
        dem="DEM 与交会误差栅格"
        self.assertEqual(item("dem",dem)["title"],"DEM · 立体高程")
        self.assertEqual(item("dem",dem)["step_title"],dem)
        self.assertEqual(item("dem",dem,"error")["title"],"交会误差")
        self.assertEqual(item("mosaic","正射镶嵌与重叠统计")["title"],"DOM · 正射镶嵌")
        self.assertEqual(item("dem","融合 DEM")["title"],"融合 DEM")

    def test_mosaic_probe_multiple_bands_and_missing_evidence(self):
        from planetary_workbench.result_view import mosaic_probe
        snap=dict(images=[dict(name=f"scene-{i+1}.tif") for i in range(16)],options=dict(blend="mean"))
        raw=[dict(role="product",value=0),dict(role="count",value=2)]
        self.assertIsNone(mosaic_probe(snap,raw))
        bits=[dict(role="contributors",band=2,value=1),dict(role="contributors",band=1,value=16384)]
        self.assertEqual([(v["index"],v["weight"]) for v in mosaic_probe(snap,bits+raw)["inputs"]],[(15,.5),(16,.5)])
        for items in (bits[:1],bits+[dict(role="contributors",band=2,value=2)]):
            with self.assertRaises(ValidationError):
                mosaic_probe(snap,items+raw)
        snap["options"]["blend"]="first"
        with self.assertRaises(ValidationError):
            mosaic_probe(snap,raw+bits)
        bits[1]["value"]=0
        self.assertEqual(mosaic_probe(snap,raw+bits)["inputs"][0]["index"],16)

    def test_only_consistent_lunar_frames_are_transformed(self):
        def sample(frame):
            _,p,w=frame[:3]
            return dict(grid=dict(proj=p,wkt=w,radius_m=1737400),layer=dict(type="elevation",unit="m"))
        a=sample(projection(dict(west=179.98,east=-179.98,south=-.1,north=.1)))
        b=sample(polar_projection("south"))
        self.assertEqual(comparison_grid(a,b),dict(numeric=True,alignment="projected_linear"))
        b["layer"]["unit"]="km"
        self.assertEqual(comparison_grid(a,b),dict(numeric=False,alignment="projected_nearest"))
        b["grid"]["wkt"]=a["grid"]["wkt"]
        with self.assertRaises(ValidationError):
            comparison_grid(a,b)
        with self.assertRaises(ValidationError):
            comparison_grid(b,b)

    def test_decimal_grid_edges_at_polar_distances(self):
        import numpy as np
        from planetary_workbench.result_alignment import aligned
        def grid(left,w,h,step):
            return dict(grid=dict(width=w,height=h,resolution_m=step,mask={},
                                  extent=[left,0,left+w*step,h*step]))
        def area(g,w):
            return np.ones((w[3],w[2]),bool)
        def read(entry,w):
            return np.full((w[3],w[2]),17.),area(None,w)
        for a,b,method,expected in [
            (grid(300000,4,1,.1),grid(300000.1,3,1,.1),"bilinear",[False,True,True,True]),
            (grid(2500000,1,1,.2),grid(2499999.9,3,2,.1),"average",[True])]:
            req=dict(entry=a,peer=b,alignment=method)
            z,valid,_=aligned(req,(0,0,len(expected),1),read,area)
            self.assertEqual(valid.tolist(),[expected])
            np.testing.assert_allclose(z[valid],17.)
        def corner(entry,w):
            z,valid=read(entry,w)
            valid[-1,-1]=False
            return z,valid
        a,b=grid(0,1,1,100.0001),grid(0,2,2,100.)
        b["grid"]["extent"][3]=a["grid"]["extent"][3]
        req=dict(entry=a,peer=b,alignment="average")
        _,valid,_=aligned(req,(0,0,1,1),corner,area)
        self.assertFalse(valid[0,0])

    def test_alignment_rejects_wrong_frame_and_keeps_counts_discrete(self):
        g=dict(width=3,height=3,proj="moon",radius_m=1737400,resolution_m=2,mask={},extent=[0,0,6,6])
        a=dict(grid=g,layer=dict(type="count",unit="n",role="count",kind="dem"))
        b=dict(a,grid=dict(g,resolution_m=1,width=6,height=6))
        self.assertEqual(comparison_grid(a,b),dict(alignment="nearest",numeric=False))
        for change in ({"proj":"other"},{"radius_m":1737401}):
            with self.assertRaises(ValidationError):
                comparison_grid(a,dict(b,grid=dict(b["grid"],**change)))

    def test_prohibit_pronouncing_different_sensors_or_display_comparable(self):
        def a(t="image",u="radiance",s="nac"):
            return dict(layer=dict(type=t,unit=u,sensor=s,kind="ortho",role="product"))
        for peer in (a(u="iof"),a(s=None),a(s="shadowcam"),a(t="metric")):
            self.assertFalse(compatible(a(),peer))
        self.assertFalse(compatible(a(t="visual"),a(t="visual")))
        self.assertTrue(compatible(a(),a()))


FIXTURE=r"""
import json,sys
from pathlib import Path
import numpy as np
import math
from osgeo import gdal

gdal.UseExceptions()
doc=json.loads(sys.argv[1])
sys.path.insert(0,doc["science"])
import result_raster as rr
import terrain_raster as tr
def grid(name,extent):
    n,p,w=doc[name]
    x0,y0,x1,y1=extent
    a=[[x0,y0],[x0,y1],[x1,y1],[x1,y0],[x0,y0]]
    return dict(name=n,proj=p,wkt=w,resolution_m=1.,extent=extent,radius_m=1737400,
                width=x1-x0,height=y1-y0,mask=dict(type="MultiPolygon",coordinates=[[a]]))

def entry(g,name,z,ok):
    filename=name+".tif"
    ds=tr.layer(filename,g,"dem","fixture",unit="m")
    tr.write(ds,0,0,z,ok)
    ds=None
    st=Path(filename).stat()
    return dict(path=filename,attrs=[st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns],grid=g,band=1,
                layer=dict(sha256=name,bands=1,type="elevation",id=name,role="product",unit="m",title="DEM"))

"""
NATIVE=FIXTURE+r"""
for pole in ("north","south"):
    g=grid(pole,[11000,18000,11013,18013])
    row,col=np.indices((13,13))
    lon,lat=rr.geographic(g,*rr.coordinates(g,col,row))
    # A height gradient exactly towards true north, independent of grid north.
    z=1737400*np.deg2rad(lat-lat[6,6])
    data=entry(g,pole,z,np.ones_like(z,bool))
    result=rr.probe(dict(entry=data,point=rr.coordinates(g,6,6)))
    assert abs(result["slope"]-45)<.001, result
    assert abs(result["aspect"]-180)<.001, result
    assert result["row"]==result["column"]==6 and result["inside"]
    assert result["values"][0]["value"]==0
    assert not rr.relief(data,(0,3,1,1),"slope")[1][0,0]
    flat=entry(g,pole+"-flat",np.ones_like(z),np.ones_like(z,bool))
    assert not rr.relief(flat,(6,6,1,1),"aspect")[1][0,0]
    assert rr.relief(flat,(6,6,1,1),"slope")[0][0,0]==0

g=grid("equator",[-350,-4,350,4])
z=np.ones((8,700),"f4")
ok=np.ones_like(z,bool)
ok[:,348:352]=False
a=entry(g,"left",z*4,ok)
q=ok.copy()
q[:,345:347]=False
q[:,351]=True
b=entry(g,"right",z*7,q)
p=rr.profile(dict(entry=a,points=[[-math.radians(.01)*rr.R,0],[math.radians(.01)*rr.R,0]],limit=2000))
assert abs(p["length_m"]-math.radians(.02)*rr.R)<1e-6,p["length_m"]
assert p["lon"][0]>179.9 and p["lon"][-1]<-179.9
assert p["supported_m"]<p["length_m"] and None in p["values"]
stats=rr.compare(dict(entry=a,peer=b,numeric=True))
assert stats["gained"]==8 and stats["lost"]==16 and stats["neither"]==24
assert stats["bias"]==stats["rmse"]==3.
assert stats["area"]==5600
# Two different local label numberings, one boundary at a tile edge.
gx=np.broadcast_to(np.arange(700),(8,700))
sa=entry(g,"a-source",np.where(gx<256,1,np.where(gx<512,2,3)),ok)
sb=entry(g,"b-source",np.where(gx<512,4,np.where(gx<520,1,2)),q)
ia=entry(g,"a-display",np.where(gx<256,15,np.where(gx<512,5,30)),ok)
ib=entry(g,"b-display",np.where(gx<512,15,np.where(gx<520,1,12)),q)
request=dict(entry=ia,peer=ib,numeric=False,seams=[sa,sb],mode="seams")
paired=rr.compare(request)
assert not paired["numeric"] and paired["common"]==stats["common"]
edges=paired["seams"]
assert edges["retained"]["n"]==edges["added"]["n"]==edges["removed"]["n"]==8
assert edges["union"]["n"]==24 and edges["interior"]["a"]["mean"]==0
assert edges["union"]["a"]["peak"]==25 and edges["union"]["b"]["peak"]==14
assert edges["added"]["a"]["mean"]==0 and edges["added"]["b"]["peak"]==11
assert edges["removed"]["a"]["col"]==256 and edges["removed"]["a"]["neighbor"]=="left"
assert edges["retained"]["b"]["col"]==512 and edges["retained"]["b"]["row"]==0
assert paired==rr.result_seams.compare(request,rr.read,rr.area_for,73)
style,used=rr.get_grid(request,(512,0,188,8))
assert np.all(style[:,0]==3) and np.all(style[:,8]==4) and used.sum()==16
assert rr.get_grid(request,(256,0,256,8))[1].sum()==8
assert rr.tile(dict(request,tile=[0,0],scale=4,palette="codes",range=[0,4])).startswith(b"\x89PNG")
assert paired["switches"]["counts"]["unknown"]==paired["common"]
# A label is local to each run. A/1 and B/4 identify the same product.
sa["identities"]={"1":["nac","A"],"2":["shadowcam","B"],"3":["nac","C"]}
sb["identities"]={"4":["nac","A"],"1":["shadowcam","D"],"2":["nac","E"]}
report=rr.compare(request)
assert report==rr.result_seams.compare(request,rr.read,rr.area_for,73)
sw=report["switches"]
assert sw["counts"]==dict(same=256*8,within=180*8,to_nac=250*8,to_shadowcam=8*8,unknown=0),sw
assert sw["pairs"]==[
 dict(a=["shadowcam","B"],b=["nac","A"],id_a=2,id_b=4,kind="to_nac",count=250*8,row=0,col=256),
 dict(a=["nac","C"],b=["nac","E"],id_a=3,id_b=2,kind="within",count=180*8,row=0,col=520),
 dict(a=["nac","C"],b=["shadowcam","D"],id_a=3,id_b=1,kind="to_shadowcam",count=64,row=0,col=512)]
changes=dict(request,mode="switches")
style,used=rr.get_grid(changes,(0,0,700,8))
assert np.array_equal(used,(gx>=256)&q&ok)
assert list(style[0,[0,256,345,351,512,522]])==[0,4,0,0,3,1]
assert rr.tile(dict(changes,tile=[0,0],scale=4,palette="codes",range=[0,4])).startswith(b"\x89PNG")
# A hole intersected by a seam is not evidence of a change.
g["mask"]["coordinates"][0].append([[160,3],[165,3],[165,-2],[160,-2],[160,3]])
assert rr.compare(request)["seams"]["retained"]["n"]==3
flags=np.zeros((512,512),"u4")
flags[0,0]=2
flags[1,1]=4
assert rr._reduce(flags,2,np.bitwise_or)[0,0]==6
# Filtering is applied to original cells before overview pooling. Values
# outside the footprint or in an interior hole never appear in navigation.
flags=np.zeros_like(gx,"f4")
flags[0,0]=1
flags[1,4]=3
flags[2,4]=2
flags[3,4]=2
flags[7,699]=2
observed=np.ones_like(flags,bool)
observed[2,4]=False
flag_grid=dict(g,mask={"type":"MultiPolygon","coordinates":[[g["mask"]["coordinates"][0][0],
    [[-347.,0.],[-344.,0.],[-344.,1.],[-347.,1.],[-347.,0.]]]]})
marked=entry(flag_grid,"flag",flags,observed)
marked["layer"].update(type="flags",role="tone_review")
args=dict(entry=marked,mode="values",flag_mask=2,cursor=0,reverse=False)
assert rr.flag_seek(args,budget=700)==dict(cursor=700)
first=rr.flag_seek(dict(args,cursor=700))
assert first==dict(row=1,column=4,value=3,cursor=None),first
assert rr.flag_seek(dict(args,cursor=705))==dict(row=7,column=699,value=2,cursor=None)
assert rr.flag_seek(dict(args,reverse=True,cursor=7*700+698))==first
assert rr.flag_seek(dict(args,reverse=True,cursor=703))==dict(cursor=None)
assert rr.flag_seek(dict(args,flag_mask=0))["value"]==1
assert rr.flag_seek(dict(args,flag_mask=4))==dict(cursor=None)
data=rr.tile(dict(args,tile=[0,0],scale=4,flag_overlay=True,palette="risk",range=[0,1]))
gdal.FileFromMemBuffer("/vsimem/flag.png",data)
rgba=gdal.Open("/vsimem/flag.png").ReadAsArray()
assert rgba[3,0,0]==0 and rgba[3,0,1]==255 and rgba[3,1,174]==255
assert np.count_nonzero(rgba[3])==2
gdal.Unlink("/vsimem/flag.png")
print("done")
"""


@unittest.skipUnless(PREFIX and AVAILABLE,"需要 GDAL 科研环境与区域依赖")
class RasterViewerTest(unittest.TestCase):
    def test_point_errors_above_the_limit_are_recounted_from_the_same_cloud(self):
        code=FIXTURE+r"""
import result_worker as worker
g=grid("zero",[-3,-3,3,3])
g.update(center_lonlat=[0,0])
assert g["name"]=="Moon_Equidistant_Cylindrical"
z=np.ones((6,6),dtype="f4")
ok=np.ones_like(z,bool)
ok[2:4,2]=False
main=entry(g,"dem",z,ok)
counts=np.zeros_like(z)
counts[2,2]=2;counts[3,2]=3;counts[4,2]=1
direct=entry(g,"count",counts,z>0)
path=Path("cloud.tif")
ds=gdal.GetDriverByName("GTiff").Create(str(path),8,1,4,gdal.GDT_Float32)
ds.SetMetadataItem("POINT_OFFSET","1737400 0 0")
# Two clear exclusions, a mix, one rounded boundary, a return in
# valid terrain, an empty XYZ and one outside the region.
for i,values in enumerate(([0]*8,[-.5]*6+[0,10],[.5,.5,-.5,-.5,-.5,-1.5,0,1],
                            [.6,.8,.4,.5,.9,9,1,1])):
    ds.GetRasterBand(i+1).WriteArray(np.asarray([values],"f4"))
ds=None
def request():
    st=path.stat()
    cloud=dict(path=str(path),attrs=[st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns])
    return dict(action="screening",entry=main,direct=direct,cloud=cloud,inside=6,shape=[1,8],cutoff=.5)
arg=request()
r=worker.request(arg)
assert (r["cells"],r["all_above"],r["points"],r["above"],r["near"])==(2,1,5,3,1),r
assert abs(r["minimum"]-.4)<1e-6 and abs(r["maximum"]-.9)<1e-6
def reject(options):
    try:worker.request(options)
    except ValueError:return
    raise AssertionError("unchecked support accepted")
reject(dict(arg,shape=[1,7]))
reject(dict(arg,inside=5))
reject(dict(arg,shape=[2049,2049]))
reject(dict(arg,direct=entry(g,"no-data",counts,ok)))
bad=counts.copy();bad[2,2]=1;bad[3,2]=4
reject(dict(arg,direct=entry(g,"shift",bad,z>0)))
with path.open("ab") as f:f.write(b"updated")
reject(arg)
print("checked")
"""
        doc=dict(science=str(SCIENCE),zero=projection(dict(west=-.1,east=.1,south=-.1,north=.1))[:3])
        with tempfile.TemporaryDirectory() as wd:
            self.assertIn("checked",run_gdal(Path(wd),PREFIX,code,json.dumps(doc)))

    def test_height_maximum_uses_registered_cells_not_the_display_stretch(self):
        code=FIXTURE+r"""
import csv
g=grid("south",[11000,18000,11514,18009])
z=np.zeros((9,514),dtype="f4")
z[2,25]=.5
z[6,513]=15.25
z[7,50]=22
ok=(z!=0)&(z<20)
data=entry(g,"absolute",z,ok)
data["layer"].update(kind="height_check",role="absolute",type="metric",range=[.3,3.])
info=rr.inspect(data)
assert info["peak"]==dict(row=6,column=513,value=15.25),info
assert info["range"]==[0.,15.25]
assert rr._height_peak(entry(g,"empty",z,np.zeros_like(ok)),514,9) is None
data["layer"]["role"]="product"
assert "peak" not in rr.inspect(data)
# A large, sparse product may use only a checked table and one cell.
assert rr._height_peak(data,3000,3000) is None
def table(row,col,value):
    path=Path("sample.csv")
    with path.open("w",encoding="utf-8-sig",newline="") as f:
        writer=csv.writer(f)
        writer.writerow([*rr.result_spots.IDENTITY,"source","product_status","product_height_m","product_dem_minus_lola_m"])
        ref=["id",3,"source",1,3,1000,0,179,-89,80,23,22,5,"",.1]
        writer.writerow([*ref,2,25,"stereo","valid",22.5,.5])
        writer.writerow([*ref,3,27,"","edge","",""])
        writer.writerow([*ref,row,col,"stereo","valid",22+value,value])
    st=path.stat()
    data["spot_table"]=dict(path=str(path),attrs=[st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns])
table(6,513,-15.25)
assert rr._height_peak(data,3000,3000)==info["peak"]
Path("sample.csv").write_text("lost")
assert rr._height_peak(data,3000,3000) is None
for args in [(6,513,-15),(7,50,22),(3001,25,15)]:
    table(*args)
    assert rr._height_peak(data,3000,3000) is None
print("height maximum")
"""
        doc=dict(science=str(SCIENCE),south=polar_projection("south")[:3])
        with tempfile.TemporaryDirectory() as wd:
            self.assertIn("height maximum",run_gdal(Path(wd),PREFIX,code,json.dumps(doc)))

    def test_reprojected_swipe_probe_and_statistics(self):
        code=FIXTURE+r"""
g=grid("date",[-4,-4,4,4])
f=grid("shift",[-6,-6,6,6])
ok=np.ones((8,8),bool)
a=entry(g,"date",np.full((8,8),7.),ok)
z=np.full((12,12),9.)
z[4,6]=18.
b=entry(f,"offset",z,np.ones_like(z,bool))
req=dict(entry=a,peer=b,alignment="projected_linear",numeric=True,mode="mapped")
stats=rr.compare(req)
assert stats["area"]==stats["common"]==stats["higher"]==64,stats
peak=stats["peak"]
probe=rr.probe(dict(req,point=peak["point"]))
assert abs(probe["peer_point"][0]-peak["point"][0])>.2
assert abs(peak["delta"]-probe["delta"])<1e-6 and peak["delta"]>7
z,k=rr.get_grid(req,(0,0,8,8))
assert k.all() and np.isclose(z[peak["row"],peak["column"]],probe["aligned_b"])
assert rr.tile(dict(req,scale=1,tile=[0,0],palette="grey",range=[5.,20.])).startswith(b"\x89PNG")
f["mask"]["coordinates"][0].append([[-1,-1],[1,-1],[1,1],[-1,1],[-1,-1]])
s=rr.compare(req)
assert s["area"]==60 and 0<s["common"]<60,s
assert len(s["regions"])==16
for field in ("area","common","lost","gained","neither"):
    assert sum(row[field] for row in s["regions"])==s[field],s
assert max(abs(r["peak"]["delta"]) for r in s["regions"] if r["common"])==abs(s["peak"]["delta"])
assert np.isclose(sum(r["common"]*r.get("rmse",0)**2 for r in s["regions"]),s["common"]*s["rmse"]**2)
gap=rr.probe(dict(req,point=[.5,.5]))
assert not gap["in_common_area"] and not gap["peer_supported"] and gap["delta"] is None,gap
req.update(alignment="projected_nearest",numeric=False)
s=rr.compare(req)
assert s["common"]==60 and "rmse" not in s,s
g=grid("south",[-4,930000,4,930008])
lon,lat=rr.geographic(g,0,930004)
x,y=rr.transforms(doc["mid"][1])(float(lon),float(lat))
f=grid("mid",[int(x)-10,int(y)-10,int(x)+10,int(y)+10])
a=entry(g,"polar",np.full((8,8),3.),ok)
b=entry(f,"cylinder",np.full((20,20),5.),np.ones((20,20),bool))
s=rr.compare(dict(entry=a,peer=b,numeric=True,alignment="projected_linear"))
assert s["common"]==64 and np.isclose(s["rmse"],2),s
b=entry(f,"equal",np.full((20,20),3.),np.ones((20,20),bool))
s=rr.compare(dict(entry=a,peer=b,numeric=True,alignment="projected_linear"))
assert s["higher"]==s["lower"]==s["peak"]["delta"]==0,s
print("transformed")
"""
        doc=dict(science=str(SCIENCE),south=polar_projection("south")[:3],
                 date=projection(dict(west=179.98,east=-179.98,south=-.1,north=.1))[:3],
                 shift=projection(dict(west=-180,east=-179.99998,south=-.1,north=.1))[:3],
                 mid=projection(dict(west=-1,east=1,south=-59.9,north=-59.8))[:3])
        with tempfile.TemporaryDirectory() as wd:
            self.assertIn("transformed",run_gdal(Path(wd),PREFIX,code,json.dumps(doc)))

    def test_cross_grid_statistics_map_probe_and_mask(self):
        code=FIXTURE+r"""
f=grid("south",[0,0,8,8])
g=dict(f,width=4,height=4,resolution_m=2)
r,c=np.indices((8,8))
z=(r+2*c).astype(float)
v=np.ones_like(z,bool)
fine=entry(f,"fine",z,v)
coarse=entry(g,"coarse",z.reshape(4,2,4,2).mean(axis=(1,3))+3,v[:4,:4])
req=dict(entry=coarse,peer=fine,numeric=True,alignment="average",mode="difference")
s=rr.compare(req)
assert s["common"]==16 and s["bias"]==-3 and s["rmse"]==3,s
req.update(entry=fine,peer=coarse,alignment="bilinear")
s=rr.compare(req)
assert s["common"]==36 and s["bias"]==3 and s["rmse"]==3,s
for j in (0,2,5,7):
    point=rr.coordinates(f,4,j)
    p=rr.probe(dict(req,point=point))
    assert p["delta"]==(3 if j in (2,5) else None),p
d,ok=rr.get_grid(req,(1,1,4,3))
assert ok.all() and (d==3).all()
v[2,2]=False
hole=entry(f,"hole",z,v)
req.update(entry=coarse,peer=hole,alignment="average")
assert rr.compare(req)["common"]==15
# Non-integral scale, a shifted edge and a hole in the peer AOI. The mask
# applies even when the stored data still contain numeric values.
h=grid("south",[1,1,7,7])
h.update(width=4,height=4,resolution_m=1.5)
shifted=entry(h,"shift",np.ones((4,4))*9,v[:4,:4]|True)
req.update(entry=shifted,peer=fine)
d,ok=rr.get_grid(req,(0,0,4,4))
assert ok.all() and abs(d[0,0]+5)<1.e-7,(d,ok)
part=rr.get_grid(req,(1,1,3,3))[0]
assert np.allclose(part,d[1:,1:])
f["mask"]["coordinates"][0].append([[2,2],[6,2],[6,6],[2,6],[2,2]])
s=rr.compare(req)
assert s["area"]==12 and s["common"]==0,s
print("aligned")
"""
        with tempfile.TemporaryDirectory() as wd:
            doc=dict(science=str(SCIENCE),south=polar_projection("south")[:3])
            self.assertIn("aligned",run_gdal(Path(wd),PREFIX,code,json.dumps(doc)))

    def test_geometry_uncertainty_and_validity(self):
        doc=dict(science=str(SCIENCE),north=polar_projection("north")[:3],south=polar_projection("south")[:3],
                 equator=projection(dict(west=179.98,east=-179.98,south=-.1,north=.1))[:3])
        with tempfile.TemporaryDirectory() as wd:
            self.assertIn("done",run_gdal(Path(wd),PREFIX,NATIVE,json.dumps(doc)))

    def test_registered_queries_no_traversal_stale_or_hidden_points(self):
        with tempfile.TemporaryDirectory() as wd:
            root=Path(wd)
            service,tid,ids=prepare(root,PREFIX)
            reader=service.results
            self.addCleanup(reader.close)
            o={"mode":"mosaic","image_ids":ids,"resolution_m":30,"confirm_ortho":True,"blend":"first"}
            plan=service.production.plan(tid,o)
            run=service.production.start(tid,dict(options=o,hash=plan["hash"]))
            s=wait_for(service.production,tid,run["id"],timeout=25)
            self.assertEqual(s["status"],"succeeded")
            def call(action,**payload):
                return reader.request(tid,s["id"],action,payload)
            view=call("layers")
            grid=view["grids"]["output"]
            fn=view["layers"][0]
            fields=dict(version=view["version"],layer=fn["id"])
            self.assertEqual(fn["role"],"product")
            for bad in ({"path":"file.tif"},{"layer":"../product"},{"version":"old"},{"band":0}):
                with self.assertRaises(ValidationError):
                    call("inspect",**(fields|bad))
            spec=call("inspect",**fields)
            self.assertIn("palette",spec)
            tile=dict(**fields,tile=[0,0],scale=1,palette="grey",range=[-6,20])
            with self.assertRaises(ValidationError):
                call("tile",**tile,flag_mask=1)
            with self.assertRaises(ValidationError):
                call("flag_seek",**fields,flag_mask=1,reverse=False)
            png=call("tile",**tile)
            self.assertTrue(png.startswith(bytes.fromhex("89504e470d0a1a0a")))
            p=call("probe",**fields,point=[0.,0.])
            self.assertFalse(p["inside"])
            self.assertIsNone(p["values"][0]["value"])
            self.assertEqual(p["column"],grid["width"]//2)
            spot=[grid["extent"][0]+4.5*30,0]
            hit=call("probe",**fields,point=spot)
            self.assertEqual(hit["mosaic"]["available"],2)
            self.assertEqual([q["index"] for q in hit["mosaic"]["inputs"]],[1])
            layer=next(a for a in view["layers"] if a["role"]=="contributors")
            src=fields|dict(layer=layer["id"])
            self.assertEqual(set(call("inspect",**src)["bits"]),{"1","2"})
            self.assertEqual(call("probe",**src,point=spot)["mosaic"],hit["mosaic"])
            found=call("flag_seek",**src,flag_mask=2,reverse=False)
            self.assertLess(found["column"],3)
            self.assertEqual(found["value"],2)
            self.assertTrue(call("tile",**(tile|src),flag_mask=1,flag_overlay=True,
                                 mode="values").startswith(b"\x89PNG"))
            with self.assertRaises(ValidationError):
                call("flag_seek",**src,flag_mask=4,reverse=False)
            peer=dict(run=s["id"],**fields)
            result=call("compare",**fields,peer=peer)
            self.assertEqual(result["area"],s["completed"][0]["result"]["raster"]["area_pixels"])
            self.assertEqual(result["area"],result["common"])
            self.assertFalse(result["numeric"])
            with self.assertRaises(ValidationError):
                call("tile",**tile,peer=peer,mode="difference")
            with self.assertRaises(ValidationError):
                call("tile",**dict(tile,scale=3))
            with self.assertRaises(ValidationError):
                call("tile",**dict(tile,range=[0.,math.nan]))
            data=call("issues",**fields)
            self.assertEqual(data["summary"]["missing"],0)
            self.assertEqual(data["summary"]["pixels"],result["area"])
            self.assertFalse(data["items"])
            token=data["token"]
            overlay=call("tile",**tile,mode="issues",token=token)
            self.assertTrue(overlay.startswith(b"\x89PNG"))
            hole=call("issue_page",**fields,token=token,point=[0.,0.])
            self.assertFalse(hole["inside"])
            self.assertEqual(hole["hit_bits"],0)
            with self.assertRaises(ValidationError):
                call("issue_page",**fields,token="bad")
            with self.assertRaises(ValidationError):
                call("issues",**fields,bounds=[0,0,-2,-2])
            # Already-cached tiles must still reject a changed underlying file.
            file=Path(s["directory"])/fn["step"]/fn["name"]
            file.touch()
            with self.assertRaises(ValidationError):
                call("tile",**tile)
            with self.assertRaises(ValidationError):
                call("issue_page",**fields,token=token)
            self.assertFalse(call("layers")["layers"])
            reader.close()

