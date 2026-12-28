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
from planetary_workbench.domain import ConflictError, ValidationError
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
        return self.dispatch(request)

    def dispatch(self,request,*,error=False):
        with patch.object(self.svc,"environment",return_value={"selected_prefix":PREFIX}):
            job=self.svc.effective.request(self.tid,self.sid,request)
            end=time.monotonic()+15
            while job["running"] and time.monotonic()<end:
                time.sleep(.01)
                job=self.svc.effective.status(self.tid,self.sid)
        self.assertFalse(job["running"])
        if error:
            self.assertIn("error",job)
        else:
            self.assertNotIn("error",job)
        return job

    def test_failed_start_keeps_checkpoint_and_allows_resume(self):
        token=self.interrupt_force()
        before=self.svc.effective.status(self.tid,self.sid)
        with patch("threading.Thread.start",side_effect=RuntimeError("no threads")):
            with self.assertRaisesRegex(ValidationError,"启动"):
                self.dispatch(dict(resume=token))
        self.assertEqual(self.svc.effective.status(self.tid,self.sid),before)
        with patch.object(ec,"analyze",return_value=(dict(status="estimated",coverage=0),0,None,{})) as run:
            resumed=self.dispatch(dict(resume=token))
            run.assert_called_once()
        self.assertNotIn("checkpoint",resumed)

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

    def test_upgrade_keeps_edits_but_never_reuses_old_masks(self):
        import copy
        prefs=dict(OPTIONS,edits=[dict(action="split",ids=["R1C1"])])
        old=copy.copy(self.grid)
        old.key=cg.key(self.region,5,version=2)
        self.assertNotEqual(old.key,self.grid.key)
        with self.client.connection() as db:
            db.execute("INSERT INTO effective_settings VALUES(?,?,?)",
                       (self.tid,cg.key(self.region,version=2),json.dumps(prefs)))
        ec.save(self.client,self.tid,old,self.scene,dict(status="estimated"),old.inside)
        self.assertEqual(ec.settings(self.client,self.tid,self.region),prefs)
        self.assertEqual(ec.active_key(self.client,self.tid,self.region),self.grid.key)
        self.assertFalse(ec.read(self.client,self.tid,self.grid.key))
        with self.client.connection() as db:
            db.execute("INSERT INTO effective_settings VALUES(?,?,?)",
                       (self.tid,cg.key(self.region),json.dumps(dict(OPTIONS,sample_m=8))))
            self.assertEqual(ec.active_key(self.client,self.tid,self.region,db=db),cg.key(self.region,8))

    def test_mask_added_after_partial_analysis_invalidates_all_readers(self):
        from planetary_workbench.archive_files import attrs
        path=(self.root/"local.tif").resolve()
        path.write_bytes(b"attrs only")
        meta=dict(status="partial",local_path=str(path),local_attrs=attrs(path.stat()),
                  scene_rate=100,scene_source_token="abc")
        ec.save(self.client,self.tid,self.grid,self.scene,meta,0,planes=dict(examined=self.grid.inside))
        def check(expected):
            self.assertEqual(bool(ep.restore(self.client,self.tid,self.grid,self.scene)),expected)
            self.assertEqual(bool(ec.read(self.client,self.tid,self.grid.key)),expected)
            self.assertEqual(bool(ec.previous_rates(self.client,self.tid,[self.scene])),expected)
        check(True)
        Path(str(path)+".msk").touch()
        check(False)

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

    def interrupt_force(self,**kwargs):
        calls=[]
        def analyze(grid,row,*args):
            calls.append(row["id"])
            if len(calls)==2:
                raise download_manifest.SourceBusy("离线模拟限流")
            return dict(status="estimated",coverage=100),grid.inside,None,{}
        request=dict(scope="page",ids=self.ids,options=OPTIONS,force=True)|kwargs
        with patch.object(ec,"analyze",side_effect=analyze):
            job=self.dispatch(request,error=True)
        self.assertEqual(job["error"],"离线模拟限流")
        self.assertEqual(job["checkpoint"]["position"],1)
        self.svc.effective=ec.EffectiveAnalysis(self.svc)
        reopened=self.svc.effective.status(self.tid,self.sid)
        self.assertFalse(reopened["running"])
        self.assertEqual(reopened["checkpoint"],job["checkpoint"])
        return reopened["checkpoint"]["token"]

    def test_resume_after_source_error_and_restart_or_discard(self):
        token=self.interrupt_force()
        # 完整重建服务与连接，不能依赖上一个 WorkbenchService 的内存或已打开的数据库句柄。
        self.svc=WorkbenchService(self.root/"data")
        self.addCleanup(self.svc.downloads.close)
        self.client=self.svc.searches
        reopened=self.svc.effective.status(self.tid,self.sid)
        self.assertFalse(reopened["running"])
        self.assertEqual(reopened["checkpoint"]["token"],token)
        def analyze(grid,row,*args):
            self.assertEqual(row["id"],self.ids[1])
            return dict(status="estimated",coverage=0),0,None,{}
        with patch.object(ec,"analyze",side_effect=analyze) as run:
            finished=self.dispatch(dict(resume=token))
            run.assert_called_once()
        self.assertTrue(finished["resuming"])
        self.assertEqual((finished["known"],finished["cached"]),(2,1))
        self.assertNotIn("checkpoint",finished)
        with self.assertRaises(ConflictError):
            self.dispatch(dict(resume=token))
        token=self.interrupt_force()
        with self.assertRaises(ConflictError):
            self.svc.effective.request(self.tid,self.sid,dict(discard="other"))
        self.svc.effective.request(self.tid,self.sid,dict(discard=token))
        self.assertNotIn("checkpoint",self.svc.effective.status(self.tid,self.sid))
        self.assertEqual(self.run_job(ids=self.ids,local_only=False)["cached"],2)

    def test_force_rechecks_mask_replaced_by_another_analysis(self):
        token=self.interrupt_force()
        old=ec.read(self.client,self.tid,self.grid.key)[self.scene]
        ec.save(self.client,self.tid,self.grid,self.scene,
                dict(status="estimated",scene_footprint_key=old["scene_footprint_key"]),0)
        with patch.object(ec,"analyze",return_value=(dict(status="estimated",coverage=0),0,None,{})) as run:
            self.assertEqual(self.dispatch(dict(resume=token))["cached"],0)
            self.assertEqual(run.call_count,2)

    def test_retry_individual_failure_keeps_only_this_rounds_success(self):
        success=(dict(status="estimated",coverage=0),0,None,{})
        args=dict(ids=self.ids,options=OPTIONS,local_only=False)
        with patch.object(ec,"analyze",return_value=success):
            self.run_job(**args)
        with patch.object(ec,"analyze",side_effect=[OSError("离线模拟读取失败"),success]):
            job=self.run_job(force=True,**args)
        self.assertEqual((job["failed"],job["known"]),(1,1))
        self.assertEqual(job["fallback"],1,"旧结果完整时也要告知本次读取失败")
        self.assertEqual(self.view(ids=self.ids)["known"],2)
        self.svc.effective=ec.EffectiveAnalysis(self.svc)
        with patch.object(ec,"analyze",return_value=success) as run:
            result=self.dispatch(dict(resume=job["checkpoint"]["token"]))
            self.assertNotIn("checkpoint",result)
            run.assert_called_once()
            self.assertEqual(run.call_args.args[1]["id"],self.ids[0])

    def test_retry_uses_only_selected_core_even_for_partial_scenes(self):
        core=ep.target_for(ep.make(self.region,OPTIONS),["R1C1"])[1]
        self.client.select(self.tid,self.sid,dict(ids=self.ids[:1],selected=True))
        seen=[]
        def analyze(grid,row,*args):
            bits=grid.partition.target
            seen.append((row["id"],bits))
            return dict(status="partial"),bits,None,dict(examined=bits)
        with patch.object(ec,"analyze",side_effect=analyze):
            self.run_job(ids=self.ids,options=OPTIONS,tile_ids=["R1C1"])
            for scope,ids in (("retry_selected",self.ids[:1]),("retry",self.ids)):
                seen.clear()
                job=self.run_job(scope=scope,ids=[],options=OPTIONS,tile_ids=["R1C1"])
                self.assertCountEqual(seen,[(key,core) for key in ids])
                self.assertEqual(job["tile_count"],1)
                self.assertEqual(job["partial"],len(ids))
                self.assertEqual(self.view(ids=self.ids)["known"],0)

    def test_force_retry_restarts_only_the_original_unresolved_scenes(self):
        for key in self.ids:
            ec.save(self.client,self.tid,self.grid,ec.scene_id(key),dict(status="failed"))
        token=self.interrupt_force(scope="retry",ids=[])
        with patch.object(ec,"analyze",return_value=(dict(status="estimated",coverage=0),0,None,{})) as run:
            job=self.dispatch(dict(resume=token))
            self.assertEqual((job["cached"],job["known"]),(1,2))
            run.assert_called_once()
            self.assertEqual(run.call_args.args[1]["id"],self.ids[1])

    def test_pause_in_forced_tiles_does_not_promote_old_target_tiles(self):
        import numpy as np
        plan=ep.make(self.region,OPTIONS)
        old=ep.target_for(plan,["R1C1","R1C2","R2C1"])[1]
        first=ep.target_for(plan,["R1C1"])[1]
        session=ep.Session(plan,["R1C1","R1C2"],lambda:None,lambda **fields:None)
        session.begin(dict(checked=old,valid=0,meta=dict(level=0,partition_source="source")),True)
        session.prepare("source")
        values=np.zeros(plan.grid.w*plan.grid.h,np.float32)
        planes={}
        session.finish(dict(level=0),values,values>0,planes,target=first)
        self.assertEqual(planes["examined"],ep.target_for(plan,["R1C1","R2C1"])[1])

    def test_selection_changed_while_building_grid(self):
        # 让真实工作线程在读取场景前换掉唯一勾选。相同景数不能冒充同一次选择。
        first,second=self.ids
        make=ep.make
        def change(*args):
            plan=make(*args)
            self.client.select(self.tid,self.sid,dict(ids=[first],selected=False))
            self.client.select(self.tid,self.sid,dict(ids=[second],selected=True))
            return plan
        with patch.object(ep,"make",side_effect=change),patch.object(ec,"analyze") as analyze:
            for scope in ("selected","retry_selected"):
                for force in (False,True):
                    with self.subTest(scope=scope,force=force):
                        self.client.select(self.tid,self.sid,dict(ids=[second],selected=False))
                        self.client.select(self.tid,self.sid,dict(ids=[first],selected=True))
                        job=self.dispatch(dict(scope=scope,local_only=True,force=force,options=OPTIONS),error=True)
                        self.assertIn("勾选范围已变化",job["error"])
                        self.assertEqual(job["completed"],0)
                        self.assertNotIn("checkpoint",job)
            analyze.assert_not_called()

    def test_force_rejects_changed_selection_area_or_parameters(self):
        self.client.select(self.tid,self.sid,dict(ids=self.ids,selected=True))
        token=self.interrupt_force(scope="selected",ids=[])
        self.client.select(self.tid,self.sid,dict(ids=self.ids[1:],selected=False))
        with self.assertRaises(ConflictError):
            self.dispatch(dict(resume=token))
        self.client.select(self.tid,self.sid,dict(ids=self.ids[1:],selected=True))
        self.svc.store.update_task(self.tid,dict(revision=2,task=dict(name="新范围"),
                                                  region=dict(REGION,holes=[])))
        with self.assertRaises(ConflictError):
            self.dispatch(dict(resume=token))
        self.svc.store.update_task(self.tid,dict(revision=3,task=dict(name="原范围"),region=REGION))
        with patch.object(ec,"analyze",return_value=(dict(status="estimated",coverage=0),0,None,{})) as run:
            changed=dict(scope="selected",ids=[],local_only=False,force=True,options=dict(OPTIONS,cols=3))
            with self.assertRaises(ConflictError):
                self.run_job(**changed)
            with self.assertRaises(ConflictError):
                self.run_job(**changed,replace_checkpoint="changed-by-other-window")
            self.assertEqual(self.svc.effective.status(self.tid,self.sid)["checkpoint"]["token"],token)
            job=self.run_job(**changed,replace_checkpoint=token)
            self.assertFalse(job["resuming"])
            self.assertEqual(run.call_count,2)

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
        self.check_paused_blocks(force=False)

    @unittest.skipUnless(PREFIX,"需要 GDAL")
    def test_restart_forced_scene_with_partial_blocks(self):
        self.check_paused_blocks(force=True)

    def check_paused_blocks(self,force):
        import numpy as np
        run_gdal(self.root,PREFIX,BUILD,json.dumps(make_grid(self.region,5)))
        path=self.root/"test.tif"
        self.svc.catalog.import_path(self.tid,str(path))
        _,expected,_=cg.sample(self.grid,path,self.root,PREFIX,expected=self.scene)
        read_gdal=cg._gdal
        reads=[]
        def restart():
            self.svc.effective=ec.EffectiveAnalysis(self.svc)
            return self.run_job(force=force)
        def gdal(folder,prefix,**kw):
            data=read_gdal(folder,prefix,**kw)
            if "level" in kw:
                reads.append(np.load(folder/"indices.npy").shape[1])
                if len(reads)==1:
                    engine=self.svc.effective
                    engine.request(self.tid,self.sid,dict(stop=engine.status(self.tid,self.sid)["id"]))
            return data
        # 人为把一次读取切在第二块中，不能将半块误记为已完成。
        with patch.object(cg,"_gdal",side_effect=gdal),patch.object(cg,"READ_LIMIT",5000):
            job=self.run_job(options=OPTIONS,force=force)
            self.assertTrue(job["stopped"])
            self.assertEqual(reads,[5000])
            tiles=self.preview()["tiles"]
            self.assertEqual([t["known"] for t in tiles],[1,0,0,0])
            def pause_quality(*args):
                engine=self.svc.effective
                engine.request(self.tid,self.sid,dict(stop=engine.status(self.tid,self.sid)["id"]))
                engine._poll()
            with patch.object(ep.Session,"quality",side_effect=pause_quality):
                self.assertTrue(restart()["stopped"])
            self.assertEqual(sum(reads[1:]),self.grid.n-tiles[0]["cells"])
            self.assertTrue(all(t["partial"]==1 for t in self.preview()["tiles"]))
            saved_reads=len(reads)
            self.assertEqual(restart()["known"],1)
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

