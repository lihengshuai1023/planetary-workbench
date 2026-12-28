"""勾选足迹独立于表格分页和筛选，覆盖旧 JSON 与分批索引。"""

import importlib.util
import json
import tempfile
import unittest
import uuid
from unittest.mock import patch

from planetary_workbench import online_search, search_footprints
from planetary_workbench.domain import ConflictError, ValidationError
from planetary_workbench.store import TaskStore


def image(i):
    name = f"M{i:09d}RE"
    x = i / 10
    outline = dict(type="Polygon", coordinates=[[[x, -85], [x + .05, -85], [x, -84], [x, -85]]])
    return dict(id="luna_lroc_pds_nac_edrcdr:" + name, product_id=name, footprint=outline,
                raw_metadata={"other": "不要返回原始数据"})


class FootprintTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = TaskStore(tmp.name)
        self.task = self.store.create_task({"name": "勾选足迹"})["id"]
        self.searches = online_search.OnlineSearch(self.store)

    def register(self, items, *, indexed):
        sid = str(uuid.uuid4())
        doc = dict(id=sid, task_id=self.task, total_loaded=len(items))
        with self.searches.connection() as db:
            if indexed:
                doc["storage"] = "scenes"
                db.executemany(
                    """INSERT INTO search_scenes
                       (search_id,scene,position,canonical,identifiers,outline,data) VALUES (?,?,?,?,?,?,?)""",
                    ((sid, online_search.scene_key(row["id"]), i, row["id"], row["product_id"].casefold(),
                      int(bool(row["footprint"])), json.dumps([row])) for i, row in enumerate(items)))
            else:
                doc["items"] = items
            db.execute("INSERT INTO searches VALUES (?,?,?,?,?,?)",
                       (sid, self.task, 1, "", json.dumps(doc), json.dumps([r["id"] for r in reversed(items)])))
        return sid

    def test_centers_are_not_footprints_and_follow_the_selection(self):
        for indexed in (True, False):
            items = [dict(image(1), footprint=None, center_latitude=-83.5, center_longitude=195.5,
                          footprint_audit={"status":"pending"}),
                     dict(image(2), footprint=None, center_latitude=-123, center_longitude=10), image(3)]
            sid = self.register(items, indexed=indexed)
            page = self.searches.page(self.task, sid, q="no-match")
            self.assertEqual(len(page["footprints"]), 1)
            self.assertEqual(page["footprint_centers"], [{"scene":items[0]["product_id"],"xy":[-164.5,-83.5]}])
            self.searches.select(self.task,sid,dict(ids=[items[0]["id"]],selected=False))
            self.assertFalse(self.searches.page(self.task, sid).get("footprint_centers"))

    def test_center_only_selection_crosses_the_inline_limit_and_pending_overrides_stale_geometry(self):
        for indexed in (True, False):
            with self.subTest(indexed=indexed):
                items = [dict(image(i), footprint=None, center_latitude=-83, center_longitude=195)
                         for i in range(201)]
                items[0].update(footprint=image(0)["footprint"],footprint_audit=dict(status="pending"))
                items[1].update(footprint_audit=None,raw_metadata=None,region_relation=None)
                items[2].update(footprint_audit={"source":"旧记录"})
                sid = self.register(items, indexed=indexed)
                page = self.searches.page(self.task, sid, relation="footprint_pending")
                self.assertEqual(page["matched"], 201)
                self.assertIsNone(page["items"][0]["footprint"])
                summary = page["footprint_summary"]
                self.assertEqual((summary["available"],summary["centers"],summary["center_total"]), (0,201,201))
                self.assertFalse(page.get("footprint_centers"))
                batch = search_footprints.page(self.searches, self.task, sid, 0, summary["key"])
                self.assertEqual((batch["items"], batch["next_offset"]), ([], None))
                self.assertEqual(batch["centers"], [dict(scene=row["product_id"],xy=[-165,-83]) for row in items])
                self.searches.select(self.task, sid, dict(ids=[items[-1]["id"]],selected=False))
                self.assertEqual(self.searches.page(self.task, sid)["footprint_centers"],batch["centers"][:-1])
                with self.assertRaises(ConflictError):
                    search_footprints.page(self.searches, self.task, sid, 0, summary["key"])

    def test_center_limit_independent_of_outline_batches_and_result_pages(self):
        for indexed in (True, False):
            with self.subTest(indexed=indexed):
                items = [image(i) for i in range(1005)]
                for row in items[501:]:
                    row.update(footprint=None,center_latitude=7,center_longitude=30)
                items[501]["center_longitude"] = 361
                items[502]["center_latitude"] = False
                sid = self.register(items, indexed=indexed)
                page = self.searches.page(self.task, sid, q="不匹配")
                summary = page["footprint_summary"]
                self.assertEqual((summary["available"],summary["centers"],summary["center_total"]), (501,500,502))
                self.assertFalse(page.get("footprint_centers"))
                other = self.searches.page(self.task, sid, offset=50)
                self.assertEqual(summary,other["footprint_summary"])
                self.assertFalse(other.get("footprint_centers"))
                head, tail = (search_footprints.page(self.searches, self.task, sid, offset, summary["key"])
                              for offset in (0,500))
                self.assertEqual([point["scene"] for point in head["centers"]],
                                 [r["product_id"] for r in items[503:1003]])
                self.assertEqual((head["next_offset"],len(tail["items"]),tail["centers"],tail["next_offset"]),
                                 (500,1,[],None))

    def test_pages_follow_source_order_and_ignore_visible_table_filters(self):
        for indexed in (True, False):
            with self.subTest(indexed=indexed):
                items = [image(i) for i in range(504)]
                items[0]["footprint"] = items[500]["footprint"] = None
                if not indexed:  # 旧记录中重复勾选同侧相机的原始、定标两份产品。
                    first = items[1]
                    items.append(dict(first, id=first["id"][:-1] + "C", product_id=first["product_id"][:-1] + "C"))
                sid = self.register(items, indexed=indexed)
                filtered = self.searches.page(self.task, sid, q="不匹配")
                self.assertEqual((filtered["items"], filtered["footprints"]), ([], []))
                summary = filtered["footprint_summary"]
                self.assertEqual((summary["total"], summary["available"]), (504, 502))
                self.assertEqual(self.searches.page(self.task, sid, offset=50)["footprint_summary"], summary)
                key = summary["key"]
                start = search_footprints.page(self.searches, self.task, sid, 0, key)
                self.assertEqual((len(start["items"]), start["offset"], start["next_offset"]), (500, 0, 500))
                tail = search_footprints.page(self.searches, self.task, sid, start["next_offset"], key)
                self.assertEqual((tail["offset"], tail["next_offset"], tail["key"]), (500, None, key))
                self.assertEqual(start["items"] + tail["items"], [
                    {"selected": True, "metadata": {"footprint": row["footprint"]}}
                    for row in items[:504] if row["footprint"]])

    def test_small_selections_inline_and_stale_or_foreign_cursors_rejected(self):
        other = self.store.create_task({"name": "另一个任务"})["id"]
        for indexed in (True, False):
            with self.subTest(indexed=indexed):
                items = [image(i) for i in range(201)]
                sid = self.register(items, indexed=indexed)
                key = self.searches.page(self.task, sid)["footprint_summary"]["key"]
                with self.assertRaises(KeyError):
                    search_footprints.page(self.searches, other, sid, 0, key)
                with self.assertRaises(ConflictError):
                    search_footprints.page(self.searches, self.task, self.register(items, indexed=indexed), 0, key)
                for offset in (-1, True, "0"):
                    with self.assertRaises(ValidationError):
                        search_footprints.page(self.searches, self.task, sid, offset, key)
                self.searches.select(self.task, sid, dict(ids=[items[5]["id"]], selected=False))
                with self.assertRaises(ConflictError):
                    search_footprints.page(self.searches, self.task, sid, 0, key)
                self.assertEqual(len(self.searches.page(self.task, sid)["footprints"]), 200)

    @unittest.skipUnless(importlib.util.find_spec("shapely"), "极区足迹恢复需要 Shapely")
    def test_recover_polar_footprint_without_rescanning_legacy_rows(self):
        from shapely.geometry import Polygon

        items = [image(i) for i in range(203)]
        for row in items:
            row["footprint"] = None
        items[-1]["raw_metadata"]["pgg_search"] = Polygon(
            [(-176.93, -84.95), (-175.72, -84.96), (174.94, -87.96), (172.11, -87.93)]).wkb_hex
        sid = self.register(items, indexed=True)
        result = self.searches.page(self.task, sid)["footprint_summary"]
        self.assertEqual(result["available"], 1)
        with patch.object(search_footprints, "preview_outline", wraps=search_footprints.preview_outline) as preview:
            self.searches.page(self.task, sid, offset=50)
            self.searches.select(self.task, sid, dict(ids=[items[0]["id"]], selected=False))
            changed = self.searches.page(self.task, sid)["footprint_summary"]
            self.assertNotEqual(changed["key"], result["key"])
            self.assertEqual(preview.call_count, 0)
            page = search_footprints.page(self.searches, self.task, sid, 0, changed["key"])
            self.assertEqual(preview.call_count, 1)
            self.assertEqual(page["items"][0]["metadata"]["footprint"]["pole"], "south")
