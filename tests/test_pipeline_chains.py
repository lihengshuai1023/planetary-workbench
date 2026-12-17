"""流程里成组的平差、特征和撞击坑成果必须跟随对应影像。仅使用临时模拟工具。"""
import csv
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from planetary_workbench import asp_library, pipelines
from planetary_workbench.command_jobs import CommandJobs
from planetary_workbench.domain import ValidationError
from test_command_jobs import CommandFixture
from test_matchcrater import GTIFF
from test_yolo_handoff import MATCHER, RUNNER, register


def step(name, bindings, **params):
    return dict(name=name, params=params, bindings=bindings)


ALL = dict(kind="all")
PRIOR = dict(kind="run", step=0)


@unittest.skipIf(CommandJobs.disabled_reason(), "当前 Linux 缺少写入隔离")
class PipelineChains(CommandFixture):
    def setUp(self):
        super().setUp()
        self.prefix = self.root / "tools"
        (self.prefix / "bin").mkdir(parents=True)
        self.service.dependencies.configure({"prefix": str(self.prefix), "isisdata": None})

    def tool(self, name, code="raise AssertionError('只测试计划')"):
        script = self.prefix / "bin" / name
        script.write_text("#!/usr/bin/python3 -B\n" + code)
        script.chmod(0o755)

    def inputs(self, suffix):
        result = []
        for i, x in enumerate((14, 19)):
            path = self.root / str(i) / ("同名" + suffix)
            path.parent.mkdir()
            path.write_bytes((b"II*\0" if suffix==".tif" else b"IsisCube ") + bytes([x]))
            result.append(register(self.service, self.tid, path))
        return result

    def flow(self, *steps):
        return pipelines.Flow(self.service, self.tid, dict(title="虚拟步骤", steps=list(steps)))

    def test_adjustments_follow_image_identity(self):
        ids = self.inputs(".cub")
        for name in (*asp_library.BUNDLES, "stereo"):
            for tool in asp_library.binaries(name):
                self.tool(tool)
        for name in asp_library.BUNDLES:
            with self.subTest(command=name):
                flow = self.flow(
                    step(name, dict(IMAGES=ALL), OUTPUT="solve"),
                    step("stereo", dict(LEFT=dict(kind="input", index=1),
                                        RIGHT=dict(kind="input", index=0), ADJUSTMENTS=PRIOR), OUTPUT="run"))
                before, after = flow.compile(ids)["steps"]
                self.assertEqual(after["argv"][1:3], ["--bundle-adjust-prefix", "adjusted"])
                adjustments = [s for s in after["sources"] if "from_step" in s]
                self.assertEqual([s["output"] for s in adjustments], before["outputs"][::-1])
                self.assertEqual([s["local"] for s in adjustments],
                                 ["adjusted-input-001.adjust", "adjusted-input-002.adjust"])

    def test_feature_metric_and_references(self):
        self.tool("ipfind")
        self.tool("ipmatch")
        ids = self.inputs(".tif")
        for method, metric in (("ORB", "Hamming"), ("SIFT", "L2")):
            with self.subTest(method=method):
                flow = self.flow(step("ipfind", dict(IMAGES=ALL), METHOD=method),
                                 step("ipmatch", dict(IMAGES=ALL, FEATURES=PRIOR), OUTPUT="pairs"))
                before, after = flow.compile(ids)["steps"]
                self.assertEqual(after["argv"][1:3], ["--distance-metric", metric])
                links = [(s["from_step"], s["output"], s["local"]) for s in after["sources"] if "from_step" in s]
                self.assertEqual(links, [(0, name, name) for name in before["outputs"]])
                with self.assertRaisesRegex(ValidationError, "FEATURES"):
                    flow.prior("FEATURES", [dict(before["sources"][0], attrs=[])])
        with self.assertRaisesRegex(ValidationError, "FEATURES"):
            self.flow(step("ipfind", dict(IMAGES=dict(kind="input", index=0))),
                      step("ipmatch", dict(IMAGES=ALL, FEATURES=PRIOR), OUTPUT="pairs")).compile(ids)

    def test_reject_unrelated_or_forward_run(self):
        self.tool("ipfind")
        self.tool("ipmatch")
        self.tool("hillshade")
        source = step("hillshade", dict(IMAGE=dict(kind="each")), OUTPUT="shade.tif")
        for index in (0, 1, 2, -1):
            with self.subTest(index=index), self.assertRaisesRegex(ValidationError, "FEATURES"):
                self.flow(source, step("ipmatch", dict(IMAGES=ALL, FEATURES=dict(kind="run", step=index)),
                                      OUTPUT="matches"))

    def test_yolo_matchcrater_pair_uses_this_run_csv(self):
        self.tool("MatchCrater", MATCHER)
        self.tool("gdalinfo", f"print({json.dumps(GTIFF)!r})")
        runner = self.prefix / "模拟检测.py"
        runner.write_text(RUNNER)
        detector = self.prefix / "crater.py"
        for path in (detector, self.prefix/"utils.py", self.prefix/"v8x.pt"):
            path.write_text("fixture")
        ids = self.inputs(".tif")
        for image in self.root.glob("*/同名.tif"):
            image.with_suffix(".csv").write_text("不得读入同名外部表")
        recipe = dict(title="检测到匹配", steps=[
            step("yolo_crater", dict(IMAGES=ALL), OUTPUT="sample", DRAW="false", CONF="0.42"),
            step("matchcrater", dict(IMAGES=ALL, DETECTIONS=PRIOR), OUTPUT="pairs")])
        body = dict(recipe=recipe, ids=ids)
        with patch("planetary_workbench.yolo_crater._locations", return_value=(Path(sys.executable), detector)), \
                patch("planetary_workbench.yolo_crater._RUNNER", runner):
            _, match = pipelines.Flow(self.service, self.tid, recipe).compile(ids)["steps"]
            self.assertEqual(match["crater"]["csv"], ["sample-001.csv", "sample-002.csv"])
            self.assertEqual([s["local"] for s in match["sources"] if "from_step" in s],
                             ["input-001.csv","input-002.csv"])
            preview = pipelines.dispatch(self.service, self.tid, ["preview"], "POST", lambda: body)
            job = pipelines.dispatch(self.service, self.tid, ["start"], "POST",
                                     lambda: dict(body, token=preview["token"]))
            state = self.wait(job)
        self.assertEqual(state["status"], "succeeded", (state["message"], state["log"][-800:]))
        match_file = next(f for f in state["outputs"] if f["original_name"]=="pairs-matches.csv")
        with Path(match_file["path"]).open(encoding="utf-8-sig") as stream:
            row, = csv.DictReader(stream)
        self.assertEqual((float(row["x1_px"]), float(row["x2_px"])), (14,19))
        self.assertNotEqual(row["left"], row["right"])
