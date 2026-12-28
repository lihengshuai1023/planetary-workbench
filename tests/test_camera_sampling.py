"""月球相机采样的来源、维度、单位、缺点和只读边界。"""

import hashlib
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from planetary_workbench import camera_sampling as sampling
from planetary_workbench.diagnostics import diagnostic_slot
from planetary_workbench.domain import ValidationError
from planetary_workbench.service import WorkbenchService
from test_labels import ISIS
from test_camera_diagnostic import PVL


def grid(width, height):
    return "".join(
        PVL.replace("1572.5", str(x))
        .replace("41984.5", str(y))
        .replace("End_Group\nEnd", "  Error = NULL\nEnd_Group")
        for x, y in sampling.grid_points(width, height)
    )


def asp(width, height):
    step = sampling.sample_step(width, height)
    pairs = [(x, y) for y in range(0, height, step) for x in range(0, width, step)]
    return (
        f"Using datum: Geodetic Datum --> Name: D_MOON  Spheroid: MOON  Semi-major axis: 1737400  Semi-minor axis: 1737400\n"
        f"Image dimensions: {width} {height}\n"
        + "".join(
            f"Pixel: Vector2({x},{y})\ncam1 to cam2 pixel diff: Vector2(-3e-05,4e-05)\n"
            "cam2 to cam1 pixel diff: Vector2(1e-05,0)\n"
            for x, y in pairs
        )
        + f"Number of samples: {len(pairs)}\n"
    )


class SamplingTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.prefix = self.root / "prefix"
        (self.prefix / "bin").mkdir(parents=True)
        for name in ("campt", "cam_test"):
            tool = self.prefix / "bin" / name
            tool.write_text("mock")
            tool.chmod(0o755)
        self.cube = self.root / "月球样例.cub"
        self.cube.write_text(ISIS)
        self.environment = {
            "selected_prefix": str(self.prefix),
            "packages": [],
            "auxiliary": [{"name": "ISISDATA", "path": None}],
        }

    def test_small_and_large_grids_are_bounded_unique_and_cover_extremes(self):
        for length in (0,-1,True):
            with self.assertRaises(ValidationError):
                sampling.parse_grid("",1,length)
            with self.assertRaises(ValidationError):
                sampling.sample_step(length,1)
        for x, y in ((1, 1), (2, 3), (3144, 83968), (3072, 1), (2**30, 2**30)):
            with self.subTest(x=x, y=y):
                points = sampling.grid_points(x, y)
                self.assertEqual(len(points), len(set(points)))
                self.assertEqual(points[0], (1, 1))
                self.assertEqual(points[-1], (x, y))
                self.assertLessEqual(len(points), 25)
                self.assertEqual(sampling.parse_grid(grid(x, y), x, y)["measured"], len(points))
                result = sampling.parse_roundtrip(asp(x, y), x, y)
                self.assertLessEqual(result["measured"], 64)
                self.assertAlmostEqual(result["rms_px"], 0.00005)

    def test_isis_records_partial_failure_and_rejects_missing_or_misordered_points(self):
        text = grid(5, 5)
        for replacement in [
            text.replace("Error = NULL", 'Error = "Missing point"', 1),
            text.replace("Error = NULL", "", 1),
            text.replace("Sample = 1", "Sample = 2", 1),
            text.replace("1737400 <meters>", "1737.4 <km>", 1),
        ]:
            report = sampling.parse_grid(replacement, 5, 5)
            self.assertEqual(report["status"], "partial")
            self.assertEqual(report["measured"], 24)
            self.assertTrue(report["points"][0]["error"])
        with self.assertRaises(ValidationError):
            sampling.parse_grid(text.split("End_Group", 1)[1], 5, 5)
        with self.assertRaises(ValidationError):
            sampling.parse_grid(text + "unexpected text", 5, 5)

    def test_asp_rejects_wrong_datum_dimensions_duplicates_nonfinite_and_missing_results(self):
        text = asp(3, 3)
        for original, new in [
            ("D_MOON", "WGS_1984"),
            ("1737400", "6378137"),
            ("dimensions: 3", "dimensions: 4"),
            ("samples: 9", "samples: 0"),
            ("Vector2(1,0)", "Vector2(0,0)"),
            ("-3e-05", "-inf"),
            ("-3e-05", "1e309"),
            ("cam2 to cam1", "cam1 to cam2"),
        ]:
            with self.subTest(original=original), self.assertRaises(ValidationError):
                sampling.parse_roundtrip(text.replace(original, new, 1), 3, 3)

    def test_truncated_asp_conflicting_datum_and_finite_rms(self):
        text=asp(1,1)
        for raw in [text.split("Pixel:")[0]+"Number of samples: 1\nPixel:",
                    text.replace("D_MOON","D_MOON Semi-major axis: 6400000"),
                    text.replace("D_MOON","D_MOON Name: OTHER")]:
            with self.assertRaises(ValidationError):
                sampling.parse_roundtrip(raw,1,1)
        for n in (0,1e308):
            large=asp(2,2).replace("-3e-05,4e-05",str(n)+",0").replace("1e-05,0","0,0")
            self.assertEqual(sampling.parse_roundtrip(large,2,2)["rms_px"],n)

    def test_points_from_another_cube_or_target_do_not_count_as_lunar_samples(self):
        for text in (grid(5,5).replace("Sample =","Filename = other.cub\n  Sample =",1),
                     grid(5,5).replace("1737400","6378000",1)):
            result=sampling.parse_grid(text,5,5,source=self.cube,moon=True)
            self.assertEqual((result["status"],result["measured"]),("partial",24))
            self.assertIn("error",result["points"][0])

    def test_tool_change_clears_derived_numbers_and_retains_log(self):
        for tool,mode,field,key in [("campt","grid","isis","min_resolution_m"),
                                    ("cam_test","roundtrip","asp","rms_px")]:
            def run(args,**kw):
                result=self.fake_tools(args,**kw)
                if mode in args:
                    (self.prefix/"bin"/tool).write_text("updated tool")
                return result
            with patch.object(subprocess,"run",side_effect=run):
                report=sampling.diagnose(self.cube,self.prefix,None)
            self.assertEqual(report["input_path"],str(self.cube))
            check=report[field]
            self.assertEqual((check["status"],check["measured"],check["points"]),("failed",0,[]))
            self.assertNotIn(key,check)
            self.assertIn("raw_pvl" if field=="isis" else "log_tail",check)

    def fake_tools(self, args, **kw):
        mode = args[args.index("--mode") + 1]
        self.assertEqual(kw["env"]["HOME"], kw["cwd"])
        self.assertEqual(kw["env"]["PROJ_NETWORK"], "OFF")
        self.assertNotEqual(kw["cwd"], str(self.cube.parent))
        self.assertNotIn("spiceinit", args)
        if mode == "grid":
            self.assertEqual(len((Path(kw["cwd"]) / "points.csv").read_text().splitlines()), 25)
            Path(args[args.index("--output") + 1]).write_text(grid(3144, 83968))
        else:
            self.assertEqual(mode, "roundtrip")
            self.assertEqual(int(args[args.index("--step") + 1]), sampling.sample_step(3144, 83968))
            kw["stdout"].write(asp(3144, 83968).encode())
        return SimpleNamespace(returncode=0)

    def test_both_tools_see_same_input_for_unicode_paths(self):
        cube=self.root/"月面 样本.cub"
        cube.write_bytes(self.cube.read_bytes())
        paths=[]
        def run(args,**kw):
            alias=Path(args[args.index("--input")+1])
            self.assertTrue(str(alias).isascii())
            self.assertTrue(alias.samefile(cube))
            paths.append(alias)
            return self.fake_tools(args,**kw)
        with patch.object(subprocess,"run",side_effect=run):
            result=sampling.diagnose(cube,self.prefix,None)
        self.assertEqual(result["input_path"],str(cube))
        self.assertEqual(result["status"],"measured")
        self.assertEqual(len(paths),2)
        self.assertEqual(paths[0],paths[1])
        self.assertFalse(paths[0].parent.exists())

    def test_catalog_record_locked_readonly_historical_and_bounded_metadata(self):
        service = WorkbenchService(self.root / "state")
        tid = service.store.create_task({"name": "相机采样"})["id"]
        service.catalog.import_path(tid, str(self.cube))
        pid = service.catalog.list(tid)[0]["id"]

        def run():
            return service.catalog.camera_diagnostic(tid, pid, self.environment, sampling=True)

        with diagnostic_slot(service.store.data_dir), self.assertRaises(ValidationError):
            run()
        with patch.object(subprocess, "run", side_effect=self.fake_tools):
            product = run()
        self.assertEqual(self.cube.read_text(), ISIS)
        sample = product["metadata"]["camera_sampling"]
        self.assertEqual(sample["status"], "measured")
        self.assertEqual(sample["quality_status"], "not_evaluated")
        self.assertIn("raw_pvl", sample["isis"])
        small = service.catalog.page(tid)["items"][0]["metadata"]["camera_sampling"]
        self.assertNotIn("raw_pvl", small["isis"])
        self.assertNotIn("log_tail", small["asp"])
        self.assertNotIn("points", small["isis"])
        self.assertNotIn("camera_diagnostic", product["metadata"])
        self.assertEqual(service.workflow(tid)["historical_camera_sampling"]["measured"], 0)
        service.catalog.select(tid,[pid])
        self.assertEqual(service.workflow(tid)["historical_camera_sampling"]["measured"], 1)

        def change_input(args, **kw):
            result = self.fake_tools(args, **kw)
            self.cube.write_text(ISIS + " ")
            return result

        with patch.object(subprocess, "run", side_effect=change_input), self.assertRaises(ValidationError):
            run()
        self.assertEqual(service.catalog.detail(tid, pid)["metadata"]["camera_sampling"], sample)

    def test_missing_asp_and_failed_isis_are_distinct(self):
        (self.prefix / "bin/cam_test").unlink()
        with patch.object(subprocess, "run", side_effect=self.fake_tools):
            report = sampling.diagnose(self.cube, self.prefix, None)
        self.assertEqual(report["status"], "partial")
        self.assertEqual(report["asp"]["status"], "unavailable")
        self.assertEqual(report["isis"]["measured"], 25)
        with patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("campt", 20)) as run:
            report = sampling.diagnose(self.cube, self.prefix, None)
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["asp"]["status"], "skipped")
        self.assertEqual(run.call_count, 1)

    def test_unsupported_target_or_instrument_never_invokes_external_tools(self):
        with patch.object(subprocess, "run", side_effect=AssertionError("不应运行")) as run:
            for cube in (ISIS.replace("Moon", "Unknown"), ISIS.replace("ShadowCam", "Other")):
                self.cube.write_text(cube)
                with self.assertRaises(ValidationError):
                    sampling.diagnose(self.cube, self.prefix, None)
        run.assert_not_called()


@unittest.skipUnless(
    os.environ.get("PLANETARY_TEST_CAMERA_SAMPLING") == "1", "需要独立的 ShadowCam、ISIS 和 ASP 样例"
)
class RealSamplingTests(unittest.TestCase):
    def test_public_shadowcam_readonly_grid_and_real_asp(self):
        source = Path(os.environ["PLANETARY_TEST_LUNAR_EXAMPLE"])
        self.assertLess(source.stat().st_size, 4 * 1024**2)
        with tempfile.TemporaryDirectory() as directory:
            cube = Path(directory) / "sample with space.cub"
            shutil.copyfile(source, cube)
            stamp = (hashlib.sha256(cube.read_bytes()).digest(), cube.stat().st_mtime_ns)
            result = sampling.diagnose(
                cube, os.environ["PLANETARY_TEST_LUNAR_PREFIX"], os.environ["PLANETARY_TEST_LUNAR_DATA"]
            )
            self.assertEqual(
                result["status"], "measured", (result["isis"].get("error"), result["asp"].get("error"))
            )
            self.assertEqual(result["isis"]["measured"], 5)
            self.assertAlmostEqual(result["isis"]["points"][2]["latitude"], -87.733554368839, places=6)
            self.assertEqual(result["asp"]["measured"], 8)
            self.assertLess(result["asp"]["max_error_px"], 0.001)
            self.assertEqual(stamp, (hashlib.sha256(cube.read_bytes()).digest(), cube.stat().st_mtime_ns))
            self.assertEqual(list(Path(directory).iterdir()), [cube])
