"""Tiny local checks of the published, rounded table, including compensating errors."""
import json
import os
from pathlib import Path
import tempfile
import unittest

from planetary_workbench.production_grid import polar_projection
from test_production_rasters import run_gdal

PREFIX=os.environ.get("PLANETARY_TEST_GDAL_PREFIX")
SCRIPT=r"""
from pathlib import Path
import json,sys
import numpy as np
from osgeo import gdal
gdal.UseExceptions()
req=json.loads(sys.argv[1])
sys.path.insert(0,req["source"])
import production_raster as geo
import terrain_raster as tr
import terrain_merge as tm
import terrain_points as tp

grid=req["grid"]
tr.TILE=2
tp.CHUNK=3
h,w=grid["height"],grid["width"]
yy,xx=np.indices((h,w))
area=np.ones((h,w),bool)
area[0,2]=False
inside=area.copy()
inside[1,4]=False  # A conflict, no votes or stereo height.
def save(name,data,mask,integer=False):
    ds=tr.layer(name,grid,"test","test",gdal.GDT_UInt32 if integer else gdal.GDT_Float32)
    tr.write(ds,0,0,data,mask)
    ds.FlushCache()
    return name

def write(path,table):
    np.savetxt(path,table,delimiter=",",fmt="%.17g",header=tp._JOINT_HEADER+tp.HEADER,comments="")

def clean():
    assert not list(Path(".").glob("audit-points-*"))

groups=[dict(number=i+1,id=str(i+1)) for i in range(2)]
fits=[dict(correction_m=v) for v in (0.125,-0.375)]
weights=tm.weight_map(groups,grid,"run")
votes=[]
stereo=np.zeros_like(xx,dtype=float)
support=np.zeros_like(xx)
for i,g in enumerate(groups):
    z=(xx+yy*7)*1.125+3*i-4
    share=np.where(inside,.5,0.)
    share[2,4]=i
    weights.GetRasterBand(i+1).WriteArray(np.where(area,share,geo.NODATA))
    votes.append(dict(weight=float(share.sum())))
    stereo+=share*(z+fits[i]["correction_m"])
    support+=2*(share>0)
    table=str(i)+".csv"
    entries=[]
    for row,col in zip(*np.nonzero(area)):
        for step in (0,1):
            entries.append([(col+.25+.5*step)*10,30-(row+.5)*10,z[row,col]+step-.5,.2,np.nan,
                            col*2+step,row,step,16.,.8,.9,0,col,row])
    np.savetxt(table,entries,fmt=tp.FORMAT,header=tp.HEADER,comments="")
    g["files"]=dict(screened_points=table,accepted=save(str(i)+"-count.tif",np.full_like(xx,2),area,True),
                    product=save(str(i)+"-pair.tif",z,area))
weights=None
save("stereo-DEM.tif",stereo,inside)
save("support-points.tif",support,area,True)
total=int(support.sum())
cloud=tp.export(groups,fits,grid,votes,total)
assert cloud["points"]==total
clean()
table=np.loadtxt(tp.JOINT,delimiter=",",skiprows=1)
weights=gdal.Open("pair-weights.tif")
def reject(values,reason):
    write(tp.JOINT,values)
    try:
        tp._verify_table(groups,fits,grid,weights,total)
    except ValueError as exc:
        assert reason in str(exc),exc
    else:
        raise AssertionError("未拒绝 "+reason)
    clean()

def record(band,x):
    return np.flatnonzero((table[:,0]==band)&(table[:,1]==x)&(table[:,2]==0))[0]

a,b=record(1,0),record(1,1)
c,d=record(2,0),record(2,1)
# Both bands still have their global vote and count. The cell totals are
# also unchanged. Only checking each individual pair catches these changes.
bad=table.copy()
bad[b,1],bad[c,1]=0,1
bad[b,4],bad[c,4]=2.5,12.5
bad[b,3],bad[a,3],bad[a+1,3]=.1,.2,.2
bad[c,3],bad[d,3],bad[d+1,3]=.1,.2,.2
bad[b+1,3],bad[c+1,3]=.5,.5
reject(bad,"逐格点数")
bad=table.copy()
bad[[a,b,c,d],3]+=[.02,-.02,-.02,.02]
reject(bad,"逐格贡献权重")
bad=table.copy()
bad[[a,a+1],3]+=[.01,-.01]
reject(bad,"单点权重")
bad=table.copy()
bad[[a,c],6]+=[.5,-.5]
reject(bad,"逐格复算高程")
bad=table.copy()
bad[a,4]+=10
reject(bad,"坐标")
bad=table.copy()
bad[-1,1]=w
reject(bad,"格号")
reject(table[:-1],"行数")
stereo[2,4]+=.2
save("stereo-DEM.tif",stereo,inside)
reject(table,"纯立体 DEM")
stereo[2,4]-=.2
save("stereo-DEM.tif",stereo,inside)
support[0,0]-=1
support[0,1]+=1
save("support-points.tif",support,area,True)
reject(table,"纯立体支撑")
# No accepted votes across both pairs. The deliverable is header-only.
weights=None
weights=tm.weight_map(groups,grid,"empty")
for i in (1,2):
    weights.GetRasterBand(i).WriteArray(np.where(area,0.,geo.NODATA))
weights=None
save("support-points.tif",np.zeros_like(support),area,True)
save("stereo-DEM.tif",stereo,np.zeros_like(area))
Path(tp.JOINT).unlink()
cloud=tp.export(groups,fits,grid,[dict(weight=0.) for _ in groups],0)
assert cloud["points"]==cloud["contributing_pairs"]==0
assert len(Path(tp.JOINT).read_text().splitlines())==1
clean()
print("verified")
"""


@unittest.skipUnless(PREFIX,"需要 GDAL 环境")
class JointTable(unittest.TestCase):
    def test_sparse_tiles_are_verified_from_disk_per_pair_and_per_cell(self):
        _,_,wkt,_=polar_projection("south")
        grid=dict(width=5,height=3,extent=[0,0,50,30],resolution_m=10,wkt=wkt)
        source=str(Path(__file__).resolve().parents[1]/"planetary_workbench")
        with tempfile.TemporaryDirectory() as root:
            result=run_gdal(Path(root),PREFIX,SCRIPT,json.dumps(dict(grid=grid,source=source)))
        self.assertEqual(result.strip(),"verified")
