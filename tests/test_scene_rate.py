"""只读合成的本地 TIFF，分段读取也通过内存回应。"""
import io
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from planetary_workbench import coverage_grid as cg, download_manifest, effective_coverage as ec
from planetary_workbench.domain import validate_region, ValidationError
from planetary_workbench.production_grid import make_grid
from planetary_workbench.service import WorkbenchService
from test_effective_selection import examples
from test_production_rasters import PREFIX, run_gdal
from test_shapefiles import AVAILABLE
from test_stereo_pairs import search


def area(west,east):
    return validate_region(dict(kind="rectangle",bounds=dict(west=west,east=east,south=-.008,north=.008)))


BUILD = """from osgeo import gdal
import numpy as np,sys,json
gdal.UseExceptions()
g=json.loads(sys.argv[1])
for name,n in [('full',512),('clip',256),('empty',512)]:
    ds=gdal.GetDriverByName('GTiff').Create(name+'.tif',n,n,1,gdal.GDT_Float32,
        ['TILED=YES','BLOCKXSIZE=128','BLOCKYSIZE=128'])
    ds.SetGeoTransform([-2*n,4,0,2*n,0,-4])
    ds.SetProjection(g["wkt"])
    ds.SetMetadataItem("WORKBENCH_PRODUCT","ortho")
    ds.SetMetadataItem("SOURCE_PRODUCT_ID","M117027072RE")
    b=ds.GetRasterBand(1)
    b.SetNoDataValue(-9999)
    a=np.full((n,n),-9999,dtype=np.float32)
    if name!='empty':
        a[:,:n//2]=-2
        a[:,:n//4]=0
        # 足迹东侧投影补边区域有值，不得参与整景计算。
        if name=='full': a[:,430:]=5
    b.WriteArray(a)
    if name=='full': ds.BuildOverviews('NEAREST',[2,4])
    b=ds=None"""


@unittest.skipUnless(AVAILABLE, "需要月球投影依赖")
class SceneRateTests(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root=Path(folder.name)
        self.svc=WorkbenchService(self.root/"state")
        self.addCleanup(self.svc.downloads.close)
        self.tid=self.svc.store.create_task({"name":"整景比例"})["id"]
        self.region=area(-.014,-.006)
        self.svc.store.update_task(self.tid,dict(revision=1,task=dict(name="整景比例"),region=self.region))
        self.grid=cg.Grid(self.region,5)
        self.page=search(self.svc,self.tid,list(examples()))
        self.sid=self.page["id"]
        self.row=self.page["items"][0]
        self.scene=ec.scene_id(self.row["id"])
        self.outline=self.row["footprint"]
        lock=patch.object(download_manifest,"discover",side_effect=AssertionError("禁止访问归档"))
        guard=lock.start()
        self.addCleanup(lock.stop)
        self.addCleanup(guard.assert_not_called)

    def build(self):
        grid=make_grid(area(-.03,.03),4)
        run_gdal(self.root,PREFIX,BUILD,json.dumps(grid))

    def run_one(self,**kwargs):
        body=dict(scope="page",ids=[self.row["id"]],local_only=True,options=dict(sample_m=5))
        with patch.object(self.svc,"environment",return_value={"selected_prefix":PREFIX}):
            job=self.svc.effective.request(self.tid,self.sid,body|kwargs)
            until=time.monotonic()+15
            while job["running"] and time.monotonic()<until:
                time.sleep(.02)
                job=self.svc.effective.status(self.tid,self.sid)
        self.assertFalse(job["running"])
        self.assertNotIn("error",job)
        self.assertEqual(job["failed"],0,job)
        return job

    @unittest.skipUnless(PREFIX, "需要科研 GDAL")
    def test_analysis_upgrades_old_cache_and_keeps_denominators_separate(self):
        self.build()
        self.svc.catalog.import_path(self.tid,str(self.root/"full.tif"))
        ec.save(self.svc.searches,self.tid,self.grid,self.scene,dict(status="estimated"),self.grid.inside)
        self.assertEqual(self.run_one()["known"],1)
        page=self.svc.searches.page(self.tid,self.sid,order="scene_rate_desc")
        meta=page["items"][0]["effective"]
        self.assertEqual(meta["coverage"],100)
        self.assertAlmostEqual(meta["scene_rate"],50,delta=.1)
        info=meta["scene_rate_info"]
        self.assertTrue(info["estimated"])
        self.assertAlmostEqual(info["valid_area_m2"]/info["area_m2"],.5,delta=.001)
        self.assertEqual(info["method"],"native")
        self.assertEqual(self.svc.searches.page(self.tid,self.sid,min_scene_rate=60)["matched"],0)
        self.assertEqual(self.run_one()["cached"],1)
        # 切换到另一侧的研究区，区域内为真零，整景结果不变。
        other=cg.Grid(area(.006,.014),7)
        other.prior_scene_rate=ec.previous_rates(self.svc.searches,self.tid,[self.scene])[self.scene]
        with patch.object(cg,"_scene_rate",side_effect=AssertionError("换区域不应重复采样相同整景")):
            observed=cg.sample(other,self.root/"full.tif",self.root,PREFIX,outline=self.outline,expected=self.scene)[0]
        self.assertTrue(observed["scene_rate_reused"])
        self.assertEqual(observed["coverage"],0)
        self.assertEqual(observed["scene_rate"],meta["scene_rate"])

    @unittest.skipUnless(PREFIX, "需要科研 GDAL")
    def test_partial_tiles_use_full_scene_and_resume(self):
        self.build()
        self.svc.catalog.import_path(self.tid,str(self.root/"full.tif"))
        options=dict(mode="grid",rows=2,cols=2,sample_m=5)
        self.assertEqual(self.run_one(options=options,tile_ids=["R1C1"])["partial"],1)
        def meta():
            return ec.read(self.svc.searches,self.tid,self.grid.key)[self.scene]
        partial=meta()
        self.assertNotIn("coverage",partial)
        self.assertAlmostEqual(partial["scene_rate"],50,delta=.1)
        totals=self.svc.effective.view(self.tid,self.sid,dict(overview=True,scope="all"))
        self.assertEqual((totals["scene_known"],totals["known"],totals["partial"],totals["pending"]),(1,0,1,1))
        with patch.object(cg,"_scene_rate",side_effect=AssertionError("不应重复采样整景")) as repeat:
            self.assertEqual(self.run_one(options=options)["known"],1)
            repeat.assert_not_called()
        self.assertEqual(meta()["scene_rate"],partial["scene_rate"])
        self.assertEqual(meta()["coverage"],100)

    def test_rate_limit_keeps_area_result_and_stops_queue(self):
        result=dict(status="estimated",coverage=100,_stop_after_save="限流",
                    scene_rate_info=dict(reason="限流",retryable=True))
        with patch.object(self.svc,"environment",return_value={}),patch.object(ec,"analyze",
                return_value=(result,self.grid.inside,None,{})) as analyze:
            job=self.svc.effective.request(self.tid,self.sid,dict(scope="all",options=dict(sample_m=5)))
            until=time.monotonic()+5
            while job["running"] and time.monotonic()<until:
                time.sleep(.01)
                job=self.svc.effective.status(self.tid,self.sid)
            self.assertEqual(job.get("error"),"限流")
            self.assertEqual(analyze.call_count,1)
        saved=ec.read(self.svc.searches,self.tid,self.grid.key)[self.scene]
        self.assertEqual(saved["coverage"],100)
        self.assertNotIn("_stop_after_save",saved)
        self.assertTrue(saved["scene_rate_info"]["retryable"])

    @unittest.skipUnless(PREFIX, "需要科研 GDAL")
    def test_zero_clipping_missing_footprint_and_outside_study(self):
        self.build()
        def sample(name,outline,grid=None):
            return cg.sample(grid or self.grid,self.root/(name+".tif"),self.root,PREFIX,outline=outline)[0]
        self.assertEqual(sample("empty",self.outline)["scene_rate"],0)
        for name,outline in (("clip",self.outline),("full",None)):
            meta=sample(name,outline)
            self.assertEqual(meta["coverage"],100)
            self.assertIsNone(meta.get("scene_rate"))
            self.assertIn("足迹",meta["scene_rate_info"]["reason"])
            self.assertFalse(meta["scene_rate_info"]["retryable"])
            self.assertTrue(meta["scene_rate_info"]["requires_source"])
        outside=sample("full",self.outline,cg.Grid(area(.04,.06),5))
        self.assertNotIn("coverage",outside)
        self.assertAlmostEqual(outside["scene_rate"],50,delta=.1)

    @unittest.skipUnless(PREFIX, "需要科研 GDAL")
    def test_retry_skips_crop_and_rechecks_replacement_on_analysis(self):
        self.build()
        self.svc.catalog.import_path(self.tid,str(self.root/"clip.tif"))
        self.svc.searches.select(self.tid,self.sid,dict(ids=[self.row["id"]],selected=True))
        self.assertEqual(self.run_one()["known"],1)
        with patch.object(ec,"local_rasters",side_effect=AssertionError("不应重新读取裁片")) as scan:
            for scope in ("retry_selected","retry"):
                job=self.run_one(scope=scope,ids=[])
                self.assertEqual(job["total"],0)
                self.assertIn("没有可重试",job["stage"])
            scan.assert_not_called()
        # 同景新登记的完整投影应触发新分析，不能沿用局部裁片的结论。
        import os
        latest=(self.root/"clip.tif").stat().st_mtime+10
        os.utime(self.root/"full.tif",(latest,latest))
        self.svc.catalog.import_path(self.tid,str(self.root/"full.tif"))
        job=self.run_one()
        self.assertEqual((job["cached"],job["known"],job["scene_known"]),(0,1,1))
        self.assertAlmostEqual(ec.read(self.svc.searches,self.tid,self.grid.key)[self.scene]["scene_rate"],50,delta=.1)

    @unittest.skipUnless(PREFIX, "需要科研 GDAL")
    def test_mock_range_overview_and_budget(self):
        self.build()
        data=(self.root/"full.tif").read_bytes()
        product=dict(instrument="ShadowCam",product_id="M013049982SE",footprint=self.outline)
        url="https://pds.shadowcam.im-ldi.com/observation/2023/003/M013049982S/M013049982S_map_raw.tif"
        def reply(url,headers,**kwargs):
            lo,hi=map(int,headers["Range"][6:].split("-"))
            response=io.BytesIO(data[lo:hi+1])
            response.status=206
            response.headers={"Content-Range":f"bytes {lo}-{hi}/{len(data)}","ETag":"test"}
            return response
        with patch.object(download_manifest,"request",side_effect=reply):
            meta=cg.remote_sample(self.grid,product,url,PREFIX)[0]
            self.assertEqual(meta["coverage"],100)
            self.assertAlmostEqual(meta["scene_rate"],50,delta=.1)
            self.assertEqual(meta["scene_rate_info"]["method"],"overview")
            self.assertLess(meta["bytes"],len(data))
            from planetary_workbench.coverage_cog import Ranges
            with patch("planetary_workbench.coverage_cog.Ranges",
                       side_effect=lambda *a:Ranges(*a,limit=200000)):
                limited=cg.remote_sample(self.grid,product,url,PREFIX)[0]
            self.assertEqual(limited["coverage"],100)
            self.assertNotIn("scene_rate",limited)
            self.assertIn("预算",limited["scene_rate_info"]["reason"])

    def test_smart_selection_checks_each_member_and_keeps_unknown_separate(self):
        def save(i,rate):
            meta=dict(status="estimated")
            if rate is not None:
                meta.update(scene_rate=rate)
            grid=cg.Grid(self.region)
            ec.save(self.svc.searches,self.tid,grid,ec.scene_id(self.page["items"][i]["id"]),meta,grid.inside)
        def run(mode,limit):
            return self.svc.smart.run(self.tid,self.sid,dict(mode=mode,min_scene_rate=limit))
        save(0,85)
        save(1,10)
        self.assertEqual(run("single",85)["plans"][0]["count"],1)
        self.assertEqual(run("single",86)["plans"][0]["count"],0)
        self.assertEqual(run("stereo",10)["plans"][0]["pairs"],1)
        self.assertEqual(run("stereo",11)["plans"][0]["pairs"],0)
        save(1,None)
        self.assertEqual(run("stereo",0)["plans"][0]["count"],0)
        with self.assertRaises(ValidationError):
            run("single",True)

