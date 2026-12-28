"""Cross-page selection must use the same filters and scene identities as the lists."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from planetary_workbench import image_filters, online_search
from planetary_workbench.domain import ConflictError, ValidationError
from planetary_workbench.service import WorkbenchService
from test_search_batches import Portal, shadowcam_rows
from test_stereo_pairs import add_local, rows, search, AVAILABLE, REGION


class BulkSelectionTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.service = WorkbenchService(self.root / "state")
        self.tid = self.service.store.create_task({"name": "条件勾选"})["id"]
        self.online = self.service.searches
        self.catalog = self.service.catalog

    def test_select_through_5000_and_replace_with_tail(self):
        portal = Portal(shadowcam_rows())
        with patch.object(online_search, "fetch", side_effect=portal):
            sid = self.online.search(self.tid, dict(source="shadowcam", text="M", use_region=False))["id"]
        def mark(op, **conditions):
            return self.online.select_matching(self.tid, sid, dict(operation=op, filters=dict(conditions=conditions)))
        self.assertEqual(mark("count")["matched"], 5053)
        self.assertEqual(mark("add")["selected_count"], 5053)
        cond = dict(sensor="shadowcam", min_resolution=1.5, max_resolution=1.5052, start="2026-06-04")
        page = self.online.page(self.tid, sid, conditions=cond)
        self.assertEqual(page["matched"], 53)
        self.assertEqual(mark("replace", **cond)["selected_count"], 53)
        self.assertEqual(mark("replace", sensor="lroc_nac")["selected_count"], 53)
        self.assertEqual(mark("remove", min_resolution=1.505)["selected_count"], 50)
        self.assertEqual(mark("remove")["selected_count"], 0)

    def test_confirmed_scope_rejects_member_changes_and_new_matches(self):
        portal = Portal(shadowcam_rows())
        with patch.object(online_search, "fetch", side_effect=portal):
            sid = self.online.search(self.tid, dict(source="shadowcam", text="M", use_region=False))["id"]
        first, second = [row["id"] for row in self.online.page(self.tid, sid)["items"][:2]]
        self.online.select(self.tid, sid, dict(ids=[first], selected=True))
        key = self.online.page(self.tid, sid)["selection_key"]
        clear = dict(operation="remove", filters={}, expected_selection_key=key)
        self.online.select(self.tid, sid, dict(ids=[first], selected=False))
        self.online.select(self.tid, sid, dict(ids=[second], selected=True))
        with self.assertRaises(ConflictError):
            self.online.select_matching(self.tid, sid, clear)
        with self.assertRaises(ConflictError):
            self.online.select_matching(self.tid, sid, dict(operation="add", filters={}, expected_matched=1))
        self.assertEqual(self.online.selection(self.tid, sid)["selected_ids"], [second])
        clear["expected_selection_key"] = self.online.page(self.tid, sid)["selection_key"]
        self.assertEqual(self.online.select_matching(self.tid, sid, clear)["selected_count"], 0)

    @unittest.skipUnless(AVAILABLE, "需要几何依赖")
    def test_scene_filter_inclusive_ranges_and_dates(self):
        sid = search(self.service, self.tid)["id"]
        def apply(filters):
            return self.online.select_matching(self.tid, sid, dict(operation="replace", filters=filters))
        self.assertEqual(apply({})["matched"], 2)
        cond = dict(sensor="lroc_nac", start="2020-01-03", end="2020-01-03",
                    min_incidence=42, max_incidence=42, max_emission=5, min_resolution=1.5)
        marked = apply(dict(conditions=cond))
        page = self.online.page(self.tid, sid, conditions=cond)
        self.assertEqual(marked["matched"], 1)
        self.assertEqual(page["matched"], 1)
        self.assertEqual(page["selected_count"], 1)
        self.assertEqual(apply(dict(q="not a scene"))["selected_count"], 1)
        self.assertEqual(apply(dict(conditions={"min_incidence": 43}))["matched"], 0)

    def test_local_scope_uses_index_and_preserves_on_empty(self):
        folder = self.root / "images"
        folder.mkdir()
        for i in range(123):
            p = folder / (f"M{110000000+i}RE.IMG" if i<115 else f"M{110000000+i}SC.cub")
            p.write_bytes(b"A" * (1024 if i < 113 else 2048))
            Path(str(p)+".meta.json").write_text(json.dumps(dict(product_id=p.stem, resolution_m=1,
                                                         observed_at="2025-02-21T01:02:03Z")))
        self.catalog.import_path(self.tid, str(folder))
        tid2 = self.service.store.create_task({"name":"另一个任务"})["id"]
        self.catalog.import_path(tid2, str(next(folder.glob("*.IMG"))))
        cond = dict(extension="img", sensor="lroc_nac", level="EDR", max_resolution=1,
                    min_size=1/1024, max_size=1/1024, start="2025-02-21", end="2025-02-21")
        def mark(op, q="", **conditions):
            return self.catalog.select_matching(self.tid, dict(operation=op, filters=dict(q=q, conditions=conditions)))
        self.assertEqual(mark("count", **cond)["matched"], 113)
        self.assertEqual(self.catalog.page(self.tid)["selected"], 0)
        self.assertEqual(mark("add", **cond)["selected"], 113)
        self.assertEqual(self.catalog.page(self.tid, conditions=cond, offset=100)["matched"], 113)
        self.assertEqual(mark("replace", "不存在")["selected"], 113)
        self.assertEqual(mark("remove", "M11000010")["selected"], 103)
        self.assertEqual(mark("replace", level="CDR", sensor="shadowcam")["selected"], 8)
        self.assertEqual(mark("add")["selected"], 123)
        self.assertEqual(mark("remove")["selected"], 0)
        self.assertEqual(self.catalog.page(tid2)["selected"], 0)

    @unittest.skipUnless(AVAILABLE, "需要几何依赖")
    def test_pair_selection_before_display_limit_and_reject_changed_context(self):
        self.service.store.update_task(self.tid, dict(revision=1, task={"name":"像对"}, region=REGION))
        base = rows()[0]
        candidates = [dict(base, identifier=f"M{101500000+i}RE", start_time=f"2020-01-01T00:{i//60:02d}:{i%60:02d}Z")
                      for i in range(120)]
        sid = search(self.service, self.tid, candidates)["id"]
        pairs = self.service.pairs
        query = dict(source="online", search_id=sid)
        result = pairs.run(self.tid, query)
        self.assertGreater(result["matched"], len(result["items"]))
        self.assertEqual(result["matched_scenes"], 120)
        key = result["selection_token"]
        self.assertEqual(pairs.mark(self.tid, {"token":key,"selected":True})["selected_count"], 120)
        self.assertEqual(pairs.mark(self.tid, {"token":key,"selected":False})["selected_count"], 0)
        add_local(self.service, self.tid, self.root)
        local = pairs.run(self.tid, {"source":"local"})
        with self.assertRaises(ConflictError):
            pairs.mark(self.tid, {"token":key,"selected":True})
        key = local["selection_token"]
        self.assertEqual(pairs.mark(self.tid, {"token":key,"selected":True})["selected"], 2)
        self.assertEqual(self.online.page(self.tid, sid)["selected_count"], 0)
        self.service.store.update_task(self.tid, dict(revision=2, task={"name":"新任务名"},region=REGION))
        with self.assertRaises(ConflictError):
            pairs.mark(self.tid, {"token":key,"selected":False})

    def test_unsupported_or_invalid_ranges(self):
        for value in ({"min_resolution": True}, {"start":"2026-02-29"},
                      {"start":"2020-01-02", "end":"2020-01-01"},
                      {"min_incidence":9, "max_incidence":8}, {"max_size":1},
                      {"level":"EDR"}, {"max_emission":float("nan")}, {"sensor":[]}, {1: 1}):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                image_filters.validate(value)
