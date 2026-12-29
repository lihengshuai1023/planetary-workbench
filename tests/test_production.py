"""月球实算的边界、输入、任务隔离与中断恢复。纯 Python 夹具不作科学验收。"""

import hashlib
import io
import math
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

from planetary_workbench import PRODUCTION_VERSION, __version__
from planetary_workbench.auditstate import atomic_json, fingerprint
from planetary_workbench.domain import ConflictError, ValidationError, rectangle
from planetary_workbench.labels import parse_label
from planetary_workbench.production import ACTIVE, _height_parent, _height_sample, locked, read_status, summary
from planetary_workbench.production_grid import (
    interpolation_grid,
    make_grid,
    projection,
)
from planetary_workbench.production_inputs import describe_camera, shadow_kernels
from planetary_workbench.production_plan import build_steps, options
from planetary_workbench.production_worker import progress_activity, progress_label
from planetary_workbench.service import WorkbenchService

BOUNDS = {"west": 8, "east": 9.5, "south": -89.331, "north": -89.316}


def shadow(path, product="M013142801SE", *, raw=True, lines=8, fields=""):
    samples = 3144 if raw else 3072
    gains = "\n".join(f"GainCh{i} = 1" for i in range(6))
    pvl = f"""Object = IsisCube
Object = Core
StartByte = 4097
Format = BandSequential
Group = Dimensions
Samples = {samples}
Lines = {lines}
Bands = 1
End_Group
Group = Pixels
Type = {"UnsignedByte" if raw else "Real"}
End_Group
End_Object
Group = Instrument
InstrumentId = ShadowCam
TargetName = MOON
StartTime = 2023-01-04T01:54:42.100350Z
StopTime = 2023-01-04T01:55:05.847371Z
{gains}
End_Group
Group = Archive
ProducerId = KPLO_SHADOWCAM_TEAM
PDSIdentifier = {product}
{fields}
End_Group
End_Object
End
"""
    path.write_bytes(pvl.encode().ljust(4096, b" ") + bytes(samples * lines * (1 if raw else 4)))
    return path


def nac(path, product="M117027072RE", *, edr=True, flag=""):
    pixels = bytes(256 * 128)
    pvl = f"""PDS_VERSION_ID = PDS3
DATA_SET_ID = LRO-L-LROC-2-EDR-V1.0
INSTRUMENT_HOST_ID = LRO
INSTRUMENT_ID = LROC
TARGET_NAME = MOON
PRODUCT_ID = {product}
START_TIME = 2010-01-01T23:16:45.646
STOP_TIME = 2010-01-01T23:17:19.472
PRODUCT_TYPE = {"EDR" if edr else "CDR"}
RECORD_BYTES = 256
FILE_RECORDS = 132
^IMAGE = 5
{flag}
OBJECT = IMAGE
LINES = 128
LINE_SAMPLES = 256
SAMPLE_BITS = 8
MD5_CHECKSUM = "{hashlib.md5(pixels, usedforsecurity=False).hexdigest()}"
END_OBJECT = IMAGE
END
"""
    path.write_bytes(pvl.encode().ljust(1024, b" ") + pixels)
    return path


def wait_for(job, tid, rid, *, terminal=True, timeout=12):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        state = job.detail(tid, rid)
        if terminal and state["status"] not in ACTIVE:
            # 这些临时库随后就会清理。计算与成果加入各有一个进程，等后者释放库后再读终态。
            if state.get("auto_register"):
                with locked(job.store.data_dir / "workflow-follow.lock", grace=10):
                    state = job.detail(tid, rid)
                    if state["auto_register"]["active"]:
                        raise AssertionError("登记进程已退出，但本次结果仍未确认")
            return state
        if not terminal and "shadowcam2isis" in (state.get("activity") or ""):
            return state
        time.sleep(0.05)
    raise AssertionError(f"后台任务超时 {state['status']} {state.get('error')}")


class RunMenuTests(unittest.TestCase):
    def test_height_menu_sampling_hint_from_current_or_legacy_snapshot(self):
        source = dict(id="1" * 32, hash="d" * 64)
        laser = dict(collection="survey", reviewed="partition", source="source", sha256="hash",
                     purpose="tune", frame="ME", orbit_version="id", n=15, orbits=2)
        snap = dict(task_id="task", revision=2, steps=[{"kind": "height_check"}],
                    upstream=source, options=dict(mode="height_check", parent_id=source["id"], diameter_m=0),
                    laser=laser, algorithm={"height_residuals.py": "previous"})
        tag = _height_sample(snap)
        self.assertEqual(tag["height_diameter"], 0)
        self.assertEqual(_height_sample(dict(snap, options={"diameter_m": 0.0})), tag)
        for item in (dict(options={"diameter_m": 5}), dict(laser=dict(laser, comparison_only=True)),
                     dict(algorithm={"height_residuals.py": "current"}), dict(laser=dict(laser, reviewed="other"))):
            self.assertNotEqual(_height_sample({**snap, **item})["height_sampling"], tag["height_sampling"])
        def by_kind(kind):
            return _height_sample(dict(snap, laser=dict(laser, kind=kind)))["height_sampling"]
        self.assertNotEqual(by_kind("csv"), by_kind("rdr"))
        for diameter in (None, True, -1, math.nan, "5", 201):
            self.assertFalse(_height_sample(dict(snap, options={"diameter_m": diameter})))
        with tempfile.TemporaryDirectory() as folder:
            run = Path(folder) / "task" / ("3" * 32)
            run.mkdir(parents=True)
            state = dict(task_id="task", id=run.name, revision=2, completed=snap["steps"],
                         count=1, hash=fingerprint(snap))
            now, old, stale = {}, {}, {}
            _height_parent(run, dict(state, height_parent=source, **tag), now)
            self.assertEqual(now, dict(tag, height_sampling_source="snapshot"))
            atomic_json(run / "snapshot.json", snap)
            _height_parent(run, state, old)
            self.assertEqual(old, dict(tag, height_sampling_source="snapshot"))
            for diameter in (0, 5, None, False, "0", 201):
                menu = {}
                step = dict(kind="height_check", result={"validation":{"diameter_m":diameter}})
                _height_parent(run, dict(state, completed=[step]), menu)
                if diameter is False or diameter != 0:
                    self.assertEqual(menu, {"height_sampling_source":"conflict"})
                else:
                    self.assertEqual(menu, dict(tag, height_sampling_source="matched"))
            _height_parent(run, dict(state, height_parent=source, hash="stale"), stale)
            self.assertFalse(stale)

    def test_validated_height_source_remains_a_display_hint_only(self):
        source = dict(id="1" * 32, hash="c" * 64)
        with tempfile.TemporaryDirectory() as folder:
            run = Path(folder) / "task" / ("2" * 32)
            run.mkdir(parents=True)
            snap = dict(task_id="task", revision=2, steps=[{"kind": "height_check"}],
                        upstream=source, options=dict(mode="height_check", parent_id=source["id"]))
            state = dict(task_id="task", id=run.name, revision=2, completed=snap["steps"],
                         count=1, hash=fingerprint(snap))
            self.assertIsNone(_height_parent(run, state))
            atomic_json(run / "snapshot.json", snap)
            expected = (source["id"], source["hash"])
            self.assertEqual(_height_parent(run, state), expected)
            self.assertIsNone(_height_parent(run, dict(state, completed=[{"kind": "dem"}])))
            snap["options"]["parent_id"] = "4" * 32
            atomic_json(run / "snapshot.json", snap)
            self.assertIsNone(_height_parent(run, state))
            self.assertIsNone(_height_parent(run, dict(state, hash=fingerprint(snap))))
            # 新状态不依赖逐份打开快照。对照本身由结果模块独立核验真实来源。
            self.assertEqual(_height_parent(run, dict(state, height_parent=source)), expected)
            for bad in ([], dict(source, id=run.name), dict(source, hash="bad"), dict(source, id=1)):
                self.assertIsNone(_height_parent(run, dict(state, height_parent=bad)))

    def test_method_in_old_runs_without_opening_the_snapshot(self):
        def stereo(algorithm, alignment):
            return dict(kind="stereo", result=dict(algorithm=algorithm, alignment=alignment))

        bm = stereo("asp_bm", "affineepipolar")
        mgm = stereo("asp_mgm", "local_epipolar")
        self.assertEqual(summary(dict(completed=[bm]))["matching"], "asp_bm")
        self.assertEqual(summary(dict(completed=[mgm]))["matching"], "local_mgm")
        self.assertEqual(summary(dict(completed=[stereo("asp_mgm", "none")]))["matching"], "map_mgm")
        self.assertEqual(summary(dict(completed=[], matching="asp_mgm"))["matching"], "asp_mgm")
        self.assertNotIn("relative_adjustment",summary(dict(completed=[bm])))
        for enabled in (True,False):
            current=dict(bm,result=dict(bm["result"],relative_adjustment=enabled))
            self.assertIs(summary(dict(completed=[current],matching="asp_bm"))["relative_adjustment"],enabled)
            self.assertIs(summary(dict(completed=[current]))["relative_adjustment"],enabled)
            self.assertNotIn("relative_adjustment",summary(dict(completed=[current,mgm])))
        stale=dict(bm,result=dict(bm["result"],relative_adjustment=1))
        self.assertNotIn("relative_adjustment",summary(dict(completed=[stale])))
        for steps in ([], [bm,mgm], [dict(kind="trial",result=bm["result"])],
                      [dict(kind="stereo")], [stereo("invalid", "none")]):
            self.assertNotIn("matching", summary(dict(completed=steps)))


class GridTests(unittest.TestCase):
    def test_polar_grid_matches_camera_location_and_tap(self):
        region = rectangle(BOUNDS)
        grid = make_grid(region, 2)
        self.assertEqual(grid["width"], 301)
        self.assertEqual(grid["height"], 266)
        self.assertEqual(grid["extent"], [2822, 20008, 3424, 20540])
        self.assertEqual(grid["radius_m"], 1737400)
        larger = interpolation_grid(grid)
        self.assertEqual(larger["extent"], [2814, 20000, 3432, 20548])
        self.assertEqual(larger["mask"], grid["mask"])
        self.assertGreater(len(grid["mask"]["coordinates"][0][0]), 5)

    def test_polar_orientation_and_equator(self):
        for sign in (-1, 1):
            _, _, _, project = projection(dict(BOUNDS, south=85 * sign, north=86 * sign))
            self.assertGreater(project(90, 85 * sign)[0], 0)
            self.assertGreater(project(0, 85 * sign)[1] * -sign, 0)
        _, _, _, project = projection({"west": 5, "east": 15, "south": -1, "north": 1})
        self.assertEqual(project(10, 0), [0, 0])
        self.assertAlmostEqual(project(11, 0)[0], math.radians(1) * 1737400)

    def test_invalid_unbounded_or_ambiguous_grid(self):
        with self.assertRaises(ValidationError):
            make_grid(None, 2)
        for size in (-1, 0, True, math.nan, math.inf, 0.32123, 1001, "2", None):
            with self.subTest(size=size), self.assertRaises(ValidationError):
                make_grid(rectangle(BOUNDS), size)
        with self.assertRaises(ValidationError):
            make_grid(rectangle({"west": 0, "east": 45, "south": -15, "north": 15}), 1)
        bounds = {"west": -155, "east": 157, "south": -80, "north": -75}
        ambiguous = rectangle(bounds)
        ambiguous["geometry"]["coordinates"][0].insert(1, [0, -78])
        with self.assertRaisesRegex(ValidationError, "跨越半周"):
            make_grid(ambiguous, 400)
        with self.assertRaisesRegex(ValidationError, "无法统一投影"):
            make_grid(rectangle(bounds | {"north": -59}), 400)

    def test_legacy_high_latitude_rectangle_preserves_the_312_degree_sector(self):
        region = rectangle({"west": -155, "east": 157, "south": -80, "north": -75})
        grid = make_grid(region, 400)
        self.assertEqual(grid, make_grid(region | {"kind": "rectangle"}, 400))
        # 独立按极地立体投影圆环扇区的解析面积核对，不能取互补的 48°。
        ((ring,),) = grid["mask"]["coordinates"]
        area = abs(math.fsum(x*v - y*u for (x,y),(u,v) in zip(ring, ring[1:]))) / 2
        outer, inner = (2 * 1737400 * math.tan(math.radians(angle)/2) for angle in (15, 10))
        expected = math.radians(312) * (outer**2 - inner**2) / 2
        self.assertAlmostEqual(area / expected, 1, delta=0.0001)

    def test_projection_matches_independent_proj(self):
        try:
            from pyproj import CRS, Transformer
        except ImportError:
            self.skipTest("需 pyproj")
        for lat in (-89, 10, 82):
            _, _, wkt, project = projection({"west": 8, "east": 10, "south": lat, "north": lat + 0.1})
            crs = CRS.from_wkt(wkt)
            forward = Transformer.from_crs(crs.geodetic_crs, crs, always_xy=True)
            self.assertLess(math.dist(project(8.55, lat + 0.04), forward.transform(8.55, lat + 0.04)), 1e-6)


class Inputs(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_isis_keyword_with_optical_slash(self):
        entries, _, _ = parse_label(
            io.BytesIO(b"Object = NaifKeywords\nINS-155151_F/RATIO = 3.605\nEnd_Object\nEnd\n")
        )
        self.assertEqual(entries[0]["key"], "INS-155151_F/RATIO")

    def test_shadowcam_two_levels_can_share_identifier(self):
        raw = shadow(self.root / "renamed.cub")
        calibrated = shadow(self.root / "cal.cub", raw=False)
        self.assertEqual(describe_camera(raw)["level"], "edr")
        with self.assertRaisesRegex(ValidationError, "确认"):
            describe_camera(calibrated)
        self.assertEqual(describe_camera(calibrated, declared=True)["level"], "calibrated")

    def test_reject_unsafe_missing_and_invalid_labels(self):
        p = self.root / "M013142801SE.cub"
        for flags in [
            "DQIUncalibratable = true",
            "^Core = external.cub",
            "Group = Mapping\nMap = True\nEnd_Group",
        ]:
            with self.subTest(flags=flags), self.assertRaises(ValidationError):
                describe_camera(shadow(p, fields=flags))
        with self.assertRaises(ValidationError):
            describe_camera(shadow(p, lines=1))
        for replace in [(b"MOON", b"MARS"), (b"3144", b"3072"), (b"UnsignedByte", b"Real        ")]:
            shadow(p)
            p.write_bytes(p.read_bytes().replace(*replace))
            with self.assertRaises(ValidationError):
                describe_camera(p, declared=True)
        shadow(p)
        p.write_bytes(p.read_bytes()[:-1])
        with self.assertRaises(ValidationError):
            describe_camera(p)

    def test_nac_edr_and_detached_and_cdr(self):
        p = self.root / "x.IMG"
        r = describe_camera(nac(p))
        self.assertEqual(
            (r["instrument"], r["observation"], r["pixel_offset"]), ("NACR", "M117027072", 1024)
        )
        with self.assertRaisesRegex(ValidationError, "CDR"):
            describe_camera(nac(p, edr=False))
        with self.assertRaises(ValidationError):
            describe_camera(nac(p, flag="^TABLE = external.tab"))
        nac(p)
        p.write_bytes(p.read_bytes().replace(b"^IMAGE = 5", b'^IMAGE = "x.img"'))
        with self.assertRaises(ValidationError):
            describe_camera(p)

    def test_kernel_pair_requires_full_day_envelope_and_records_version(self):
        image = describe_camera(shadow(self.root / "raw.cub"))
        base = self.root / "kplo" / "kernels"
        for kind in ("ck", "spk"):
            (base / kind).mkdir(parents=True)
        for v in ("v01", "v03"):
            (base / "ck" / f"kplo_sc_20230101_20230201_{v}.bc").write_bytes(b"dummy")
        self.assertEqual(shadow_kernels(self.root, image), {})
        (base / "spk" / "kplo_d_20230101_20230104_v02.bsp").write_bytes(b"dummy")
        self.assertEqual(shadow_kernels(self.root, image), {})
        (base / "spk" / "kplo_d_20230104_20230105_v01.bsp").write_bytes(b"dummy")
        self.assertTrue(shadow_kernels(self.root, image)["ck"]["path"].endswith("v03.bc"))
        moved = self.root / "相机和轨道 (A+B)"
        moved.mkdir()
        (self.root / "kplo").rename(moved / "kplo")
        self.assertTrue(shadow_kernels(moved, image)["ck"]["path"].endswith("v03.bc"))


class PlansAndRuns(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "temporary database"
        self.service = WorkbenchService(self.path)
        self.jobs = self.service.production
        self.task = self.service.store.create_task({"name": "实算隔离"})
        self.tid = self.task["id"]
        self.data = self.root / "testdata"
        self.prefix = self.root / "fake-prefix"
        self.bin = self.prefix / "bin"
        self.bin.mkdir(parents=True)
        for part in ("kplo", "lro"):
            (self.data / part / "calibration").mkdir(parents=True)
        self.service.dependencies.configure({"prefix": str(self.prefix), "isisdata": str(self.data)})
        for name in ("python", "shadowcam2isis", "shadowcamcal", "lronac2isis", "lronaccal", "lronacecho"):
            self.tool(name, "raise SystemExit(1)")
        self.file = shadow(self.root / "路径 + 空格.cub")
        self.pid = self.add_input(self.file)
        self.opts = {"mode": "calibrate", "image_ids": [self.pid]}

    def tool(self, name, code):
        script = self.bin / name
        script.write_text("#!" + sys.executable + "\nfrom pathlib import Path\n" + code + "\n")
        script.chmod(0o755)

    def fixtures(self, delay=0.1):
        # 刻意不调用真实科研工具，仅验证命令、隔离、发布与恢复协议。
        self.tool(
            "shadowcam2isis",
            f"""import time,shutil
time.sleep({delay})
shutil.copyfile('raw.cub','imported.cub')""",
        )
        self.tool(
            "shadowcamcal",
            r"""content=Path('imported.cub').read_bytes()
label=content[:4096].replace(b'UnsignedByte',b'Real        ').replace(b'3144',b'3072')
Path('calibrated.cub').write_bytes(label+bytes(4*3072*8))""",
        )
        self.tool(
            "python", r"""Path('validated.json').write_text('{"valid_pixels":8,"width":3072,"height":8}')"""
        )

    def add_input(self, path):
        self.service.catalog.import_path(self.tid, str(path))
        return next(i for i in self.service.catalog.references(self.tid) if i["path"] == str(path))["id"]

    def payload(self, opts=None):
        opts = opts or self.opts
        p = self.jobs.plan(self.tid, opts)
        self.assertTrue(p["runnable"], p["blockers"])
        return {"options": opts, "hash": p["hash"]}

    def test_shadowcam_calibration_redirects_without_unusable_confirmation(self):
        key = self.add_input(shadow(self.root / "M013142801SC.cub", raw=False))
        with self.assertRaisesRegex(ValidationError, "改选相机初始化"):
            self.jobs.plan(self.tid, self.opts | {"image_ids":[key]})
        with self.assertRaisesRegex(ValidationError, "请确认该 ShadowCam"):
            self.jobs.plan(self.tid, {"mode":"camera", "image_ids":[key]})

    def test_no_arbitrary_paths_or_commands(self):
        for extra in (
            {"cmd": "anything"},
            {"prefix": "/tmp"},
            {"image_ids": ["/tmp/image.cub"]},
            {"image_ids": [self.pid, self.pid]},
            {"execution": True},
            {"mode": "jigsaw"},
            {"image_ids": [{}]},
            {"mode": "dem", "resolution_m": 2},
        ):
            with self.subTest(extra=extra), self.assertRaises(ValidationError):
                self.jobs.plan(self.tid, self.opts | extra)
        with self.assertRaises(ValidationError):
            self.jobs.start(self.tid, {"options": self.opts})
        self.assertEqual(self.jobs.list(self.tid)["items"], [])

    def test_reference_and_projection_require_saved_configuration(self):
        for mode in ("geometry", "dom", "ortho"):
            with self.assertRaisesRegex(ValidationError, "研究区"):
                self.jobs.plan(self.tid, self.opts | {"mode": mode, "resolution_m": 2})
        self.service.store.update_task(self.tid, {"task": {"name": "检查"}, "revision": 1, "bounds": BOUNDS})
        with self.assertRaisesRegex(ValidationError, "参考 DEM"):
            self.jobs.plan(self.tid, self.opts | {"mode": "ortho", "resolution_m": 2})

    def test_same_nac_observation_and_mixed_sensors_rejected(self):
        self.service.store.update_task(self.tid, {"task": {"name": "检查"}, "revision": 1, "bounds": BOUNDS})
        left = self.add_input(nac(self.root / "L.IMG", "M117027072LE"))
        right = self.add_input(nac(self.root / "R.IMG", "M117027072RE"))
        for pair in ([left, right], [left, self.pid]):
            with self.assertRaisesRegex(ValidationError, "不同观测"):
                self.jobs.plan(self.tid, {"mode": "dem", "resolution_m": 3, "image_ids": pair})

    def test_mismatched_windows_are_rejected(self):
        opts = {"mode": "stereo_dom", "resolution_m": 2, "dem_resolution_m": 4, "image_ids": ["x", "y"]}
        for windows in (
            [],
            [[0, 2, 800, 800]],
            [[0, 0, 1, 1]] * 2,
            [[0, 0, -1, 500]] * 2,
            [[True, 2, 512, 512]] * 2,
        ):
            with self.subTest(windows=windows), self.assertRaises(ValidationError):
                options(opts | {"windows": windows})

    def test_matching_mode_selects_fixed_local_tool(self):
        raw = {"image_ids": ["left", "right"], "mode": "dem", "resolution_m": 5}
        items = [{"level": "calibrated", "attached_camera": True, "product_id": s} for s in raw["image_ids"]]
        self.assertEqual(options(raw)["matching"], "asp_bm")
        for value, tool in (("asp_bm", "stereo"), ("asp_mgm", "parallel_stereo")):
            opts = options(raw | {"matching": value})
            self.assertEqual(
                build_steps("dem", items, opts["matching"])[2]["tools"], ["campt", tool, "python"]
            )
        for value in ("", None, ["asp_mgm"], "asp_mgm --processes 20"):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                options(raw | {"matching": value})

    def test_graph_has_explicit_and_distinct_terrain_paths(self):
        items = [{"sensor": "nac", "level": "calibrated", "attached_camera": True, "product_id": "ID"}] * 2
        stereo = build_steps("stereo_dom", items)
        self.assertEqual(
            [s["id"] for s in stereo],
            ["camera-01", "camera-02", "stereo", "dem", "ortho-01", "ortho-02", "mosaic"],
        )
        self.assertEqual(stereo[-1]["dependencies"], ["ortho-01", "ortho-02"])
        self.assertEqual(stereo[4]["dependencies"], ["camera-01", "dem"])
        ref = build_steps("dom", items)
        self.assertNotIn("dem", [s["id"] for s in ref])
        self.assertEqual(ref[3]["dependencies"], ["camera-01", "reference"])
        self.assertNotIn("spiceinit", ref[2]["tools"])

    def test_unavailable_kernels_do_not_block_standalone_calibration(self):
        pid = self.add_input(nac(self.root / "L.IMG"))
        plan = self.jobs.plan(self.tid, {"mode": "camera", "image_ids": [pid]})
        self.assertFalse(plan["runnable"])
        self.assertIn("ck", "".join(plan["blockers"]))
        self.assertTrue(self.jobs.plan(self.tid, self.opts | {"image_ids": [pid]})["runnable"])

    def test_changed_tool_or_task_reject_old_hash(self):
        payload = self.payload()
        self.tool("shadowcamcal", "raise SystemExit(12)")
        with self.assertRaises(ConflictError):
            self.jobs.start(self.tid, payload)
        payload = self.payload()
        self.service.store.update_task(self.tid, {"task": {"name": "新版"}, "revision": 1, "bounds": BOUNDS})
        with self.assertRaises(ConflictError):
            self.jobs.start(self.tid, payload)
        self.assertEqual(self.jobs.list(self.tid)["items"], [])

    def test_frozen_calibration_inputs_are_mission_specific(self):
        file = self.data / "kplo" / "calibration" / "radiance.csv"
        file.write_text("1")
        payload = self.payload()
        (self.data / "lro" / "calibration" / "nac.cub").write_bytes(b"unrelated")
        self.assertEqual(self.payload(), payload)
        file.write_text("2.5")
        with self.assertRaises(ConflictError):
            self.jobs.start(self.tid, payload)

    def test_no_cross_task_input_or_output_access(self):
        other = self.service.store.create_task({"name": "另一任务"})["id"]
        with self.assertRaises(ValidationError):
            self.jobs.plan(other, self.opts)
        for bad in ("..", "../jobs", "", None, "A" * 32):
            with self.assertRaises(KeyError):
                self.jobs.detail(self.tid, bad)

    def test_path_relocation_or_changed_input_rejected(self):
        payload = self.payload()
        original = self.file.rename(self.root / "old.cub")
        self.file.symlink_to(original)
        with self.assertRaises(ValidationError):
            self.jobs.start(self.tid, payload)

    def test_worker_rejects_bad_edr_digest_before_tool(self):
        raw = nac(self.root / "img.IMG")
        with raw.open("r+b") as f:
            f.seek(-1, 2)
            f.write(b"x")
        pid = self.add_input(raw)
        run = self.jobs.start(self.tid, self.payload(self.opts | {"image_ids": [pid]}))
        state = wait_for(self.jobs, self.tid, run["id"])
        self.assertEqual(state["status"], "failed")
        self.assertIn("MD5", state["error"])
        self.assertNotIn("lronac2isis", state["log_tail"])

    def test_tool_failure_does_not_publish(self):
        run = self.jobs.start(self.tid, self.payload())
        state = wait_for(self.jobs, self.tid, run["id"])
        self.assertEqual(state["status"], "failed")
        self.assertIn("shadowcam2isis", state["error"])
        self.assertFalse(state["completed"])
        self.assertFalse(list(Path(state["directory"]).iterdir()))

    def test_batch_17_inputs_keep_order_and_shared_digest(self):
        self.fixtures(delay=0)
        ids=[self.pid]
        for i in range(1,17):
            product=f"M{13142801+i:09d}SE"
            ids.append(self.add_input(shadow(self.root/(product+".cub"),product)))
        opts=dict(self.opts,image_ids=ids,batch_size=7)
        plan=self.jobs.plan(self.tid,opts)["snapshot"]
        self.assertEqual([s["batch"] for s in plan["steps"]],[1]*7+[2]*7+[3]*3)
        self.assertEqual(options(dict(self.opts,image_ids=ids))["batch_size"],12)
        run=self.jobs.start(self.tid,self.payload(opts))
        result=wait_for(self.jobs,self.tid,run["id"],timeout=40)
        self.assertEqual(result["status"],"succeeded",result["error"])
        self.assertEqual(result["invalid_steps"],{})
        self.assertEqual([s["id"] for s in result["completed"]],[f"calibrate-{k:02d}" for k in range(1,18)])
        digests={s["inputs"]["group_sha256"] for s in result["completed"]}
        self.assertEqual(len(digests),1)
        self.assertEqual(len(result["input_hashes"]),17)
        reopened=WorkbenchService(self.path)
        self.assertEqual(reopened.production.detail(self.tid,run["id"])["invalid_steps"],{})

    def test_success_digest_registration_and_replaced_product(self):
        self.fixtures()
        before = self.file.read_bytes()
        run = self.jobs.start(self.tid, self.payload())
        state = wait_for(self.jobs, self.tid, run["id"])
        self.assertEqual(state["status"], "succeeded", state["error"])
        self.assertEqual(state["invalid_steps"], {})
        self.assertEqual(state["quality_status"], "not_evaluated")
        self.assertEqual(self.file.read_bytes(), before)
        step = state["completed"][0]
        art = step["files"][0]
        self.assertEqual(step["inputs"][self.pid], hashlib.sha256(before).hexdigest())
        p = Path(state["directory"]) / step["id"] / art["name"]
        self.assertEqual(art["sha256"], hashlib.sha256(p.read_bytes()).hexdigest())
        result = self.jobs.register(self.tid, run["id"], step["id"])
        self.assertFalse(self.service.catalog.detail(self.tid, result["product_id"])["selected"])
        other = self.service.store.create_task({"name": "其他任务"})["id"]
        with self.assertRaises(KeyError):
            self.jobs.detail(other, run["id"])
        with self.assertRaises(ConflictError):
            self.jobs.control(self.tid, run["id"], "resume")
        p.write_bytes(b"changed")
        self.assertIn(step["id"], self.jobs.detail(self.tid, run["id"])["invalid_steps"])
        with self.assertRaises(ValidationError):
            self.jobs.register(self.tid, run["id"], step["id"])

    def test_replaced_file_same_size_and_time_is_not_accepted_as_original(self):
        self.fixtures()
        run = self.jobs.start(self.tid, self.payload())
        state = wait_for(self.jobs, self.tid, run["id"])
        step = state["completed"][0]
        entry = step["files"][0]
        path = Path(state["directory"]) / step["id"] / entry["name"]
        saved = path.stat()
        # Even a byte-identical copy is a different object. Do not claim changed
        # image content, automatically approve it, or propagate that result.
        copy = path.with_name("replacement")
        copy.write_bytes(path.read_bytes())
        os.utime(copy, ns=(saved.st_atime_ns, saved.st_mtime_ns))
        copy.replace(path)
        issue = self.jobs.detail(self.tid, run["id"])["invalid_steps"][step["id"]]
        self.assertIn("文件标识或状态时间", issue)
        self.assertIn("原任务库", issue)
        self.assertNotIn("重新运行", issue)
        with self.assertRaises(ValidationError):
            self.jobs.register(self.tid, run["id"], step["id"])

    def test_damaged_step_report_does_not_invalidate_independent_products(self):
        self.fixtures()
        other = self.add_input(shadow(self.root / "other.cub", product="M013142802SE"))
        run = self.jobs.start(self.tid, self.payload(self.opts | {"image_ids": [self.pid, other]}))
        state = wait_for(self.jobs, self.tid, run["id"])
        self.assertEqual(state["status"], "succeeded", state["error"])
        folder = Path(state["directory"]) / "calibrate-01"
        atomic_json(folder / "step.json", dict(state["completed"][0], label="changed"))
        self.assertEqual(list(self.jobs.detail(self.tid, run["id"])["invalid_steps"]), ["calibrate-01"])
        with self.assertRaises(ValidationError):
            self.jobs.register(self.tid, run["id"], "calibrate-01")
        self.assertFalse(self.jobs.register(self.tid, run["id"], "calibrate-02")["errors"])

    def test_lock_cancellation_and_shutdown_without_other_tasks(self):
        self.fixtures(20)
        run = self.jobs.start(self.tid, self.payload())
        with self.assertRaises(ConflictError):
            self.jobs.start(self.tid, self.payload())
        wait_for(self.jobs, self.tid, run["id"], terminal=False)
        reopened = WorkbenchService(self.path).production
        self.assertEqual(reopened.list(self.tid)["items"][0]["status"], "running")
        reopened.control(self.tid, run["id"], "cancel")
        end = wait_for(reopened, self.tid, run["id"])
        self.assertEqual(end["status"], "cancelled")
        self.assertFalse(end["completed"])
        self.assertFalse(list(Path(end["directory"]).iterdir()))
        self.assertFalse(list(Path(end["directory"]).parent.glob("working-*")))

    def test_cancel_stops_a_tile_in_its_own_process_group(self):
        marker = self.root / "started"
        late = self.root / "still_running"
        code = f"""import time,signal
from pathlib import Path
signal.signal(signal.SIGTERM,signal.SIG_IGN)
Path({str(marker)!r}).touch()
time.sleep(1.4)
Path({str(late)!r}).touch()
"""
        self.tool(
            "shadowcam2isis",
            f"""import subprocess,sys
subprocess.run([sys.executable,"-c",{code!r}],process_group=0,check=True)""",
        )
        run = self.jobs.start(self.tid, self.payload())
        deadline = time.monotonic() + 8
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.03)
        self.assertTrue(marker.exists())
        self.jobs.control(self.tid, run["id"], "cancel")
        end = wait_for(self.jobs, self.tid, run["id"])
        self.assertEqual(end["status"], "cancelled")
        time.sleep(1.5)
        self.assertFalse(late.exists())

    def test_progress_does_not_repeat_stage_while_preserving_substeps(self):
        label = "立体匹配与三角交会 · parallel_stereo · 2/5 · 密集匹配"
        self.assertEqual(progress_activity(label, "密集匹配 · 已完成 3/4 块"), label + " · 已完成 3/4 块")
        self.assertEqual(progress_activity(label, "密集匹配"), label)
        self.assertEqual(progress_activity(label, "低分辨率匹配"), label + " · 低分辨率匹配")

    def test_only_known_progress_markers_are_exposed(self):
        self.assertEqual(
            progress_label("stereo", "Stage 1 --> CORRELATION\nStage 4 --> FILTERING\n"), "视差过滤"
        )
        self.assertEqual(progress_label("stereo", "Stage 1 --> OTHER\n"), "")
        status = self.root / "pair" / "run-stereo-status.txt"
        status.parent.mkdir()
        status.write_text("# stage tiles count\nstereo_corr 5 9\n")
        self.assertIn("5/9", progress_label("parallel_stereo", "", self.root))
        for invalid in ("", "stereo_tri 10 1", "malformed 0 2", "stereo_pprc abc 2"):
            status.write_text(invalid)
            self.assertEqual(progress_label("parallel_stereo", "", self.root), "")

    def pause_run(self):
        self.fixtures(0.6)
        second = self.add_input(shadow(self.root / "another.cub", product="M013142802SE"))
        run = self.jobs.start(self.tid, self.payload(self.opts | {"image_ids": [self.pid, second]}))
        wait_for(self.jobs, self.tid, run["id"], terminal=False)
        self.jobs.control(self.tid, run["id"], "pause")
        row = self.jobs.list(self.tid)["items"][0]
        if row["status"] == "running":
            self.assertEqual(row["request"], "pause")
        paused = wait_for(self.jobs, self.tid, run["id"])
        self.assertEqual(paused["status"], "paused")
        self.assertNotIn("request", self.jobs.list(self.tid)["items"][0])
        self.assertEqual(len(paused["completed"]), 1)
        return paused

    def test_pause_resume_reopens_and_reuses_verified_step(self):
        paused = self.pause_run()
        self.assertEqual(paused["workbench_version"], __version__)
        self.assertEqual(paused["snapshot"]["version"], PRODUCTION_VERSION)
        reopened = WorkbenchService(self.path).production
        reopened.control(self.tid, paused["id"], "resume")
        end = wait_for(reopened, self.tid, paused["id"])
        self.assertEqual(end["status"], "succeeded", end.get("error"))
        self.assertEqual(end["attempt"], 2)
        self.assertEqual(len(end["completed"]), 2)
        self.assertEqual(paused["completed"][0], end["completed"][0])

    def test_resume_after_external_hardlink_removed_rechecks_all_bytes(self):
        alias = self.root / "archived.cub"
        alias.hardlink_to(self.file)
        paused = self.pause_run()
        original = Path(paused["directory"]).parent / "snapshot.json"
        frozen = original.read_bytes()
        alias.unlink()
        before = self.jobs.detail(self.tid, paused["id"])
        self.assertIn(paused["completed"][0]["id"], before["invalid_steps"])
        self.assertEqual(before["recheck_count"], 1)
        self.jobs.control(self.tid, paused["id"], "resume")
        end = wait_for(self.jobs, self.tid, paused["id"])
        self.assertEqual(end["status"], "succeeded", end.get("error"))
        self.assertEqual(end["invalid_steps"], {})
        self.assertEqual(end["completed"][0], paused["completed"][0])
        self.assertEqual(original.read_bytes(), frozen)
        self.assertEqual(end["hash"], paused["hash"])
        self.assertNotIn("recheck_pending", end)
        check = end["rechecked_inputs"]
        self.assertEqual(check["hashes"], {self.pid: hashlib.sha256(self.file.read_bytes()).hexdigest()})
        self.assertEqual(check["times"], {self.pid: self.file.stat().st_ctime_ns})
        alias.hardlink_to(self.file)
        detail = self.jobs.detail(self.tid, end["id"])
        self.assertIn(paused["completed"][0]["id"], detail["invalid_steps"])
        self.assertEqual(detail["recheck_count"], 1)
        self.jobs.control(self.tid, end["id"], "resume")
        checked = wait_for(self.jobs, self.tid, paused["id"])
        self.assertEqual(checked["status"], "succeeded", checked.get("error"))
        self.assertFalse(checked["invalid_steps"])
        self.assertEqual(checked["completed"], end["completed"])
        self.assertEqual(checked["rechecked_inputs"]["times"], {self.pid: self.file.stat().st_ctime_ns})
        with self.assertRaises(ConflictError):
            self.jobs.control(self.tid, end["id"], "resume")

    def test_resume_rejects_byte_change_even_with_restored_size_and_mtime(self):
        paused = self.pause_run()
        stat = self.file.stat()
        with self.file.open("r+b") as stream:
            stream.seek(-1, os.SEEK_END)
            stream.write(b"1")
        os.utime(self.file, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        self.jobs.control(self.tid, paused["id"], "resume")
        end = wait_for(self.jobs, self.tid, paused["id"])
        self.assertEqual(end["status"], "failed")
        self.assertIn("内容与原运行不一致", end["error"])
        self.assertNotIn("rechecked_inputs", end)
        self.assertTrue(end["invalid_steps"])
        self.assertEqual(end["completed"], paused["completed"])
        self.assertFalse((Path(paused["directory"]) / "calibrate-02").exists())

    def test_corrupt_completed_step_does_not_feed_later_steps(self):
        paused = self.pause_run()
        first = paused["completed"][0]
        p = Path(paused["directory"]) / first["id"] / first["files"][0]["name"]
        p.write_bytes(b"damaged")
        self.jobs.control(self.tid, paused["id"], "resume")
        state = wait_for(self.jobs, self.tid, paused["id"])
        self.assertEqual(state["status"], "failed")
        self.assertIn("失效", state["error"])
        self.assertFalse((Path(paused["directory"]) / "calibrate-02").exists())

    def test_interruption_recovery_uses_process_lock(self):
        job = self.root / "interrupted"
        job.mkdir()
        atomic_json(job / "state.json", {"status": "running"})
        with locked(job / "worker.lock"):
            self.assertEqual(read_status(job)["status"], "running")
        self.assertEqual(read_status(job)["status"], "interrupted")

    def test_changed_source_blocks_resume(self):
        paused = self.pause_run()
        self.file.write_bytes(b"broken")
        with self.assertRaises(ValidationError):
            self.jobs.control(self.tid, paused["id"], "resume")

    def test_reserved_symlink_is_refused(self):
        out = self.root / "not-job-files"
        out.mkdir()
        (self.path / "production").symlink_to(out)
        with self.assertRaises(ValidationError):
            self.jobs.start(self.tid, self.payload())
        self.assertFalse(list(out.iterdir()))


if __name__ == "__main__":
    unittest.main()
