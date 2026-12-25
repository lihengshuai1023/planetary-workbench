"""整景有效成像率与研究区有效覆盖率独立筛选，旧快照与按景索引结果一致。"""
import csv
import io
import json
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from planetary_workbench import online_search
from planetary_workbench.domain import ValidationError
from planetary_workbench.server import Handler
from planetary_workbench.store import TaskStore


def product(i):
    return f"M{i:09d}RE"


class SceneRateSearchTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = TaskStore(folder.name)
        task = {"name": "整景有效成像率"}
        self.tid = self.store.create_task(task)["id"]
        self.store.update_task(self.tid, dict(task=task, revision=1, bounds=dict(west=0, east=1, south=0, north=1)))
        self.search = online_search.OnlineSearch(self.store)
        rows = [dict(identifier=product(i)) for i in range(55)]
        # 同一景的定标版只记一次，沿用同一份分析。
        rows.append(dict(identifier=product(54)[:-1] + "C"))
        nac = ([dict(dataset="luna_lroc_pds_nac_edrcdr", total_count=len(rows), data=rows)], "fixture")
        empty = ([dict(dataset="luna_shadowcam_pds", total_count=0, data=[])], "fixture")
        with patch.object(online_search, "fetch", side_effect=[nac, empty, nac]):
            inline, indexed = [self.search.search(self.tid, dict(source=source, text="M", use_region=False))
                               for source in ("lroc_nac", "combined")]
        self.assertNotIn("storage", inline)
        self.assertEqual(indexed["storage"], "scenes")
        self.sids = [inline["id"], indexed["id"]]
        # 0 缺少整景证据，1 是旧记录，2 未分析，3 为真实 0%，54 仅有整景估计。
        metadata = {0: dict(coverage=100, scene_rate=None, scene_rate_info=dict(reason="无整景证据")),
                    1: dict(coverage=100)}
        for i in range(3, 55):
            rate = min(100, 2 * (i - 3))
            info = dict(source="整景样例", method="mask", sample_m=8, valid_cells=rate, total_cells=100,
                        estimated=False)
            metadata[i] = dict(scene_rate=rate, scene_rate_info=info, coverage=100-rate, sample_m=4)
        del metadata[54]["coverage"]
        with self.search.connection() as db:
            db.executemany("INSERT INTO effective_masks(task_id,region,scene,metadata) VALUES (?,?,?,?)",
                           ((self.tid, inline["effective_key"], product(i)[:-1], json.dumps(meta))
                            for i, meta in metadata.items()))

    def page(self, sid, **options):
        return self.search.page(self.tid, sid, **options)

    def test_global_sort_stable_ties_unknowns_last_and_independent_thresholds(self):
        for sid in self.sids:
            for direction, known in (("asc", list(range(3, 55))), ("desc", [53, 54, *range(52, 2, -1)])):
                with self.subTest(sid=sid, direction=direction):
                    pages = [self.page(sid, order="scene_rate_" + direction, offset=i) for i in (0, 50)]
                    self.assertEqual([p["has_more"] for p in pages], [True, False])
                    self.assertEqual([row["product_id"] for p in pages for row in p["items"]],
                                     [product(i) for i in known + [0, 1, 2]])
            self.assertEqual(self.page(sid, min_scene_rate=0)["matched"], 52)
            self.assertEqual(self.page(sid, effective_status="scene_known")["matched"], 52)
            self.assertEqual(self.page(sid, effective_status="scene_unknown")["matched"], 3)
            self.assertEqual(self.page(sid, min_scene_rate=100, effective_status="unknown")["matched"], 1)
            overlap = self.page(sid, min_scene_rate=80, min_effective=10, order="effective_desc")
            self.assertEqual([r["product_id"] for r in overlap["items"]], [product(i) for i in range(43, 49)])

    def test_select_all_pages_and_export_separate_metrics(self):
        for sid in self.sids:
            def choose(operation, **filters):
                return self.search.select_matching(self.tid, sid, dict(operation=operation, filters=filters))

            self.assertEqual(choose("count", min_scene_rate=98)["matched"], 3)
            self.assertEqual(choose("replace", min_scene_rate=0)["selected_count"], 52)
            self.assertEqual(choose("remove", min_scene_rate=100)["selected_count"], 50)
            self.assertEqual(choose("add", effective_status="scene_unknown")["selected_count"], 53)
            data = self.search.export(self.tid, sid).lstrip("\ufeff")
            rows = list(csv.DictReader(io.StringIO(data)))
            self.assertEqual([r["product_id"] for r in rows], [product(i) for i in range(53)])
            self.assertEqual([r["scene_rate_percent"] for r in rows[:4]], ["", "", "", "0"])
            self.assertEqual(rows[0]["scene_rate_reason"], "无整景证据")
            row = rows[3]
            self.assertEqual((row["effective_percent"], row["sample_m"]), ("100", "4"))
            self.assertEqual([row["scene_rate_" + k] for k in ("source", "method", "sample_m", "valid_cells",
                                                                "total_cells", "estimated")],
                             ["整景样例", "mask", "8", "0", "100", "False"])

    def test_query_parameter_and_invalid_thresholds(self):
        sid = self.sids[1]
        handler = object.__new__(Handler)
        service = SimpleNamespace(searches=self.search, store=self.store,
                                  downloads=SimpleNamespace(cached_sizes=lambda *_: {}))
        handler.server = SimpleNamespace(service=service)
        handler.command = "GET"
        handler.send_payload = Mock()
        path = f"/api/tasks/{self.tid}/searches/{sid}"
        handler.path = path + "?min_scene_rate=98&order=scene_rate_desc&offset=1"
        handler.dispatch_api(path)
        status, result = handler.send_payload.call_args.args
        self.assertEqual((status, result["matched"]), (200, 3))
        self.assertEqual([r["product_id"] for r in result["items"]], [product(54), product(52)])
        for bad in ("NaN", "inf", "oops", "-0.1", "100.01"):
            handler.path = path + "?min_scene_rate=" + bad
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                handler.dispatch_api(path)
        for bad in (False, "1", [], 101):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                self.search.select_matching(self.tid, sid, dict(operation="add", filters=dict(min_scene_rate=bad)))
