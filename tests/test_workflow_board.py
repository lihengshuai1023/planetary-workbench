"""任务规划按所选运行追溯，不混用同任务的其他成果。"""
from pathlib import Path
import tempfile
import unittest

from test_production import BOUNDS, shadow, wait_for
from test_production_rasters import AVAILABLE, PREFIX, prepare
from planetary_workbench import production_targets
from planetary_workbench.auditstate import atomic_json, fingerprint
from planetary_workbench.domain import ValidationError
from planetary_workbench.service import WorkbenchService
from planetary_workbench.workflow_board import GOALS, _controls, board


def sample_inputs(root):
    app = WorkbenchService(root / "input-library")
    tid = app.store.create_task(dict(name="旧任务", goal="stereo_dem"))["id"]
    app.store.update_task(tid, dict(revision=1, task=dict(name="月球选片", goal="stereo_dem"), bounds=BOUNDS))
    for product in ("M013142801SE", "M013142817SE"):
        app.catalog.import_path(tid, str(shadow(root / (product + ".cub"), product)))
    app.catalog.select_all(tid, True)
    return app, tid


class WorkflowBoard(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.app, self.tid = sample_inputs(self.root)
        self.store = self.app.store
        self.before = self.store.get_task(self.tid)
        self.inputs = self.app.catalog.references(self.tid)
        self.ids = {p["id"] for p in self.inputs}

    def test_view_does_not_switch_task_goal_or_select_inputs(self):
        for goal, route in GOALS.items():
            tid = self.store.create_task(dict(name="空任务", goal=goal))["id"]
            data = board(self.app, tid, {})
            self.assertEqual(data["route"], route)
            self.assertFalse(data["runnable"])
            self.assertFalse(data["has_region"])
            self.assertEqual(data["runs"], [])
            self.assertEqual(data["warnings"], [])
        result = board(self.app, self.tid, dict(route="dom", focus=None))
        self.assertEqual(result["target"], "external_dom")
        self.assertEqual(result["nodes"][-1]["id"], "external_dom")
        self.assertFalse(result["unverified_chain"])
        self.assertEqual(result["selected_inputs"], 2)
        self.assertEqual(set(result["selected_ids"]), self.ids)
        self.assertEqual(self.store.get_task(self.tid), self.before)
        self.assertEqual(self.app.catalog.references(self.tid), self.inputs)
        self.assertFalse((self.store.data_dir / "production").exists())
        self.assertFalse((self.store.data_dir / "control").exists())
        for body in (["run"], {"route": "run"}, {"route": []}, {"focus": "../old"}, {"focus": "e"*32},
                     {"focus": True}, {"id": self.tid}):
            with self.subTest(body=body), self.assertRaises(ValidationError):
                board(self.app, self.tid, body)

    def test_mosaic_route_and_matching_audit(self):
        from planetary_workbench.jobs import snapshot_for
        import json
        frozen=snapshot_for(self.before,self.inputs)
        with self.store.connection() as db:
            db.execute("""INSERT INTO runs(id,task_id,snapshot,status,created_at,checked_count,total_count)
                          VALUES (?,?,?,'completed','2026-12-24',2,2)""",("audit", self.tid,json.dumps(frozen)))
        data=board(self.app,self.tid,dict(route="mosaic"))
        self.assertEqual([n["id"] for n in data["nodes"]],["input_audit","mosaic"])
        self.assertEqual(data["selected_tiffs"],0)
        self.assertEqual(data["audit"]["count"],2)
        self.assertTrue(data["audit"]["current"])
        self.app.catalog.select_all(self.tid,False)
        self.assertFalse(board(self.app,self.tid,dict(route="catalog"))["audit"]["current"])

    def test_latest_or_bound_version_and_no_reconciliation_side_effects(self):
        folder = self.store.data_dir / "control" / self.tid / ("a"*32)
        work = folder / "solutions" / ("b"*32)
        work.mkdir(parents=True)
        versions = [dict(id=k*32, sha256=k*64, summary=dict(points=n, measures=2*n, components=[1]))
                    for k, n in (("c", 51), ("d", 22))]
        run = dict(task_id=self.tid, id=folder.name, created_at="2026-01-01", revision=self.before["revision"],
                   inputs=self.inputs, versions=versions, status="succeeded")
        atomic_json(folder/"state.json", run)
        binding = dict(run_id=folder.name, version=versions[-1]["id"], id=work.name, solution_sha256="e"*64)
        solution = dict(binding, task_id=self.tid, created_at="2026-01-02", status="succeeded",
                        network_sha256=versions[-1]["sha256"])
        atomic_json(work/"state.json", solution)
        self.assertEqual(board(self.app, self.tid, {})["network"]["points"], 51)
        history = _controls(self.app, self.before, set(), binding)
        self.assertEqual(history["points"], 22)
        self.assertEqual(history["solution"], work.name)
        atomic_json(work/"state.json", dict(solution, network_sha256=versions[0]["sha256"]))
        with self.assertRaises(ValidationError):
            _controls(self.app, self.before, self.ids, binding)
        atomic_json(work/"state.json", dict(solution, status="running", version=versions[0]["id"],
                                                network_sha256=versions[0]["sha256"]))
        orphan = folder.parent / ("e"*32)
        orphan.mkdir()
        atomic_json(orphan/"state.json", dict(run, id=orphan.name, created_at="2025", status="running"))
        before = {p: p.read_bytes() for p in folder.parent.rglob("*") if p.is_file()}
        self.assertEqual(board(self.app, self.tid, {})["network"]["solution_state"], "running")
        self.assertEqual({p: p.read_bytes() for p in folder.parent.rglob("*") if p.is_file()}, before)

    def test_missing_parent_and_unreadable_sibling(self):
        parent = self.store.data_dir / "production" / self.tid
        child = parent / ("a"*32)
        broken = parent / ("b"*32)
        child.mkdir(parents=True)
        broken.mkdir()
        snap = dict(task_id=self.tid, revision=self.before["revision"], region=self.before["region"],
                    images=[], steps=[], options=dict(mode="final_ortho"), upstream={"id": "d"*32})
        atomic_json(child/"snapshot.json", snap)
        atomic_json(child/"state.json", dict(id=child.name, task_id=self.tid, revision=snap["revision"],
                    hash=fingerprint(snap), count=0, completed=[], created_at="2025", status="succeeded"))
        (broken/"state.json").write_text("incomplete")
        data = board(self.app, self.tid, dict(route="stereo_dom", focus=child.name))
        self.assertTrue(data["unverified_chain"])
        self.assertTrue(any("上游" in s for s in data["warnings"]))
        self.assertTrue(any(broken.name[:8] in s for s in data["warnings"]))
        listed = self.app.production.list(self.tid)
        self.assertEqual([item["id"] for item in listed["items"]], [child.name])
        self.assertTrue(listed["issues"])

    @unittest.skipUnless(AVAILABLE and PREFIX, "需要 GDAL 科研环境")
    def test_real_report_and_changed_inputs_target_and_area(self):
        service, tid, ids = prepare(self.root, PREFIX)
        goals = production_targets
        settings = dict(goals.presets()["standard"]["values"], dom_m=15, repeat=2)
        target = goals.save(service.store, tid, dict(version=0, settings=settings))
        service.catalog.select(tid, ids)
        opts = dict(mode="mosaic", image_ids=ids, resolution_m=30, confirm_ortho=True, target_version=target["version"])
        plan = service.production.plan(tid, opts)
        self.assertTrue(plan["runnable"], plan["blockers"])
        run = service.production.start(tid, dict(options=opts, hash=plan["hash"]))
        result = wait_for(service.production, tid, run["id"], timeout=25)
        self.assertEqual(result["status"], "succeeded", result["error"])
        data = board(service, tid, dict(route="dom"))
        self.assertFalse(data["warnings"])
        entry, = data["lineage"]
        self.assertTrue(entry["current"] and entry["target_match"] and entry["matches_selection"])
        self.assertTrue(entry["related"])
        layer, = entry["layers"]
        stats = result["completed"][0]["result"]["raster"]
        self.assertEqual((layer["valid"],layer["area"]), (stats["valid_pixels"], stats["area_pixels"]))
        self.assertEqual(layer["target"], result["target_report"]["results"][0])
        self.assertEqual(layer["target"]["accuracy_status"], "not_evaluated")
        self.assertFalse(layer["target"]["spacing_ok"])
        self.assertFalse(board(service, tid, dict(route="dem"))["lineage"])
        self.assertFalse(board(service, tid, dict(route="dem", focus=run["id"]))["lineage"][0]["related"])
        with self.assertRaises(ValidationError):
            board(self.app, self.tid, dict(focus=run["id"]))
        service.catalog.select(tid, ids[:1])
        goals.save(service.store, tid, dict(version=target["version"], settings=None))
        entry = board(service, tid, dict(route="dom"))["lineage"][0]
        self.assertFalse(entry["matches_selection"])
        self.assertFalse(entry["target_match"])
        service.catalog.select(tid, [])
        service.store.update_task(tid, dict(revision=2, task=dict(name="变更范围"), bounds=BOUNDS))
        self.assertFalse(board(service, tid, dict(route="dom"))["lineage"])
        (self.root / "left.tif").write_bytes(b"broken")
        entry = board(service, tid, dict(route="dom", focus=run["id"]))["lineage"][0]
        self.assertIsNone(entry["matches_selection"])
        self.assertFalse(entry["current"])
        self.assertFalse(entry["region"])
        self.assertTrue(entry["invalid"])
        self.assertEqual(entry["layers"], [])
