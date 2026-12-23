"""No topological shortcuts over lunar terrain gaps, at any display scale."""
import json
from pathlib import Path
import tempfile
import unittest

from planetary_workbench.production_grid import polar_projection,projection
from test_production_rasters import run_gdal,AVAILABLE,PREFIX
from test_result_view import SCIENCE,FIXTURE


NATIVE=FIXTURE+r"""
import base64
import result_terrain as rt
from collections import Counter

def unpack(res):
    return (np.frombuffer(base64.b64decode(res["vertices"]),"<f4").reshape(res["vertices_n"],-1),
            np.frombuffer(base64.b64decode(res["indices"]),"<u4").reshape(-1,3))

for pole in ("north","south","equator"):
    g=grid(pole,[-212,-154,204,184])
    g["mask"]["coordinates"][0].append([[8,12],[8,-8],[21,-8],[21,12],[8,12]])
    h,w=g["height"],g["width"]
    y,x=np.indices((h,w))
    z=0.5*x-0.5*y+31
    valid=np.ones((h,w),bool)
    valid[49,37]=False
    valid[35:198,266:273]=False
    valid[60:65,44:224]=False
    valid[:,336]=False
    area=rr.area_for(g,(0,0,w,h))
    ok=valid&area
    e=entry(g,pole,z,valid)
    fill=entry(g,pole+"-f",(x>=88)*2,valid)
    req=dict(entry=e,window=[0,0,w,h],context={"fill":fill})
    res=rt.mesh(req)
    v,f=unpack(res)
    assert res["spacing"]>1 and v.shape[1]==10
    col,row=v[:,7].astype(int),v[:,8].astype(int)
    assert ok[row,col].all() and (v[:,6]==z[row,col]).all() and (v[:,9]==(col>=88)*2).all()
    xyz=v[:,:3]@np.array(res["basis"]).T+res["origin"]
    expect=(rr.R+v[:,6].astype(float))[:,None]*rr._vector(*rr.geographic(g,*rr.coordinates(g,col,row)))
    assert np.abs(xyz-expect).max()<.0001
    assert np.max(np.abs(np.linalg.norm(v[:,3:6],axis=1)-1))<1.e-5
    # Every rendered triangle has a fully supported bbox. The mesh covers
    # exactly all supported native quads, without any T junctions.
    cells=ok[:-1,:-1]&ok[1:,:-1]&ok[:-1,1:]&ok[1:,1:]
    a,b,c=v[f,7:9].transpose(1,0,2)
    twice=(b[:,0]-a[:,0])*(a[:,1]-c[:,1])-(b[:,1]-a[:,1])*(a[:,0]-c[:,0])
    assert (twice>0).all() and twice.sum()==2*cells.sum(),(twice.min(),twice.sum(),2*cells.sum())
    bad=np.pad(~ok,((1,0),(1,0))).cumsum(0).cumsum(1)
    l,r=col[f].min(1),col[f].max(1)+1
    t,d=row[f].min(1),row[f].max(1)+1
    assert not (bad[d,r]-bad[t,r]-bad[d,l]+bad[t,l]).any()
    edges=Counter(tuple(sorted((i,j))) for i,j in np.concatenate([f[:,[0,1]],f[:,[1,2]],f[:,[2,0]]]))
    assert max(edges.values())==2
    perimeter=sum(np.linalg.norm(v[p,7:9]-v[q,7:9]) for (p,q),n in edges.items() if n==1)
    assert perimeter==sum(np.count_nonzero(np.diff(np.pad(cells,1),axis=k)) for k in (0,1)),perimeter
    lines=rt.contours(dict(req,interval=10))
    assert lines["fill"] and {item[1] for item in lines["lines"]}=={False,True}
    for height,kind,line in lines["lines"]:
        p=np.array(line)
        assert np.allclose(.5*(p[:,0]-p[:,1])+31,height)
        assert np.abs(np.diff(p,axis=0)).max()<=1
        assert ok[p[:,1].astype(int),p[:,0].astype(int)].all()
    assert len(lines["lines"])<800
    partial=dict(req,window=[9,26,27,55])
    u,tri=unpack(rt.mesh(partial))
    assert u[:,7].min()==9 and u[:,8].min()==26
    assert len(tri)==26*54*2
    try:
        rt.mesh(dict(req,window=[336,26,2,8]))
    except ValueError:pass
    else:raise AssertionError("empty")
    try:rt.contours(dict(req,interval=.01))
    except ValueError:pass
    else:raise AssertionError("contour limit")

z=np.array([[5,-5],[-5,5]])
saddle=list(rt.contour_rows(z,np.ones_like(z,bool),10))
assert len(saddle)==4
for level,filled,vertices in saddle:
    assert level==0 and (.5,.5) in vertices
assert len(list(rt._segments(0,0,[1.,-2.,1.,-3.])))==2
# A single long transect with 1-cell gaps hidden both in the data and AOI.
g=grid("equator",[-2048,-3,2048,3])
g["mask"]["coordinates"][0].append([[1,-1],[1,2],[2,2],[2,-1],[1,-1]])
z=np.full((6,4096),1000.)
ok=np.ones_like(z,bool)
ok[:,375]=False
ok[:,98]=False
ok[:,4040]=False
z[:,781]=2000
a=entry(g,"long",z,ok)
p=rr.profile(dict(entry=a,points=[[-2047.,0.],[2047.,0.]],limit=256))
assert p["traced"]>4096 and len(p["x"])<=256 and p["decimated"]
assert p["values"].count(None)>=4 and sum(p["break_before"])>=4 and 2000 in p["values"]
assert p["supported_m"]<p["length_m"]-3.99 and p["slope_length_m"]>5900
s=rr._trace_length(np.array([0.,2.,4.,8.]),np.array([500.,500.,np.nan,300.]),np.arange(4),np.zeros(4),np.array([1,1,0,1],bool))
assert abs(s-2*(rr.R+500)/rr.R)<1e-8
print("done")
"""


@unittest.skipUnless(PREFIX and AVAILABLE,"需要 GDAL 科研环境与区域依赖")
class TerrainViewerTest(unittest.TestCase):
    def test_lunar_mesh_contours_and_profile(self):
        doc=dict(science=str(SCIENCE),north=polar_projection("north")[:3],south=polar_projection("south")[:3],
                 equator=projection(dict(west=179.98,east=-179.98,south=-.1,north=.1))[:3])
        with tempfile.TemporaryDirectory() as wd:
            self.assertIn("done",run_gdal(Path(wd),PREFIX,NATIVE,json.dumps(doc)))
