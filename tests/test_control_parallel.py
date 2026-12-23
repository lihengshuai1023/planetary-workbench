"""Ordered results, incremental caching and cancellation of guided edges."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from planetary_workbench import control_ground as ground, control_parallel as pairs
from planetary_workbench import compute_resources as resources, compute_queue
from planetary_workbench.domain import ValidationError


class Stopped(Exception):
    pass


class Scheduling(unittest.TestCase):
    def test_invalid_and_legacy_input(self):
        for value in (None,0,5,2.5,True,"2"):
            with self.assertRaises(ValidationError):
                pairs.limit(value)
        with self.assertRaisesRegex(ValidationError,"同时匹配"):
            ground.plan(None,{},dict(parallel=5),[],{})
        self.assertEqual(pairs.limit(1),1)
        self.assertEqual(pairs.limit(4),4)
        self.assertEqual(pairs.admitted(None,1),1)

    def test_availability_and_reservations(self):
        host=dict(cpu=12,cores=list(range(12)),ram_mib=32768,available_mib=17000,free_mib=6144)
        budget=resources.defaults(host)
        occupied=[]
        with TemporaryDirectory() as tmp, patch.object(resources,"capacity",return_value=host):
            root=Path(tmp)
            self.assertEqual(pairs.admitted(root,4),1)
            self.assertFalse((root/"workbench.sqlite3").exists())
            (root/"workbench.sqlite3").touch()
            with patch.object(compute_queue,"settings",return_value=budget), \
                    patch.object(compute_queue,"active_jobs",return_value=occupied):
                self.assertEqual(pairs.admitted(root,4),4)
                host["available_mib"]=7200
                self.assertEqual(pairs.admitted(root,4),3)
                budget["cpu"]=2
                self.assertEqual(pairs.admitted(root,4),2)
                host["free_mib"]=1024
                self.assertEqual(pairs.admitted(root,4),1)
                host["free_mib"]=6144
                occupied.append(dict(resources=dict(ram_mib=256,cpu=1,scratch_mib=10),cores=[0]))
                self.assertEqual(pairs.admitted(root,4),1)

    def test_cancellation_drains_live_workers_and_never_dispatches_third(self):
        arrived = Barrier(2,timeout=4)
        stop, waiting, cleaned = Event(), Event(), Event()
        started, saved = [], []
        def poll():
            if stop.is_set():
                raise Stopped()
        def execute(n, check):
            started.append(n)
            arrived.wait()
            if n==1:
                return "saved"
            try:
                waiting.set()
                self.assertTrue(stop.wait(4))
                check()
            finally:
                cleaned.set()
        def commit(n,value):
            self.assertTrue(waiting.wait(4))
            saved.append((n,value))
            stop.set()
        with patch.object(pairs,"admitted",return_value=2), self.assertRaises(Stopped):
            pairs.schedule(None,[1,2,3,4],2,execute,commit,poll,lambda _:None)
        self.assertEqual(sorted(started),[1,2])
        self.assertEqual(saved,[(1,"saved")])
        self.assertTrue(cleaned.is_set())

    def test_resource_downgrade(self):
        seen=[]
        with patch.object(pairs,"admitted",side_effect=[2,1,1,1]):
            pairs.schedule(None,[1,2,3,4],2,lambda n,check:n,lambda a,b:None,
                           lambda:None,seen.append)
        self.assertEqual(seen[0],[1,2])
        self.assertEqual(seen[-1],[4])
        self.assertTrue(all(len(group)==1 for group in seen[1:]))


class Checkpoints(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.run=self.root/"control"/"one"/"new"
        self.run.mkdir(parents=True)
        self.source=dict(run="orthos",options={"seed":0},terrain={},ortho=list(range(4)),
                         runtime=dict(prefix=str(self.root),data=None),algorithm="v1",hints={})
        self.order=[(0,1),(1,3),(2,3)]
        self.runtime=SimpleNamespace(work=self.run,config=self.source["runtime"])
        self.observed=[]

    def attempt(self,label,workers,callback,prior=None):
        cache=self.run/label
        cache.mkdir()
        with patch.object(ground,"_optics",side_effect=callback), \
                patch.object(pairs,"admitted",return_value=workers):
            sources=[(prior,None)] if prior else []
            return ground._match_pairs(self.run,cache,sources,self.source,self.runtime,
                self.order,set(),workers,lambda:None,lambda i,t:None,
                lambda n,k:self.observed.append((n,k)))

    def test_stable_order_isolation_failure_retry_and_corrupt_cache(self):
        folders=set()
        barrier=Barrier(2,timeout=4)
        received=Event()
        def process(runtime,request,tag):
            folders.add(runtime.work)
            here=runtime.work/"optical.json"
            here.write_text(tag)
            if tag!="pair-2-3":
                barrier.wait()
            self.assertEqual(here.read_text(),tag)
            if tag=="pair-0-1":
                self.assertTrue(received.wait(4))
            if tag=="pair-2-3":
                received.set()
                raise ValidationError("missing support")
            return dict(points=[request["views"]])
        out,hits,failed=self.attempt("first",2,process)
        self.assertEqual(len(folders),3)
        self.assertTrue(all(not p.exists() for p in folders))
        self.assertEqual(list(out),self.order)
        self.assertEqual(hits,[])
        self.assertEqual(failed,[[2,3]])
        self.assertEqual(out[2,3]["failure"],"missing support")
        self.assertFalse((self.run/"first/pair-2-3.json").exists())
        calls=[]
        def retry(runtime,request,tag):
            calls.append(tag)
            return dict(points=[request["views"]])
        second,hits,failed=self.attempt("second",1,retry,self.run/"first")
        self.assertEqual((len(hits),failed,calls),(2,[],["pair-2-3"]))
        self.assertIn((2,1),self.observed)
        (self.run/"second/pair-0-1.json").write_text('{"broken":true}')
        calls.clear()
        third,hits,failed=self.attempt("third",3,retry,self.run/"second")
        self.assertEqual((len(hits),failed,calls),(2,[],["pair-0-1"]))
        self.assertEqual(second,third)
        fourth,hits,failed=self.attempt("fourth",3,None,self.run/"third")
        self.assertEqual((len(hits),failed,fourth),(3,[],third))
        self.assertEqual(self.observed[-1],(3,0))


class RetryLineage(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.task=Path(tmp.name)/"control"/"t"
        self.task.mkdir(parents=True)
        self.test_plan=dict(task_id="t",images=[dict(id="i",path="m.cub")],
                            schedule=dict(count=2),guided=dict(run="origin"))
        self.run=self.task/("e"*32)

    def parent(self,key,prior=None,**changes):
        from planetary_workbench.auditstate import atomic_json,fingerprint
        path=self.task/(key*32)
        path.mkdir()
        plan=dict(self.test_plan,id=path.name)
        if prior:
            plan.update(resume_from=prior.name)
        state=dict(task_id="t",id=path.name,status="cancelled",guided="origin",
                   resumable=True,plan_sha256=fingerprint(plan))
        state.update(changes)
        atomic_json(path/"plan.json",plan)
        atomic_json(path/"state.json",state)
        return path

    def sources(self,path):
        from planetary_workbench import control_cache
        config=dict(self.test_plan,id=self.run.name,resume_from=path.name)
        return control_cache.restart_sources(self.run,config,lambda:None)

    def test_skip_missing_middle_and_stop_on_fingerprint_change(self):
        from planetary_workbench.auditstate import atomic_json
        from planetary_workbench.production import document
        first=self.parent("a")
        (first/"cache").mkdir()
        second=self.parent("b",first)
        third=self.parent("c",second,status="interrupted")
        (third/"cache").mkdir()
        self.assertEqual(self.sources(third),[(third/"cache",None),(first/"cache",None)])
        atomic_json(second/"plan.json",dict(document(second/"plan.json"),resume_from=third.name))
        self.assertEqual(self.sources(third),[(third/"cache",None)])

    def test_no_unindexed_cache_of_completed_parent_or_unrelated_plan(self):
        finished=self.parent("a",status="succeeded",resumable=False)
        (finished/"cache").mkdir()
        parent=self.parent("b",finished)
        self.assertEqual(self.sources(parent),[])
        (parent/"cache").mkdir()
        self.test_plan.update(images=[dict(id="j",path="new.cub")])
        self.assertEqual(self.sources(parent),[])

    def test_finished_parent_requires_designated_supplement_and_index(self):
        from planetary_workbench import control_cache
        parent=self.parent("a",status="succeeded",resumable=False)
        fake={"pair-1-2.json":"1"*64}
        with patch.object(control_cache,"available",return_value=fake):
            self.assertEqual(self.sources(parent),[])
            self.test_plan["schedule"]["supplement"]=dict(parent=parent.name)
            second=self.parent("c",parent)
            self.assertEqual(self.sources(second),[(parent/"cache",fake)])

    def test_strict_history_ids_and_retry_cycles(self):
        good=self.parent("a",self.task/("b"*32))
        stale=self.parent("b",good)
        (stale/"cache").mkdir()
        self.assertEqual(self.sources(good),[(stale/"cache",None)])
        self.assertEqual(self.sources(self.task/"bad-id"),[])

    def test_stop_note_only_counts_candidate_files(self):
        from planetary_workbench import control_cache
        path=self.parent("a")/"cache"
        path.mkdir()
        (path/"pair-1-2.json").write_text("incomplete")
        (path/"pair-3-1.json").write_text("bad-key")
        (path/"pair-2-3.json").symlink_to("pair-1-2.json")
        msg=control_cache.restart_note(path.parent,dict(guided="a",resumable=True))
        self.assertIn("1 对匹配缓存待核对",msg)
        self.assertIn("断点续算",msg)
