import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from planetary_workbench.domain import ValidationError
from planetary_workbench.jobs import process_identity
from planetary_workbench.jobs import snapshot_for
from planetary_workbench.auditstate import atomic_json,fingerprint,read_checkpoint
from planetary_workbench.service import WorkbenchService
from planetary_workbench.store import now


class JobTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.service=WorkbenchService(self.root/"state")
        self.task=self.service.store.create_task({"name":"后台审计"})
        self.image=self.root/"sample.img";self.image.write_bytes(b"tiny input")
        self.service.catalog.import_path(self.task["id"],str(self.image))
        self.service.catalog.select_all(self.task["id"],True)

    def wait(self,run_id):
        deadline=time.monotonic()+8
        while time.monotonic()<deadline:
            record=self.service.jobs.get(self.task["id"],run_id)
            if record["status"] not in ("queued","running"):return record
            time.sleep(.02)
        self.fail("独立审计进程未按时结束")

    def test_real_worker_report_and_output_integrity(self):
        run=self.service.jobs.start(self.task["id"]);completed=self.wait(run["id"])
        self.assertEqual(completed["status"],"completed")
        self.assertTrue(completed["output_valid"])
        self.assertEqual(completed["report"]["checked"],1)
        self.assertEqual(completed["quality_status"],"not_evaluated")
        self.assertIn("审计结束",self.service.jobs.log(self.task["id"],run["id"])["text"])
        report=self.service.store.data_dir/"runs"/run["id"]/"report.json"
        report.write_text("{}")
        self.assertFalse(self.service.jobs.get(self.task["id"],run["id"])["output_valid"])

    def test_changed_input_fails_and_freeze_is_preserved(self):
        self.image.write_bytes(b"modified after index")
        run=self.service.jobs.start(self.task["id"]);completed=self.wait(run["id"])
        self.assertEqual(completed["status"],"failed")
        self.assertTrue(completed["output_valid"])
        self.assertFalse(completed["report"]["inputs"][0]["valid"])
        self.assertEqual(completed["snapshot"]["inputs"][0]["size"],10)

    def test_missing_input_and_empty_selection(self):
        self.image.unlink();run=self.service.jobs.start(self.task["id"])
        self.assertEqual(self.wait(run["id"])["status"],"failed")
        self.service.catalog.select(self.task["id"],[])
        with self.assertRaises(ValidationError):self.service.jobs.start(self.task["id"])

    def test_queued_cancel_and_duplicate_start_guard(self):
        actual_popen=subprocess.Popen
        def stopped(*args,**kwargs):
            process=actual_popen(*args,**kwargs)
            os.killpg(process.pid,signal.SIGSTOP)
            return process
        with patch("planetary_workbench.jobs.subprocess.Popen",side_effect=stopped):
            run=self.service.jobs.start(self.task["id"])
        try:
            with self.assertRaises(ValidationError):self.service.jobs.start(self.task["id"])
            self.service.jobs.cancel(self.task["id"],run["id"])
        finally:
            os.killpg(run["pid"],signal.SIGCONT)
        self.assertEqual(self.wait(run["id"])["status"],"cancelled")

    def test_stale_pid_is_not_signalled_and_reconciles_to_interrupted(self):
        run_id="stale-run"
        with self.service.store.connection() as db:
            snapshot={"task":self.task,"target":"input_file_audit","inputs":[],"scope":"test"}
            db.execute("INSERT INTO runs(id,task_id,snapshot,status,pid,process_start,created_at) VALUES (?,?,?,?,?,?,?)",
                       (run_id,self.task["id"],json.dumps(snapshot),"running",os.getpid(),"wrong-start-time",now()))
        with patch("planetary_workbench.jobs.os.killpg") as kill:
            self.service.jobs.cancel(self.task["id"],run_id)
            kill.assert_not_called()
        self.service.jobs.reconcile()
        self.assertEqual(self.service.jobs.get(self.task["id"],run_id)["status"],"interrupted")

    def test_changed_configuration_invalidates_currentness_but_preserves_history(self):
        run=self.service.jobs.start(self.task["id"]);self.wait(run["id"])
        self.service.store.update_task(self.task["id"],{"revision":1,"task":{"name":"已修改","goal":"catalog","notes":""},"bounds":None})
        current=self.service.jobs.get(self.task["id"],run["id"])
        self.assertFalse(current["configuration_current"])
        self.assertEqual(current["snapshot"]["task"]["name"],"后台审计")
        self.assertEqual(current["status"],"completed")

    def test_worker_survives_controller_exit_and_is_discoverable_after_reopen(self):
        script='''
import json,os,signal,subprocess,sys
from unittest.mock import patch
from planetary_workbench.service import WorkbenchService
service=WorkbenchService(sys.argv[1])
original=subprocess.Popen
def stop_worker(*args,**kwargs):
    process=original(*args,**kwargs)
    os.killpg(process.pid,signal.SIGSTOP)
    return process
with patch('planetary_workbench.jobs.subprocess.Popen',side_effect=stop_worker):
    record=service.jobs.start(sys.argv[2])
print(json.dumps({'id':record['id'],'pid':record['pid']}),flush=True)
'''
        controller=subprocess.run([sys.executable,"-c",script,str(self.service.store.data_dir),self.task["id"]],
                                  capture_output=True,text=True,check=True,timeout=5)
        record=json.loads(controller.stdout)
        try:
            self.assertIsNotNone(process_identity(record["pid"]))
            reopened=WorkbenchService(self.service.store.data_dir)
            self.assertEqual(reopened.jobs.list(self.task["id"])[0]["status"],"queued")
        finally:
            os.killpg(record["pid"],signal.SIGCONT)
        self.assertEqual(self.wait(record["id"])["status"],"completed")

    def interrupted_fixture(self):
        second=self.root/"second.img";second.write_bytes(b"second input")
        self.service.catalog.import_path(self.task["id"],str(second))
        self.service.catalog.select_all(self.task["id"],True)
        snapshot=snapshot_for(self.service.store.get_task(self.task["id"]),self.service.catalog.references(self.task["id"]))
        parent_id=str(uuid.uuid4());directory=self.service.store.data_dir/"runs"/parent_id;directory.mkdir(parents=True)
        first=snapshot["inputs"][0]
        checkpoint={"schema":1,"run_id":parent_id,"snapshot_sha256":fingerprint(snapshot),
                    "results":[{"id":first["id"],"path":first["path"],"valid":True}]}
        atomic_json(directory/"checkpoint.json",checkpoint)
        with self.service.store.connection() as db:
            db.execute("INSERT INTO runs(id,task_id,snapshot,status,created_at,checked_count,total_count) VALUES (?,?,?,?,?,?,?)",
                (parent_id,self.task["id"],json.dumps(snapshot),"interrupted",now(),1,2))
        return parent_id,directory,snapshot,checkpoint

    def test_resume_rechecks_cached_results_and_keeps_parent_record(self):
        parent_id,_,_,_=self.interrupted_fixture()
        run=self.service.jobs.start(self.task["id"],resume_from=parent_id);completed=self.wait(run["id"])
        self.assertEqual(completed["status"],"completed")
        self.assertNotEqual(run["id"],parent_id)
        self.assertEqual(completed["resumed_from"],parent_id)
        self.assertEqual(completed["report"]["reused_after_recheck"],1)
        self.assertEqual(completed["report"]["checked"],2)
        self.assertEqual(self.service.jobs.get(self.task["id"],parent_id)["status"],"interrupted")
        self.assertEqual(self.service.jobs.list(self.task["id"])[0]["progress"],{"checked":2,"total":2})

    def test_resume_never_reuses_success_after_source_changed(self):
        parent_id,_,snapshot,_=self.interrupted_fixture()
        Path(snapshot["inputs"][0]["path"]).write_bytes(b"changed after checkpoint")
        run=self.service.jobs.start(self.task["id"],resume_from=parent_id);completed=self.wait(run["id"])
        self.assertEqual(completed["status"],"failed")
        self.assertEqual(completed["report"]["reused_after_recheck"],0)
        self.assertFalse(completed["report"]["inputs"][0]["valid"])

    def test_bad_checkpoint_binding_falls_back_to_fresh_audit(self):
        parent_id,directory,snapshot,checkpoint=self.interrupted_fixture()
        atomic_json(directory/"checkpoint.json",checkpoint|{"snapshot_sha256":"wrong"})
        self.assertEqual(read_checkpoint(directory,snapshot,parent_id)[0],[])
        run=self.service.jobs.start(self.task["id"],resume_from=parent_id);completed=self.wait(run["id"])
        self.assertEqual(completed["status"],"completed")
        self.assertEqual(completed["report"]["reused_after_recheck"],0)

    def test_resume_rejects_changed_configuration_and_completed_run(self):
        run=self.service.jobs.start(self.task["id"]);self.wait(run["id"])
        with self.assertRaises(ValidationError):self.service.jobs.start(self.task["id"],resume_from=run["id"])
        parent_id,_,_,_=self.interrupted_fixture()
        self.service.store.update_task(self.task["id"],{"revision":1,"task":{"name":"changed","goal":"catalog"},"bounds":None})
        with self.assertRaises(ValidationError):self.service.jobs.start(self.task["id"],resume_from=parent_id)


if __name__=="__main__":unittest.main()
