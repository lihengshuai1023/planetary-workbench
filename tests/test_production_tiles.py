"""分块格网、接缝、暂停后核对及仅重算失效的块。"""
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from planetary_workbench import production_grid as grids, production_tiles as split
from planetary_workbench.domain import ValidationError, validate_region
from planetary_workbench.production_plan import processing_steps, options
from test_production_rasters import PREFIX, run_gdal

def make(edge=128):
    return grids.make_grid(validate_region({"kind":"polar_rectangle","pole":"south",
                            "extent":[-137,-73,143,169]}),1,tile_size=edge)


class TileTests(unittest.TestCase):
    def test_exact_core_windows_and_halo(self):
        grid=make()
        self.assertEqual(grid["tiling"]["count"],6)
        windows=list(grids.tiles(grid))
        self.assertEqual(windows[-1]["window"],[256,128,24,114])
        self.assertEqual(windows[1]["extent"][0],-13)
        self.assertEqual(sum(t["window"][2]*t["window"][3] for t in windows),280*242)
        with self.assertRaisesRegex(ValidationError,"512"):
            grids.layout({"width":5000,"height":5000},128)
        with self.assertRaises(ValidationError):
            grids.layout({"width":80000,"height":80000},8192)
        with self.assertRaises(grids.GridLimitError) as exc:
            grids.make_grid(validate_region(dict(kind="polar_rectangle",pole="south",
                            extent=[-40062,-27004,40062,27004])),2,kind="image")
        self.assertEqual(exc.exception.issue["tiling"]["count"],20)
        self.assertGreater(exc.exception.issue["suggestion"]["resolution_m"],2)

    def test_large_plan_unique_dependencies_and_bound(self):
        ids=[str(i) for i in range(240)]
        opts=options(dict(mode="dom",image_ids=ids,resolution_m=3,blend="mean",batch_size=11))
        images=[dict(level="edr",sensor="nac",product_id=i,attached_camera=False) for i in ids]
        steps=processing_steps(opts,images)
        completed=set()
        for step in steps:
            self.assertNotIn(step["id"],completed)
            self.assertTrue(set(step["dependencies"])<=completed)
            completed.add(step["id"])
        self.assertEqual(len(steps),722)
        self.assertEqual(steps[-1]["dependencies"][-1],"ortho-240")
        self.assertEqual(steps[-2]["batch"],22)
        for update in (dict(batch_size=13),dict(image_ids=ids+["241"]),dict(tile_size=100)):
            with self.assertRaises(ValidationError):
                options(dict(opts,**update))

    def test_resume_rechecks_bytes(self):
        grid=make()
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            created=[]
            previous=[]
            def start(folder,stop=False):
                folder.mkdir()
                ctx=SimpleNamespace(run=root,step=dict(id="ortho-01",kind="ortho",dependencies=[]),
                    work=folder,state=dict(hash="frozen",input_hashes={"a":"b"},completed=[]),
                    poll=lambda *a:None,command=lambda *a:None,save=lambda checkpoint:previous.append(checkpoint))
                def command(tile,stem):
                    if stop and stem=="tile-0004":
                        raise InterruptedError()
                    created.append(stem)
                    (folder/(stem+".tif")).write_bytes(b"tile")
                split.run(ctx,grid,{".tif":"projected.tif"},command)
            with self.assertRaises(InterruptedError):
                start(root/"work1",True)
            self.assertEqual(len(created),3)
            bad=next((root/"checkpoints").rglob("tile-0002.tif"))
            bad.write_bytes(b"oops")
            created.clear()
            start(root/"work2")
            self.assertEqual(created,["tile-0002","tile-0004","tile-0005","tile-0006"])
            self.assertEqual(previous[-1]["reused"],2)
            created.clear()
            start(root/"work3")
            self.assertFalse(created)
            self.assertEqual(previous[-1]["reused"],6)

    @unittest.skipUnless(PREFIX,"需要 GDAL")
    def test_stitch_rejects_wrong_projection_shift_or_missing_tile(self):
        grid=make()
        with tempfile.TemporaryDirectory() as tmp:
            args=json.dumps(dict(grid=grid,tiles=list(grids.tiles(grid)),module=str(Path(split.__file__).parent)))
            self.assertEqual(run_gdal(Path(tmp),PREFIX,STITCH,args).strip(),"OK")


STITCH="""
import numpy as np,sys,json
from osgeo import gdal
a=json.loads(sys.argv[1])
sys.path.insert(0,a["module"])
import production_raster as r
gdal.UseExceptions()
grid=a["grid"]
data=np.arange(grid["width"]*grid["height"],dtype="f4").reshape(grid["height"],grid["width"])
data[4:8,126:131]=r.NODATA
for i,tile in enumerate(a["tiles"]):
    name=f"{i}.tif"
    tile["names"]=[name]
    left,bottom,right,top=[int(v) for v in tile["extent"]]
    ds=r.make_tiff(name,dict(grid,width=right-left,height=top-bottom,extent=tile["extent"]))
    array=data[169-top:169-bottom,left+137:right+137].copy()
    x,y,w,h=tile["window"]
    # 污染重叠区，确认合成时从各块只取不重叠的核心。
    inside=np.zeros_like(array,bool)
    col=x-137-left
    row=y+top-169
    inside[row:row+h,col:col+w]=True
    array[~inside]=-77
    ds.GetRasterBand(1).WriteArray(array)
    ds=None
a["outputs"]=["combined.tif"]
r.stitch(a)
actual=gdal.Open("combined.tif").ReadAsArray()
assert np.array_equal(actual,data)
def reject(req,reason):
    try:r.stitch(req)
    except ValueError as exc:
        assert reason in str(exc),exc
    else:raise AssertionError(reason)
reject(dict(a,tiles=a["tiles"][:-1]),"不完整")
ds=gdal.Open("0.tif",gdal.GA_Update)
original=ds.GetGeoTransform()
ds.SetGeoTransform((original[0]+.2,*original[1:]))
ds=None
reject(a,"像元边界")
ds=gdal.Open("0.tif",gdal.GA_Update)
ds.SetGeoTransform(original)
ds.SetProjection(grid["wkt"].replace('latitude_of_origin",-90','latitude_of_origin",90'))
ds=None
reject(a,"投影不符")
print("OK")
"""

