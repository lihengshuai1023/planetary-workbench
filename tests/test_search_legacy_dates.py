"""旧按景索引的时间可能是宽松解析所得。日期查询不应改写检索档案。"""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import tempfile
import unittest
from unittest.mock import patch

from planetary_workbench import online_search, search_index
from planetary_workbench.store import TaskStore

DAY = "2024-02-29"
FILTER = dict(conditions=dict(start=DAY, end=DAY))
TIMES = ["2024-03-01T00:05:00+00:60", "2024-02-29X09:15:00Z",
         "2024-03-01T00:05:00+01:00", "2024-02-29T00:05:00+08:00", None]
TIMES += [f"2024-02-29T12:00:{i:02}Z" for i in range(52)]


def legacy_time(row):
    try:
        value = datetime.fromisoformat(row["observed_at"])
        return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return None


def seed(client, task, *, legacy=True, times=TIMES, extra=()):
    rows = [dict(identifier=f"M{i:09d}RE", start_time=t) for i, t in enumerate(times, 1)]
    rows = list(extra) + rows
    nac = ([dict(dataset="luna_lroc_pds_nac_edrcdr", data=rows, total_count=len(rows))], "fixture")
    empty = ([dict(dataset="luna_shadowcam_pds", data=[], total_count=0)], "fixture")
    parser = legacy_time if legacy else online_search._observed_time
    with patch.object(online_search, "fetch", side_effect=[empty, nac]), \
            patch.object(online_search, "_observed_time", parser):
        page = client.search(task, dict(source="combined", text="M", use_region=False))
    sid = page["id"]
    if legacy:
        with client.connection() as db:
            data, = db.execute("SELECT document FROM searches WHERE id=?", (sid,)).fetchone()
            doc = json.loads(data)
            doc.pop("observed_index", None)
            db.execute("UPDATE searches SET document=? WHERE id=?", (json.dumps(doc), sid))
    return sid


def frozen(client, sid):
    with client.connection() as db:
        doc = db.execute("SELECT document FROM searches WHERE id=?", (sid,)).fetchone()[0]
        rows = list(map(tuple, db.execute("SELECT * FROM search_scenes WHERE search_id=? ORDER BY position", (sid,))))
        return doc, rows


class LegacyTimesTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = TaskStore(folder.name)
        self.task = self.store.create_task(dict(name="旧索引"))["id"]
        self.client = online_search.OnlineSearch(self.store)
        self.enterContext(patch.object(online_search, "metadata_request", side_effect=AssertionError("禁止联网")))
        self.sid = seed(self.client, self.task)
        self.snapshot = frozen(self.client, self.sid)

    def page(self, **kw):
        return self.client.page(self.task, self.sid, **kw)

    def test_unknowns_should_sort_last_in_both_directions_even_across_pages(self):
        for order in ("observed_desc", "newest", "observed_asc"):
            with self.subTest(order=order):
                rows = [scene for start in (0, 50)
                        for scene in self.page(offset=start, order=order)["items"]]
                known = [TIMES[3], *TIMES[5:], TIMES[2]]
                ordered = known if order == "observed_asc" else list(reversed(known))
                self.assertEqual([x["observed_at"] for x in rows], ordered + [TIMES[i] for i in (0,1,4)])
        self.assertEqual(frozen(self.client, self.sid), self.snapshot)

    def test_direct_bulk_choice_and_preview_share_the_filtered_day(self):
        first, second = [self.page(offset=offset, **FILTER) for offset in (0, 50)]
        self.assertEqual([first["matched"], len(second["items"])], [53, 3])
        expected = {x["id"] for x in first["items"] + second["items"]}
        self.assertEqual([x["observed_at"] for x in first["items"] + second["items"]], [TIMES[2], *TIMES[5:]])
        preview = self.client.select_matching(self.task, self.sid, dict(operation="count", filters=FILTER, include_keys=True))
        self.assertEqual(preview["matched"], 53)
        # 重启后，第一次按日期操作就批量写入，外层已持有 SQLite 写锁。
        self.client = online_search.OnlineSearch(self.store)
        result = self.client.select_matching(self.task, self.sid, dict(operation="add", filters=FILTER,
            expected_matched_key=preview["matched_key"], expected_selection_key=preview["selection_key"]))
        self.assertEqual(result["selected_count"], 53)
        self.assertEqual(set(self.client.selection(self.task, self.sid)["selected_ids"]), expected)
        self.assertEqual(self.page(conditions=dict(end="2024-02-28"))["matched"], 1)
        self.assertEqual(self.page(conditions=dict(start=DAY))["matched"], 53)
        self.assertEqual(frozen(self.client, self.sid), self.snapshot)

    def test_grouped_dates_follow_the_primary_product_even_when_cdr_is_first(self):
        extra = [dict(identifier="M000000001RC", start_time=TIMES[2]),
                 dict(identifier="M000000002RC", start_time=TIMES[0])]
        self.sid = seed(self.client, self.task, times=[TIMES[0], TIMES[2]], extra=extra)
        self.assertEqual([x["product_id"] for x in self.page(**FILTER)["items"]], ["M000000002RE"])

    def test_date_check_is_lazy_and_reused_across_pages_only_for_its_own_snapshot(self):
        current = seed(self.client, self.task, legacy=False)
        other_task = self.store.create_task(dict(name="同名产品，不同日期"))["id"]
        other = seed(self.client, other_task, times=[TIMES[2], TIMES[1], TIMES[0]])
        with patch.object(search_index, "_legacy_observed", wraps=search_index._legacy_observed) as check:
            self.assertEqual(self.page(offset=50, order="product_desc")["matched"], 57)
            self.assertEqual(self.client.page(self.task, current, order="newest", **FILTER)["matched"], 53)
            check.assert_not_called()

            def browse(i):
                if i % 3 == 0:
                    return self.client.select_matching(self.task, self.sid, dict(operation="count", filters=FILTER))["matched"]
                return self.page(order="newest", offset=(i % 2) * 50, **FILTER)["matched"]
            with ThreadPoolExecutor(max_workers=3) as workers:
                self.assertEqual(list(workers.map(browse, range(12))), [53] * 12)
            self.assertEqual(check.call_count, 1)
            self.assertEqual([x["product_id"] for x in self.client.page(other_task, other, **FILTER)["items"]],
                             ["M000000001RE"])
            self.assertEqual(self.page(**FILTER)["matched"], 53)
            self.assertEqual(check.call_count, 2)
            self.client.review_region(self.task, self.sid)
            self.assertEqual(self.page(**FILTER)["matched"], 53)
            self.assertEqual(check.call_count, 2)

