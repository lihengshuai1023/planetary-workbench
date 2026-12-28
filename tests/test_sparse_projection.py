"""Disconnected AOIs, holes and interpolation margins. Only synthetic data."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from planetary_workbench import production_grid as grids, production_tiles
from planetary_workbench.domain import ValidationError, validate_region
from test_production_rasters import AVAILABLE, PREFIX, run_gdal


def islands(width=640, height=128):
    g=grids.make_grid(validate_region(dict(kind="polar_rectangle",pole="north",extent=[0,0,width,height])),1)
    def square(x,y,w,h):
        return [[x,y],[x+w,y],[x+w,y+h],[x,y+h],[x,y]]
    g["mask"]["coordinates"]=[[square(0,height-128,128,128)],[square(width-128,0,128,128)]]
    g["tiling"]=grids.layout(g,128)
    return g


@unittest.skipUnless(AVAILABLE,"需要分区依赖")
class Sparse(unittest.TestCase):
    def test_only_intersections_charge_tile_limit(self):
        g=islands(128*25,128*25)
        self.assertEqual(g["tiling"]["active"],[0,624])
        self.assertEqual(g["tiling"]["skipped"],623)
        self.assertEqual([t["window"] for t in grids.tiles(g)],[[0,0,128,128],[3072,3072,128,128]])
        dense=dict(g,tiling={"edge":128})
        self.assertEqual(len(list(grids.tiles(dense))),625)
        g["width"]=grids.MAX_TILED_EDGE+1
        with self.assertRaisesRegex(ValidationError,"131072"):
            grids.layout(g,128)

    def test_padding_keeps_adjacent_terrain_and_hole_is_skipped(self):
        g=islands()
        self.assertEqual(g["tiling"]["active"],[0,4])
        padded=grids.interpolation_grid(g)
        self.assertEqual(padded["tiling"]["active"],[0,1,4,5,6,7,10,11])
        self.assertEqual(padded["tiling"]["support_px"],4)
        legacy=dict(g,tiling=dict(edge=128,cols=5,rows=1,count=5))
        self.assertEqual(grids.interpolation_grid(legacy)["tiling"],dict(edge=128,cols=6,rows=2,count=12))
        g=islands(384,384)
        g["mask"]["coordinates"]=[[[[0,0],[384,0],[384,384],[0,384],[0,0]],
                                 [[128,128],[128,256],[256,256],[256,128],[128,128]]]]
        self.assertEqual(grids.layout(g,128)["active"],[0,1,2,3,5,6,7,8])
        self.assertNotIn("active",grids.layout(g,128,support=1))

    def test_worker_does_not_accept_missing_required_core(self):
        g=islands()
        g["tiling"].update(active=[0],count=1,skipped=4)
        with self.assertRaisesRegex(ValidationError,"冻结范围"):
            production_tiles.run(SimpleNamespace(),g,{},None)
        g["tiling"].pop("active")
        with self.assertRaisesRegex(ValidationError,"冻结范围"):
            production_tiles.run(SimpleNamespace(),g,{},None)

    @unittest.skipUnless(PREFIX,"需要 GDAL")
    def test_scattered_cores_round_trip_nodata_and_missing_required_tile(self):
        grid=islands()
        request=dict(grid=grid,tiles=list(grids.tiles(grid)),module=str(Path(production_tiles.__file__).parent))
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(run_gdal(Path(folder),PREFIX,STITCH,json.dumps(request)).strip(),"OK")


STITCH="""
import numpy as np,sys,json
from osgeo import gdal
a=json.loads(sys.argv[1])
sys.path.insert(0,a["module"])
import production_raster as r
gdal.UseExceptions()
grid=a["grid"]
for i,tile in enumerate(a["tiles"],1):
    f=f"{i}.tif"
    tile["names"]=[f]
    l,b,e,t=map(int,tile["extent"])
    ds=r.make_tiff(f,dict(grid,width=e-l,height=t-b,extent=tile["extent"]))
    ds.GetRasterBand(1).Fill(-i)
    ds=None
a["outputs"]=["combined.tif"]
r.stitch(a)
ds=r.open_raster("combined.tif")
values,ok=r.pixels(ds,[0,0,640,128])
assert np.all(values[:,:128]==-1) and np.all(values[:,512:]==-2)
assert not ok[:,128:512].any() and ok.sum()==32768
assert ds.GetGeoTransform()==r.geotransform(grid)
try:
    r.stitch(dict(a,tiles=a["tiles"][:1]))
except ValueError as e:
    assert "不完整" in str(e)
else:
    raise AssertionError("missing tile accepted")
print("OK")
"""
