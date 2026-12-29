"""检索结果按已加载全集筛选与排序，历史记录、跨页勾选不随视图改变。"""

import csv
import io
import json
import tempfile
import unittest
from unittest.mock import patch

from planetary_workbench import effective_coverage, online_search, search_spatial
from planetary_workbench.domain import ConflictError, ValidationError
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

    def snapshots(self, rows):
        nac = ([dict(dataset="luna_lroc_pds_nac_edrcdr",data=rows,total_count=len(rows))],"fixture")
        empty = ([dict(dataset="luna_shadowcam_pds",data=[],total_count=0)],"fixture")
        with patch.object(online_search,"fetch",side_effect=[nac,empty,nac]):
            pages = [self.search.search(self.task,dict(source=source,text="M",use_region=False))
                     for source in ("lroc_nac","combined")]
        self.assertNotIn("storage",pages[0])
        self.assertEqual(pages[1]["storage"],"scenes")
        return [page["id"] for page in pages]

    def test_export_refuses_a_different_selection_with_same_count(self):
        products=["M000000001RE","M000000002RE"]
        for self.sid in self.snapshots([dict(identifier=p) for p in products]):
            ids=[row["id"] for row in self.page()["items"]]
            self.search.select(self.task,self.sid,dict(ids=ids[:1],selected=True))
            key=self.page(q="not-in-view")["selection_key"]
            self.assertEqual(self.search.export(self.task,self.sid,expected_key=key),self.search.export(self.task,self.sid))
            self.search.select(self.task,self.sid,dict(ids=ids[:1],selected=False))
            self.search.select(self.task,self.sid,dict(ids=ids[1:],selected=True))
            self.assertEqual(self.page()["selected_count"],1)
            with self.assertRaisesRegex(ConflictError,"勾选已变化"):
                self.search.export(self.task,self.sid,expected_key=key)

    def test_no_area_purpose_fallback_tracks_actual_resolution_in_both_stores(self):
        rows=[dict(identifier=f"M{i:09d}RE",resolution=r) for i,r in enumerate([3,1,None])]
        for self.sid in self.snapshots(rows):
            for order in ("dom","dem"):
                page=self.page(order=order)
                self.assertIn("暂按分辨率",page["rank_note"])
                self.assertEqual([i["resolution_m"] for i in page["items"]],[1.,3.,None])
                self.assertEqual([i["rank_reason"] for i in page["items"]],["按分辨率","按分辨率","分辨率未知"])
            self.assertNotIn("有效覆盖",self.page(order="local")["rank_note"])

    def test_cross_page_select_all_checks_members_even_when_reanalysis_keeps_the_count(self):
        rows=[dict(identifier=f"M{i:09d}RE") for i in range(52)]
        for self.sid in self.snapshots(rows):
            ids=[row["id"] for offset in (0,50) for row in self.page(offset=offset)["items"]]
            def recompute(skip):
                masks={effective_coverage.scene_id(key):dict(status="estimated",coverage=99)
                       for key in ids if key!=skip}
                return patch.object(effective_coverage,"read",return_value=masks)
            filters=dict(min_effective=95)
            with recompute(ids[-1]):
                first=self.page(**filters)
                last=self.page(**filters,offset=50,order="product_desc")
                self.assertEqual(first["matched"],51)
                self.assertEqual(first["matched_key"],last["matched_key"])
                unknown=self.page(**filters,threshold_view="unknown")
                self.assertEqual(unknown["matched_key"],online_search.fingerprint(ids[-1:]))
            request=dict(operation="add",filters=filters,expected_matched=first["matched"],
                         expected_selection_key=first["selection_key"],expected_matched_key=first["matched_key"])
            with recompute(ids[-2]):
                with self.assertRaisesRegex(ConflictError,"匹配影像"):
                    self.search.select_matching(self.task,self.sid,request)
                self.assertEqual(self.page()["selected_count"],0)
                request["expected_matched_key"]=self.page(**filters)["matched_key"]
                self.search.select_matching(self.task,self.sid,request)
                self.assertEqual(set(self.search.selection(self.task,self.sid)["selected_ids"]),set(ids)-{ids[-2]})

    def test_utc_order_and_filter_keep_source_timestamps_in_both_formats_and_csv(self):
        raw = ["2010-01-01T23:00:00.000002Z", "2010-01-02T00:00:00.000001+01:00",
               "2010-01-01 23:00:00.000003", "2010-01-01T23:15:00-0330", "invalid", None]
        rows = [dict(identifier=f"M{i:09d}RE", start_time=v) for i,v in enumerate(raw)]
        for self.sid in self.snapshots(rows):
            ordered = self.page(order="observed_asc",conditions=dict(start="2010-01-01",end="2010-01-01"))
            self.assertEqual([r["observed_at"] for r in ordered["items"]], [raw[1],raw[0],raw[2]])
            ids = [r["id"] for r in self.page()["items"]]
            self.search.select(self.task,self.sid,dict(ids=ids,selected=True))
            selected = self.search.selection(self.task,self.sid)
            self.assertEqual([r["observed_at"] for r in selected["items"]],raw)
            exported = csv.DictReader(io.StringIO(self.search.export(self.task,self.sid)))
            self.assertEqual([r["observed_at"] for r in exported],raw[:-1]+[""])

    def test_sort_ties_missing_dates_and_batch_selection_across_snapshot_formats(self):
        rows = [dict(identifier=f"M{i:09d}RE",resolution=1,emission_angle=0,
                     start_time="2026-01-02T00:20:00+01:00") for i in range(57)]
        rows[1]["start_time"] = "0001-01-01T00:00:00+01:00"
        del rows[55]["start_time"]
        rows.append(dict(rows[0],identifier="M000000000RC"))
        good = [r["identifier"] for i,r in enumerate(rows[:57]) if i not in (1,55)]
        filters = dict(relation="footprint_pending",conditions=dict(
            sensor="lroc_nac", start="2026-01-01",end="2026-01-01",min_emission=0,max_resolution=1))
        for self.sid in self.snapshots(rows):
            self.assertEqual(self.page(q="RE|M")["matched"],0)
            tail = self.page(order="observed_desc",offset=50)
            self.assertEqual([r["product_id"] for r in tail["items"][-2:]],["M000000001RE","M000000055RE"])
            for order in ("observed_asc","dom","dem","local"):
                first,second = [self.page(order=order,offset=start,**filters) for start in (0,50)]
                self.assertEqual((first["matched"],first["has_more"],second["has_more"]), (55,True,False))
                self.assertEqual([r["product_id"] for r in first["items"]+second["items"]],good)
            result=self.search.select_matching(self.task,self.sid,dict(operation="add",filters=filters))
            self.assertEqual((result["matched"],result["selected_count"]), (55,55))
            self.assertEqual([v.split(":")[-1] for v in self.search.selection(self.task,self.sid)["selected_ids"]],good)

    def test_indexed_legacy_edr_cdr_selection_matches_preview_check_export_and_deselect(self):
        rows = [dict(identifier=f"M{i:09d}R{level}") for i in range(3) for level in "EC"]
        self.sid = self.snapshots(rows)[1]
        other = self.store.create_task({"name":"其他任务"})["id"]
        raw = ["luna_lroc_pds_nac_edrcdr:"+rows[i]["identifier"] for i in (1,0,3)]
        with self.search.connection() as db:
            db.execute("UPDATE searches SET selection=? WHERE id=?", (json.dumps(raw),self.sid))
        page = self.page(order="selected_desc")
        selected = [r["id"] for r in page["items"] if r["selected"]]
        self.assertEqual((page["selected_count"],len(selected),page["outside_selection"]),(2,2,[]))
        review = self.search.selection(self.task,self.sid)
        self.assertEqual((review["selected_ids"],review["selection_key"]), (selected,page["selection_key"]))
        _,document,_ = self.search._record(self.task,self.sid)
        with self.search.connection() as db:
            self.assertEqual(online_search.check_selection(db,self.task,document,page["selection_key"]),set(selected))
        self.assertEqual([r["id"] for r in self.search._selected(document,set(raw))],selected)
        csv_rows = csv.DictReader(io.StringIO(self.search.export(self.task,self.sid).lstrip("\ufeff")))
        self.assertEqual([r["product_id"] for r in csv_rows],["M000000000RE","M000000001RE"])
        filters = dict(q="M000000000RC")
        count = self.search.select_matching(self.task,self.sid,dict(operation="count",filters=filters,include_keys=True))
        self.assertEqual((count["selection_key"],count["matched_selected"]), (page["selection_key"],1))
        with self.assertRaises(KeyError):
            self.search.select_matching(other,self.sid,dict(operation="remove",filters=filters))
        changed = self.search.select_matching(self.task,self.sid,dict(operation="remove",filters=filters,
                                               expected_selection_key=count["selection_key"]))
        self.assertEqual(changed["selected_count"],1)
        self.assertEqual(self.search.select(self.task,self.sid,dict(ids=raw[-1:],selected=False))["selected_count"],0)

    def test_recheck_legacy_index_with_a_previously_checked_cdr_and_missing_columns(self):
        rows = [dict(identifier="M000000000R"+level) for level in "EC"]
        self.sid = self.snapshots(rows)[1]
        with self.search.connection() as db:
            members = json.loads(db.execute("SELECT data FROM search_scenes WHERE search_id=?",(self.sid,)).fetchone()[0])
            for row in members:
                row.pop("region_relation",None)
                row.pop("emission_deg",None)
                row["footprint_audit"]=dict(status="pending")
                if row["product_id"].endswith("C"):
                    row["region_relation"]=dict(status="intersects")
                    cdr=row["id"]
            db.execute("UPDATE search_scenes SET data=?,canonical=? WHERE search_id=?",(json.dumps(members),cdr,self.sid))
            db.execute("UPDATE searches SET selection=? WHERE id=?",(json.dumps([cdr]),self.sid))
        checked = self.search.review_region(self.task,self.sid)
        self.assertTrue(checked["items"][0]["selected"])
        self.assertEqual(checked["items"][0]["region_relation"]["status"],"not_checked")
        self.assertEqual(self.page(relation="not_checked")["matched"],1)

    def test_local_rank_rejects_conflicting_ids_and_preserves_valid_same_scene(self):
        def product(i):
            return f"M{i:09d}RE"
        def local(i,label,**changes):
            return dict(id=str(i),product_id=product(i),label_product=label,path="probe.img",
                        target="moon",conflicts=0) | changes
        registered = [local(1,product(2)), local(3,"unknown"),local(4,product(4),conflicts=1),
                      local(5,product(5),target="Mars"),local(6,product(6)[:-1]+"C")]
        estimates = {product(i)[:-1]:dict(coverage=20,native_check=True,local_id=str(i)) for i in (4,5,6)}
        estimates[product(0)[:-1]]=dict(coverage=99.99999,texture=.0001)
        for self.sid in self.snapshots([dict(identifier=product(i)) for i in range(7)]):
            with patch("planetary_workbench.selection_local.registered",return_value=registered), \
                    patch.object(effective_coverage,"read",return_value=estimates):
                ranked = self.page(order="local")["items"]
                self.assertEqual([(r["product_id"],r["rank_reason"]) for r in ranked[:2]],
                                 [(product(6),"已在本地复核"),(product(3),"同景登记待复核")])
                self.assertTrue(all(r["rank_reason"]=="未匹配登记" for r in ranked[2:]))
                self.assertEqual(self.page(order="dom")["items"][0]["rank_reason"],"有效覆盖 >99.99%")
                self.assertEqual(self.page(order="dem")["items"][0]["rank_reason"],"纹理覆盖 <0.01%")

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
