"""Known interpolation footprints, centre vs neighbours, and local line timing."""
import json
from pathlib import Path
import tempfile
import unittest

from planetary_workbench import production_derived as derived, final_ortho
from planetary_workbench.domain import ValidationError
from planetary_workbench.production_grid import polar_projection
from test_production_rasters import run_gdal, PREFIX


class Planning(unittest.TestCase):
    def test_reference_has_separate_local_check_distances_and_buffer(self):
        from planetary_workbench.production_grid import interpolation_grid
        from planetary_workbench.production_plan import options,processing_steps,estimate
        raw=dict(mode="ortho",image_ids=["a"],resolution_m=2)
        image=dict(id="a",level="calibrated",attached_camera=True,product_id="M",size=4)
        scene=dict(extent=[0,0,200,200],resolution_m=2,width=100,height=100)
        normal=options(raw)
        self.assertNotIn("sun_m",normal)
        self.assertNotIn("reference_padding",scene)
        self.assertEqual(interpolation_grid(scene)["width"],108)
        for variant in (dict(sun_m=1),dict(sun_m=True),dict(sun_m=1025),
                        dict(trace_m=-.5),dict(trace_m=float("nan")),dict(trace_m="120"),
                        dict(trace_m=100,mode="geometry")):
            with self.subTest(variant=variant),self.assertRaises(ValidationError):
                options(raw|variant)
        for rays in ({"trace_m":100},{"sun_m":100},{"sun_m":30,"trace_m":100}):
            opts=options(raw|rays)
            self.assertEqual(opts,options(opts))
            grid=scene.copy()
            warnings=[]
            final_ortho.reference_grid(grid,opts,warnings)
            terrain=interpolation_grid(grid)
            self.assertEqual(grid["reference_padding"],67)
            self.assertEqual(terrain["extent"],[-134,-134,334,334])
            self.assertEqual(grid["extent"],scene["extent"])
            self.assertGreater(len(warnings),1)
            self.assertGreater(estimate([image],opts,dict(output=grid)),estimate([image],normal,dict(output=scene)))
            steps=processing_steps(opts,[image])
            self.assertEqual([s["kind"] for s in steps],["reference","camera","ortho"])
            self.assertEqual("campt" in steps[-1]["tools"],"sun_m" in rays)
            self.assertEqual(steps[-1]["dependencies"],[steps[1]["id"],steps[0]["id"]])
        with self.assertRaisesRegex(ValidationError,"分块"):
            final_ortho.reference_grid(dict(scene,width=32700),opts,[])

    def test_frozen_dem_and_camera_are_required(self):
        raw=dict(mode="final_ortho",parent_id="e"*32,image_ids=["a","b"],resolution_m=2,
                 trace_m=500,surface="product")
        self.assertEqual(derived.options(raw),raw)
        for change in [dict(surface=""),dict(surface="weights"),dict(trace_m=-1),dict(trace_m=True),
                       dict(tile_size=2),dict(image_ids=["a","a"]),dict(resolution_m=.01),
                       dict(bundle=True),dict(camera_solution={}),dict(dem="/external")]:
            with self.subTest(change=change), self.assertRaises(ValidationError):
                derived.options(raw|change)
        images=[dict(id=i,level="calibrated",attached_camera=True,product_id=i) for i in raw["image_ids"]]
        steps=derived.steps(dict(options=raw,images=images))
        self.assertEqual([s["kind"] for s in steps],["camera","camera","ortho","ortho"])
        self.assertEqual([s["dependencies"] for s in steps[-2:]],[[s["id"]] for s in steps[:2]])
        self.assertEqual(len({s["id"] for s in steps}),4)


TEST = r"""
import json,sys
import numpy as np
from osgeo import gdal
gdal.UseExceptions()
req=json.loads(sys.argv[1])
sys.path.insert(0,req["code"])
import ortho_support as s
from terrain_worker import trace,Frame
grid=req["grid"]
def layer(a,name,kind=gdal.GDT_Float32):
    r=s.geo.make_tiff(name+".tif",grid,kind)
    r.GetRasterBand(1).WriteArray(a)
    r.FlushCache()
    return r
z=np.ones((22,22))*10
a=z>0
for w in (1,2,4,6,8):
    b=a.copy()
    b[11-w:11+w,11-w:11+w]=False
    assert s.infer(a,b)==w
    assert s.infer(b,a) is None
    b[2,2]=False
    assert s.infer(a,b) is None
values=z.copy()
values[8,8]=s.geo.NODATA
surface=layer(values,"dem")
codes=np.zeros((22,22))
codes[6,6]=1
codes[7,7]=2
fill=layer(codes,"filled",gdal.GDT_UInt32)
a,_=s.evidence(grid,grid,(0,0,22,22),4,surface,fill)
assert a[8,8]&1 and not a[8,8]&2
assert a[6,6]&2 and a[6,6]&8 and a[6,6]&16
assert a[1,1]==0 and a[20,20]==2
unknown,_=s.evidence(grid,grid,(0,0,22,22),None,surface,fill)
assert (unknown&64).all()
assert unknown[6,6]==64+8
assert not np.any(unknown&2)
# Same slope observed from the east and from the west, with one high ridge.
dem=np.zeros_like(values)
dem[:,13:15]=80.
inside=np.zeros_like(dem,bool)
inside[9,9]=inside[11,9]=True
u=Frame(grid["proj"]).unit(np.array([-15.,-15.]),np.array([15.,-5.]))
p=u*1737400
east=np.array([0,1.,0])
centres=p+u*1000+np.array([3000.,-3000.])[:,None]*east
v=trace(grid,dem,inside,0,{"observers":centres},60.)
assert v[9,9]==2 and v[11,9]==1,v[inside]
dem[:,6:8]=np.nan
v=trace(grid,dem,inside,0,{"observers":centres},60.)
assert v[11,9]==3
print("ok")
"""


@unittest.skipUnless(PREFIX,"需要 GDAL 科研环境")
class Support(unittest.TestCase):
    def test_local_camera_variation_and_measured_kernel(self):
        name,proj,wkt,_=polar_projection("south")
        g=dict(width=22,height=22,resolution_m=10,extent=[-110,-110,110,110],name=name,proj=proj,wkt=wkt)
        request=dict(grid=g,code=str(Path(final_ortho.__file__).parent))
        with tempfile.TemporaryDirectory() as root:
            self.assertEqual(run_gdal(Path(root),PREFIX,TEST,json.dumps(request)).strip(),"ok")

