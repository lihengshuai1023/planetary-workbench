"""Independent checks of v3 profile counting, protection and rework reads."""
import os
from pathlib import Path
import tempfile
import unittest

from test_production_rasters import run_gdal
from planetary_workbench import dom_fusion

PREFIX = os.environ.get("PLANETARY_TEST_GDAL_PREFIX")
SCIENCE = Path(__file__).resolve().parents[1] / "planetary_workbench"
IMPORTS = r"""
import sys
sys.path.insert(0,sys.argv[1])
import numpy as np
import dom_seam_tone as st
import dom_profiles as dp
import terrain_raster as tr
from rework_raster import overlaps
"""

TILES = r"""
def check(w,h,edge,margin,affected):
    grid = dict(width=w, height=h)
    def enumerate_cells(tiles):
        cells = {}
        for win,outer,core in tiles:
            x,y,n,m = win
            l,t,ow,oh = outer
            assert 0 <= l and l+ow <= w and 0 <= t and t+oh <= h
            assert core == (slice(y-t,y-t+m),slice(x-l,x-l+n))
            value = (outer, bool(affected and overlaps(win, affected)))
            for u in range(y, y+m, edge):
                for v in range(x, x+n, edge):
                    assert (v,u) not in cells
                    cells[v,u] = value
        return cells
    joined = list(dp.profile_tiles(grid, edge, margin, affected))
    base = list(tr.tiles(grid, edge, margin))
    assert enumerate_cells(base) == enumerate_cells(joined)
    assert sum(win[2]*win[3] for win,_,_ in joined) == w*h
    return len(joined)
assert check(512,256,79,st.HALO,None)==1
assert check(512,256,128,st.HALO,(0,0,256,256))==2
assert check(512,256,128,st.HALO,(24,0,260,256))==2
rng = np.random.default_rng(1737400)
for _ in range(120):
    w,h = map(int,rng.integers(1,3001,2))
    edge,margin = int(rng.integers(37,520)), int(rng.integers(0,700))
    x,y = int(rng.integers(w)),int(rng.integers(h))
    changed = x,y,int(rng.integers(1,w-x+1)),int(rng.integers(1,h-y+1))
    check(w,h,edge,margin,changed)
    check(w,h,edge,margin,None)
"""

PEAKS = r"""
def reference(z,d,src,width,rounded):
    # Explicit enumeration with no linear indexing at image boundaries.
    out = {}
    height,cols = z.shape
    y, x = np.indices(z.shape)
    before, after = z, (z+d).astype("f4")
    if rounded:
        before,after=np.rint(before),np.rint(after)
    for dy,dx in [(0,1),(1,0),(1,1),(1,-1)]:
        for k in range(1,width+1):
            u,v = np.nonzero(((x+dx*(3*k-1))>=0)&((x+dx*(3*k-1))<cols)&((y+dy*(3*k-1))<height))
            if not len(u): continue
            rows,cols0 = u[:,None]+dy*np.arange(3*k),v[:,None]+dx*np.arange(3*k)
            ok = np.all(src[rows,cols0]!=0,axis=1)
            def samples(a):
                return a[rows,cols0].reshape(len(u),3,k).mean(axis=2,dtype="f8").T
            a,b,c = samples(before)
            l,m,r = samples(after)
            for sign in [-1,1]:
                old = np.minimum(sign*(b-a),sign*(b-c))
                new = np.minimum(sign*(m-l),sign*(m-r))
                growth = new-np.maximum(0,old)
                for i in np.flatnonzero(ok & (growth>2+1.e-8)):
                    out[(u[i]+k*dy,v[i]+k*dx,dy*cols+dx,k,sign)] = (old[i]>0,growth[i]-2.)
    return out

rng = np.random.default_rng(17)
for h,w in [(1,64),(42,1),(8,13),(33,17),(97,103)]:
    y,x=np.indices((h,w))
    z = (rng.integers(1,40,size=(h,w))*.25+90).astype("f4")
    d = (rng.integers(-24,25,size=(h,w))*.125).astype("f4")
    d[(x%5==1)|(y%8==6)] = 0
    src = np.where(rng.random((h,w))>.04,1,0)
    d[src==0] = 0
    for rounded in (False,True):
        expected = reference(z,d,src,12,rounded)
        actual = {}
        for pos,_,k,step,sign,excess,growth in st.peaks(z,d,src,12,rounded,(2.,2.)):
            for i,s,e,g in zip(pos,sign,excess,growth):
                if e<1.e-8: continue
                key = (*divmod(i,w),step,k,s)
                assert key not in actual
                actual[key] = (g,e)
        assert set(actual)==set(expected),(w,h,rounded,list(set(actual)^set(expected))[:2])
        for key,(g,e) in expected.items():
            assert actual[key][0]==g and abs(actual[key][1]-e)<1.e-6,(key,actual[key],g,e)
# A broad, nearly flat crest at and just either side of the strict limit.
# One side alone changes the prominence. Check both possible limiting
# sides, including when it switches sides after the change.
for k in (1,5,24,48):
    z=np.repeat(np.array([[102.,102.,91.],[91.,102.,102.],[91.,102.,100.]],"f4"),k,axis=1)
    src=np.ones_like(z,"u1")
    for level in (np.nextafter(np.float32(100),np.float32(99)),100.,np.nextafter(np.float32(100),np.float32(101))):
        d=np.zeros_like(z)
        d[0,:k]=d[1,-k:]=level-102.
        for rounded in (False,True):
            hits=[p.tolist() for p,_,width,step,_,_,_ in st.peaks(z,d,src,k,rounded,(2.,2.)) if width==k and step==1]
            assert hits==([[k,4*k]] if level<100 and not rounded else []),(level,rounded,hits)
    # The old limiting side now exceeds the other side. Reduction uses the
    # former, not whichever happens to be limiting after the adjustment.
    z[2,:k]=98.
    d=np.zeros_like(z)
    d[2,-k:]=-3.
    hits=[(p.tolist(),side.tolist(),e.tolist(),g.tolist())
          for p,side,width,step,_,e,g in st.peaks(z,d,src,k,False,(1.4,1.85),True) if width==k and step==1]
    assert hits==[([7*k],[k],[(2.-1.85)+1.],[True])],hits

# Distant short runs on an axis must not double-count a shared inspection.
active = np.zeros((385,333),"u1")
active[:,::47] = 1
for dy,dx in st.DIRECTIONS:
    seen = np.zeros(active.size,"i4")
    for ids,left,step in st.lines(active,dy,dx,48):
        assert len(ids)<=65536 and np.max(ids)<active.size and np.min(ids)>=0
        np.add.at(seen,ids,1)
        end = ids+(left-1)*step
        assert np.all(end//333==ids//333+(left-1)*dy)
        assert np.all(end%333==ids%333+(left-1)*dx)
    assert np.all(seen<=1) and np.all(seen[active.ravel()!=0]==1)
"""

PROTECTION = r"""
y,x = np.indices((48,96))
z = np.where(x<48,113.,131.).astype("f4")
src = np.where(x<48,1,2)
sensor = np.array([0,1,2])
guard = np.zeros_like(src)
light = np.ones_like(src)
for level in (0,2,3,4):
    illumination = np.where(src==1,1,level)
    d,q = st.apply(z,src,guard,sensor,illumination)
    assert not d.any() and not q.any()
for excluded,sensors in [(guard,[0,1,1]),(np.ones_like(src),sensor)]:
    d,q = st.apply(z,src,excluded,np.asarray(sensors),light)
    assert not d.any() and not q.any()
d,q = st.apply(z,src,guard,sensor,None)
assert d.any() and np.all((q[d!=0]&st.FLAGS["unverified"])!=0)
src[16:22,42:55] = 0
guard[31:38,46:50] = 1
d,q = st.apply(z,src,guard,sensor,light)
assert np.all(d[(guard!=0)|(src==0)]==0)
assert np.all(q[src==0]==0)
assert not (q & st.FLAGS["unverified"]).any()
assert d[0,47]>0 and d[0,48]<0
assert np.max(abs(d))<=3.20001 and not d[:,:34].any() and not d[:,62:].any()
assert not np.any(q & (st.FLAGS["new_peak"]|st.FLAGS["increased"]))
"""

PEAK_GUARD = r"""
sensor=np.array([0,1,2,2])
engine=st.engine(dict(protect_peaks=True))
assert engine.HALO==EXPECTED_HALO and engine.PARAMETERS["halo_px"]==engine.HALO
assert st.engine({}).PARAMETERS==st.PARAMETERS and st.engine({}).FLAGS==st.FLAGS
for h,w,seed in ((20,48,1),(40,32,0)):
    y,x=np.indices((h,w))
    src=1+(x>=w//3)+(x>=2*w//3)
    z=(90.+np.where(src==1,3,12)+np.random.default_rng(seed).normal(size=(h,w))*2.2).astype("f4")
    guard=np.zeros_like(x)
    light=np.ones_like(x)
    old,qa=st.apply(z,src,guard,sensor,light)
    assert (qa&st.FLAGS["existing_peak"]).any()
    new,checked=st.apply(z,src,guard,sensor,light,protect_peaks=True)
    limited=(checked&st.PEAK_LIMITED)!=0
    assert limited.any() and not (checked&st.AUDIT_FLAGS).any()
    assert np.all(np.abs(new[limited])<1) and np.all(np.abs(new)<=np.abs(old))
    assert np.all(np.abs(np.rint((z+new)[limited])-np.rint(z[limited]))<=1)
    assert not list(st.peaks(z,new,src,48,True,(2.,2.)))
    assert not list(st.peaks(z,new,src,48,False,(2.,2.)))
    assert np.array_equal(old,st.apply(z,src,guard,sensor,light,protect_peaks=False)[0])

# No influence through a diagonal gap, missing illumination or one camera.
for h,w in ((1,1),(1,2),(2,1),(2,2),(1,80),(14,1)):
    y,x=np.indices((h,w))
    src=1+(x+y)%2
    z=(110.+4*src).astype("f4")
    for cameras,light in ((sensor,np.zeros_like(x)),(np.array([0,1,1]),np.ones_like(x))):
        d,q=st.apply(z,src,np.zeros_like(src),cameras,light,protect_peaks=True)
        assert not d.any() and not q.any()

# A narrow strip crosses multiple core boundaries. Holes decouple the two
# distant seams, so one core can be copied from the parent unchanged.
shape=(20,1656)
valid=np.zeros(shape,bool)
label=np.zeros(shape,"u4")
values=np.zeros(shape,"f4")
illumination=np.zeros_like(label)
guard=np.zeros_like(label)
for offset in (0,800,1608):
    y,x=np.indices((20,48))
    src=1+(x>=16)+(x>=32)
    values[:,offset:offset+48]=90.+np.where(src==1,3,12)+np.random.default_rng(1).normal(size=src.shape)*2.2
    label[:,offset:offset+48]=src
    valid[:,offset:offset+48]=True
    illumination[:,offset:offset+48]=1
old,q=st.apply(values,label,guard,sensor,illumination,protect_peaks=True)
guard[1:8,15:18]=1
whole=st.apply(values,label,guard,sensor,illumination,protect_peaks=True)
assert not np.array_equal(old,whole[0])
grid=dict(width=shape[1],height=shape[0])
tile=(old.copy(),q.copy())
affected=(0,0,18+engine.HALO,20)
copied=changed=0
for win,outer,core in dp.profile_tiles(grid,812,engine.HALO,affected):
    if not overlaps(win,affected):
        copied+=1
        continue
    changed+=1
    l,t,w,h=outer
    get=lambda a:a[t:t+h,l:l+w]
    sample=st.apply(get(values),get(label),get(guard),sensor,get(illumination),protect_peaks=True)
    for layer,out in enumerate(tile):
        a,b,c,d=win
        out[b:b+d,a:a+c]=sample[layer][core]
assert copied and changed
for i in (0,1):
    np.testing.assert_array_equal(whole[i],tile[i])
    assert not tile[i][~valid].any()
"""

ROUND_TRIP = r"""
from types import SimpleNamespace
from osgeo import gdal, osr
import dom_transition as dt
import dom_render
from pathlib import Path
sys.path.insert(0,str(Path(sys.argv[1]).parent))
from planetary_workbench import node_validate
gdal.UseExceptions()
srs=osr.SpatialReference()
srs.SetGeogCS("Moon","Moon","Moon",1737400.,0.)
srs.SetPS(-90.,0.,1.,0.,0.)
grid=dict(width=48,height=20,wkt=srs.ExportToWkt(),extent=[0,0,48,20],resolution_m=1.)
req=dict(run_id="test",grid=grid,options=dict(parent_id="parent",transition=True,
         sun_guided=True,seam_tone=True,protect_peaks=True))
y,x=np.indices((20,48))
src=1+(x>=16)+(x>=32)
z=(90.+np.where(src==1,3,12)+np.random.default_rng(1).normal(size=src.shape)*2.2).astype("f4")
inputs=[SimpleNamespace(meta=dict(sensor=sensor),illumination=True,stretch=lambda z:z/255.,
        read=lambda win:(z,np.ones_like(src,bool),np.zeros_like(src),None),
        light=lambda win:np.ones_like(src,"u1")) for sensor in ("nac","shadowcam","shadowcam")]
files=[]
for stem,role,data in (("before-transition","unadjusted",z),("before-blend","baseline",z),
        ("source","source",src),("risk","risk",np.zeros_like(src)),
        ("selected-illumination","illumination",np.ones_like(src))):
    name=stem+".tif"
    layer=tr.layer(name,grid,role,"test",gdal.GDT_Float32 if data is z else gdal.GDT_UInt32)
    tr.write(layer,0,0,data,np.ones_like(src,bool))
    files.append((name,role))
    layer=None
stats=dt.produce(req,inputs,files,dom_render.FLAGS,16)
counts=stats["profile_filter"]["counts"]
assert counts["peak_limited"] and not counts["existing_peak"]
layers={role:tr.aligned(name,grid) for name,role in files}
node_validate.check_transition(req,layers,dict(transition=stats),inputs)
assert np.array_equal(layers["unadjusted"].ReadAsArray(),z)
assert np.array_equal(layers["source"].ReadAsArray(),src)
assert np.array_equal(layers["product"].ReadAsArray(),z+layers["tone_shift"].ReadAsArray())
"""


@unittest.skipUnless(PREFIX, "需要可用的 GDAL 科研环境")
class SeamToneTest(unittest.TestCase):
    def verify(self, code):
        with tempfile.TemporaryDirectory() as root:
            run_gdal(Path(root), PREFIX, IMPORTS + code, SCIENCE)

    def test_matching_windows_merge_without_crossing_rework_boundaries(self):
        self.verify(TILES)

    def test_all_four_directions_against_exhaustive_profiles(self):
        self.verify(PEAKS)

    def test_unlit_unknown_nodata_and_single_instrument(self):
        self.verify(PROTECTION)

    def test_protected_existing_peaks_and_reused_tiles(self):
        opts=dict(blend="adaptive",transition=True,seam_tone=True,protect_peaks=True)
        self.assertEqual(dom_fusion.display_halo(opts),dom_fusion.TRANSITION_HALO+dom_fusion.PROTECTED_HALO)
        self.verify(f"EXPECTED_HALO={dom_fusion.PROTECTED_HALO}\n"+PEAK_GUARD)

    def test_protection_geotiffs_and_independent_node_replay(self):
        self.verify(ROUND_TRIP)
