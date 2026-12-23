"""Projection concurrency never bypasses the original output validation and order."""

import sys
import tempfile
import time
import unittest
from pathlib import Path
from threading import Barrier, Event
from unittest.mock import patch

from planetary_workbench import compute_resources, production_parallel as parallel
from planetary_workbench.auditstate import atomic_json
from planetary_workbench.production import document, inspect_report
from planetary_workbench.production_worker import STAGES, Worker, Stop
from planetary_workbench.domain import ValidationError


class ProjectionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.run = Path(tmp.name).resolve()
        (self.run / "results").mkdir()
        self.steps = [dict(id=f"ortho-{i}", index=i, kind="ortho", label=f"正射 {i}",
                           tools=["mapproject_single", "python"], dependencies=[f"camera-{i}", "terrain"])
                      for i in range(3)]
        self.ctx = w = Worker.__new__(Worker)
        w.grid = {"width": 50, "height": 41}
        w.opts = {"mode": "ortho"}
        w.plan = dict(steps=self.steps, images=[dict(id=i) for i in range(3)],
                      options=w.opts, grids={"output": w.grid}, budget={"threads": 2, "estimated_bytes": 999999999})
        w.state = dict(completed=[{"id": key, "files": []} for key in ("camera-0", "camera-1", "camera-2", "terrain")],
                       input_hashes={}, hash="initial", status="running")
        for rec in w.state["completed"]:
            (self.run / "results" / rec["id"]).mkdir()
        w.env = {"prefix": "/unused", "isisdata": None}
        w.run, w.fds, w.sources = self.run, (), []
        w.stop, w.derived, w.last_check = False, False, 0
        w.verify_environment = lambda: None
        self.host = dict(cpu=4, available_mib=6100, ram_mib=7010, free_mib=9900)
        self.enterContext(patch.object(compute_resources, "capacity", return_value=self.host))
        self.enterContext(patch("planetary_workbench.production_worker.isolated_environment", return_value={}))
        w.save(activity="准备")

    def project(self, w):
        self.assertEqual(w.image["id"], w.step["index"])
        (w.work / "map.tif").write_text(w.step["id"])
        w.deliver("map.tif", "product.tif")
        return {"unit": "test"}

    def process(self, stage, count=2, start=0):
        try:
            with patch.dict(STAGES, ortho=stage):
                parallel.run_ordered(self.ctx, self.steps[start:count])
        finally:
            self.assertFalse(list(self.run.glob("working-*")))
            self.assertNotIn("projection_steps", self.ctx.state)

    def reports(self):
        prefix = self.ctx.state["completed"]
        self.assertEqual(document(self.run / "state.json")["completed"], prefix)
        for index, report in enumerate(prefix[4:]):
            self.assertEqual(report, inspect_report(self.run, self.ctx.state, self.steps[index],
                                                    prefix[:4+index], full=True))
            file = self.run / "results" / report["id"] / "product.tif"
            self.assertEqual(file.read_text(), report["id"])
        return prefix[4:]

    def test_fast_second_step_waits_for_first_and_pause_drains_pair(self):
        both, ready = Barrier(2, timeout=5), Event()
        def stage(w):
            both.wait()
            if w.step["index"] == 1:
                answer = self.project(w)
                atomic_json(w.run / "request.json", dict(action="pause"))
                ready.set()
                return answer
            self.assertTrue(ready.wait(5))
            self.assertEqual(document(w.run / "state.json")["projection_steps"], ["ortho-0", "ortho-1"])
            self.assertFalse((w.run / "results" / "ortho-1").exists())
            return self.project(w)

        with self.assertRaises(Stop) as paused:
            self.process(stage, 3)
        self.assertEqual(paused.exception.status, "paused")
        reports = self.reports()
        self.assertEqual([s["id"] for s in reports], ["ortho-0", "ortho-1"])
        self.assertTrue(all(s["parallel_projections"] == ["ortho-0", "ortho-1"] for s in reports))
        (self.run / "request.json").unlink()
        self.process(self.project, 3, 2)
        self.assertNotIn("parallel_projections", self.reports()[2])

    def test_failure_after_committed_prefix_retries_only_second(self):
        def stage(w):
            if w.step["index"]:
                raise ValidationError("投影失败")
            return self.project(w)
        with self.assertRaisesRegex(ValidationError, "投影失败"):
            self.process(stage)
        self.assertEqual(len(self.reports()), 1)
        self.assertEqual(self.ctx.state["active_step"], "ortho-1")
        self.process(self.project, start=1)
        self.assertEqual(len(self.reports()), 2)

    def test_abort_first_terminates_second_subprocess_and_publishes_nothing(self):
        started = self.run / "started"
        def stage(w):
            if w.step["index"]:
                return w.invoke("python", [sys.executable, "-c",
                       "import time,pathlib;pathlib.Path('../started').touch();time.sleep(25)"], w.work, {})
            until = time.monotonic()+6
            while not started.exists() and time.monotonic() < until:
                time.sleep(.02)
            self.assertTrue(started.exists())
            raise ValidationError("第一景无效")
        start = time.monotonic()
        with self.assertRaisesRegex(ValidationError, "第一景无效"):
            self.process(stage)
        self.assertLess(time.monotonic()-start, 10)
        self.assertEqual(self.reports(), [])

    def test_cancel_both_and_detect_tampered_unpublished_file(self):
        ready = Barrier(2, timeout=5)
        def stage(w):
            answer = self.project(w)
            if not w.step["index"]:
                atomic_json(w.run / "request.json", dict(action="cancel"))
            ready.wait()
            return answer
        with self.assertRaises(Stop) as stopped:
            self.process(stage)
        self.assertEqual(stopped.exception.status, "cancelled")
        self.assertEqual(self.reports(), [])
        (self.run / "request.json").unlink()
        def corrupt(w):
            answer = self.project(w)
            if w.step["index"]:
                (w.out / "product.tif").write_bytes(b"changed")
            return answer
        with self.assertRaisesRegex(ValidationError, "已变化"):
            self.process(corrupt)
        self.assertEqual(len(self.reports()), 1)

    def test_admission_policy(self):
        ctx, pair = self.ctx, self.steps[:2]
        self.assertTrue(parallel.candidate(ctx.plan))
        self.assertTrue(parallel.admitted(ctx, pair))
        self.assertEqual(compute_resources.suggest("production", ctx.plan, self.host)["ram_mib"], 4096)
        for key in ("trace_m", "sun_m", "bundle", "pairs"):
            with patch.dict(ctx.opts, {key: True}):
                self.assertFalse(parallel.candidate(ctx.plan))
        with patch.dict(ctx.grid, tiling={}):
            self.assertFalse(parallel.candidate(ctx.plan))
        with patch.dict(ctx.plan, refresh={"base": "run"}):
            self.assertFalse(parallel.candidate(ctx.plan))
        with patch.dict(pair[1], batch=2):
            self.assertFalse(parallel.admitted(ctx, pair))
        with patch.dict(pair[1], dependencies=[pair[0]["id"]]):
            self.assertFalse(parallel.admitted(ctx, pair))
        for limitation in (dict(cpu=1), dict(free_mib=520), dict(available_mib=1500)):
            with patch.dict(self.host, limitation):
                self.assertFalse(parallel.admitted(ctx, pair))
        spec = dict(cpu=2, ram_mib=4096, scratch_mib=1024)
        for config in (dict(remote={"step": "ortho-1"}), dict(resources=dict(spec, cpu=1)),
                       dict(resources=dict(spec, ram_mib=2048)), dict(resources=dict(spec, scratch_mib=10))):
            with patch.dict(ctx.state, compute=config):
                self.assertFalse(parallel.admitted(ctx, pair))
        with patch.dict(ctx.state, compute=dict(resources=spec)):
            self.assertTrue(parallel.admitted(ctx, pair))
        with patch.dict(self.host, cpu=1):
            self.process(self.project)
            self.assertTrue(all("parallel_projections" not in r for r in self.reports()))
