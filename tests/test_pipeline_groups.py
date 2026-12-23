"""逐景处理后汇总。只在临时目录里运行模拟程序，核实顺序和具体文件内容。"""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

from planetary_workbench import asp_library, command_api, command_library, pipelines
from planetary_workbench.command_jobs import CommandJobs
from planetary_workbench.domain import ValidationError
from test_command_jobs import CommandFixture, XML
from test_pipeline_chains import step
from test_pipelines import crop, previous, recipe


def group(source=0, output="out.cub", index=None):
    binding = dict(kind="group", step=source, output=output)
    if index is not None:
        binding["index"] = index
    return binding


@unittest.skipIf(CommandJobs.disabled_reason(), "当前 Linux 缺少写入隔离")
class GroupExecution(CommandFixture):
    def setUp(self):
        super().setUp()
        self.prefix = self.root / "tools"
        folder = self.prefix / "bin"
        (folder / "xml").mkdir(parents=True)
        (folder / "xml/crop.xml").write_text(XML)
        binary = folder / "crop"
        binary.write_text("""#!/usr/bin/python3 -B
import sys
from pathlib import Path
args = dict(v.split('=', 1) for v in sys.argv[1:])
Path(args["TO"]).write_text(Path(args["FROM"]).read_text() + "@" + args["SAMPLE"])
""")
        binary.chmod(0o755)
        for command in ("bundle_adjust", "stereo", "point2dem", "mapproject_single", "ipfind", "ipmatch"):
            for tool in asp_library.binaries(command):
                script = folder / tool
                script.write_text("#!/usr/bin/python3 -B\nraise AssertionError('只检查计划')")
                script.chmod(0o755)
        self.service.dependencies.configure({"prefix": str(self.prefix), "isisdata": None})
        self.ids = []
        for name in ["R", "L"]:
            image = self.root / (name + ".cub")
            image.write_text("IsisCube " + name)
            self.service.catalog.import_path(self.tid, str(image))
            self.ids.append(next(i["id"] for i in self.service.catalog.references(self.tid) if i["path"] == str(image)))
        self.first = crop({"kind": "each"})
        self.second = crop(previous(), "3", "ready.cub")
        self.gather = step("bundle_adjust", dict(IMAGES=group()), OUTPUT="ba")

    def call(self, path, body):
        return command_api.dispatch(self.service, self.tid, path.split("/"), "POST", lambda: body)

    def compile(self, *steps):
        return pipelines.Flow(self.service, self.tid, recipe(*steps)).compile(self.ids)["steps"]

    def test_execute_group_once_then_feed_its_result_to_the_next_step(self):
        script = self.root / "combine.py"
        script.write_text("""from pathlib import Path
import sys
a, b, left, right, target = map(Path, sys.argv[1:])
target.write_text("|".join(f.read_text() for f in (a,b,left,right)))
""")
        spec = dict(id="combine", title="模拟汇总", program=str(script), python=sys.executable,
                    parameters=[dict(type="input", name="ALL", required=True, multiple=True),
                                dict(type="input", name="LEFT", required=True, suffixes=[".cub"]),
                                dict(type="input", name="RIGHT", required=True, suffixes=[".cub"]),
                                dict(type="output", name="OUT", required=True, suffixes=[".cub"])])
        tool = self.call("custom", dict(spec=spec, replace=False))
        combine = step(tool["name"], dict(ALL=group(1, "ready.cub"), LEFT=group(index=1), RIGHT=group(index=0)),
                       OUT="combined.cub")
        final = crop(previous("combined.cub", 2), "4", "final.cub")
        flow = recipe(self.first, self.second, combine, final)
        saved = self.call("pipelines/save", dict(id="", version=0, recipe=flow))
        body = dict(recipe=saved["recipe"], ids=self.ids)
        check = self.call("pipelines/preview", body)
        self.assertEqual(len(check["steps"]), 6)
        self.assertIn("整组", check["steps"][4]["label"])
        started = self.call("pipelines/start", dict(body, token=check["token"]))
        state = self.wait(started)
        self.assertEqual(state["status"], "succeeded", (state["message"], state["log"][-800:]))
        self.assertEqual([(i["batch"], i["step_no"]) for i in state["outputs"]],
                         [(1,1), (1,2), (2,1), (2,2), (0,3), (0,4)])
        self.assertEqual(Path(state["outputs"][-1]["path"]).read_text(),
                         "IsisCube R@2@3|IsisCube L@2@3|IsisCube L@2|IsisCube R@2@4")
        self.assertEqual((self.root / "R.cub").read_text(), "IsisCube R")

    def test_stereo_adjustments_follow_selected_scene_after_gather(self):
        stereo = step("stereo", dict(LEFT=group(index=1), RIGHT=group(index=0),
                                     ADJUSTMENTS=dict(kind="run", step=1)), OUTPUT="pair")
        dem = step("point2dem", dict(CLOUDS=previous("pair-PC.tif", 2)), OUTPUT="terrain")
        first, second, bundle, pair, terrain = self.compile(self.first, self.gather, stereo, dem)
        self.assertEqual([i["from_step"] for i in bundle["sources"]], [0,1])
        self.assertEqual([i["from_step"] for i in pair["sources"]], [1,0,2,2])
        self.assertEqual([i["output"] for i in pair["sources"][2:]], bundle["outputs"][::-1])
        self.assertEqual(terrain["sources"][0]["from_step"], 3)
        self.assertEqual([s["batch"] for s in (first, second, bundle, pair, terrain)], [1,2,0,0,0])

    @unittest.skipUnless(shutil.which("node"), "缺少 Node，跳过编辑器默认关联测试")
    def test_editor_defaults_reuse_actual_prior_outputs(self):
        def defaults(*commands):
            definitions = [command_library.detail(str(self.prefix), name) for name in commands]
            script = Path(pipelines.__file__).parent / "web/pipeline_fields.js"
            output = subprocess.check_output(["node", "-e", """
global.window={};
require(process.argv[1]);
require(require("path").join(require("path").dirname(process.argv[1]),"pipeline_graph.js"));
const definitions=JSON.parse(require("fs").readFileSync(0,"utf-8")),steps=[];
for(const [i,def] of definitions.entries())steps.push(window.newPipelineStep(def,i,steps,definitions));
const graph=window.pipelineDiagramModel.model(steps,definitions,2);
process.stdout.write(JSON.stringify({steps,graph}));
""", str(script)], input=json.dumps(definitions).encode(), timeout=10)
            body = json.loads(output)
            compiled = self.compile(*body["steps"])
            graph = body["graph"]
            self.assertFalse(graph["missing"])
            self.assertEqual(graph["calls"], len(compiled))
            self.assertEqual([e for r in graph["rows"] for e in r["errors"]], [])
            return compiled

        for bundle in ([], ["bundle_adjust"]):
            with self.subTest(bundle=bundle):
                steps = defaults("crop", *bundle, "stereo", "point2dem", "mapproject_single")
                stereo, dem, ortho = steps[-3:]
                self.assertEqual(len(steps), len(bundle) + 5)
                self.assertEqual([s["from_step"] for s in stereo["sources"][:2]], [0, 1])
                self.assertEqual(dem["sources"][0]["from_step"], len(steps)-3)
                self.assertEqual([s["from_step"] for s in ortho["sources"][:2]], [0, len(steps)-2])
                self.assertTrue(ortho["sources"][1]["output"].endswith("-DEM.tif"))
                if bundle:
                    self.assertEqual(ortho["sources"][-1]["from_step"], 2)
        find, match = defaults("crop", "ipfind", "ipmatch")[-2:]
        self.assertEqual([s["from_step"] for s in find["sources"]], [0,1])
        self.assertEqual([s["from_step"] for s in match["sources"]], [0,1,2,2])

    def test_invalid_phase_references_and_missing_scene(self):
        for steps in [
            [self.first, self.gather, crop({"kind":"each"})],
            [self.first, self.gather, crop(previous())],
            [self.first, self.gather, crop(group(source=1,index=0))],
            [self.first, crop(group())],
            [self.first, crop(group(index=2))],
            [self.first, crop(group(index=True))],
            [self.first, crop(group(output="other.cub", index=0))],
            [crop(dict(kind="input", index=0)), self.gather],
            [self.first, step("bundle_adjust", dict(IMAGES=group(index=0)), OUTPUT="ba")],
        ]:
            with self.subTest(steps=steps), self.assertRaises(ValidationError):
                self.compile(*steps)

    def test_independent_work_must_not_silently_repeat(self):
        for bindings in [dict(IMAGES=dict(kind="all")), dict(IMAGES=group())]:
            whole = step("bundle_adjust", bindings, OUTPUT="whole")
            if bindings["IMAGES"]["kind"] == "all":
                with self.assertRaisesRegex(ValidationError, "重复处理"):
                    self.compile(self.first, whole)
            else:
                with self.assertRaisesRegex(ValidationError, "重复处理"):
                    self.compile(self.first, crop(dict(kind="input",index=0)), whole)
