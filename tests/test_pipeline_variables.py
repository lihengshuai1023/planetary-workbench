"""临时任务、两份文本小样、替身 crop。既不读写用户任务，也不执行真实影像程序。"""
from pathlib import Path
import unittest
from unittest.mock import patch

from planetary_workbench.command_jobs import CommandJobs
from planetary_workbench.compute_engine import command_plan, outline, preview as queue_preview
from planetary_workbench.domain import ConflictError, ValidationError
from planetary_workbench.pipeline_variables import expand, enabled, Variables
from test_command_jobs import CommandFixture
import test_pipelines as base


class Expressions(unittest.TestCase):
    def test_bounded_integer_and_condition(self):
        values = {"END":"12", "START":"04", "MODE":"crop"}
        self.assertEqual(expand("${START}.${END-START+1}.${-1 + END*2 // (START+1) % 3}",values), "04.9.0")
        self.assertTrue(enabled({"when":'MODE == "crop"'},values))
        self.assertTrue(enabled({"when":"START < END"},values))
        self.assertTrue(enabled({"when":"START == 4"},values))
        self.assertFalse(enabled({"when":'START == "4"'},values))
        for text in ("", "1/2", "UNKNOWN", "END**4", "MODE+1", "START//0", "42%0", "(1+3",
                     "1 3", "9"*19, "END*1000000000000000000", "42.__class__", "x()", "END[0]",
                     "START if END else 0", "START+"+"1+"*34+"1"):
            with self.subTest(text=text), self.assertRaises(ValidationError):
                expand("${"+text+"}",values)
        for test in (None, "", "START > 1; echo hello", 'MODE == "crop" or END == 0', "END = 1",
                     "UNKNOWN == 1", "MODE > \"crop\"", "MODE > 2", "START == func()"):
            with self.subTest(test=test), self.assertRaises(ValidationError):
                enabled(dict(when=test),values)

    def test_bad_variables_and_ambiguous_names(self):
        for record in (dict(variables={"INDEX":"2"}), dict(variables={"name":"bad"}),
                       dict(variables={"N":2}), dict(variables={"VALUE":"${STEM}"}),
                       dict(cases={"a/b.cub":{}}), dict(cases={"B.cub":None})):
            with self.subTest(record=record), self.assertRaises(ValidationError):
                Variables(record)
        v = Variables(dict(cases={"B.cub":{"M":"yes"}}))
        with self.assertRaisesRegex(ValidationError,"重名"):
            v.bind(["B.cub","B.cub"])


class DynamicFlow(CommandFixture):
    def setUp(self):
        self.f = base.PipelineRoutes()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.jobs, self.tid = self.f.jobs, self.f.tid
        self.ids = [self.f.image("A.cub"), self.f.image("B.cub")]
        disabled = patch.object(self.jobs, "disabled_reason", return_value="")
        disabled.start()
        self.addCleanup(disabled.stop)
        self.child = base.crop(base.previous("${STEM}-${INDEX}.cub"), "${INDEX+5}", "${STEM}-final.cub")
        self.parent = base.crop(dict(kind="each"), "${END-START+1}", "${STEM}-${INDEX}.cub")
        self.parent["when"] = self.child["when"] = 'MODE == "crop"'
        self.recipe = dict(base.recipe(self.parent, self.child),
                           variables={"START":"2","END":"6","MODE":"crop"},
                           cases={"B.cub":{"START":"4","MODE":"skip"}})

    def call(self, op, **body):
        return self.f.call("pipelines/"+op,body)

    def preview(self, **changes):
        return self.call("preview", recipe=self.recipe, ids=self.ids, **changes)

    def test_template_preview_queue_and_roundtrip(self):
        with patch("subprocess.Popen",side_effect=AssertionError("禁止启动程序")):
            saved = self.call("save",recipe=self.recipe,id="",version=0)
            self.assertEqual(saved["recipe"],self.recipe)
            report = self.call("diagnose",recipe=self.recipe)
            self.assertFalse(report["issues"])
            self.assertFalse(any(item["issues"] for item in report["items"]))
            for filename in ("branch.pwf.json","branch.zip"):
                path = str(self.f.root / filename)
                self.call("write-file",recipe=self.recipe,path=path)
                self.assertEqual(self.call("read-file",path=path)["recipe"],self.recipe)
            check = self.preview()
            self.assertEqual([s["outputs"] for s in check["steps"]],[["A-1.cub"],["A-final.cub"]])
            self.assertIn("SAMPLE=5",check["steps"][0]["argvs"][0])
            self.assertEqual(check["unused_inputs"],[1])
            self.assertEqual(check["skipped"],[dict(step_no=i,batch=2,when='MODE == "crop"') for i in (1,2)])
            scoped = self.preview(steps=[1])
            self.assertEqual(scoped["step_roles"],["dependency","selected"])
            body = dict(recipe=self.recipe,ids=self.ids,steps=[1],token=scoped["token"])
            plan = command_plan(self.f.service,self.tid,"pipeline",body)
            self.assertEqual(plan["skipped"],[check["skipped"][1]])
            self.assertEqual(plan["steps"][1]["sources"][0]["output"],"A-1.cub")
            self.recipe["cases"]["B.cub"]["MODE"] = "crop"
            with self.assertRaises(ConflictError):
                command_plan(self.f.service,self.tid,"pipeline",body)
            check = self.preview()
            self.assertIn("SAMPLE=3",check["steps"][2]["argvs"][0])
            self.assertEqual(check["steps"][2]["outputs"],["B-2.cub"])
            self.assertEqual(check["skipped"],[])

    def test_branches_and_missing_upstream(self):
        self.recipe["steps"].append(dict(base.crop(dict(kind="each"),"9","fallback.cub"),when='MODE != "crop"'))
        preview = self.preview()
        self.assertEqual(preview["step_numbers"],[1,2,3])
        self.assertEqual([s["batch"] for s in preview["steps"]],[1,1,2])
        self.child["when"] = "INDEX >= 2"
        with self.assertRaisesRegex(ValidationError,"第 2 步.*第 2 景.*第 1 步.*跳过"):
            self.preview(steps=[1])
        self.child["when"] = "INDEX > 2"
        with self.assertRaisesRegex(ValidationError,"均未满足"):
            self.preview(steps=[1])
        self.child["when"] = 'FILENAME == "A.cub"'
        self.assertEqual(self.preview(steps=[1])["step_numbers"],[1,2])

    def test_queue_summary_counts_skips_and_lists_only_active_steps(self):
        self.recipe["steps"].append(dict(base.crop(dict(kind="each")),when='MODE == "disabled"'))
        check = self.preview()
        payload = dict(recipe=self.recipe,ids=self.ids,token=check["token"])
        quote = queue_preview(self.f.service,self.tid,"pipeline",payload,{"cpu":2})
        self.assertEqual(quote["steps"],2)
        self.assertIn("实际执行 2 次 · 条件跳过 4 次",quote["summary"])
        self.assertIn("1. crop、2. crop",quote["summary"])
        self.assertNotIn("3. crop",quote["summary"])

    def test_cases_follow_full_name_not_order_stem_or_lowercase(self):
        self.recipe["cases"] = {"A.cub":{"START":"5"}, "B":{"MODE":"skip"},
                                "b.cub":{"MODE":"skip"}, "B.CUB":{"MODE":"skip"}}
        normal = self.preview()
        swapped = self.call("preview",recipe=self.recipe,ids=self.ids[::-1])
        for check,expected in ((normal,[("A",2),("B",5)]),(swapped,[("B",5),("A",2)])):
            self.assertEqual(check["skipped"],[])
            for i,(stem,sample) in enumerate(expected,1):
                parent,child = check["steps"][2*i-2:2*i]
                self.assertIn(f"SAMPLE={sample}",parent["argvs"][0])
                self.assertEqual(parent["outputs"],[f"{stem}-{i}.cub"])
                self.assertIn(f"{stem}-{i}.cub",child["sources"][0]["source"])

    def test_group_output_uses_each_source_scene_and_case(self):
        self.recipe["steps"][1] = base.crop(dict(kind="group",index=1,step=0,output="${STEM}-${INDEX}.cub"))
        with self.assertRaisesRegex(ValidationError,"跳过"):
            self.preview(steps=[1])
        self.recipe["cases"]["B.cub"]["MODE"] = "crop"
        result = self.preview(steps=[1])
        self.assertEqual([s["batch"] for s in result["steps"]],[2,0])
        self.assertIn("B-2.cub",result["steps"][1]["sources"][0]["source"])
        self.recipe["steps"][1]["params"]["TO"] = "${STEM}.cub"
        with self.assertRaisesRegex(ValidationError,"STEM"):
            self.preview()

    def test_recheck_rendered_names_values_and_missing_cases(self):
        self.parent["params"]["SAMPLE"] = "${UNDECLARED}"
        with self.assertRaisesRegex(ValidationError,"UNDECLARED"):
            self.call("write-file",recipe=self.recipe,path=str(self.f.root / "missing.pwf.json"))
        self.parent["params"]["SAMPLE"] = "${START}"
        del self.recipe["variables"]["START"]
        with self.assertRaisesRegex(ValidationError,"START"):
            self.preview()
        self.recipe["cases"]["A.cub"] = {"START":"invalid"}
        with self.assertRaisesRegex(ValidationError,"SAMPLE"):
            self.preview()
        self.recipe["cases"]["A.cub"] = {"START":"7","PATH":"../elsewhere.cub"}
        self.parent["params"]["TO"] = "${PATH}"
        with self.assertRaisesRegex(ValidationError,"文件名"):
            self.preview()

    def test_each_kernel_is_an_existing_local_file_and_offline_only(self):
        from test_command_library import SOURCE, parameter, schema
        executable = self.f.tool.with_name("spiceinit")
        executable.write_text("DO NOT EXECUTE")
        executable.chmod(0o755)
        xml = executable.parent / "xml" / "spiceinit.xml"
        xml.write_text(schema("spiceinit", SOURCE +
                              parameter("WEB", "boolean", "<default><item>FALSE</item></default>") +
                              parameter("CK", "filename", "<fileMode>input</fileMode><internalDefault>Auto</internalDefault>")))
        params = dict(WEB="no", CK="${AUX}/${STEM}.bc")
        self.recipe = dict(title="离线", variables={"AUX":str(self.f.root)}, steps=[
            dict(name="spiceinit", bindings={"FROM":{"kind":"each"}}, params=params)])
        with patch("subprocess.Popen",side_effect=AssertionError("禁止启动程序")):
            self.call("save",recipe=self.recipe,id="",version=0)
            (self.f.root / "A.bc").write_bytes(b"A")
            with self.assertRaisesRegex(ValidationError,"B.bc"):
                self.preview()
            (self.f.root / "B.bc").write_bytes(b"B")
            result = self.preview()
            for name, call in zip(("A.bc","B.bc"),result["steps"],strict=True):
                self.assertIn("CK="+str(self.f.root/name),call["argvs"][0])
                self.assertIn("WEB=false",call["argvs"][0])
            params["WEB"] = "yes"
            with self.assertRaisesRegex(ValidationError,"WEB"):
                self.preview()

    @unittest.skipIf(CommandJobs.disabled_reason(), "需要命令隔离")
    def test_simulated_branch_reuse_and_case_edit(self):
        run = self.wait(self.f.launch(self.recipe,self.ids))
        self.assertEqual(run["status"],"succeeded",run["log"])
        self.assertEqual(run["step_count"],2)
        self.assertEqual(len(run["skipped"]),2)
        self.assertEqual(run["recipe"],self.recipe)
        self.assertEqual(Path(run["outputs"][1]["path"]).read_bytes(),b"IsisCube A.cub@5@6")
        check = self.preview(steps=[1])
        payload = dict(recipe=self.recipe,ids=self.ids,steps=[1],token=check["token"])
        summary = outline("pipeline",command_plan(self.f.service,self.tid,"pipeline",payload))
        self.assertIn("实际执行 1 次 · 条件跳过 1 次 · 复用 1 次",summary)
        self.assertNotIn("1. crop",summary)
        self.assertIn("2. crop",summary)
        swapped = self.call("preview",recipe=self.recipe,ids=self.ids[::-1],steps=[1])
        self.assertNotIn("reuse",swapped["step_roles"])
        self.recipe["cases"]["A.cub"] = {"START":"3"}
        self.assertEqual(self.preview(steps=[1])["step_roles"],["dependency","selected"])
        del self.recipe["cases"]["A.cub"]
        self.recipe["cases"]["B.cub"]["MODE"] = "crop"
        self.assertEqual(self.preview(steps=[1])["step_roles"],["reuse","selected","dependency","selected"])
        self.recipe["variables"]["END"] = "8"
        self.assertEqual(self.preview(steps=[1])["step_roles"],["dependency","selected"]*2)
