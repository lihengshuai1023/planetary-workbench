"""ISIS 在线相机初始化的离线回归，不调用工具或服务。"""

from pathlib import Path
import shutil
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from planetary_workbench import production_tools as tools
from planetary_workbench import compute_engine, result_report
from planetary_workbench.archive_files import attrs
from planetary_workbench.domain import ValidationError
from planetary_workbench.production import digest
from planetary_workbench.production_plan import make_plan, options
from planetary_workbench.production_worker import Worker
from planetary_workbench.service import WorkbenchService
from test_production import nac, shadow


def attach_tables(path):
    data = path.read_bytes()
    names = ("InstrumentPointing", "InstrumentPosition", "BodyRotation", "SunPosition")
    tables = "".join(f"Object = Table\nName = {name}\nEnd_Object\n" for name in names)
    head = data[:4096].rstrip().removesuffix(b"End") + tables.encode() + b"End\n"
    path.write_bytes(head.ljust(4096, b" ") + data[4096:])
    return path


class WebSpice(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.data = self.root / "data"
        self.data.mkdir()
        self.prefix = self.root / "env"
        (self.prefix / "bin").mkdir(parents=True)
        for name in ("python", "campt", "spiceinit", "lronac2isis", "lronaccal", "lronacecho"):
            tool = self.prefix / "bin" / name
            tool.touch(mode=0o700)
        self.report = dict(selected_prefix=str(self.prefix), auxiliary=[dict(name="ISISDATA", path=str(self.data))])
        service = WorkbenchService(self.root / "state")
        self.catalog = service.catalog
        self.task = service.store.create_task({"name": "相机"})["id"]
        self.source = shadow(self.root / "source.cub", raw=False)
        self.opts = dict(mode="camera", image_ids=[self.add(self.source)], confirm_calibrated=True)

    def add(self, path):
        self.catalog.import_path(self.task, str(path))
        return next(row["id"] for row in self.catalog.references(self.task) if row["path"] == str(path))

    def plan(self, **changes):
        return make_plan(self.catalog, self.report, self.task, self.opts | changes)

    def test_offline_hash_and_strict_opt_in(self):
        old = self.plan()
        self.assertFalse(old["runnable"])
        self.assertEqual(self.plan(spice_web=False)["hash"], old["hash"])
        self.assertNotIn("spice_web", old["snapshot"]["options"])
        for value in (1, 0, None, "true", "false", {}):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                options(dict(self.opts, spice_web=value))
        for extra in (dict(nac_spice=True), dict(mode="calibrate"), dict(camera_solution={}),
                      dict(control_network={}), dict(url="https://example.invalid")):
            with self.subTest(extra=extra), self.assertRaises(ValidationError):
                options(dict(self.opts, spice_web=True) | extra)

    def test_plan_skips_local_overrides_keeps_environment_checks(self):
        other = self.add(nac(self.root / "raw.img"))
        ids = self.opts["image_ids"] + [other]
        with patch("planetary_workbench.scene_kernels.attach", side_effect=AssertionError), \
             patch("planetary_workbench.scene_kernels.attach_cached_nac", side_effect=AssertionError), \
             patch("planetary_workbench.production_plan.shadow_kernels", side_effect=AssertionError), \
             patch("planetary_workbench.lro_kernels.plan_archive", side_effect=AssertionError):
            self.assertIn("定标数据", "".join(self.plan(image_ids=ids, spice_web=True)["blockers"]))
            (self.data / "lro/calibration").mkdir(parents=True)
            web = self.plan(image_ids=ids, spice_web=True)
            self.assertTrue(web["runnable"], web["blockers"])
            snap = web["snapshot"]
            self.assertIn("发送影像标签", compute_engine.outline("production", snap))
            self.assertIn("2 景", "".join(snap["warnings"]))
            self.assertTrue(result_report.subset(snap["options"], result_report.SETTINGS)["spice_web"])
            self.assertEqual(self.plan(**snap["options"])["hash"], web["hash"])
            for mission in ("kplo", "lro"):
                (self.data / mission / "kernels/ck").mkdir(parents=True)
            self.assertEqual(self.plan(**snap["options"])["hash"], web["hash"])
            (self.prefix / "bin/spiceinit").unlink()
            self.assertIn("spiceinit", "".join(self.plan(**snap["options"])["blockers"]))
            self.report["auxiliary"] = []
            self.assertIn("ISISDATA", "".join(self.plan(**snap["options"])["blockers"]))

    def camera(self, image, web=True, failure=False, attach=True):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            self.commands = []
            def command(tool, *args):
                self.commands.append((tool, *args))
                self.assertFalse((work / "source.cub").exists())
                self.assertFalse((work / "camera.cub").samefile(image["path"]))
                if tool == "spiceinit":
                    if failure:
                        raise tools.ToolError("No Camera Kernels found")
                    if attach:
                        attach_tables(work / "camera.cub")
                elif tool == "campt":
                    (work / "points.pvl").write_text("mock")
                else:
                    self.fail(tool)
            context = SimpleNamespace(image=image, parents=[], opts=options(dict(self.opts, spice_web=web)),
                                      work=work, command=command, deliver=Mock(),
                                      input=lambda record, name: shutil.copyfile(record["path"], work / name),
                                      copy=lambda path, name: shutil.copyfile(path, work / name))
            with patch.object(tools, "parse_grid", return_value=dict(status="measured", points=[])), \
                 patch("planetary_workbench.camera_trace.inspect", return_value={}), \
                 patch.object(tools, "_validate", return_value=dict(width=3072, height=8)):
                return tools.camera(context)

    def test_command_copy_no_fallback_and_attached_table_check(self):
        original = self.source.read_bytes()
        image = self.plan(spice_web=True)["snapshot"]["images"][0]
        self.assertEqual(self.camera(image)["camera_method"], "spice_web")
        self.assertEqual(self.commands[0], ("spiceinit", "from=camera.cub", "shape=ellipsoid", "web=yes"))
        self.assertEqual(self.commands[1][0], "campt")
        with self.assertRaisesRegex(tools.ToolError, "未改用本地核"):
            self.camera(dict(image, fallback={"ck": {}}, scene_kernels={"bad": {}}, lro_archive=True), failure=True)
        self.assertEqual(len(self.commands), 1)
        with self.assertRaisesRegex(ValidationError, "相机表不符"):
            self.camera(image, attach=False)
        self.assertEqual(self.camera(self.plan()["snapshot"]["images"][0], web=False)["camera_method"], "spiceinit")
        self.assertEqual(self.commands[0], ("spiceinit", "from=camera.cub", "shape=ellipsoid", "web=no", "attach=yes"))
        self.assertEqual(self.source.read_bytes(), original)

    def test_local_kernel_retry_restages_a_clean_checked_copy(self):
        image = self.plan()["snapshot"]["images"][0]
        image["fallback"] = {}
        for key in ("ck", "spk"):
            kernel = self.root / key
            kernel.write_bytes(b"kernel")
            image["fallback"][key] = dict(path=str(kernel), attrs=attrs(kernel.stat()))
        original = self.source.read_bytes()
        for parent, bad_hash in ((False, False), (True, False), (False, True), (True, True)):
            with self.subTest(parent=parent, bad_hash=bad_hash), tempfile.TemporaryDirectory() as tmp:
                # Use the actual frozen input / completed product checks without starting a worker.
                ctx = Worker.__new__(Worker)
                ctx.run = Path(tmp) / "production" / self.task / "run"
                ctx.work = ctx.run / "work"
                ctx.work.mkdir(parents=True)
                ctx.opts, ctx.image, ctx.parents = self.opts, image, ["calibrate"] if parent else []
                ctx.poll, ctx.deliver = Mock(), Mock()
                ctx.state = dict(task_id=self.task, input_hashes={image["id"]: digest(self.source)})
                source = self.source
                if parent:
                    source = ctx.run / "results" / "calibrate" / "calibrated.cub"
                    source.parent.mkdir(parents=True)
                    source.write_bytes(original)
                    product = dict(name=source.name, role="product", attrs=attrs(source.stat()), sha256=digest(source))
                    ctx.state["completed"] = [dict(id="calibrate", files=[product])]

                def command(tool, *args):
                    if tool == "campt":
                        (ctx.work / "points.pvl").write_text("mock")
                        return
                    self.assertEqual(tool, "spiceinit")
                    cube = ctx.work / "camera.cub"
                    self.assertFalse((ctx.work / "source.cub").exists())
                    self.assertFalse(cube.samefile(source))
                    self.assertEqual(cube.read_bytes(), original)
                    if not any(arg.startswith("ck=") for arg in args):
                        cube.write_bytes(b"damaged label")
                        if bad_hash:
                            if parent:
                                product["sha256"] = "0" * 64
                            else:
                                ctx.state["input_hashes"][image["id"]] = "0" * 64
                        raise tools.ToolError("No Camera Kernels found")
                    attach_tables(cube)

                ctx.command = Mock(side_effect=command)
                with patch.object(tools, "parse_grid", return_value=dict(status="measured", points=[])), \
                     patch("planetary_workbench.camera_trace.inspect", return_value={}), \
                     patch.object(tools, "_validate", return_value=dict(width=3072, height=8)):
                    if bad_hash:
                        with self.assertRaisesRegex(ValidationError, "冻结摘要"):
                            tools.camera(ctx)
                        ctx.deliver.assert_not_called()
                    else:
                        self.assertEqual(tools.camera(ctx)["camera_method"], "explicit_kplo")
                self.assertEqual(ctx.command.call_count, 1 if bad_hash else 3)
                self.assertEqual(source.read_bytes(), original)

    def test_scaled_cdr_still_stages_both_files_for_verification(self):
        work = self.root / "scaled"
        work.mkdir()
        image = dict(product_id="M117027072RC", scaled_source={"md5": "mock"}, attached_camera=True)
        def command(tool, *args):
            if tool == "cubeatt":
                self.assertIn("from=source.cub", args)
                self.assertIn("to=camera.cub+Real", args)
                (work / "camera.cub").write_bytes(b"converted")
            else:
                self.assertEqual(tool, "editlab")

        ctx = SimpleNamespace(work=work, image=image, parents=[], command=command,
                              input=lambda record, name: (work / name).write_bytes(b"original"))
        with patch("planetary_workbench.camera_native.pointing_hash", side_effect=["before", "different"]), \
             self.assertRaisesRegex(ValidationError, "相机指向表发生变化"):
            tools.camera(ctx)
        self.assertEqual((work / "source.cub").read_bytes(), b"original")
        self.assertEqual((work / "camera.cub").read_bytes(), b"converted")

    def test_already_initialized_is_never_sent(self):
        attached = self.add(attach_tables(shadow(self.root / "camera.cub", "M013142802SE", raw=False)))
        plan = self.plan(image_ids=[attached] + self.opts["image_ids"], spice_web=True)
        self.assertTrue(plan["runnable"], plan["blockers"])
        snap = plan["snapshot"]
        self.assertIn("1 景", "".join(snap["warnings"]))
        self.assertNotIn("spiceinit", snap["steps"][0]["tools"])
        self.assertEqual(self.camera(snap["images"][0])["camera_method"], "attached")
        self.assertEqual([args[0] for args in self.commands], ["campt"])
        self.assertIn("不会发送标签", "".join(self.plan(image_ids=[attached], spice_web=True)["snapshot"]["warnings"]))
