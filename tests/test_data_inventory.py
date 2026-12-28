import hashlib
import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from planetary_workbench.archive_files import attrs
from planetary_workbench.catalog import Catalog
from planetary_workbench.data_inventory import DataInventory, record_use
from planetary_workbench.domain import ValidationError
from planetary_workbench.lunar_tiles import LunarTiles
from planetary_workbench.store import TaskStore
from planetary_workbench.transfers import TransferStore


def write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content if isinstance(content, bytes) else json.dumps(content).encode())
    return path


class InventoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.root = self.home / "workbench"
        self.store = TaskStore(self.root)
        self.catalog = Catalog(self.store)
        self.inventory = DataInventory(self.store)
        self.a, self.b = [self.store.create_task({"name": name})["id"] for name in ("南极", "北极")]
        env = patch.dict(os.environ, ISISDATA="")
        env.start()
        self.addCleanup(env.stop)

    def test_control_network_source_and_versions_are_protected(self):
        folder = self.root / "control" / self.a / ("a" * 32)
        write(folder / "source/matches.json", {"pairs":[]})
        write(folder / "source/0.png", b"preview")
        for ident in ("b", "c"):
            write(folder / "versions" / (ident * 32) / "network.json", {"points":[]})
        summary = self.inventory.refresh()
        self.assertTrue(summary["complete"], summary["warnings"])
        for category, count in (("原始匹配",1),("匹配预览",1),("控制网",2)):
            page = self.inventory.page(task_id=self.a, category=category)
            self.assertEqual(page["matched"], count)
            self.assertTrue(all(item["protected"] for item in page["items"]))
            self.assertEqual(self.inventory.page(task_id=self.b, category=category)["matched"], 0)

    def test_review_outputs_separate_from_temporary_and_cancelled_files(self):
        network="1"*32
        folder=self.root/"control"/self.a/network/"readbacks"
        for i,status in enumerate(("succeeded","cancelled","running","succeeded"),2):
            ident=str(i)*32
            path=folder/ident
            state=dict(id=ident,task_id=self.a,run_id=network,status=status)
            if i!=5:
                state["remeasure"]={"run":"e"*32}
            write(path/"state.json",state)
            for name in ("review.json","tune.csv","remeasure.jsonl","scratch-tmp/remeasure.jsonl"):
                write(path/name,b"diagnostic")
        self.assertTrue(self.inventory.refresh()["complete"])
        for category,count in [("相机复核报告",2),("调参量测",2),("正射重测",1),("复核运行记录",15)]:
            result=self.inventory.page(task_id=self.a,stage="相机复核",category=category)
            self.assertEqual(result["matched"],count)
            self.assertTrue(all(item["protected"] for item in result["items"]))
        self.assertEqual(self.inventory.page(task_id=self.b,stage="相机复核")["matched"],0)
        self.assertEqual(self.inventory.page(stage="相机复核",kind="result")["matched"],5)

    def test_task_status_after_recycle_without_rescan(self):
        source = write(self.home / "M123456789LE.IMG", b"science")
        self.catalog.import_path(self.a, str(source))
        self.inventory.refresh()
        with self.store.connection() as db:
            db.execute("INSERT INTO deleted_tasks VALUES(?,?,'{}')",(self.a,"2026-12-25"))
        page = self.inventory.page()
        self.assertTrue(next(t for t in page["facets"]["tasks"] if t["id"]==self.a)["deleted"])
        self.assertIn("[回收站] 南极", page["items"][0]["task_names"])
        self.assertTrue(page["items"][0]["protected"])
        with self.store.connection() as db:
            db.execute("DELETE FROM deleted_tasks WHERE task_id=?",(self.a,))
        self.assertEqual(self.inventory.page()["items"][0]["task_names"],["南极"])

    def test_imports_filter_and_count_hard_links_and_tasks_once(self):
        source = write(self.home / "M123456789LE.IMG", b"science")
        alias = self.home / "M123456789LC.IMG"
        alias.hardlink_to(source)
        for task, path in [(self.a, source), (self.b, source), (self.a, alias)]:
            self.catalog.import_path(task, str(path))
        before = source.stat()
        result = self.inventory.refresh()
        self.assertTrue(result["complete"], result["warnings"])
        self.assertEqual(result["total"], 2)
        self.assertEqual(result["total_bytes"], before.st_size)
        self.assertEqual(result["allocated_bytes"], before.st_blocks * 512)
        self.assertEqual(result["by_task"], [{"task_id": "shared", "name": "多任务共享",
                                               "bytes": before.st_size, "count": 1}])
        page = self.inventory.page(q="m1234", stage="本地输入", instrument="LROC NAC", category="EDR",
                                   task_id=self.b, kind="image", status="present")
        self.assertEqual(page["matched"], 1)
        entry = page["items"][0]
        self.assertEqual(entry["observation"], "M123456789L")
        self.assertEqual(set(entry["task_names"]), {"南极", "北极"})
        self.assertTrue(entry["protected"])
        self.assertEqual(self.inventory.page(q="北极")["matched"], 1)
        self.assertEqual(self.inventory.page(q="%")["matched"], 0)
        self.assertEqual(self.inventory.page(limit=1, offset=1)["items"][0]["path"], str(source))
        self.assertEqual(source.stat(), before)
        self.assertEqual(self.inventory.page()["facets"]["categories"], ["CDR", "EDR"])

    def test_missing_changed_and_unknown_paths(self):
        image = write(self.home / "M123456789SE.cub", b"image")
        label = write(image.with_suffix(".lbl"), b"label")
        self.catalog.import_path(self.a, str(image))
        self.inventory.refresh()
        self.assertEqual(self.inventory.page(kind="auxiliary")["items"][0]["path"], str(label))
        image.write_bytes(b"replacement")
        self.inventory.refresh()
        self.assertEqual(self.inventory.page(status="changed")["matched"], 1)
        image.rename(image.with_suffix(".backup"))
        self.assertEqual(self.inventory.refresh()["missing"], 1)
        missing = self.inventory.page(instrument="ShadowCam", status="missing")["items"][0]
        self.assertEqual(missing["size"], 0)
        self.assertTrue(missing["protected"])
        with self.assertRaises(ValidationError):
            self.inventory.set_locked({"ids": [missing["id"], "a" * 64], "locked": True})
        self.assertFalse(self.inventory.entries([missing["id"]])[0]["locked"])

    def test_usage_is_durable_and_refresh_is_not_usage(self):
        path = write(self.root / "cache/lunar-tiles/wac/0/0/1.png", b"image")
        key = hashlib.sha256(os.fsencode(path)).hexdigest()
        self.assertTrue(record_use(self.root, [path, path], self.a))
        self.inventory.refresh()
        row = self.inventory.entries([key])[0]
        self.assertEqual(row["task_ids"], [self.a])
        self.assertEqual(row["use_count"], 1)
        self.inventory.set_locked({"ids": [key], "locked": True})
        with ThreadPoolExecutor(4) as pool:
            self.assertTrue(all(pool.map(lambda _: self.inventory.record_use(path), range(12))))
        reopened = DataInventory(self.store)
        reopened.refresh()
        item = reopened.page()["items"][0]
        self.assertTrue(item["locked"])
        self.assertTrue(item["protected"])
        self.assertEqual(item["use_count"], 13)
        self.assertGreater(item["last_used"], row["last_used"])
        reopened.set_locked({"ids": [key], "locked": False})
        self.assertFalse(reopened.entries()[0]["locked"])

    def test_worker_can_record_before_first_scan_and_rejects_database_links(self):
        base = self.home / "worker"
        path = write(base / "cache/example.png", b"cache")
        self.assertTrue(record_use(base, path))
        other = DataInventory(TaskStore(base))
        other.refresh()
        self.assertEqual(other.entries()[0]["use_count"], 1)
        alias = self.home / "alias"
        alias.mkdir()
        (alias / "inventory.sqlite3").hardlink_to(other.path)
        self.assertFalse(record_use(alias, path))

    def test_cache_limit_and_disk_warning_validation(self):
        write(self.root / "cache/lunar-tiles/wac/0/0/1.png", b"abc")
        write(self.root / "cache/lunar-tiles/wac/0/0/1.json", {})
        write(self.root / "cache/lunar-tiles/wac/0/0/1.lock", b"lock")
        write(self.root / "auxiliary/cache/lro/calibration/nac.dat", b"dark")
        write(self.root / "kplo-spice/kplo.bsp", b"trajectory")
        self.inventory.configure({"cache_limit_bytes": 1, "min_free_bytes": 2**53-1, "idle_days": 0})
        result = self.inventory.refresh()
        self.assertTrue(result["complete"], result["warnings"])
        self.assertEqual(len(result["warnings"]), 2)
        self.assertEqual(result["cache_bytes"], 19)
        self.assertEqual(self.inventory.page()["summary"]["settings"]["idle_days"], 0)
        self.assertEqual(len([f for f in self.inventory.entries() if f["managed"]]), 2)
        self.assertEqual(self.inventory.page(kind="spice")["items"][0]["instrument"], "ShadowCam")
        for config in [{"idle_days": -1}, {"cache_limit_bytes": True}, {"other": "oops"}]:
            with self.assertRaises(ValidationError):
                self.inventory.configure(config)
        for args in [dict(limit=0), dict(limit=501), dict(offset=-1), dict(q=[]), dict(task_id=42)]:
            with self.assertRaises(ValidationError):
                self.inventory.page(**args)

    def test_view_targets_and_directory_aliases_protect_cache(self):
        kernels = self.root / "lro-spice"
        ck = write(kernels / ("a"*32 + "-lro.bc"), b"pointing")
        spk = write(kernels / ("b"*32 + "-lro.bsp"), b"orbit")
        view = self.root / "auxiliary/views/view1"
        write(view / ".workbench-files.json", {"paths": [str(ck)], "task_id": self.a,
                                                "products": {"lro/kernels/ck/lro.bc": ["M123456789LC"]}})
        write(view / ".workbench-scene-kernels.json", {"scenes": [
            {"product_id": "M123456789LE", "sensor": "nac", "files": {
                "ck": {"path": str(ck), "attrs": attrs(ck.stat())}}}]})
        (view / "directory").symlink_to(kernels)
        self.inventory.refresh()
        self.assertEqual(self.inventory.page(q="M123456789L", kind="spice")["matched"], 1)
        self.assertEqual(self.inventory.page(q="M123456789LE", kind="spice")["matched"], 1)
        self.assertEqual(self.inventory.page(q="M123456789LC", kind="spice")["matched"], 1)
        items = self.inventory.page(kind="spice", task_id=self.a)["items"]
        self.assertEqual({r["path"] for r in items}, {str(ck), str(spk)})
        self.assertTrue(all(r["protected"] and r["cache"] for r in items))
        write(view / ".workbench-files.json", b"oops")
        result = self.inventory.refresh()
        self.assertFalse(result["complete"])
        self.assertIn("扫描不完整", result["warnings"][0])

    def test_detected_environment_and_registered_sources_use_scoped_directories(self):
        detected = self.home / "detected"
        registered = self.home / "registered"
        kernel = write(detected / "lro/kernels/ck/sample.bc", b"ck")
        dark = write(registered / "kplo/calibration/dark.cub", b"dark")
        write(registered / "other/ignored.cub", b"ignore")
        write(self.root / "auxiliary/sources.json", {"roots": [str(registered)]})
        dependencies = Mock()
        dependencies.report.return_value = {"auxiliary": [{"name": "ISISDATA", "path": str(detected)}]}
        inventory = DataInventory(self.store, dependencies)
        self.assertTrue(inventory.refresh()["complete"])
        self.assertEqual({row["path"] for row in inventory.entries()}, {str(kernel), str(dark)})
        self.assertEqual(inventory.page(stage="辐射定标")["items"][0]["instrument"], "ShadowCam")
        self.assertEqual(inventory.page(category="CK")["items"][0]["instrument"], "LROC NAC")
        self.assertTrue(all(row["protected"] for row in inventory.entries()))

    def test_production_snapshot_and_step_artifacts_with_task_filters(self):
        run = self.root / "production" / self.a / ("a"*32)
        image = write(self.home / "M123456789LE.IMG", b"raw")
        kernel = {"md5": "a" * 32, "name": "sample.bc"}
        write(self.root / "lro-spice" / (kernel["md5"] + "-sample.bc"), b"kernel")
        out = write(run / "results/camera-01/output.cub", b"result")
        write(run / "working/temp.cub", b"partial")
        step = {"id": "camera-01", "kind": "camera", "index": 0}
        write(run / "snapshot.json", {"task_id": self.a, "steps": [step],
                                      "images": [{"path": str(image), "lro_archive": {"ck": kernel}}]})
        file = {"name": out.name, "role": "product", "attrs": attrs(out.stat())}
        write(run / "state.json", {"status": "paused", "completed": [step | {"files": [file]}]})
        result = self.inventory.refresh()
        self.assertTrue(result["complete"], result["warnings"])
        items = self.inventory.page(q="M123456789L", task_id=self.a, stage="相机初始化")["items"]
        self.assertEqual({f["kind"] for f in items}, {"result", "spice"})
        self.assertEqual(self.inventory.page(kind="intermediate")["matched"], 1)
        self.assertTrue(all(f["protected"] for f in self.inventory.entries()))

    def test_download_records_missing_and_partial_files(self):
        store = TransferStore(self.root)
        store.initialize()
        target = write(self.home / "lro/M123456789RE.IMG", b"raw")
        part = write(self.home / "lro/.lunar-job-b.part", b"fragment")
        with store.connection() as db:
            db.execute("INSERT INTO download_jobs VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       ("job", self.b, "s", "m", str(self.home), "hash", "running", None, "full", 1, "", "", None))
            for idx, (fid, name, state) in enumerate([("a", target.name, "completed"),
                                                      ("b", "other.img", "downloading"),
                                                      ("c", "absent.img", "completed")]):
                db.execute("INSERT INTO download_files VALUES(?,?,?,?)", (
                    "job", idx, fid, json.dumps({"relative_path": "lro/" + name, "status": state})))
        summary = self.inventory.refresh()
        self.assertTrue(summary["complete"], summary["warnings"])
        self.assertEqual(summary["missing"], 1)
        self.assertEqual(self.inventory.page(kind="download", task_id=self.b)["matched"], 3)
        self.assertEqual(self.inventory.page(stage="下载中")["items"][0]["path"], str(part))
        self.assertEqual(self.inventory.page(category="EDR")["items"][0]["path"], str(target))

    def test_accelerated_download_retained_pieces_are_counted_and_protected(self):
        store = TransferStore(self.root)
        store.initialize()
        folder = self.home / "lro/.lunar-job-f.part.pieces"
        image = write(folder / "image", b"partial image")
        write(folder / "other.dat", b"unknown")
        (folder / "image.aria2").symlink_to(image)
        with store.connection() as db:
            db.execute("INSERT INTO download_jobs VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       ("job", self.b, "s", "m", str(self.home), "hash", "paused", None, "download", 1, "", "", None))
            db.execute("INSERT INTO download_files VALUES(?,?,?,?)", ("job", 0, "f",
                       json.dumps({"relative_path": "lro/M123456789RE.IMG", "status": "paused"})))
        self.assertTrue(self.inventory.refresh()["complete"])
        rows = self.inventory.page(stage="保留断点")["items"]
        self.assertEqual([(r["path"], r["protected"]) for r in rows], [(str(image), True)])
        moved = folder.rename(self.home / "external")
        folder.symlink_to(moved, target_is_directory=True)
        self.inventory.refresh()
        self.assertEqual(self.inventory.page(stage="保留断点")["matched"], 0)

    def test_tile_cache_hit_records_usage_without_network(self):
        folder = self.root / "cache/lunar-tiles"
        write(folder / "wac/0/0/0.png", b"tile")
        write(folder / "wac/0/0/0.json", {"sha256": hashlib.sha256(b"tile").hexdigest()})
        with patch("planetary_workbench.lunar_tiles.urllib.request.urlopen", side_effect=AssertionError):
            self.assertEqual(LunarTiles(folder).tile("wac", 0, 0, 0), b"tile")
        self.inventory.refresh()
        self.assertEqual([r["use_count"] for r in self.inventory.entries()], [1, 1])

    def test_online_tile_is_displayed_when_quota_prevents_new_disk_writes(self):
        folder = self.root / "cache/lunar-tiles"
        manager = LunarTiles(folder)
        self.inventory.configure({"cache_limit_bytes": 1})
        missing = HTTPError("https://trek.nasa.gov", 404, "", {}, None)
        with patch("planetary_workbench.lunar_tiles.urllib.request.urlopen", side_effect=missing) as fetch:
            first = manager.tile("wac", 0, 0, 0)
            self.assertTrue(first.startswith(b"\x89PNG"))
            self.assertFalse((folder / "wac/0/0/0.png").exists())
            self.inventory.configure({"cache_limit_bytes": 65536})
            self.assertEqual(first, manager.tile("wac", 0, 0, 0))
            self.assertTrue((folder / "wac/0/0/0.png").exists())
            self.inventory.configure({"cache_limit_bytes": 1})
            self.assertEqual(first, manager.tile("wac", 0, 0, 0))
            self.assertEqual(first, manager.tile("wac", 0, 0, 1))
            self.assertFalse((folder / "wac/0/0/1.png").exists())
            self.assertEqual(fetch.call_count, 3)
