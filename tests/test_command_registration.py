"""只用独立临时库和小文件检查命令发布、关联及移除，不调用科研工具。"""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from planetary_workbench import command_registration as registration
from planetary_workbench.archive_files import attrs
from planetary_workbench.auditstate import atomic_json, fingerprint
from planetary_workbench.command_jobs import Worker
from planetary_workbench.production import digest, document, locked
from planetary_workbench.service import WorkbenchService


class PublishedImages(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.service = WorkbenchService(Path(temp.name) / "临时库")
        self.tid = self.service.store.create_task({"name": "当前任务"})["id"]
        self.other = self.service.store.create_task({"name": "另一任务"})["id"]
        self.catalog = self.service.catalog
        self.run = self.service.commands._folder(self.tid, True) / ("f" * 32)
        (self.run / "results").mkdir(parents=True)
        self.path = self.run / "results" / "out.cub"
        self.path.write_bytes(b"IsisCube 123")
        self.output = dict(path=str(self.path), name=self.path.name, sha256=digest(self.path),
                           importable=True, size=self.path.stat().st_size, attrs=attrs(self.path.stat()))
        self.plan = dict(name="crop", engine="ISIS", task_id=self.tid, params={"TO": "out.cub"},
                         outputs=["out.cub"], sources=[dict(id="original", metadata="none", local="input-001.cub")])
        self.token = fingerprint(self.plan)
        atomic_json(self.run / "plan.json", self.plan)
        atomic_json(self.run / "state.json", dict(id=self.run.name, task_id=self.tid, name="crop",
                    engine="ISIS", created_at="2026-12-29", status="running", outputs=[]))

    def publish(self, outputs=None):
        worker = Worker(self.run, self.token)
        worker.plan = self.plan
        with locked(self.run / "worker.lock"):
            worker.complete(outputs or [self.output], "发布成功")
        return self.history()

    def history(self):
        row, = self.service.commands.history(self.tid, issues=[])
        self.assertEqual(row["status"], "succeeded")
        self.assertFalse(row.get("auto_register", {}).get("active"))
        return row

    def test_remove_refresh_reopen_and_manual_restore(self):
        row = self.publish()
        product = row["outputs"][0]["product_id"]
        self.assertEqual(self.catalog.references(self.other), [])
        self.catalog.select_one(self.tid, product, True)
        again = registration.published(self.run, self.plan, self.token, [self.output])
        self.assertEqual((again["added"], again["failed"]), (0, 0))
        self.assertTrue(self.catalog.detail(self.tid, product)["selected"])
        self.catalog.unlink(self.tid, [product])
        for _ in range(2):
            self.service = WorkbenchService(self.service.store.data_dir)
            output = self.history()["outputs"][0]
            self.assertFalse(output["registered"])
            self.assertTrue(output["removed"])
            self.assertTrue(output["final_image"])
            self.assertNotIn("product_id", output)
        self.assertEqual(self.catalog.references(self.tid), [])
        self.service.commands.register(self.tid, self.run.name, {"name": self.path.name})
        self.assertTrue(self.history()["outputs"][0]["registered"])
        self.assertFalse(self.catalog.detail(self.tid, product)["selected"])

    def test_removal_during_verification_is_not_undone(self):
        self.catalog.import_path(self.tid, str(self.path))
        product = self.catalog.references(self.tid)[0]["id"]

        def remove_after_read(path):
            checksum = digest(path)
            self.catalog.unlink(self.tid, [product])
            return checksum

        with patch.object(registration, "digest", remove_after_read):
            row = self.publish()
        self.assertEqual(row["auto_register"]["failed"], 1)
        self.assertIn("已从本地输入移除", row["auto_register"]["message"])
        self.assertEqual(self.catalog.references(self.tid), [])
        self.assertEqual(self.path.read_bytes(), b"IsisCube 123")

    def test_change_after_hash_blocks_import_and_stale_link(self):
        def change(path):
            checksum = digest(path)
            path.write_bytes(b"IsisCube 987")
            return checksum

        with patch.object(registration, "digest", change):
            row = self.publish()
        self.assertEqual(row["auto_register"]["failed"], 1)
        self.assertFalse(row["outputs"][0]["registered"])
        self.assertTrue(row["outputs"][0]["issue"])
        self.assertEqual(self.catalog.references(self.tid), [])

    def test_wrong_checksum_and_foreign_paths_are_not_added(self):
        self.output["sha256"] = "0" * 64
        foreign = self.run.parent / "other.cub"
        foreign.write_bytes(self.path.read_bytes())
        bad = dict(self.output, path=str(foreign), sha256=digest(foreign), attrs=attrs(foreign.stat()))
        state = document(self.run / "state.json")
        atomic_json(self.run / "state.json", dict(state, status="succeeded", outputs=[self.output]))
        result = registration.published(self.run, self.plan, self.token, [bad, self.output])
        self.assertEqual((result["failed"], result["added"]), (2, 0))
        self.assertEqual(self.catalog.references(self.tid), [])

    def test_after_publication_changed_plan_is_rejected_before_commit(self):
        def replace_plan(path):
            checksum = digest(path)
            atomic_json(self.run / "plan.json", dict(self.plan, name="other"))
            return checksum

        with patch.object(registration, "digest", replace_plan):
            row = self.publish()
        self.assertEqual(row["auto_register"]["failed"], 1)
        self.assertIn("运行记录已变化", row["auto_register"]["message"])
        self.assertEqual(self.catalog.references(self.tid), [])

    def test_registration_error_cannot_reclassify_success_or_repeat_on_history(self):
        with patch.object(registration, "published", side_effect=OSError("busy")) as add:
            row = self.publish()
            self.assertEqual(row["message"], "发布成功")
            self.assertEqual(row["auto_register"]["failed"], 1)
            self.assertFalse(self.history()["outputs"][0]["registered"])
            add.assert_called_once()
        self.assertEqual(self.catalog.references(self.tid), [])

    def test_independent_dem_and_ortho_validation_does_not_add_auxiliary_image(self):
        from test_custom_jobs import tiny_tiff, tiled_bigtiff
        names = ["terrain-DEM.tif", "terrain-DRG.tif", "terrain-IntersectionErr.tif"]
        files = []
        for name, data in zip(names, [tiled_bigtiff(), tiny_tiff()[:-1], tiny_tiff()]):
            image = self.path.with_name(name)
            image.write_bytes(data)
            files.append(dict(path=str(image), name=name, sha256=digest(image), importable=True,
                              attrs=attrs(image.stat()), size=len(data)))
        self.plan.update(engine="ASP", name="point2dem", outputs=names,
                         params=dict(OUTPUT="terrain", TEXTURES=["tex"], CLOUDS=["pc"], ERRORIMAGE="true"),
                         sources=[dict(id=i, local=i+".tif", metadata="none") for i in ("pc", "tex")])
        self.token = fingerprint(self.plan)
        atomic_json(self.run / "plan.json", self.plan)
        state = document(self.run / "state.json")
        atomic_json(self.run / "state.json", dict(state, engine="ASP", name="point2dem"))
        row = self.publish(files)
        self.assertEqual([item["registered"] for item in row["outputs"]], [True, False, False])
        self.assertEqual((row["auto_register"]["added"], row["auto_register"]["failed"]), (1, 1))
        self.assertIn(names[1], row["auto_register"]["message"])
        ref, = self.catalog.references(self.tid)
        self.assertEqual(ref["path"], files[0]["path"])

    def test_incomplete_receipt_and_legacy_history_are_read_only(self):
        state = document(self.run / "state.json")
        state.update(status="succeeded", outputs=[self.output])
        for meta in ({}, dict(auto_register={"active": True, "added": 0, "failed": 0})):
            frozen = dict(state, **meta)
            atomic_json(self.run / "state.json", frozen)
            self.assertFalse(self.history()["outputs"][0]["registered"])
            self.assertEqual(document(self.run / "state.json"), frozen)
            self.assertEqual(self.catalog.references(self.tid), [])
