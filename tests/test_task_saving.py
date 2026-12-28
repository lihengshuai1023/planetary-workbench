import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from planetary_workbench.catalog import Catalog
from planetary_workbench.domain import ConflictError, ValidationError
from planetary_workbench.store import TaskStore


class TaskSavingTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = TaskStore(self.root / "state")
        self.task = self.store.create_task({"name": "南极"})

    def save(self, current, fields, **area):
        return self.store.update_task(current["id"], {
            "revision": current["revision"], "task": fields, **(area or {"region": None}),
        })

    def test_repeated_saves_keep_history_timestamp_and_branch_origin(self):
        fields = {"name": " 南极 ", "goal": "catalog", "notes": "", "reference_dem": None}
        self.assertEqual(self.save(self.task, fields), self.task)
        branch = self.store.branch(self.task["id"], 1, "分支")
        self.assertEqual(self.save(branch, {"name": "分支"}), branch)
        for current in (self.task, branch):
            self.assertEqual(self.store.history(current["id"]), [current])
            self.assertEqual(self.store.get_task(current["id"]), current)

    def test_region_export_cannot_substitute_another_windows_revision(self):
        # Dispatch the route directly without creating a server or opening sockets.
        from planetary_workbench.server import Handler
        fields = {"name": self.task["name"]}
        bounds = dict(west=5, east=15, south=-85, north=-77)
        first = self.save(self.task, fields, bounds=bounds)
        latest = self.save(first, fields, bounds=dict(bounds, west=60, east=70))
        endpoint = "/api/tasks/" + first["id"] + "/region."
        handler = Handler.__new__(Handler)
        handler.server = SimpleNamespace(service=SimpleNamespace(store=self.store))
        handler.command = "GET"
        handler.headers = {"X-Task-Revision": str(first["revision"])}
        sent = []
        handler.send_payload = lambda status, body, mime: sent.append(body)
        for ext in ("json", "zip"):
            with self.assertRaisesRegex(ConflictError, "版本 3"):
                handler.dispatch_api(endpoint + ext)
        self.assertFalse(sent)
        for headers in ({"X-Task-Revision": str(latest["revision"])}, {}):
            handler.headers = headers
            handler.dispatch_api(endpoint + "json")
            record = json.loads(sent.pop())
            self.assertEqual(record["properties"]["revision"], latest["revision"])
            self.assertEqual(record["geometry"], latest["region"]["geometry"])
        branch = self.store.branch(first["id"], first["revision"], "早期范围")
        self.assertEqual(branch["region"], first["region"])
        self.assertEqual(self.store.get_task(first["id"]), latest)

    def test_conflicting_draft_is_saved_without_overwriting_latest_or_leaving_a_partial_branch(self):
        tid = self.task["id"]
        latest = self.save(self.task, {"name":"更新后", "notes":"另一个窗口"})
        area = {"kind":"rectangle","bounds":{"west":5,"east":15,"south":-87,"north":-83}}
        draft = dict(goal="catalog", notes="本窗口", reference_dem=None, region=area)
        alien = dict(product_id="unknown", height_units="m", height_reference="sphere_1737400")
        for invalid in ({"notes":"缺少其余配置"}, draft|{"reference_dem":alien},
                        draft|{"region":{}}, draft|{"notes":"a"*4001}):
            with self.assertRaises(ValidationError):
                self.store.branch(tid, 1, "无效", draft=invalid)
            self.assertEqual(len(self.store.list_tasks()), 1)
        copy = self.store.branch(tid, 1, "保留修改", draft=draft)
        self.assertEqual((copy["notes"], copy["revision"], copy["origin"]["revision"]), ("本窗口", 1, 1))
        self.assertEqual(copy["region"]["bounds"], area["bounds"])
        self.assertEqual(self.store.history(copy["id"]), [copy])
        self.assertEqual(self.store.get_task(tid), latest)
        self.assertEqual(self.store.history(tid), [latest, self.task])

    def test_each_change_creates_one_revision_and_stale_identical_save_conflicts(self):
        current = self.task
        fields = {"name": current["name"]}
        for change in ({"name": "北极"}, {"notes": "低太阳高度"}, {"goal": "dom"}):
            fields.update(change)
            saved = self.save(current, fields)
            self.assertEqual(saved["revision"], current["revision"] + 1)
            with self.assertRaisesRegex(ConflictError, f"版本 {saved['revision']}.*版本 {current['revision']}"):
                self.save(current, fields)
            self.assertEqual(self.save(saved, fields), saved)
            current = saved
        self.assertEqual(len(self.store.history(current["id"])), 4)

    def test_old_and_new_rectangles_preserve_original_snapshot(self):
        bounds = {"west": 10, "east": 20, "south": -85, "north": -80}
        fields = {"name": self.task["name"]}
        modern = {"region": {"kind": "rectangle", "bounds": bounds}}
        legacy = {"bounds": bounds}
        for first, second in ((legacy, modern), (modern, legacy)):
            task = self.store.create_task(fields)
            saved = self.save(task, fields, **first)
            self.assertEqual(self.save(saved, fields, **second), saved)
            self.assertEqual(self.store.history(task["id"]), [saved, task])

    def test_polygon_edits_inside_same_bounds_still_change_revision(self):
        fields = {"name": self.task["name"]}
        region = {"kind": "polygon", "vertices": [[10, -85], [20, -85], [15, -80]]}
        saved = self.save(self.task, fields, region=region)
        self.assertEqual(self.save(saved, fields, region=region), saved)
        region["vertices"][-1] = [16, -80]
        edited = self.save(saved, fields, region=region)
        self.assertEqual(edited["revision"], saved["revision"] + 1)

    def test_omitted_reference_is_preserved_explicit_null_clears_and_ownership_is_checked(self):
        catalog = Catalog(self.store)
        dem = self.root / "dem.tif"
        dem.write_bytes(b"test")
        catalog.import_path(self.task["id"], str(dem))
        product = catalog.list(self.task["id"])[0]
        reference = {"product_id": product["id"], "height_units": "m", "height_reference": "sphere_1737400"}
        fields = {"name": self.task["name"]}
        bound = self.save(self.task, fields | {"reference_dem": reference})
        self.assertEqual(bound["revision"], 2)
        self.assertEqual(self.save(bound, fields), bound)
        self.assertEqual(self.save(bound, fields | {"reference_dem": reference}), bound)
        other = self.store.create_task(fields)
        with self.assertRaises(ValidationError):
            self.save(other, fields | {"reference_dem": reference})
        self.assertEqual(self.store.history(other["id"]), [other])
        cleared = self.save(bound, fields | {"reference_dem": None})
        self.assertEqual(cleared["revision"], 3)
        self.assertIsNone(cleared["reference_dem"])
        catalog.unlink(bound["id"], [product["id"]])
        branch = self.store.branch(bound["id"], bound["revision"], "使用第二版参考地形")
        self.assertEqual(branch["reference_dem"], reference)
        self.assertEqual(branch["origin"], {"task_id": bound["id"], "revision": bound["revision"]})
        self.assertEqual(catalog.list(cleared["id"]), [])
        dem_link, = catalog.list(branch["id"])
        self.assertEqual(dem_link["id"], product["id"])
        self.assertFalse(dem_link["selected"])
        self.assertEqual(TaskStore(self.root / "state").history(branch["id"]), [branch])
        draft = dict(goal="catalog", notes="新备注", reference_dem=reference, region=None)
        copy = self.store.branch(bound["id"], bound["revision"], "冲突分支", draft=draft)
        self.assertEqual(copy["reference_dem"], reference)
        link, = catalog.list(copy["id"])
        self.assertFalse(link["selected"])
