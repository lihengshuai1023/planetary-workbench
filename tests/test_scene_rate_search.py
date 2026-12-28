"""整景有效成像率与研究区有效覆盖率独立筛选，旧快照与按景索引结果一致。"""
import csv
import io
import json
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from planetary_workbench import online_search
from planetary_workbench.domain import ConflictError, ValidationError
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

    def test_picker_rechecks_exact_matches_and_selection_when_coverage_changes(self):
        for sid in self.sids:
            with self.subTest(indexed=sid==self.sids[1]):
                page = self.page(sid)
                ids = [row["id"] for row in page["items"]]
                def select(index, value):
                    self.search.select(self.tid, sid, dict(ids=[ids[index]], selected=value))
                def coverage(index, value):
                    with self.search.connection() as db:
                        db.execute("UPDATE effective_masks SET metadata=? WHERE region=? AND scene=?",
                                   (json.dumps(dict(coverage=value)), page["effective_key"], product(index)[:-1]))
                filters = dict(min_effective=100)
                def preview():
                    return self.search.select_matching(self.tid, sid, dict(operation="count", filters=filters, include_keys=True))
                def commit(snapshot, operation="replace"):
                    return self.search.select_matching(self.tid, sid, dict(operation=operation, filters=filters,
                        expected_matched=snapshot["matched"], expected_matched_key=snapshot["matched_key"],
                        expected_selection_key=snapshot["selection_key"]))
                select(7, True)
                before = preview()
                self.assertEqual(before["selection_key"], self.page(sid)["selection_key"])
                self.assertEqual(before["matched"], 3)
                coverage(4, 100)
                with self.assertRaisesRegex(ConflictError, "匹配数量"):
                    commit(before, "add")
                coverage(3, 99)
                self.assertEqual(preview()["matched"], before["matched"])
                with self.assertRaisesRegex(ConflictError, "匹配影像"):
                    commit(before)
                self.assertEqual(self.search.selection(self.tid, sid)["selected_ids"], [ids[7]])
                reviewed = preview()
                select(7, False)
                select(8, True)
                with self.assertRaisesRegex(ConflictError, "勾选"):
                    commit(reviewed)
                self.assertEqual(self.search.selection(self.tid, sid)["selected_ids"], [ids[8]])
                self.assertEqual(commit(preview())["selected_count"], 3)
                self.assertEqual(set(self.search.selection(self.tid, sid)["selected_ids"]), {ids[0],ids[1],ids[4]})
                subset = self.search.selection(self.tid, sid, subset=[ids[1]])
                self.assertEqual(subset["selection_key"], self.page(sid)["selection_key"])
                self.assertEqual(subset["selected_ids"], [ids[1]])
                coverage(3, 100)
                coverage(4, 98)

    def test_purpose_order_before_paging_with_explanations_and_no_side_effect(self):
        key=self.page(self.sids[0])["effective_key"]
        with self.search.connection() as db:
            for index,values in [(50,dict(coverage=82,texture=79)), (51,dict(coverage=94,native_check=True)),
                                  (52,dict(coverage=1,texture=0)), (53,dict(coverage=100,signal=99))]:
                db.execute("UPDATE effective_masks SET metadata=? WHERE region=? AND scene=?",
                           (json.dumps(values),key,product(index)[:-1]))
        for sid in self.sids:
            for mode,index in [("dom",53),("dem",50),("local",51)]:
                page=self.page(sid,order=mode)
                self.assertEqual(page["items"][0]["product_id"],product(index))
                self.assertTrue(page["items"][0]["rank_reason"])
                self.assertEqual((page["selected_count"],page["matched"]),(0,55))
            self.assertEqual(self.page(sid,order="dem",offset=50)["items"][-1]["product_id"],product(52))
            self.assertNotIn("rank_note",self.page(sid))

    def test_threshold_unknown_pages_use_same_population_without_selection_changes(self):
        with patch.object(online_search, "fetch", side_effect=AssertionError("只读本地检索")):
            for sid in self.sids:
                page = self.page(sid)
                chosen = [page["items"][i]["id"] for i in (0, 3, 4)]
                self.search.select(self.tid, sid, dict(ids=chosen, selected=True))
                filters = dict(min_effective=70, min_scene_rate=90, conditions={"sensor":"lroc_nac"})
                original = self.page(sid, **filters)
                self.assertEqual(original["matched"], 0)
                self.assertEqual(original["excluded_by_threshold"], dict(unknown=4, below=51))
                view = dict(filters, threshold_view="unknown")
                rows = self.page(sid, order="product_desc", **view)
                self.assertEqual([r["product_id"] for r in rows["items"]], [product(i) for i in (54,2,1,0)])
                self.assertEqual(rows["outside_selection"], sorted(chosen[1:]))
                counted = self.search.select_matching(self.tid, sid, dict(operation="count", filters=view))
                self.assertEqual(counted, dict(matched=4, matched_selected=1, selected_count=3))
                # 所有几何值未知时，另两项也未知的条目不能重复列出。
                more = dict(view, min_coverage=0, order="product_asc")
                first, tail = (self.page(sid, offset=start, **more) for start in (0, 50))
                self.assertEqual(first["matched"], 55)
                self.assertEqual([r["product_id"] for r in first["items"] + tail["items"]],
                                 [product(i) for i in range(55)])
                self.assertEqual(self.page(sid, **filters), original)
                for bad in (dict(threshold_view="unknown"), dict(threshold_view="other", min_coverage=0)):
                    with self.assertRaises(ValidationError):
                        self.page(sid, **bad)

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
