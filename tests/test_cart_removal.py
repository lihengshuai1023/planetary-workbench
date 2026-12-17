"""下载清单逐文件移除。只使用临时数据库与离线产品页。"""

import json
import urllib.error
import urllib.request
from unittest.mock import patch

from planetary_workbench import download_manifest, online_search
from planetary_workbench.domain import ConflictError, ValidationError
from planetary_workbench.server import LocalServer
from test_transfers import Body, FIXTURES, RAW_NAME, TransferFixture


class CartRemovalTests(TransferFixture):
    def setUp(self):
        super().setUp()
        self.planner = self.service.downloads

    def remove(self, cart, ids):
        return self.planner.remove_files(
            self.tid, self.sid, {"file_ids": ids, "expected_revision": cart["revision"]}
        )

    def test_remove_only_checked_files_preserves_labels_history_and_local_data(self):
        self.plan((RAW_NAME, "M013049982SC.cub"), labels=True)
        self.output.parent.mkdir(parents=True, exist_ok=True)
        self.output.write_bytes(b"local")
        self.service.searches.select(self.tid, self.sid, {"ids": [self.search["items"][0]["id"]], "selected": True})
        with patch.object(download_manifest, "check_file", return_value={"bytes": 12}):
            before = self.planner.check(self.tid, self.sid)
        ids = [f["id"] for f in before["files"] if f["role"] != "label"]
        self.assertEqual(len(ids), 2)
        after = self.remove(before, ids)
        self.assertEqual(after["revision"], before["revision"] + 1)
        self.assertEqual([f["role"] for f in after["files"]], ["label", "label"])
        self.assertEqual(after["known_bytes"], 24)
        with self.service.searches.connection() as db:
            _, stored = self.planner._cart(db, self.tid, self.sid)
        self.assertEqual(set(stored["checks"]), {f["id"] for f in after["files"]})
        self.assertEqual(self.output.read_bytes(), b"local")
        self.assertEqual(self.planner.get(self.tid, self.sid, self.manifest["id"]), self.manifest)
        self.assertEqual(self.service.searches.page(self.tid, self.sid)["selected_count"], 1)

    def test_same_file_removed_from_every_source_group(self):
        rows = json.loads((FIXTURES / "ser_shadowcam.json").read_text())
        rows[0]["data"].append(dict(rows[0]["data"][0], identifier="M013049982SC"))
        rows[0]["total_count"] = 2
        with patch.object(online_search, "fetch", return_value=(rows, "fixture")):
            page = self.service.searches.search(self.tid, {"text": "M013049982", "use_region": False})
        self.sid = page["id"]
        self.search = page
        self.plan((RAW_NAME, "M013049982SC.cub"))
        page["items"].reverse()
        self.plan((RAW_NAME,))
        self.assertEqual(len(self.file["origins"]), 2)
        cart = self.remove(self.manifest, [self.file["id"]])
        self.assertEqual(len(cart["groups"]), 1)
        self.assertEqual([f["filename"] for f in cart["files"]], ["M013049982SC.cub"])
        empty = self.remove(cart, [cart["files"][0]["id"]])
        self.assertEqual((empty["groups"], empty["file_count"]), ({}, 0))

    def test_invalid_selection_stale_revision_or_other_task_cannot_remove_any_file(self):
        self.plan(labels=True)
        fid = self.file["id"]
        payload = {"file_ids": [fid], "expected_revision": self.manifest["revision"]}
        before = self.planner.cart(self.tid, self.sid)
        for ids in ([], fid, [fid, {}], [fid, "0" * 64], [fid, fid], [fid] * 1001):
            with self.subTest(ids=str(ids)[:80]), self.assertRaises(ValidationError):
                self.remove(before, ids)
        with self.assertRaises(ValidationError):
            self.planner.remove_files(self.tid, self.sid, payload | {"expected_revision": True})
        with self.assertRaises(ConflictError):
            self.planner.remove_files(self.tid, self.sid, payload | {"expected_revision": 0})
        other = self.service.store.create_task({"name": "other"})
        with self.assertRaises(KeyError):
            self.planner.remove_files(other["id"], self.sid, payload)
        self.assertEqual(self.planner.cart(self.tid, self.sid), before)

    def test_api_remove_edr_keeps_cdr(self):
        rows = json.loads((FIXTURES / "ser_lroc.json").read_text())
        with patch.object(online_search, "fetch", return_value=(rows, "fixture")):
            page = self.service.searches.search(
                self.tid, {"source": "lroc_nac", "text": "M117027072", "use_region": False}
            )
        sid = page["id"]
        item = next(v for v in page["items"] if v["product_id"].endswith(("RE", "RC")))
        body = Body(item["source_url"], (FIXTURES / "file_links_lroc.html").read_bytes())
        with patch.object(download_manifest, "request", return_value=body):
            catalog = self.planner.catalog(self.tid, sid, item["id"])
        ids = [f["id"] for f in catalog["files"] if f["role"] in {"raw", "calibrated"}]
        before = self.planner.select(self.tid, sid, {
            "catalog_id": catalog["id"], "file_ids": ids, "include_labels": False, "expected_revision": 0
        })
        edr = next(f["id"] for f in before["files"] if f["role"] == "raw")
        server = LocalServer(self.service)
        server.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        request = urllib.request.Request(
            f"{server.origin}/api/tasks/{self.tid}/searches/{sid}/remove-files",
            data=json.dumps({"file_ids": [edr], "expected_revision": before["revision"]}).encode(),
            headers={"Authorization": "Bearer " + server.token, "Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request) as response:
            after = json.load(response)
        self.assertEqual([f["filename"] for f in after["files"]], ["M117027072RC.IMG"])
        with self.assertRaises(urllib.error.HTTPError) as conflict:
            urllib.request.urlopen(request)
        self.assertEqual(conflict.exception.code, 409)
        conflict.exception.close()
