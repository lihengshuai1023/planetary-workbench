"""真实 GDAL 工作进程与合成月面通视。"""
import tempfile
import unittest
from pathlib import Path
from planetary_workbench import terrain_analysis as terrain
from planetary_workbench.domain import ValidationError, ConflictError
from test_production_rasters import PREFIX, AVAILABLE, REGION, prepare
from test_stereo_pairs import search


def setup_dem(root, prefix):
    service,tid,_=prepare(root,prefix)
    service.catalog.import_path(tid,str(root/"elevation.tif"))
    dem=next(r for r in service.catalog.references(tid) if r["path"].endswith("elevation.tif"))
    service.catalog.inspect_raster(tid,dem["id"],prefix)
    task=service.store.get_task(tid)
    config={"product_id":dem["id"],"height_reference":"sphere_1737400","height_units":"m"}
    task=service.store.update_task(tid,{"revision":task["revision"],"task":{"name":"高地 · 观测分析","reference_dem":config},"region":REGION})
    return service,tid,task["revision"]


@unittest.skipUnless(AVAILABLE,"需要区域依赖")
class TerrainModelTests(unittest.TestCase):
    def test_ridge_opposite_nodata_zenith_and_mask(self):
        import numpy as np
        from planetary_workbench.terrain_worker import trace
        grid={"extent":[-350,-350,350,350],"resolution_m":100,"proj":"+proj=eqc +lon_0=0 +lat_ts=0"}
        mask=np.zeros((7,7),bool)
        mask[3,3]=True
        heights=np.zeros((15,15),dtype=float)
        heights[:,9]=200
        def ray(az,el=10):
            out=trace(grid,heights,mask,4,{"azimuth":az,"elevation":el},350)
            self.assertEqual(np.count_nonzero(out),1)
            return out[3,3]
        self.assertEqual(ray(90),2)
        self.assertEqual(ray(270),1)
        self.assertEqual(ray(90,90),1)
        heights[:,9]=np.nan
        self.assertEqual(ray(90),3)
        heights[:,10]=100
        self.assertEqual(ray(90),2)

    def test_polar_and_dateline_frame(self):
        import numpy as np
        from planetary_workbench.terrain_worker import Frame, R
        from pyproj import Transformer
        for proj in ["+proj=eqc +lon_0=180 +lat_ts=45","+proj=stere +lat_0=-90 +lon_0=0",
                     "+proj=stere +lat_0=90 +lon_0=0"]:
            frame=Frame(proj)
            x,y=np.array([150,-150.]),np.array([80,-40.])
            up=frame.unit(x,y)
            lon,lat=Transformer.from_crs(proj+f" +R={R}",f"+proj=longlat +R={R}",always_xy=True).transform(x,y)
            np.testing.assert_allclose(np.degrees(np.arcsin(up[:,2])),lat,atol=1e-6)
            np.testing.assert_allclose(np.degrees(np.arctan2(up[:,1],up[:,0])),lon,atol=1e-6)
            np.testing.assert_allclose(frame.project(up),[x,y],atol=1e-6)


@unittest.skipUnless(PREFIX and AVAILABLE,"需要已安装 GDAL 的环境")
class TerrainOutputTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.service,self.tid,rev=setup_dem(Path(tmp.name),PREFIX)
        self.body=dict(source="manual",azimuth=90,elevation=10,distance_m=100,resolution_m=30,revision=rev)

    def test_publication_history_and_inventory(self):
        result=terrain.analyze(self.service,self.tid,self.body)
        stats=result["combined"]
        self.assertEqual((stats["total"],stats["blocked"],stats["unknown"]),(384,0,40))
        self.assertEqual(result["id"],terrain.history(self.service,self.tid)[0]["id"])
        image,kind=terrain.artifact(self.service,self.tid,result["id"],"preview.png")
        self.assertTrue(image.startswith(b"\x89PNG") and kind=="image/png")
        path=Path(result["path"])
        self.service.inventory.refresh()
        items=[r for r in self.service.inventory.entries() if r["path"]==str(path)]
        self.assertEqual(len(items),1)
        self.assertEqual(items[0]["kind"],"result")
        path.write_bytes(b"bad")
        with self.assertRaises(ValidationError):
            terrain.artifact(self.service,self.tid,result["id"],"visibility.tif")

    def test_shared_coverage_and_revision(self):
        page=search(self.service,self.tid)
        ids=[r["id"] for r in page["items"]]
        body=dict(source="online",search_id=page["id"],distance_m=100,resolution_m=30,revision=self.body["revision"])
        self.service.searches.select(self.tid,page["id"],{"ids":ids,"selected":True})
        result=terrain.analyze(self.service,self.tid,body)
        self.assertEqual(len(result["individual"]),2)
        self.assertEqual(result["combined"]["total"],384)
        self.assertGreater(result["combined"]["unknown"],result["individual"][0]["unknown"])
        with self.assertRaises(ConflictError):
            terrain.analyze(self.service,self.tid,dict(body,revision=1))
        with self.assertRaises(ValidationError):
            terrain.analyze(self.service,self.tid,dict(body,ids=["unknown"]))
        with self.assertRaises(ValidationError):
            terrain.analyze(self.service,self.tid,dict(self.body,resolution_m=1,distance_m=10000))
