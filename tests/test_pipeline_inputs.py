"""流程只获得此次成功导入的路径，流程选择不会改变任务勾选。"""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from planetary_workbench.catalog import Catalog
from planetary_workbench.domain import ValidationError
from planetary_workbench.pipeline_inputs import import_inputs
from planetary_workbench.store import TaskStore
from test_pds4 import observation


class PipelineInputTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        store = TaskStore(base / "repo")
        self.service = SimpleNamespace(store=store, catalog=Catalog(store))
        self.task = store.create_task({"name": "流程"})["id"]
        self.folder = base / "临时目录"
        self.folder.mkdir()

    def image(self, name):
        path = self.folder / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(b"mock image")
        return path

    def load(self, path, recursive=False):
        return import_inputs(self.service, self.task, {"path": str(path), "recursive": recursive})

    def test_repeat_includes_existing_and_preserves_local_selection(self):
        b = self.image("b.tif")
        a = self.image("a.IMG")
        nested = self.image("sub/c.cub")
        for path in (b, a, nested):
            data = self.load(path)
            self.assertEqual(len(data["ids"]), 1)
            self.assertEqual([r["path"] for r in data["inputs"] if r["id"] in data["ids"]], [str(path)])
        self.service.catalog.select(self.task, data["ids"])
        plain = self.load(self.folder)
        expected = [row["id"] for row in plain["inputs"]]
        self.assertEqual(plain["ids"], expected[:2])
        self.assertEqual([r["selected"] for r in plain["inputs"]], [False, False, True])
        self.assertEqual(self.load(self.folder, True)["ids"], expected)
        self.assertTrue(all(set(row) == {"id", "path", "selected", "size"} for row in plain["inputs"]))

    def test_directories_differing_only_in_final_space_are_distinct(self):
        self.image("已选/邻居.cub")
        wanted = self.image("已选 /本次.cub")
        data = self.load(wanted.parent)
        self.assertEqual([r["path"] for r in data["inputs"]], [str(wanted)])

    def test_explicit_xml_only_supplies_listed_files(self):
        a, b = self.image("a.cub"), self.image("b.cub")
        xml = a.with_suffix(".xml")
        xml.write_text(observation(a))
        self.load(b)
        loaded = self.load(xml)
        self.assertEqual(loaded["ids"], [loaded["inputs"][0]["id"]])
        self.assertEqual(loaded["inputs"][0]["path"], str(a))

    def test_failed_stale_and_skipped_files_are_not_workflow_inputs(self):
        a = self.image("a.cub")
        gone = self.image("gone.img")
        broken = self.image("broken.tif")
        self.load(self.folder)
        gone.unlink()
        Path(str(broken) + ".meta.json").write_text("[]")
        self.image(".private/skip.img")
        (self.folder / "linked.img").symlink_to(a)
        result = self.load(self.folder, True)
        self.assertEqual(len(result["inputs"]), 3)
        self.assertEqual(result["ids"], [result["inputs"][0]["id"]])
        self.assertIn("broken.tif", result["warning"])

    def test_truncation_and_task_isolation(self):
        self.image("a.cub")
        self.load(self.folder)
        with patch("planetary_workbench.catalog.time.monotonic", side_effect=[0, 6, 6]):
            data = self.load(self.folder)
        self.assertIn("分批", data["warning"])
        self.assertEqual(data["ids"], [])
        task = self.service.store.create_task({"name": "另一任务"})["id"]
        self.image("b.img")
        other = import_inputs(self.service, task, {"path": str(self.folder / "b.img"), "recursive": False})
        self.assertEqual(len(other["inputs"]), 1)
        self.assertNotIn(data["inputs"][0]["id"], other["ids"])

    def test_reject_invalid_requests_and_unsupported_files(self):
        for body in (None, {}, {"path": "./image", "recursive": False},
                     {"path": str(self.folder), "recursive": 1},
                     {"path": str(self.folder), "recursive": True, "run": True}):
            with self.subTest(body=body), self.assertRaises(ValidationError):
                import_inputs(self.service, self.task, body)
        self.assertIn("未找到", self.load(self.folder)["warning"])
        self.assertIn("不支持", self.load(self.image("bad.txt"))["warning"])
