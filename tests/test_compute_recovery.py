"""Queue races in a temporary SQLite store. No subprocess, node or real engine."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from planetary_workbench import compute_queue as cq, compute_worker as worker, node_client, node_contract
from planetary_workbench.auditstate import fingerprint
from planetary_workbench.domain import ConflictError, ValidationError
from planetary_workbench.store import TaskStore

HOST=dict(cpu=4,cores=[1,2,5,6],ram_mib=10240,available_mib=9200,disk_mib=50000,free_mib=40200,gpu=None)
SPEC=dict(cpu=2,ram_mib=2048,scratch_mib=4096,gpu=False)


class QueueRecovery(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root=Path(temp.name)
        self.svc=SimpleNamespace(store=TaskStore(root/"state"),commands=Mock(),production=Mock())
        self.q=cq.ComputeQueue(self.svc)
        self.q.ensure=Mock()
        self.loop=worker.Dispatcher(self.q)
        self.task=self.q.store.create_task(dict(name="西区"))
        self.tid=self.task["id"]
        self.rid="1"*32
        self.path=root/self.tid/self.rid
        self.path.mkdir(parents=True)
        self.svc.commands._run.return_value=self.svc.production._run.return_value=self.path

    def seed(self,kind="pipeline",*,first=False,remote=None):
        info=dict(token="token",minimum=SPEC,revision=self.task["revision"],engine=kind,shared=True,steps=3)
        payload=dict(hash="token") if kind=="production" else dict(token="token")
        with self.q.write() as db:
            job=cq.create(db,self.tid,info,payload,SPEC,1)
            self.key=job["id"]
            if not first:
                self.old=dict(id=self.key,ticket="original",run=self.rid,resources=SPEC,cores=[1,2])
                cq.save(db,job,status="paused",run_id=self.rid,allocation=self.old,attempts=1,completed=1,remote=remote)
                self.write_state(id=self.rid,task_id=self.tid,status="paused",compute=self.old,plan_hash="token",
                                 hash="token",step_names=["校正","配准","检查"],completed_steps=1,completed=[{"id":"a"}])
        approval=cq.public(job).get("node_approval")
        self.update("start" if first else "retry",node_approval=approval)
        return self.loop.admit(HOST)

    def write_state(self,**changes):
        self.state={**getattr(self,"state",{}),**changes}
        (self.path/"state.json").write_text(json.dumps(self.state))

    def update(self,action,**extra):
        return self.q.update(self.tid,dict(id=self.key,action=action,**extra))

    def row(self):
        with self.q.store.connection() as db:
            return cq.entry(db,self.key)

    def check_saved(self,status):
        row=self.row()
        self.assertEqual((row["status"],row["run_id"],row["allocation"]),(status,self.rid,self.old))
        self.assertNotIn("prior_allocation",row)
        detail=self.q.detail(self.tid,dict(id=self.key))
        self.assertEqual(detail["saved_steps"],[dict(label="校正")])

    def test_claim_lost_before_first_start_still_requires_manual_retry(self):
        claim=self.seed(first=True)
        self.svc.commands._run.side_effect=KeyError("未启动")
        worker.Dispatcher(self.q).inspect(claim)
        self.assertEqual(self.row()["status"],"interrupted")
        self.assertIsNone(self.row()["run_id"])
        self.assertIsNone(self.loop.admit(HOST))

    def test_live_command_keeps_cancel_and_reservation_when_state_disappears(self):
        claim=self.seed("command",first=True)
        self.path=self.path.with_name(claim["run_id"])
        self.path.mkdir()
        self.svc.commands._run.return_value=self.path
        self.write_state(id=self.path.name,task_id=self.tid,status="running",compute=claim["allocation"])
        state=self.path/"state.json"
        with worker.locked(self.path/"worker.lock"):
            self.loop.inspect(claim)
            self.update("cancel")
            state.unlink()
            for broken in (False,True):
                if broken:
                    state.write_text('{"status":')
                self.loop.inspect(self.row())
                current=self.row()
                self.assertEqual((current["status"],current["request"],current["cores"]),
                                 ("running","cancel",claim["cores"]))
                self.assertIn("核实",current["message"])
                with self.assertRaises(ConflictError):
                    self.update("retry")
                self.assertIsNone(self.loop.admit(HOST))
                self.svc.commands.cancel.assert_not_called()
            self.write_state()
            restarted=worker.Dispatcher(self.q)
            restarted.inspect(self.row())
            self.svc.commands.cancel.assert_called_once_with(self.tid,claim["run_id"],pause=False)
            self.write_state(status="cancelled")
            restarted.inspect(self.row())
            self.assertEqual(self.row()["status"],"cancelled")

    def test_start_receipt_and_progress_both_temporarily_lost(self):
        claim=self.seed("production",first=True)
        self.svc.production.start.side_effect=OSError("启动回执丢失")
        with worker.locked(self.path/"worker.lock"):
            self.loop.launch(claim)
            self.assertEqual(self.row()["status"],"starting")
            self.assertEqual(self.row()["run_id"],claim["run_id"])
            self.write_state(id=claim["run_id"],task_id=self.tid,hash="token",compute=claim["allocation"],
                             status="running",completed=[])
            self.loop.inspect(self.row())
            self.assertEqual(self.row()["status"],"running")
        self.loop.inspect(self.row())
        self.assertEqual(self.row()["status"],"interrupted")
        self.svc.production.start.assert_called_once()

    def test_incomplete_success_must_not_start_a_successor(self):
        for mode in ("production","pipeline"):
            with self.subTest(mode=mode):
                claim=self.seed(mode)
                with self.q.write() as db:
                    cq.save(db,cq.entry(db,self.key),chain=dict(stages=[{}]))
                self.write_state(compute=claim["allocation"],status="succeeded",count=3,step_count=3)
                self.loop.inspect(claim)
                row=self.row()
                self.assertEqual((row["status"],row["completed"]),("stale",1))
                self.assertFalse(self.loop.pending())
        # Older successful flows had no checkpoint count at all.
        self.state.pop("completed_steps")
        self.write_state()
        self.assertEqual(worker.engine.inspect(self.svc,claim)[:3],("succeeded","",3))

    def test_only_frozen_backup_steps_may_be_absent_on_success(self):
        claim=self.seed("production")
        steps=[dict(id="main"),dict(id="stereo-1",pair=dict(backup_for="main")),
               dict(id="dem-1",pair=dict(backup_for="main"))]
        snapshot=dict(steps=steps,task_id=self.tid,revision=1)
        (self.path/"snapshot.json").write_text(json.dumps(snapshot))
        token=claim["info"]["token"]=fingerprint(snapshot)
        self.write_state(compute=claim["allocation"],status="succeeded",count=3,hash=token,revision=1,
                         completed=[dict(id="main")],standby=["stereo-1","dem-1"])
        def status():
            return worker.engine.inspect(self.svc,claim)[0]
        self.assertEqual(status(),"succeeded")
        for standby in (None,["stereo-1"],["stereo-1","stereo-1"],["stereo-1","unknown"]):
            self.write_state(standby=standby)
            self.assertEqual(status(),"stale")
        self.write_state(completed=[dict(id="stereo-1")],standby=["main","dem-1"])
        self.assertEqual(status(),"stale")
        self.write_state(completed=steps,standby=[])
        self.assertEqual(status(),"succeeded")
        self.write_state(completed=steps[:-1]+[dict(id="unrelated")])
        self.assertEqual(status(),"stale")
        self.write_state(completed=steps)
        (self.path/"snapshot.json").unlink()
        self.assertEqual(status(),"stale")

    def test_acknowledged_launch_survives_unreadable_first_progress_and_restart(self):
        claim=self.seed("production",first=True)
        def started(*args,**kwargs):
            self.update("cancel",attempt=claim["attempts"])
            return dict(id=claim["run_id"])
        self.svc.production.start.side_effect=started
        with patch.object(worker.engine,"inspect",side_effect=OSError("暂时无法读取进度")):
            self.loop.launch(claim)
        current=self.row()
        self.assertEqual((current["run_id"],current["status"],current["request"]),
                         (claim["run_id"],"running","cancel"))
        with self.assertRaises(ConflictError):
            self.update("retry")
        restarted=worker.Dispatcher(self.q)
        with patch.object(worker.engine,"inspect",return_value=("running","处理",1,claim["allocation"])),\
                patch.object(worker.engine,"stop") as stop,patch.object(worker.resources,"memory",return_value=0):
            restarted.inspect(current)
            stop.assert_called_once_with(self.svc,current,"cancel")
        # A late failure must not be rewritten as a confirmed cancellation.
        with patch.object(worker.engine,"inspect",return_value=("failed","最后一步失败",2,claim["allocation"])):
            restarted.inspect(self.row())
        row=self.row()
        self.assertEqual((row["status"],row["message"],row["completed"]),("failed","最后一步失败",2))
        self.assertEqual(row["run_id"],claim["run_id"])
        self.svc.production.start.assert_called_once()

    def test_acknowledged_resume_retains_current_ticket_if_progress_cannot_be_read(self):
        claim=self.seed()
        self.svc.commands.resume.return_value=dict(id=self.rid)
        with patch.object(worker.engine,"inspect",side_effect=OSError("未能读取进度")):
            self.loop.launch(claim)
            worker.Dispatcher(self.q).inspect(self.row())
        row=self.row()
        self.assertEqual((row["status"],row["allocation"]),("interrupted",claim["allocation"]))
        self.assertNotIn("prior_allocation",row)
        self.write_state(compute=claim["allocation"],status="failed")
        self.assertEqual(self.q.detail(self.tid,dict(id=self.key))["saved_steps"],[dict(label="校正")])

    def test_claim_lost_before_resume_keeps_original_run_and_rechecks_ticket(self):
        claim=self.seed()
        self.assertNotIn("prior_allocation",cq.public(claim))
        worker.Dispatcher(self.q).inspect(claim)
        self.check_saved("interrupted")
        self.assertIsNone(self.loop.admit(HOST))
        self.update("retry")
        second=self.loop.admit(HOST)
        self.assertTrue(second["resume"])
        self.assertEqual(second["run_id"],self.rid)
        # A late observation of the first ticket cannot overwrite the second.
        self.loop.inspect(claim)
        self.assertEqual(self.row()["status"],"starting")
        self.write_state(compute=second["allocation"])
        worker.Dispatcher(self.q).inspect(second)
        self.assertEqual(self.row()["allocation"],second["allocation"])
        self.assertNotIn("prior_allocation",self.row())
        self.svc.commands.resume.assert_not_called()

    def test_failed_start_and_busy_channel_preserve_saved_steps(self):
        claim=self.seed()
        busy=ConflictError("忙")
        busy.__cause__=BlockingIOError()
        self.svc.commands.resume.side_effect=[busy,ValidationError("预检失败")]
        self.loop.launch(claim)
        self.assertEqual((self.row()["status"],self.row()["allocation"]),("ready",self.old))
        with patch.object(worker.time,"time",return_value=self.row()["not_before"]+1):
            self.loop.launch(self.loop.admit(HOST))
        self.check_saved("failed")
        self.assertEqual(self.svc.commands.resume.call_count,2)

    def test_identical_progress_after_an_unreadable_run_still_acknowledges_new_ticket(self):
        claim=self.seed()
        self.write_state(compute=claim["allocation"])
        def report(job):
            with patch.object(worker.engine,"inspect",return_value=("running","保存中",1,job["allocation"])):
                self.loop.inspect(job)
            self.assertEqual(self.row()["status"],"running")
            self.assertNotIn("prior_allocation",self.row())
        report(claim)
        with patch.object(worker.engine,"inspect",side_effect=OSError("短暂不可读")):
            self.loop.inspect(self.row())
        self.update("retry")
        report(self.loop.admit(HOST))

    def test_native_failure_already_recorded_keeps_new_ticket_without_duplicate_launch(self):
        claim=self.seed()
        def failed(*args,**kwargs):
            self.write_state(compute=kwargs["allocation"],status="failed",message="本轮启动失败")
            raise ValidationError("应答丢失")
        self.svc.commands.resume.side_effect=failed
        self.loop.launch(claim)
        self.loop.launch(claim)
        self.svc.commands.resume.assert_called_once()
        row=self.row()
        self.assertEqual((row["status"],row["allocation"]),("failed",claim["allocation"]))
        self.assertNotIn("prior_allocation",row)
        self.assertEqual(self.q.detail(self.tid,dict(id=self.key))["saved_steps"],[dict(label="校正")])

    def test_replaced_binding_and_foreign_run_never_resume(self):
        claim=self.seed()
        for change in (dict(compute=None),dict(compute=dict(self.old,id="different")),
                       dict(task_id="different"),dict(plan_hash="different")):
            before=self.state
            self.write_state(**change)
            with self.assertRaises(ConflictError):
                worker.engine.launch(self.svc,claim)
            self.write_state(**before)
        self.write_state(compute=dict(self.old,ticket="manual-retry"))
        self.loop.launch(claim)
        self.assertEqual(self.row()["status"],"stale")
        self.svc.commands.resume.assert_not_called()

    def test_remote_resume_failure_keeps_verified_upload_and_prior_approval(self):
        route=dict(protocol=node_contract.PROTOCOL,retry_scope="approved",volume=100)
        claim=self.seed("production",remote=route)
        previous=dict(scope="approved",catalogue="e"*64,volume=80)
        self.write_state(node_retry=previous)
        self.svc.production.control.side_effect=ValidationError("节点不可用")
        self.loop.launch(claim)
        job=self.row()
        self.assertEqual(job["status"],"failed")
        self.assertEqual(node_client._prior_retry(self.q,job,route),previous)
        self.assertIsNone(node_client._prior_retry(self.q,job,dict(route,retry_scope="other")))
        with self.assertRaises(ConflictError):
            self.update("retry",node_approval="old")
        self.q.request(self.tid,"node_clear",dict(id=self.key,order_stamp=cq.order_stamp(job)))
        self.assertIsNone(node_client._prior_retry(self.q,self.row(),route))
        with self.assertRaises(ConflictError):
            self.update("retry",node_approval=cq.public(job)["node_approval"])
        self.update("retry")
        local=self.loop.admit(HOST)
        self.assertEqual(local["run_id"],self.rid)
        self.assertNotIn("remote",local["allocation"])

    def test_invalid_native_status_cannot_authorize_dispatch_or_break_other_jobs(self):
        for value in ("ready","linking",None):
            with self.subTest(value=value):
                claim=self.seed()
                self.write_state(compute=claim["allocation"],status=value)
                self.loop.inspect(claim)
                self.assertEqual(self.row()["status"],"stale")
                self.assertEqual(self.row()["run_id"],self.rid)
                self.assertIsNone(self.loop.admit(HOST))
        claim=self.seed("production")
        self.write_state(compute=claim["allocation"],completed=None)
        self.loop.inspect(claim)
        self.assertEqual(self.row()["status"],"stale")
        self.assertEqual(self.row()["completed"],1)

    def test_stale_revision_between_start_and_dispatch_does_not_launch(self):
        claim=self.seed("production",first=True)
        self.q.store.update_task(self.tid,dict(revision=self.task["revision"],task=dict(name="新区"),region=None))
        self.loop.launch(claim)
        self.assertEqual(self.row()["status"],"stale")
        self.svc.production.start.assert_not_called()

    def test_stop_before_fresh_start_does_not_spawn_or_leave_phantom_run(self):
        claim=self.seed(first=True)
        self.update("pause")
        self.loop.launch(claim)
        row=self.row()
        self.assertEqual((row["status"],row["attempts"],row["run_id"]),("held",0,None))
        self.update("start")
        second=self.loop.admit(HOST)
        self.update("cancel")
        self.loop.launch(second)
        self.assertEqual(self.row()["status"],"cancelled")
        self.assertIsNone(self.row()["run_id"])
        self.svc.commands._launch.assert_not_called()

    def test_stop_before_resume_preserves_checkpoint_and_attempt_identity(self):
        claim=self.seed()
        self.update("pause",attempt=claim["attempts"])
        self.loop.launch(claim)
        self.check_saved("paused")
        self.assertEqual(self.row()["attempts"],1)
        self.update("retry")
        second=self.loop.admit(HOST)
        self.update("cancel")
        self.loop.launch(second)
        self.assertEqual(self.row()["status"],"cancelled")
        self.assertEqual(self.row()["allocation"],self.old)
        self.svc.commands.resume.assert_not_called()

    def test_old_confirmation_cannot_cancel_recycled_attempt_after_pause_before_launch(self):
        first=self.seed(first=True)
        shown=cq.public(first)
        self.update("pause",attempt=first["attempts"])
        self.loop.launch(first)
        self.update("start")
        second=self.loop.admit(HOST)
        self.assertEqual(first["attempts"],second["attempts"])
        self.assertNotEqual(first["run_id"],second["run_id"])
        with self.assertRaises(ConflictError):
            self.update("cancel",attempt=shown["attempts"],order_stamp=shown["order_stamp"])
        self.assertIsNone(self.row()["request"])
        # An ordinary change in displayed progress should not expire this ticket.
        with self.q.write() as db:
            cq.save(db,cq.entry(db,self.key),status="running",completed=1)
        self.update("cancel",attempt=second["attempts"],order_stamp=cq.public(second)["order_stamp"])
        self.assertEqual(self.row()["request"],"cancel")

    def test_node_confirmation_cannot_rebind_after_another_window_switched_to_local(self):
        info=dict(token="token",minimum=SPEC,revision=self.task["revision"],engine="production",node="镶嵌")
        route=dict(protocol=node_contract.PROTOCOL,transport="isolated",label="镶嵌")
        with self.q.write() as db:
            job=cq.create(db,self.tid,info,dict(options={},hash="token"),SPEC,1,extra=dict(remote=route))
        self.key=job["id"]
        shown=cq.public(job)
        data=dict(id=self.key,transport="isolated",alias="",order_stamp=shown["order_stamp"])
        with patch.object(node_client,"inspect",return_value=dict(route=route,approval="reviewed")) as inspect:
            preview=self.q.request(self.tid,"node_check",data)
            self.q.request(self.tid,"node_clear",dict(id=self.key))
            with self.assertRaises(ConflictError):
                self.q.request(self.tid,"node_set",dict(data,approval=preview["approval"]))
            inspect.assert_called_once()
        self.assertIsNone(self.row()["remote"])
        fresh=cq.public(self.row())
        data["order_stamp"]=fresh["order_stamp"]
        with patch.object(node_client,"inspect",return_value=dict(route=route,approval="new")):
            saved=self.q.request(self.tid,"node_set",dict(data,approval="new"))
        with self.assertRaises(ConflictError):
            self.q.request(self.tid,"node_clear",dict(id=self.key,order_stamp=fresh["order_stamp"]))
        self.assertEqual(self.row()["remote"],route)
        cleared=self.q.request(self.tid,"node_clear",dict(id=self.key,order_stamp=saved["order_stamp"]))
        self.assertIsNone(cleared["remote"])

    def test_batch_and_individual_start_recheck_reservations_after_another_edit(self):
        info=dict(minimum=SPEC,revision=self.task["revision"],engine="production")
        with self.q.write() as db:
            jobs=[cq.public(cq.create(db,self.tid,dict(info,token=t),dict(hash=t),SPEC,1)) for t in ("a","b")]
        orders={j["id"]:j["order_stamp"] for j in jobs}
        self.key=jobs[-1]["id"]
        new=self.update("edit",order_stamp=orders[self.key],priority=2,resources=SPEC)
        with self.assertRaises(ConflictError):
            self.update("start",order_stamp=orders[self.key])
        body=dict(action="start",ids=list(orders),orders=orders)
        with self.assertRaises(ConflictError):
            self.q.batch(self.tid,body)
        with self.q.store.connection() as db:
            self.assertEqual([cq.entry(db,key)["status"] for key in orders],["held","held"])
        orders[self.key]=new["order_stamp"]
        self.assertEqual(self.q.batch(self.tid,body)["changed"],2)

    def test_stop_during_launch_forwarded_on_first_observation_cancel_wins_over_pause(self):
        claim=self.seed()
        def active(*args,**kwargs):
            self.update("pause")
            return dict(id=self.rid)
        self.svc.commands.resume.side_effect=active
        with patch.object(worker.engine,"inspect",return_value=("running","保存中",1,claim["allocation"])),\
                patch.object(worker.engine,"stop") as stop,patch.object(worker.resources,"memory",return_value=0):
            self.loop.launch(claim)
            stop.assert_called_once()
            self.assertEqual(stop.call_args.args[-1],"pause")
        running=self.row()
        self.update("cancel")
        self.write_state(compute=claim["allocation"])
        self.loop.inspect(running)
        self.assertEqual(self.row()["status"],"cancelled")
        self.assertIsNone(self.row()["request"])

    def test_late_confirmation_cannot_cancel_new_attempt_or_another_task(self):
        claim=self.seed()
        other=self.q.store.create_task(dict(name="东区"))["id"]
        with self.assertRaises(ValidationError):
            self.q.update(other,dict(id=self.key,action="cancel",attempt=claim["attempts"]))
        with self.assertRaises(ConflictError):
            self.update("cancel",attempt=claim["attempts"]-1)
        self.assertIsNone(self.row()["request"])
        self.update("cancel",attempt=claim["attempts"])
        self.assertEqual(self.row()["request"],"cancel")
