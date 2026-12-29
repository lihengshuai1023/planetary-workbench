"""Small isolated registrations. No archive connections or production workers."""
import unittest
from unittest.mock import patch

from planetary_workbench import download_manifest, workflow_follow as follow
from planetary_workbench.domain import ConflictError, ValidationError
from planetary_workbench.service import WorkbenchService
from planetary_workbench.workflow_board import board
from test_transfers import TransferFixture, Body, RAW, xml_for


class FollowTests(TransferFixture):
    def setUp(self):
        super().setUp()
        self.plan(labels=True)
        job=self.run_transfer(lambda url,**kw:Body(url,xml_for() if url.endswith(".xml") else RAW))
        self.assertEqual(job["status"], "completed", job["error"])
        self.job=job["id"]
        self.plan_data=dict(version=1,revision=1,search_id=self.sid,manifest_id=self.manifest["id"],stale=False,
                            options=dict(mode="single"),input_ids=[],items=[dict(scene="A",local={"available":False})],
                            pending=["A"])
        def saved(svc,tid,*args,refresh=False,pin=None,**kw):
            if refresh:
                self.assertEqual(pin,(1,1))
                refs=svc.catalog.references(tid)
                self.assertEqual(len(refs),1)
                self.assertFalse(refs[0]["selected"])
                return dict(self.plan_data,input_ids=[refs[0]["id"]],pending=[])
            return self.plan_data
        self.wake=self.enterContext(patch.object(follow,"wake"))
        self.enterContext(patch("planetary_workbench.selection_apply.saved",side_effect=saved))
        self.enterContext(patch.object(download_manifest,"request",side_effect=AssertionError("禁止联网")))
        self.enterContext(patch.object(self.manager,"_spawn",side_effect=AssertionError("禁止重新下载")))
        self.enterContext(patch.object(self.service.production,"_launch",side_effect=AssertionError("禁止启动生产")))
        self.status("running")
        hand=board(self.service,self.tid,{})["path"]["handoff"]
        self.assertTrue(hand["pending"])
        self.start=dict(action="start",focus="auto",key=hand["key"],prior=None,confirm=True)

    def status(self,status):
        with self.manager.store.connection() as db:
            db.execute("UPDATE download_jobs SET status=? WHERE id=?",(status,self.job))

    def test_reopen_pinned_batch_and_claim_once(self):
        self.assertIsNone(board(self.service,self.tid,{})["follow"])
        self.wake.assert_not_called()
        item=follow.request(self.service,self.tid,self.start)
        self.assertEqual(item["status"],"waiting")
        self.wake.assert_called_once()
        with self.assertRaises(ConflictError):
            follow.request(self.service,self.tid,self.start)
        with self.manager._lock(self.job):
            follow.advance(self.service,item)
        self.assertEqual(follow.current(self.service,self.tid)["status"],"waiting")
        self.status("completed")
        service=WorkbenchService(self.service.store.data_dir)
        follow.recover(service)
        follow.ensure(service)
        with patch.object(service.transfers,"_import_job",wraps=service.transfers._import_job) as importer:
            follow.advance(service,item)
            follow.advance(self.service,item)
            self.assertEqual(importer.call_count,1)
        done=board(service,self.tid,{})["follow"]
        self.assertEqual(done["status"],"done",done["message"])
        self.assertFalse(done["active"])
        follow.request(service,self.tid,dict(action="dismiss",receipt=done["receipt"]))
        self.assertIsNone(follow.current(service,self.tid))

    def test_download_waiter_respects_unlinked_image_and_explicit_restore(self):
        item=follow.request(self.service,self.tid,self.start)
        self.status("completed")
        catalog=self.service.catalog
        self.manager.import_images(self.tid,self.job,catalog)
        image=catalog.references(self.tid)[0]
        catalog.unlink(self.tid,[image["id"]])
        follow.advance(self.service,item)
        result=follow.current(self.service,self.tid)
        self.assertEqual(result["status"],"blocked",result)
        self.assertIn("移除",result["message"])
        self.assertFalse(catalog.references(self.tid))
        self.manager.import_images(self.tid,self.job,catalog)
        rows=catalog.references(self.tid)
        self.assertEqual([r["id"] for r in rows],[image["id"]])
        self.assertFalse(rows[0]["selected"])

    def test_cancel_and_old_window_do_not_claim_new_request(self):
        with self.assertRaises(ValidationError):
            follow.request(self.service,self.tid,dict(self.start,confirm=1))
        first=follow.request(self.service,self.tid,self.start)
        with self.assertRaisesRegex(ConflictError,"正在后台接续|仍在后台接续"):
            self.service.task_delete.preview(self.tid,{})
        old=dict(action="cancel",receipt=first["receipt"])
        self.assertEqual(follow.request(self.service,self.tid,old)["status"],"cancelled")
        newer=follow.request(self.service,self.tid,dict(self.start,prior=first["receipt"]))
        with self.assertRaises(ConflictError):
            follow.request(self.service,self.tid,old)
        self.status("completed")
        follow.advance(self.service,first)
        self.assertEqual(follow.current(self.service,self.tid),newer)
        self.assertFalse(self.service.catalog.references(self.tid))

    def test_prior_attempt_and_revision_cannot_resume(self):
        item=follow.request(self.service,self.tid,self.start)
        with self.manager.store.connection() as db:
            db.execute("UPDATE download_jobs SET attempts=attempts+1,status='completed' WHERE id=?",(self.job,))
        follow.advance(self.service,item)
        self.assertEqual(follow.current(self.service,self.tid)["status"],"blocked")
        self.assertFalse(self.service.catalog.references(self.tid))
        hand=board(self.service,self.tid,{})["path"]["handoff"]
        item=follow.request(self.service,self.tid,dict(self.start,key=hand["key"],prior=item["receipt"]))
        self.plan_data["version"]=2
        follow.advance(self.service,item)
        self.assertEqual(follow.current(self.service,self.tid)["status"],"blocked")
        self.assertFalse(self.service.catalog.references(self.tid))

    def test_crash_during_import_requires_review(self):
        item=follow.request(self.service,self.tid,self.start)
        self.status("completed")
        self.assertTrue(follow._change(self.service,item,"waiting","registering","模拟中断"))
        follow.recover(self.service)
        self.assertEqual(follow.current(self.service,self.tid)["status"],"blocked")
        follow.advance(self.service,item)
        self.assertFalse(self.service.catalog.references(self.tid))

    def test_failed_wake_reports_current_status_and_only_recovers_abandoned_claims(self):
        from planetary_workbench.production import locked
        item=follow.request(self.service,self.tid,self.start)
        self.wake.side_effect=OSError("模拟后台登记无法启动")
        def status():
            return follow.request(self.service,self.tid,dict(action="status"))["status"]
        self.assertEqual(status(),"blocked")
        worker=self.service.store.data_dir/"workflow-follow.lock"
        for state in ("registering","stopping"):
            self.assertTrue(follow._change(self.service,item,"blocked",state,"恢复中"))
            with locked(worker):
                self.assertEqual(status(),state)
            self.assertEqual(status(),"blocked")
        self.assertFalse(self.service.catalog.references(self.tid))

    def test_cancelled_waiter_does_not_reconcile_source_of_new_authorization(self):
        old=follow.request(self.service,self.tid,self.start)
        follow.request(self.service,self.tid,dict(action="cancel",receipt=old["receipt"]))
        new=follow.request(self.service,self.tid,dict(self.start,prior=old["receipt"]))
        follow.advance(self.service,old)
        self.assertEqual(follow.current(self.service,self.tid),new)
        with self.manager.store.connection() as db:
            self.assertEqual(self.manager.store.row(db,self.tid,self.job)["status"],"running")

    def test_paused_source_does_not_start_itself(self):
        item=follow.request(self.service,self.tid,self.start)
        self.status("paused")
        follow.advance(self.service,item)
        self.assertEqual(follow.current(self.service,self.tid)["status"],"blocked")
        self.assertEqual(self.manager.get(self.tid,self.job)["status"],"paused")

    def test_isolated_waiter_exits_when_source_paused(self):
        from planetary_workbench.compute_worker import wake
        from planetary_workbench.production import locked
        follow.request(self.service,self.tid,self.start)
        self.status("paused")
        root=self.service.store.data_dir
        wake(root,[],follow=True)
        with locked(root/"workflow-follow.lock",grace=8):
            self.assertEqual(follow.current(self.service,self.tid)["status"],"blocked")
            self.assertEqual(self.manager.get(self.tid,self.job)["status"],"paused")
            self.assertFalse(self.service.catalog.references(self.tid))

    def test_camera_stop_during_first_registration(self):
        hand=dict(kind="camera",key="hash",id="a"*32,count=2,pending=True)
        data=dict(revision=1,path=dict(handoff=hand),lineage=[dict(hash="snapshot",attempt=1)])
        state=dict(hash="snapshot",status="succeeded",attempt=1,invalid_steps={},
                   completed=[dict(id=k,kind="camera") for k in ("l","r")])
        def cancel(tid,rid,step,*,preserve_removals):
            self.assertTrue(preserve_removals)
            self.assertEqual((tid,rid,step),(self.tid,hand["id"],"l"))
            result=follow.request(self.service,tid,dict(action="cancel",receipt=item["receipt"]))
            self.assertEqual(result["status"],"stopping")
            return dict(errors=[],product_id="one")
        with patch.object(follow,"board",return_value=data),patch.object(follow,"_finished",return_value=True), \
                patch.object(self.service.production,"detail",return_value=state), \
                patch.object(self.service.production,"register",side_effect=cancel) as register:
            item=follow.request(self.service,self.tid,dict(self.start,key=hand["key"]))
            hand["pending"]=False
            follow.advance(self.service,item)
            register.assert_called_once()
            self.assertEqual(follow.current(self.service,self.tid)["status"],"cancelled")


if __name__=="__main__":
    unittest.main()
