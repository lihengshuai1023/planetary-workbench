"""算法内恢复。默认验证 ASP 命令、校验与隔离，可选真实 ASP 和 GDAL 进程。"""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_production import wait_for
from test_production_rasters import AVAILABLE, PREFIX, prepare, run_gdal

from planetary_workbench.auditstate import atomic_json
from planetary_workbench.camera_diagnostic import isolated_environment
from planetary_workbench.domain import ValidationError
from planetary_workbench.production import document
from planetary_workbench.production_checkpoints import clear, run_stereo
from planetary_workbench.production_worker import Stop, Worker

ASP_PREFIX = os.environ.get("PLANETARY_TEST_ASP_PREFIX")


class StereoAttempt:
    def __init__(self, run, state, pause=None, fail=None):
        self.run, self.state = run, state
        self.step = {"kind": "stereo", "dependencies": ["bundle"]}
        self.pause, self.fail = pause, fail
        self.messages, self.commands, self.calls = [], [], []
        self.log = self.messages.append

    def poll(self, boundary=False):
        if boundary and self.pause and (self.state.get("checkpoint") or {}).get("completed") == self.pause:
            raise Stop("pause")

    def save(self, **changes):
        self.state.update(changes)
        atomic_json(self.run / "state.json", self.state)

    def command(self, tool, *args):
        self.commands.append({"argv": [tool, *args], "returncode": 0})
        entry, end = int(args[1]), int(args[3])
        self.calls.append((entry, end))
        pair = self.work / "pair"
        if entry == 0:
            pair.mkdir()
            (pair / "run-L.tif").write_bytes(b"II*\0left")
            (pair / "run-R.tif").write_bytes(b"II*\0right")
            (pair / "tile").mkdir()
            (pair / "tile" / "left.tif").symlink_to("../run-L.tif")
            return
        if (pair / "tile" / "left.tif").read_bytes() != b"II*\0left":
            raise AssertionError("工作副本污染已完成阶段")
        if entry == self.fail:
            (pair / "run-L.tif").write_bytes(b"partial")
            raise ValidationError("模拟下阶段失败")
        name = {1: "D", 2: "RD", 4: "F", 5: "PC"}[entry]
        magic = b"<VRTDataset/>" if tool == "parallel_stereo" and entry in (1, 2) else b"II*\0xyzw"
        (pair / f"run-{name}.tif").write_bytes(magic)

    def run_attempt(self, tool="stereo", parameters=("left", "right", "pair/run")):
        with tempfile.TemporaryDirectory(dir=self.run) as temp:
            self.work = Path(temp)
            return run_stereo(self, tool, parameters)


class StereoTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.state = {
            "hash": "plan",
            "input_hashes": {"left": "one", "right": "two"},
            "completed": [{"id": "bundle", "files": ["adjustment"]}],
        }

    def test_each_boundary_survives_new_scratch_folder_for_bm_and_mgm(self):
        for tool, end in (("stereo", 6), ("parallel_stereo", 7)):
            run = self.root / tool
            run.mkdir()
            state = self.state.copy()
            for index, bounds in enumerate([(0, 1), (1, 2), (2, 4), (4, 5)], 1):
                worker = StereoAttempt(run, state, pause=index)
                with self.assertRaises(Stop):
                    worker.run_attempt(tool)
                self.assertEqual(worker.calls, [bounds])
                state = document(run / "state.json")
                self.assertEqual(state["checkpoint"]["completed"], index)
                self.assertEqual(len(list((run / "checkpoints/stereo").iterdir())), 1)
                self.assertFalse(any(path.is_symlink() for path in run.rglob("*")))
            worker = StereoAttempt(run, state)
            self.assertEqual(worker.run_attempt(tool), 4)
            self.assertEqual(worker.calls, [(5, end)])
            self.assertEqual(len(worker.commands), 5)
            clear(worker, "stereo")
            self.assertFalse((run / "checkpoints/stereo").exists())

    @unittest.skipUnless(ASP_PREFIX, "按需设置 PLANETARY_TEST_ASP_PREFIX 验证真实 ASP 3.7")
    def test_real_asp_synthetic_pinhole_restart_at_each_boundary(self):
        # 同一随机纹理的平移对，两个朝向月球北极的针孔相机。每个阶段换工作目录。
        build = """from osgeo import gdal
import numpy as np
gdal.UseExceptions()
data = np.random.default_rng(0).uniform(0, 255, (576, 768)).astype('uint8')
for name, shift in [('left', 0), ('right', -48)]:
    ds = gdal.GetDriverByName('GTiff').Create(name+'.tif', 768, 576, 1, gdal.GDT_Byte)
    ds.GetRasterBand(1).WriteArray(np.roll(data, shift, axis=1))
    ds = None
    with open(name+'.tsai', 'w') as stream:
        stream.write(f'''VERSION_3
fu = 1000
fv = 1000
cu = 384
cv = 288
u_direction = 1 0 0
v_direction = 0 1 0
w_direction = 0 0 1
C = {-shift} 0 1738400
R = 1 0 0 0 -1 0 0 0 -1
pitch = 1
NULL
''')
"""
        for tool, algorithm, flags in (
            ("stereo", "asp_bm", "--threads 2"),
            ("parallel_stereo", "asp_mgm", "--processes 1 --threads-singleprocess 2 "
             "--threads-multiprocess 2 --job-size-w 1024 --job-size-h 1024 "
             "--corr-memory-limit-mb 2048 --keep-only essential"),
        ):
            run = self.root / algorithm
            run.mkdir()
            state = self.state.copy()
            params = [
                "-t", "pinhole", "--alignment-method", "affineepipolar", "--stereo-algorithm", algorithm,
                *flags.split(), "left.tif", "right.tif", "left.tsai", "right.tsai", "pair/run",
            ]
            for stage in range(1, 6):
                worker = StereoAttempt(run, state, pause=stage)

                def invoke(tool, *args):
                    run_gdal(worker.work, ASP_PREFIX, build, "")
                    cmd = [str(Path(ASP_PREFIX) / "bin" / tool), *args]
                    env = isolated_environment(ASP_PREFIX, None, str(worker.work), {})
                    proc = subprocess.run(cmd, cwd=worker.work, env=env, stdout=subprocess.PIPE,
                                          stderr=subprocess.STDOUT, timeout=240)
                    self.assertEqual(proc.returncode, 0, proc.stdout[-1200:])
                    worker.commands.append({"argv": cmd, "returncode": proc.returncode})
                    if stage == 5:
                        source = Path(__file__).resolve().parents[1] / "planetary_workbench"
                        check = """import sys
sys.path.insert(0, sys.argv[1])
import production_raster as helper
helper.gdal.UseExceptions()
print(helper.point_cloud('pair/run-PC.tif')['valid_pixels'])"""
                        self.assertGreater(int(run_gdal(worker.work, ASP_PREFIX, check, source)), 0)

                worker.command = invoke
                if stage < 5:
                    with self.assertRaises(Stop):
                        worker.run_attempt(tool, params)
                    state = document(run / "state.json")
                else:
                    self.assertEqual(worker.run_attempt(tool, params), 4)

    def test_failed_command_cannot_modify_previous_snapshot(self):
        worker = StereoAttempt(self.root, self.state, fail=2)
        with self.assertRaisesRegex(ValidationError, "下阶段失败"):
            worker.run_attempt()
        state = document(self.root / "state.json")
        self.assertEqual(state["checkpoint"]["completed"], 2)
        next_try = StereoAttempt(self.root, state)
        self.assertEqual(next_try.run_attempt(), 2)
        self.assertEqual(next_try.calls, [(2, 4), (4, 5), (5, 6)])

    def test_incomplete_stage_and_links_outside_pair_never_become_checkpoints(self):
        for reason in ("truncated", "external"):
            with self.subTest(reason=reason):
                worker = StereoAttempt(self.root, self.state.copy())
                invoke = worker.command

                def corrupt(*args):
                    invoke(*args)
                    pair = worker.work / "pair"
                    if reason == "truncated":
                        (pair / "run-L.tif").write_bytes(b"II*\0")
                    else:
                        (pair / "external").symlink_to(self.root / "state.json")

                atomic_json(self.root / "state.json", worker.state)
                worker.command = corrupt
                with self.assertRaises(ValidationError):
                    worker.run_attempt()
                self.assertIsNone(worker.state.get("checkpoint"))

    def test_bad_hash_changed_input_parent_or_window_restarts_cleanly(self):
        for reason in ("input", "window", "file", "parent", "manifest", "pointer"):
            with self.subTest(reason=reason):
                run = self.root / reason
                run.mkdir()
                worker = StereoAttempt(run, self.state.copy(), pause=1)
                with self.assertRaises(Stop):
                    worker.run_attempt()
                state = document(run / "state.json")
                args = ["left", "right", "pair/run"]
                if reason == "input":
                    state["input_hashes"]["left"] = "changed"
                if reason == "window":
                    args = ["--left-image-crop-win", "10", "10", "500", "500", *args]
                if reason == "parent":
                    state["completed"][0]["files"] = ["other"]
                if reason == "file":
                    folder = run / "checkpoints/stereo" / state["checkpoint"]["id"]
                    (folder / "0").write_bytes(b"II*\0xxxx")
                if reason == "manifest":
                    folder = run / "checkpoints/stereo" / state["checkpoint"]["id"]
                    (folder / "index.json").write_text('{"partial":')
                if reason == "pointer":
                    state["checkpoint"]["id"] = "../other-run"
                next_try = StereoAttempt(run, state)
                self.assertEqual(next_try.run_attempt(parameters=args), 0)
                self.assertEqual(next_try.calls[0], (0, 1))
                self.assertIn("校验失败", next_try.messages[0])


@unittest.skipUnless(PREFIX and AVAILABLE, "需要 GDAL 科研环境和区域依赖")
class MosaicTests(unittest.TestCase):
    def test_mosaic_real_pause_corrupt_tile_resume_and_atomic_publication(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        service, tid, ids = prepare(root, PREFIX)
        jobs = service.production
        opts = dict(mode="mosaic", image_ids=ids, resolution_m=0.5, confirm_ortho=True)
        plan = jobs.plan(tid, opts)
        self.assertTrue(plan["runnable"], plan["blockers"])

        def launch(run, state, *_):
            # 确定性地在 GDAL 命令启动时请求暂停，再模拟重试验收前进程中断。
            atomic_json(run / "state.json", state)
            worker = Worker(run, (), state["hash"])
            invoke = worker.command

            def command(*args):
                if state["attempt"] == 1:
                    jobs.control(tid, run.name, "pause")
                invoke(*args)
                raise Stop("pause")

            worker.command = command
            worker.run_pipeline()

        with patch.object(jobs, "_launch", launch):
            rid = jobs.start(tid, {"options": opts, "hash": plan["hash"]})["id"]
            paused = jobs.detail(tid, rid)
            self.assertEqual(paused["status"], "paused", paused["error"])
            self.assertEqual(paused["checkpoint"]["completed"], 1)
            self.assertEqual(paused["completed"], [])
            # 旧状态文件没有进度字段。新建进程仍可挨块校验，不能把进度当作复用依据。
            path = Path(paused["directory"]).parent / "state.json"
            state = document(path)
            state.pop("checkpoint")
            atomic_json(path, state)
            self.assertIsNone(jobs.detail(tid, rid)["checkpoint"])
            jobs.control(tid, rid, "resume")
            paused = jobs.detail(tid, rid)
            self.assertEqual(paused["status"], "paused", paused["error"])
            cp = paused["checkpoint"]
            self.assertEqual(cp["reused"], 1)
            self.assertEqual(cp["completed"], cp["total"])
            self.assertGreater(cp["total"], 2)
            results = Path(paused["directory"])
            self.assertEqual(list(results.iterdir()), [])
            folder = results.parent / "checkpoints/mosaic"
            tiles = sorted(folder.rglob("*.blk"))
            self.assertEqual(len(tiles), cp["total"])
            tiles[0].write_bytes(tiles[1].read_bytes())
            tiles[-1].write_bytes(b"incomplete")
            atomic_json(path, {**document(path), "checkpoint": ["broken"]})
            self.assertIsNone(jobs.detail(tid, rid)["checkpoint"])

        jobs.control(tid, rid, "resume")
        done = wait_for(jobs, tid, rid, timeout=30)
        self.assertEqual(done["status"], "succeeded", done["error"])
        stats = done["completed"][0]["result"]["raster"]
        self.assertEqual(stats["reused_tiles"], cp["total"] - 2)
        self.assertEqual(stats["valid_pixels"] + stats["overlap_pixels"], sum(stats["input_pixels"]))
        self.assertIsNone(done["checkpoint"])
        self.assertFalse(folder.exists())
        # 对比不经中断的另一次运行，包括逐像元覆盖次数。
        fresh = jobs.start(tid, {"options": opts, "hash": plan["hash"]})
        fresh = wait_for(jobs, tid, fresh["id"], timeout=30)
        self.assertEqual(fresh["status"], "succeeded", fresh["error"])
        self.assertEqual(fresh["completed"][0]["result"]["raster"], {**stats, "reused_tiles": 0})
        check = """from osgeo import gdal
import sys, pathlib, hashlib
gdal.UseExceptions()
for name in ['DOM.tif', 'coverage-count.tif', 'mosaic-contributors.tif']:
    image = gdal.Open(str(pathlib.Path(sys.argv[1]) / 'mosaic' / name))
    print(hashlib.sha256(image.ReadRaster()).hexdigest())
"""
        self.assertEqual(
            run_gdal(root, PREFIX, check, done["directory"]),
            run_gdal(root, PREFIX, check, fresh["directory"]),
        )


if __name__ == "__main__":
    unittest.main()
