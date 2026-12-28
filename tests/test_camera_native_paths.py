"""ISIS must see the same private work directory and exact, immutable source."""
import fcntl
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from planetary_workbench import camera_native as native
from planetary_workbench.domain import ValidationError


class NativeCameraPaths(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.cube = self.root / "影像 + 原片 [1].cub"
        self.cube.write_bytes(b"original")
        self.work = self.root / "联合任务 + 第 3 版"
        self.work.mkdir()
        self.runtime = native.Runtime(self.work, dict(prefix=str(self.root), data=str(self.root)))

    def test_checked_xyz_inherits_one_readonly_handle_for_the_whole_batch(self):
        calls = []
        popen = subprocess.Popen

        def query(args, **opts):
            self.assertEqual(args[2:], ["checked_xyz"])
            self.assertEqual(opts["cwd"], self.work)
            alias = Path(args[1])
            home = Path(opts["env"]["HOME"])
            self.assertTrue(alias.samefile(self.cube))
            self.assertRegex(str(alias), r"^[A-Za-z0-9_./-]+$")
            self.assertTrue(home.samefile(self.work))
            self.assertRegex(str(home), r"^[A-Za-z0-9_./-]+$")
            fd, = opts["pass_fds"]
            self.assertEqual(fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE, os.O_RDONLY)
            calls.append((alias, home, fd))
            # Reopen from the actual child to catch a missing inherited descriptor.
            code = ("import os, pathlib, sys\n"
                    "assert os.path.samefile(os.getenv('HOME'), os.getcwd())\n"
                    "assert pathlib.Path(sys.argv[1]).read_bytes() == b'original'\n"
                    "assert sys.stdin.read().splitlines() == ['1 2 3', '4 5 6']\n"
                    "print('7 8 0 0.25')\nprint('-')")
            return popen([sys.executable, "-I", "-B", "-c", code, args[1]], **opts)

        with patch.object(subprocess, "Popen", side_effect=query):
            points = self.runtime.query(self.cube, [[1, 2, 3], [4, 5, 6]], "ground", "checked_xyz", read_only=True)
        self.assertEqual(points, [[7, 8, 0, 0.25], None])
        (alias, home, fd), = calls
        self.assertFalse(alias.parent.exists())
        self.assertFalse(home.parent.exists())
        with self.assertRaises(OSError):
            os.fstat(fd)
        self.assertEqual(self.cube.read_bytes(), b"original")

    def test_failed_translation_releases_aliases_without_retry_on_original(self):
        calls = []

        def fail(args, **opts):
            self.assertEqual(args[2:], ["translated", "1", "2", "3"])
            calls.append((Path(args[1]), Path(opts["env"]["TMPDIR"])))
            self.assertTrue(calls[-1][0].samefile(self.cube))
            return SimpleNamespace(returncode=1, poll=lambda: 1)

        with patch.object(subprocess, "Popen", side_effect=fail), self.assertRaisesRegex(ValidationError, "执行失败"):
            self.runtime.query(self.cube, [[1, 2]], "solved", read_only=True, translation=[1, 2, 3])
        (source, temp), = calls
        self.assertFalse(source.parent.exists())
        self.assertFalse(temp.parent.exists())
        self.assertEqual(self.cube.read_bytes(), b"original")
        self.assertEqual(self.runtime.env["TMPDIR"], str(self.work))

    def test_group_tool_and_private_shape_keep_relative_names_and_private_root(self):
        group = self.work / "g0"
        group.mkdir()
        copy = group / "scene-0.cub"
        copy.write_bytes(b"copy")
        calls = []

        def ok(args, **opts):
            self.assertEqual(opts["cwd"], group)
            self.assertEqual(opts["pass_fds"], ())
            for key in ("HOME", "TMPDIR", "XDG_CACHE_HOME"):
                self.assertRegex(opts["env"][key], r"^[A-Za-z0-9_./-]+$")
                self.assertTrue(Path(opts["env"][key]).samefile(self.work))
            calls.append(args[1:])
            if args[0].endswith("/getsn"):
                opts["stdout"].write(b"TEST/SERIAL\n")
            return SimpleNamespace(returncode=0, poll=lambda: 0)

        with patch.object(subprocess, "Popen", side_effect=ok):
            self.assertEqual(self.runtime.serial(copy), "TEST/SERIAL")
            self.runtime.change_surface(copy, dict(label="Null"))
            with self.assertRaisesRegex(ValidationError, "独立性"):
                self.runtime.change_surface(self.cube, dict(label="Null"))
        self.assertEqual(calls, [["from=scene-0.cub"], ["scene-0.cub", "shape", "Null"]])
