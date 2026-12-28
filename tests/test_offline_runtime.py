"""用小型模拟发行包验证离线安装边界。不会安装或启动外部程序。"""

import hashlib
import json
import os
from pathlib import Path
import shutil
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from planetary_workbench import offline_runtime as offline
from planetary_workbench.domain import ValidationError


class OfflineRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        self.root = Path(self.scratch.name)
        self.bundle = self.root / "科研 包"
        self.target = self.root / "user" / "environment"
        files = {}
        for name in ("micromamba", "licenses/README.txt", "linux-64/isis-1-a.conda", "noarch/pkg-2-b.tar.bz2"):
            payload = name.encode()
            path = self.bundle / name
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes(payload)
            files[name] = {"bytes": len(payload), "sha256": hashlib.sha256(payload).hexdigest()}
        manifest = json.dumps({"files": files, "format": 1, "platform": "linux-64"}).encode()
        (self.bundle / "manifest.json").write_bytes(manifest)
        self.sha = hashlib.sha256(manifest).hexdigest()
        self.enterContext(patch.object(offline, "BUNDLE_SHA256", self.sha))
        self.enterContext(patch.object(offline.shutil, "disk_usage", return_value=SimpleNamespace(free=25 * 1024**3)))
        self.run = self.enterContext(patch.object(offline.subprocess, "run"))

    def install(self):
        return offline.install_bundle(self.bundle, self.target, self.sha)

    def test_inspection_and_manifest_pin(self):
        self.assertIsNone(offline.inspect_bundle(self.root / "absent"))
        summary = offline.inspect_bundle(self.bundle)
        self.assertEqual(summary["packages"], 2)
        self.assertEqual(summary["bytes"], sum(f.stat().st_size for f in self.bundle.rglob("*") if f.is_file()))
        (self.bundle / "manifest.json").write_text('{"files":{}}')
        with self.assertRaisesRegex(ValidationError, "清单"):
            self.install()
        self.run.assert_not_called()

    def test_link_or_changed_package_not_installed(self):
        path = self.bundle / "linux-64/isis-1-a.conda"
        path.write_bytes(b"z" * path.stat().st_size)
        with self.assertRaisesRegex(ValidationError, "SHA-256"):
            self.install()
        self.assertFalse(self.target.exists())
        self.assertEqual(list(self.target.parent.iterdir()), [])
        path.rename(self.root / "elsewhere")
        path.symlink_to(self.root / "elsewhere")
        with self.assertRaises(ValidationError):
            offline.inspect_bundle(self.bundle)
        self.run.assert_not_called()

    def test_install_stages_with_private_home_then_reuses_completed_prefix(self):
        def fake_create(argv, *, env, cwd, **kwargs):
            self.assertEqual(Path(env["HOME"]), cwd)
            self.assertNotIn("CONDA_PREFIX", env)
            for flag in ("--offline", "--no-rc", "--skip-run-link-scripts"):
                self.assertIn(flag, argv)
            self.assertEqual(argv[argv.index("--relocate-prefix") + 1], str(self.target))
            self.assertFalse(self.target.exists())
            explicit = (cwd / "packages.txt").read_text().splitlines()
            self.assertEqual(explicit[0], "@EXPLICIT")
            self.assertEqual(len(explicit), 3)
            self.assertTrue(all(s.startswith(cwd.as_uri() + "/") and "#" in s for s in explicit[1:]))
            binaries = Path(argv[argv.index("--prefix") + 1]) / "bin"
            binaries.mkdir(parents=True)
            for name in ("python", "spiceinit", "campt", "stereo", "bundle_adjust", "point2dem",
                         "mapproject", "gdalinfo", "downloadIsisData", "rclone"):
                (binaries / name).write_bytes(b"mock")
                (binaries / name).chmod(0o700)

        self.run.side_effect = fake_create
        self.assertEqual(self.install(), self.target)
        self.assertEqual(self.install(), self.target)
        self.run.assert_called_once()
        self.assertEqual(list(self.target.parent.iterdir()), [self.target])

    def test_does_not_overwrite_or_accept_an_incomplete_prefix(self):
        self.target.mkdir(parents=True)
        unrelated = self.target / "keep"
        unrelated.write_bytes(b"existing")
        with self.assertRaises(ValidationError):
            self.install()
        self.assertEqual(unrelated.read_bytes(), b"existing")
        self.target = self.root / "new"
        with self.assertRaisesRegex(ValidationError, "缺少可执行程序"):
            self.install()
        self.assertFalse(self.target.exists())

    def test_old_or_damaged_prefix_needs_new_plan_without_overwriting(self):
        self.target.mkdir(parents=True)
        marker=self.target/offline.MARKER
        for digest in ("0"*64,self.sha):
            marker.write_text(digest)
            with self.assertRaisesRegex(ValidationError,"重新生成"):
                self.install()
            self.assertEqual(marker.read_text(),digest)
        self.run.assert_not_called()

    def test_preflight_blocks_stale_missing_space_or_unsupported_target(self):
        with self.assertRaisesRegex(ValidationError, "版本已变化"):
            offline.install_bundle(self.bundle, self.target, "old")
        with patch.object(offline.shutil, "disk_usage", return_value=SimpleNamespace(free=1)):
            with self.assertRaisesRegex(ValidationError, "磁盘空间"):
                self.install()
        self.target = self.root / "含有 空格"
        with self.assertRaisesRegex(ValidationError, "运行目录"):
            self.install()
        self.run.assert_not_called()


@unittest.skipUnless(os.environ.get("PLANETARY_TEST_SCIENCE_BUNDLE") and os.environ.get("PLANETARY_TEST_MOON_SOURCE"),
                     "需显式指定真实离线科研组件和月球基础数据源")
class FullInstallerTests(unittest.TestCase):
    def test_complete_offline_setup_from_clean_home(self):
        from planetary_workbench import basic_setup
        from planetary_workbench.dependencies import DependencyManager
        bundle = Path(os.environ["PLANETARY_TEST_SCIENCE_BUNDLE"]).resolve()
        moon_source = Path(os.environ["PLANETARY_TEST_MOON_SOURCE"]).resolve()
        with tempfile.TemporaryDirectory(dir=Path.cwd(), prefix=".offline-smoke-") as tmp:
            root = Path(tmp)
            home = root / "home"
            home.mkdir()
            components = root / "中文 空格" / "components"
            components.mkdir(parents=True)
            (components / "full").touch()
            shutil.copytree(bundle, components / "science")
            for name in basic_setup.moon_files():
                dst = components / "moon" / name
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.symlink_to(moon_source / name)
            state = home / "state"
            state.mkdir()
            env = {"HOME": str(home), "LANG": "C.UTF-8", "PATH": "/usr/bin:/bin"}
            with (patch.dict(os.environ, env, clear=True),
                  patch.object(basic_setup, "COMPONENTS", components),
                  patch("urllib.request.urlopen", side_effect=AssertionError("意外网络请求"))):
                manager = DependencyManager(state)
                plan = manager.plan("setup")
                self.assertTrue(plan["offline"] and plan["install"])
                self.assertEqual(plan["estimated_bytes"], 0)
                self.assertEqual(basic_setup.execute(manager, manager._directory(plan["id"]), plan), 0)
                profile = manager.profile()
                self.assertTrue(all(Path(profile[k]).is_relative_to(state) for k in ("prefix", "isisdata")))
                for name, spec in basic_setup.moon_files().items():
                    path = Path(profile["isisdata"]) / name
                    self.assertTrue(path.resolve().is_relative_to(state))
                    self.assertTrue(basic_setup._valid(path, spec))
                final = basic_setup.describe(manager.report())
                self.assertFalse(final["needs_setup"])
                self.assertEqual(final["estimated_bytes"], 0)
                self.assertEqual(manager.job(plan["id"])["state"]["status"], "completed")
                with self.assertRaisesRegex(ValidationError, "无需重复"):
                    manager.plan("setup")
