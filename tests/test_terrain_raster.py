"""Real GeoTIFFs with controlled heights and support, no mission data."""
import json
import os
from pathlib import Path
import tempfile
import unittest

from planetary_workbench.production_grid import polar_projection
from planetary_workbench.terrain_fusion import DEFAULTS
from test_production_rasters import run_gdal

PREFIX = os.environ.get("PLANETARY_TEST_GDAL_PREFIX")
SCIENCE = Path(__file__).resolve().parents[1] / "planetary_workbench"

MERGE = r"""
import json, os, sys
from pathlib import Path
import numpy as np
from osgeo import gdal

gdal.UseExceptions()
req = json.loads(sys.argv[1])
sys.path.insert(0, req.pop("science"))
import terrain_raster as tr
import terrain_merge as tm

grid = req["grid"]
y,x = np.indices((grid["height"], grid["width"]))
z = (x - 310)*0.25 + (y - 23)*0.5
# Independent, same-grid reference includes all possible pixels.
ref = tr.layer("ref.tif",grid,"dem","test",unit="m")
tr.write(ref,0,0,z-0.25,np.ones_like(x,bool))
ref = None
req["reference"] = str(Path("ref.tif").resolve())
# terrain with a small smooth gap crossing a block boundary,
# one touching the inner ring, one exterior, a cliff and a conflict
for k,sensor in enumerate(("nac","shadowcam")):
    h = z + k
    h[25:29,405:409] += 60*k
    h[(x > 600) if k==0 else (x < 180)] = np.nan
    h[45:47,383:385] = np.nan
    h[70:74,99] = np.nan
    h[80,1] = np.nan
    h[30:36,500:502] += 70
    h[33,502] = np.nan
    files = {}
    for role,v in (("product",h),("quality",1),("sigma",2),("angle",24),("accepted",3),("risks",0)):
        name = sensor+"-"+role+".tif"
        raster = tr.layer(name,grid,"dem" if role=="product" else role,"fixture")
        tr.write(raster,0,0,np.broadcast_to(v,h.shape),np.isfinite(h))
        raster = None
        files[role] = str(Path(name).resolve())
    req["groups"].append(dict(id=sensor+"-pair",sensor=sensor,number=k+1,
        observations=["A","B"],files=files,pixels=int(np.isfinite(h).sum())))

def inspect(name):
    ds = gdal.Open(name)
    a = ds.ReadAsArray().astype(float)
    a[a==ds.GetRasterBand(1).GetNoDataValue()] = np.nan
    return a

def run(edge,fill=False):
    here = Path.cwd()
    name = "case%d_%d"%(edge,fill)
    Path(name).mkdir()
    os.chdir(name)
    req["options"]["fill_lola"] = fill
    tr.tiles = lambda grid,edge_=384,margin=0,**kw: old(grid,min(edge,kw.get("edge",edge_)),margin)
    try:
        result = tm.merge(req)
        layers = {role:inspect(f) for f,role in result["files"] if f.endswith(".tif")}
    finally:
        os.chdir(here)
    return result["fusion"],layers

old = tr.tiles
report,a = run(384)
second,b = run(95)
assert a.keys()==b.keys()
for role in a:
    np.testing.assert_array_equal(a[role],b[role],err_msg=role)
assert report["histogram"]==second["histogram"]
assert report["fill"]==dict(interpolation=4,lola=0),report["fill"]
assert report["conflicts"]==16
assert report["stereo"]["area_pixels"]==(780-2)*(140-2)-10*10
assert np.isnan(a["product"][0,:]).all()
assert np.isnan(a["source"][70:80,100:110]).all()
assert np.isnan(a["product"][70:74,99]).all()
assert np.isnan(a["product"][80,1])
assert np.isnan(a["product"][33,502])
assert a["source"][45,383]==4 and a["fill"][45,383]==1
assert a["valid_pairs"][45,383]==0
np.testing.assert_allclose(a["product"][45:47,383:385],z[45:47,383:385]+.5,atol=.0001)
assert a["product"][23,310]==.5
assert a["source"][23,310]==3 and a["disjoint"][23,310]==2
assert a["source"][23,120]==1 and a["source"][23,700]==2
assert a["observations"][23,310]==4
assert a["nac"][23,310]==0 and a["shadowcam"][23,310]==1
assert a["nac"][23,200]<0
assert np.isnan(a["product"][25:29,405:409]).all()
assert (a["risks"][25:29,405:409]==4).all()
assert a["difference"][25,405]==-61
assert a["valid_pairs"][25,405]==0 and a["possible"][25,405]==2
assert a["weights"][:,25,405].sum()==0
np.testing.assert_allclose(a["weights"][:,23,310],[.5,.5])
last,c = run(173,True)
assert last["fill"]==dict(interpolation=4,lola=6),last["fill"]
for role in ("stereo","risks","valid_pairs","disjoint","observations","weights","points"):
    np.testing.assert_array_equal(c[role],a[role])
assert c["source"][80,1]==5 and c["fill"][80,1]==2
assert c["product"][80,1]==z[80,1]-.25
assert np.isnan(c["product"][70:80,100:110]).all()
assert np.isnan(c["product"][25:29,405:409]).all()
print(json.dumps(report["histogram"]))
"""


@unittest.skipUnless(PREFIX, "需要可用的 GDAL 科研环境")
class TerrainRasterTest(unittest.TestCase):
    def test_sources_and_block_edges(self):
        name, proj, wkt, _ = polar_projection("south")

        def ring(x,y,w,h):
            return [[(u-390)*10,(70-v)*10] for u,v in
                    [(x,y),(x+w,y),(x+w,y+h),(x,y+h),(x,y)]]

        grid=dict(width=780,height=140,wkt=wkt,proj=proj,name=name,radius_m=1737400,
                  extent=[-3900,-700,3900,700],resolution_m=10,
                  mask=dict(coordinates=[[ring(1,1,778,138),ring(100,70,10,10)]]))
        req=dict(grid=grid,science=str(SCIENCE),run_id="fixture",groups=[],
                 options=dict(DEFAULTS,interpolate_m=45,use_lola=True))
        with tempfile.TemporaryDirectory() as root:
            hist=json.loads(run_gdal(Path(root),PREFIX,MERGE,json.dumps(req)))
            self.assertEqual(hist["pairs"],hist["disjoint"])
            self.assertGreater(hist["pairs"][2],0)
            self.assertEqual(hist["pairs"][0],26)
            self.assertEqual(hist["observations"][4],hist["pairs"][2])

