"""真实 GDAL 工作进程与合成月面通视。"""
import hashlib
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from planetary_workbench import terrain_analysis as terrain
from planetary_workbench.domain import ValidationError, ConflictError
from planetary_workbench.service import WorkbenchService
from test_production_rasters import PREFIX, AVAILABLE, REGION, prepare
from test_stereo_pairs import search, rows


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


class AnalysisScopeTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)

    @unittest.skipUnless(shutil.which("node"),"需要 Node.js")
    def test_dialog_scope_and_async_handoffs(self):
        subprocess.run(["node",str(Path(__file__).with_name("analysis_handoff.cjs"))],check=True,timeout=15)

    def test_history_skips_only_unusable_reports(self):
        service=SimpleNamespace(store=SimpleNamespace(get_task=lambda tid:{},data_dir=self.root))
        stats=dict(clear=1,blocked=1,unknown=0,total=2)
        data=b"sample"
        sample=dict(task_id="task",revision=1,created_at="2026-01-01T00:00:00Z",distance_m=100,
                    views=[dict(azimuth=90,elevation=15)],combined=stats,individual=[stats],
                    grid=dict(resolution_m=10),sha256={"preview.png":hashlib.sha256(data).hexdigest()})
        for c,changes in zip("abcdef0123",[{},{"task_id":"other"},{"views":None},{"individual":[]},
                                      {"combined":dict(stats,total=1)},{"created_at":None},{"views":[{}]},
                                      {"individual":[dict(stats,clear_percent=float("nan"))]},{"grid":{}},{}]):
            folder=self.root/"terrain"/"task"/(c*32)
            folder.mkdir(parents=True)
            (folder/"report.json").write_text(json.dumps(dict(sample,id=c*32,**changes)))
            (folder/"preview.png").write_bytes(data)
        (folder/"report.json").write_text("{")
        self.assertEqual([r["id"] for r in terrain.history(service,"task")],["a"*32])
        self.assertEqual(terrain.artifact(service,"task","a"*32,"preview.png")[0],data)
        with self.assertRaises(ValidationError):
            terrain.artifact(service,"task","b"*32,"preview.png")

    @unittest.skipUnless(AVAILABLE,"需要区域依赖")
    def test_terrain_requires_reviewed_selection_before_and_after_computing(self):
        service=WorkbenchService(self.root/"state")
        tid=service.store.create_task({"name":"方向核对"})["id"]
        a,_,b=rows()
        page=search(service,tid,[a,b,dict(b,identifier="M101500741RE")])
        sid=page["id"]
        def select(i,value):
            service.searches.select(tid,sid,{"ids":[page["items"][i]["id"]],"selected":value})
        select(0,True)
        select(1,True)
        body=dict(source="online",selection_key=service.searches.page(tid,sid)["selection_key"],
                  search_id=sid,distance_m=100,resolution_m=30,revision=1)
        store=service.store
        task=dict(store.get_task(tid),reference_dem=dict(product_id="dem"),region=REGION)
        status=dict(metadata_ready=True,coverage=dict(detail="test"))
        def switch(prefix,work,fd,request):
            select(1,False)
            select(2,True)
            (work/"preview.bin").write_bytes(b"\x01")
            (work/"visibility.tif").write_bytes(b"synthetic")
            return {}
        with (patch.object(store,"get_task",return_value=task),
              patch.object(terrain,"_grid",return_value={"width":1,"height":1}),
              patch.object(terrain,"_views",return_value=[]),
              patch.object(terrain,"reference_status",return_value=status),
              patch.object(terrain,"reference",return_value=dict(path="sample")),
              patch.object(service.catalog,"detail",return_value={}),
              patch.object(service,"environment",return_value=dict(selected_prefix="fake")),
              patch.object(terrain,"check_source"),
              patch.object(terrain,"_command",side_effect=switch) as worker):
            for _ in range(2):
                with self.assertRaisesRegex(ConflictError,"检索勾选"):
                    terrain.analyze(service,tid,body)
            worker.assert_called_once()
            self.assertFalse(list((store.data_dir/"terrain"/tid).glob("*/report.json")))
            with self.assertRaisesRegex(ConflictError,"本地勾选"):
                terrain.analyze(service,tid,dict(source="local",selected_ids=["gone"],revision=1))
            with self.assertRaisesRegex(ConflictError,"参考地形"):
                terrain.analyze(service,tid,dict(source="manual",revision=True))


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
