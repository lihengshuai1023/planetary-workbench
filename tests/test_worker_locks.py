"""作业已结束时不应等待解释器销毁才可启动下一次。"""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from planetary_workbench import command_jobs
from planetary_workbench.production import ValidationError, locked, worker_locks


class FinishedCommand(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.run = root / "example" / ("1" * 32)
        self.run.mkdir(parents=True)
        (self.run / "state.json").write_text("{}")
        self.paths = (root / "slot.lock", self.run / "worker.lock")

    def launch(self, callback):
        # 与启动端相同，父进程关闭自己的描述符，后台进程持有两个锁。
        with locked(self.paths[0]) as slot, locked(self.paths[1]) as worker:
            handles = [os.dup(slot), os.dup(worker)]
        args = ["worker", str(self.run), *(str(fd) for fd in handles), "token"]
        with (patch.object(command_jobs.sys, "argv", args),
              patch.object(command_jobs, "Worker") as mock,
              patch.object(command_jobs.os, "nice"),
              patch.object(command_jobs.os, "umask"),
              patch.object(command_jobs.signal, "signal"),
              patch.object(command_jobs.resource, "setrlimit")):
            mock.return_value.run_command.side_effect = callback
            try:
                command_jobs.main()
            finally:
                # 模拟子进程还在处理退出钩子，下一步已经请求同一个名额。
                try:
                    for path in self.paths:
                        with locked(path):
                            pass
                finally:
                    for fd in handles:
                        try:
                            os.close(fd)
                        except OSError:
                            pass

    def test_next_job_can_start_before_process_teardown(self):
        def running():
            for path in self.paths:
                with self.assertRaises(BlockingIOError), locked(path):
                    self.fail("运行中不应释放锁")
        self.launch(running)

    def test_shared_slot_excludes_private_jobs_until_last_holder(self):
        slot, worker = self.paths
        with locked(slot, shared=True) as parent, locked(worker) as running:
            handles = os.dup(parent), os.dup(running)
        with locked(slot, shared=True):
            with worker_locks(self.run, slot, handles, shared=True):
                with locked(slot, shared=True):
                    pass
                for path in self.paths:
                    with self.assertRaises(BlockingIOError), locked(path):
                        self.fail("不允许独占同一名额或重复启动")
            with locked(worker):
                pass
            with self.assertRaises(BlockingIOError), locked(slot):
                self.fail("另一作业仍持有共享名额")
        with locked(slot):
            pass

    def test_interchanged_descriptors_rejected_before_taking_ownership(self):
        slot, worker = self.paths
        with locked(slot) as a, locked(worker) as b:
            with self.assertRaisesRegex(ValidationError, "后台作业锁"), worker_locks(self.run, slot, (b, a)):
                self.fail("错误句柄不可用于运行")
            for path in self.paths:
                with self.assertRaises(BlockingIOError), locked(path):
                    self.fail("不可提前释放原句柄")

    def test_worker_releases_only_its_own_copy(self):
        slot, worker = self.paths
        with locked(slot) as a, locked(worker) as b:
            with worker_locks(self.run, slot, (os.dup(a), os.dup(b))):
                pass
            for path in self.paths:
                with self.assertRaises(BlockingIOError), locked(path):
                    self.fail("启动端未交还锁，不可提前释放")

    def test_failed_job_releases_both_locks(self):
        def fail():
            raise RuntimeError("执行失败")
        with self.assertRaisesRegex(RuntimeError, "执行失败"):
            self.launch(fail)

