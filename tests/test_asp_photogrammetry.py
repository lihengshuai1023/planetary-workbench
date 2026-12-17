"""ASP 表单与命令行约定。所有文件参数先经过任务 ID 校验，然后替换为独立副本名。"""

import json
import unittest

from planetary_workbench.asp_photogrammetry import COMMANDS, compile_args
from planetary_workbench.asp_schema import validate
from planetary_workbench.domain import ValidationError


def compile_form(name, **params):
    spec = COMMANDS[name]
    validated = validate(spec, params)
    paths = {"a": "input-001.cub", "b": "input-002.cub", "c": "input-003.cub",
             "left": "input-001.tif", "right": "input-002.tiff", "dem": "input-004.tif"}
    for field in spec["parameters"]:
        key = field["name"]
        if field["mode"] == "input" and key in validated:
            value = validated[key]
            validated[key] = [paths[v] for v in value] if field["multiple"] else paths[value]
    return compile_args(name, validated)


class AspPhotogrammetryTests(unittest.TestCase):
    def test_forms_provide_chinese_help_real_flags_and_examples(self):
        for name, command in COMMANDS.items():
            with self.subTest(command=name):
                self.assertEqual(json.loads(json.dumps(command)), command)
                self.assertEqual(command["engine"], "ASP")
                self.assertTrue(command["examples"][0].startswith(name + " "))
                for field in command["parameters"]:
                    self.assertRegex(field["brief"], r"[\u4e00-\u9fff]")
                    if field["mode"] == "value":
                        self.assertTrue(field["flag"].startswith("--"))
                    else:
                        self.assertFalse(field["preset"])

    def test_cam_test_embedded_model_and_alternate_cameras(self):
        args, outputs = compile_form("cam_test", IMAGE="a", SINGLE_PIXEL="10，20", PRINT_PER_PIXEL_RESULTS="yes")
        self.assertEqual(args[:6], ["--image", "input-001.cub", "--cam1", "input-001.cub", "--cam2", "input-001.cub"])
        self.assertIn("D_MOON", args)
        self.assertIn("--print-per-pixel-results", args)
        i = args.index("--single-pixel")
        self.assertEqual(args[i+1:i+3], ["10", "20"])
        self.assertEqual(outputs, [])
        args, _ = compile_form("cam_test", IMAGE="a", CAM2="b", SAMPLE_RATE="30", PRINT_PER_PIXEL_RESULTS="no")
        self.assertEqual(args[5], "input-002.cub")
        self.assertNotIn("--print-per-pixel-results", args)
        self.assertEqual(args[args.index("--sample-rate")+1], "30")

    def test_footprint_explicit_camera_and_optional_files(self):
        args, out = compile_form("camera_footprint", IMAGE="a", OUTPUT_SHP="area.shp", OUTPUT_KML="area.kml")
        self.assertEqual(args[-2:], ["input-001.cub", "input-001.cub"])
        self.assertEqual(out, ["area.shp", "area.kml"])
        _, out = compile_form("camera_footprint", IMAGE="a")
        self.assertEqual(out, [])

    def test_rpc_needs_bounds_or_dem(self):
        base = {"IMAGE": "a", "OUTPUT": "image.xml"}
        args, out = compile_form("cam2rpc", **base, DEM="dem")
        self.assertEqual(args[-3:], ["input-001.cub", "input-001.cub", "image.xml"])
        self.assertEqual(args[args.index("--dem-file")+1], "input-004.tif")
        self.assertEqual(out, ["image.xml"])
        self.assertNotIn("--datum",args)
        bounds = dict(HEIGHT_RANGE="-100 400", LON_LAT_RANGE="-81 -88 -76 -87")
        args, _ = compile_form("cam2rpc", **base, **bounds)
        self.assertIn("--height-range", args)
        self.assertIn("--datum",args)
        for extra in ({}, {"DEM":"dem", **bounds}, {**bounds,"LON_LAT_RANGE":"-86 -92 -81 -90"},
                      {**bounds,"HEIGHT_RANGE":"15 15"}, {**bounds,"IMAGE_CROP_BOX":"0 0 300 0"}):
            with self.subTest(extra=extra), self.assertRaises(ValidationError):
                compile_form("cam2rpc", **base, **extra)

    def test_map_resolution_reference_surface_and_projection_are_unambiguous(self):
        base = {"IMAGE":"a", "OUTPUT":"ortho.tif"}
        srs = "+proj=stere +lat_0=-90 +lon_0=0 +lat_ts=-90 +R=1737400 +units=m +no_defs"
        for name in ("mapproject", "mapproject_single"):
            args, out = compile_form(name, **base, MPP="8", T_SRS=srs)
            self.assertEqual(args[args.index("--t_srs")+1], srs)
            self.assertEqual(args[-3:], ["D_MOON", "input-001.cub", "ortho.tif"])
            self.assertEqual(out, ["ortho.tif"])
            args, _ = compile_form(name, **base, DEM="dem", TR="2.5", T_PROJWIN="-80 10 -20 110")
            self.assertEqual(args[-3:], ["input-004.tif", "input-001.cub", "ortho.tif"])
            for options in (dict(TR="0"), dict(MPP="1", PPD="2"), dict(TR="1", REF_MAP="dem"),
                            dict(DEM="dem", DATUM_OFFSET="10"), dict(T_PROJWIN="10 10 -10 20"),
                            dict(T_SRS="+proj=eqc +R=6378137"), dict(T_SRS=srs+" --query-projection")):
                with self.subTest(command=name,options=options), self.assertRaises(ValidationError):
                    compile_form(name, **base, **options)

    def test_bundle_multiview_uses_ordered_files_and_individual_adjustments(self):
        args, out = compile_form("bundle_adjust", IMAGES=["c","a","b"], OUTPUT="ba",
                                 REMOVE_OUTLIERS_PARAMS="75, 3, 1, 5", NUM_ITERATIONS="25")
        self.assertEqual(args[-5:], ["input-003.cub", "input-001.cub", "input-002.cub", "-o", "ba"])
        self.assertEqual(args[args.index("--remove-outliers-params")+1], "75 3 1 5")
        self.assertEqual(args[args.index("--num-iterations")+1], "25")
        self.assertEqual(out, ["ba-input-003.adjust", "ba-input-001.adjust", "ba-input-002.adjust"])
        for extra in ({"IMAGES":["a"]}, {"IMAGES":["b","b"]}, {"HEIGHTS_FROM_DEM":"dem"},
                      {"REMOVE_OUTLIERS_PARAMS":"101 3 2 1"}, {"IP_PER_IMAGE":"800","IP_PER_TILE":"400"}):
            with self.subTest(extra=extra), self.assertRaises(ValidationError):
                compile_form("bundle_adjust", **{"IMAGES":["a","b"],"OUTPUT":"ba",**extra})

    def test_stereo_outputs_depend_on_session(self):
        for tool in ("stereo", "parallel_stereo"):
            args, out = compile_form(tool, LEFT="a", RIGHT="b", OUTPUT="run", CORR_KERNEL="15 15",
                                     LEFT_IMAGE_CROP_WIN="1 3 2048 1024", RIGHT_IMAGE_CROP_WIN="5 1 2068 1024")
            self.assertEqual(args[:2], ["-t", "isis"])
            self.assertEqual(args[-3:], ["input-001.cub", "input-002.cub", "run"])
            self.assertEqual(out, ["run-PC.tif"])
            self.assertIn("asp_mgm" if tool == "parallel_stereo" else "asp_bm", args)
            i = args.index("--left-image-crop-win")
            self.assertEqual(args[i+1:i+5], ["1", "3", "2048", "1024"])
            args, out = compile_form(tool, LEFT="left", RIGHT="right", OUTPUT="run", CORRELATOR_MODE="true")
            self.assertIn("--correlator-mode", args)
            self.assertNotIn("-t", args)
            self.assertEqual(args[args.index("--alignment-method")+1], "none")
            self.assertEqual(out, ["run-F.tif"])

    def test_stereo_rejects_inconsistent_modes_and_ranges(self):
        base = {"LEFT":"a", "RIGHT":"b", "OUTPUT":"run"}
        for extra in (dict(RIGHT="a"), dict(RIGHT="right"), dict(CORRELATOR_MODE="true"),
                      dict(LEFT="left",RIGHT="right",CORRELATOR_MODE="true",MIN_TRIANGULATION_ANGLE="0.1"),
                      dict(CORR_KERNEL="10 11"), dict(LEFT_IMAGE_CROP_WIN="5 4 0 80"),
                      dict(RIGHT_IMAGE_CROP_WIN="0 0 512 512"), dict(STEREO_ALGORITHM="asp_bm", COST_MODE="4"),
                      dict(CORR_SEED_MODE="2"), dict(DISPARITY_ESTIMATION_DEM="dem"),
                      dict(CORR_SEARCH="4 0 -4 10"), dict(ELEVATION_LIMIT="-500 -1000"),
                      dict(NODES_LIST="a"), dict(PARALLEL_OPTIONS="--jobs 4"), dict(PROCESSES="0")):
            with self.subTest(extra=extra), self.assertRaises(ValidationError):
                compile_form("parallel_stereo", **{**base, **extra})
