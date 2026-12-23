"""Exact neighbourhood contracts for the opt-in DOM brightness transition."""
from pathlib import Path
import os
import tempfile
import unittest

from test_production_rasters import run_gdal

PREFIX=os.environ.get("PLANETARY_TEST_GDAL_PREFIX")
SCIENCE=Path(__file__).resolve().parents[1]/"planetary_workbench"


CODE=r"""
import sys
sys.path.insert(0,sys.argv[1])
import numpy as np
import dom_transition as dt
from dom_render import FLAGS
from dom_model import BLOCKED
from terrain_raster import tiles

def inequalities(z,d,label):
    assert np.max(np.abs(d))<=10.
    assert np.all((z+d>=0)&(z+d<=255))
    assert not np.any(d[label==0])
    for axes in (False,True):
        x,u,k=(a.T if axes else a for a in (z,d,label))
        for n in [1,3,4,5,6,7,8]:
            run=np.logical_and.reduce([k[:,:-n]==k[:,i:k.shape[1]-n+i] for i in range(1,n+1)])
            assert np.all(np.abs((u[:,n:]-u[:,:-n])[run])<=(1.5 if n==1 else 3.5)+.0001)
        for row,col in zip(*np.where((k[:,1:]!=k[:,:-1])&(k[:,1:]>0)&(k[:,:-1]>0))):
            # 2 and 3 are both ShadowCam. The longer cross-sensor
            # profile budget does not apply to same-camera seams.
            cross=(k[row,col]==1)!=(k[row,col+1]==1)
            for m in range(1,9 if cross else 2):
                if col-m+1<0 or col+m>=x.shape[1]:
                    break
                p=np.s_[row,col+1-m:col+1]
                q=np.s_[row,col+1:col+1+m]
                if not ((k[p]==k[row,col]).all() and (k[q]==k[row,col+1]).all()):
                    break
                raw=x[p].mean()-x[q].mean()
                new=raw+u[p].mean()-u[q].mean()
                eps=(1.5 if m==1 else 3)+.0001
                assert min(raw,.25*raw)-eps<=new<=max(raw,.25*raw)+eps,(row,col,m,raw,new)
        for col in (1,-1):
            p=np.s_[:-1,:-1] if col==1 else np.s_[:-1,1:]
            q=np.s_[1:,1:] if col==1 else np.s_[1:,:-1]
            both=(k[p]!=0)&(k[q]!=0)
            change=(u[p]-u[q])[both]
            raw=np.where(k[p]!=k[q],x[p]-x[q],0)[both]
            assert np.all(change<=1.5*2**.5+.75*np.maximum(-raw,0)+.0001)
            assert np.all(-change<=1.5*2**.5+.75*np.maximum(raw,0)+.0001)
class Scene:
    def __init__(self,name,z):
        self.meta={"sensor":name}
        self.value=z.copy()
        self.good=np.ones(z.shape,bool)
        self.state=np.zeros(z.shape,"u4")
    def stretch(self,z):
        return z/255
    def read(self,win):
        x,y,w,h=win
        crop=np.s_[y:y+h,x:x+w]
        return self.value[crop],self.good[crop],self.state[crop],None
rng=np.random.default_rng(91)
h,w=256,280
y,x=np.indices((h,w))
a=Scene("nac",np.full((h,w),130,"f4"))
b=Scene("shadowcam",a.value)
c=Scene("shadowcam",a.value)
label=np.where(x<140,1,np.where(x>=144,3,2))
label[80:90,129:140]=0
b.value[8:10,140]=175
b.value[20:22,140]=120
a.value[20:22,140]=141
b.good[30:33,139]=False
a.state[40:41,140]=BLOCKED
c.value[57,143]=85
risk=np.zeros((h,w),"u4")
risk[50,140]=FLAGS["manual"]
risk[60,140]=FLAGS["fallback"]
risk[60,141]=FLAGS["blocked"]
risk[100,140]=FLAGS["registration_unknown"]
z=np.where(label==1,165,80).astype("f4")
z[label==0]=0
inputs=[a,b,c]
win=(0,0,w,h)
d,g=dt.offsets(z,z,label,risk,inputs,win,FLAGS)
for row,col,why in [(8,139,"strong_edge"),(20,139,"opposed"),(30,139,"unavailable"),
                    (40,139,"occluded"),(57,143,"strong_edge")]:
    assert np.all(g[row,col:col+2]&dt.REASONS[why]),(row,col,why)
for row,col,why in [(50,140,"locked"),(60,140,"fallback"),(60,141,"occluded")]:
    assert g[row,col]&dt.REASONS[why]
assert not np.any((g!=0)&(d!=0)) and np.count_nonzero(d)>1000
assert np.all(d[:,0:120]==0)
extra=dict(saturation=y==131,stray_light=y==132,shadow_edge=y==133)
change,guard=dt.offsets(z,z,label,risk,inputs,win,FLAGS,extra)
for i,key in enumerate(extra,131):
    assert guard[i,139]&dt.REASONS[key] and not change[i,139]
inequalities(z,d,label)
for edge in [37,128]:
    for crop,outer,core in tiles(dict(width=w,height=h),edge=edge,margin=dt.HALO):
        l,t,u,v=outer
        sl=np.s_[t:t+v,l:l+u]
        local,flags=dt.offsets(z[sl],z[sl],label[sl],risk[sl],inputs,outer,FLAGS)
        np.testing.assert_array_equal(local[core],d[sl][core])
        np.testing.assert_array_equal(flags[core],g[sl][core])
# Close to the radiometric limits, same sign/same label chains with fixed
# ends and long profiles in both directions. No wrapped array indexing.
for shape in [(1,30),(30,1),(48,55),(99,86),(160,189)]:
    y,x=np.indices(shape)
    label=1+((x//16+y//17)%2)
    z=rng.uniform(0,255,shape).astype("f4")
    z[0,:]=255
    z[1::7,3::9]=0
    a,b=[Scene(k,np.full(shape,127,"f4")) for k in ("nac","shadowcam")]
    risk=np.where((x+y)%13==0,FLAGS["manual"],0).astype("u4")
    win=(0,0,shape[1],shape[0])
    u,_=dt.offsets(z,np.where(label==1,92.,199.),label,risk,[a,b],win,FLAGS)
    inequalities(z,u,label)
    b.meta.update(sensor="nac")
    same,g=dt.offsets(z,z,label,risk,[a,b],win,FLAGS)
    assert not (same.any() or g.any())
# Compare long, continuous label runs, including fixed endpoints at distance
# 3-8 that are separated from a moving pixel by one or more fixed neighbours.
for trial in range(10):
    label=1+((x//14+y//24)%2)
    initial=np.clip(rng.uniform(-10,10,shape),-z,255-z)
    initial[rng.random(shape)<.48]=0
    small=dt.profiles(z,initial,label,dt.neighbours(label))
    result=dt.limits(z,small,label)
    assert np.all(np.abs(result)<=np.abs(initial)+1.e-8)
    assert np.all(initial*result>=0)
    inequalities(z,result,label)
print("ok")
"""


@unittest.skipUnless(PREFIX,"scientific runtime")
class TransitionTest(unittest.TestCase):
    def test_edges_protection_full_frame_tile_and_bounds(self):
        with tempfile.TemporaryDirectory() as base:
            value=run_gdal(Path(base),PREFIX,CODE,str(SCIENCE),timeout=90)
            self.assertEqual(value.strip(),"ok")
