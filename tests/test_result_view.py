import json
import math
import os
from pathlib import Path
import tempfile
import unittest

from planetary_workbench.domain import ValidationError
from planetary_workbench.production_grid import polar_projection,projection
from planetary_workbench.result_view import compatible
from test_production_rasters import prepare,run_gdal,AVAILABLE,PREFIX,wait_for

SCIENCE=Path(__file__).resolve().parents[1]/"planetary_workbench"


class ComparisonTest(unittest.TestCase):
    def test_prohibit_pronouncing_different_sensors_or_display_comparable(self):
        def a(t="image",u="radiance",s="nac"):
            return dict(layer=dict(type=t,unit=u,sensor=s,kind="ortho",role="product"))
        for peer in (a(u="iof"),a(s=None),a(s="shadowcam"),a(t="metric")):
            self.assertFalse(compatible(a(),peer))
        self.assertFalse(compatible(a(t="visual"),a(t="visual")))
        self.assertTrue(compatible(a(),a()))


FIXTURE=r"""
import json,sys
from pathlib import Path
import numpy as np
import math
from osgeo import gdal

gdal.UseExceptions()
doc=json.loads(sys.argv[1])
sys.path.insert(0,doc["science"])
import result_raster as rr
import terrain_raster as tr
def grid(name,extent):
    n,p,w=doc[name]
    x0,y0,x1,y1=extent
    a=[[x0,y0],[x0,y1],[x1,y1],[x1,y0],[x0,y0]]
    return dict(name=n,proj=p,wkt=w,resolution_m=1.,extent=extent,radius_m=1737400,
                width=x1-x0,height=y1-y0,mask=dict(type="MultiPolygon",coordinates=[[a]]))

def entry(g,name,z,ok):
    filename=name+".tif"
    ds=tr.layer(filename,g,"dem","fixture",unit="m")
    tr.write(ds,0,0,z,ok)
    ds=None
    st=Path(filename).stat()
    return dict(path=filename,attrs=[st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns],grid=g,band=1,
                layer=dict(sha256=name,bands=1,type="elevation",id=name,role="product",unit="m",title="DEM"))

"""
NATIVE=FIXTURE+r"""
for pole in ("north","south"):
    g=grid(pole,[11000,18000,11013,18013])
    row,col=np.indices((13,13))
    lon,lat=rr.geographic(g,*rr.coordinates(g,col,row))
    # A height gradient exactly towards true north, independent of grid north.
    z=1737400*np.deg2rad(lat-lat[6,6])
    data=entry(g,pole,z,np.ones_like(z,bool))
    result=rr.probe(dict(entry=data,point=rr.coordinates(g,6,6)))
    assert abs(result["slope"]-45)<.001, result
    assert abs(result["aspect"]-180)<.001, result
    assert result["row"]==result["column"]==6 and result["inside"]
    assert result["values"][0]["value"]==0
    assert not rr.relief(data,(0,3,1,1),"slope")[1][0,0]
    flat=entry(g,pole+"-flat",np.ones_like(z),np.ones_like(z,bool))
    assert not rr.relief(flat,(6,6,1,1),"aspect")[1][0,0]
    assert rr.relief(flat,(6,6,1,1),"slope")[0][0,0]==0

g=grid("equator",[-350,-4,350,4])
z=np.ones((8,700),"f4")
ok=np.ones_like(z,bool)
ok[:,348:352]=False
a=entry(g,"left",z*4,ok)
q=ok.copy()
q[:,345:347]=False
q[:,351]=True
b=entry(g,"right",z*7,q)
p=rr.profile(dict(entry=a,points=[[-math.radians(.01)*rr.R,0],[math.radians(.01)*rr.R,0]],limit=2000))
assert abs(p["length_m"]-math.radians(.02)*rr.R)<1e-6,p["length_m"]
assert p["lon"][0]>179.9 and p["lon"][-1]<-179.9
assert p["supported_m"]<p["length_m"] and None in p["values"]
stats=rr.compare(dict(entry=a,peer=b,numeric=True))
assert stats["gained"]==8 and stats["lost"]==16 and stats["neither"]==24
assert stats["bias"]==stats["rmse"]==3.
assert stats["area"]==5600
# Two different local label numberings, one boundary at a tile edge.
gx=np.broadcast_to(np.arange(700),(8,700))
sa=entry(g,"a-source",np.where(gx<256,1,np.where(gx<512,2,3)),ok)
sb=entry(g,"b-source",np.where(gx<512,4,np.where(gx<520,1,2)),q)
ia=entry(g,"a-display",np.where(gx<256,15,np.where(gx<512,5,30)),ok)
ib=entry(g,"b-display",np.where(gx<512,15,np.where(gx<520,1,12)),q)
request=dict(entry=ia,peer=ib,numeric=False,seams=[sa,sb],mode="seams")
paired=rr.compare(request)
assert not paired["numeric"] and paired["common"]==stats["common"]
edges=paired["seams"]
assert edges["retained"]["n"]==edges["added"]["n"]==edges["removed"]["n"]==8
assert edges["union"]["n"]==24 and edges["interior"]["a"]["mean"]==0
assert edges["union"]["a"]["peak"]==25 and edges["union"]["b"]["peak"]==14
assert edges["added"]["a"]["mean"]==0 and edges["added"]["b"]["peak"]==11
assert edges["removed"]["a"]["col"]==256 and edges["removed"]["a"]["neighbor"]=="left"
assert edges["retained"]["b"]["col"]==512 and edges["retained"]["b"]["row"]==0
assert paired==rr.result_seams.compare(request,rr.read,rr.area_for,73)
style,used=rr.get_grid(request,(512,0,188,8))
assert np.all(style[:,0]==3) and np.all(style[:,8]==4) and used.sum()==16
assert rr.get_grid(request,(256,0,256,8))[1].sum()==8
assert rr.tile(dict(request,tile=[0,0],scale=4,palette="codes",range=[0,4])).startswith(b"\x89PNG")
assert paired["switches"]["counts"]["unknown"]==paired["common"]
# A label is local to each run. A/1 and B/4 identify the same product.
sa["identities"]={"1":["nac","A"],"2":["shadowcam","B"],"3":["nac","C"]}
sb["identities"]={"4":["nac","A"],"1":["shadowcam","D"],"2":["nac","E"]}
report=rr.compare(request)
assert report==rr.result_seams.compare(request,rr.read,rr.area_for,73)
sw=report["switches"]
assert sw["counts"]==dict(same=256*8,within=180*8,to_nac=250*8,to_shadowcam=8*8,unknown=0),sw
assert sw["pairs"]==[
 dict(a=["shadowcam","B"],b=["nac","A"],id_a=2,id_b=4,kind="to_nac",count=250*8,row=0,col=256),
 dict(a=["nac","C"],b=["nac","E"],id_a=3,id_b=2,kind="within",count=180*8,row=0,col=520),
 dict(a=["nac","C"],b=["shadowcam","D"],id_a=3,id_b=1,kind="to_shadowcam",count=64,row=0,col=512)]
changes=dict(request,mode="switches")
style,used=rr.get_grid(changes,(0,0,700,8))
assert np.array_equal(used,(gx>=256)&q&ok)
assert list(style[0,[0,256,345,351,512,522]])==[0,4,0,0,3,1]
assert rr.tile(dict(changes,tile=[0,0],scale=4,palette="codes",range=[0,4])).startswith(b"\x89PNG")
# A hole intersected by a seam is not evidence of a change.
g["mask"]["coordinates"][0].append([[160,3],[165,3],[165,-2],[160,-2],[160,3]])
assert rr.compare(request)["seams"]["retained"]["n"]==3
flags=np.zeros((512,512),"u4")
flags[0,0]=2
flags[1,1]=4
assert rr._reduce(flags,2,np.bitwise_or)[0,0]==6
# Filtering is applied to original cells before overview pooling. Values
# outside the footprint or in an interior hole never appear in navigation.
flags=np.zeros_like(gx,"f4")
flags[0,0]=1
flags[1,4]=3
flags[2,4]=2
flags[3,4]=2
flags[7,699]=2
observed=np.ones_like(flags,bool)
observed[2,4]=False
flag_grid=dict(g,mask={"type":"MultiPolygon","coordinates":[[g["mask"]["coordinates"][0][0],
    [[-347.,0.],[-344.,0.],[-344.,1.],[-347.,1.],[-347.,0.]]]]})
marked=entry(flag_grid,"flag",flags,observed)
marked["layer"].update(type="flags",role="tone_review")
args=dict(entry=marked,mode="values",flag_mask=2,cursor=0,reverse=False)
assert rr.flag_seek(args,budget=700)==dict(cursor=700)
first=rr.flag_seek(dict(args,cursor=700))
assert first==dict(row=1,column=4,value=3,cursor=None),first
assert rr.flag_seek(dict(args,cursor=705))==dict(row=7,column=699,value=2,cursor=None)
assert rr.flag_seek(dict(args,reverse=True,cursor=7*700+698))==first
assert rr.flag_seek(dict(args,reverse=True,cursor=703))==dict(cursor=None)
assert rr.flag_seek(dict(args,flag_mask=0))["value"]==1
assert rr.flag_seek(dict(args,flag_mask=4))==dict(cursor=None)
data=rr.tile(dict(args,tile=[0,0],scale=4,flag_overlay=True,palette="risk",range=[0,1]))
gdal.FileFromMemBuffer("/vsimem/flag.png",data)
rgba=gdal.Open("/vsimem/flag.png").ReadAsArray()
assert rgba[3,0,0]==0 and rgba[3,0,1]==255 and rgba[3,1,174]==255
assert np.count_nonzero(rgba[3])==2
gdal.Unlink("/vsimem/flag.png")
print("done")
"""


@unittest.skipUnless(PREFIX and AVAILABLE,"需要 GDAL 科研环境与区域依赖")
class RasterViewerTest(unittest.TestCase):
    def test_geometry_uncertainty_and_validity(self):
        doc=dict(science=str(SCIENCE),north=polar_projection("north")[:3],south=polar_projection("south")[:3],
                 equator=projection(dict(west=179.98,east=-179.98,south=-.1,north=.1))[:3])
        with tempfile.TemporaryDirectory() as wd:
            self.assertIn("done",run_gdal(Path(wd),PREFIX,NATIVE,json.dumps(doc)))

    def test_registered_queries_no_traversal_stale_or_hidden_points(self):
        with tempfile.TemporaryDirectory() as wd:
            root=Path(wd)
            service,tid,ids=prepare(root,PREFIX)
            reader=service.results
            self.addCleanup(reader.close)
            o={"mode":"mosaic","image_ids":ids,"resolution_m":30,"confirm_ortho":True,"blend":"first"}
            plan=service.production.plan(tid,o)
            run=service.production.start(tid,dict(options=o,hash=plan["hash"]))
            s=wait_for(service.production,tid,run["id"],timeout=25)
            self.assertEqual(s["status"],"succeeded")
            def call(action,**payload):
                return reader.request(tid,s["id"],action,payload)
            view=call("layers")
            grid=view["grids"]["output"]
            fn=view["layers"][0]
            fields=dict(version=view["version"],layer=fn["id"])
            self.assertEqual(fn["role"],"product")
            for bad in ({"path":"file.tif"},{"layer":"../product"},{"version":"old"},{"band":0}):
                with self.assertRaises(ValidationError):
                    call("inspect",**(fields|bad))
            spec=call("inspect",**fields)
            self.assertIn("palette",spec)
            tile=dict(**fields,tile=[0,0],scale=1,palette="grey",range=[-6,20])
            with self.assertRaises(ValidationError):
                call("tile",**tile,flag_mask=1)
            with self.assertRaises(ValidationError):
                call("flag_seek",**fields,flag_mask=1,reverse=False)
            png=call("tile",**tile)
            self.assertTrue(png.startswith(bytes.fromhex("89504e470d0a1a0a")))
            p=call("probe",**fields,point=[0.,0.])
            self.assertFalse(p["inside"])
            self.assertIsNone(p["values"][0]["value"])
            self.assertEqual(p["column"],grid["width"]//2)
            peer=dict(run=s["id"],**fields)
            result=call("compare",**fields,peer=peer)
            self.assertEqual(result["area"],s["completed"][0]["result"]["raster"]["area_pixels"])
            self.assertEqual(result["area"],result["common"])
            self.assertFalse(result["numeric"])
            with self.assertRaises(ValidationError):
                call("tile",**tile,peer=peer,mode="difference")
            with self.assertRaises(ValidationError):
                call("tile",**dict(tile,scale=3))
            with self.assertRaises(ValidationError):
                call("tile",**dict(tile,range=[0.,math.nan]))
            data=call("issues",**fields)
            self.assertEqual(data["summary"]["missing"],0)
            self.assertEqual(data["summary"]["pixels"],result["area"])
            self.assertFalse(data["items"])
            token=data["token"]
            overlay=call("tile",**tile,mode="issues",token=token)
            self.assertTrue(overlay.startswith(b"\x89PNG"))
            hole=call("issue_page",**fields,token=token,point=[0.,0.])
            self.assertFalse(hole["inside"])
            self.assertEqual(hole["hit_bits"],0)
            with self.assertRaises(ValidationError):
                call("issue_page",**fields,token="bad")
            with self.assertRaises(ValidationError):
                call("issues",**fields,bounds=[0,0,-2,-2])
            # Already-cached tiles must still reject a changed underlying file.
            file=Path(s["directory"])/fn["step"]/fn["name"]
            file.touch()
            with self.assertRaises(ValidationError):
                call("tile",**tile)
            with self.assertRaises(ValidationError):
                call("issue_page",**fields,token=token)
            self.assertFalse(call("layers")["layers"])
            reader.close()

