"""命令库与工作台既有处理流程间的参数边界。"""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import test_production as prod
from planetary_workbench import command_api, command_custom, command_library
from planetary_workbench.archive_files import attrs
from planetary_workbench.auditstate import atomic_json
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

    def test_match_options_ignore_damaged_and_foreign_neighbors(self):
        folder=self.service.commands._folder(self.tid,True)
        images=["left","right"]
        other=self.service.store.create_task({"name":"其他任务"})["id"]
        row=dict(task_id=self.tid,name="yolo_crater",engine="custom",status="succeeded",
                 created_at="2026-12-26T01:00:00+00:00",params=dict(IMAGES=images,OUTPUT="demo",CONF="0.4"),
                 detections=[dict(id=i) for i in images])
        for key,doc in (("a",row),("b",row|dict(params={})),("c",row|dict(task_id=other)),
                        ("d",row|dict(detections=[])),("e",None)):
            run=folder/(key*32)
            run.mkdir()
            if doc:
                atomic_json(run/"state.json",doc|dict(id=run.name))
            else:
                (run/"state.json").write_text("{")
        with patch("planetary_workbench.command_jobs._view",side_effect=AssertionError("不读取无关命令日志")):
            detail=self.call(["detail","matchcrater"])
        selector=next(p for p in detail["parameters"] if p["name"]=="DETECTIONS")
        self.assertEqual(selector["options"],["a"*32])
        self.assertEqual(selector["option_details"][0]["images"],images)
        with self.assertRaises(ValidationError):
            self.service.commands.history(self.tid)

    def test_table_changed_after_verification_is_not_displayed(self):
        run=self.service.commands._folder(self.tid,True)/("a"*32)
        table=run/"results"/"points.csv"
        table.parent.mkdir(parents=True)
        table.write_text("id,point\n1,original\n")
        digest=command_custom.digest
        output=dict(name=table.name,path=str(table),attrs=attrs(table.stat()),sha256=digest(table),size=table.stat().st_size)
        atomic_json(run/"state.json",dict(id=run.name,task_id=self.tid,status="succeeded",
                    name="custom_report",engine="custom",outputs=[output]))
        path=[run.name,"table",table.name]
        self.assertEqual(self.call(path)["rows"],[["1","original"]])

        def replace(path):
            value=digest(path)
            path.rename(run/"original")
            path.write_text("id,point\n1,switched\n")
            return value

        with patch.object(command_custom,"digest",side_effect=replace), self.assertRaises(ValidationError):
            self.call(path)

    def test_history_checks_only_recorded_local_outputs_without_reading_image_contents(self):
        run=self.service.commands._folder(self.tid,True)/("a"*32)
        folder=run/"results"
        folder.mkdir(parents=True)
        def record(file):
            file.write_bytes(b"IsisCube original")
            return dict(name=file.name,path=str(file),attrs=attrs(file.stat()),size=file.stat().st_size,
                        sha256=command_custom.digest(file),importable=True)
        outputs=[record(folder/name) for name in ("ok.cub","gone.cub","changed.cub","link.cub")]
        stray=record(self.root/"outside.cub")
        state=dict(id=run.name,task_id=self.tid,status="succeeded",name="fft",engine="ISIS",
                   created_at="2026-12-25",outputs=outputs+[stray,dict(stray,name="../outside.cub")])
        atomic_json(run/"state.json",state)
        (folder/"gone.cub").unlink()
        (folder/"changed.cub").write_bytes(b"IsisCube switched")
        (folder/"link.cub").unlink()
        (folder/"link.cub").symlink_to(self.root/"outside.cub")
        with patch("planetary_workbench.command_jobs.digest",side_effect=AssertionError("历史页不读取影像")):
            row,=self.call(["history"])
        self.assertEqual(row["status"],"succeeded")
        self.assertNotIn("issue",row["outputs"][0])
        self.assertEqual([v.get("issue") for v in row["outputs"][1:3]],["文件缺失","文件已变化"])
        self.assertTrue(all(v.get("issue") for v in row["outputs"][3:]))
        self.assertEqual(self.service.commands.history(self.tid,include_logs=False)[0],state)
        def register(name):
            return self.call([run.name,"register"],{"name":name})["message"]
        for name in ("gone.cub","changed.cub","link.cub","outside.cub"):
            with self.assertRaises(ValidationError):
                register(name)
        self.assertIn("已登记",register("ok.cub"))
        self.assertIn("已在",register("ok.cub"))
        self.assertEqual(len(self.service.catalog.references(self.tid)),1)
        folder.rename(run/"saved-elsewhere")
        self.assertIn("成果目录",self.call(["history"])[0]["directory_issue"])
        with self.assertRaisesRegex(ValidationError,"成果目录"):
            register("ok.cub")
        folder.symlink_to(run/"saved-elsewhere",target_is_directory=True)
        self.assertIn("成果目录",self.call(["history"])[0]["directory_issue"])
        with self.assertRaises(ValidationError):
            register("ok.cub")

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
            for params in ({},{"NSAMPLES":"   "}):
                with self.assertRaisesRegex(ValidationError,"非文件参数"):
                    self.call(["presets"],{**data,"params":params})
            self.assertEqual(self.call(["presets"])[0]["params"],{"NSAMPLES":"100"})
            with self.assertRaises(ValidationError):
                self.call(["presets"],{**data,"params":{"FROM":"file-id"}})
            rows=self.call(["presets"],{**data,"params":{"NLINES":"30"}})
        self.assertEqual(len(rows),1)
        self.service=WorkbenchService(self.root)
        self.tid=self.service.store.create_task({"name":"另一任务"})["id"]
        self.assertEqual(self.call(["presets"]),rows)
        self.assertEqual(self.call(["remove-preset"],{"name":"crop","title":"左上角"}),[])

    def test_preset_save_and_remove_are_bound_to_reviewed_values(self):
        key=dict(name="crop",title="常用")
        before,after={"NLINES":"100"},{"NLINES":"200"}
        with patch.object(command_library,"detail",return_value={"parameters":[{"mode":"value","name":"NLINES"}]}):
            self.call(["presets"],dict(key,params=before,expected_params=None))
            with self.assertRaises(ConflictError):
                self.call(["presets"],dict(key,params=after,expected_params=None))
            self.call(["presets"],dict(key,params=after,expected_params=before))
            with self.assertRaises(ConflictError):
                self.call(["presets"],dict(key,params={},expected_params=before))
            with self.assertRaises(ConflictError):
                self.call(["remove-preset"],dict(key,expected_params=before))
            self.assertEqual(self.call(["presets"]),[dict(key,params=after)])
            self.assertEqual(self.call(["remove-preset"],dict(key,expected_params=after)),[])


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
