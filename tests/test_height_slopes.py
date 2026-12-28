"""External sample uncertainty uses the derivative of the sampled surface."""
import json
from pathlib import Path
import tempfile
import unittest

from planetary_workbench import height_check
from planetary_workbench.domain import rectangle
from planetary_workbench.production_grid import make_grid
from test_production_rasters import PREFIX, run_gdal


TEST = r"""
import csv,json,sys
from pathlib import Path
import numpy as np
from osgeo import gdal
req=json.loads(sys.argv[1])
sys.path.insert(0, req.pop("code"))
import height_residuals as h
gdal.UseExceptions()
g=req["grid"]
left,_,_,top=g["extent"]
assert g["resolution_m"]==1 and g["width"]>390 and g["height"]>=12
y,x=np.indices((g["height"],g["width"]))
z=np.zeros(x.shape)
z[:,384]=1
area=h.geo.area_mask(g).ReadAsArray()!=0
valid=area.copy()

def write():
    ds=h.tr.layer("dem.tif",g,"dem","tiny",unit="m")
    h.tr.write(ds,0,0,z,valid)

def sample(points,external=True):
    with open("spots.csv","w",newline="",encoding="utf8") as f:
        w=csv.writer(f)
        w.writerow(["id","orbit","product","version","channel","utc","quality","lon","lat","x","y",
                    "height","cell","solar","slope"]+(["sigma_xy_m","sigma_h_m"] if external else []))
        for i,(col,row,height,slope) in enumerate(points):
            u,v=left+col+.5,top-row-.5
            w.writerow([f"p{i}",1+i,"g"+str(i),"v","","",0,np.degrees(u/1737400),np.degrees(v/1737400),
                        u,v,height,i,"",slope]+([.1,req["laser"]["max_sigma_m"]] if external else []))
    result=h.evaluate(req)["validation"]
    with open("spot-residuals.csv",encoding="utf-8-sig") as f:
        rows=list(csv.DictReader(f))
    assert result["absolute"]=="not_evaluated"
    return result,rows

# Two samples on opposite flanks adjacent to a processing tile boundary.
# The nearest centre is on a ridge with a vanishing central difference.
write()
points=[(383.65,5.25,.65,""),(384.35,7.25,.65,"")]
r,rows=sample(points)
assert r["meets_sample_target"] is None, r["external"]
assert r["external"]["slope_method"]=="bilinear_max_gradient"
assert r["layers"][0]["stats"]["rmse"]<1e-10
assert abs(r["external"]["max_projected_sigma_m"]-np.hypot(.1,.02))<1e-6
assert all(abs(float(row["slope_used_deg"])-45)<1e-5 for row in rows)
assert r["groups"]["steep"]["stats"]["n"]==2
req["validation"]["target_m"]=.11
assert sample(points)[0]["meets_sample_target"] is True
req["validation"]["repeated"]=True
assert sample(points)[0]["meets_sample_target"] is None
req["validation"]["repeated"]=False
# An exact limit is not a pass. Retaining the gradient angle as float32
# would round the uncertainty just below 0.50 m for this 3:1 slope.
z[:,384]=3
write()
req["laser"]["max_sigma_m"]=.4
req["validation"]["target_m"]=.5
r,_=sample([(383.65,5.25,1.95,""),(384.35,7.25,1.95,"")])
assert r["meets_sample_target"] is None and abs(r["external"]["max_projected_sigma_m"]-.5)<1e-12
z[:,384]=1
req["laser"]["max_sigma_m"]=.02
req["validation"]["target_m"]=.11
# A missing left quadrant must block an uncertainty-based verdict, even
# when the actual sample at the centre needs no weight from that quadrant.
valid[5,383]=False
write()
r,rows=sample([(384,5,1,""),points[1]])
assert rows[0]["product_status"]=="valid" and rows[0]["slope_used_deg"]==""
assert r["layers"][0]["stats"]["n"]==2 and r["external"]["unknown_slope"]==1
assert r["meets_sample_target"] is None
r,rows=sample([(383,5,0,""),points[1]])
assert rows[0]["product_status"]=="missing_cell" and r["layers"][0]["stats"]["orbits"]==1
assert r["external"]["orbits"]==2 and r["external"]["unknown_slope"]==0
# Laser footprints retain declared slope, or legacy local-centre grouping
# when omitted. They do not use point-survey eligibility.
valid[:]=area
write()
req["options"]["diameter_m"]=.5
try:
    sample(points)
except ValueError as exc:
    assert "光斑" in str(exc)
else:
    raise AssertionError("External observations must not be read as laser footprints")
req["options"].pop("external")
r,rows=sample([(384,5,1,31),(384,7,1,"")],False)
assert r["quadrature"]==36 and "external" not in r
assert [float(q["slope_used_deg"]) for q in rows]==[31,0]
assert r["groups"]["steep"]["stats"]["n"]==r["groups"]["gentle"]["stats"]["n"]==1
# Slope on a non-planar bilinear patch, with unequal ground scale factors.
def angles(z,x,y,sx=1.,sy=1.):
    return h.point_slopes(z,np.array(x,float),np.array(y,float),
                          np.full(len(x),sx),np.full(len(y),sy))
yy,xx=np.indices((5,5))
curved=2*xx-yy+.5*xx*yy
assert np.isclose(angles(curved,[1.25],[2.5],.5,.25)[0],
                  np.degrees(np.arctan(np.hypot(3.25*.5,(-1+.5*1.25)*.25))))
# Directional derivatives in each quadrant at pixel centres and along seams.
sx=np.array([0.,0.,2.,-1.,-1.])
sy=np.array([0.,0.,-4.,1.,1.])
z=sx[None,:]+sy[:,None]
for a in (z,z[:,::-1],z[::-1,:],z[::-1,::-1]):
    assert np.isclose(angles(a,[2],[2])[0],np.degrees(np.arctan(np.hypot(3,5))))
assert np.allclose(angles(z,[2,1.5],[1.5,2]),np.degrees(np.arctan([5,np.hypot(2,5)])))
assert np.isnan(angles(z,[0,4,2,2],[2,2,0,4])).all()
for i,j in [(1,1),(1,3),(3,1),(3,3)]:
    a=z.copy()
    a[i,j]=np.nan
    assert np.isnan(angles(a,[2],[2])[0])
# An unrelated NoData value on the other side does not invalidate a point.
a=z.copy()
a[1,1]=np.nan
assert np.isfinite(angles(a,[2.1],[2.1])[0])
print("ok")
"""


@unittest.skipUnless(PREFIX,"需要 GDAL 科研环境")
class ExternalSlopeTests(unittest.TestCase):
    def test_bilinear_gradients_and_uncertainty(self):
        region=rectangle(dict(west=-.0066,east=.0066,south=-.0002,north=.0002))
        req=dict(grid=make_grid(region,1),code=str(Path(height_check.__file__).parent),
                 options=dict(height_check.DEFAULTS,purpose="check",external=True,confirm_final=True),
                 run_id="tiny",files=dict(product="dem.tif"),layers=[dict(role="product")],
                 laser=dict(n=2,orbits=2,area=[0,1],outside=0,independent=True,max_sigma_xy_m=.1,max_sigma_m=.02),
                 validation=dict(repeated=False,related=[],target_m=.07))
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(run_gdal(Path(tmp),PREFIX,TEST,json.dumps(req)).strip(),"ok")

