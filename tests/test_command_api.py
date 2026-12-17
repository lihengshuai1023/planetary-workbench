"""命令库与工作台既有处理流程间的参数边界。"""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import test_production as prod
from planetary_workbench import command_api, command_library
from planetary_workbench.domain import ValidationError, ConflictError
from planetary_workbench.service import WorkbenchService


class CommandRoutes(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.service=WorkbenchService(self.root)
        self.tid=self.service.store.create_task({"name":"试用命令"})["id"]
        self.service.environment=lambda:{"selected_prefix":None}

    def call(self,action,body=None):
        return command_api.dispatch(self.service,self.tid,action,"POST" if body is not None else "GET",lambda:body)

    def test_workflow_commands_and_isolation(self):
        listing=self.call([])
        self.assertIn("lronacecho",[item["name"] for item in listing["items"]])
        for name in command_api._WORKFLOWS:
            entry=self.call(["detail",name])
            self.assertFalse(entry["runnable"])
            self.assertTrue(entry["panel"] and entry["parameters"])
        with self.assertRaises(ValidationError):
            self.call(["preview"],{"name":"stereo","params":{}})
        with self.assertRaises(KeyError):
            command_api.dispatch(self.service,"missing",[],"GET",None)

    def test_cross_task_preset_persists_without_paths(self):
        data={"name":"crop","title":"左上角","params":{"NSAMPLES":"100","NLINES":""}}
        fields=[{"mode":"value","name":"NSAMPLES"},{"mode":"value","name":"NLINES"},{"mode":"input","name":"FROM"}]
        with patch.object(command_library,"detail",return_value={"parameters":fields}):
            self.assertEqual(self.call(["presets"],data)[0]["params"],{"NSAMPLES":"100"})
            with self.assertRaises(ValidationError):
                self.call(["presets"],{**data,"params":{"FROM":"file-id"}})
            rows=self.call(["presets"],{**data,"params":{"NLINES":"30"}})
        self.assertEqual(len(rows),1)
        self.service=WorkbenchService(self.root)
        self.tid=self.service.store.create_task({"name":"另一任务"})["id"]
        self.assertEqual(self.call(["presets"]),rows)
        self.assertEqual(self.call(["remove-preset"],{"name":"crop","title":"左上角"}),[])


class TunableWorkflow(unittest.TestCase):
    def setUp(self):
        self.job=prod.PlansAndRuns()
        self.job.setUp()
        self.addCleanup(self.job.doCleanups)

    def test_real_worker_receives_bias_and_rejects_mutation(self):
        job=self.job
        job.fixtures()
        opts={**job.opts,"isis":{"shadowcamcal.biasavgtype":"MEDIAN"}}
        before=job.payload()
        payload=job.payload(opts)
        self.assertNotEqual(before["hash"],payload["hash"])
        with self.assertRaises(ConflictError):
            job.jobs.start(job.tid,{**payload,"options":job.opts})
        run=job.jobs.start(job.tid,payload)
        result=prod.wait_for(job.jobs,job.tid,run["id"])
        self.assertEqual(result["status"],"succeeded",result["error"])
        self.assertIn("biasavgtype=MEDIAN",result["completed"][0]["commands"][1]["argv"])

    def test_reject_unsupported_settings_or_wrong_sensor(self):
        job=self.job
        for extra in ({"shadowcamcal.biasavgtype":"x"},{"shadowcamcal.radiancecorrection":False},
                      {"lronacecho.delta":1.5},{"lronacecho.smoothingrows":False},{"lronaccal.darkfiletype":"PAIR"}):
            with self.assertRaises(ValidationError):
                job.jobs.plan(job.tid,dict(job.opts,isis=extra))
        nac=job.add_input(prod.nac(job.root/"L.IMG"))
        settings={"lronacecho.delta":.32,"lronacecho.smoothingrows":26,"lronaccal.darkfiletype":"NEAREST"}
        self.assertTrue(job.payload(dict(job.opts,image_ids=[nac],isis=settings))["hash"])
