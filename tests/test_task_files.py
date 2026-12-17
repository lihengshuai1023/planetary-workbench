"""临时任务库与模拟下载，核对任务删除判定，不接触用户工作区。"""

import fcntl
import hashlib
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from planetary_workbench import data_inventory, pipelines, task_files
from planetary_workbench.archive_files import attrs
from planetary_workbench.auditstate import fingerprint
from planetary_workbench.domain import ValidationError
from planetary_workbench.service import WorkbenchService
from planetary_workbench.task_delete import TaskDelete
import test_data_cleanup
import test_lola_download
from test_transfers import Body, RAW, TransferFixture, xml_for


def eligible(items):
    return {Path(row["path"]) for row in items if not row["protected"]}


class Files(TransferFixture):
    def setUp(self):
        super().setUp()
        self.other = self.service.store.create_task({"name": "另一任务"})["id"]
        self.state = self.service.store.data_dir
        self.enterContext(patch.dict(os.environ, ISISDATA=str(self.root / "isis-data")))

    def files(self, group="downloads"):
        return task_files.collect(self.service, self.tid)[group]

    def download(self, labels=False):
        self.plan(labels=labels)
        job = self.run_transfer(lambda url, **kw: Body(url, xml_for() if url.endswith(".xml") else RAW))
        self.assertEqual(job["status"], "completed")
        return job

    def test_only_downloaded_and_published_in_this_task(self):
        job = self.download(labels=True)
        self.manager.import_images(self.tid, job["id"], self.service.catalog)
        label = self.output.with_suffix(".xml")
        self.assertEqual(eligible(self.files()), {self.output, label})
        self.assertEqual(self.output.read_bytes(), RAW)
        self.service.catalog.import_path(self.other, str(self.output))
        self.assertFalse(eligible(self.files()))
        with self.service.store.connection() as db:
            db.execute("INSERT INTO deleted_tasks VALUES (?,?,?)", (self.other, "2026", "{}"))
        self.assertFalse(eligible(self.files()))

    def test_existing_local_file_reused_by_transfer_is_not_owned(self):
        self.plan(labels=True)
        self.output.parent.mkdir(parents=True)
        self.output.write_bytes(RAW)
        job = self.run_transfer(lambda url, **kw: Body(url, xml_for()))
        self.assertEqual(job["reused_count"], 1)
        self.assertEqual(eligible(self.files()), {self.output.with_suffix(".xml")})

    def test_local_imports_and_unverified_lola_always_protected(self):
        for name in ("user.IMG", "LDEM_128.tif"):
            path = self.root / name
            path.write_bytes(b"manual")
            self.service.catalog.import_path(self.tid, str(path))
        (self.root / "LDEM_128.lola.json").write_text('{"format": "workbench_lola_v1"}')
        for group in ("local", "dem"):
            self.assertEqual(len(self.files(group)), 1)
            self.assertFalse(eligible(self.files(group)))

    def test_invalid_source_signature_and_manual_lock(self):
        job = self.download()
        self.assertEqual(eligible(self.files()), {self.output})
        self.service.inventory.refresh()
        key = data_inventory._key(self.output)
        for locked in (True, False):
            self.service.inventory.set_locked(dict(ids=[key], locked=locked))
            self.assertEqual(bool(eligible(self.files())), not locked)
        with self.output.open("rb") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            self.assertFalse(eligible(self.files()))
        with self.manager.store.connection() as db:
            db.execute("UPDATE download_jobs SET plan_sha256 = '' WHERE id=?", (job["id"],))
        self.assertFalse(eligible(self.files()))

    def test_moved_changed_and_replaced(self):
        self.download()
        old = attrs(self.output.stat())
        copy = self.output.with_name("aside")
        self.output.rename(copy)
        self.output.symlink_to(copy)
        self.assertFalse(eligible(self.files()))
        self.output.unlink()
        copy.rename(self.output)
        restored = attrs(self.output.stat())
        with self.service.store.connection() as db:
            db.execute("INSERT INTO task_restore_signatures VALUES(?,?,?,?)",
                       (self.tid, str(self.output), json.dumps(old), json.dumps(restored)))
        self.assertEqual(eligible(self.files()), {self.output})
        self.output.write_bytes(b"X" * len(RAW))
        os.utime(self.output, ns=(old[3], old[3]))
        self.assertFalse(eligible(self.files()))

    def test_fixed_file_in_saved_workflow_is_protected(self):
        self.download()
        step = dict(name="custom_tool", params={"AUX": str(self.output)}, bindings={})
        recipe = dict(title="固定配套文件", steps=[step])
        saved = pipelines.edit(self.service.store, dict(id="", version=0, recipe=recipe), recipe)
        self.assertIn("流程", self.files()[0]["protected"])
        pipelines.edit(self.service.store, dict(id=saved["id"], version=saved["version"]))
        self.assertEqual(eligible(self.files()), {self.output})

    def test_spice_validated_using_current_source_and_usage(self):
        helper = test_data_cleanup.DataCleanupTests()
        helper.root = self.state
        lro, kplo = helper.kernel(), helper.kplo_kernel()
        self.service.inventory.record_use([lro, kplo], self.tid)
        self.assertEqual(eligible(self.files("spice")), {lro, kplo})
        self.service.inventory.record_use(lro, self.other)
        self.assertEqual(eligible(self.files("spice")), {kplo})
        view = self.state / "auxiliary" / "views" / "current"
        view.mkdir(parents=True)
        (view / kplo.name).symlink_to(kplo)
        self.assertFalse(eligible(self.files("spice")))
        (view / kplo.name).unlink()
        kplo.write_bytes(kplo.read_bytes()[:-1] + b"?")
        self.assertFalse(eligible(self.files("spice")))

    def test_command_outputs_and_fixed_sources(self):
        self.download()
        run = self.state / "commands" / self.tid / ("a" * 32)
        (run / "results").mkdir(parents=True)
        output = run / "results" / "output.cub"
        output.write_bytes(b"output")
        item = dict(name=output.name, attrs=attrs(output.stat()), path=str(output),
                    sha256=hashlib.sha256(output.read_bytes()).hexdigest())
        plan = dict(task_id=self.tid, argv=["tool"], sources=[])
        state = dict(**plan, id=run.name, status="succeeded", outputs=[item])
        (run / "state.json").write_text(json.dumps(state))
        (run / "plan.json").write_text(json.dumps(plan))
        (run / "results" / "user.cub").write_bytes(b"untracked")
        self.assertEqual(eligible(self.files("results")), {output})
        output.write_bytes(b"changed")
        self.assertFalse(eligible(self.files("results")))
        other_run = self.state / "commands" / self.other / ("b" * 32)
        other_run.mkdir(parents=True)
        plan.update(task_id=self.other, sources=[dict(path=str(self.output), attrs=attrs(self.output.stat()))])
        (other_run / "plan.json").write_text(json.dumps(plan))
        self.assertFalse(eligible(self.files()))

    def test_matching_step_report_required_for_production(self):
        run = self.state / "production" / self.tid / ("c" * 32)
        folder = run / "results" / "step1"
        folder.mkdir(parents=True)
        step = dict(id=folder.name, kind="calibrate", label="定标", dependencies=[])
        plan = dict(task_id=self.tid, revision=1, steps=[step], images=[])
        paths = (folder / "a.cub", folder / "b.png")
        files = []
        for path, role in zip(paths, ("product", "preview")):
            path.write_bytes(b"published")
            files.append(dict(name=path.name, role=role, attrs=attrs(path.stat()),
                              sha256=hashlib.sha256(path.read_bytes()).hexdigest()))
        report = dict(**step, plan_hash=fingerprint(plan), parents={}, inputs={}, files=files)
        state = dict(id=run.name, task_id=self.tid, revision=1, count=1, status="succeeded",
                     hash=fingerprint(plan), completed=[report], input_hashes={})
        for file, doc in ((run / "snapshot.json", plan), (run / "state.json", state),
                          (folder / "step.json", report)):
            file.write_text(json.dumps(doc))
        self.assertEqual(eligible(self.files("results")), {paths[0]})
        self.assertEqual(eligible(self.files("intermediate")), {paths[1]})
        (folder / "step.json").write_text("{}")
        self.assertFalse(eligible(self.files("results")))

    def test_new_reference_to_trash_and_incomplete_inventory(self):
        self.download()
        target = self.output.parent / task_files.TRASH / ("d" * 32) / self.output.name
        target.parent.mkdir(parents=True)
        self.output.rename(target)
        task_files.check_trash(self.service, self.tid, [str(target)])
        self.service.catalog.import_path(self.other, str(target))
        with self.assertRaises(ValidationError):
            task_files.check_trash(self.service, self.tid, [str(target)])
        self.assertFalse(task_files.collect(self.service, self.other)["local"])
        target.rename(self.output)
        source = self.state / "auxiliary" / "sources.json"
        source.parent.mkdir(exist_ok=True)
        source.write_text("broken json")
        self.assertIn("不完整", self.files()[0]["protected"])

    def test_parent_directory_scan_and_recursive_import_skip_trash(self):
        directory = self.state / "commands" / self.tid / ("f" * 32) / "results"
        holding = directory / task_files.TRASH / ("a" * 32)
        holding.mkdir(parents=True)
        (holding / "trash.cub").write_bytes(RAW)
        image = directory / "kept.cub"
        image.write_bytes(RAW)
        result = self.service.catalog.import_path(self.tid, str(directory.parent), recursive=True)
        self.assertEqual(result["linked"], 1)
        self.service.inventory.refresh()
        self.assertEqual([row["path"] for row in self.service.inventory.entries()], [str(image)])


class DemFiles(unittest.TestCase):
    def setUp(self):
        self.sample = test_lola_download.LolaDownloadsTest()
        self.addCleanup(self.sample.doCleanups)
        self.sample.setUp()
        self.enterContext(patch.dict(os.environ, ISISDATA=str(self.sample.root / "isis-data")))
        self.assertFalse(self.sample.execute()["reused"])

    def test_persistent_pair_and_changed_companion(self):
        sample = self.sample
        self.assertTrue(sample.execute()["reused"])
        service = WorkbenchService(sample.root / "state")
        self.assertEqual(eligible(task_files.collect(service, sample.tid)["dem"]), {sample.tif, sample.record})
        sample.record.write_text("{}")
        self.assertFalse(eligible(task_files.collect(service, sample.tid)["dem"]))

    def test_shared_lola_pair_never_partially_selected(self):
        sample = self.sample
        other = sample.service.store.create_task({"name": "共享 DEM"})["id"]
        sample.service.catalog.import_path(other, str(sample.tif))
        for tid in (sample.tid, other):
            self.assertFalse(eligible(task_files.collect(sample.service, tid)["dem"]))

    def test_lola_restore_cycle(self):
        sample = self.sample
        manager = TaskDelete(sample.service)
        for _ in range(2):
            plan = manager.preview(sample.tid, {})
            result = manager.execute(sample.tid, dict(confirm=True, token=plan["token"], categories=["dem"]))
            self.assertEqual(result["moved_count"], 2)
            self.assertFalse(sample.tif.exists() or sample.record.exists())
            manager.restore(sample.tid, {"confirm": True})
            self.assertTrue(sample.tif.is_file() and sample.record.is_file())
