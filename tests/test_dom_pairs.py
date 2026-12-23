"""The DOM seam review must never borrow evidence from a different pair."""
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
from pathlib import Path
import numpy as np
from scipy import ndimage as ndi
import dom_pairs as review
from dom_model import BLOCKED

# A lock, an occlusion, a hole and the edge of a tile cannot supply a match.
class Scene:
    def __init__(self,key,z):
        self.meta=dict(step=key,sensor="nac" if key=="a" else "shadowcam")
        self.grid=dict(width=z.shape[1],height=z.shape[0])
        self.options=dict(max_shift_px=.85,feather_px=9)
        self.z=z.copy()
        self.valid=np.ones(z.shape,bool)
        self.lock=np.zeros(z.shape,bool)
        self.flags=np.zeros(z.shape,"u4")
    def read(self,win):
        x,y,w,h=win
        sl=np.s_[y:y+h,x:x+w]
        return self.z[sl],self.valid[sl],self.flags[sl],self.lock[sl]
    def stretch(self,z):
        return z
    def chip(self):
        return dict(z=self.z,tone=self.z.copy(),good=self.valid&(self.flags==0),lock=self.lock)

n=192
rng=np.random.default_rng(4)
z=ndi.gaussian_filter(rng.random((n,n)),1).astype("f4")
a=Scene("a",z)
b=Scene("b",z)
c=Scene("c",np.roll(z,3,axis=0))
images=[a,b,c]
Path("registration.csv").write_text("step_a,step_b,status,row0,column0\na,c,risk,0,0\n")
edges=review.Review(images,n)
M=review.CODES
def check():
    result=edges._measure(3,3,0,1)
    return result[0] if result else None
assert edges.measure(0,1,0,1) is None
assert check()==M["passed"]
b.z[:]=1-z
assert check()==M["polarity"]
b.z[:]=np.roll(z,(1,-2),axis=(0,1))
assert check()==M["displaced"]
b.z[:]=.4
assert check() is None
b.z[:]=z
for field,value in ((b.valid,False),(b.flags,BLOCKED),(a.lock,True)):
    old=field.copy()
    field[84,84]=value
    assert check() is None
    field[:]=old
# A missing corner lies beyond the circular validity test but falls in
# the searched square. Restrict the evidence location to exercise that case.
original=review.model.match
review.model.match=lambda *args,**kwargs:dict(row=32,column=32,dx=0.,dy=0.)
b.valid[62,62]=False
assert check() is None
b.valid[:]=True
review.model.match=original
y,x=np.indices(z.shape)
labels=np.where(x<84,0,1)
inner=np.s_[0:n,0:n]
def verify():
    chips=[im.chip() for im in images]
    data,registration,peer,strength=edges.evaluate(labels,chips,inner,(0,0,n,n),np.array([[3]]))
    code=data["seam_code"][0]
    assert np.array_equal(strength>0,code==M["passed"])
    assert not ((peer==2)&(strength>0)).any()
    assert np.all(data["all_views"][0]==3)
    return code,registration,strength
code,reg,strength=verify()
assert code[84,84]==M["passed"] and reg[84,84]==1 and strength[84,84]>.99
assert np.all(code[:,:72]==M["outside"])
edges.rejected.add((0,0,0,1))
code,reg,strength=verify()
assert code[84,84]==M["prior_risk"] and reg[84,84]==3 and not strength.any()
edges.rejected.remove((0,0,0,1))
# A local veto disables the pixel without transferring permission to its rim.
a.lock[84,84]=True
a.valid[85,84]=False
b.z[86,84]=0.
a.z[86,84]=1.
code,reg,strength=verify()
assert code[84,84]==M["manual"] and code[85,84]==M["unsupported"]
assert code[86,84]==M["appearance"] and code[87,84]==M["edge"]
assert not strength[83:88,84].any()
# A no-data corridor, a diagonal across two missing corners, and a tie
# between two different neighbours all keep the primary source alone.
labels=np.array([[0,0,1,1,-1,1,1],[0,0,1,1,-1,1,1]])
p,d=review.contacts(labels,9)
assert np.all(p[:,4:]==-1) and np.all(p[:,2:4]==0)
p,d=review.contacts(np.array([[1,0,-1],[-1,-1,0]]),4)
assert p[1,2]==-1
p,d=review.contacts(np.array([[0,1,2],[0,1,2],[0,1,2]]),4)
assert (p[:,1]==-1).all()
print("ok")
"""


@unittest.skipUnless(PREFIX,"scientific runtime")
class SeamReviewTest(unittest.TestCase):
    def test_pair_evidence_and_spatial_support(self):
        with tempfile.TemporaryDirectory() as base:
            result=run_gdal(Path(base),PREFIX,CODE,str(SCIENCE),timeout=40)
            self.assertEqual(result.strip(),"ok")
