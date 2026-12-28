"""Read and edit isolated task databases from earlier schemas without touching source files."""

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from planetary_workbench.catalog import Catalog
from planetary_workbench.domain import ConflictError, ValidationError, rectangle
from planetary_workbench.jobs import JobManager, snapshot_for
from planetary_workbench.production_grid import make_grid
from planetary_workbench.store import TaskStore


STAMP = "2026-01-01T00:00:00+00:00"


def old_task(version=7):
    return dict(id="old", name="旧任务", goal="catalog", notes=f"原版 {version}",
                region=rectangle(dict(west=-180, east=15, south=-90, north=-75)),
                revision=version, created_at=STAMP, updated_at=STAMP,
                execution_status="per_run", quality_status="not_evaluated")


def seed(folder, task, schema=4):
    """Only earlier, actually available snapshots are recorded."""
    path = folder / "workbench.sqlite3"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""CREATE TABLE tasks(id TEXT PRIMARY KEY,name TEXT,goal TEXT,notes TEXT,
            region TEXT,revision INTEGER,created_at TEXT,updated_at TEXT)""")
        db.execute("INSERT INTO tasks VALUES (:id,:name,:goal,:notes,:region,:revision,:created_at,:updated_at)",
                   task | {"region": json.dumps(task["region"])})
        if schema == 4:
            db.execute("""CREATE TABLE task_history(task_id TEXT NOT NULL,revision INTEGER NOT NULL,
                snapshot TEXT NOT NULL,saved_at TEXT NOT NULL,PRIMARY KEY(task_id,revision))""")
            for entry in (task, task | {"revision": 3, "notes": "原版 3", "region": None}):
                db.execute("INSERT INTO task_history VALUES (?,?,?,?)",
                           (task["id"], entry["revision"], json.dumps(entry), STAMP))
            db.execute("""CREATE TABLE runs(id TEXT PRIMARY KEY,task_id TEXT,snapshot TEXT,status TEXT,
                pid INTEGER,process_start TEXT,cancel_requested INTEGER,created_at TEXT,started_at TEXT,
                ended_at TEXT,error TEXT,report TEXT,resumed_from TEXT,checked_count INTEGER,
                total_count INTEGER,heartbeat_at TEXT)""")
            db.execute("""INSERT INTO runs(id,task_id,snapshot,status,created_at,checked_count,total_count)
                VALUES ('prior',?,?,'cancelled',?,0,0)""", (task["id"], json.dumps(snapshot_for(task, [])), STAMP))
        db.execute(f"PRAGMA user_version={schema}")
    return path


class UpgradeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.old = old_task()
        self.fields = {k: self.old[k] for k in ("name", "goal", "notes")}
        self.edit = dict(task=self.fields, revision=7,
                         region=dict(kind="rectangle", bounds=self.old["region"]["bounds"]))

    def test_new_and_branched_tasks_can_be_saved_when_old_schema_has_no_revision_default(self):
        for schema in (1, 4):
            folder = self.folder / str(schema)
            folder.mkdir()
            seed(folder, self.old, schema)
            store = TaskStore(folder)
            for task in (store.create_task({"name": "新建"}), store.branch("old", 7, "分支")):
                with self.subTest(schema=schema, task=task["name"]):
                    self.assertEqual(task["revision"], 1)
                    self.assertEqual(store.history(task["id"]), [task])
                    updated = store.update_task(task["id"], dict(
                        task={"name": task["name"], "notes": "修改后"}, revision=1, region=None))
                    self.assertEqual(updated["revision"], 2)
                    self.assertEqual(TaskStore(folder).history(task["id"]), [updated, task])

    def test_reopen_unversioned_first_writes_from_an_already_upgraded_table(self):
        seed(self.folder, self.old)
        old = TaskStore(self.folder)
        rows = [old.create_task({"name":"刚新建"}), old.branch("old", 3, "刚分支")]
        # Reproduce the previous INSERT without a revision or matching history.
        with old.connection() as db:
            for task in rows:
                db.execute("UPDATE tasks SET revision=NULL WHERE id=?", (task["id"],))
                db.execute("DELETE FROM task_history WHERE task_id=?", (task["id"],))
        restored = TaskStore(self.folder)
        for task in rows:
            key = task["id"]
            self.assertEqual(restored.get_task(key), task)
            self.assertEqual(restored.history(key), [task])
            saved = restored.update_task(key, dict(
                revision=1, region=None, task={"name":task["name"],"notes":"重新打开后可编辑"}))
            self.assertEqual(saved["revision"], 2)
            self.assertEqual(TaskStore(self.folder).history(key), [saved, task])

    def test_never_guess_a_version_after_edits_or_when_history_exists(self):
        seed(self.folder, self.old)
        store = TaskStore(self.folder)
        with store.connection() as db:
            db.execute("UPDATE tasks SET revision=NULL WHERE id='old'")
            db.execute("""INSERT INTO tasks (id,name,goal,notes,created_at,updated_at)
                       VALUES ('changed','已有修改','catalog','备注','2026-01-01','2026-02-01')""")
        restored = TaskStore(self.folder)
        self.assertIsNone(restored.get_task("old")["revision"])
        self.assertIsNone(restored.get_task("changed")["revision"])
        self.assertEqual([entry["revision"] for entry in restored.history("old")], [7, 3])
        self.assertEqual(restored.history("changed"), [])
        self.assertEqual(restored.branch("old", 3, "保留旧配置")["notes"], "原版 3")
        with self.assertRaisesRegex(ValidationError,"核对"):
            restored.update_task("old", self.edit | {"revision":None})

    def test_first_save_and_branch_preserve_partial_history_and_frozen_audit(self):
        path = seed(self.folder, self.old)
        with closing(sqlite3.connect(path)) as db:
            raw = db.execute("SELECT snapshot FROM runs").fetchone()[0]
        store = TaskStore(self.folder)
        self.assertEqual(store.history("old")[0], self.old)
        self.assertEqual([v["revision"] for v in store.history("old")], [7, 3])
        jobs = JobManager(store, Catalog(store))
        self.assertTrue(jobs.get("old", "prior")["configuration_current"])
        self.assertEqual(store.update_task("old", self.edit), self.old | {"reference_dem": None})
        self.assertTrue(jobs.get("old", "prior")["configuration_current"])
        saved = store.update_task("old", self.edit | {"task": self.fields | {"notes": "新备注"}})
        self.assertEqual(saved["revision"], 8)
        self.assertFalse(jobs.get("old", "prior")["configuration_current"])
        with self.assertRaisesRegex(ConflictError, "版本 8"):
            store.update_task("old", self.edit)
        child = store.branch("old", 7, "旧矩形分支")
        self.assertEqual(child["region"], self.old["region"])
        self.assertEqual(make_grid(child["region"], 1000), make_grid(saved["region"], 1000))
        self.assertIsNone(store.branch("old", 3, "更早分支")["region"])
        reopened = TaskStore(self.folder)
        self.assertEqual(reopened.get_task(child["id"]), child)
        self.assertEqual([v["revision"] for v in reopened.history("old")], [8, 7, 3])
        with reopened.connection() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 5)
            self.assertEqual(db.execute("SELECT snapshot FROM runs").fetchone()[0], raw)
            self.assertEqual(db.execute("SELECT snapshot FROM task_history WHERE task_id='old' AND revision=7")
                             .fetchone()[0], json.dumps(self.old))

    def test_single_bad_snapshot_cannot_be_substituted_or_hide_siblings(self):
        seed(self.folder, self.old)
        active = old_task(3)
        store = TaskStore(self.folder)
        for payload in ("{", "[]", json.dumps(active | {"id": "elsewhere"}), json.dumps(active | {"revision": 4}),
                        json.dumps(active | {"notes": 2}), json.dumps(active | {"region": {}}),
                        json.dumps(active | {"bad": float("nan")})):
            with self.subTest(payload=payload), store.connection() as db:
                db.execute("UPDATE task_history SET snapshot=? WHERE revision=3", (payload,))
                db.commit()
                fresh = TaskStore(self.folder)
                valid, invalid = fresh.history("old")
                self.assertEqual(valid, self.old)
                self.assertIn("版本 3", invalid["history_error"])
                self.assertNotIn("notes", invalid)
                with self.assertRaisesRegex(ValidationError, "版本 3"):
                    fresh.branch("old", 3, "不应创建")
                self.assertEqual(len(fresh.list_tasks()), 1)
                self.assertEqual(db.execute("SELECT snapshot FROM task_history WHERE revision=3").fetchone()[0], payload)
        self.assertEqual(store.branch("old", 7, "仍可分支")["notes"], "原版 7")

    def test_missing_reference_cannot_create_dangling_branch(self):
        seed(self.folder, self.old)
        store = TaskStore(self.folder)
        ref = dict(product_id="absent", height_units="m", height_reference="sphere_1737400")
        with store.connection() as db:
            db.execute("UPDATE task_history SET snapshot=? WHERE revision=3",
                       (json.dumps(old_task(3) | {"reference_dem": ref}),))
        with self.assertRaisesRegex(ValidationError, "参考地形"):
            store.branch("old", 3, "缺少地形")
        self.assertEqual(len(store.list_tasks()), 1)

    def test_partial_rollback_never_reuses_history_or_child_version(self):
        seed(self.folder, self.old)
        store = TaskStore(self.folder)
        eighth = store.update_task("old", self.edit | {"task": self.fields | {"notes": "原版 8"}})
        child = store.branch("old", 8, "已分支")
        with store.connection() as db:
            db.execute("UPDATE tasks SET revision=7,notes=?,region=?,updated_at=? WHERE id='old'",
                       (self.old["notes"], json.dumps(self.old["region"]), STAMP))
        store = TaskStore(self.folder)
        self.assertTrue(store.history("old")[0]["history_ahead"])
        self.assertEqual(store.branch("old", 8, "原第八版")["notes"], eighth["notes"])
        changed = self.edit | {"task": self.fields | {"notes": "新备注"}}
        for source in ("history", "branch only"):
            with self.subTest(source=source):
                if source == "branch only":
                    with store.connection() as db:
                        db.execute("DELETE FROM task_history WHERE task_id='old' AND revision=8")
                self.assertEqual(store.update_task("old", self.edit)["revision"], 7)
                with self.assertRaisesRegex(ConflictError, "版本 8.*另存"):
                    store.update_task("old", changed)
                self.assertEqual(store.get_task("old")["notes"], "原版 7")
                self.assertEqual(store.get_task(child["id"]), child)
        draft = dict(goal="catalog", notes="新备注", reference_dem=None, region=self.edit["region"])
        copy = store.branch("old", 7, "保留编辑", draft=draft)
        self.assertEqual(copy["notes"], "新备注")
        self.assertEqual(copy["origin"], {"task_id": "old", "revision": 7})

    def test_failed_upgrade_rolls_back_and_unknown_version_is_not_downgraded(self):
        for version in (1, 4, 6):
            folder = self.folder / str(version)
            folder.mkdir()
            path = seed(folder, self.old, version)
            with closing(sqlite3.connect(path)) as db, db:
                if version != 6:
                    db.execute("UPDATE tasks SET region='{'")
                db.commit()
                schema = db.execute("SELECT sql FROM sqlite_master").fetchall()
                rows = db.execute("SELECT * FROM tasks").fetchall()
            kind, why = (RuntimeError, "版本 6") if version == 6 else (ValidationError, "旧任务.*版本 7.*研究区")
            with self.subTest(version=version), self.assertRaisesRegex(kind, why):
                TaskStore(folder)
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], version)
                self.assertEqual(db.execute("SELECT sql FROM sqlite_master").fetchall(), schema)
                self.assertEqual(db.execute("SELECT * FROM tasks").fetchall(), rows)
