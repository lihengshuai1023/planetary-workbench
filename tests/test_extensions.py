"""扩展组件的本地接入。只用临时目录和占位文件，不加载模型或匹配程序。"""
from http.client import HTTPConnection
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from planetary_workbench import command_custom, extensions, matchcrater, yolo_crater
from planetary_workbench.command_jobs import CommandJobs
from planetary_workbench.domain import ConflictError, ValidationError
from planetary_workbench.server import LocalServer
from planetary_workbench.service import WorkbenchService
from planetary_workbench.store import TaskStore


def executable(path):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text("placeholder")
    path.chmod(0o755)
    return path


def populate(root):
    executable(root / "yolo/bin/python")
    executable(root / "bin/MatchCrater")
    folder = root / "02_extract"
    folder.mkdir()
    for name in ("utils.py", "crater.py", "v8x.pt"):
        (folder/name).write_bytes(b"fixture")


class CraterExtensions(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home = self.root / "home"
        override = patch.object(Path, "home", return_value=self.home)
        override.start()
        self.addCleanup(override.stop)
        self.bundle = self.root / "地貌 扩展"
        self.prefix = self.root / "science"
        self.state = self.root / "data"
        self.store = TaskStore(self.state)
        self.gdal = executable(self.prefix / "bin/gdalinfo")
        populate(self.bundle)

    def configure(self, **params):
        return extensions.configure(self.state, self.prefix, params)

    def report(self):
        return extensions.report(self.state, self.prefix)

    def test_absent_by_default_and_detect_existing_user_tools_without_running(self):
        self.assertFalse(any(component["ready"] for component in self.report()["components"]))
        self.assertFalse((self.state/"dependencies").exists())
        python, source = yolo_crater._locations()
        executable(python)
        source.parent.mkdir(parents=True)
        for name in ("crater.py", "utils.py", "v8x.pt"):
            (source.parent/name).write_text("placeholder")
        executable(self.home / matchcrater._DEFAULT_TOOL)
        with patch("subprocess.Popen", side_effect=AssertionError("识别不应运行任何程序")):
            result = self.report()
        self.assertTrue(all(row["ready"] for row in result["components"]))
        self.assertFalse(result["configured"])
        self.assertEqual(result["paths"]["yolo_python"], str(python))
        self.assertEqual(result["paths"]["matchcrater"], str(self.home/matchcrater._DEFAULT_TOOL))

    def test_directory_persists_for_all_tasks_and_reset_preserves_files(self):
        result = self.configure(directory=str(self.bundle))
        self.assertEqual(self.report(), result)
        self.assertEqual(result["directory"], str(self.bundle))
        self.assertTrue(all(row["ready"] for row in result["components"]))
        for task_name in ("任务一", "任务二"):
            store = TaskStore(self.state)
            store.create_task({"name": task_name})
            detector = command_custom.detail(store, self.prefix, "yolo_crater")
            matcher = command_custom.detail(store, self.prefix, "matchcrater")
            self.assertEqual(detector["argv_prefix"][0], str(self.bundle/"yolo/bin/python"))
            self.assertEqual(detector["tools"][-1], str(self.bundle/"02_extract/v8x.pt"))
            self.assertEqual(matcher["argv_prefix"][0], str(self.bundle/"bin/MatchCrater"))
        self.assertFalse(self.configure(reset=True)["configured"])
        self.assertFalse(any(row["runnable"] for row in command_custom.commands(self.store, self.prefix)))
        self.assertTrue((self.bundle/"02_extract/v8x.pt").exists())

    def test_manual_override_keeps_interpreter_link_and_missing_files_do_not_switch_model(self):
        auto = self.state/"extensions/crater"
        populate(auto)
        python = self.root/"venv/bin/python"
        python.parent.mkdir(parents=True)
        python.symlink_to(self.bundle/"yolo/bin/python")
        result = self.configure(yolo_python=str(python), yolo_dir=str(self.bundle/"02_extract"), matchcrater="")
        self.assertEqual(result["paths"]["yolo_python"], str(python))
        self.assertEqual(result["paths"]["matchcrater"], str(auto/"bin/MatchCrater"))
        (self.bundle/"02_extract/v8x.pt").unlink()
        detector, matcher = self.report()["components"]
        self.assertFalse(detector["ready"])
        self.assertIn("v8x.pt", detector["reason"])
        self.assertTrue(matcher["ready"])
        self.gdal.unlink()
        self.assertFalse(self.report()["components"][1]["ready"])
        self.assertTrue(self.configure(reset=True)["components"][0]["ready"])

    def test_invalid_paths_and_broken_profile_are_not_silently_accepted(self):
        initial = self.configure(directory=str(self.bundle))
        for bad in (dict(directory="relative"), dict(directory=str(self.root)),
                    dict(directory=str(self.bundle), reset=True), dict(reset=1),
                    dict(yolo_python="/bin/sh", yolo_dir="", matchcrater=""),
                    dict(yolo_python="", yolo_dir="", matchcrater="/bin/sh"),
                    dict(yolo_python="", yolo_dir=str(self.bundle), matchcrater=""),
                    dict(yolo_python="", yolo_dir="", matchcrater=None)):
            with self.subTest(payload=bad), self.assertRaises(ValidationError):
                self.configure(**bad)
            self.assertEqual(self.report(), initial)
        (self.state/"dependencies/crater-extensions.json").write_text("invalid")
        self.assertTrue(self.report()["error"])
        self.assertFalse(command_custom.detail(self.store, self.prefix, "matchcrater")["runnable"])
        self.assertFalse(self.configure(reset=True)["error"])

    def test_private_export_without_extra_files_and_import_manifest(self):
        target = self.root/"export"
        (self.bundle/"02_extract/personal.tif").write_text("excluded")
        def package():
            extensions.export_directory(target, self.bundle/"02_extract", self.bundle/"bin/MatchCrater")
        package()
        with self.assertRaises(ValidationError):
            package()
        files = {str(p.relative_to(target)) for p in target.rglob("*") if p.is_file()}
        self.assertEqual(files, {"02_extract/crater.py", "02_extract/utils.py", "02_extract/v8x.pt",
                                 "bin/MatchCrater", "crater-extension.json"})
        self.assertNotIn(str(self.root), (target/"crater-extension.json").read_text())
        moved = target.rename(self.root/"新位置")
        result = self.configure(directory=str(moved))
        self.assertTrue(result["components"][1]["ready"])
        self.assertFalse(result["components"][0]["ready"])  # 未提供 YOLO Python
        self.configure(reset=True)
        (moved/"02_extract/v8x.pt").write_bytes(b"changed")
        with self.assertRaisesRegex(ValidationError, "校验清单"):
            self.configure(directory=str(moved))
        self.assertFalse(self.report()["configured"])

    def test_partial_packages_update_only_the_files_they_supply(self):
        python = self.root / "地貌环境/bin/python"
        python.parent.mkdir(parents=True)
        python.symlink_to(self.bundle / "yolo/bin/python")
        initial = self.configure(yolo_python=str(python), yolo_dir=str(self.bundle / "02_extract"),
                                 matchcrater=str(self.bundle / "bin/MatchCrater"))
        detector, matcher = self.root / "仅检测", self.root / "仅匹配"
        extensions.export_directory(detector, yolo_dir=self.bundle / "02_extract")
        extensions.export_directory(matcher, matchcrater=self.bundle / "bin/MatchCrater")
        changed = self.configure(directory=str(detector))
        self.assertEqual(changed["bindings"], initial["bindings"] | {"yolo_dir": str(detector / "02_extract")})
        self.assertTrue(all(c["ready"] for c in changed["components"]))
        result = self.configure(directory=str(matcher))
        self.assertEqual(result["bindings"], changed["bindings"] | {"matchcrater": str(matcher / "bin/MatchCrater")})
        self.assertTrue(all(c["ready"] for c in result["components"]))
        self.assertEqual(self.report(), result)
        (detector / "02_extract/utils.py").write_text("changed")
        with self.assertRaisesRegex(ValidationError, "校验清单"):
            self.configure(directory=str(detector))
        self.assertEqual(self.report()["bindings"], result["bindings"])
        self.assertFalse(self.configure(reset=True)["bindings"])

    def test_local_extension_routes(self):
        service = WorkbenchService(self.state)
        self.addCleanup(service.downloads.close)
        service.dependencies.report = lambda: dict(selected_prefix=str(self.prefix))
        server = LocalServer(service)
        server.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        def call(body=None):
            connection = HTTPConnection("127.0.0.1", server.server_port, timeout=5)
            try:
                connection.request("GET" if body is None else "PUT", "/api/environment/extensions",
                                   json.dumps(body) if body else None,
                                   {"Authorization": "Bearer " + server.token, "Content-Type": "application/json"})
                response = connection.getresponse()
                self.assertEqual(response.status, 200)
                return json.loads(response.read())
            finally:
                connection.close()
        self.assertFalse(call()["configured"])
        self.assertEqual(call(dict(directory=str(self.bundle))), call())
        self.assertFalse(call(dict(reset=True))["configured"])

    @unittest.skipIf(CommandJobs.disabled_reason(), "当前 Linux 缺少写入隔离")
    def test_change_after_preview_rejects_start(self):
        service = WorkbenchService(self.state)
        self.addCleanup(service.downloads.close)
        service.environment = lambda: dict(selected_prefix=str(self.prefix))
        task = service.store.create_task({"name": "变更配置"})["id"]
        image = self.root / "a.tif"
        image.write_bytes(b"II*\0fixture")
        service.catalog.import_path(task, str(image))
        body = dict(name="yolo_crater", params={"IMAGES": [service.catalog.references(task)[0]["id"]]})
        self.configure(directory=str(self.bundle))
        preview = service.commands.preview(task, body)
        other = self.root / "alternate"
        populate(other)
        self.configure(directory=str(other))
        with patch("subprocess.Popen", side_effect=AssertionError("旧预览不应启动")), self.assertRaises(ConflictError):
            service.commands.start(task, body | {"token": preview["token"]})


if __name__ == "__main__":
    unittest.main()
