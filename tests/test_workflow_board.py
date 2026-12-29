"""任务规划按所选运行追溯，不混用同任务的其他成果。"""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from test_production import BOUNDS, shadow, wait_for
from test_production_rasters import AVAILABLE, PREFIX, prepare
from planetary_workbench import production_targets
from planetary_workbench.auditstate import atomic_json, fingerprint
from planetary_workbench.domain import ValidationError
from planetary_workbench.service import WorkbenchService
from planetary_workbench.workflow_board import GOALS, _camera_inputs, _controls, _order, board


def sample_inputs(root):
    app = WorkbenchService(root / "input-library")
    tid = app.store.create_task(dict(name="旧任务", goal="stereo_dem"))["id"]
    app.store.update_task(tid, dict(revision=1, task=dict(name="月球选片", goal="stereo_dem"), bounds=BOUNDS))
    for product in ("M013142801SE", "M013142817SE"):
        app.catalog.import_path(tid, str(shadow(root / (product + ".cub"), product)))
    app.catalog.select_all(tid, True)
    return app, tid


class WorkflowBoard(unittest.TestCase):
    def test_same_exposure_not_same_version(self):
        from planetary_workbench.workflow_board import _shared_inputs
        left=("nac","A","NACL")
        right=("nac","A","NACR")
        x,y,z={},{},{}
        cam=("version","input","sha")
        _shared_inputs([(x,{left:cam,right:cam}),(y,{left:cam}),(z,{right:("other","id","sha")})])
        self.assertEqual(x,dict(same_camera=1,review_camera=1))
        self.assertEqual(y,dict(same_camera=1,review_camera=0))
        self.assertEqual(z,dict(same_camera=0,review_camera=1))

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.app, self.tid = sample_inputs(self.root)
        self.store = self.app.store
        self.before = self.store.get_task(self.tid)
        self.inputs = self.app.catalog.references(self.tid)
        self.ids = {p["id"] for p in self.inputs}

    def test_reference_ready_for_image_plan_without_claiming_study_coverage(self):
        from planetary_workbench.workflow_path import describe
        for route in ("reference", "dom"):
            data = board(self.app, self.tid, dict(route=route))
            for region in (True, False):
                data["has_region"] = region
                for ready in (True, False):
                    data["reference_dem"] = dict(configured=True, metadata_ready=ready, preparation_ready=False)
                    stage, = [s for s in describe(data, self.inputs)["stages"] if s["name"] == "参考地形"]
                    self.assertEqual(stage["state"], "record" if ready else "wait")
                    self.assertEqual(stage["detail"], "已绑定，出图时核对覆盖" if ready else "")

    def test_view_does_not_switch_task_goal_or_select_inputs(self):
        for goal, route in GOALS.items():
            tid = self.store.create_task(dict(name="空任务", goal=goal))["id"]
            data = board(self.app, tid, {})
            self.assertEqual(data["route"], route)
            self.assertEqual(data["goal_route"], route)
            self.assertFalse(data["runnable"])
            self.assertFalse(data["has_region"])
            self.assertEqual(data["runs"], [])
            self.assertEqual(data["warnings"], [])
            if goal=="catalog":
                self.assertEqual(data["path"]["stages"],[])
                from planetary_workbench.workflow_path import describe
                data["acquisition"].update(searches=2,manifests=1,transfers={"paused":1,"running":1})
                steps=describe(data,[])["stages"]
                self.assertEqual([(s["name"],s["detail"]) for s in steps],
                                 [("在线检索","2 次"),("下载清单","1 份"),("传输批次","2 批")])
        result = board(self.app, self.tid, dict(route="dom", focus=None))
        self.assertEqual(result["goal_route"], GOALS["stereo_dem"])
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

    def test_mosaic_selection_excludes_known_terrain_and_auxiliary_layers(self):
        import json
        from planetary_workbench.archive_files import attrs
        for i, head in enumerate(({"workbench_role":"product", "height_reference":"sphere_1737400"},
                                  {"workbench_role":"contributors"}, {"workbench_product":"mosaic"}, {})):
            path = self.root / ("layer-"+str(i)+".TIF")
            path.write_bytes(b"test")
            self.app.catalog.import_references(self.tid, {path:attrs(path.stat())})
            with self.store.connection() as db:
                db.execute("UPDATE products SET metadata=json_set(metadata,'$.raster_metadata',json(?)) WHERE path=?",
                           (json.dumps(head), str(path)))
        self.assertEqual(board(self.app, self.tid, {"route":"mosaic"})["selected_non_ortho"], 0)
        self.app.catalog.select_all(self.tid, True)
        result = board(self.app, self.tid, {"route":"mosaic"})
        self.assertEqual((result["selected_inputs"], result["selected_tiffs"], result["selected_non_ortho"]),
                         (6, 4, 2))
        self.assertNotIn("selected_non_ortho", board(self.app, self.tid, {"route":"dom"}))

    def test_plan_batch_exact_and_missing_local(self):
        from planetary_workbench.archive_files import attrs
        image = self.inputs[0]
        path = Path(image["path"])
        plan = dict(version=3, search_id="s", manifest_id="m", input_ids=[image["id"]], pending=["b"],
                    groups=[dict(scenes=["a","b"])], options=dict(mode="stereo"),
                    items=[dict(scene="a",local=dict(available=True,id=image["id"],path=str(path),
                                                   attrs=attrs(path.stat()))),
                           dict(scene="b",local=dict(available=False))])
        with self.app.transfers.store.connection() as db:
            db.executemany("""INSERT INTO download_jobs(id,task_id,search_id,manifest_id,target_directory,
                 plan_sha256,status,mode,attempts,created_at,updated_at) VALUES (?,?,?,?, '', '',?,'',1,?, '')""",
                 [("first",self.tid,"s","m","failed","1"),("exact",self.tid,"s","m","paused","2"),
                  ("other",self.tid,"s","different","running","3"),("wrong",self.tid,"s2","m","queued","4")])
        with patch("planetary_workbench.selection_apply.saved",return_value=plan), \
             patch.object(self.app.transfers,"get",side_effect=AssertionError("no reconcile")):
            selection = board(self.app,self.tid,{})["acquisition"]["selection"]
            self.assertEqual(selection["batch"]["id"],"exact")
            self.assertEqual(selection["stereo"]["primary_missing"],["b"])
            self.assertEqual(selection["layout"]["groups"],[dict(key="a+b",scenes=["a","b"])])
            self.assertNotIn("local",selection["layout"]["items"][0])
            self.assertFalse(selection["local_changed"])
            plan["manifests"]=[dict(id="m",files=1,scenes=["a"]),dict(id="different",files=2,scenes=["b"])]
            split=board(self.app,self.tid,{})["acquisition"]["selection"]
            self.assertEqual([p["missing"] for p in split["parts"]],[0,1])
            self.assertEqual(split["manifest_id"],"different")
            self.assertEqual(split["batch"]["id"],"other")
            self.assertEqual(plan["manifest_id"],"m")
            plan["options"]["mode"]="single"
            path.unlink()
            changed = board(self.app,self.tid,{})["acquisition"]["selection"]
            self.assertNotIn("stereo",changed)
            self.assertTrue(changed["local_changed"])
            self.assertEqual(changed["linked"],0)

    def test_dispatch_ticket_and_chain(self):
        from planetary_workbench import compute_queue
        state=dict(task_id=self.tid,id="a"*32,hash="c"*64,compute={"id":"first","ticket":"valid"})
        first=dict(id="first",task_id=self.tid,engine="production",run_id=state["id"],priority=1,
                   info=dict(title="地形融合",token=state["hash"]),status="blocked",
                   allocation={"ticket":"valid"},message="需核对",chain=dict(stages=[dict(mode="final_ortho")]))
        child=dict(first,id="child",run_id=None,precursor="first",status="held",chain=None,
                   info=dict(title="最终正射",token="d"*64))
        with self.store.connection() as db:
            compute_queue.schema(db)
            for row in (first,child):
                payload=compute_queue.pack(dict(hash=row["info"]["token"],options=dict(parent_id=state["id"])))
                db.execute("INSERT INTO compute_orders VALUES (?,?,?,?,?,?,?)",
                           (row["id"],self.tid,row["status"],1,row["info"]["token"],compute_queue.meta(row),payload))
        order = _order(self.app,state)
        self.assertEqual(order["remaining"],["最终正射"])
        self.assertFalse(order["successor"])
        with self.assertRaises(ValidationError):
            _order(self.app,dict(state,compute=dict(id="first",ticket="old")))
        with self.store.connection() as db:
            compute_queue.save(db,first,status="succeeded",successor=child["id"])
        self.assertEqual(_order(self.app,state)["id"],"child")
        with self.store.connection() as db:
            compute_queue.save(db,child,precursor="other")
        with self.assertRaises(ValidationError):
            _order(self.app,state)

    def test_camera_inputs_by_path_and_attrs(self):
        folder=self.root/"run"
        snap=dict(images=self.inputs,options={"mode":"ortho"})
        files=[dict(name="same.cub",role="product",attrs=[0,0,100,n]) for n in (1,2)]
        completed=[dict(id=str(i),kind="camera",files=[file]) for i,file in enumerate(files)]
        state=dict(status="succeeded",completed=completed+[dict(kind="ortho")]*2)
        refs=[dict(id=str(i),path=str(folder/"results"/str(i)/"same.cub"),size=100,mtime_ns=i+1) for i in range(2)]
        self.assertEqual(_camera_inputs(folder,snap,state,{},refs),
                         dict(registered=2,total=2,guided=True,ids=["0","1"]))
        refs[1]["mtime_ns"]=9
        self.assertEqual(_camera_inputs(folder,snap,state,{},refs)["ids"],[])
        self.assertIsNone(_camera_inputs(folder,snap,state,{"0":"invalid"},refs))
        self.assertIsNone(_camera_inputs(folder,dict(snap,camera_solution={"id":"adjusted"}),state,{},refs))

    def test_camera_preparation_only_for_current_inputs(self):
        folder=self.store.data_dir/"production"/self.tid/("a"*32)
        folder.mkdir(parents=True)
        snap=dict(task_id=self.tid,revision=self.before["revision"],region=self.before["region"],
                  images=self.inputs,steps=[],options=dict(mode="camera"))
        atomic_json(folder/"snapshot.json",snap)
        atomic_json(folder/"state.json",dict(id=folder.name,task_id=self.tid,revision=snap["revision"],
                    hash=fingerprint(snap),count=0,completed=[],created_at="2025",status="paused"))
        entry,=board(self.app,self.tid,{})["lineage"]
        self.assertTrue(entry["preparation"])
        self.assertFalse(board(self.app,self.tid,dict(focus=None))["lineage"])
        self.app.catalog.select(self.tid,[self.inputs[0]["id"]])
        self.assertFalse(board(self.app,self.tid,{})["lineage"])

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
        self.assertEqual(history["solution_sha256"], binding["solution_sha256"])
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
        self.assertEqual(data["path"]["stages"][1]["state"], "review")
        self.assertTrue(any(broken.name[:8] in s for s in data["warnings"]))
        listed = self.app.production.list(self.tid)
        self.assertEqual([item["id"] for item in listed["items"]], [child.name])
        self.assertTrue(listed["issues"])

    def test_dom_uses_frozen_orthos_even_without_direct_images(self):
        run = self.store.data_dir / "production" / self.tid / ("a" * 32)
        run.mkdir(parents=True)
        parent = run.with_name("d" * 32)
        parent.mkdir()
        source = dict(task_id=self.tid, revision=self.before["revision"], region=self.before["region"],
                      images=self.inputs, steps=[], options=dict(mode="stereo_dom"))
        atomic_json(parent/"snapshot.json", source)
        atomic_json(parent/"state.json", dict(id=parent.name, task_id=self.tid, revision=source["revision"],
                    hash=fingerprint(source), count=0, completed=[], created_at="2024", status="succeeded"))
        snapshot = dict(task_id=self.tid, revision=self.before["revision"], region=self.before["region"],
                        images=[], steps=[], options=dict(mode="dom_fusion", ortho_ids=["ortho-1", "ortho-2", "ortho-3"]),
                        upstream=dict(id=parent.name, hash=fingerprint(source), revision=source["revision"], files=[], reports={}))
        atomic_json(run/"snapshot.json", snapshot)
        atomic_json(run/"state.json", dict(id=run.name, task_id=self.tid, revision=snapshot["revision"],
                    hash=fingerprint(snapshot), count=0, completed=[], created_at="2025", status="succeeded"))
        data = board(self.app, self.tid, dict(route="stereo_dom", focus=run.name))
        self.assertEqual(data["lineage"][0]["ortho_inputs"], 3)
        self.assertIsNone(data["lineage"][0]["matches_selection"])
        self.assertFalse(data["unverified_chain"])
        step = data["path"]["stages"][1]
        self.assertEqual(step["name"], "上游正射")
        self.assertIn("3 景", step["detail"])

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
