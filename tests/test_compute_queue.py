"""Opt-in queue runs only in fresh temporary workbench stores."""
import tempfile
import sqlite3
from types import SimpleNamespace
from pathlib import Path
import time
import unittest
from unittest.mock import patch

from planetary_workbench import compute_queue as cq,compute_resources as res,compute_worker
from planetary_workbench.command_jobs import CommandJobs
from planetary_workbench.domain import ValidationError,ConflictError
from planetary_workbench.production import locked
from planetary_workbench.service import WorkbenchService
from test_production_rasters import AVAILABLE,PREFIX,prepare
import test_pipelines as recipes


HOST=dict(cpu=4,cores=[1,2,5,6],ram_mib=10240,available_mib=9200,disk_mib=50000,free_mib=40200,
          gpu=dict(name="GPU 0",total=6000,available=5000))
SPEC=dict(cpu=2,ram_mib=2048,scratch_mib=4096,gpu=False)


class Resources(unittest.TestCase):
    def test_stereo_outline_matches_form(self):
        from planetary_workbench.compute_engine import outline
        opts=dict(matching="asp_bm",bundle=True,
                  trial=dict(methods=["asp_bm","asp_mgm"],zone="center",width_m=256))
        plan=dict(options=opts,images=[dict(product_id="A"),dict(product_id="B")])
        text=outline("production",plan)
        for label in ("仅试匹配","区内中心","256 米","BM · 块匹配","MGM · 多方向匹配","自动双景相对平差"):
            self.assertIn(label,text)
        self.assertNotIn("asp_",text)
        del opts["trial"]
        opts["control_network"]=dict(version="abcd1234xyz")
        self.assertIn("控制网平差 · abcd1234",outline("production",plan))

    def test_slot_probe_honors_shared_work_and_leaves_no_claim(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            self.assertFalse(compute_worker.production_slot_busy(root,False))
            self.assertFalse((root/"production").exists())
            (root/"production").mkdir()
            with locked(root/"production"/"production.lock",shared=True):
                self.assertFalse(compute_worker.production_slot_busy(root,True))
                self.assertTrue(compute_worker.production_slot_busy(root,False))
            self.assertFalse(compute_worker.production_slot_busy(root,False))

    def test_device_mapping_uses_physical_uuid_and_rejects_driver_failures(self):
        import ctypes
        from planetary_workbench.cuda_visible import visible
        class Driver:
            def cuInit(self,flags):
                return 0
            def cuDeviceGetCount(self,out):
                out._obj.value=1
                return 0
            def cuDeviceGet(self,out,index):
                out._obj.value=index
                return 0
            def cuDeviceGetUuid_v2(self,buf,device):
                ctypes.memmove(buf,bytes(range(16)),16)
                return 0
        uuid="GPU-00010203-0405-0607-0809-0a0b0c0d0e0f"
        self.assertEqual(visible(Driver()),[uuid])
        driver=Driver()
        driver.cuDeviceGetUuid_v2=lambda *_:1
        with self.assertRaises(RuntimeError):
            visible(driver)
        self.addCleanup(res._visible_uuids.cache_clear)
        with patch.object(res.subprocess,"run",return_value=SimpleNamespace(stdout='["'+uuid+'"]')) as run:
            self.assertEqual(res._visible_uuids(0,"2","PCI_BUS_ID"),[uuid])
            self.assertEqual(run.call_args.kwargs["env"]["CUDA_VISIBLE_DEVICES"],"2")
            self.assertEqual(run.call_args.kwargs["env"]["CUDA_DEVICE_ORDER"],"PCI_BUS_ID")
            run.return_value.stdout='["duplicate","duplicate"]'
            self.assertEqual(res._visible_uuids(1,"1,2",None),[])

    def test_visible_cards_dynamic_assignment_and_manual_pin(self):
        uuids=["GPU-"+c*36 for c in "abc"]
        rows="\n".join(f"{i}, {u}, 8000, {7000+i}, {load}, CUDA {i}"
                       for i,(u,load) in enumerate(zip(uuids,(5,70,15))))
        self.addCleanup(res._gpus.cache_clear)
        with patch.object(res.Path,"is_file",return_value=True),patch.object(res,"_visible_uuids") as visible,patch.object(res.subprocess,"run",
                return_value=SimpleNamespace(stdout=rows)):
            self.assertEqual(res._gpus(0,"-1"),[])
            visible.return_value=[uuids[0]]
            self.assertEqual(len(res._gpus(0,"1,-1,2")),1)
            self.assertEqual(res._gpus(0,"1")[0]["index"],"0")
            visible.return_value=[]
            self.assertEqual(res._gpus(0,"2"),[])
            self.assertEqual(res._gpus(0,"GPU-aaa")[0]["index"],"0")
            visible.return_value=[uuids[1],uuids[2]]
            cards=res._gpus(1,"1,GPU-ccc")
        self.assertEqual([r["index"] for r in cards],["1","2"])
        host=dict(HOST,gpus=cards)
        config=dict(res.defaults(host),parallel=2,cpu=4,adaptive=True)
        spec=dict(SPEC,gpu=True)
        self.assertEqual(res.gpu_choice(spec,host,config,[])[0]["index"],"2")
        claimed=dict(resources=spec,gpu_index="2",gpu_uuid=uuids[2])
        res.card_status(host,config,[claimed])
        self.assertEqual([c["wait"] for c in host["gpus"]],["","等待显卡释放"])
        self.assertNotIn("wait",cards[0])
        self.assertEqual(res.gpu_choice(spec,host,config,[claimed])[0]["index"],"1")
        pin=res.reservation(dict(spec,gpu_index="2"),spec)
        self.assertTrue(res.device(pin,True,host,config,[claimed])["gpu"])
        self.assertIn("等待显卡",res.gpu_wait(pin,host,config,[claimed]))
        self.assertIn("不可见",res.gpu_wait(dict(spec,gpu_index="0"),host,config,[]))
        for value in ("-1","2,3",None,False):
            with self.assertRaises(ValidationError):
                res.reservation(dict(spec,gpu_index=value),spec)

    def test_old_node_approvals_never_dispatch_even_if_already_queued(self):
        db=sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory=sqlite3.Row
        cq.schema(db)
        dispatcher=compute_worker.Dispatcher(SimpleNamespace(svc=None,write=lambda:db))
        for resume,expected in ((False,"held"),(True,"interrupted")):
            info=dict(engine="production",token=str(resume),minimum=SPEC,shared=True)
            job=cq.create(db,"tmp",info,{},SPEC,1)
            cq.save(db,job,status="ready",remote=dict(protocol=3),resume=resume)
            self.assertIsNone(dispatcher.admit(HOST))
            item=cq.public(cq.entry(db,job["id"]))
            self.assertEqual(item["status"],expected)
            self.assertTrue(item["node_review"])
            self.assertIn("重新检查",item["message"])

    def test_queue_gpu_claims_and_history_admission_offline(self):
        db=sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory=sqlite3.Row
        cq.schema(db)
        dispatcher=compute_worker.Dispatcher(SimpleNamespace(svc=None,write=lambda:db))
        spec=dict(SPEC,gpu=True)
        host=dict(HOST,gpus=[dict(HOST["gpu"],index=str(i),load=i,selector=str(i)) for i in (2,1)])
        config=dict(res.defaults(host),parallel=2,cpu=4,adaptive=True)
        db.execute("INSERT INTO compute_limits VALUES(1,?)",(cq.pack(config),))
        plan=dict(engine="ASP",name="simple",sources=[dict(attrs=[1,1,1024])])
        info=dict(engine="command",profile=res.profile("command",plan),minimum=spec,shared=True)
        for i in range(2):
            job=cq.create(db,"tmp",dict(info,token=str(i)),{},spec,1)
            cq.save(db,job,status="ready")
        first,second=[dispatcher.admit(host) for _ in range(2)]
        self.assertEqual([cq.public(j)["gpu_index"] for j in (first,second)],["1","2"])
        self.assertEqual(res.command_environment(dict(compute=second["allocation"]),{})["CUDA_VISIBLE_DEVICES"],"2")
        with patch.object(compute_worker.engine,"inspect",return_value=("succeeded","ok",1,{})),\
             patch.object(compute_worker.time,"time",return_value=first["started_epoch"]+12):
            dispatcher.inspect(first)
        self.assertEqual(cq.history(db,info,spec)["elapsed_s"],12)
        self.assertIsNone(cq.history(db,info,SPEC))
        self.assertIsNone(cq.history(db,dict(info,profile="other"),spec))
        for d in (dict(attempts=2),dict(remote={"id":"remote"}),dict(resume=True)):
            cq.save(db,first,status="succeeded",elapsed_s=12,**(dict(attempts=1,resume=False,remote=None)|d))
            self.assertIsNone(cq.history(db,info,spec))
        cq.save(db,first,status="succeeded",elapsed_s=12,resume=False,peak_mib=4500)
        for i in (4,8):
            job=cq.create(db,"tmp",dict(info,token=str(i)),{},spec,1)
            cq.save(db,job,status="succeeded",attempts=1,elapsed_s=i,peak_mib=1000*i,allocation=first["allocation"])
        estimate=cq.history(db,info,spec)
        self.assertEqual((estimate["elapsed_s"],estimate["peak_mib"]),(8,8000))
        self.assertIn("历史内存峰值",res.assessment(spec,info,host,config,[second],estimate)[1])
        self.assertFalse(res.assessment(spec,info,host,config,[],estimate)[1])
        second["allocation"]["predicted_peak_mib"]=estimate["peak_mib"]
        self.assertIn("内存",res.assessment(spec,info,host,config,[second])[1])
        self.assertFalse(res.assessment(spec,info,host,dict(config,adaptive=False),[second])[1])

    def test_dynamic_load_avoids_busy_cores_and_keeps_limits(self):
        settings=res.configure(dict(res.defaults(HOST),cpu=4,parallel=2,adaptive=True),HOST)
        host=HOST|dict(core_load={1:95,2:98,5:3,6:10})
        self.assertEqual(res.allocate(SPEC,host,settings,[]),("",[5,6]))
        active=[dict(resources=SPEC,cores=[5,6],rss_mib=1024)]
        self.assertIn("动态调度",res.allocate(SPEC,host,settings,active)[0])
        quiet=HOST|dict(core_load={1:20,2:10,5:99,6:99})
        self.assertEqual(res.allocate(SPEC,quiet,settings,active),("",[2,1]))
        self.assertIn("磁盘",res.allocate(SPEC,quiet|dict(free_mib=1536),settings,active)[0])
        self.assertEqual(res.allocate(SPEC,HOST,settings,active),("",[1,2]))
        self.assertEqual(res.allocate(SPEC,host,settings|dict(adaptive=False),active),("",[1,2]))
        with self.assertRaises(ValidationError):
            res.configure(settings|dict(adaptive=1),HOST)

    def test_load_sampling_rejects_old_or_partial_counters(self):
        sampler=res.CpuSampler()
        def sample(t,user,idle):
            data=f"cpu 1 2 3 4\ncpu1 {user} 0 0 {idle} 0 0 0 0 {user} 0\ncpu2 x\n"
            with patch.object(res,"_read",return_value=data),patch.object(res.time,"monotonic",return_value=t):
                return sampler.sample([1,2])
        self.assertEqual(sample(0,100,100),{})
        self.assertEqual(sample(1,190,110),{1:90})
        self.assertEqual(sample(2,190,210),{1:36})
        self.assertEqual(sample(15,195,305),{})
        self.assertEqual(sample(16,0,0),{})

    def test_gpu_reservation_ignores_reused_calls_only(self):
        cached=[dict(engine="custom",params={"DEVICE":dev},yolo={},reuse={"run":"old"})
                for dev in ("cuda:0","auto")]
        call=dict(engine="custom",params={"DEVICE":"cpu"},yolo={})
        plan=dict(steps=[*cached,call],sources=[])
        self.assertEqual(res.gpu_mode("pipeline",plan),"none")
        self.assertFalse(res.suggest("pipeline",plan,HOST)["gpu"])
        for device,mode in (("auto","auto"),("cuda:0","required")):
            call["params"]["DEVICE"]=device
            self.assertEqual(res.gpu_mode("pipeline",plan),mode)

    def test_explicit_cuda_waits_while_auto_can_take_cpu(self):
        settings=res.defaults(HOST)
        available=dict(SPEC,gpu=True,vram_mib=4500)
        short=dict(HOST,gpu=dict(HOST["gpu"],available=1536))
        def yolo(device):
            return {"params":{"DEVICE":device},"yolo":{},"sources":[],"engine":"custom"}
        self.assertEqual(res.gpu_mode("command",yolo("auto")),"auto")
        mixed={"steps":[yolo("auto"),yolo("cuda:0")]}
        self.assertEqual(res.gpu_mode("pipeline",mixed),"required")
        self.assertFalse(res.suggest("command",yolo("cpu"),HOST)["gpu"])
        self.assertFalse(res.device(available,True,short,settings,[])["gpu"])
        self.assertTrue(res.device(available,False,short,settings,[])["gpu"])
        self.assertIn("显存",res.allocate(available,short,settings,[])[0])
        self.assertTrue(res.device(available,True,HOST,settings,[])["gpu"])
        self.assertFalse(res.device(available,True,HOST,settings,[dict(resources=available)])["gpu"])
        self.assertFalse(res.reservation(SPEC,available,True)["gpu"])
        with self.assertRaises(ValidationError):
            res.reservation(dict(available,vram_mib=-1),available)
        self.assertEqual(res.command_environment({"compute":dict(resources=SPEC)},{}),dict(CUDA_VISIBLE_DEVICES="-1"))
        self.assertEqual(res.command_environment({},{}),{})
        self.assertEqual(res.command_environment({"compute":dict(resources=available,gpu_index="1")},{}),dict(CUDA_VISIBLE_DEVICES="1"))
        jobs=[dict(resources=SPEC,cores=[1,2],rss_mib=7800)]
        self.assertIn("内存",res.allocate(SPEC,HOST,dict(settings,parallel=2,cpu=4),jobs)[0])

    def test_affinity_admission_and_unavailable_resources(self):
        config=res.configure(dict(res.defaults(HOST),parallel=3,cpu=4),HOST)
        active=[dict(resources=SPEC,cores=[1,5],rss_mib=600)]
        self.assertEqual(res.allocate(SPEC,HOST,config,active),("",[2,6]))
        for change,host,reason in [({"cpu":3},{},"CPU"),({"cpu":5},{},"CPU"),
                          ({"gpu":True},{"gpu":None},"CUDA"),({},dict(available_mib=2600),"内存"),
                          ({"ram_mib":6000},{},"内存"),({},dict(free_mib=8000),"磁盘")]:
            with self.subTest(change=change,host=host):
                self.assertIn(reason,res.allocate(SPEC|change,HOST|host,config,active)[0])
        spec=dict(SPEC,gpu=True)
        self.assertIn("显卡",res.allocate(spec,HOST,config,[dict(resources=spec,cores=[5])])[0])
        self.assertIn("停用",res.allocate(spec,HOST,dict(config,gpu=False),[])[0])
        with self.assertRaises(ValidationError):
            res.reservation(SPEC,spec)
        with self.assertRaises(ValidationError):
            res.reservation(dict(SPEC,scratch_mib=1),SPEC)
        for opts in (dict(parallel=0),dict(cpu=True),dict(gpu="0"),dict(ram_mib=12000),dict(disk_keep_mib=2)):
            with self.assertRaises(ValidationError):
                res.configure(dict(config,**opts),HOST)


class QueueControls(unittest.TestCase):
    """Real transactions, simulated hardware and no dispatcher."""
    def setUp(self):
        root=tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        svc=WorkbenchService(Path(root.name)/"state")
        self.q=svc.compute
        self.task=svc.store.create_task(dict(name="当前任务"))
        self.tid=self.task["id"]
        self.other=svc.store.create_task(dict(name="另一任务"))["id"]
        # 实际探测每次返回新字典。队列会在字典上补充各显卡的实时等待原因。
        capacity=patch.object(res,"capacity",side_effect=lambda *_: dict(HOST))
        capacity.start()
        self.addCleanup(capacity.stop)
        dispatcher=patch.object(self.q,"ensure")
        self.ensure=dispatcher.start()
        self.addCleanup(dispatcher.stop)

    def test_batch_dem_quote_and_fusion_share_a_single_held_order(self):
        from planetary_workbench import compute_chain as chain
        ref=dict(id="camera",version="v1",run_id="network",solution_sha256="digest")
        opts=dict(mode="dem",pairs=[dict(left="a",right="b"),dict(left="b",right="c")],
                  camera_solution=ref,matching="asp_mgm",output_scope="images",resolution_m=5)
        snap=dict(task_id=self.tid,revision=self.task["revision"],options=opts,title="两对 DEM",
                  images=[dict(id=k,size=4096) for k in "abc"],steps=[dict(kind="stereo"),dict(kind="dem")],
                  grids=dict(output=dict(width=80,height=96,resolution_m=5)),
                  camera_solution=dict(binding=ref),budget=dict(estimated_bytes=1024**3))
        body=dict(engine="production",payload=dict(options=opts,hash="dem"),fuse_dem=True)
        plan=dict(snapshot=snap,hash="dem",runnable=True)
        self.enterContext(patch.object(self.q.svc.production,"plan",return_value=plan))
        env=self.enterContext(patch.object(chain,"stamp",return_value="runtime-1"))
        def quote():
            return self.q.request(self.tid,"quote",body)
        q=quote()
        route=q["fusion"]["chain"]
        self.assertEqual(route["initial_modes"],[chain.DEM])
        self.assertEqual(route["output_shape"],[80,96])
        self.assertEqual(route["stages"][0]["settings"]["min_points"],1)
        self.assertIn("按影像范围输出",q["info"]["summary"])
        self.assertNotIn("_fusion",q["info"])
        for change in [dict(camera_solution=None),dict(pair_mode="local"),dict(pairs=opts["pairs"][:1]),dict(trial={})]:
            with self.subTest(change=change),patch.dict(snap,options=opts|change),self.assertRaises(ValidationError):
                quote()
        with patch.dict(snap,camera_solution=dict(binding=ref|dict(version="v2"))),self.assertRaises(ValidationError):
            quote()
        adding=body|dict(priority=1,resources=q["info"]["minimum"])
        with self.assertRaises(ValidationError):
            self.q.add(self.tid,adding)
        adding["fusion_hash"]=q["fusion"]["hash"]
        env.return_value="runtime-2"
        with self.assertRaises(ConflictError):
            self.q.add(self.tid,adding)
        self.assertEqual(self.q.status(self.tid)["items"],[])
        env.return_value="runtime-1"
        job=self.q.request(self.tid,"add",adding)
        self.assertEqual(job["status"],"held")
        self.assertEqual(job["chain"],route)
        self.assertEqual(self.q.detail(self.tid,{"id":job["id"]})["settings"],dict(options=opts))
        self.assertEqual(len(self.q.status(self.tid)["items"]),1)
        with self.assertRaises(ConflictError):
            self.q.add(self.tid,adding)
        with self.assertRaises(ConflictError):
            cq.approved(job,None)
        cq.approved(job,None,job["chain_approval"])
        self.ensure.assert_not_called()

    def test_finished_trial_without_hits_requires_different_settings(self):
        info=dict(engine="production",token="tested",steps=4,trial=True,minimum=SPEC,revision=self.task["revision"])
        with self.q.write() as db:
            job=cq.create(db,self.tid,info,{},SPEC,1)
            cq.save(db,job,status="failed",run_id="a"*32,completed=4)
            self.assertTrue(cq.public(job)["trial_finished"])
        with self.assertRaisesRegex(ConflictError,"窗口"):
            self.q.update(self.tid,dict(id=job["id"],action="retry"))
        self.ensure.assert_not_called()
        # An execution failure before all methods finish must remain resumable.
        with self.q.write() as db:cq.save(db,job,completed=2)
        self.assertFalse(cq.public(job).get("trial_finished"))
        self.q.update(self.tid,dict(id=job["id"],action="retry"))
        self.ensure.assert_called_once()

    def test_global_settings_reject_stale_editor_without_losing_new_limit(self):
        first=self.q.request(self.tid,"limits",{})["config"]
        second=self.q.request(self.other,"limits",{})["config"]
        self.ensure.assert_not_called()
        self.assertEqual(first,second)
        updated=self.q.request(self.tid,"configure",dict(first,cpu=3,expected=first))
        self.assertNotIn("expected",updated)
        self.assertEqual(updated["cpu"],3)
        for stale in (second,None,{}):
            with self.assertRaises(ConflictError):
                self.q.request(self.other,"configure",dict(second,ram_mib=6144,expected=stale))
        self.ensure.assert_called_once()
        fresh=self.q.request(self.other,"limits",{})["config"]
        self.assertEqual(fresh,updated)
        self.q.request(self.other,"configure",dict(fresh,ram_mib=6144,expected=fresh))
        self.assertEqual(self.q.status(self.tid)["config"],dict(updated,ram_mib=6144))
        with self.assertRaises(ValidationError):
            self.q.request(self.tid,"configure",dict(fresh,cpu=0,expected=fresh))
        # The existing unguarded API remains usable by older clients.
        self.assertEqual(self.q.configure(self.tid,first),first)

    def test_batch_validates_entire_confirmed_set_and_excludes_new_arrivals(self):
        def add(task,token,state,**extra):
            info=dict(engine="command",token=token,minimum=SPEC,revision=self.task["revision"])
            with self.q.write() as db:
                job=cq.create(db,task,info,{},SPEC,1)
                cq.save(db,job,status=state,**extra)
                return job["id"]

        def states():
            return {job["id"]:job["status"] for job in self.q.status(self.tid)["items"]}

        west=add(self.tid,"west","ready")
        east=add(self.tid,"east","ready")
        confirmed=dict(action="hold",ids=[west,east])
        other=add(self.other,"south","ready")
        late=add(self.tid,"late","ready")
        review=add(self.tid,"review","held",manual_review=True)
        with self.assertRaises(ValidationError):
            self.q.batch(self.tid,dict(action="hold",ids=[west,other]))
        self.q.update(self.tid,dict(id=east,action="hold"))
        with self.assertRaises(ConflictError):
            self.q.batch(self.tid,confirmed)
        self.assertEqual(states()[west],"ready")
        self.q.batch(self.tid,dict(action="hold",ids=[west]))
        with self.assertRaises(ConflictError):
            self.q.batch(self.tid,dict(action="start",ids=[west,east,review]))
        self.assertEqual(states(),{west:"held",east:"held",late:"ready",review:"held"})
        self.q.batch(self.tid,dict(action="start",ids=[west,east]))
        self.assertEqual(states(),{west:"ready",east:"ready",late:"ready",review:"held"})


class QueueBase(unittest.TestCase):
    def add(self,kind,payload,level=1):
        data=dict(engine=kind,payload=payload)
        spec=self.q.quote(self.tid,data)["info"]["minimum"]
        return self.q.add(self.tid,dict(data,priority=level,resources=spec))

    def update(self,job,op,**kw):
        return self.q.update(self.tid,dict(id=job["id"],action=op,**kw))

    def wait_status(self,job,*choices,timeout=30):
        end=time.monotonic()+timeout
        while time.monotonic()<end:
            with self.q.store.connection() as db:
                item=cq.entry(db,job["id"])
                if item["status"] in choices:
                    return item
            time.sleep(.1)
        path=self.q.root/"dispatch.log"
        self.fail((choices,item["status"],item["message"],path.read_text()[-1000:] if path.is_file() else None))

    def drained(self):
        with locked(self.q.root/"dispatch.lock",grace=5):
            pass


@unittest.skipUnless(AVAILABLE and PREFIX,"requires GDAL")
class RasterQueue(QueueBase):
    def setUp(self):
        d=tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.svc,self.tid,self.ids=prepare(Path(d.name),PREFIX)
        self.q=self.svc.compute
        self.other=self.svc.store.create_task(dict(name="另一个任务"))["id"]

    def payload(self,method="mean"):
        opts=dict(mode="mosaic",image_ids=self.ids,blend=method,resolution_m=30,confirm_ortho=True)
        return dict(options=opts,hash=self.svc.production.plan(self.tid,opts)["hash"])

    def test_busy_direct_run_preserves_queue_until_slot_released(self):
        from planetary_workbench.domain import ProductionBusyError
        payload=self.payload()
        folder=self.svc.production._task_folder(self.tid,True)
        loop=compute_worker.Dispatcher(self.q)
        with locked(folder.parent/"production.lock"):
            with self.assertRaises(ProductionBusyError):
                self.svc.production.start(self.tid,payload)
            self.assertEqual(list(folder.iterdir()),[])
            job=self.add("production",payload)
            with patch.object(self.q,"ensure"):
                self.update(job,"start")
            for _ in range(2):
                self.assertIsNone(loop.admit(HOST))
            with self.q.store.connection() as db:
                row=cq.entry(db,job["id"])
            self.assertEqual((row["status"],row["attempts"],row.get("run_id")),("ready",0,None))
            self.assertIn("自动调度",row["message"])
        self.assertEqual(loop.admit(HOST)["status"],"starting")
        with patch.object(self.svc.production,"plan",side_effect=BlockingIOError):
            with self.assertRaises(ConflictError) as exc:
                self.svc.production.start(self.tid,payload)
            self.assertNotIsInstance(exc.exception,ProductionBusyError)

    def test_hold_duplicate_priority_guard_and_version(self):
        payload=self.payload()
        item=self.add("production",payload)
        self.assertEqual(item["status"],"held")
        with self.assertRaises(ConflictError):
            self.add("production",payload)
        with self.assertRaises(ValidationError):
            self.q.update(self.other,dict(id=item["id"],action="start"))
        with self.assertRaises(ValidationError):
            self.q.quote(self.tid,dict(engine="production",payload=payload,argv=["x"]))
        with self.assertRaises(ValidationError):
            self.q.quote(self.tid,dict(engine="other",payload=payload))
        with self.assertRaises(ConflictError):
            self.q.quote(self.tid,dict(engine="production",payload=dict(payload,hash="0"*64)))
        with patch.object(self.q,"ensure"):
            self.update(item,"edit",priority=2,resources=item["resources"])
            self.update(item,"start")
            with self.q.store.connection() as db:
                self.assertTrue(cq.pending(db,self.tid))
            with self.assertRaises(ConflictError):
                self.update(item,"remove")
            with self.assertRaises(ConflictError):
                with self.svc.task_delete._guard(self.tid):
                    self.fail()
            self.update(item,"hold")
        with self.q.store.connection() as db:
            db.execute("UPDATE tasks SET revision=revision+1 WHERE id=?",(self.tid,))
        with self.assertRaises(ConflictError):
            self.update(item,"start")
        self.update(item,"remove")
        self.assertEqual(self.svc.production.list(self.tid)["items"],[])
        self.assertEqual(self.q.status(self.tid)["items"],[])

    def test_real_parallel_rasters_priority_and_restart(self):
        config=self.q.status(self.tid)["config"]
        if config["cpu"]<4 or config["ram_mib"]<4096:
            self.skipTest("requires four available cores")
        self.q.configure(self.tid,dict(config,parallel=2))
        low=self.add("production",self.payload(),0)
        high=self.add("production",self.payload("first"),2)
        with patch.object(self.q,"ensure"):
            self.q.batch(self.tid,dict(action="start",ids=[low["id"],high["id"]]))
        reopened=WorkbenchService(self.q.root)
        reopened.compute.ensure()
        reopened.compute.ensure()
        a=self.wait_status(high,"succeeded","failed","interrupted","stale")
        b=self.wait_status(low,"succeeded","failed","interrupted","stale")
        self.drained()
        for job in (a,b):
            self.assertEqual(job["status"],"succeeded",job)
            self.assertEqual(job["attempts"],1)
            run=self.svc.production.detail(self.tid,job["run_id"])
            self.assertFalse(run["invalid_steps"])
            self.assertEqual(run["completed"][0]["result"]["raster"]["coverage_percent"],100)
        self.assertLess(a["started_at"],b["started_at"])
        self.assertFalse(set(a["allocation"]["cores"])&set(b["allocation"]["cores"]))
        self.assertEqual(len(self.svc.production.list(self.tid)["items"]),2)
        self.update(low,"remove")
        self.assertEqual(len(self.svc.production.list(self.tid)["items"]),2)

    def test_resource_pressure_and_scoped_admission(self):
        config=dict(res.defaults(HOST),parallel=2,cpu=4,ram_keep_mib=768,protect=True)
        self.assertIsNone(res.protection(dict(engine="pipeline"),config))
        self.assertIsNone(res.protection(dict(engine="production",remote={"transport":"isolated"}),config))
        self.assertIsNone(res.protection(dict(engine="production"),dict(config,protect=False)))
        old={k:v for k,v in config.items() if k not in ("protect","ram_keep_mib")}
        with self.q.write() as db:
            db.execute("INSERT INTO compute_limits VALUES(1,?)",(cq.pack(old),))
            self.assertFalse(cq.settings(db,HOST)["protect"])
            self.assertEqual(cq.settings(db,HOST)["ram_keep_mib"],512)
        for bad in (dict(protect=1),dict(ram_keep_mib=0),dict(ram_keep_mib=HOST["ram_mib"])):
            with self.assertRaises(ValidationError):
                res.configure(config|bad,HOST)
        job1=self.add("production",self.payload(),0)
        job2=self.add("production",self.payload("first"),2)
        loop=compute_worker.Dispatcher(self.q)
        with patch.object(res,"capacity",side_effect=lambda *_: dict(HOST)),patch.object(self.q,"ensure"):
            self.q.configure(self.tid,config)
            self.update(job1,"start")
            self.update(job2,"start")
            for item in (job2,job1):
                active=loop.admit(HOST)
                self.assertEqual(active["id"],item["id"])
                self.assertEqual(active["allocation"]["guard"],dict(memory=768,disk=2048))
                with self.q.write() as db:
                    cq.save(db,active,status="running")
            quote=self.q.quote(self.tid,dict(engine="production",payload=self.payload()))
            self.assertIn("同时运行数",quote["wait"])
        def sample(at,**overrides):
            with patch.object(compute_worker.time,"monotonic",return_value=at):
                loop.protect(dict(HOST,**overrides))
        def get(item):
            with self.q.store.connection() as db:
                return cq.entry(db,item["id"])
        # A transient dip, a gap in sampling and a shortage of a different
        # resource must not count towards the same sustained shortage.
        sample(0,free_mib=500)
        sample(1)
        sample(2,available_mib=767)
        sample(12,available_mib=767)
        sample(14,available_mib=767)
        sample(16,available_mib=767)
        sample(18,free_mib=1400)
        sample(20,free_mib=1400)
        sample(22,free_mib=1792)
        self.assertFalse(get(job1)["request"])
        sample(23,free_mib=1792,available_mib=767)
        pending=get(job1)
        self.assertEqual(pending["request"],"pause")
        self.assertEqual(pending["pressure"]["shortage"],{"disk":{"available":1792,"minimum":2048}})
        for i in range(24,33):
            sample(i,free_mib=1024)
        self.assertFalse(get(job2)["request"])
        with patch.object(self.q,"ensure"):
            self.update(job1,"cancel")
        self.assertEqual(get(job1)["request"],"cancel")

    def test_pause_at_chain_boundary_keeps_recheck_available(self):
        loop=compute_worker.Dispatcher(self.q)
        job=self.add("production",self.payload())
        with patch.object(self.q,"ensure"):
            self.update(job,"start")
            claimed=loop.admit(HOST)
            with self.q.write() as db:
                cq.save(db,claimed,status="running",chain={"stages":[{}]})
            self.update(job,"pause")
            with self.q.store.connection() as db:
                current=cq.entry(db,job["id"])
            with patch.object(compute_worker.engine,"inspect",return_value=(
                    "succeeded","完成",1,current["allocation"])):
                loop.inspect(current)
            row=self.wait_status(job,"blocked",timeout=1)
            self.assertFalse(row.get("successor"))
            self.assertEqual(self.update(job,"continue")["status"],"linking")

    def test_waiting_for_pause_keeps_activity_visible_and_sends_once(self):
        job=self.add("production",self.payload())
        loop=compute_worker.Dispatcher(self.q)
        with patch.object(self.q,"ensure"):
            self.update(job,"start")
            claimed=loop.admit(HOST)
            self.update(job,"pause")
            with self.q.store.connection() as db:
                row=cq.entry(db,job["id"])
        slot=claimed["allocation"]
        with patch.object(compute_worker.engine,"inspect",side_effect=[
                ("running","第 2 对 · 密集匹配",1,slot), ("running","保存断点",1,slot),
                ("paused","已暂停",1,slot)]),patch.object(compute_worker.engine,"stop") as stop:
            for stage in ("第 2 对 · 密集匹配","保存断点","已暂停"):
                loop.inspect(row)
                with self.q.store.connection() as db:
                    row=cq.entry(db,job["id"])
                self.assertIn(stage,row["message"])
                if stage!="已暂停":
                    self.assertIn("已请求暂停",row["message"])
            stop.assert_called_once()
        self.assertIsNone(row["request"])

    def test_claim_before_worker_loss_is_not_double_scheduled(self):
        job=self.add("production",self.payload())
        loop=compute_worker.Dispatcher(self.q)
        with patch.object(self.q,"ensure"):
            self.update(job,"start")
        claimed=loop.admit(HOST)
        self.assertEqual(claimed["status"],"starting")
        self.assertFalse(loop.tick())
        result=self.wait_status(job,"interrupted")
        self.assertIsNone(result["run_id"])
        with patch.object(res,"capacity",return_value=dict(HOST,free_mib=1)) as host:
            blocked=self.q.status(self.tid)["items"][0]
            self.assertIn("磁盘不足",blocked["recovery"]["wait"])
            self.assertTrue(blocked["recovery"]["check_disk"])
            self.assertEqual(blocked["recovery"]["disk_deficit_mib"],blocked["resources"]["scratch_mib"]+2047)
            # status adds a per-request GPU summary. Keep the common host snapshot unchanged.
            host.return_value=dict(HOST)
            ready=self.q.status(self.tid)["items"][0]
            self.assertEqual(ready["status"],"interrupted")
            self.assertFalse(ready["recovery"]["check_disk"])
            self.assertFalse(ready["recovery"]["wait"])


@unittest.skipIf(CommandJobs.disabled_reason(),"command isolation unavailable")
class PipelineQueue(QueueBase):
    def setUp(self):
        self.f=recipes.PipelineRoutes()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.svc=self.f.service
        self.q=self.svc.compute
        self.tid=self.f.tid
        self.id=self.f.image("input.cub")

    def recipe(self,sample):
        f=self.f
        raw=dict(recipe=recipes.recipe(f.first,recipes.crop(recipes.previous(),sample)),ids=[self.id])
        return dict(raw,token=f.call("pipelines/preview",raw)["token"])

    def test_pipeline_pause_rechecks_saved_steps(self):
        f=self.f
        f.tool.write_text(f.tool.read_text().replace('if sample == "71":',
            'if sample == "71" and not Path(__file__).with_name("ready").exists():'))
        job=self.add("pipeline",self.recipe("71"))
        self.update(job,"start")
        live=self.wait_status(job,"running","failed","stale")
        self.assertEqual(live["status"],"running",live)
        f.wait(dict(id=live["run_id"]),"crop-71")
        self.update(job,"pause")
        paused=self.wait_status(job,"paused","failed","succeeded")
        self.assertEqual(paused["status"],"paused",paused)
        self.assertEqual(paused["completed"],1)
        steps=self.q.detail(self.tid,dict(id=job["id"]))["saved_steps"]
        self.assertEqual([s["label"] for s in steps],f.jobs.history(self.tid)[0]["step_names"][:1])
        f.tool.with_name("ready").touch()
        self.update(job,"retry")
        end=self.wait_status(job,"succeeded","failed","interrupted")
        self.drained()
        self.assertEqual((end["run_id"],end["status"]),(paused["run_id"],"succeeded"),end)
        self.assertEqual(f.jobs.history(self.tid)[0]["reused_steps"],1)

    def test_stale_command_and_later_success(self):
        body=dict(name="crop",params=dict(FROM=self.id,TO="ok.cub",SAMPLE="4"))
        data=dict(body,token=self.svc.commands.preview(self.tid,body)["token"])
        cmd=self.add("command",data)
        self.f.tool.write_text(self.f.tool.read_text()+"\n")
        self.update(cmd,"start")
        self.wait_status(cmd,"stale")
        self.assertFalse(self.svc.commands.history(self.tid))
        data.update(token=self.svc.commands.preview(self.tid,body)["token"])
        fresh=self.add("command",data)
        self.update(fresh,"start")
        end=self.wait_status(fresh,"succeeded","failed","interrupted")
        self.drained()
        self.assertEqual(end["status"],"succeeded",end)
        self.assertEqual(len(self.svc.commands.history(self.tid)),1)
