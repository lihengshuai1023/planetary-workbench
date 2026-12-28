"""单景投影的实报进度和时限。仅用临时文件、假进程与可控时钟。"""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from planetary_workbench import production_worker as worker
from planetary_workbench.production_tools import target_grid


def command(edge=9087, name="projected.tif"):
    grid = dict(proj="south", resolution_m=3.0, extent=[-5241, 6900-edge*3, -5241+edge*3, 6900])
    return ["mapproject_single", "-t", "isis", *target_grid(grid), "terrain.tif", "camera.cub", name]


def bar(n):
    stars = int(n * 73 / 100)
    return "\r[" + "*" * stars + "." * (73 - stars) + f"] {n}%"


class ProjectionProgress(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.folder = Path(tmp)
        self.monitor = worker._ProjectionProgress(command(), self.folder, 7200)

    def test_asp_carriage_returns_ignore_noise_and_final_bar_without_number(self):
        monitor = self.monitor
        self.assertTrue(monitor.large)
        self.assertIn("投影 0%", monitor.sample("Writing: projected.tif" + bar(0), 10))
        self.assertIn("投影 89%", monitor.sample(bar(5) + bar(89) + "\ncoverage 100%", 7000))
        deadline = monitor.limit
        self.assertEqual(deadline, 8200)
        for line in ("\r[*********************************************************************]", bar(88), bar(89),
                     "open 92% complete", "\n[..........] 101%", "value=98%", "\n[..........] 90%later"):
            self.assertIn("投影 89%", monitor.sample(line, 7800))
            self.assertEqual(monitor.limit, deadline)
        self.assertIn("未见增长", monitor.sample(bar(89), 8000))
        self.assertIn("投影 97%", monitor.sample(bar(97), 8100))
        self.assertEqual(monitor.limit, 9300)

    def test_only_real_growth_and_local_window_can_extend(self):
        monitor = self.monitor
        monitor.sample(bar(20), 2400)
        monitor.sample(bar(20), 7100)
        self.assertEqual(monitor.limit, 7200)
        monitor.target.write_bytes(b"x" * 131072)
        fallback = worker._ProjectionProgress(command(), self.folder, 7200)
        self.assertIn("MiB", fallback.sample("Writing: projected.tif", 7000))
        self.assertEqual(fallback.limit, 8200)
        monitor.target.touch()
        fallback.sample("other logs", 7500)
        self.assertEqual(fallback.limit, 8200)
        monitor.target.write_bytes(b"x" * 4096)
        fallback.sample("", 7530)
        self.assertEqual(fallback.limit, 8200)
        monitor.target.unlink()
        other = self.folder / "other.tif"
        other.write_bytes(b"x" * 262144)
        monitor.target.symlink_to(other)
        fallback.sample("", 7560)
        self.assertEqual(fallback.limit, 8200)
        self.assertFalse(worker._large_projection(command(512, "tile-0001.tif")))
        self.assertFalse(worker._large_projection(["mapproject_single", "projected.tif"]))
        self.assertTrue(worker._large_projection(command(8192, "tile-0001.tif")))

    def invoke(self, updates, *, args=None, kind="ortho", tool="mapproject_single", cancel=False):
        w = worker.Worker.__new__(worker.Worker)
        w.work, w.fds, w.phase, w.mosaic_cache = self.folder, (), None, None
        w.step, w.state, w.commands = dict(label="第 2 景", kind=kind), dict(completed=["camera"]), []
        self.changes = []
        w.log = lambda text: None
        clock = SimpleNamespace(now=0)
        clock.monotonic = lambda: clock.now
        self.stopped = []

        def save(**change):
            w.state.update(change)
            self.changes.append(change)

        def poll():
            if cancel and clock.now > 7200:
                raise worker.Stop("cancel")

        w.save, w.poll = save, poll
        events = iter(updates)

        class Process:
            def __init__(self, *args, stdout, **kwargs):
                self.log = stdout
                self.returncode = None

            def poll(self):
                return self.returncode

            def wait(self, timeout):
                event = next(events, None)
                if not event:
                    self.returncode = 0
                    return
                clock.now, text = event
                self.log.write(text.encode())
                raise worker.subprocess.TimeoutExpired("fake", timeout)

        with (patch.object(worker, "time", clock), patch.object(worker.subprocess, "Popen", Process),
              patch.object(worker, "stop_group", self.stopped.append)):
            w.invoke(tool, args or command(), self.folder, {})
        self.assertEqual(w.state["completed"], ["camera"])
        self.assertEqual(w.commands[-1]["returncode"], 0)

    def test_large_grid_continues_only_with_recent_progress_and_keeps_start_time(self):
        self.invoke([(50, bar(1)), (6650, bar(77)), (7300, bar(81)), (8100, bar(90))])
        self.assertFalse(self.stopped)
        self.assertEqual(len({c["command_started_at"] for c in self.changes}), 1)
        self.assertIn("已延时", self.changes[-1]["activity"])
        self.assertIn("投影 90%", self.changes[-1]["activity"])
        with self.assertRaisesRegex(worker.ToolError, "第 2 景.*近 20 分钟.*核验并重试"):
            self.invoke([(6200, bar(61)), (7250, bar(61)), (7401, bar(61))])
        self.assertEqual(len(self.stopped), 1)
        with self.assertRaisesRegex(worker.ToolError, "近 20 分钟"):
            self.invoke([(300, bar(2)), (7201, "still writing")])

    def test_hard_limit_even_with_advancing_output(self):
        updates = [(i * 900, bar(i * 3)) for i in range(1, 25)]
        with self.assertRaisesRegex(worker.ToolError, "6 小时上限"):
            self.invoke([*updates, (21601, bar(87))], kind="geometry")
        self.assertEqual(len(self.stopped), 1)

    def test_cancel_and_other_deadlines_win(self):
        updates = [(7000, bar(70)), (7201, bar(73))]
        with self.assertRaises(worker.Stop):
            self.invoke(updates, cancel=True)
        self.assertEqual(len(self.stopped), 1)
        for args, tool, kind in ((command(512), "mapproject_single", "ortho"),
                                 (command(name="probe-plane.tif"), "mapproject_single", "ortho"),
                                 (command(), "mapproject_single", "trial"), (["point2dem"], "point2dem", "dem")):
            with self.subTest(tool=tool, args=args), self.assertRaisesRegex(worker.ToolError, "7200 秒时限"):
                self.invoke(updates, args=args, tool=tool, kind=kind)
            self.assertEqual(len(self.stopped), 1)
