"""Terrain-aided control links and independent original-image coordinates."""
import io
import csv
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from planetary_workbench import control_ground as ground
from planetary_workbench.dependencies import child_environment
from planetary_workbench.domain import ValidationError
from test_control_match import PREFIX


class Nominations(unittest.TestCase):
    def test_matched_boxes_are_edge_not_center_coordinates(self):
        output=io.StringIO()
        w=csv.writer(output)
        w.writerow(["left","right","id_diameter_bin_px","x1_px","y1_px","x2_px","y2_px",
                    "map_x1","map_y1","map_x2","map_y2"])
        w.writerow(["b.tif","a.tif","d",7.5,14.5,11.5,16.5,115,171,123,167])
        views=[{"path":name+".tif"} for name in "ab"]
        grid=dict(width=64,height=32,extent=[100,136,228,200],resolution_m=2)
        self.assertEqual(ground.craters(output.getvalue(),views,grid),{"0-1":[[[11.,16.],[7.,14.]]]})
        for bad in ("a.tif","missing.tif"):
            with self.assertRaises(ValidationError):
                ground.craters(output.getvalue().replace("b.tif",bad),views,grid)
        with self.assertRaises(ValidationError):ground.craters(output.getvalue().replace("115","116"),views,grid)

    def test_no_connection_for_collinear_fit_or_only_checks(self):
        data=[dict(a=[i,i],b=[i+3,i-2]) for i in range(12)]
        self.assertFalse(ground._enough(data,ground.options({})))
        self.assertFalse(ground._enough([],ground.options({})))
        for bad in ({"holdout":"fit"},{"holdout":[]},{"stride":1},{"methods":["sift"]},{"minimum":20,"maximum":10},{"search":True},{"ratio":float("nan")}):
            with self.assertRaises(ValidationError):ground.options(bad)

    def test_multiview_track_keeps_only_observed_links_and_no_holdout_leak(self):
        from planetary_workbench import control_measurements as cm
        from planetary_workbench.control_graph import DEFAULT_FILTERS
        opts=ground.options(dict(minimum=3))
        ids=[(0,1),(0,2),(1,2),(0,3)]
        pairs=[dict(left=a,right=b) for a,b in ids]
        raw=dict(images=[dict(id=i,name=str(i),width=500,height=500) for i in range(4)],pairs=[],
                 schedule=dict(pairs=pairs,guided=dict(options=opts)))
        source=dict(options=opts,run_sha256="run",previous=None,terrain=dict(sha256="d"),ortho=[],algorithm="v")
        def row(a,b,x,y,purpose="fit"):
            return dict(a=[x,y],b=[x+3,y-2],method="phase",window=0,purpose=purpose,
                        native=[[x+i,y+i,0,0] for i in [a,b]])
        data={ids_:dict(rejected={},proposed={},points=[row(*ids_,x,y) for x,y in [(20,32),(240,40),(14,250)]])
              for ids_ in ids}
        data[0,1]["points"].append(row(0,1,341,280,"check"))
        data[0,2]["points"].append(row(0,2,341,280))
        data[1,2]["points"][0]["native"][1][1]+=1
        data[0,3]["points"].pop()
        tracks=ground._records(raw,source,data,"r")
        self.assertEqual(len(tracks),4)
        for t in tracks.values():
            if t["purpose"]=="fit":
                self.assertEqual([m["index"] for m in t["measures"]],[0,1,2])
                self.assertEqual(t["links"],[[0,1],[0,2]])
                self.assertEqual(t["edge_evidence"][0]["scenes"],[0,2])
        self.assertEqual(pairs[1]["rejected"]["holdout_conflict"],1)
        self.assertEqual(pairs[2]["rejected"]["track_conflict"],1)
        self.assertEqual(pairs[2]["rejected"]["weak_edge"],2)
        # Use the exact lower bound saved by ControlNetworks._plan.
        net=cm.build(raw,dict(DEFAULT_FILTERS,min_pair=opts["minimum"]),None,[],lambda:None)
        self.assertEqual(net["filters"]["min_pair"],3)
        self.assertEqual(net["support"]["at_minimum"],[[0,1],[0,2]])
        self.assertEqual(net["support"]["without_checks"],[[0,2]])
        self.assertEqual(net["summary"]["measures"],9)
        self.assertEqual(net["summary"]["points"],3)

    def test_even_split_for_narrow_small_and_incomplete_grids(self):
        for h in (1,2,3,7,35):
            for w in (1,2,3,6,44):
                grid=dict(width=256*w-15,height=256*h)
                for stride in (0,3,4,5,10,20):
                    opts=ground.options(dict(block=256,stride=stride,seed=9,holdout="both"))
                    d=ground.partition(grid,opts)
                    self.assertEqual(d["fit"]+d["tune"]+d["check"],w*h)
                    self.assertGreaterEqual(d["tune"],d["check"])
                    self.assertLessEqual(d["tune"]-d["check"],1)
                    n=0
                    for j in range(h):
                        for i in range(w):
                            if stride and (i+2*j+9)%stride==0:
                                p,v=divmod(j,stride)
                                self.assertEqual(p*d["offsets"][-1]+d["offsets"][v]+i//stride,n)
                                n+=1
                    self.assertEqual(d["tune"]+d["check"],n)

    def test_guided_cells_exclusive_and_not_reclassified_as_training_data(self):
        from planetary_workbench import control_measurements as cm
        from planetary_workbench.control_graph import DEFAULT_FILTERS
        options=ground.options(dict(holdout="both",minimum=3,block=256))
        def scene(i):
            return dict(id=i,name="scene"+str(i),width=2600,height=1800)
        def sample(x,y,purpose):
            return dict(a=[x,y],b=[x+1,y+2],native=[[x,y,0,0],[x+1,y+2,0,0]],
                        method="phase",window="0-0",purpose=purpose,spatial_cells=[(x//256,y//256)]*2)
        def build(records):
            raw=dict(images=[scene(i) for i in range(2)],pairs=[],schedule=dict(
                pairs=[dict(left=0,right=1)],guided=dict(options=options)))
            source=dict(options=options,run_sha256="x",previous=None,terrain={"sha256":"d"},ortho=[],algorithm="v")
            ground._records(raw,source,{(0,1):dict(rejected={},proposed={},points=records)},"r")
            return cm.build(raw,DEFAULT_FILTERS,None,[],lambda:None)
        points=[sample(x,y,"fit") for x,y in [(420,50),(412,330),(600,345)]]
        points.extend([sample(50,60,"tune"),sample(1100,60,"check")])
        net=build(points)
        self.assertEqual(net["summary"]["reviewed"],dict(fit=3,tune=1,check=1))
        self.assertEqual(net["schedule"]["guided"]["spatial_counts"],dict(fit=3,tune=1,check=1))
        self.assertEqual([net["pairs"][0][k] for k in ("check_tracks","tune_tracks")],[1,1])
        code=next(k for k,r in net["overrides"].items() if r["purpose"]=="check")
        with self.assertRaisesRegex(ValidationError,"固定用途"):
            cm._update(net,dict(track_id=code,purpose="fit",locked=False,links=[],measures=[],new=False))
        with self.assertRaisesRegex(ValidationError,"交叉"):
            build(points+[sample(1190,160,"fit")])

    def test_reverse_projection_queries_the_two_own_ground_points(self):
        class Runtime:
            work=Path(".")
            def __init__(self):
                self.items=[]
            def query(self,path,xyz,tag,mode,read_only):
                assert mode=="checked_xyz" and read_only
                self.items+=xyz
                return [[20.,32.,.1,.01] if "0" in path.name else [1.,2.,.04,1.]]
        from planetary_workbench.archive_files import attrs
        with tempfile.TemporaryDirectory() as tmp:
            images=[]
            for i in range(2):
                p=Path(tmp)/f"source-{i}.cub"
                p.write_bytes(b"camera")
                images.append(dict(path=str(p),width=100,height=100,attrs=attrs(p.stat())))
            runtime=Runtime()
            points=dict(xyz=[[1,2,3],[4,5,6]])
            ground._points(runtime,dict(options=ground.options({}),grid={"resolution_m":2.}),
                           images,{(0,1):dict(points=[points])},lambda _:None)
            self.assertEqual(runtime.items,points["xyz"])
            self.assertEqual(points["native"],[[20.,32.,.1,.01],None])


@unittest.skipUnless(PREFIX,"需要 GDAL、OpenCV 与 NumPy")
class Optical(unittest.TestCase):
    def test_real_gdal_and_optical_seeds(self):
        script="""
import runpy,sys,numpy as np,cv2 as cv,json
from osgeo import gdal,osr
gdal.UseExceptions()
osr.UseExceptions()
cv.setNumThreads(1)
lib=runpy.run_path(sys.argv[1])
options=json.loads(sys.argv[2])
assert lib["projected"]((5,2,1,8,-1,-2),(1.,2.))==(10.5,1.5)
s=osr.SpatialReference()
s.SetFromUserInput("+proj=stere +lat_0=-90 +lon_0=0 +R=1737400 +x_0=0 +y_0=0 +units=m +type=crs")
def save(name,data,kind,origin=0):
    h,w=data.shape
    d=gdal.GetDriverByName("GTiff").Create(name,w,h,1,gdal.GDT_Float32)
    d.SetSpatialRef(s)
    d.SetGeoTransform((10000+origin,2,0,1000-origin,0,-2))
    d.SetMetadata(dict(WORKBENCH_PRODUCT=kind,WORKBENCH_RUN="fixture",LUNAR_RADIUS_M="1737400",
                       SURFACE="reference_dem",HEIGHT_REFERENCE="sphere_1737400"))
    band=d.GetRasterBand(1)
    band.SetNoDataValue(-9999.)
    if kind=="reference":band.SetUnitType("m")
    band.WriteArray(data)
    band=None
    d=None
rng=np.random.default_rng(123)
first=cv.GaussianBlur(rng.normal(size=(654,1080)).astype("f4"),(0,0),1.7)
second=np.roll(first,(9,-13),axis=(0,1))*.0002-.0001
second[:,:124]=-9999.
save("a.tif",first,"ortho")
save("b.tif",second,"ortho")
dem=np.full((662,1088),-1000.,dtype="f4")
dem[:,434:514]=-9999.
save("d.tif",dem,"reference",-8)
req=dict(run="fixture",options=options,views=[dict(path=f+".tif") for f in ("a","b")],
         terrain=dict(path="d.tif"),hints=[[[321.,290.],[308.,299.]]])
scan=dict(run=req["run"],options=options,ortho=req["views"])
before=lib["coverage"](scan)
pair=before["pairs"][0]
assert pair["samples"]==654*(1080-124)
assert 0<pair["texture"]<=pair["interior"]<pair["samples"]
assert pair["nearby"]>=pair["texture"]
assert before==lib["coverage"](dict(scan,options=dict(options,holdout="both")))
heldout=first.copy()
heldout[:384,:384]=rng.normal(size=(384,384))*1.e5
save("a.tif",heldout,"ortho")
assert before==lib["coverage"](scan)
save("a.tif",first,"ortho",2)
try:
    lib["coverage"](scan)
    raise AssertionError("different affine")
except ValueError:
    pass
save("a.tif",first,"ortho")
out=lib["measure"](req)
print(out["proposed"],out["rejected"],len(out["points"]))
assert len(out["points"])>20
assert any(p["purpose"]=="check" for p in out["points"])
assert any(p["purpose"]=="fit" for p in out["points"])
assert set(out["proposed"])=={"kaze","rootsift","phase","crater"}
for p in out["points"]:
    assert np.linalg.norm(np.subtract(p["a"],p["b"])-[13,-9])<.3
    assert p["xy"][0]!=p["xy"][1]
    assert all(abs(np.linalg.norm(r)-1736400)<1.e-3 for r in p["xyz"])
    assert not 430<=p["a"][0]<510
    assert not 430<=p["b"][0]<510
    assert all(lib["zone"](*p[k],options,56)==p["purpose"] for k in ("a","b"))
training=[p for p in out["points"] if p["purpose"]=="fit"]
for role in ["tune","both"]:
    settings=dict(options,holdout=role)
    split=lib["measure"](dict(req,options=settings))
    assert [p for p in split["points"] if p["purpose"]=="fit"]==training
    sides={}
    for r in split["points"]:
        for key in map(tuple,r["spatial_cells"]):
            assert sides.setdefault(key,r["purpose"])==r["purpose"]
    assert "tune" in sides.values()
    assert ("check" in sides.values())==(role=="both"),sides
assert lib["zone"](10,5,dict(options,stride=0,holdout="both"),56)=="fit"
save("b.tif",np.zeros_like(second),"ortho")
assert not lib["measure"](req)["points"]
pair=lib["coverage"](scan)["pairs"][0]
assert pair["samples"] and pair["interior"] and pair["texture"]==pair["nearby"]==0
# A 72-pixel overlap between the centres of the former 128-column preview.
strip=np.full((144,12288),-9999.,np.float32)
strip[:,60:132]=cv.GaussianBlur(rng.normal(size=(144,72)).astype("f4"),(0,0),1.7)-5.
for name in ("a.tif","b.tif"):
    save(name,strip,"ortho")
scan["options"]=dict(options,stride=0)
pair=lib["coverage"](scan)["pairs"][0]
assert pair["texture"]>0 and pair["samples"]>pair["texture"]
save("b.tif",np.roll(strip,80,axis=1),"ortho")
pair=lib["coverage"](scan)["pairs"][0]
assert not pair["samples"] and not pair["texture"] and pair["nearby"]>0,pair
"""
        with tempfile.TemporaryDirectory() as tmp:
            env=child_environment(PREFIX)
            env.update(HOME=tmp,TMPDIR=tmp,GDAL_PAM_ENABLED="NO",PROJ_NETWORK="OFF")
            opts=ground.options(dict(methods=["kaze","rootsift","phase"],block=384,spacing=24))
            opts["row_offsets"]=ground.partition(dict(width=1080,height=654),opts)["offsets"]
            proc=subprocess.run([str(Path(PREFIX)/"bin/python"),"-I","-B","-c",script,str(ground.WORKER),json.dumps(opts)],
                                cwd=tmp,env=env,timeout=90,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True)
            self.assertEqual(proc.returncode,0,proc.stdout[-1000:])
