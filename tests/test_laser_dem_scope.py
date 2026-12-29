"""Height checks use the frozen DEM boundary without overwriting the task or its point sets."""
import unittest

from planetary_workbench import height_check, height_external, laser, production
from planetary_workbench.auditstate import atomic_json, fingerprint
from planetary_workbench.domain import ConflictError, ValidationError, rectangle
from planetary_workbench.production_grid import make_grid
import test_laser as samples


@unittest.skipUnless(samples.AVAILABLE, "optional spatial dependencies")
class ImageBoundary(unittest.TestCase):
    run_op = samples.Frozen.run_op

    def setUp(self):
        samples.Frozen.setUp(self)
        self.base = self.app.store.data_dir
        # The rectangle includes orbits 1..5, samples 1..4. The task contains all 12 orbits.
        self.region = rectangle(dict(west=-.01, east=.0275, south=-.01, north=.045))
        self.grid = make_grid(self.region, 30)

    def dem(self, name="b", *, images=True, candidate=False):
        rid = name * 32
        run = self.base / "production" / self.tid / rid
        folder = run / "results" / "dem"
        folder.mkdir(parents=True)
        self.file_dem = p = folder / "dem.tif"
        p.write_bytes(b"sample")
        asset = dict(role="product", name=p.name, size=p.stat().st_size,
                     attrs=production.attrs(p.stat()), sha256=production.digest(p))
        spec = dict(id="dem", kind="dem", label="DEM", index=None, dependencies=[])
        snap = dict(task_id=self.tid, revision=self.t["revision"], steps=[spec], images=[],
                    options=dict(mode="dem"), region=self.t["region"], grids=dict(dem=self.grid))
        if images:
            snap["options"]["output_scope"] = "images"
            snap.update(output_scope="images", task_region=self.t["region"], region=self.region)
        version = fingerprint(snap)
        rec = dict(spec, plan_hash=version, parents={}, inputs={}, files=[asset],
                   result=dict(unit="m", height_reference="sphere_1737400", candidate=candidate))
        state = dict(id=rid, task_id=self.tid, hash=version, revision=self.t["revision"], count=1,
                     completed=[rec], status="succeeded", input_hashes={})
        atomic_json(folder / "step.json", rec)
        atomic_json(run / "state.json", state)
        atomic_json(run / "snapshot.json", snap)
        return dict(run=rid, hash=version, step="dem", sha256=asset["sha256"])

    def history(self, scope):
        return self.l.submit(self.tid, "history", {"dem_scope": scope})

    def test_no_region_from_import_to_frozen_proof(self):
        self.t = self.app.store.create_task(dict(name="未画区"))
        self.tid = self.t["id"]
        scope = self.dem()
        self.assertEqual(self.history(scope)["dem_scope"], scope)
        plan = self.run_op("estimate", dict(self.config, revision=self.t["revision"], dem_scope=scope))
        self.assertEqual(self.l.status(self.tid)["dem_scope"], scope)
        self.assertEqual(self.history(scope)["estimate"], plan)
        self.assertIsNone(self.l.history(self.tid)["estimate"])
        item = self.run_op("acquire", dict(dem_scope=scope, reviewed=plan["reviewed"]))
        body = dict(collection=item["id"], dem_scope=scope, options={"comparison_only": True})
        split = self.run_op("partition", body)
        locked = self.run_op("freeze", dict(body, reviewed=split["reviewed"]))
        row = self.history(scope)["collections"][0]
        self.assertTrue(row["comparison_only"])
        self.assertFalse(row["previous"])
        self.assertTrue(self.l.history(self.tid)["collections"][0]["previous"])
        self.assertFalse(self.l.submit(self.tid, "view", dict(dem_scope=scope, collection=item["id"]))["previous"])
        opts = dict(collection=item["id"], reviewed=locked["reviewed"], purpose="tune")
        proof = height_check._proof(self.base, self.tid, opts, self.region, self.grid)[2]
        self.assertEqual((proof["n"], proof["orbits"], proof["comparison_only"]), (20, 5, True))
        with self.assertRaises(ValidationError):
            height_check._proof(self.base, self.tid, dict(opts, purpose="check"), self.region, self.grid)
        self.assertEqual(self.app.store.get_task(self.tid), self.t)

    def test_task_and_dem_keep_their_own_estimates(self):
        scope, other = self.dem(), self.dem("c")
        task_plan = self.run_op("estimate", self.config)
        dem_plan = self.run_op("estimate", dict(self.config, dem_scope=scope))
        self.assertNotEqual(task_plan["reviewed"], dem_plan["reviewed"])
        self.assertEqual(self.l.history(self.tid)["estimate"], task_plan)
        self.assertEqual(self.history(scope)["estimate"], dem_plan)
        self.assertIsNone(self.history(other)["estimate"])
        for task in (self.t, laser._dem_task(self.app.store, self.tid, other)):
            with self.assertRaises(ConflictError):
                laser._snapshot(task, self.l._root(self.tid), dict(reviewed=dem_plan["reviewed"]))
        self.assertEqual(self.app.store.get_task(self.tid), self.t)

    def test_external_points_use_dem_boundaries_and_task_is_unchanged(self):
        scope = self.dem()
        csv = ",".join(height_external.HEADER) + "\nA,G,0,0,18,1,0.2\nB,H,.002,.002,18,1,0.2\nC,I,.06,.06,18,1,0.2\n"
        parameters = dict(revision=self.t["revision"], source="测试", version="1", frame="MOON_ME_DE421",
                          reference="sphere_1737400", independent=False, csv=csv)
        result = self.l.submit(self.tid, "external", dict(parameters, dem_scope=scope))
        self.assertEqual((result["outside"], result["core_by_role"]["check"]), (1, 2))
        self.assertFalse(self.history(scope)["surveys"][0]["previous"])
        self.assertTrue(self.l.history(self.tid)["surveys"][0]["previous"])
        task_result = self.l.submit(self.tid, "external", parameters)
        self.assertEqual((task_result["outside"], task_result["core_by_role"]["check"]), (0, 3))
        self.assertNotEqual(task_result["id"], result["id"])
        opts = dict(collection=result["id"], reviewed=result["frozen"], purpose="check", external=True)
        self.assertEqual(height_check._proof(self.base, self.tid, opts, self.region, self.grid)[2]["n"], 2)
        with self.assertRaises(ValidationError):
            height_check._proof(self.base, self.tid, opts, self.t["region"], self.grid)
        self.assertEqual(self.app.store.get_task(self.tid), self.t)

    def test_stale_source_or_untrusted_override_is_never_used(self):
        scope = self.dem()
        for bad in (dict(scope, hash="f"*64), dict(scope, sha256="e"*64), dict(scope, step="merged"),
                    dict(scope, region=self.region), dict(scope, step="../dem"), None, [], {},
                    dict(scope, run="0"*32), dict(scope, step=12)):
            with self.subTest(bad=bad), self.assertRaises((ValidationError, ConflictError)):
                self.history(bad)
        tid = self.app.store.create_task(dict(name="另一任务"))["id"]
        with self.assertRaises((ValidationError, ConflictError)):
            self.l.submit(tid, "history", dict(dem_scope=scope))
        self.file_dem.write_bytes(b"update")
        with self.assertRaises((ValidationError, ConflictError)):
            self.history(scope)
        for unsupported in (self.dem("c", images=False), self.dem("d", candidate=True)):
            with self.assertRaises((ValidationError, ConflictError)):
                self.history(unsupported)
        changed = self.dem("e")
        self.app.store.update_task(self.tid, dict(task=dict(name="LOLA"), revision=self.t["revision"],
                                                  bounds=dict(west=5, east=6, south=-1, north=1)))
        with self.assertRaises(ConflictError):
            self.history(changed)
