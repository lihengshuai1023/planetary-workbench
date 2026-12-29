"""通过命令库路由验证自定义流程，仅在临时任务中执行合成工具。"""

from pathlib import Path
import sys
import unittest

from planetary_workbench import command_api
from planetary_workbench.command_jobs import CommandJobs
from planetary_workbench.domain import ConflictError, ValidationError
from planetary_workbench.service import WorkbenchService
from test_command_jobs import CommandFixture, XML


def crop(source, sample="2", output="out.cub"):
    return dict(name="crop", params=dict(SAMPLE=sample, TO=output), bindings={"FROM": source})


def previous(name="out.cub", index=0):
    return dict(kind="step", step=index, output=name)


def recipe(*steps):
    return {"title": "逐景处理", "steps": list(steps)}


class PipelineRoutes(CommandFixture):
    def setUp(self):
        super().setUp()
        self.other = self.service.store.create_task({"name": "第二个任务"})["id"]
        prefix = self.root / "tools"
        xml = prefix / "bin/xml/crop.xml"
        xml.parent.mkdir(parents=True)
        xml.write_text(XML)
        self.tool = prefix / "bin/crop"
        self.tool.write_text("""#!/usr/bin/python3 -B
import sys, time
from pathlib import Path
args = dict(v.split('=', 1) for v in sys.argv[1:])
data = Path(args["FROM"]).read_bytes()
sample = args["SAMPLE"]
print("crop-" + sample, flush=True)
Path(args["TO"]).write_bytes(data + b"@" + sample.encode())
if sample == "70":
    sys.exit(7)
if sample == "71":
    time.sleep(20)
if sample == "72" and not Path(__file__).with_name("ready").exists():
    sys.exit(9)
""")
        self.tool.chmod(0o755)
        self.service.dependencies.configure({"prefix": str(prefix), "isisdata": None})
        self.first = crop({"kind": "each"})
        self.flow = recipe(self.first, crop(previous(), "4"))

    def call(self, route, body=None, task=None):
        return command_api.dispatch(self.service, task or self.tid, route.split("/"),
                                    "GET" if body is None else "POST", lambda: body)

    def image(self, name, task=None):
        path = self.root / name
        path.write_bytes(b"IsisCube " + name.encode())
        catalog = self.service.catalog
        catalog.import_path(task or self.tid, str(path))
        return next(i["id"] for i in catalog.references(task or self.tid) if i["path"] == str(path))

    def launch(self, flow, ids):
        body = dict(recipe=flow, ids=ids)
        check = self.call("pipelines/preview", body)
        return self.call("pipelines/start", dict(body, token=check["token"]))

    @unittest.skipIf(CommandJobs.disabled_reason(), "需要命令隔离")
    def test_retry_reuses_only_valid_steps_after_reopening(self):
        first = self.image("retry.cub")
        for corrupt in (False, True):
            with self.subTest(corrupt=corrupt):
                ready = self.tool.with_name("ready")
                ready.unlink(missing_ok=True)
                run = self.wait(self.launch(recipe(self.first, crop(previous(), "72")), [first]))
                self.assertEqual((run["status"], run["completed_steps"]), ("failed", 1), run["log"])
                self.assertGreater(run["checkpoint_bytes"], 0)
                self.assertFalse(run["outputs"])
                pending = Path(run["log_path"]).parent / "pending"
                if corrupt:
                    (pending / "001-out.cub").write_bytes(b"corrupt")
                ready.touch()
                self.service = WorkbenchService(self.service.store.data_dir)
                self.jobs = self.service.commands
                route = run["id"] + "/resume"
                with self.assertRaises(KeyError):
                    self.call(route, {}, task=self.other)
                result = self.wait(self.call(route, {}))
                self.assertEqual(result["status"], "succeeded", result["log"])
                self.assertEqual(result["id"], run["id"])
                self.assertEqual(result["auto_register"]["added"], 1)
                self.assertEqual(result["reused_steps"], int(not corrupt))
                self.assertEqual(result["log"].count("crop-2"), 1 + int(corrupt))
                self.assertFalse(pending.exists())
                self.assertEqual(Path(result["outputs"][-1]["path"]).read_bytes(), b"IsisCube retry.cub@2@72")
                with self.assertRaises(ConflictError):
                    self.call(route, {})

    @unittest.skipIf(CommandJobs.disabled_reason(), "需要命令隔离")
    def test_retry_rechecks_original_files_and_tools(self):
        key = self.image("stale.cub")
        run = self.wait(self.launch(recipe(self.first, crop(previous(), "72")), [key]))
        (self.root / "stale.cub").write_bytes(b"IsisCube changed")
        with self.assertRaises((ValidationError, ConflictError)):
            self.call(run["id"] + "/resume", {})
        self.assertFalse((Path(run["log_path"]).parent / "results").exists())

    def test_template_reusable_without_inputs_and_stale_update_or_delete(self):
        create = dict(id="", version=0, recipe=self.flow)
        saved = self.call("pipelines/save", create)
        self.assertEqual(saved["recipe"], self.flow)
        self.assertEqual(saved["version"], 1)
        self.assertEqual(self.call("history"), [])
        self.service = WorkbenchService(self.service.store.data_dir)
        self.assertEqual(self.call("pipelines", task=self.other), [saved])
        with self.assertRaises(ConflictError):
            self.call("pipelines/save", create, self.other)
        version = dict(id=saved["id"], version=1)
        updated = self.call("pipelines/save", dict(version, recipe=recipe(self.first)), self.other)
        self.assertEqual(updated["version"], 2)
        self.assertEqual(updated["id"], saved["id"])
        with self.assertRaises(ConflictError):
            self.call("pipelines/save", dict(version, recipe=self.flow))
        with self.assertRaises(ConflictError):
            self.call("pipelines/remove", version)
        self.assertEqual(self.call("pipelines"), [updated])
        self.call("pipelines/remove", dict(version, version=2))
        self.assertEqual(self.call("pipelines", task=self.other), [])

    def test_reject_invalid_recipe_bindings_and_values_before_save(self):
        bad = [recipe(), recipe(*([self.first] * 33)), recipe(dict(self.first, name="gdal_mosaic")),
               recipe(crop(previous())), recipe(crop({"kind": "all"})),
               recipe(crop({"kind": "input", "index": False})), recipe(crop({"kind": "each", "path": "/x"})),
               recipe(crop({"kind": "each"}, "bad")), recipe(crop({"kind": "each"}, output="../x.cub")),
               recipe(dict(self.first, params={"TO": "x.cub", "FROM": "id"}))]
        for binding in (previous(index=1), previous(index=-1), previous("report.csv"),
                        previous("../x.cub"), dict(kind="run", step=0)):
            bad.append(recipe(self.first, crop(binding)))
        for flow in bad:
            with self.subTest(flow=flow), self.assertRaises(ValidationError):
                self.call("pipelines/save", dict(id="", version=0, recipe=flow))
        self.assertEqual(self.call("pipelines"), [])

    @unittest.skipIf(CommandJobs.disabled_reason(), "当前 Linux 缺少写入隔离")
    def test_reject_unknown_unused_and_unavailable_sources(self):
        a, b = self.image("a.cub"), self.image("b.cub")
        other = self.image("other.cub", self.other)
        fixed = recipe(crop({"kind": "input", "index": 0}))
        for flow, ids in (
                (self.flow, []), (self.flow, [a, a]), (self.flow, [other]), (self.flow, ["/a.cub"]),
                (self.flow, [self.image("wrong.tif")]), (fixed, [a, b]), (fixed, []),
                (recipe(self.first, crop(previous("unrelated.cub"))), [a])):
            with self.subTest(ids=ids), self.assertRaises(ValidationError):
                self.call("pipelines/preview", dict(recipe=flow, ids=ids))
        self.assertEqual(self.call("history"), [])

    @unittest.skipIf(CommandJobs.disabled_reason(), "当前 Linux 缺少写入隔离")
    def test_preview_token_binds_order_params_task_and_tool(self):
        a, b = self.image("a.cub"), self.image("b.cub")
        body = dict(recipe=self.flow, ids=[a, b])
        token = self.call("pipelines/preview", body)["token"]
        changes = (dict(ids=[b, a]), dict(recipe=recipe(self.first, crop(previous(), "5"))))
        for diff in changes:
            with self.assertRaises(ConflictError):
                self.call("pipelines/start", dict(body, token=token, **diff))
        self.service.store.update_task(self.tid, {"revision": 1, "task": {"name": "改名"}, "bounds": None})
        with self.assertRaises(ConflictError):
            self.call("pipelines/start", dict(body, token=token))
        token = self.call("pipelines/preview", body)["token"]
        self.tool.write_text(self.tool.read_text() + "\n")
        with self.assertRaises(ConflictError):
            self.call("pipelines/start", dict(body, token=token))
        token = self.call("pipelines/preview", body)["token"]
        (self.root / "a.cub").write_bytes(b"changed")
        with self.assertRaises((ConflictError, ValidationError)):
            self.call("pipelines/start", dict(body, token=token))
        self.assertEqual(self.call("history"), [])

    @unittest.skipIf(CommandJobs.disabled_reason(), "当前 Linux 缺少写入隔离")
    def test_ordered_batches_independent_links_and_result_registration(self):
        names = ["B.cub", "A.cub"]
        ids = [self.image(n) for n in names]
        self.service.catalog.select(self.tid, [ids[1]])
        preview = self.call("pipelines/preview", dict(recipe=self.flow, ids=ids))
        self.assertEqual(preview["inputs"], names)
        self.assertEqual(len(preview["steps"]), 4)
        self.assertEqual(preview["steps"][3]["sources"][0]["source"], "第 3 步 · out.cub")
        self.assertEqual(self.call("history"), [])
        row = self.wait(self.launch(self.flow, ids))
        self.assertEqual(row["status"], "succeeded", row["log"])
        self.assertEqual((row["engine"], row["recipe"], row["input_ids"]), ("pipeline", self.flow, ids))
        self.assertEqual((row["step"], row["step_count"]), (4, 4))
        self.assertEqual(row["step_names"], [s["label"] for s in preview["steps"]])
        self.assertEqual(row["argvs"], [s["argvs"][0] for s in preview["steps"]])
        self.assertEqual(len(self.call("history")), 1)
        self.assertEqual(self.call("history", task=self.other), [])
        outputs = row["outputs"]
        self.assertEqual(row["auto_register"]["added"], 2)
        self.assertEqual([o["registered"] for o in outputs], [False, True, False, True])
        self.assertEqual(len(self.service.catalog.references(self.tid)), 4)
        for item in (outputs[1], outputs[3]):
            ref = self.service.catalog.detail(self.tid, item["product_id"])
            proof = ref["metadata"]["command_source"]
            self.assertEqual((proof["run_id"], proof["step"], proof["batch"], proof["command"]),
                             (row["id"], item["step"], item["batch"], "crop"))
            self.assertFalse(ref["selected"])
        self.assertEqual(len({o["name"] for o in outputs}), 4)
        for i, output in enumerate(outputs):
            expected = b"IsisCube " + names[i//2].encode()
            self.assertEqual((self.root / names[i//2]).read_bytes(), expected)
            self.assertEqual(Path(output["path"]).read_bytes(), expected + (b"@2@4" if i % 2 else b"@2"))
            self.assertEqual((output["step"], output["batch"], output["step_no"]), (i+1, i//2+1, i%2+1))
            self.assertEqual(output["original_name"], "out.cub")
        route = row["id"] + "/register"
        body = {"name": outputs[-1]["name"]}
        with self.assertRaises(KeyError):
            self.call(route, body, self.other)
        self.call(route, body)
        refs = self.service.catalog.list(self.tid)
        self.assertEqual([r["id"] for r in refs if r["selected"]], [ids[1]])
        self.assertIn(outputs[-1]["path"], [r["path"] for r in refs])
        Path(outputs[0]["path"]).write_bytes(b"changed")
        with self.assertRaises(ValidationError):
            self.call(route, {"name": outputs[0]["name"]})

    @unittest.skipIf(CommandJobs.disabled_reason(), "当前 Linux 缺少写入隔离")
    def test_failed_or_cancelled_step_publishes_nothing_and_stops_chain(self):
        ids = [self.image("a.cub")]
        for sample, status in (("70", "failed"), ("71", "cancelled")):
            with self.subTest(sample=sample):
                flow = recipe(self.first, crop(previous(), sample), crop(previous(index=1), "9"))
                run = self.launch(flow, ids)
                if status == "cancelled":
                    running = self.wait(run, marker="crop-71")
                    self.assertEqual((running["status"], running["step"]), ("running", 2))
                    self.call(run["id"] + "/cancel", {})
                row = self.wait(run)
                self.assertEqual(row["status"], status, row["log"])
                self.assertEqual(row["step"], 2)
                self.assertNotIn("crop-9", row["log"])
                self.assertIn(row["step_names"][1], row["message"])
                self.assertEqual(row["outputs"], [])
                folder = Path(row["log_path"]).parent
                self.assertFalse((folder / "results").exists())
                self.assertFalse(list(folder.glob("working-*")))
                self.assertEqual((self.root / "a.cub").read_bytes(), b"IsisCube a.cub")

    @unittest.skipIf(CommandJobs.disabled_reason(), "当前 Linux 缺少写入隔离")
    def test_custom_program_consumes_all_inputs_and_step_image(self):
        script = self.root / "统计.py"
        script.write_text("""import sys
from pathlib import Path
a, b, crop, target = map(Path, sys.argv[1:])
target.write_text("source,value\\n" + "".join(f"{f.name},{f.read_text()}\\n" for f in (a, b, crop)))
""")
        spec = dict(id="stats", title="合成统计", program=str(script), python=sys.executable,
                    parameters=[dict(type="input", name="IMAGES", required=True, multiple=True),
                                dict(type="input", name="RESULT", required=True, suffixes=[".cub"]),
                                dict(type="output", name="OUT", required=True, suffixes=[".csv"])])
        tool = self.call("custom", {"spec": spec, "replace": False})
        stats = dict(name=tool["name"], params={"OUT": "table.csv"},
                     bindings={"IMAGES": {"kind": "all"}, "RESULT": previous()})
        flow = recipe(crop({"kind": "input", "index": 1}), stats)
        row = self.wait(self.launch(flow, [self.image("a.cub"), self.image("b.cub")]))
        self.assertEqual(row["status"], "succeeded", row["log"])
        self.assertEqual(row["step_count"], 2)
        table = self.call(row["id"] + "/table/" + row["outputs"][-1]["name"])
        self.assertEqual([v[1] for v in table["rows"]], ["IsisCube a.cub", "IsisCube b.cub", "IsisCube b.cub@2"])
