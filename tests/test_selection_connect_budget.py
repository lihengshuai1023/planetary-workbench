"""In-memory checks linking scene costs, network roles, backups and final manifests."""
import json
import sqlite3
import unittest
from contextlib import nullcontext
from types import SimpleNamespace

from planetary_workbench import (archive_files, download_manifest as dm,
                                  selection_alternatives, selection_apply, selection_bridges, selection_budget,
                                  smart_selection)
from planetary_workbench.domain import ConflictError, ValidationError
from planetary_workbench.store import now


class CompanionCosts(unittest.TestCase):
    def setUp(self):
        self.db = db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE archive_sizes(task_id, search_id, scene, file_id, filename, role, observed, result,
                                       UNIQUE(task_id, search_id, file_id));
            CREATE TABLE download_carts(task_id, search_id, revision, document);
            CREATE TABLE file_catalogs(id, task_id, search_id, document);
            CREATE TABLE download_manifests(id, task_id, search_id, document);
        """)
        downloads = object.__new__(dm.DownloadPlanning)
        downloads.searches = SimpleNamespace(require=lambda *a: None, connection=lambda: nullcontext(db))
        self.service = SimpleNamespace(downloads=downloads)
        self.rows, self.files = {}, {}

    def register(self, scene, sizes, *, legacy=False):
        shadow = scene.endswith("S")
        dataset = "luna_shadowcam_pds" if shadow else "luna_lroc_pds_nac_edrcdr"
        key = dataset+":"+scene+"E"
        row = self.rows[scene] = dict(instrument="ShadowCam" if shadow else "LROC NAC",
            id=key, product_id=scene+"E", size_estimates={"raw": 1, "calibrated": 2})
        base = ("https://pds.shadowcam.im-ldi.com/observation/2023/003/"+scene+"/" if shadow else
                "https://pds.lroc.im-ldi.com/data/")
        urls = {base+suffix.replace("@", scene): size for suffix, size in sizes.items()}
        files = self.files[scene] = dm.parse_files("".join(f'<a href="{u}">file</a>' for u in urls), base, row)
        self.assertEqual(len(files), len(urls))
        for f in files:
            f["origins"] = [dict(product_id=key)]
            check = dict(checked_at=now(), remote_status="reachable_not_verified",
                         bytes=urls[f["url"]], etag='"v1"', resolved_url=f["url"])
            source = f.copy()
            if legacy:
                source.pop("label_id")
            self.service.downloads._save_sizes(self.db, "t", "q", [(key, source, check)])
            self.assertNotIn("_companion_id", check)

    def estimate(self, scene, variant="raw", state="download"):
        hit = dict(available=state == "ready", state=state, reason="测试")
        prices = smart_selection._estimated_sizes(
            self.service, "t", "q", {scene: self.rows[scene]}, {scene: hit}, variant)
        return prices[scene], hit

    def test_cross_batch_anchor_bridge_and_shared_backup_agree_with_gate(self):
        a, b, c, x, y = self.scenes = [f"M{i:09}R" for i in range(1, 6)]
        for scene in self.scenes:
            self.register(scene, {"@E.IMG": 100, "@E.LBL": 7})
        hits = {s: dict(available=False, state="download") for s in self.scenes}
        sizes = smart_selection._estimated_sizes(self.service, "t", "q", self.rows, hits, "raw")
        self.assertEqual(set(sizes.values()), {107})
        report = dict(possibilities=[dict(scene=x, components=2, links=[a, c], required_m=30)],
                      measured_pairs=[(a, b, 5)])
        for amount, expected in [(400, []), (427, []), (428, [x])]:
            network = selection_bridges.connect(report, {a, b}, {c}, set(), sizes, amount)
            self.assertEqual(network["recommended"], expected)
            self.assertEqual(network["connection"]["bytes"], 428 if expected else 321)

        def item(s, role):
            return dict(scene=s, size=sizes[s], local=hits[s], roles=[role])

        primary = dict(items=[item(a, "立体"), item(b, "立体"), item(c, "锚定"), item(x, "桥接")],
            groups=[dict(key="AB", scenes=[a, b])], reserve_items={y: item(y, "备用")},
            alternatives=[dict(key="AB", alternatives=[dict(key="CY", scenes=[c, y], shared=[],
                               replace_percent=100., remaining_loss=0.)])])
        requests = [dict(primary="AB", pair="CY", below=60)]
        for limit in [500, 534]:
            with self.assertRaisesRegex(ValidationError, "预算"):
                selection_alternatives.with_backups(primary, requests, limit)
        chosen = selection_alternatives.with_backups(primary, requests, 535)
        self.assertEqual((chosen["count"], chosen["bytes"]), (5, 535))
        for mid, scenes in [("m0", [a, b, c]), ("m1", [x, y])]:
            manifest = dict(target="Moon", schema_version=1, purpose="lunar_download_manifest",
                            files=[f for s in scenes for f in self.files[s]])
            self.db.execute("INSERT INTO download_manifests VALUES(?,?,?,?)", (mid, "t", "q", json.dumps(manifest)))
        plan = dict(options={"budget": 535}, items=chosen["items"], manifest_ids=["m0", "m1"],
                    snapshot=chosen, pending=self.scenes)
        cost = selection_budget.Budget(self.db, "t", "q", plan, "m0")
        self.assertEqual(cost.summary["known_bytes"], cost.summary["estimated_bytes"])
        self.assertEqual((cost.summary["file_count"], cost.summary["label_bytes"]), (10, 35))
        self.assertFalse(cost.summary["requires_confirmation"])
        # Losing a previously checked label on another part must still block the whole plan.
        self.db.execute("DELETE FROM archive_sizes WHERE filename=?", (y+"E.LBL",))
        changed = selection_budget.Budget(self.db, "t", "q", plan, "m0")
        self.assertEqual(changed.summary["unknown_labels"], 1)
        with self.assertRaises(ConflictError):
            changed.confirm([self.files[a][0]["id"]], None)

    def test_edr_cdr_choose_exact_paired_url_not_other_products_or_orphans(self):
        s = "M1234567890L"
        self.register(s, {"@E.IMG": 100, "@E.LBL": 50, "@E.Xml": 6, "@C.IMG": 200, "@C.lbl": 7,
                          "other/@E.Xml": 500, "other/@C.xml": 600, "@C_pyr.xml": 400})
        self.assertEqual(self.estimate(s)[0], 106)
        self.assertEqual(self.estimate(s, "calibrated")[0], 207)
        self.assertEqual(self.estimate(s, state="ready")[0], 0)
        # Default lookup stays image-only and no private binding enters a cart or frozen manifest.
        key = self.rows[s]["id"]
        ordinary = self.service.downloads.cached_sizes("t", "q", [key])[key]
        self.assertEqual([v["bytes"] for v in ordinary], [100, 200])
        self.assertTrue(all(set(v) == {"id", "filename", "role", "bytes"} for v in ordinary))
        checks = self.service.downloads._checks(self.db, "t", "q", {v["id"] for v in ordinary})
        self.assertFalse(any("_companion_id" in v for v in checks.values()))
        self.db.execute("DELETE FROM archive_sizes WHERE file_id=?", (self.files[s][0]["label_id"],))
        cost, hit = self.estimate(s)
        self.assertEqual(cost, 100)
        self.assertIsNone(hit["label_bytes"])  # Not replaced with the LBL or another directory's XML.

    def test_shadowcam_label_only_main_unknown_and_legacy_sizes(self):
        s = "M013049982S"
        self.register(s, {"@E.cub": 100, "@E.xml": 6, "@C.cub": None, "@C.xml": 9, "@C_browse.xml": 300})
        self.assertEqual(self.estimate(s)[0], 106)
        self.assertEqual(self.estimate(s, "calibrated")[0], 11)  # 2 from SER + 9 measured
        self.assertEqual(self.estimate(s, state="label")[0], 9)
        self.rows[s]["size_estimates"].clear()
        self.assertIsNone(self.estimate(s, "calibrated")[0])
        self.db.execute("DELETE FROM archive_sizes WHERE filename=?", (s+"C.xml",))
        self.assertEqual(self.estimate(s, state="label")[0], archive_files.MAX_LABEL)
        legacy = "M000000001R"
        self.register(legacy, {"@E.IMG": 100, "@E.LBL": 9, "other/@E.xml": 300}, legacy=True)
        self.assertEqual(self.estimate(legacy)[0], 109)
        absent = "M000000002L"
        self.register(absent, {"@E.IMG": 50, "other/@E.xml": 300})
        amount, hit = self.estimate(absent)
        self.assertEqual(amount, 50)
        self.assertNotIn("label_bytes", hit)

    def test_active_catalog_takes_precedence_over_previous_directory_and_label(self):
        s = "M000000003R"
        self.register(s, {"old/@E.IMG": 100, "old/@E.xml": 8})
        self.register(s, {"new/@E.IMG": 200, "new/@E.LBL": 7, "new/@E.XML": 10})
        key = self.rows[s]["id"]
        image, label, _ = self.files[s]
        # The ordinary cart pinned an earlier version of the new page, before it listed the XML.
        image["label_id"] = label["id"]
        catalog = dict(id="c", product_id=key, files=[image, label])
        cart = dict(groups={key: dict(catalog_id="c", file_ids=[image["id"]])}, checks={})
        self.db.execute("INSERT INTO file_catalogs VALUES ('c','t','q',?)", (json.dumps(catalog),))
        self.db.execute("INSERT INTO download_carts VALUES ('t','q',1,?)", (json.dumps(cart),))
        amount, hit = self.estimate(s)
        self.assertEqual(amount, 207)
        self.service.searches = self.service.downloads.searches
        _, products = selection_apply._products(self.service, "t", "q", self.rows, {s: hit}, "raw")
        self.assertEqual(products[s][1], {image["id"], label["id"]})
        self.db.execute("DELETE FROM archive_sizes WHERE file_id=?", (image["id"],))
        self.assertEqual(self.estimate(s)[0], 8)  # SER estimate 1 + current LBL 7, not the old image.
        cart["checks"][image["id"]] = dict(checked_at=now(), remote_status="reachable_not_verified", bytes=225)
        self.db.execute("UPDATE download_carts SET document=?", (json.dumps(cart),))
        self.assertEqual(self.estimate(s)[0], 232)

    def test_label_only_old_cache_without_a_cube_head(self):
        s = "M013049982S"
        self.register(s, {"@C.xml": 19, "@E.xml": 5, "@C_browse.xml": 300}, legacy=True)
        self.assertEqual(self.estimate(s, state="label")[0], 19)
