"""仅在临时工作台中核对本地路径、引用与数据管理详情的边界。"""
from pathlib import Path
import json
import tempfile
import unittest
from unittest.mock import patch

from planetary_workbench.catalog import Catalog
from planetary_workbench.data_inventory import DataInventory
from planetary_workbench.domain import ConflictError, ValidationError
from planetary_workbench.store import TaskStore


class LocalInputUXTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = TaskStore(self.root / "state")
        self.catalog = Catalog(self.store)
        self.task = self.store.create_task({"name": "主任务"})["id"]
        self.source = self.root / "月面 第一批" / "样例 A.tif"
        self.source.parent.mkdir()
        self.source.write_bytes(b"index-only")

    def test_import_path_keeps_spaces_and_existing_selection(self):
        catalog, task = self.catalog, self.task
        self.assertEqual(catalog.import_path(task, str(self.source))["linked"], 1)
        first, = catalog.references(task)
        self.assertFalse(first["selected"])
        self.assertEqual(first["path"], str(self.source))
        catalog.select_one(task, first["id"], True)
        self.assertEqual(catalog.import_path(task, str(self.source.parent))["linked"], 0)
        again, = catalog.references(task)
        self.assertTrue(again["selected"])
        self.assertEqual(again["id"], first["id"])
        self.assertEqual(self.source.read_bytes(), b"index-only")

    def test_exact_paths_with_mixed_import_and_retry(self):
        directory = self.root / ' 月面 "甲" 50%\'  '
        sibling = Path(str(directory).rstrip())
        for d in (directory, sibling):
            d.mkdir()
            (d / "  同名  %20.tif").write_bytes(b"sample")
        bad = directory / "坏数据" / "  同名  %20.tif"
        bad.parent.mkdir()
        bad.write_bytes(b"bad sidecar")
        sidecar = Path(str(bad) + ".meta.json")
        sidecar.write_text('{"resolution_m":' + '9' * 600 + '}')
        last = directory / """'A" %_+.img"""
        last.write_bytes(b"last")
        c, t = self.catalog, self.task
        result = c.import_path(t, str(directory), recursive=True)
        self.assertEqual((result["examined"], result["added"], result["linked"]), (3, 2, 2))
        self.assertIn("坏数据/" + bad.name, result["errors"][0])
        first, = c.page(t, "%20")["items"]
        self.assertEqual(first["path"], str(directory / bad.name))
        c.select_one(t, first["id"], True)
        sidecar.write_text('{"resolution_m":2}')
        retry = c.import_path(t, str(directory), recursive=True)
        self.assertEqual((retry["linked"], retry["unchanged"], retry["errors"]), (1, 2, []))
        view = Catalog(TaskStore(self.root / "state")).page(t)
        self.assertEqual({x["path"] for x in view["items"]}, {first["path"], str(bad), str(last)})
        self.assertEqual([x["id"] for x in view["items"] if x["selected"]], [first["id"]])

    def test_bad_sidecars_and_unprintable_names_cannot_break_the_catalog_or_receipt(self):
        c, t = self.catalog, self.task
        for n, payload in enumerate(('1e400', '[' * 1300 + '0' + ']' * 1300,
                                     '[' * 2300 + '0' + ']' * 2300)):
            path = self.source.with_name(f"bad-{n}.tif")
            path.write_bytes(b"small")
            Path(str(path) + ".meta.json").write_text('{"extra":' + payload + '}')
        self.source.with_name("legacy\udcff.img").write_bytes(b"legacy")
        result = c.import_path(t, str(self.source.parent))
        json.dumps(result, ensure_ascii=False, allow_nan=False).encode()
        self.assertEqual(c.page(t)["total"], 1)
        self.assertEqual((result["linked"], result["examined"], len(result["errors"])), (1, 5, 4))

    def test_many_errors_are_counted_even_when_details_are_limited(self):
        for n in range(22):
            image = self.source.with_name(f"bad-{n}.tif")
            image.write_bytes(b"small")
            Path(str(image) + ".meta.json").write_text("not-json")
        result = self.catalog.import_path(self.task, str(self.source.parent))
        self.assertEqual((result["linked"], result["examined"]), (1, 23))
        self.assertEqual((result["error_count"], len(result["errors"])), (22, 20))

    def test_export_checks_all_selected_members_not_just_count_or_visible_page(self):
        other=self.source.with_name("另一景 B.tif")
        other.write_bytes(b"index-only")
        c,t=self.catalog,self.task
        c.import_path(t,str(self.source.parent))
        first,second=c.references(t)
        c.select(t,[first["id"]])
        key=c.page(t,query="没有匹配")["selection_key"]
        self.assertEqual(key,c.page(t,limit=1,offset=1)["selection_key"])
        self.assertIn(first["path"],c.export_csv(t,expected_key=key).decode("utf-8-sig"))
        c.select(t,[second["id"]])
        with self.assertRaisesRegex(ConflictError,"勾选已变化"):
            c.export_csv(t,expected_key=key)
        self.assertIn(second["path"],c.export_csv(t).decode("utf-8-sig"))

    def test_unusable_imports_do_not_create_references(self):
        for path, reason in [('"/data/含 空格.tif"', "引号"), ("../data", "绝对路径"),
                             (str(self.root / "找不到.tif"), "路径不存在")]:
            with self.subTest(path=path), self.assertRaisesRegex(ValidationError, reason):
                self.catalog.import_path(self.task, path)
        with patch("planetary_workbench.catalog.os.access",return_value=False):
            with self.assertRaisesRegex(ValidationError, "权限不足"):
                self.catalog.import_path(self.task, str(self.source))
        self.assertEqual(self.catalog.references(self.task), [])

    def test_long_path_in_list_preview_selection_and_export(self):
        c,t=self.catalog,self.task
        prefix="NAC_%+&_"+"20261226_"*23
        first,second,similar=[self.source.with_name(prefix+suffix) for suffix in ("A.tif","B.tif","B.tiff")]
        for file in (first,second,similar):
            file.write_bytes(b"index-only")
        c.import_path(t,str(first.parent))
        self.assertGreater(len(first.stem),200)
        self.assertEqual(c.page(t,first.stem)["matched"],1)
        self.assertEqual(c.page(t,prefix)["matched"],3)
        self.assertEqual(c.page(t,str(first.parent))["matched"],4)  # 含 setUp 中的样例
        query="  "+str(second)+"  "
        page=c.page(t,query)
        item,=page["items"]
        self.assertEqual(item["path"],str(second))
        def apply(op,q,**conditions):
            return c.select_matching(t,dict(operation=op,filters=dict(q=q,conditions=conditions)))
        self.assertEqual(apply("count",query)["ids"],[item["id"]])
        self.assertEqual(apply("count",query,extension="img")["matched"],0)
        self.assertEqual(apply("replace",query)["selected"],1)
        self.assertEqual(c.page(t,"月"*4096)["matched"],0)
        for invalid in ("月"*4097,"\x00"+prefix):
            with self.assertRaises(ValidationError):
                c.page(t,invalid)
            with self.assertRaises(ValidationError):
                apply("replace",invalid)
        csv=c.export_csv(t,expected_key=c.page(t)["selection_key"]).decode("utf-8-sig")
        self.assertIn(str(second),csv)
        self.assertNotIn(str(first),csv)
        self.assertNotIn(str(similar),csv)

    def test_remove_against_changed_selection_aborts_before_first_mutation(self):
        catalog, task = self.catalog, self.task
        for name in ("second.tif", "third.tif"):
            (self.source.parent/name).write_bytes(b"test")
        catalog.import_path(task, str(self.source.parent))
        catalog.select_all(task, True)
        ids = [p["id"] for p in catalog.references(task)]
        self.assertEqual(catalog.page(task, query="样例")["matched"], 1)
        catalog.select_one(task, ids[2], False)
        with self.assertRaisesRegex(ValidationError, "勾选已变化"):
            catalog.unlink(task, ids, require_selected=True)
        self.assertEqual(len(catalog.references(task)), 3)
        self.assertEqual(catalog.unlink(task, ids[:2], require_selected=True)["removed"], 2)
        self.assertEqual(catalog.unlink(task, ids[2:])["removed"], 1)
        self.assertEqual(len(list(self.source.parent.glob("*.tif"))), 3)

    def test_details_follow_live_task_links_without_rescanning(self):
        other = self.store.create_task({"name": "同名文件"})["id"]
        alias = self.root / self.source.name
        alias.write_bytes(b"other")
        for task, path in [(self.task,self.source), (other,self.source), (other,alias)]:
            self.catalog.import_path(task, str(path))
        inventory = DataInventory(self.store)
        inventory.refresh()
        def links():
            return {item["path"]: item["catalog_links"] for item in inventory.page()["items"]}
        before = links()
        self.assertEqual(set(before[str(self.source)]), {self.task, other})
        self.assertEqual(set(before[str(alias)]), {other})
        self.catalog.unlink(self.task, [before[str(self.source)][self.task]])
        self.assertEqual(set(links()[str(self.source)]), {other})
