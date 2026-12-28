from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from planetary_workbench import local_files
from planetary_workbench.domain import ConflictError, ValidationError
from planetary_workbench.server import Handler
from planetary_workbench.service import WorkbenchService
from test_transfers import Body, RAW, RAW_NAME, TransferFixture


class LocalFilesTests(TransferFixture):
    def setUp(self):
        super().setUp()
        self.plan()
        self.client = self.service.local_files
        self.mid = self.manifest["id"]
        self.fid = self.file["id"]
        self.first = self.root / "盘 A"
        self.second = self.root / "盘 B"
        self.first.mkdir()
        self.second.mkdir()
        self.path = self.first / RAW_NAME
        self.path.write_bytes(RAW)

    def add(self, path, recursive=False):
        return self.client.change(self.tid, {"path": str(path), "recursive": recursive})

    def scan(self):
        return self.client.scan(self.tid, self.sid, self.mid)

    def choose(self, report, value):
        return self.client.bind(
            self.tid,
            self.sid,
            {
                "manifest_id": self.mid,
                "scan_id": report.get("id"),
                "choices": {self.fid: value},
                "expected_revision": report["revision"],
            },
        )

    def test_registration_and_reopening_are_not_scans(self):
        with patch("os.scandir", side_effect=AssertionError("未点击匹配")):
            self.add(self.first)
            result = self.client.report(self.tid, self.sid, self.mid)
            self.assertEqual(result["status"], "not_checked")
            self.assertFalse(result["bindings"])
        with patch("planetary_workbench.local_files.check_path", side_effect=AssertionError("只读历史")):
            self.assertEqual(
                WorkbenchService(self.root / "state").local_files.report(self.tid, self.sid, self.mid),
                result,
            )
        self.assertEqual(self.service.catalog.list(self.tid), [])

    def test_optional_multi_drive_ambiguous_filename_explicit_relocation_no_copy(self):
        self.add(self.first)
        self.add(self.second, True)
        nested = self.second / "sub" / RAW_NAME.lower()
        nested.parent.mkdir()
        nested.write_bytes(RAW)
        with patch.object(Path, "read_bytes", side_effect=AssertionError("不读影像内容")):
            report = self.scan()
        choices = report["candidates"][self.fid]
        self.assertEqual(len(choices), 2)
        self.assertTrue(all(c["basis"] == "name" for c in choices))
        self.assertFalse(report["bindings"])
        bound = self.choose(report, next(v["id"] for v in choices if v["path"] == str(self.path)))
        self.assertEqual(bound["bindings"][self.fid]["path"], str(self.path))
        self.assertFalse(self.service.catalog.list(self.tid))
        self.path.rename(self.root / "previous.cub")
        imported = self.client.import_images(self.tid, self.sid, self.mid)
        self.assertEqual(imported["linked"], 0)
        self.assertTrue(imported["errors"])
        report = self.scan()
        bound = self.choose(report, report["candidates"][self.fid][0]["id"])
        self.assertEqual(bound["bindings"][self.fid]["path"], str(nested))
        self.assertEqual(self.client.import_images(self.tid, self.sid, self.mid)["linked"], 1)
        product = self.service.catalog.list(self.tid)[0]
        self.assertFalse(product["selected"])
        self.assertEqual(product["path"], str(nested))
        self.assertEqual(nested.read_bytes(), RAW)
        self.assertFalse(self.choose(bound, None)["bindings"])
        self.assertEqual(len(self.service.catalog.list(self.tid)), 1)
        self.assertEqual(self.service.downloads.get(self.tid, self.sid, self.mid), self.manifest)

    def test_directory_relocation_preserves_bound_files_and_invalidates_stale_scan(self):
        loc = self.add(self.first)[0]
        report = self.scan()
        bound = self.choose(report, report["candidates"][self.fid][0]["id"])
        self.client.change(self.tid, {"path": str(self.second), "id": loc["id"], "recursive": True})
        self.assertEqual(self.client.locations(self.tid)[0]["path"], str(self.second))
        self.assertEqual(self.client.report(self.tid, self.sid, self.mid)["bindings"], bound["bindings"])
        with self.assertRaises(ConflictError):
            self.choose(bound, report["candidates"][self.fid][0]["id"])
        self.client.change(self.tid, {"remove": loc["id"]})
        self.assertEqual(self.client.locations(self.tid), [])
        self.assertTrue(self.path.is_file())

    def test_modified_file_wrong_candidate_and_stale_revision_rejected(self):
        self.add(self.first)
        report = self.scan()
        cid = report["candidates"][self.fid][0]["id"]
        with self.assertRaises(ValidationError):
            self.choose(report, "arbitrary-file")
        self.path.write_bytes(b"changed")
        with self.assertRaises(ConflictError):
            self.choose(report, cid)
        updated = self.scan()
        self.choose(updated, updated["candidates"][self.fid][0]["id"])
        with self.assertRaises(ConflictError):
            self.choose(updated, None)

    def test_import_uses_displayed_revision_and_supports_older_clients(self):
        self.add(self.first)
        self.add(self.second)
        (self.second / RAW_NAME).write_bytes(RAW)
        report = self.scan()
        first, second = report["candidates"][self.fid]
        seen = self.choose(report, first["id"])
        changed = self.choose(seen, second["id"])

        handler = object.__new__(Handler)
        handler.server = SimpleNamespace(service=self.service)
        handler.command = "POST"
        handler.path = f"/api/tasks/{self.tid}/searches/{self.sid}/import-local"
        handler.send_payload = Mock()

        def request(**options):
            handler.read_json = lambda: {"manifest_id": self.mid, **options}
            handler.dispatch_api(handler.path)
            return handler.send_payload.call_args.args[1]

        with self.assertRaises(ConflictError):
            request(expected_revision=seen["revision"])
        with self.assertRaises(ValidationError):
            request(expected_revision=None)
        self.assertFalse(self.service.catalog.list(self.tid))
        self.assertEqual(request(expected_revision=changed["revision"])["linked"], 1)
        self.assertEqual(self.service.catalog.list(self.tid)[0]["path"], second["path"])
        self.assertEqual(request()["linked"], 0)

    def test_new_manifest_size_conflict_preserves_previous_binding_without_import(self):
        self.add(self.first)
        report = self.scan()
        saved = self.choose(report, report["candidates"][self.fid][0]["id"])
        with patch("planetary_workbench.download_manifest.check_file", return_value={"bytes": len(RAW)+10}):
            cart = self.service.downloads.check(self.tid, self.sid)
        newer = self.service.downloads.create(self.tid, self.sid, {
            "target_directory": "", "expected_revision": cart["revision"]})
        with self.assertRaisesRegex(ValidationError, "大小"):
            self.client.import_images(self.tid, self.sid, newer["id"])
        self.assertFalse(self.service.catalog.list(self.tid))
        for load in (self.client.report, self.client.scan):
            current = load(self.tid, self.sid, newer["id"])
            self.assertEqual(current["bindings"], saved["bindings"])
            self.assertEqual(current["binding_conflicts"], {self.fid: "size_mismatch"})
        self.assertEqual(self.client.report(self.tid, self.sid, self.mid), saved)
        self.assertEqual(self.client.import_images(self.tid, self.sid, self.mid)["linked"], 1)

    def test_size_conflicts_scope_limits_and_links(self):
        self.add(self.first)
        with self.assertRaises(ConflictError):
            self.add(self.first)
        for path in ("/", "relative/path", str(self.root / "x" / ".."), str(self.path)):
            with self.assertRaises(ValidationError):
                self.add(path)
        alias = self.root / "link"
        alias.symlink_to(self.first, target_is_directory=True)
        with self.assertRaises(ValidationError):
            self.add(alias)
        with patch.object(local_files, "MAX_ENTRIES", 0):
            self.assertEqual(self.scan()["status"], "partial")
        with patch.object(self.client, "_files", return_value=[self.file | {"bytes": len(RAW) + 10}]):
            report = self.scan()
            bad = report["candidates"][self.fid][0]
            self.assertEqual(bad["basis"], "size_mismatch")
            with self.assertRaises(ValidationError):
                self.choose(report, bad["id"])
        other = self.service.store.create_task({"name": "other"})["id"]
        self.assertEqual(self.client.locations(other), [])
        with self.assertRaises(KeyError):
            self.client.scan(other, self.sid, self.mid)

    def test_completed_download_can_be_matched_or_indexed_but_never_auto_selected(self):
        self.assertEqual(self.scan()["status"], "not_checked")
        job = self.run_transfer(lambda url, **k: Body(url))
        report = self.scan()
        self.assertEqual(report["candidates"][self.fid][0]["basis"], "download_record")
        self.assertFalse(self.service.catalog.list(self.tid))
        result = self.manager.import_images(self.tid, job["id"], self.service.catalog)
        self.assertEqual(result["linked"], 1)
        image = self.service.catalog.list(self.tid)[0]
        self.assertFalse(image["selected"])
        self.service.catalog.select_one(self.tid, image["id"], True)
        self.manager.import_images(self.tid, job["id"], self.service.catalog)
        self.assertTrue(self.service.catalog.list(self.tid)[0]["selected"])
        self.output.write_bytes(RAW + b"!")
        stats = self.manager.import_images(self.tid, job["id"], self.service.catalog)
        self.assertTrue(stats["errors"])
        self.assertEqual(self.service.catalog.list(self.tid)[0]["size"], len(RAW))
