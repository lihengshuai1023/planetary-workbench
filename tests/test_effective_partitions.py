"""分块仅操作临时任务和小型合成栅格，禁止访问在线产品。"""
import json
import math
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from planetary_workbench import coverage_grid as cg, effective_coverage as ec, effective_partitions as ep
from planetary_workbench import download_manifest, online_search
from planetary_workbench.domain import ValidationError
from planetary_workbench.service import WorkbenchService
from planetary_workbench.production_grid import make_grid
from test_effective_selection import examples
from test_production_rasters import REGION, PREFIX, run_gdal
from test_shapefiles import AVAILABLE
from test_stereo_pairs import search


OPTIONS=dict(mode="grid",rows=2,cols=2,sample_m=5,overlap_m=55,workers=2,batch_size=1)
BUILD="""from osgeo import gdal
import numpy as np,sys,json
gdal.UseExceptions()
g=json.loads(sys.argv[1])
ds=gdal.GetDriverByName("GTiff").Create("test.tif",g["width"],g["height"],1,gdal.GDT_Float32)
step=g["resolution_m"]
ds.SetGeoTransform([g["extent"][0],step,0,g["extent"][3],0,-step])
ds.SetProjection(g["wkt"])
ds.SetMetadataItem("WORKBENCH_PRODUCT","ortho")
ds.SetMetadataItem("SOURCE_PRODUCT_ID","M117027072RE")
b=ds.GetRasterBand(1)
b.SetNoDataValue(-9999)
pixels=np.random.default_rng(7).normal(size=(g["height"],g["width"])).astype(np.float32)
pixels[:,5:9]=-9999
pixels[43:57,55:68]=-9999
b.WriteArray(pixels)
ds=None"""


@unittest.skipUnless(AVAILABLE,"需要 NumPy 和月球投影依赖")
class Blocks(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.svc=WorkbenchService(self.root/"data")
        self.addCleanup(self.svc.downloads.close)
        self.tid=self.svc.store.create_task({"name":"分区"})["id"]
        self.region=self.svc.store.update_task(self.tid,dict(revision=1,task=dict(name="分区"),region=REGION))["region"]
        page=search(self.svc,self.tid,list(examples()))
        self.sid=page["id"]
        self.ids=[item["id"] for item in page["items"]]
        self.payload=dict(scope="page",ids=[page["items"][0]["id"]])
        self.scene=ec.scene_id(self.payload["ids"][0])
        self.client=self.svc.searches
        self.grid=cg.Grid(self.region,5)
        for mod,name in ((online_search,"fetch"),(download_manifest,"discover"),(cg,"remote_sample")):
            lock=patch.object(mod,name,side_effect=AssertionError("禁止联网"))
            guard=lock.start()
            self.addCleanup(lock.stop)
            self.addCleanup(guard.assert_not_called)

    def view(self,**kwargs):
        return self.svc.effective.view(self.tid,self.sid,dict(self.payload,overview=True,**kwargs))

    def preview(self,**kwargs):
        return ep.preview(self.svc,self.tid,self.sid,dict(self.payload,**kwargs))

    def run_job(self,**kwargs):
        request=dict(self.payload,local_only=True)|kwargs
        with patch.object(self.svc,"environment",return_value={"selected_prefix":PREFIX}):
            job=self.svc.effective.request(self.tid,self.sid,request)
            end=time.monotonic()+15
            while job["running"] and time.monotonic()<end:
                time.sleep(.01)
                job=self.svc.effective.status(self.tid,self.sid)
        self.assertFalse(job["running"])
        self.assertNotIn("error",job)
        return job

    def test_preview_only_and_cache_isolation(self):
        info=self.preview(options=OPTIONS)
        self.assertEqual(info["count"],4)
        self.assertFalse(info["active"])
        self.assertEqual(sum(t["cells"] for t in info["tiles"]),self.grid.n)
        self.assertTrue(all(t["coverage"] is None for t in info["tiles"]))
        self.assertIsNone(self.view()["partition_options"])
        with self.assertRaises(ValidationError):
            self.preview(options={"sample_m":.001})
        with self.assertRaises(ValidationError):
            self.preview(ids=["fake"])
        with self.assertRaises(ValidationError):
            self.run_job(options=dict(mode="bogus"))
        # 更改采样间距前的结果保持独立，改行列不改变采样位置。
        grid=cg.Grid(self.region)
        ec.save(self.client,self.tid,grid,self.scene,{"status":"estimated"},grid.inside)
        self.assertEqual(self.preview()["tiles"][0]["coverage"],100)
        self.assertIsNone(self.preview(options=OPTIONS)["tiles"][0]["coverage"])
        self.assertEqual(self.view()["coverage"],100)

    def test_stop_between_batches_then_continue_without_repeating(self):
        engine=self.svc.effective
        calls=[]
        def analyze(grid,row,local,prefix,poll,local_only):
            calls.append(row["id"])
            if len(calls)==2:
                engine.request(self.tid,self.sid,dict(stop=engine.status(self.tid,self.sid)["id"]))
                poll()
            return dict(status="estimated",coverage=100),grid.inside,None,{}
        with patch.object(ec,"analyze",side_effect=analyze):
            job=self.run_job(ids=self.ids,options=OPTIONS,local_only=False)
            self.assertEqual((job["stopped"],job["completed"],job["batch_count"]),(True,1,2))
            self.assertTrue(all(t["pending"]==t["hits"]==1 for t in self.preview(ids=self.ids)["tiles"]))
            job=self.run_job(ids=self.ids,local_only=False)
            self.assertEqual((job["cached"],job["completed"],job["known"]),(1,2,2))
        self.assertEqual(calls,[*self.ids,self.ids[1]])
        self.assertEqual(self.view(ids=self.ids)["overlap"],100)

    def test_resume_force_uses_only_new_results(self):
        engine=self.svc.effective
        calls=[]
        def analyze(grid,row,local,prefix,poll,local_only):
            calls.append(row["id"])
            if len(calls)==4:
                engine.request(self.tid,self.sid,dict(stop=engine.status(self.tid,self.sid)["id"]))
                poll()
            return dict(status="estimated",coverage=100),grid.inside,None,{}
        with patch.object(ec,"analyze",side_effect=analyze):
            args=dict(ids=self.ids,options=OPTIONS,local_only=False)
            self.assertEqual(self.run_job(**args)["known"],2)
            stopped=self.run_job(force=True,**args)
            self.assertTrue(stopped["stopped"] and stopped["force"])
            resumed=self.run_job(force=True,**args)
            self.assertEqual((resumed["cached"],resumed["known"]),(1,2))
            self.assertEqual(calls,[*self.ids,*self.ids,self.ids[1]])
            self.assertEqual(self.run_job(force=True,**args)["cached"],0)

    def test_append_contributing_scenes_across_selected_cores(self):
        def analyze(grid,row,*args):
            bits=grid.partition.target
            return dict(status="partial"),bits,None,dict(examined=bits)
        with patch.object(ec,"analyze",side_effect=analyze):
            self.run_job(options=OPTIONS,tile_ids=["R1C1","R1C2"])
        self.client.select(self.tid,self.sid,dict(ids=[self.ids[1]],selected=True))
        def select(ids,key=None):
            return ep.select_contributors(self.svc,self.tid,self.sid,
                dict(scope="all",tile_ids=ids,options=OPTIONS,grid_key=key or self.grid.key))
        with self.assertRaises(ValidationError):
            select(["R1C1"],"old-grid")
        with self.assertRaises(ValidationError):
            select(["R99C1"])
        # 外扩邻域相交也不算有效贡献。多块共享同景只追加一次，保留原勾选。
        self.assertEqual(select(["R2C1"]),dict(matched=0,selected_count=1,partial=0))
        self.assertEqual(select(["R1C1","R1C2"]),dict(matched=1,selected_count=2,partial=1))
        self.assertEqual(select(["R1C1"])["selected_count"],2)
        self.assertEqual(set(self.client.selection(self.tid,self.sid)["selected_ids"]),set(self.ids))

    def test_partial_is_not_a_pair_or_an_extra_observation(self):
        query=dict(source="online",search_id=self.sid)
        def save(grid,row,*args):
            bits=grid.partition.target
            return dict(status="partial"),bits,None,dict(examined=bits)
        with patch.object(ec,"analyze",side_effect=save):
            self.assertEqual(self.run_job(ids=self.ids,options=OPTIONS,tile_ids=["R1C1"])["partial"],2)
        def pair():
            return self.svc.pairs.run(self.tid,query)["items"][0]["effective"]
        self.assertEqual(pair()["status"],"partial")
        def finish(key,mask):
            ec.save(self.client,self.tid,self.grid,ec.scene_id(key),dict(status="estimated"),
                    mask,None,dict(signal=mask,texture=mask))
        finish(self.ids[0],self.grid.inside)
        self.assertEqual(pair()["status"],"partial")
        self.assertEqual(self.svc.pairs.run(self.tid,query|dict(filters=dict(min_effective=0)))["matched"],0)
        self.assertEqual(self.svc.smart.run(self.tid,self.sid,dict(mode="stereo"))["plans"][0]["count"],0)
        finish(self.ids[1],0)
        self.assertEqual(pair()["coverage"],0)
        self.assertTrue(all(t["known"]==2 and t["hits"]==1 for t in self.preview(ids=self.ids)["tiles"]))
        finish(self.ids[1],self.grid.inside)
        self.assertEqual(pair()["coverage"],100)
        self.assertEqual(self.svc.smart.run(self.tid,self.sid,dict(mode="stereo"))["plans"][0]["coverage"],100)

    @unittest.skipUnless(PREFIX,"需要 GDAL")
    def test_automatic_wide_south_pole_from_small_projected_raster(self):
        region=dict(kind="rectangle",bounds=dict(west=-180,east=15,south=-90,north=-75))
        area=self.svc.store.update_task(self.tid,dict(revision=2,task=dict(name="极区"),region=region))["region"]
        src=make_grid(area,1000)
        # 保留整个扇区的投影和边界，仅构造几十行的低分辨率栅格。
        src.update(width=math.ceil(src["width"]/16),height=math.ceil(src["height"]/16),resolution_m=16000)
        self.assertLess(src["width"]*src["height"],4096)
        run_gdal(self.root,PREFIX,BUILD,json.dumps(src))
        path=self.root/"test.tif"
        self.svc.catalog.import_path(self.tid,str(path))
        plan=self.preview()
        self.assertGreater(plan["count"],1)
        self.assertLess(plan["count"],plan["rows"]*plan["cols"])
        job=self.run_job()
        self.assertEqual((job["known"],job["tile_count"]),(1,plan["count"]),job)
        grid=cg.Grid(area)
        _,expected,_=cg.sample(grid,path,self.root,PREFIX,expected=self.scene)
        actual=ec.read(self.client,self.tid,grid.key,masks=True)[self.scene]["mask"]
        self.assertEqual(actual,expected)
        summary=self.preview()
        mean=sum(t["cells"]*t["coverage"] for t in summary["tiles"])/grid.n
        self.assertAlmostEqual(mean,self.view()["coverage"])

    @unittest.skipUnless(PREFIX,"需要 GDAL")
    def test_pause_within_one_scene_preserves_finished_blocks_only(self):
        import numpy as np
        run_gdal(self.root,PREFIX,BUILD,json.dumps(make_grid(self.region,5)))
        path=self.root/"test.tif"
        self.svc.catalog.import_path(self.tid,str(path))
        _,expected,_=cg.sample(self.grid,path,self.root,PREFIX,expected=self.scene)
        engine=self.svc.effective
        read_gdal=cg._gdal
        reads=[]
        def gdal(folder,prefix,**kw):
            data=read_gdal(folder,prefix,**kw)
            if "level" in kw:
                reads.append(np.load(folder/"indices.npy").shape[1])
                if len(reads)==1:
                    engine.request(self.tid,self.sid,dict(stop=engine.status(self.tid,self.sid)["id"]))
            return data
        # 人为把一次读取切在第二块中，不能将半块误记为已完成。
        with patch.object(cg,"_gdal",side_effect=gdal),patch.object(cg,"READ_LIMIT",5000):
            job=self.run_job(options=OPTIONS)
            self.assertTrue(job["stopped"])
            self.assertEqual(reads,[5000])
            tiles=self.preview()["tiles"]
            self.assertEqual([t["known"] for t in tiles],[1,0,0,0])
            def pause_quality(*args):
                engine.request(self.tid,self.sid,dict(stop=engine.status(self.tid,self.sid)["id"]))
                engine._poll()
            with patch.object(ep.Session,"quality",side_effect=pause_quality):
                self.assertTrue(self.run_job()["stopped"])
            self.assertEqual(sum(reads[1:]),self.grid.n-tiles[0]["cells"])
            self.assertTrue(all(t["partial"]==1 for t in self.preview()["tiles"]))
            saved_reads=len(reads)
            self.svc.effective=ec.EffectiveAnalysis(self.svc)
            self.assertEqual(self.run_job()["known"],1)
            self.assertEqual(len(reads),saved_reads)
        actual=ec.read(self.client,self.tid,self.grid.key,masks=True)[self.scene]
        self.assertEqual(actual["mask"],expected)

    @unittest.skipUnless(PREFIX,"需要 GDAL")
    def test_partial_restart_full_equals_whole(self):
        run_gdal(self.root,PREFIX,BUILD,json.dumps(make_grid(self.region,5)))
        path=self.root/"test.tif"
        self.svc.catalog.import_path(self.tid,str(path))
        baseline={}
        expected,mask,png=cg.sample(self.grid,path,self.root,PREFIX,planes=baseline,expected=self.scene)
        job=self.run_job(options=OPTIONS,tile_ids=["R1C1","R2C2"])
        self.assertEqual((job["partial"],job["tile_count"],job["known"]),(1,2,0),job)
        page=self.client.page(self.tid,self.sid,effective_status="partial")
        self.assertEqual(page["matched"],1)
        self.assertEqual(self.client.page(self.tid,self.sid,min_effective=0)["matched"],0)
        self.assertEqual(page["effective_key"],self.grid.key)
        self.assertIsNone(ec.read(self.client,self.tid,self.grid.key,masks=True)[self.scene]["mask"])
        self.assertIn("unknown0",self.svc.effective.view(self.tid,self.sid,dict(ids=self.payload["ids"]))["layers"])
        preview=self.preview()
        self.assertEqual([t["known"] for t in preview["tiles"]],[1,0,0,1])
        self.assertTrue(preview["active"])
        self.assertEqual(self.view()["partial"],1)
        self.assertLess(self.view()["coverage"],expected["coverage"])
        with patch.object(ec,"analyze",side_effect=AssertionError("不应重复读取")):
            self.assertEqual(self.run_job(tile_ids=["R1C1"])["cached"],1)
        self.svc.effective=ec.EffectiveAnalysis(self.svc)
        result=self.run_job(tile_ids=["R1C2","R2C1"])
        self.assertEqual(result["known"],1,result)
        actual=ec.read(self.client,self.tid,self.grid.key,masks=True,preview=True)[self.scene]
        self.assertEqual(actual["mask"],mask)
        self.assertEqual(actual["png"],png)
        self.assertEqual(actual["meta"]["coverage"],expected["coverage"])
        for k,plane in baseline.items():
            self.assertEqual((actual[k]^plane).bit_count(),0,k)
        self.assertEqual(self.view()["coverage"],expected["coverage"])
        self.assertEqual(self.run_job(options=OPTIONS|dict(cols=3))["cached"],1)
        self.assertEqual(self.preview()["count"],6)
        self.assertEqual(self.view()["overlap"],0)
        # 单独重算全区，检查并行分块与整幅完全一致。
        finished=self.run_job(force=True)
        self.assertEqual(finished["known"],1)
        self.assertEqual(ec.read(self.client,self.tid,self.grid.key,masks=True)[self.scene]["mask"],mask)

