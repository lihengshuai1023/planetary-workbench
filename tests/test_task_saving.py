import tempfile
import unittest
from pathlib import Path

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

    def test_each_change_creates_one_revision_and_stale_identical_save_conflicts(self):
        current = self.task
        fields = {"name": current["name"]}
        for change in ({"name": "北极"}, {"notes": "低太阳高度"}, {"goal": "dom"}):
            fields.update(change)
            saved = self.save(current, fields)
            self.assertEqual(saved["revision"], current["revision"] + 1)
            with self.assertRaises(ConflictError):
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
