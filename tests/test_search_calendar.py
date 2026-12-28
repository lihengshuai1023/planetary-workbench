"""离线核对 SER、目录、PDS4 与本地影像在 UTC 日界线上的一致性。"""
from pathlib import Path
import json
import tempfile
import unittest
from unittest.mock import patch

from planetary_workbench import footprint_labels, image_directory, online_search
from planetary_workbench.catalog import Catalog
from planetary_workbench.domain import ValidationError
from planetary_workbench.labels import read_label
from planetary_workbench.store import TaskStore
from test_labels import ISIS, pds
from test_pds4 import observation
from test_polar_repair import image
from test_search_batches import Portal

DAY = "2024-02-29"
DATES = dict(start_date=DAY, end_date=DAY)
FILTER = dict(start=DAY, end=DAY)
GOOD = ["2024-02-28T19:00:00-05:00", "2024-02-29 00:07:43.027224+00",
        "2024-02-29T04:45:00.222", DAY, "2024-03-01T00:59:59.999999+0100"]
OUTSIDE = ["2024-02-29T00:59:59.999999+01:00", "2024-02-29T20:30:00-0330"]
UNKNOWN = [None, "2024-02-30", "2024-03-01T00:15:00+00:60", "2024-02-29X10:00:00Z",
           "0001-01-01T00:00:00+01:00", "9999-12-31T23:00:01-01:00"]


def records(times):
    return [dict(image(i+1, 2, -83), start_time=t) for i, t in enumerate(times)]


def reply(rows):
    return [dict(dataset="luna_shadowcam_pds", data=rows, total_count=len(rows))], "fixture"


class CalendarTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.store = TaskStore(self.root/"state")
        self.client = online_search.OnlineSearch(self.store)
        self.task = self.store.create_task(dict(name="UTC 日界"))["id"]
        self.enterContext(patch.object(online_search, "metadata_request", side_effect=AssertionError("禁止联网")))
        self.enterContext(patch.object(footprint_labels, "lookup", side_effect=AssertionError("禁止读取归档")))

    def search(self, **changes):
        return self.client.search(self.task, dict(use_region=False, **changes))

    def test_archive_locations_use_explicit_utc_leap_and_year_day(self):
        for stamp, day in [(GOOD[-1], "/2024/060/"), ("2025-01-01T00:15:00+0800", "/2024/366/")]:
            _, path = footprint_labels._source(dict(identifier="M013049982SE", start_time=stamp))
            self.assertIn(day, path)
        for stamp in UNKNOWN + [DAY, GOOD[2]]:
            with self.subTest(stamp=stamp), self.assertRaises(ValidationError):
                footprint_labels._source(dict(identifier="M013049982SE", start_time=stamp))

    def test_label_warnings_do_not_reinterpret_or_replace_archival_dates(self):
        cub, img, data = self.root/"isis.cub", self.root/"pds.img", self.root/"xml.img"
        data.write_bytes(b"mock")
        for stamp in GOOD + OUTSIDE + UNKNOWN[1:] + ["2024-060T20:00:00Z"]:
            cub.write_text(ISIS.replace("2026-01-01T00:00:00Z", stamp))
            img.write_text(pds().replace("2026-01-01T00:00:00Z", stamp))
            data.with_suffix(".xml").write_text(observation(data).replace("2023-01-03T00:00:00Z", stamp))
            for path in (cub, img, data):
                with self.subTest(stamp=stamp, name=path.name):
                    label = read_label(path)
                    self.assertEqual(label["fields"]["observed_at"], stamp)
                    warned = any("observed_at" in msg for msg in label["warnings"])
                    self.assertEqual(warned, stamp not in GOOD + OUTSIDE)

    def test_source_ignores_user_dates_keep_only_known_hits_for_retry(self):
        rows = records(GOOD + OUTSIDE + UNKNOWN)
        with patch.object(online_search, "fetch", return_value=reply(rows)):
            first = self.search(**DATES)
        self.assertTrue(first["truncated"])
        self.assertIn("UTC", first["batch_issue"])
        self.assertIsNone(first["total_reported"])
        self.assertEqual((first["received"], first["deduplicated"]), (len(GOOD), 0))
        self.assertCountEqual([r["observed_at"] for r in first["items"]], GOOD)
        picked = first["items"][0]["id"]
        self.client.select(self.task, first["id"], dict(ids=[picked], selected=True))
        with patch.object(online_search, "fetch", return_value=reply(records(GOOD))):
            repaired = self.client.complete(self.task, first["id"])
        self.assertFalse(repaired["truncated"])
        self.assertNotEqual(first["id"], repaired["id"])
        self.assertTrue(self.client.page(self.task, first["id"])["truncated"])
        self.assertEqual(self.client.selection(self.task, repaired["id"])["selected_ids"], [picked])

    def test_ignored_one_sided_dates_and_empty_response_are_different(self):
        for key, stamp in zip(DATES, OUTSIDE):
            with self.subTest(key=key), patch.object(online_search, "fetch", return_value=reply(records([stamp]))):
                bad = self.search(**{key: DAY})
                self.assertTrue(bad["truncated"])
                self.assertIsNone(bad["total_reported"])
                self.assertEqual(bad["total_loaded"], 0)
        with patch.object(online_search, "fetch", return_value=reply([])):
            empty = self.search(**DATES)
        self.assertFalse(empty["truncated"])
        self.assertEqual(empty["total_reported"], 0)

    def test_cross_midnight_time_batches_keep_both_microsecond_endpoints(self):
        portal = Portal(records([GOOD[0], GOOD[-1]] + OUTSIDE), limit=1)
        with patch.object(online_search, "fetch", side_effect=portal):
            hit = self.search(**DATES)
        self.assertGreater(len(portal.queries), 1)
        self.assertFalse(hit["truncated"])
        self.assertEqual(hit["total_reported"], 2)
        self.assertCountEqual([r["observed_at"] for r in hit["items"]], [GOOD[0], GOOD[-1]])

    def test_full_directory_offline_and_quick_search_use_the_same_day(self):
        rows = records(GOOD + OUTSIDE + UNKNOWN)
        with patch.object(online_search, "fetch", return_value=reply(rows)):
            inline = self.search(text="M")
            self.client.directory(self.task, dict(source="shadowcam", action="rebuild"))
        self.assertEqual(inline["matched"], len(rows))
        for mode in ("offline", "auto"):
            cached = self.search(directory_mode=mode, **DATES)
            self.assertEqual(cached["batch_count"], 0)
            self.assertCountEqual([r["observed_at"] for r in cached["items"]], GOOD)
        all_rows = self.search(directory_mode="offline", text="M")
        self.assertEqual(all_rows["matched"], len(rows))
        for key, date in (("start_date", image_directory.FIRST), ("end_date", image_directory.LAST)):
            known = self.search(directory_mode="offline", **{key: date})
            self.assertEqual(known["matched"], len(GOOD + OUTSIDE))
        for result in (inline, all_rows):
            selected = self.client.page(self.task, result["id"], conditions=FILTER)
            self.assertCountEqual([r["observed_at"] for r in selected["items"]], GOOD)

    def test_interrupted_directory_never_publishes_unreliable_dates(self):
        directory = image_directory.Directory(self.store, "shadowcam")
        with patch.object(online_search, "fetch", return_value=reply(records(GOOD + OUTSIDE))):
            with self.assertRaises(ValidationError):
                directory.sync(DAY, DAY, lambda **kw: None)
        self.assertEqual(directory.info()["ranges"], [])
        with patch.object(online_search, "fetch", return_value=reply(records(GOOD))):
            directory.sync(DAY, DAY, lambda **kw: None)
        self.assertEqual(self.search(**DATES, directory_mode="offline")["matched"], len(GOOD))

    def test_legacy_ready_checkpoint_with_wrong_dates_can_resume(self):
        directory = image_directory.Directory(self.store, "shadowcam")
        with patch.object(online_search, "fetch", return_value=reply(records(GOOD[:1]))):
            directory.sync(DAY, DAY, lambda **kw: None)
        # 模拟旧版漏查日期且在发布前退出，错误批次仍标记为 ready。
        with patch.object(online_search, "fetch", return_value=reply(records(OUTSIDE))), \
                patch.object(image_directory.search_batches, "within_dates", side_effect=lambda r, c: r), \
                patch.object(directory, "_publish", side_effect=InterruptedError), self.assertRaises(InterruptedError):
            directory.sync(DAY, DAY, lambda **kw: None)
        with self.assertRaisesRegex(ValidationError, "继续同步"):
            directory.update("resume", lambda **kw: None)
        self.assertEqual(directory.info()["count"], 1)
        self.assertEqual(directory.info()["pending"]["count"], 0)
        with patch.object(online_search, "fetch", return_value=reply(records(GOOD))):
            directory.update("resume", lambda **kw: None)
        self.assertIsNone(directory.info()["pending"])
        self.assertEqual(directory.info()["count"], len(GOOD))

    def test_local_sidecars_and_pds_dates_use_start_time_and_keep_original_values(self):
        catalog = Catalog(self.store)
        folder = self.root/"影像"
        folder.mkdir()
        for n, stamp in enumerate(GOOD + OUTSIDE + UNKNOWN):
            file = folder/f"raw-{n}.cub"
            file.write_bytes(b"mock")
            if stamp:
                Path(str(file)+".meta.json").write_text(json.dumps(dict(observed_at=stamp)))
        catalog.import_path(self.task, str(folder))
        xml = self.root/"PDS.xml"
        data = self.root/"PDS.img"
        data.write_bytes(b"mock")
        xml.write_text(observation(data).replace("2023-01-03T00:00:00Z", GOOD[-1])
                       .replace("2023-01-03T00:00:03Z", "2024-03-01T00:00:30Z"))
        catalog.import_path(self.task, str(xml))
        page = catalog.page(self.task, conditions=FILTER)
        self.assertCountEqual([r["metadata"]["observed_at"] for r in page["items"]], GOOD + [GOOD[-1]])
        counted = catalog.select_matching(self.task, dict(operation="count", filters=dict(conditions=FILTER)))
        self.assertEqual(counted["ids"], [r["id"] for r in page["items"]])
