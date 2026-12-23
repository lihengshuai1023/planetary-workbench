"""Line-time, terrain support and solar incidence are separate observations."""
import json
from pathlib import Path
import tempfile
import unittest

from planetary_workbench import solar_geometry as sun,final_ortho
from planetary_workbench.production_grid import polar_projection
from planetary_workbench.domain import ValidationError
from test_production_rasters import run_gdal,PREFIX


def pvl(sample,line,t,longitude="0.0 <DEGREE>"):
    return f"""
Group = GroundPoint
  Sample = {sample}
  Line = {line}
  EphemerisTime = {t} <seconds>
  SunPosition = (150000000.0, 0,
                 0.0) <km>
  SubSolarLatitude = 0 <DEGREE>
  SubSolarLongitude = {longitude}
End_Group
"""


class SolarTest(unittest.TestCase):
    def test_units_times_and_missing_angles(self):
        coords=sun.coordinates(9,3)
        self.assertEqual(coords,[(5,1),(5,2),(5,3)])
        src=pvl(5,1,21)+pvl(5,2,17)+pvl(5,3,13,"NULL")
        records=sun.ephemeris(src,coords)
        self.assertEqual(records[0]["sun_m"],[1.5e11,0,0])
        self.assertEqual(records[2]["line0"],2)
        self.assertFalse(records[2]["checked"])
        for damaged in [src.replace("<km>","<m>"),src.replace("km","AU"),
                        src.replace("150000000.0","150"),src.replace("21 <","16 <"),
                        src.replace("Longitude = 0","Longitude = 84"),
                        src.replace("Line = 1","Line = 0"),src+src]:
            with self.assertRaises(ValueError):
                sun.ephemeris(damaged,coords)

    def test_options_separate_from_visibility(self):
        cfg=dict(mode="final_ortho",parent_id="7"*32,surface="stereo",
                 resolution_m=2,trace_m=0,image_ids=["a"])
        self.assertEqual(final_ortho.settings(cfg),cfg)
        self.assertEqual(final_ortho.settings(cfg|dict(sun_m=240))["trace_m"],0)
        for x in [True,None,"",float("nan"),-1,20001]:
            with self.subTest(x=x),self.assertRaises(ValidationError):
                final_ortho.settings(cfg|dict(sun_m=x))


CODE = r"""
import json,sys
import numpy as np
req=json.loads(sys.argv[1])
sys.path.insert(0,req["code"])
import solar_field as s
import terrain_raster as tr
grid=req["grid"]
h,w=grid["height"],grid["width"]
assert h==w==80
frame=s.ray.Frame(grid["proj"])
# Missing line-time sections cannot borrow another exposure's solar vector.
k=[dict(line0=i*2,sun_m=[100.+i,20.,30.] if i!=2 else None) for i in range(5)]
v=s.positions(k,np.array([[-1.,0.,1.,2.,3.,4.,5.,6.,7.,8.,9.,np.nan]]))
np.testing.assert_allclose(v[0,:,0],[np.nan,100,100.5,101,np.nan,np.nan,np.nan,103,103.5,104,np.nan,np.nan],equal_nan=True)
def vectors(sign=1,deg=8.):
    y,x=np.indices((h,w))
    u=frame.unit(-400.+(x.ravel()+.5)*10,400.-(y.ravel()+.5)*10)
    east=np.broadcast_to([0.,sign,0.],u.shape)
    east=east-u*(east*u).sum(axis=1)[:,None]
    east/=np.linalg.norm(east,axis=1)[:,None]
    ang=np.radians(deg)
    return (u*1737400+1.5e11*(u*np.sin(ang)+east*np.cos(ang))).reshape(h,w,3)
def evaluate(z,vector):
    return s.horizon(grid,(0,0,w,h),(0,0,w,h),z,vector,100.)
c=s.CODES
z=np.zeros((h,w),"f4")
vp=vectors()
m,a=evaluate(z,vp)
assert m[39,36]==c["exposed"] and abs(a[39,36]-8.)<.01
assert m[39,-1]==c["unknown"] and np.isnan(a[39,-1])
z[:,40:43]=18.
m,a=evaluate(z,vp)
assert m[39,36]==c["shadow"] and a[39,36]<0.
assert m[39,46]==c["exposed"]
other,_=evaluate(z,vectors(-1))
assert other[39,36]==c["exposed"] and other[39,46]==c["shadow"]
# Horizon crossing a hole (including a censored fill) is not measured.
z[:,38]=np.nan
missing,_=evaluate(z,vp)
assert missing[39,36]==c["unknown"]
z[:]=0
edge,_=evaluate(z,vectors(deg=.1))
assert edge[30,30]==c["limb"]
vp[20,20]=np.nan
z[:,25:30]=10.
z[5:8,3:10]=np.nan
m,a=evaluate(z,vp)
assert m[20,20]==c["unknown"]
for win,outer,core in tr.tiles(grid,edge=23,margin=16):
    x,y,b,d=win
    u,v,q,p=outer
    idx=np.s_[y:y+d,x:x+b]
    code,angle=s.horizon(grid,win,outer,z[v:v+p,u:u+q],vp[idx],100.)
    np.testing.assert_array_equal(code,m[idx])
    np.testing.assert_allclose(angle,a[idx],atol=1e-6,equal_nan=True)
# A projected cell is only classified at its DEM centre; neither elevation
# interpolation nor an unchecked neighbour can grant illumination.
from osgeo import gdal
gdal.UseExceptions()
def layer(filename,z,kind):
    out=tr.layer(filename,grid,"test","sample",kind)
    out.GetRasterBand(1).WriteArray(z)
    out.FlushCache()
    return out
values=np.zeros((h,w),"u4")
values[:,35]=1
terrain=layer("terrain.tif",np.zeros((h,w),"f4"),gdal.GDT_Float32)
fill=layer("fill.tif",values,gdal.GDT_UInt32)
values[:]=0
values[:,55]=128
risks=layer("risks.tif",values,gdal.GDT_UInt32)
req=dict(dem=grid,run_id="sample",solar=dict(distance_m=80.,knots=[
    dict(line0=n,sun_m=vp[40,40].tolist()) for n in (0,10)]))
lines=np.full((h//4,w//4),5.)
local=s.local_map(req,terrain,fill,risks,lines,4)
light,angle=s.sample(local,grid,np.array([-1,10.,32.,45.,48.,64.,85.]),np.array([38.]))
assert light.tolist()==[[3,1,3,1,3,1,3]],light
assert np.array_equal(np.isnan(angle),light==3)
print("ok")
"""


@unittest.skipUnless(PREFIX,"需要 GDAL 科研环境")
class SolarFieldTest(unittest.TestCase):
    def test_sun_not_spacecraft_and_exact_tile_support(self):
        for pole in ("south","north"):
            name,proj,wkt,_=polar_projection(pole)
            grid=dict(width=80,height=80,resolution_m=10,extent=[-400,-400,400,400],proj=proj,wkt=wkt,name=name)
            req=dict(grid=grid,code=str(Path(final_ortho.__file__).parent))
            with self.subTest(pole=pole),tempfile.TemporaryDirectory() as folder:
                result=run_gdal(Path(folder),PREFIX,CODE,json.dumps(req))
                self.assertEqual(result.strip(),"ok")
