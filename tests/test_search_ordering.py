"""检索结果按已加载全集筛选与排序，历史记录、跨页勾选不随视图改变。"""

import csv
import io
import tempfile
import unittest
from unittest.mock import patch

from planetary_workbench import online_search, search_spatial
from planetary_workbench.domain import ValidationError
from planetary_workbench.store import TaskStore


class ResultOrderTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = TaskStore(folder.name)
        self.task = self.store.create_task({"name": "本地筛选"})["id"]
        self.search = online_search.OnlineSearch(self.store)

    def load(self, rows):
        response = [{"dataset": "luna_lroc_pds_nac_edrcdr", "data": rows, "total_count": len(rows)}]
        with patch.object(online_search, "fetch", return_value=(response, "fixture")):
            page = self.search.search(self.task, {"source": "lroc_nac", "text": "nac", "use_region": False})
        self.sid = page["id"]
        self.ids = {row["identifier"]: "luna_lroc_pds_nac_edrcdr:" + row["identifier"] for row in rows}

    def page(self, **kwargs):
        return self.search.page(self.task, self.sid, **kwargs)

    def choose(self, *products):
        return self.search.select(self.task, self.sid, {"ids": [self.ids[p] for p in products], "selected": True})

    def test_local_product_filter_and_global_sort_before_paging(self):
        self.load([
            {"identifier": f"M{i:03}", "edr_cdr_indicator": "EDR" if i % 2 else "CDR",
             "resolution": str(i + 0.5)}
            for i in range(120)
        ])
        self.choose("M000", "M001", "M119")
        with patch.object(online_search, "fetch", side_effect=AssertionError("本地结果操作不能联网")):
            first = self.page(product_type="EDR", order="resolution_desc")
            second = self.page(product_type="EDR", order="resolution_desc", offset=50)
            self.assertEqual((first["total_loaded"], first["matched"], first["selected_count"]), (120, 60, 3))
            self.assertEqual(first["outside_selection"], [self.ids["M000"]])
            self.assertEqual(second["outside_selection"], first["outside_selection"])
            hidden=self.search.selection(self.task,self.sid,subset=first["outside_selection"])
            self.assertEqual(hidden["selected_ids"],[self.ids["M000"]])
            self.assertTrue(first["has_more"])
            self.assertFalse(second["has_more"])
            items = first["items"] + second["items"]
            self.assertEqual([r["product_id"] for r in items], [f"M{i:03}" for i in range(119, 0, -2)])
            self.assertEqual([r["product_id"] for r in items if r["selected"]], ["M119", "M001"])
            local = self.page(product_type="CDR", q="m01", order="product_asc")
            self.assertEqual([r["product_id"] for r in local["items"]], ["M010", "M012", "M014", "M016", "M018"])
            self.assertEqual(local["criteria"]["product_type"], "")
            # 不随当前可见条目重写冻结的来源顺序、条件、勾选或 CSV。
            self.search = online_search.OnlineSearch(self.store)
            reopened = self.page(offset=100)
            self.assertEqual(reopened["items"][0]["product_id"], "M100")
            self.assertEqual(reopened["query_url"], first["query_url"])
            self.assertEqual(reopened["selected_count"], 3)
            exported = csv.DictReader(io.StringIO(self.search.export(self.task, self.sid).lstrip("\ufeff")))
            self.assertEqual([r["product_id"] for r in exported], ["M000", "M001", "M119"])

    def test_unknown_exclusions_are_separate_from_zero_and_do_not_unselect(self):
        from planetary_workbench import effective_coverage as ec
        self.load([dict(identifier=k) for k in ("A","B","C")])
        self.choose("A","C")
        estimates = {ec.scene_id(self.ids["A"]):dict(coverage=0), ec.scene_id(self.ids["B"]):dict(coverage=50)}
        with patch.object(ec, "read", return_value=estimates):
            zero = self.page(min_effective=0)
            self.assertEqual(zero["matched"], 2)
            self.assertEqual(zero["outside_selection"], [self.ids["C"]])
            strict = self.page(min_effective=10)
            self.assertEqual(strict["excluded_by_threshold"], dict(unknown=1, below=1))
            self.assertEqual(strict["matched"], 1)
            self.assertEqual(len(strict["outside_selection"]), 2)
            self.assertEqual(self.page()["selected_count"], 2)

    def test_each_column_uses_original_values_and_unknowns_always_sort_last(self):
        relations = {
            "B": {"status": "intersects", "coverage_percent": 99.9997},
            "D": {"status": "not_checked"},
            "A": {"status": "touches", "coverage_percent": 0},
            "C": {"status": "disjoint", "coverage_percent": 0},
            "F": {"status": "intersects", "coverage_percent": 99.9998},
        }

        def frozen_results(rows, region):
            for row in rows:
                if row["product_id"] in relations:  # E 代表没有空间复核字段的旧记录。
                    row["region_relation"] = relations[row["product_id"]]
            return rows, {}

        records = [
            ("B", "CDR", "2025-01-01T01:00:00.000002+01:00", 1.20002, 10, 90),
            ("D", "?", "无效日期", "NaN", None, False),
            ("A", "EDR", "2025-01-01 00:00:00.000001+00", 1.20001, 20, 0),
            ("C", "EDR", "2025-01-01T00:05:00Z", 1.20002, 0, 2),
            ("E", None, None, None, None, None),
            ("F", "CDR", "2025-01-01 00:06:00", 1.20003, 89, 5),
        ]
        fields = ("identifier", "edr_cdr_indicator", "start_time", "resolution", "incidence_angle", "emission_angle")
        with patch.object(search_spatial, "review", side_effect=frozen_results):
            self.load([dict(zip(fields, row)) for row in records])
        self.choose("B", "C")

        def sequence(order, **kwargs):
            return "".join(row["product_id"] for row in self.page(order=order, **kwargs)["items"])

        for column, ascending, descending in [
            ("selected", "DAEFBC", "BCDAEF"),
            ("product", "ABCDEF", "FEDCBA"),
            ("observed", "ABCFDE", "FCBADE"),
            ("resolution", "ABCFDE", "FBCADE"),
            ("type", "BFACDE", "ACBFDE"),
            ("incidence", "CBAFDE", "FABCDE"),
            ("emission", "ACFBDE", "BFCADE"),
            ("relation", "CABFDE", "BFACDE"),
            ("coverage", "ACBFDE", "FBACDE"),
        ]:
            with self.subTest(column=column):
                self.assertEqual(sequence(column + "_asc"), ascending)
                self.assertEqual(sequence(column + "_desc"), descending)
        self.assertEqual(sequence("coverage", min_coverage=0), "FBAC")
        self.assertEqual(sequence("newest", product_type="CDR", relation="intersects", min_coverage=99.99975), "F")
        self.assertEqual(sequence("source"), "BDACEF")
        for old, new in [("coverage", "coverage_desc"), ("resolution", "resolution_asc"), ("newest", "observed_desc")]:
            self.assertEqual(sequence(old), sequence(new))

    def test_unsupported_values_are_rejected(self):
        self.load([{"identifier": "M123"}])
        self.assertEqual(self.page(product_type="EDR")["matched"], 0)
        for option in ("ascending", "raw_metadata_desc", "coverage_first", "type", "source_asc", None, []):
            with self.subTest(order=option), self.assertRaises(ValidationError):
                self.page(order=option)
        for option in ("edr", "EDR,CDR", "IMG", None, []):
            with self.subTest(product_type=option), self.assertRaises(ValidationError):
                self.page(product_type=option)
