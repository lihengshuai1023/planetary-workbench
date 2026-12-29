"""临时工作台中按需准备、来源、去重和启用边界回归。"""
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from planetary_workbench import auxiliary_files, scene_kernels
from planetary_workbench.auditstate import atomic_json
from planetary_workbench.auxiliary_files import CAL_FILES, FilePlan
from planetary_workbench.domain import ConflictError, ValidationError
from planetary_workbench.production import locked
from planetary_workbench.service import WorkbenchService
from test_online_search import FIXTURE
from test_production import shadow, nac
from test_scene_kernels import FILES, coverage
from test_spice_web import attach_tables

ISIS = os.environ.get("PLANETARY_TEST_ISIS_PREFIX")
DATA = os.environ.get("PLANETARY_TEST_ISISDATA")


def write(path, data=b"fixture"):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_bytes(data)
    return path


class AuxiliaryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.service = WorkbenchService(self.root / "db")
        self.task = self.service.store.create_task({"name": "第一批"})["id"]
        self.aux = self.service.auxiliary
        self.data = self.root / "original"
        self.prefix = self.root / "tools"
        (self.prefix / "bin").mkdir(parents=True)
        write(self.data / "base/kernels/lsk/naif0012.tls")
        write(self.data / "base/kernels/lsk/kernels.0001.db")
        self.service.dependencies.configure({"prefix": str(self.prefix), "isisdata": str(self.data)})
        self.image = shadow(self.root / "M013142801SE.cub")
        self.add(self.task, self.image)
        self.extra = self.root / "extra"
        for name in CAL_FILES:
            write(self.extra / "kplo/calibration" / name)
        self.options = {"stage":"calibrate", "online":False}

    def add(self, task, path):
        catalog = self.service.catalog
        catalog.import_path(task, str(path))
        item = next(p for p in catalog.references(task) if p["path"] == str(path))
        catalog.select_one(task, item["id"], True)
        return item["id"]

    def register(self):
        self.aux.change("add", {"path": str(self.extra / "kplo")})

    def submit(self, action, payload):
        self.aux.submit(self.task, action, payload)
        for _ in range(300):
            job = self.aux.status(self.task)
            if job["status"] != "running":
                return job
            time.sleep(.01)
        self.fail("后台准备超时")

    def test_start_error_preserves_reviewed_plan(self):
        ready = self.submit("plan", self.options)
        self.assertEqual(ready["status"], "ready")
        with patch("threading.Thread.start", side_effect=OSError("no threads")):
            for action, body in (("plan", self.options),
                                 ("apply", dict(id=ready["plan"]["id"], confirm=True)),
                                 ("cache", dict(id=ready["plan"]["id"], confirm=True))):
                with self.subTest(action=action), self.assertRaisesRegex(ValidationError, "启动"):
                    self.aux.submit(self.task, action, body)
                self.assertEqual(self.aux.status(self.task), ready)
        self.assertEqual(self.submit("plan", self.options)["status"], "ready")

    def test_hide_stale_plan_when_only_the_selected_scene_changes(self):
        self.assertEqual(self.submit("plan", self.options)["status"], "ready")
        replacement = self.add(self.task, shadow(self.root / "M013142802SE.cub"))
        self.service.catalog.select(self.task, [replacement])
        stale = self.aux.status(self.task)
        self.assertEqual(stale["status"], "stale")
        self.assertNotIn("plan", stale)

    def test_auxiliary_source_preserves_spaces_but_destination_checks_are_strict(self):
        source = write(self.root / " 校正 50% '甲'.csv  ", b"chosen")
        write(self.root / source.name.rstrip(), b"other")
        relative = "kplo/calibration/one.csv"
        with self.assertRaisesRegex(ValidationError, "空白"):
            self.aux.change("import", {"path": str(source), "relative_path": relative + " "})
        result = self.aux.change("import", {"path": str(source), "relative_path": relative})
        self.assertEqual(Path(result["imported"]).read_bytes(), b"chosen")

    def test_registered_directory_and_import_shared_without_overwriting(self):
        self.register()
        self.register()
        self.assertEqual(len(self.aux.sources()["roots"]), 1)
        file = self.extra / "kplo/calibration/flat_field.csv"
        copy = Path(self.aux.change("import", {"path":str(file)})["imported"])
        self.assertNotEqual(file.stat().st_ino, copy.stat().st_ino)
        self.assertEqual(file.read_bytes(), copy.read_bytes())
        with self.assertRaisesRegex(ValidationError, "已存在"):
            self.aux.change("import", {"path":str(file)})
        file.unlink()
        other = self.service.store.create_task({"name":"第二批"})["id"]
        self.add(other, self.image)
        with patch.object(auxiliary_files, "remote_files", side_effect=AssertionError):
            p = self.aux.plan(self.task, self.options)
            self.assertFalse(p["blockers"])
            result = self.aux.apply(p)
            self.assertTrue(result["changed"])
            current = Path(result["current"])
            self.assertEqual((current/"kplo/calibration/flat_field.csv").resolve(), copy)
            self.assertFalse((self.data/"kplo").exists())
            self.assertFalse(self.aux.apply(self.aux.plan(other, self.options))["changed"])
            self.assertEqual(len(list(current.parent.iterdir())), 1)
            self.aux.change("remove", {"path": str(self.extra)})
            self.assertTrue((self.extra/"kplo/calibration/gain_factors.csv").is_file())
            self.assertTrue(self.service.inventory.refresh()["complete"])
            item = self.service.inventory.page(q="flat_field.csv")["items"][0]
            self.assertEqual(set(item["task_ids"]), {self.task, other})
            self.assertTrue(item["protected"])
            self.assertEqual(item["use_count"], 2)

    def test_manual_copy_invalidates_another_tasks_download_plan(self):
        self.register()
        (self.extra/"kplo/calibration/radiance.csv").unlink()
        with patch.object(auxiliary_files, "remote_files", return_value={"radiance.csv": 4}):
            ready = self.submit("plan", dict(self.options, online=True))
        self.assertEqual(ready["plan"]["download_count"], 1)
        old = self.aux.jobs[self.task]["plan"]
        # A new service has no shared in-memory jobs, but sees the same import directory.
        other = WorkbenchService(self.root/"db").auxiliary
        result = other.change("import", {"path": str(write(self.root/"copy.csv", b"1234")),
                                        "relative_path": "KPLO/Calibration/radiance.csv"})
        self.assertTrue(result["imported"].endswith("/kplo/calibration/radiance.csv"))
        stale = self.aux.status(self.task)
        self.assertEqual(stale["status"], "stale")
        self.assertNotIn("plan", stale)
        with patch("planetary_workbench.auxiliary._download", side_effect=AssertionError), self.assertRaises(ConflictError):
            self.aux.apply(old)
        fresh = self.submit("plan", self.options)["plan"]
        self.assertEqual((fresh["blockers"], fresh["download_count"]), ([], 0))
        self.assertIn(result["imported"], [item["path"] for item in fresh["files"]])

    def test_auto_destination_uses_selected_name_even_for_linked_data(self):
        path = self.root/"base/kernels/archive/lro/Kernels/ik/LRO_name_v12.ti"
        path.parent.mkdir(parents=True)
        path.symlink_to(write(self.root/"data-untitled"))
        result = self.aux.change("import", {"path": str(path)})
        self.assertTrue(result["imported"].endswith("/lro/kernels/ik/LRO_name_v12.ti"))
        self.assertEqual(Path(result["imported"]).read_bytes(), path.read_bytes())

    def test_manual_destination_and_directory_validation(self):
        for name in ("../bad", "/tmp/a.csv", "kplo/calibration/../a.csv", "kplo/kernels/ck/tool.py", "base/n/a.csv"):
            with self.subTest(name=name), self.assertRaises(ValidationError):
                self.aux.change("import", {"path":str(self.image), "relative_path":name})
        with self.assertRaises(ValidationError):
            self.aux.change("add", {"path":str(self.root)})
        (self.aux.root/"imports").symlink_to(self.extra)
        with self.assertRaises(ValidationError):
            self.aux.change("import", {"path":str(self.image), "relative_path":"kplo/calibration/new.csv"})
        self.assertFalse((self.extra/"kplo/calibration/new.csv").exists())

    def test_restore_requires_active_view_and_keeps_prepared_data(self):
        self.register()
        view = self.aux.apply(self.aux.plan(self.task, self.options))["current"]
        original = self.aux.sources()["previous"]
        self.assertEqual(original, str(self.data))
        change = dict(current=view, previous=original, confirm=True)
        for invalid in (dict(change, confirm=False), dict(change, previous=str(self.root))):
            with self.assertRaises(ValidationError):
                self.aux.restore(invalid)
        self.assertEqual(self.aux.restore(change)["current"]["path"], original)
        self.assertTrue((Path(view)/"kplo/calibration/flat_field.csv").is_file())
        with self.assertRaises(ValidationError):
            self.aux.restore(change)

    def test_overlay_does_not_assign_all_original_data_to_new_task(self):
        self.register()
        write(self.data/"lro/calibration/NACL_test.csv")
        write(self.data/"base/kernels/pck/pck00009.tpc")
        self.aux.apply(self.aux.plan(self.task,self.options))
        self.service.inventory.refresh()
        for name in ("NACL_test.csv", "pck00009.tpc"):
            entries=self.service.inventory.page(q=name)
            self.assertEqual(entries["matched"],1)
            self.assertEqual(entries["items"][0]["task_ids"],[])

    def test_stale_sources_and_interprocess_production_lock(self):
        self.register()
        p = self.aux.plan(self.task, self.options)
        folder = self.service.store.data_dir / "production"
        folder.mkdir(exist_ok=True)
        with locked(folder/"production.lock"),self.aux._exclusive(),self.assertRaises(BlockingIOError):
            self.aux.apply(p)
        write(self.extra/"kplo/calibration/flat_field.csv", b"changed")
        with self.assertRaises(ConflictError):
            self.aux.apply(p)
        self.assertEqual(self.service.dependencies.profile()["isisdata"],str(self.data))

    def test_busy_plan_keeps_its_preview_without_repeating_apply(self):
        self.register()
        folder = self.service.store.data_dir / "production"
        folder.mkdir(exist_ok=True)
        with locked(folder / "production.lock", shared=True):
            ready = self.submit("plan", self.options)
            self.assertEqual(ready["status"], "ready")
            self.assertIn("占用", ready["apply_blocked"])
            original = ready["plan"]
            answer = dict(id=original["id"], confirm=True)
            with patch.object(self.aux, "_apply", side_effect=AssertionError("锁定时不能实做")):
                retry = self.submit("apply", answer)
                self.assertEqual(retry["status"], "ready")
                self.assertTrue(retry["retry_apply"])
                self.assertEqual(retry["plan"], original)
        released = self.aux.status(self.task)
        self.assertNotIn("apply_blocked", released)
        self.assertEqual(released["plan"], original)
        self.assertEqual(self.service.dependencies.profile()["isisdata"], str(self.data))
        self.assertEqual(self.submit("apply", answer)["status"], "done")

    def test_busy_plan_does_not_skip_file_revalidation(self):
        self.register()
        folder = self.service.store.data_dir / "production"
        folder.mkdir(exist_ok=True)
        with locked(folder / "production.lock"):
            ready = self.submit("plan", self.options)
            self.assertIn("apply_blocked", ready)
        write(self.extra/"kplo/calibration/flat_field.csv", b"changed")
        result = self.submit("apply", dict(id=ready["plan"]["id"], confirm=True))
        self.assertEqual(result["status"], "failed")
        self.assertIn("变化", result["message"])
        self.assertEqual(self.service.dependencies.profile()["isisdata"], str(self.data))

    def test_missing_query_and_single_download_use_server_plan(self):
        self.register()
        (self.extra/"kplo/calibration/radiance.csv").unlink()
        self.assertTrue(self.aux.plan(self.task,self.options)["blockers"])
        calls = []
        write(self.prefix/"etc/isis/rclone.conf")
        tool=write(self.prefix/"bin/rclone")
        tool.chmod(0o700)
        def copy(args, **kwargs):
            calls.append(args)
            Path(args[-1]).write_bytes(b"1234")
        with patch.object(auxiliary_files,"remote_files",return_value={"radiance.csv":4,"unused.csv":500}) as lookup:
            ready=self.submit("plan",dict(self.options,online=True))
        lookup.assert_called_once_with(self.prefix,"kplo/calibration")
        self.assertEqual(ready["status"],"ready")
        p=ready["plan"]
        self.assertEqual((p["download_count"],p["bytes"]),(1,4))
        self.assertFalse(p["blockers"])
        with self.assertRaises(ValidationError):
            self.aux.submit(self.task,"apply",{"id":p["id"],"confirm":False})
        with self.assertRaises(ValidationError):
            self.aux.submit(self.task,"apply",{"id":p["id"],"confirm":True,"url":"file:///foo"})
        self.assertEqual(self.aux.status(self.task)["status"],"ready")
        self.assertEqual(self.service.dependencies.profile()["isisdata"],str(self.data))
        self.assertFalse((self.aux.root/"cache/kplo/calibration/radiance.csv").exists())
        with patch("planetary_workbench.auxiliary.subprocess.run",side_effect=copy):
            result=self.submit("apply",{"id":p["id"],"confirm":True})
        self.assertEqual(result["status"],"done",result.get("message"))
        self.assertTrue(result["result"]["changed"])
        self.assertEqual(self.service.dependencies.profile()["isisdata"],result["result"]["current"])
        self.assertEqual(len(calls),1)
        self.assertEqual(calls[0][-3:-1],["copyto","kplo:calibration/radiance.csv"])
        self.assertEqual(self.aux.plan(self.task,self.options)["download_count"],0)
        with self.assertRaises(ValidationError):
            self.aux.submit(self.task,"apply",{"id":p["id"],"confirm":True})

    def test_partial_plan_cache_only_then_fill_remaining_and_enable(self):
        self.register()
        folder = "kplo/calibration"
        cached = self.aux.root / "cache" / folder
        for name in ("flat_field.csv", "radiance.csv"):
            (self.extra / folder / name).unlink()
        online = dict(self.options, online=True)
        calls = []

        def copy(args, **_):
            self.assertEqual(args[:2], ["rclone", "copyto"])
            self.assertTrue(Path(args[-1]).is_relative_to(self.aux.root))
            calls.append(args[-2])
            Path(args[-1]).write_bytes(b"1234")

        with (patch.object(auxiliary_files, "remote_files", return_value={"flat_field.csv": 4}) as listing,
              patch("planetary_workbench.auxiliary.rclone_base", return_value=["rclone"]),
              patch("planetary_workbench.auxiliary.subprocess") as process):
            process.run.side_effect = copy
            local = self.aux.plan(self.task, self.options)
            listing.assert_not_called()
            self.assertEqual(len(local["blockers"]), 2)
            with self.assertRaises(ValidationError):
                self.aux.apply(local, cache_only=True)
            partial = self.aux.plan(self.task, online)
            with self.assertRaises(ValidationError):
                self.aux.apply(partial)
            p = self.submit("plan", online)["plan"]
            self.assertEqual((p["download_count"], p["bytes"]), (1, 4))
            self.assertEqual(p["blockers"], ["缺少 kplo/calibration/radiance.csv"])
            auth = {"id": p["id"], "confirm": True}
            for bad in (dict(auth, confirm=False), dict(auth, id="stale"), dict(auth, url="unused")):
                with self.assertRaises(ValidationError):
                    self.aux.submit(self.task, "cache", bad)
            self.assertEqual(calls, [])
            result = self.submit("cache", auth)
            self.assertEqual(result["status"], "done", result["message"])
            self.assertEqual(result["result"], {"cached": 1, "current": str(self.data), "changed": False})
            self.assertEqual(result["plan"]["blockers"], p["blockers"])
            self.assertEqual(self.service.dependencies.profile()["isisdata"], str(self.data))
            self.assertFalse((self.aux.root / "views").exists())
            self.assertEqual((cached / "flat_field.csv").read_bytes(), b"1234")
            self.assertFalse((cached / "radiance.csv").exists())
            with self.assertRaises(ValidationError):
                self.aux.submit(self.task, "cache", auth)

            listing.return_value = {"flat_field.csv": 4, "radiance.csv": 4}
            full = self.aux.plan(self.task, online)
            self.assertFalse(full["blockers"])
            self.assertEqual(full["download_count"], 1)
            with self.assertRaises(ValidationError):
                self.aux.apply(full, cache_only=True)
            p = self.submit("plan", online)["plan"]
            done = self.submit("apply", {"id": p["id"], "confirm": True})
            self.assertEqual(done["status"], "done", done["message"])
            self.assertTrue(done["result"]["changed"])
            self.assertEqual(calls, ["kplo:calibration/flat_field.csv", "kplo:calibration/radiance.csv"])
            current = Path(self.service.dependencies.profile()["isisdata"])
            for name in ("flat_field.csv", "radiance.csv"):
                self.assertEqual((current / folder / name).resolve(), cached / name)

    def test_failed_item_does_not_block_other_files_or_switch_profile(self):
        self.register()
        directory=self.extra/"kplo/calibration"
        for name in CAL_FILES:
            (directory/name).unlink()
        opts=dict(self.options,online=True)
        calls=[]
        def download(root,prefix,item):
            name=Path(item["relative_path"]).name
            calls.append(name)
            if name==CAL_FILES[0]:
                raise OSError("temporary network error")
            return write(root/"cache"/item["relative_path"],b"abcd")
        with patch.object(auxiliary_files,"remote_files",return_value={k:4 for k in CAL_FILES}), \
             patch("planetary_workbench.auxiliary._download",side_effect=download):
            p=self.submit("plan",opts)["plan"]
            r=self.submit("apply",{"id":p["id"],"confirm":True})
            self.assertEqual(r["status"],"failed")
            self.assertEqual(len(r["failures"]),1)
            self.assertEqual(len(r["completed"]),len(CAL_FILES)-1)
            self.assertEqual(r["failures"][0]["products"],["M013142801SE"])
            self.assertEqual(self.service.dependencies.profile()["isisdata"],str(self.data))
            self.assertEqual(self.submit("plan",opts)["plan"]["download_count"],1)
        self.assertEqual(calls,list(CAL_FILES))

    def test_stop_current_batch_and_recheck_without_switching(self):
        import threading
        self.register()
        (self.extra/"kplo/calibration/radiance.csv").unlink()
        opts=dict(self.options,online=True)
        entered,release=threading.Event(),threading.Event()
        def pause(root,prefix,item):
            entered.set()
            release.wait(3)
            return write(root/"cache"/item["relative_path"],b"abcd")
        with patch.object(auxiliary_files,"remote_files",return_value={"radiance.csv":4}), \
             patch("planetary_workbench.auxiliary._download",side_effect=pause):
            p=self.submit("plan",opts)["plan"]
            self.aux.submit(self.task,"apply",{"id":p["id"],"confirm":True})
            self.assertTrue(entered.wait(3))
            progress=self.aux.status(self.task)
            try:
                self.assertEqual(progress["progress"]["size"],4)
                with self.assertRaises(ConflictError):
                    self.aux.submit(self.task,"stop",{"id":"other"})
                self.aux.submit(self.task,"stop",{"id":progress["run_id"]})
            finally:
                release.set()
            for _ in range(200):
                if self.aux.status(self.task)["status"]!="running":
                    break
                time.sleep(.01)
            self.assertEqual(self.aux.status(self.task)["status"],"stopped")
            self.assertEqual(self.service.dependencies.profile()["isisdata"],str(self.data))
            self.assertEqual(self.submit("plan",opts)["plan"]["download_count"],0)

    def test_successful_switch_retains_receipt_when_quota_refresh_fails(self):
        self.register()
        (self.extra/"kplo/calibration/radiance.csv").unlink()
        inventory = self.service.inventory
        inventory.configure({"cache_limit_bytes": 2**20})
        with patch.object(auxiliary_files, "remote_files", return_value={"radiance.csv": 4}):
            ready = self.submit("plan", dict(self.options, online=True))
        def copy(root, prefix, item):
            return write(root/"cache"/item["relative_path"], b"1234")
        with patch.object(inventory, "refresh", side_effect=[inventory.refresh(), OSError("索引不可写")]), \
                patch("planetary_workbench.auxiliary._download", side_effect=copy):
            done = self.submit("apply", {"id": ready["plan"]["id"], "confirm": True})
        self.assertEqual(done["status"], "done")
        self.assertIn("索引不可写", done["message"])
        self.assertNotEqual(done["result"]["current"], str(self.data))
        self.assertEqual(done["result"]["current"], self.service.dependencies.profile()["isisdata"])

    def test_cache_limit_before_download_and_bad_length_no_switch(self):
        self.register()
        (self.extra/"kplo/calibration/radiance.csv").unlink()
        with patch.object(auxiliary_files,"remote_files",return_value={"radiance.csv":400}):
            p=self.aux.plan(self.task,dict(self.options,online=True))
        self.service.inventory.configure({"cache_limit_bytes":200})
        with self.assertRaisesRegex(ValidationError,"容量上限"):
            self.aux.apply(p)
        self.service.inventory.configure({"cache_limit_bytes":0})
        with patch("planetary_workbench.auxiliary.rclone_base",return_value=["rclone"]), \
             patch("planetary_workbench.auxiliary.subprocess.run",side_effect=lambda args,**kw: write(Path(args[-1]))), \
             self.assertRaisesRegex(ValidationError,"长度不符"):
            self.aux.apply(p)
        self.assertEqual(self.service.dependencies.profile()["isisdata"],str(self.data))
        self.assertFalse((self.aux.root/"cache/kplo/calibration/radiance.csv").exists())

    def test_nac_calibration_only_for_matching_mode_and_dark_pair(self):
        key=self.add(self.task,nac(self.root/"M117027072RE.IMG",flag="LRO:LINE_EXPOSURE_CODE = 0\nCROSSTRACK_SUMMING = 2"))
        for name in ["NACR_MaskedPixels.0002.pvl","NACR_LinearizationCoefficients.0007.txt",
                     "NAC_RadiometricResponsivity.0003.pvl","NACR_Flatfield_Summed.0006.cub",
                     "NACR_LinearizationOffsets_Summed.0006.cub","NACL_MaskedPixels.0002.pvl"]:
            write(self.data/"lro/calibration"/name)
        for t in (310000000,314150466,316828866,320000000):
            for suffix in ("_Summed_exp0","_exp0","_Summed"):
                write(self.data/"lro/calibration/nac_darks"/f"NACR_AverageDarks_{t}T{suffix}.0001.cub")
        p=self.aux.plan(self.task,dict(self.options,image_ids=[key]))
        self.assertFalse(p["blockers"] or p["warnings"])
        paths=[f["relative_path"] for f in p["files"]]
        self.assertEqual(sum("nac_darks" in f for f in paths),2)
        self.assertTrue(all("_Summed_exp0" in f for f in paths if "nac_darks" in f))
        self.assertFalse(any("kplo" in f or "NACL" in f or "/spk/" in f for f in paths))

    def test_cdr_and_embedded_camera_skip_unnecessary_inputs(self):
        files=FilePlan(self.prefix,[],False)
        files.add_image({"sensor":"nac","level":"cdr","product_id":"M117027072RC"},"calibrate")
        files.add_image({"sensor":"shadowcam","level":"calibrated","attached_camera":True},"camera")
        self.assertFalse(files.files or files.blockers)

    def failed_camera(self):
        # 只冻结预览并合成失败状态，不启动生产进程。
        for name in ("python", "spiceinit", "campt"):
            write(self.prefix / "bin" / name).chmod(0o700)
        for kind in ("ck", "spk"):
            (self.data / "kplo/kernels" / kind).mkdir(parents=True)
        paths = [shadow(self.root / f"{i}.cub", product=f"M01314280{i}SE", raw=False) for i in (2, 3, 4)]
        attach_tables(paths[1])
        ids = [self.add(self.task, path) for path in paths]
        self.service.catalog.select(self.task, [ids[1]])
        production = self.service.production
        preview = production.plan(self.task, dict(mode="camera", image_ids=ids, confirm_calibrated=True))
        self.assertTrue(preview["runnable"], preview["blockers"])
        snap = preview["snapshot"]
        run = production._task_folder(self.task, True) / ("a" * 32)
        run.mkdir()
        state = dict(task_id=self.task, revision=snap["revision"], id=run.name, hash=preview["hash"],
                     count=len(snap["steps"]), completed=[], status="failed", active_step="camera-01", attempt=1)
        atomic_json(run / "snapshot.json", snap)
        atomic_json(run / "state.json", state)
        return run, state, dict(stage="spice", run_id=run.name, online=False)

    def support_camera(self):
        for base, patterns in auxiliary_files.COMMON:
            for name in patterns:
                write(self.data / base / name.replace("?", "1"))
        for kind, patterns in auxiliary_files.MISSION["shadowcam"].items():
            for name in patterns:
                write(self.data / "kplo/kernels" / kind / name.replace("?", "1"))
        write(self.data / "kplo/kernels/ck/kplo_sc_20230104_20230105_v01.bc", bytes(1024))
        write(self.data / "kplo/kernels/spk/kplo_d_20230104_20230105_v01.bsp", bytes(1024))

    @patch.object(scene_kernels, "_coverage", side_effect=coverage)
    def test_failed_camera_uses_original_group_not_catalog_selection(self, _):
        run, state, opts = self.failed_camera()
        ready = self.submit("plan", opts)
        self.assertEqual(ready["status"], "ready", ready)
        self.assertEqual(ready["plan"]["image_count"], 2)
        self.assertEqual([s["product_id"] for s in ready["plan"]["scenes"]], ["M013142802SE", "M013142804SE"])
        self.assertTrue(ready["plan"]["blockers"])
        self.service.catalog.select(self.task, [])
        self.assertEqual(self.aux.status(self.task), ready)
        self.support_camera()
        with patch.object(auxiliary_files, "remote_files", side_effect=AssertionError), \
             patch.object(scene_kernels, "_online", side_effect=AssertionError):
            ready = self.submit("plan", dict(opts, online=True))
            self.assertEqual(ready["status"], "ready", ready)
            self.assertFalse(ready["plan"]["blockers"])
            result = self.submit("apply", dict(id=ready["plan"]["id"], confirm=True))
        self.assertEqual(result["status"], "done", result)
        snap = self.service.production.detail(self.task, run.name)["snapshot"]
        new = self.service.production.plan(self.task, snap["options"])["snapshot"]
        self.assertEqual(["scene_kernels" in i for i in new["images"]], [True, False, True])
        self.assertNotEqual(snap["environment"]["isisdata"], new["environment"]["isisdata"])

    @patch.object(scene_kernels, "_coverage", side_effect=coverage)
    def test_failed_camera_recheck_on_retry_or_changed_file(self, _):
        run, state, opts = self.failed_camera()
        self.support_camera()
        plan = self.aux.plan(self.task, opts)
        self.assertEqual(self.submit("plan", opts)["status"], "ready")
        atomic_json(run / "state.json", dict(state, attempt=2))
        self.assertEqual(self.aux.status(self.task)["status"], "stale")
        with self.assertRaises(ConflictError):
            self.aux.apply(plan)
        plan = self.aux.plan(self.task, opts)
        path = self.root / "4.cub"
        shadow(path, product="M013142804SE", raw=False)
        self.add(self.task, path)
        with self.assertRaises(ConflictError):
            self.aux.apply(plan)
        self.assertEqual(self.service.dependencies.profile()["isisdata"], str(self.data))

    def test_failed_camera_rejects_wrong_scope_or_stale_snapshot(self):
        run, state, opts = self.failed_camera()
        for extra in (dict(stage="camera"), dict(image_ids=[]), dict(search_id="x"), dict(run_id=None)):
            with self.subTest(extra=extra), self.assertRaises(ValidationError):
                self.aux.plan(self.task, opts | extra)
        with self.assertRaises(KeyError):
            self.aux.plan(self.service.store.create_task({"name": "另一个任务"})["id"], opts)
        for extra in (dict(active_step="camera-02"), dict(status="succeeded"), dict(hash="0" * 64)):
            atomic_json(run / "state.json", state | extra)
            with self.subTest(extra=extra), self.assertRaises((ValidationError, ConflictError)):
                self.aux.plan(self.task, opts)
        atomic_json(run / "state.json", state)
        self.service.store.update_task(self.task, dict(task={"name": "新配置"}, revision=1, region=None))
        with self.assertRaises(ConflictError):
            self.aux.plan(self.task, opts)

    def test_online_selection_read_only_and_scope(self):
        with patch("planetary_workbench.online_search.fetch",return_value=(FIXTURE,"fixture")):
            search=self.service.searches.search(self.task,{"source":"shadowcam","text":"M013049982","use_region":False})
        self.service.searches.select(self.task,search["id"],{"ids":[search["items"][0]["id"]],"selected":True})
        opts={"search_id":search["id"],"stage":"spice","online":False}
        p=self.aux.plan(self.task,opts)
        self.assertEqual(p["image_count"],1)
        self.assertEqual(p["kernels"]["scenes"][0]["sensor"],"shadowcam")
        self.assertTrue(p["blockers"])
        self.assertFalse(any("calibration" in f["relative_path"] for f in p["files"]))
        self.assertEqual(self.submit("plan", opts)["status"], "ready")
        self.service.searches.select(self.task,search["id"],{"ids":[search["items"][0]["id"]],"selected":False})
        self.assertEqual(self.aux.status(self.task)["status"], "stale")
        with self.assertRaises(ValidationError):
            self.aux.plan(self.task,dict(opts,stage="calibrate"))
        with self.assertRaises(KeyError):
            self.aux.plan(self.service.store.create_task({"name":"另一个任务"})["id"],opts)

    def test_numerical_clock_version(self):
        for ver in (938,1001):
            write(self.data/f"kplo/kernels/sclk/kplo_sclkscet_v{ver}.tsc")
        f=FilePlan(self.prefix,[self.data],False)
        f.need({"product_id":"M013142801SE"},"kplo/kernels/sclk",["kplo_sclkscet_v???.tsc"])
        self.assertTrue(next(iter(f.files)).endswith("1001.tsc"))

    @unittest.skipUnless(ISIS and DATA,"需要真实 ISIS、KPLO 本地核")
    def test_actual_coverage_and_production_plan_reuse(self):
        if not (Path(DATA)/"kplo/kernels/ck"/FILES["kplo_sc"]).exists():
            self.skipTest("无 2023 年 1 月 6 日样例核")
        self.service.dependencies.configure({"prefix":ISIS,"isisdata":DATA})
        path=shadow(self.root/"M013142802SE.cub",product="M013142802SE")
        path.write_bytes(path.read_bytes().replace(b"2023-01-04T01:54:42",b"2023-01-06T13:10:11")
                        .replace(b"2023-01-04T01:55:05",b"2023-01-06T13:10:15"))
        key=self.add(self.task,path)
        options=dict(self.options,stage="camera",image_ids=[key])
        plan=self.aux.plan(self.task,options)
        self.assertFalse(plan["blockers"])
        with self.aux._exclusive():
            with patch.object(scene_kernels,"_coverage",return_value=[[False],[False]]),self.assertRaises(ValidationError):
                self.aux.apply(plan)
            self.assertEqual(self.service.dependencies.profile()["isisdata"],DATA)
            self.assertTrue(self.aux.apply(plan)["changed"])
            self.assertFalse(self.aux.apply(self.aux.plan(self.task,options))["changed"])
        plan=self.service.production.plan(self.task,{"mode":"camera","image_ids":[key]})
        self.assertTrue(plan["runnable"], plan["blockers"])
        self.assertEqual(set(plan["snapshot"]["images"][0]["scene_kernels"]),{"sclk","lsk","kplo_sc","kplo_d"})
