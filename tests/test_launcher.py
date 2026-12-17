"""在完整隔离的工程副本中验证桌面解释器定位和离线恢复。"""

import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


class LauncherTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "移 动项目"
        self.root.mkdir()
        self.env = self.root / ".venv"
        self.version = subprocess.check_output(
            ["/usr/bin/python3", "-I", "-c", "import sys;print('python%d.%d'%sys.version_info[:2])"],
            text=True,
        ).strip()
        self.packages = self.env / "lib" / self.version / "site-packages"
        self.packages.mkdir(parents=True)
        (self.packages / "copied_package.py").write_text("ok=True")
        (self.env / ".workbench-ready").write_text("ready")
        shutil.copy(ROOT / "launch.sh", self.root)
        (self.root / "planetary_workbench.py").write_text(
            "import importlib.util,json,sys\n"
            "print(json.dumps([sys.executable,bool(importlib.util.find_spec('copied_package')),sys.argv[1:]]))"
        )

    def launch(self, **variables):
        env = {"PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1", **variables}
        return json.loads(
            subprocess.check_output(
                [self.root / "launch.sh", "--data-dir", "带空格 路径"],
                cwd=self.root.parent,
                env=env,
                timeout=5,
            )
        )

    def test_missing_interpreter_links_use_matching_local_packages_and_preserve_arguments(self):
        exe, found, args = self.launch()
        self.assertEqual(exe, "/usr/bin/python3")
        self.assertTrue(found)
        self.assertEqual(args, ["--data-dir", "带空格 路径"])
        self.assertFalse(self.launch(WORKBENCH_PYTHON="/usr/bin/python3")[1])
        self.packages.parent.rename(self.packages.parent.with_name("python0.1"))
        self.assertFalse(self.launch()[1])

    def test_broken_links_restored_without_fetching_or_touching_other_environments(self):
        if self.version != f"python{sys.version_info.major}.{sys.version_info.minor}":
            self.skipTest("需系统解释器对应的 Python 版本")
        for name, version in [
            ("shapefile", "3.1.6"),
            ("pyproj", "3.7.2"),
            ("shapely", "2.1.2"),
            ("gi", "test"),
        ]:
            (self.packages / (name + ".py")).write_text(f"__version__='{version}'")
        (self.env / "bin").mkdir()
        (self.env / "bin/python").symlink_to("python3")
        (self.env / "bin/python3").symlink_to(self.root / "missing")
        spec = importlib.util.spec_from_file_location("setup_regions", ROOT / "scripts/setup_regions.py")
        setup = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(setup)
        with (
            patch.object(setup, "ROOT", self.root),
            patch.object(setup, "install_packages", side_effect=AssertionError("离线恢复不应安装软件")),
        ):
            setup.main()
            setup.main()
        self.assertTrue(os.access(self.env / "bin/python", os.X_OK))
        exe, found, _ = self.launch()
        self.assertEqual(exe, str(self.env / "bin/python"))
        self.assertTrue(found)
        self.assertTrue((self.env / ".workbench-ready").is_file())
