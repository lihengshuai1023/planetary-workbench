"""只使用临时 HOME 中的发布入口和参数记录器，不启动工作台或桌面。"""
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
import xml.etree.ElementTree as ET

from scripts.build_release import PYTHON, launchers, write


class ReleaseMenuTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.home = self.base / "本机 用户"
        self.home.mkdir()
        self.data = self.home / "目录 %20"
        self.entry = self.data / "applications/planetary-workbench.desktop"
        self.env = dict(HOME=str(self.home), PATH="/usr/bin:/bin", TMPDIR=temp.name,
                        XDG_DATA_HOME=str(self.data), XDG_CONFIG_HOME=temp.name, XDG_DATA_DIRS=temp.name,
                        LANG="C.UTF-8", GIO_USE_VFS="local",
                        DBUS_SESSION_BUS_ADDRESS="unix:path=" + temp.name + "/no-bus")
        self.root = self.base / "月球工作台 (1)"
        launchers(self.root)
        (self.root / "runtime/bin" / PYTHON).symlink_to(sys.executable)

    def install(self, *args, success=True):
        result = subprocess.run([self.root / "install-menu.sh", *args], cwd=self.base, env=self.env,
                                text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode == 0, success, result.stdout + result.stderr)

    def test_menu_move_and_reinstall(self):
        self.install()
        self.assertIn(str(self.root), self.entry.read_text())
        self.root = self.root.rename(self.base / '新版 "30%" (%f) $1 \\test')
        self.install()
        self.assertEqual(list(self.entry.parent.iterdir()), [self.entry])
        text = self.entry.read_text()
        self.assertNotIn("月球工作台 (1)", text)
        self.assertIn("Name=行星摄影测量工作台\n", text)
        self.assertIn("Icon=" + str(self.root / "workbench.svg").replace("\\", "\\\\") + "\n", text)
        self.assertEqual(ET.parse(self.root / "workbench.svg").getroot().tag, "{http://www.w3.org/2000/svg}svg")
        if shutil.which("desktop-file-validate"):
            subprocess.run(["desktop-file-validate", self.entry], env=self.env, check=True)
        self.entry.unlink()
        self.install()
        self.assertEqual(self.entry.read_text(), text)

    @unittest.skipUnless(Path("/usr/bin/python3").exists(), "需要带 GLib 绑定的系统 Python")
    def test_gio_can_open_percent_path(self):
        self.root = self.root.rename(self.base / '影像 100% (1) %20 %f "甲" $1 \\n')
        self.install()
        # GIO 在展开 %% 之前检查命令是否存在。仅检查文件语法无法发现菜单消失。
        # 用记录器代替真正的启动脚本，以便核实 GIO 传入的路径和参数。
        write(self.root / "launch.sh", '#!/bin/sh\nprintf "%s\\n" "$0" "$@" > "$HOME/args"\n', 0o755)
        probe = """
import os, sys
try:
    from gi.repository import GLib, GioUnix
except ImportError:
    sys.exit(77)
app = GioUnix.DesktopAppInfo.new('planetary-workbench.desktop')
assert app.get_filename() == sys.argv[1]
assert app.should_show() and app.get_name() == '行星摄影测量工作台'
assert app.get_string('TryExec') == sys.argv[2] + '/launch.sh'
assert app.get_icon().get_file().get_path() == sys.argv[2] + '/workbench.svg'
pids = []
app.launch_uris_as_manager_with_fds([], None, GLib.SpawnFlags.DO_NOT_REAP_CHILD,
                                    None, None, lambda _, pid, *a: pids.append(pid), None, -1, -1, -1)
assert len(pids) == 1 and os.waitpid(pids[0], 0)[1] == 0
"""
        run = subprocess.run(["/usr/bin/python3", "-IB", "-c", probe, self.entry, self.root],
                             env=self.env, cwd=self.home, timeout=10)
        if run.returncode == 77:
            self.skipTest("系统 Python 缺少 GioUnix")
        self.assertEqual(run.returncode, 0)
        self.assertEqual((self.home / "args").read_text(), str(self.root / "launch.sh") + "\n")

    def test_relative_data_home_follows_application_default(self):
        self.env["XDG_DATA_HOME"] = "relative"
        self.install()
        self.assertTrue((self.home / ".local/share/applications" / self.entry.name).is_file())
        self.assertFalse((self.base / "relative").exists())

    def test_invalid_install_does_not_replace_previous_shortcut(self):
        self.entry.parent.mkdir(parents=True)
        self.entry.write_text("previous")
        self.install("--uninstall", success=False)
        (self.root / "launch.sh").unlink()
        self.install(success=False)
        self.assertEqual(self.entry.read_text(), "previous")

    def test_existing_symlink_is_not_followed(self):
        other = self.home / "旧版快捷方式"
        other.write_text("keep")
        self.entry.parent.mkdir(parents=True)
        self.entry.symlink_to(other)
        self.install(success=False)
        self.assertTrue(self.entry.is_symlink())
        self.assertEqual(other.read_text(), "keep")
