"""合成同名同体积归档，验证本地匹配、改绑和目录登记之间的边界。"""

import json
from unittest.mock import patch

from planetary_workbench import catalog, download_manifest, local_files
from planetary_workbench.domain import ConflictError, ValidationError
from test_transfers import Body, FIXTURES, RAW, RAW_NAME, TransferFixture


def save_manifest(planner, tid, sid, product, *, distinct=False):
    page = (FIXTURES / "file_links_shadowcam.html").read_text()
    line = next(x for x in page.splitlines() if RAW_NAME in x)
    page += line  # 同一 URL 的重复锚点仍是一份文件。
    if distinct:
        page += line.replace("/2023/003/", "/2023/004/")
    with patch.object(download_manifest, "request", side_effect=lambda url, **kw: Body(url, page.encode())), \
            patch.object(download_manifest, "check_file", return_value=dict(bytes=len(RAW))):
        result = planner.catalog(tid, sid, product)
        raw = [f["id"] for f in result["files"] if f["filename"] == RAW_NAME]
        planner.select(tid, sid, dict(catalog_id=result["id"], file_ids=raw, include_labels=False,
            expected_revision=planner.cart(tid, sid)["revision"]))
        checked = planner.check(tid, sid)
        return planner.create(tid, sid, dict(target_directory="", expected_revision=checked["revision"]))


def assign(client, tid, sid, mid, report, paths):
    choices = {key: None if path is None else next(
        i["id"] for i in report["candidates"][key] if i["path"] == str(path)) for key,path in paths.items()}
    return client.bind(tid, sid, dict(manifest_id=mid, scan_id=report["id"],
                       expected_revision=report["revision"], choices=choices))


class IntegrityTests(TransferFixture):
    def setUp(self):
        super().setUp()
        self.client = self.service.local_files
        self.catalog = self.service.catalog
        self.product = self.search["items"][0]["id"]
        manifest = self.make()
        self.assertEqual(manifest["file_count"], 1)
        self.mid, self.fid = manifest["id"], manifest["files"][0]["id"]
        self.parent = self.root / "备份"
        self.a, self.b = [self.parent / drive / RAW_NAME for drive in ("盘 A", "盘 B")]
        for path in (self.a, self.b):
            path.parent.mkdir(parents=True)
        self.a.write_bytes(RAW)
        self.client.change(self.tid, dict(path=str(self.parent), recursive=True))

    def make(self, distinct=False):
        return save_manifest(self.service.downloads, self.tid, self.sid, self.product, distinct=distinct)

    def scan(self):
        return self.client.scan(self.tid, self.sid, self.mid)

    def bind(self, report, paths):
        return assign(self.client, self.tid, self.sid, self.mid, report, paths)

    def register(self, report):
        return self.client.import_images(self.tid, self.sid, self.mid, expected_revision=report["revision"])

    def test_recursive_parent_covers_a_nonrecursive_child_without_spending_twice(self):
        (self.b.parent / "说明.txt").write_text("非候选")
        before = self.scan()
        self.client.change(self.tid, dict(path=str(self.a.parent), recursive=False))
        with patch.object(local_files, "MAX_ENTRIES", before["inspected"]):
            repeat = self.scan()
        self.assertEqual(repeat["status"], "checked")
        self.assertEqual(repeat["inspected"], before["inspected"])
        self.assertEqual(len(repeat["candidates"][self.fid]), 1)

    def test_unreadable_folder_names_do_not_prevent_review_of_valid_matches(self):
        (self.parent / "异常目录\udcff").mkdir()
        result = self.scan()
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["matched_files"], 1)
        self.assertTrue(result["errors"])
        json.dumps(result, ensure_ascii=False).encode()
        json.dumps(self.client.report(self.tid, self.sid, self.mid), ensure_ascii=False).encode()

    def test_slow_scan_must_not_overwrite_more_recent_candidates_in_another_window(self):
        recent = None
        original = local_files.check_path
        def inspect(path):
            nonlocal recent
            signature = original(path)
            if path == self.a:
                self.a.rename(self.b)
                with patch.object(local_files, "check_path", original):
                    recent = self.scan()
            return signature
        with patch.object(local_files, "check_path", side_effect=inspect), self.assertRaises(ConflictError):
            self.scan()
        self.assertEqual(self.client.report(self.tid, self.sid, self.mid), recent)
        self.assertEqual(self.register(self.bind(recent, {self.fid:self.b}))["linked"], 1)

    def test_stale_location_change_or_removal_does_not_overwrite_another_window(self):
        seen, = self.client.locations(self.tid)
        key = seen["id"]
        updated = self.client.change(self.tid, dict(id=key, path=str(self.a.parent), recursive=False,
                                                   expected_updated_at=seen["updated_at"]))
        report = self.scan()
        for payload in (dict(remove=key), dict(id=key, path=str(self.b.parent), recursive=True)):
            with self.assertRaises(ConflictError):
                self.client.change(self.tid, payload | dict(expected_updated_at=seen["updated_at"]))
        self.assertEqual(self.client.locations(self.tid), updated)
        self.assertEqual(self.client.report(self.tid, self.sid, self.mid), report)
        self.assertEqual(self.client.change(self.tid, dict(remove=key, expected_updated_at=updated[0]["updated_at"])), [])

    def test_rebinding_during_indexing_rolls_back_the_previously_confirmed_path(self):
        self.b.write_bytes(RAW)
        bound = self.bind(self.scan(), {self.fid:self.a})
        original = catalog.metadata_signature
        def move_link(*args, **kwargs):
            nonlocal bound
            bound = self.bind(bound, {self.fid:self.b})
            return original(*args, **kwargs)
        with patch.object(catalog, "metadata_signature", side_effect=move_link), self.assertRaises(ConflictError):
            self.register(bound)
        self.assertEqual(self.catalog.list(self.tid), [])
        self.assertEqual(self.register(bound)["linked"], 1)
        self.assertEqual(self.catalog.list(self.tid)[0]["path"], str(self.b))

    def test_file_replacement_during_registration_does_not_install_stale_signature(self):
        bound = self.bind(self.scan(), {self.fid:self.a})
        original = catalog.metadata_signature
        def replace(*args, **kwargs):
            self.b.write_bytes(RAW)
            self.b.replace(self.a)
            return original(*args, **kwargs)
        with patch.object(catalog, "metadata_signature", side_effect=replace), self.assertRaises(ConflictError):
            self.register(bound)
        self.assertEqual(self.catalog.list(self.tid), [])

    def test_moved_reference_is_unusable_until_explicit_rebinding(self):
        initial = self.bind(self.scan(), {self.fid:self.a})
        self.assertEqual(self.register(initial)["linked"], 1)
        original = self.catalog.list(self.tid)[0]
        self.catalog.select_one(self.tid, original["id"], True)
        self.a.rename(self.b)
        moved = self.scan()
        self.assertEqual(moved["binding_conflicts"], {self.fid:"unavailable"})
        self.assertEqual(moved["bindings"], initial["bindings"])
        with patch.object(local_files, "check_path", side_effect=AssertionError("重开不可扫描")):
            self.assertEqual(self.client.report(self.tid, self.sid, self.mid), moved)
        revised = self.bind(moved, {self.fid:self.b})
        self.assertFalse(revised["binding_conflicts"])
        self.assertEqual(self.register(revised)["linked"], 1)
        self.assertEqual(self.register(revised)["linked"], 0)
        self.assertEqual({p["path"]:p["selected"] for p in self.catalog.list(self.tid)},
                         {str(self.a):True, str(self.b):False})

    def test_same_path_cannot_cover_two_distinct_files_even_with_matching_size(self):
        self.b.write_bytes(RAW)
        self.mid = self.make(distinct=True)["id"]
        scan = self.scan()
        self.assertEqual(len(scan["candidates"]), 2)
        other, = set(scan["candidates"])-{self.fid}
        with self.assertRaisesRegex(ValidationError, "同一"):
            self.bind(scan, {self.fid:self.a, other:self.a})
        first = self.bind(scan, {self.fid:self.a})
        with self.assertRaisesRegex(ValidationError, "同一"):
            self.bind(first, {other:self.a})
        moved = self.bind(first, {self.fid:self.b, other:self.a})
        self.assertEqual(self.register(moved)["linked"], 2)
        self.assertEqual(len(self.catalog.list(self.tid)), 2)

    def test_same_actual_file_and_legacy_collision_remain_correctable(self):
        self.b.hardlink_to(self.a)
        small = self.mid
        self.mid = self.make(distinct=True)["id"]
        scan = self.scan()
        other, = set(scan["candidates"])-{self.fid}
        with self.assertRaisesRegex(ValidationError, "同一"):
            self.bind(scan, {self.fid:self.a, other:self.b})
        first = self.bind(scan, {self.fid:self.a})
        # 旧版本可把同一路径确认给两条不同的来源。
        with self.client.connection() as db:
            db.execute("INSERT INTO archive_bindings VALUES(?,?,?)",
                       (self.tid, other, json.dumps(first["bindings"][self.fid])))
        legacy = self.client.report(self.tid, self.sid, self.mid)
        self.assertEqual(legacy["binding_conflicts"], {self.fid:"duplicate", other:"duplicate"})
        with self.assertRaisesRegex(ValidationError, "同一"):
            self.register(legacy)
        self.assertFalse(self.client.report(self.tid, self.sid, small)["binding_conflicts"])
        fixed = self.bind(legacy, {other:None})
        self.assertFalse(fixed["binding_conflicts"])
        self.assertEqual(self.register(fixed)["linked"], 1)
