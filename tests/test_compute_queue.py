"""Opt-in queue runs only in fresh temporary workbench stores."""
import tempfile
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
        with patch.object(res,"capacity",return_value=HOST),patch.object(self.q,"ensure"):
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
