"""Offline control handoff. No matcher, camera tool, or production worker is run."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import sys
import unittest

from planetary_workbench import control_recipe, control_network
from planetary_workbench.archive_files import attrs
from planetary_workbench.auditstate import atomic_json, fingerprint
from planetary_workbench.domain import ValidationError
from planetary_workbench.production import digest, document
from planetary_workbench.production_inputs import reference, describe_camera
from planetary_workbench.service import WorkbenchService
from test_processed_pairs import cube


class Recipe(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        svc = self.service = WorkbenchService(self.root / "state")
        self.addCleanup(svc.downloads.close)
        self.task = svc.store.create_task({"name": "只用指定立体对"})["id"]
        self.control = svc.control
        self.enterContext(patch.object(svc, "environment", return_value={"selected_prefix": sys.prefix}))
        self.enterContext(patch.object(control_network.edges, "_map_outlines", return_value={}))
        self.enterContext(patch.object(control_network.subprocess, "Popen"))
        for i, name in enumerate("ABCD"):
            svc.catalog.import_path(self.task, str(cube(self.root / (name+".cub"), i, "camera")))
        inputs = sorted(self.control.overview(self.task)["inputs"], key=lambda x: x["name"])
        self.ids = [row["id"] for row in inputs]
        a, b, c, _ = self.ids
        files = [{k: row[k] for k in ("id", "path", "size", "mtime_ns")} for row in inputs[:3]]
        self.recipe = dict(files=files,
                           pairs=[dict(left=b, right=a, method="asp_mgm"),
                                  dict(left=b, right=c),
                                  dict(left=c, right=a, backup_for=0, backup_below=80)],
                           backup_limits={"min_direct": 64})
        # Extra D is a control-only bridge; control input order differs from recipe order.
        self.body = dict(ids=self.ids[::-1], connections={"mode": "all"}, dem_recipe=self.recipe)

    def test_version_checks_and_normalisation(self):
        images = [reference(self.service.catalog.detail(self.task, key)) for key in self.ids]
        self.assertEqual(control_recipe.validate(self.recipe, images), self.recipe)
        pairs = {k:v for k,v in self.recipe.items() if k!="files"}
        self.assertEqual(control_recipe.validate_pairs(pairs, self.ids[:3]), pairs)
        with self.assertRaises(ValidationError):
            control_recipe.validate_pairs(pairs, self.ids)
        recipe = deepcopy(self.recipe)
        del recipe["pairs"][2]["backup_below"]
        self.assertEqual(control_recipe.validate(recipe, images)["pairs"][2]["backup_below"], 0)
        self.assertNotIn("backup_below", recipe["pairs"][2])
        a, b, c, d = self.ids
        rows, files = self.recipe["pairs"], self.recipe["files"]
        for bad in [None, {}, {"pairs": []}, {"files": files+[files[0]]}, {"pairs": rows*129},
                    {"files": [dict(files[0], mtime_ns=str(int(files[0]["mtime_ns"])+1)), *files[1:]]},
                    {"files": [dict(files[0], size=1), *files[1:]]},
                    {"files": [dict(files[0], path=files[1]["path"]), *files[1:]]},
                    {"pairs": [*rows, dict(left=a, right=b)]},
                    {"pairs": [*rows, dict(left=a, right=a)]},
                    {"pairs": [dict(left=b, right=d), *rows[1:]]},
                    {"pairs": [dict(left=[], right=c), *rows[1:]]},
                    {"pairs": [dict(rows[0], method="bogus"), *rows[1:]]},
                    {"pairs": [*rows[:2], dict(rows[2], backup_for=2)]},
                    {"backup_limits": {"min_direct": 101}}]:
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                control_recipe.validate(self.recipe | bad if bad else bad, images)

    def test_raw_input_allowed_for_preparation_only(self):
        path = self.root / "raw.cub"
        for kind, window in [("raw", False), ("camera", True), ("calibrated", False)]:
            cube(path, 0, kind, window=window)
            images = [reference(self.service.catalog.detail(self.task, key)) for key in self.ids]
            attr = attrs(path.stat())
            images[0].update(path=str(path), attrs=attr, size=attr[2])
            recipe = deepcopy(self.recipe)
            recipe["files"][0].update(path=str(path), size=attr[2], mtime_ns=str(attr[3]))
            self.assertEqual(control_recipe.validate(recipe, images), recipe)
            with self.assertRaisesRegex(ValidationError, "相机初始化"):
                control_recipe.for_network(recipe, images)

    def test_csv_import_uses_same_validation(self):
        payload = dict(ids=self.ids, csv="point_id,file,sample_1based,line_1based\n" +
                       "".join(f"P1,{key}.cub,1,1\n" for key in "ABCD"), dem_recipe=self.recipe)
        state = self.control.start_import(self.task, payload)
        plan = document(self.control._folder(self.task, state["id"])/"plan.json")
        self.assertEqual(plan["dem_recipe"], self.recipe)
        with self.assertRaises(ValidationError):
            self.control.start_import(self.task, dict(payload, ids=self.ids[1:]))

    def test_reviewed_recipe_and_retry(self):
        preview = self.control.preview(self.task, self.body)
        self.assertEqual(preview["schedule"]["count"], 6)
        changed = deepcopy(self.body)
        changed["dem_recipe"]["pairs"][0].update(left=self.ids[0], right=self.ids[1])
        with self.assertRaisesRegex(ValidationError, "重新预览"):
            self.control.start(self.task, dict(changed, reviewed=preview["reviewed"]))
        state = self.control.start(self.task, dict(self.body, reviewed=preview["reviewed"]))
        self.assertEqual(state["dem_pair_count"], 3)
        run = self.control._folder(self.task, state["id"])
        atomic_json(run/"state.json", dict(state, status="failed"))
        retry = self.control.retry(self.task, run.name)
        self.assertEqual(retry["dem_recipe_sha256"], state["dem_recipe_sha256"])
        self.assertEqual(document(run.parent/retry["id"]/"plan.json")["dem_recipe"], self.recipe)

    def test_supplemental_control_links_do_not_change_the_dem_pairs(self):
        from test_control_reinforce import fixture
        data, net = fixture(4, links=[(0, 1), (1, 2), (2, 3)])
        guided = dict(data["guided"], run="1"*32)
        with patch("planetary_workbench.control_ground.plan", return_value=(data["schedule"], guided)):
            state = self.control.start(self.task, dict(self.body, guided={}))
        run = self.control._folder(self.task, state["id"])
        state.update(status="succeeded")
        net.update(run_id=run.name, task_id=self.task, images=document(run/"plan.json")["images"],
                   summary={}, filters=state["filters"], base_version=None)
        control_network.save_version(run, state, net)
        body = dict(version=net["version"], links=[[0, 2]])
        with patch("planetary_workbench.control_reinforce.validate_source"):
            preview = self.control.supplement(self.task, run.name, body)
            branch = self.control.supplement(self.task, run.name, dict(body, reviewed=preview["reviewed"]))
        plan = document(run.parent/branch["id"]/"plan.json")
        self.assertEqual(plan["schedule"]["count"], 4)
        self.assertEqual(plan["dem_recipe"], self.recipe)
        self.assertEqual(branch["dem_recipe_sha256"], state["dem_recipe_sha256"])

    def saved_solution(self, legacy=False):
        state = self.control.start(self.task, {"ids": self.ids} if legacy else self.body)
        run = self.control._folder(self.task, state["id"])
        plan = document(run / "plan.json")
        images = [dict(im, sha256=digest(Path(im["path"]))) for im in plan["images"]]
        net = dict(run_id=run.name, task_id=self.task, images=images, pairs=[], summary={},
                   filters=plan["filters"], base_version=None)
        state.update(status="succeeded")
        control_network.save_version(run, state, net)
        # Another saved edit retains the pairing and has its own immutable digest.
        net["base_version"] = net["version"]
        control_network.save_version(run, state, net)
        folder = run / "solutions" / ("a"*32)
        (folder/"output/g0").mkdir(parents=True)
        cameras = []
        for i, image in enumerate(images):
            f = folder / f"output/g0/scene-{i}.cub"
            f.write_bytes(Path(image["path"]).read_bytes())
            cameras.append(dict(image_id=image["id"], index=i, group=0, attrs=attrs(f.stat()),
                                size=f.stat().st_size, sha256=digest(f), correction="embedded_jigsaw",
                                product_id=describe_camera(f, declared=True)["product_id"],
                                input_sha256=image["sha256"]))
        result = dict(task_id=self.task, run_id=run.name, id=folder.name, version=net["version"],
                      network_sha256=state["versions"][0]["sha256"], surface={"path": None},
                      groups=[{"ids": list(range(len(images)))}], cameras=cameras[::-1])
        def detail():
            atomic_json(folder/"solution.json", result)
            atomic_json(folder/"state.json", dict(result, status="succeeded", solution_sha256=fingerprint(result)))
            return self.service.adjustments.detail(self.task, run.name, folder.name)
        return run, result, detail

    def test_reopen_exact_pair_order_and_suppress_inconsistent_evidence(self):
        run, result, detail = self.saved_solution()
        self.assertEqual(detail()["dem_recipe"], self.recipe)
        def blocked():
            data = detail()
            self.assertNotIn("dem_recipe", data)
            self.assertTrue(data["dem_recipe_issue"])
        saved = result["cameras"].pop(0)
        blocked()
        result["cameras"].append(dict(saved, input_sha256="wrong"))
        blocked()
        result["cameras"][-1] = saved
        # Different solutions may omit an isolated bridge; never drop a stereo scene.
        result["cameras"] = [c for c in result["cameras"] if c["image_id"] != self.ids[-1]]
        self.assertEqual(detail()["dem_recipe"], self.recipe)
        with patch("planetary_workbench.joint_adjustment._camera_path"):
            saved["group"] = 1
            self.assertIn("不同解算组", detail()["dem_recipe_issue"])
            saved["group"] = 0
        plan = document(run/"plan.json")
        atomic_json(run/"plan.json", dict(plan, dem_recipe=dict(self.recipe, pairs=self.recipe["pairs"][1:])))
        blocked()
        self.assertIsNone(detail()["stale"])
        atomic_json(run/"plan.json", plan)
        (self.root/"A.cub").write_bytes(b"changed")
        blocked()
        self.assertTrue(detail()["stale"])

    def test_ambiguous_group_or_bridge_cannot_offer_original_recipe(self):
        _, result, detail = self.saved_solution()
        bridge = next(c for c in result["cameras"] if c["image_id"] == self.ids[-1])
        first = result["cameras"][0]
        self.assertNotEqual(first["index"], bridge["index"])
        # An extra disjoint group containing only the bridge does not enter the DEM.
        result["groups"][0]["ids"].remove(bridge["index"])
        result["groups"].append({"ids": [bridge["index"]]})
        bridge["group"] = 1
        with patch("planetary_workbench.joint_adjustment._camera_path"):
            self.assertEqual(detail()["dem_recipe"], self.recipe)
            result["groups"][1]["ids"].append(first["index"])
            self.assertIn("dem_recipe_issue", detail())
            result["groups"][1]["ids"].pop()
            result["cameras"].append(dict(bridge))
            self.assertIn("dem_recipe_issue", detail())
            result["cameras"].pop()
            bridge["group"] = 0
            self.assertIn("dem_recipe_issue", detail())

    def test_no_area_needed_for_priority_connections_and_joint_solve_plan(self):
        from planetary_workbench import joint_adjustment as joint
        self.assertIsNone(self.service.store.get_task(self.task).get("region"))
        direct = [[2, 3], [2, 1], [1, 3]]
        plan = self.control.preview(self.task, dict(self.body, connections=dict(mode="auto", links=direct)))
        edges = {(p["left"], p["right"]) for p in plan["schedule"]["pairs"] if p["planned"]}
        self.assertTrue({tuple(sorted(edge)) for edge in direct} <= edges)
        run, result, detail = self.saved_solution()
        tracks = {str(i): dict(purpose="fit", edges=[(0, 1), (1, 2), (2, 3)],
                               sl={j: (float(i+j), float(i)) for j in range(4)}) for i in range(3)}
        def camera(image):
            return dict(describe_camera(Path(image["path"]), declared=True), shape="Ellipsoid")
        with patch.object(joint.native, "describe_runtime", return_value={"data": str(self.root)}), \
             patch.object(joint.native, "camera", side_effect=camera), \
             patch.object(joint.native, "surface", return_value={"label": "Ellipsoid"}), \
             patch.object(joint.model, "tracks", return_value=tracks):
            solve = self.service.adjustments.plan(self.task, run.name, {"version": result["version"]})
        self.assertIsNone(solve["region"])
        self.assertEqual(solve["groups"][0]["ids"], [0, 1, 2, 3])
        self.assertEqual(detail()["dem_recipe"], self.recipe)

    def test_saved_solution_to_batch_and_fusion_camera_inputs(self):
        from planetary_workbench import production_plan, production_derived, production_pairs
        from test_production import BOUNDS
        self.service.store.update_task(self.task, dict(task=dict(name="组合重建"), revision=1, bounds=BOUNDS))
        _, _, detail = self.saved_solution()
        data = detail()
        recipe = data["dem_recipe"]
        request = dict(mode="dem", image_ids=[im["id"] for im in recipe["files"]],
                       pairs=[{k:v for k,v in p.items() if k!="method"} for p in recipe["pairs"]],
                       pair_methods=[p.get("method") for p in recipe["pairs"]],
                       backup_limits=recipe["backup_limits"], camera_solution=data["binding"],
                       resolution_m=5, auto_margin=256, confirm_calibrated=True)
        report = dict(selected_prefix=str(self.root / "none"), auxiliary=[])
        snap = production_plan.make_plan(self.service.catalog, report, self.task, request)["snapshot"]
        self.assertEqual([s["kind"] for s in snap["steps"]], ["camera"]*3 + ["stereo", "dem"]*3)
        pairs = production_pairs.identify(snap["options"], snap["images"])
        self.assertEqual([p["indices"] for p in pairs], [[1, 0], [1, 2], [2, 0]])
        self.assertEqual(pairs[2]["backup_for"], pairs[0]["id"])
        self.assertEqual(pairs[0]["matching"], "asp_mgm")
        images, solution = production_derived.select_images(self.service.store.data_dir, snap, [0, 1, 2], with_split=True)
        self.assertEqual([im["id"] for im in images], self.ids[:3])
        self.assertEqual([cam["index"] for cam in solution["updated"]], [3, 2, 1])
        self.assertEqual(solution["binding"], data["binding"])
        # No per-pair crop on the combined footprint. All branches keep the
        # very same approved camera version and primary/backup relations.
        from planetary_workbench import compute_chain
        from planetary_workbench.camera_sampling import grid_points
        def samples(mode, cube, tool, scratch, env, width, height, fds):
            return dict(status="measured",points=[
                dict(sample=x,line=y,longitude=x/100000,latitude=y/1000) for x,y in grid_points(width,height)])
        tool = self.root / "none/bin/campt"
        tool.parent.mkdir(parents=True,exist_ok=True)
        tool.touch(mode=0o700)
        full = dict(request, output_scope="images")
        del full["auto_margin"]
        with patch("planetary_workbench.camera_sampling.measure", side_effect=samples):
            wide = production_plan.make_plan(self.service.catalog, report, self.task, full)["snapshot"]
        self.assertEqual(wide["task_region"], snap["region"])
        self.assertNotEqual(wide["region"], snap["region"])
        self.assertEqual(wide["options"]["pairs"], snap["options"]["pairs"])
        self.assertEqual(wide["options"]["pair_methods"], snap["options"]["pair_methods"])
        self.assertEqual(wide["camera_solution"], snap["camera_solution"])
        self.assertEqual([s["kind"] for s in wide["steps"]], ["camera"]*3 + ["stereo","dem"]*3)
        recipe = compute_chain.template(wide)
        recipe["stages"] = recipe["stages"][:1]
        with patch.object(compute_chain, "stamp", return_value="offline"):
            route = compute_chain.freeze(self.service, wide, recipe)
        self.assertEqual(route["initial_modes"], [compute_chain.DEM])
        self.assertEqual(route["output_shape"], [wide["grids"]["output"][k] for k in ("width","height")])
        self.service.store.update_task(self.task, dict(task=dict(name="无区域组合"), revision=2, region=None))
        with patch("planetary_workbench.camera_sampling.measure", side_effect=samples):
            no_area = production_plan.make_plan(self.service.catalog, report, self.task, full)["snapshot"]
        self.assertIsNone(no_area["task_region"])
        self.assertEqual(no_area["region"], wide["region"])
        self.assertEqual(no_area["camera_solution"], wide["camera_solution"])
        self.assertEqual(no_area["options"]["pairs"], wide["options"]["pairs"])

    def test_legacy_network_has_no_inferred_stereo_pairs(self):
        _, _, detail = self.saved_solution(legacy=True)
        data = detail()
        self.assertIsNone(data["stale"])
        self.assertNotIn("dem_recipe", data)
        self.assertNotIn("dem_recipe_issue", data)
