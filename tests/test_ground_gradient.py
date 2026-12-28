"""Cross-illumination matching and protection of spatial validation samples."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from planetary_workbench import control_ground as ground
from planetary_workbench.dependencies import child_environment
from planetary_workbench.domain import ValidationError
from test_control_match import PREFIX


class GradientOptions(unittest.TestCase):
    def test_signature_and_defaults(self):
        legacy=ground.options({})
        self.assertNotIn("gradient_search",legacy)
        self.assertEqual(ground.signature(legacy),ground.digest(ground.WORKER))
        new=ground.options({"methods":["gradient"]})
        self.assertEqual(new["gradient_search"],32)
        original=ground.signature(new)
        self.assertNotEqual(original,ground.signature(legacy))
        with patch.object(ground,"GRADIENT",Path(__file__)):
            self.assertNotEqual(original,ground.signature(new))
            self.assertEqual(ground.signature(legacy),ground.digest(ground.WORKER))
        for options in [dict(gradient_search=10), dict(methods=["gradient","gradient"])]+[
                dict(methods=["gradient"],gradient_search=v) for v in (True,None,5,129,"8",8.1)]:
            with self.subTest(options=options), self.assertRaises(ValidationError):
                ground.options(options)

    def test_dispatch(self):
        calls=[]
        class Runner:
            def run(self,args,tag,timeout):
                calls.append((Path(args[-1]),tag))
                (self.work/"optical.json").write_text("{}")
        with tempfile.TemporaryDirectory() as folder:
            runner=Runner()
            runner.work=runner.prefix=Path(folder)
            opts=ground.options(dict(methods=["gradient"]))
            ground._optics(runner,dict(options=opts,ortho=[]),"coverage")
            ground._optics(runner,dict(options=opts,views=[]),"pair")
            ground._optics(runner,dict(options=ground.options({}),views=[]),"old")
            self.assertEqual(calls[-1][0],ground.WORKER)
            path=ground.digest(ground.REVISIT)
            with self.assertRaises(ValidationError):
                ground._optics(runner,dict(options=opts,views=[],revisit="mismatch"),"retry")
            ground._optics(runner,dict(options=opts,views=[],revisit=path),"dense")
        self.assertEqual(calls,[(ground.WORKER,"coverage"),(ground.GRADIENT,"pair"),(ground.WORKER,"old"),(ground.REVISIT,"dense")])


SETUP="""
import runpy,sys,numpy as np,cv2 as cv,json
from osgeo import gdal,osr
gdal.UseExceptions()
osr.UseExceptions()
cv.setNumThreads(1)
cv.setRNGSeed(189)
lib=runpy.run_path(sys.argv[1])
o=json.loads(sys.argv[2])
s=osr.SpatialReference()
s.SetFromUserInput("+proj=stere +lat_0=-90 +lon_0=0 +R=1737400 +units=m +type=crs")
def save(name,data,kind="ortho",origin=0):
    h,w=data.shape
    ds=gdal.GetDriverByName("GTiff").Create(name+".tif",w,h,1,gdal.GDT_Float32)
    ds.SetSpatialRef(s)
    ds.SetGeoTransform((10000+origin,3,0,1000,0,-3))
    ds.SetMetadata(dict(WORKBENCH_PRODUCT=kind,WORKBENCH_RUN="x",LUNAR_RADIUS_M="1737400",
                        SURFACE="reference_dem",HEIGHT_REFERENCE="sphere_1737400"))
    b=ds.GetRasterBand(1)
    b.SetNoDataValue(-9999.)
    if kind=="reference":b.SetUnitType("m")
    b.WriteArray(data)
    b=None
    ds=None
"""


REVISIT="""
import ground_revisit as dense
grad=dense.grad
h,w=112,896
a=cv.GaussianBlur(np.random.default_rng(43).normal(size=(h,w)).astype("f4"),(0,0),1.9)
b=-a
a[:,380:620]=-9999.
save("a",a)
save("b",b)
save("dem",np.full_like(a,-1100),"reference")
req=dict(run="x",options=o,views=[dict(path=f+".tif") for f in "ab"],terrain=dict(path="dem.tif"),
         hints=[],revisit="test")
original=grad.measure(req)
held=[r for r in original["points"] if r["purpose"]!="fit"]
assert {r["purpose"] for r in original["points"]}=={"fit","tune","check"}
calls=[]
refine=grad.refine
def trace(*args):
    calls.append(args[2])
    return refine(*args)
grad.refine=trace
result=dense.measure(req)
assert result["revisit"]["previous_candidates"]==original["proposed"]
assert result["revisit"]["held"]==len(held)
assert [r for r in result["points"] if r["purpose"]!="fit"]==held
assert result["proposed"]["gradient_dense"] < len(calls) < (
    result["proposed"]["gradient_dense"]+original["proposed"]["gradient"])
"""


EXPERIMENT=SETUP+"""
rng=np.random.default_rng(34)
h,w=640,866
terrain=cv.GaussianBlur(rng.normal(size=(h,w)).astype("f4"),(0,0),1.9)
a,b=(cv.Sobel(terrain,cv.CV_32F,i,1-i) for i in (1,0))
delta=np.array([-10.25,6.375])
def shifted(v):
    return cv.warpAffine(v,np.column_stack((np.eye(2),delta)),(w,h),flags=cv.INTER_CUBIC,borderValue=0)
b=shifted(b)*.0001-.003
b[:,:58]=-9999.
dem=np.full((h,w),-1200.,np.float32)
dem[380:415,:]=-9999.
save("dem",dem,"reference")
req=dict(run="x",options=o,views=[dict(path=f+".tif") for f in "ab"],terrain=dict(path="dem.tif"),hints=[])
def measure(left,right,**kw):
    save("a",left)
    save("b",right)
    result=lib["measure"](dict(req,options=dict(o,**kw)))
    json.dumps(result,allow_nan=False)
    print(result["proposed"],result["rejected"],len(result["points"]))
    return result["points"]
def check(rows):
    d=np.array([np.subtract(r["b"],r["a"]) for r in rows])
    assert len(rows)>28,len(rows)
    errors=np.linalg.norm(d-delta,axis=1)
    print("median",np.median(d,axis=0),"p95",np.percentile(errors,95),"max",max(errors))
    assert np.median(errors)<.22 and np.percentile(errors,95)<.48 and max(errors)<1.
    assert set(r["purpose"] for r in rows)=={"fit","tune","check"}
    for r in rows:
        assert r["xy"][0]!=r["xy"][1]
        for p in r["xyz"]:
            assert abs(np.linalg.norm(p)-1736200)<.001
        assert all(lib["core"].zone(*r[k],o,lib["MARGIN"])==r["purpose"] for k in ("a","b"))
        assert not any(378<=r[k][1]<416 for k in ("a","b"))
        assert r["roundtrip"]<=o["consistency"]
        if r["method"]=="gradient":
            assert r["search_px"]==min(o["gradient_search"],o["search"])
            assert r["initial_corr"]>=o["correlation"]
            assert r["reciprocal_corr"]>=.9*o["correlation"]
def fit(rows):
    return [r for r in rows if r["purpose"]=="fit"]
rows=measure(a,b)
check(rows)
assert all(p["method"]=="gradient" for p in rows)
groups=lib["groups_for"](0,0,w,h,o)
assert (groups[192:,100:500]==lib["groups_for"](100,192,400,h-192,o)).all()
altered=a.copy()
reserved=groups!=0
altered[reserved]=rng.normal(0,1.e5,reserved.sum())
assert fit(measure(altered,b))==fit(rows)
# Repeat the fit search in smaller cells only. The reserved groups must
# remain unchanged, even when a new version contains more fitting points.
import ground_revisit as dense
def revisit(z):
    save("a",z)
    save("b",b)
    return dense.measure(dict(req,revisit="test"))["points"]
more=revisit(a)
assert [r for r in rows if r["purpose"]!="fit"]==[r for r in more if r["purpose"]!="fit"]
assert fit(more)==fit(revisit(altered))
check(more)
assert all(r.get("mesh_px")==8 for r in fit(more))
from itertools import combinations
for p,q in combinations(fit(more),2):
    for key in ("a","b"):
        assert np.linalg.norm(np.subtract(p[key],q[key]))>=o["spacing"]
# Same data with reversed contrast, plus the conventional detector.
methods=["rootsift","gradient","phase"]
rev=measure(a,-shifted(a),methods=methods)
check(rev)
assert fit(rev)==fit(measure(altered,-shifted(a),methods=methods))
assert not fit(measure(a,np.zeros_like(a)))
assert not fit(measure(a,np.full_like(a,-9999)))
assert not fit(measure(a,rng.normal(size=(h,w)).astype("f4")))
assert not fit(measure(a,b,search=5))
stripe=np.tile(np.sin(np.arange(w)*.5),(h,1)).astype("f4")
assert not fit(measure(stripe,-stripe))
save("b",b,origin=1)
try:
    lib["measure"](req)
    raise AssertionError("accepted misaligned grids")
except ValueError:
    pass
# Check the 2x2 shortcut against a direct SVD for a non-orthogonal example.
def whiten(x):
    u,s,v=np.linalg.svd(x,full_matrices=False)
    return u
gen=lambda n:rng.normal(size=(n,n)).astype("f4")
p=gen(13);q=gen(13)*.6+p*.2
x=gen(25);y=gen(25)*.4+x*.7
corr=lib["correlation"]([p,q],[x,y],6)
assert corr.shape==(13,13)
one=whiten(np.stack((p,q),axis=2).reshape(-1,2))
for j,i in ((0,0),(3,8),(7,6),(12,12)):
    two=whiten(np.stack((x,y),axis=2)[j:j+13,i:i+13].reshape(-1,2))
    assert abs(corr[j,i]-np.linalg.svd(one.T@two,compute_uv=False)[0])<.00001
assert lib["correlation"]([p,p],[x,y],6) is None
assert lib["correlation"]([p,q],[x,x],6) is None
"""


@unittest.skipUnless(PREFIX,"需要 GDAL、OpenCV 与 NumPy")
class GradientExperiment(unittest.TestCase):
    def test_revisit_counts_sparse_fit_seeds_without_measuring_them(self):
        with tempfile.TemporaryDirectory() as tmp:
            env=child_environment(PREFIX)
            env.update(HOME=tmp,TMPDIR=tmp,GDAL_PAM_ENABLED="NO",PROJ_NETWORK="OFF")
            opts=ground.options(dict(methods=["gradient"],block=256,stride=3,holdout="both",
                                     gradient_search=24,search=22,spacing=24,maximum=75))
            opts["row_offsets"]=ground.partition(dict(width=896,height=112),opts)["offsets"]
            proc=subprocess.run([str(Path(PREFIX)/"bin/python"),"-I","-B","-c",SETUP+REVISIT,
                                 str(ground.GRADIENT),json.dumps(opts)],cwd=tmp,env=env,timeout=9,
                                stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True)
            self.assertEqual(proc.returncode,0,proc.stdout[-1800:])

    def test_relief_in_opposite_and_perpendicular_illumination(self):
        with tempfile.TemporaryDirectory() as tmp:
            env=child_environment(PREFIX)
            env.update(HOME=tmp,TMPDIR=tmp,GDAL_PAM_ENABLED="NO",PROJ_NETWORK="OFF")
            opts=ground.options(dict(methods=["gradient"],block=256,stride=3,holdout="both",
                                     gradient_search=24,search=22,spacing=24,maximum=75))
            opts["row_offsets"]=ground.partition(dict(width=866,height=640),opts)["offsets"]
            proc=subprocess.run([str(Path(PREFIX)/"bin/python"),"-I","-B","-c",EXPERIMENT,
                                 str(ground.GRADIENT),json.dumps(opts)],cwd=tmp,env=env,timeout=100,
                                stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True)
            self.assertEqual(proc.returncode,0,proc.stdout[-1800:])
