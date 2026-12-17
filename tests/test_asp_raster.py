"""ASP 地形、点云与影像参数校验，以及可选的真实栅格作业链。"""

import json
import os
import unittest
from pathlib import Path

from planetary_workbench.asp_raster import COMMANDS, compile_args
from planetary_workbench.asp_schema import validate
from planetary_workbench.command_jobs import CommandJobs
from planetary_workbench.domain import ValidationError
from test_command_jobs import CommandFixture


def form(name, **params):
    definition = COMMANDS[name]
    values = validate(definition, params)
    # 代替任务库解析，用不同的工作副本名检查文件顺序。
    for field in definition["parameters"]:
        key = field["name"]
        if field["mode"] != "input" or key not in values:
            continue
        if field.get("filelist"):
            values[key] = "filelist-1.lis"
        elif field["multiple"]:
            values[key] = [v + ".tif" for v in values[key]]
        else:
            values[key] += ".tif"
    return compile_args(name, values)


class RasterForms(unittest.TestCase):
    def test_documented_fields_and_minimal_valid_inputs(self):
        for name, definition in COMMANDS.items():
            with self.subTest(name=name):
                self.assertEqual(json.loads(json.dumps(definition)), definition)
                self.assertTrue(definition["examples"][0].startswith(name + " "))
                params = {}
                for field in definition["parameters"]:
                    key = field["name"]
                    self.assertRegex(field["brief"], r"[\u4e00-\u9fff]")
                    if field["mode"] == "input" and field["required"]:
                        if field["multiple"]:
                            params[key] = ["n", "m"][:field.get("min_items", 1)]
                        else:
                            params[key] = key.lower()
                    if field["mode"] == "output" and field["required"]:
                        params[key] = field["placeholder"]
                    if field["mode"] == "value" and field["required"]:
                        params[key] = "10"
                argv, expected = form(name, **params)
                self.assertTrue(all(isinstance(v, str) and v for v in argv))
                self.assertEqual(argv[argv.index("--threads") + 1], "2")
                self.assertEqual(not expected, name == "otsu_threshold")

    def test_point2dem_one_projection_arg_and_named_outputs(self):
        srs = "+proj=stere +lat_0=-90 +lon_0=0 +R=1737400 +units=m +no_defs"
        params = dict(CLOUDS=["b", "a"], OUTPUT="run", TR="4", TEXTURES=["c", "d"],
                      ERRORIMAGE="true", FILTER="median", T_SRS=srs, T_PROJWIN="-32,-16 32，16")
        args, expected = form("point2dem", **params)
        self.assertEqual(args[:2], ["b.tif", "a.tif"])
        self.assertEqual(args[args.index("--t_srs")+1], srs)
        self.assertIn("D_MOON", args)
        i = args.index("--t_projwin")
        self.assertEqual(args[i+1:i+5], ["-32", "-16", "32", "16"])
        j = args.index("--orthoimage")
        self.assertEqual(args[j+1:j+3], ["c.tif", "d.tif"])
        self.assertEqual(expected, ["run-median-DEM.tif", "run-median-IntersectionErr.tif", "run-median-DRG.tif"])
        self.assertEqual(form("point2dem", CLOUDS=["a"], OUTPUT="t")[1], ["t-DEM.tif"])
        for update in ({"TEXTURES": ["c"]}, {"TR": "0"}, {"T_SRS": "EPSG:3857"}, {"T_PROJWIN": "1 2 1 0"},
                       {"T_SRS": srs+" +init=file"}, {"REMOVE_OUTLIERS_PARAMS": "110 0"},
                       {"ERRORIMAGE": "false", "SCALAR_ERROR": "true"}):
            with self.subTest(update=update), self.assertRaises(ValidationError):
                form("point2dem", **(params | update))

    def test_typed_cloud_outputs(self):
        self.assertEqual(form("point2las", CLOUD="a", OUTPUT="p")[1], ["p.las"])
        self.assertEqual(form("point2las", CLOUD="a", OUTPUT="p", COMPRESSED="yes")[1], ["p.laz"])
        args, expected = form("pc_merge", CLOUDS=["b", "a"], OUTPUT="merged.tif", WRITE_DOUBLE="true")
        self.assertEqual(args[:2], ["b.tif", "a.tif"])
        self.assertEqual(args[args.index("--write-double")+1], "1")
        self.assertEqual(expected, ["merged.tif"])
        self.assertEqual(form("pc_filter", CLOUD="a", OUTPUT="f.tif", WEIGHT="w.tif")[1], ["f.tif", "w.tif"])
        args, expected = form("pc_align", REFERENCE="a", SOURCE="b", OUTPUT="fit", MAX_DISPLACEMENT="10",
                              SAVE_SOURCE="1", SAVE_REFERENCE="0")
        self.assertIn("--save-transformed-source-points", args)
        self.assertNotIn("--save-inv-transformed-reference-points", args)
        self.assertEqual(expected, ["fit-transform.txt", "fit-inverse-transform.txt", "fit-trans_source.tif"])
        self.assertEqual(form("point2mesh", CLOUD="p", OUTPUT="model")[1], ["model.obj","model.mtl","model.png"])

    def test_input_order_statistics_and_disparity_modes(self):
        args, _ = form("dem_mosaic", IMAGES=["b", "a"], METHOD="mean", OUTPUT="res.tif")
        self.assertEqual(args[:2], ["b.tif", "a.tif"])
        self.assertIn("--mean", args)
        args, _ = form("image_subset", IMAGES=["b", "a"], THRESHOLD="10", OUTPUT="set.txt")
        self.assertEqual(args[:2], ["--image-list", "filelist-1.lis"])
        args, _ = form("image_calc", IMAGES=["b", "a"], CALC="abs(var_0-var_1)", OUTPUT="diff.tif")
        self.assertEqual(args[args.index("--calc")+1], "abs(var_0-var_1)")
        args, _ = form("pansharp", GRAY="a", COLOR="b", OUTPUT="sharp.tif")
        self.assertEqual(args[:3], ["a.tif", "b.tif", "sharp.tif"])
        args, _ = form("image_mosaic", IMAGES=["b", "a"], OUTPUT="mosaic.tif", ROTATION="-90")
        self.assertIn("--rotate-90-ccw", args)
        self.assertEqual(form("disparitydebug", DISPARITY="d", OUTPUT="pair")[1], ["pair-H.tif", "pair-V.tif"])
        self.assertEqual(form("disparitydebug", DISPARITY="d", OUTPUT="pair", SAVE_NORM_DIFF="true")[1],
                         ["pair-norm-diff.tif"])

    def test_unsafe_or_conflicting_values_never_compile(self):
        cases = [
            ("pc_merge", dict(CLOUDS=["a"], OUTPUT="out.tif")),
            ("pc_merge", dict(CLOUDS=["a","a"], OUTPUT="out.tif")),
            ("pc_align", dict(REFERENCE="a", SOURCE="b", OUTPUT="run", MAX_DISPLACEMENT="-3")),
            ("pc_align", dict(REFERENCE="a", SOURCE="b", OUTPUT="run", MAX_DISPLACEMENT="3", HILLSHADE_COMMAND="x")),
            ("image_calc", dict(IMAGES=["a","b"], CALC="var_0 --help", OUTPUT="out.tif")),
            ("image_calc", dict(IMAGES=["a"], CALC="var_0+var_1", OUTPUT="out.tif")),
            ("image_calc", dict(IMAGES=["a"], STRETCH="true", PERCENTILE_RANGE="98 2", OUTPUT="out.tif")),
            ("colormap", dict(IMAGE="a", OUTPUT="col.tif", STYLE="/tmp/ramp")),
            ("colormap", dict(IMAGE="a", OUTPUT="col.tif", AZIMUTH="10")),
            ("hillshade", dict(IMAGE="/tmp/b.tif", OUTPUT="shade.tif")),
            ("hillshade", dict(IMAGE="a", OUTPUT="../shade.tif")),
            ("hillshade", dict(IMAGE="a", OUTPUT="shade.tif", ELEVATION="91")),
            ("geodiff", dict(DEM1="a", DEM2="b", OUTPUT="diff", REVERSE="true", ABSOLUTE="true")),
            ("dem_mosaic", dict(IMAGES=["a"], OUTPUT="m.tif", METHOD="count", PRIORITY_LENGTH="2")),
            ("disp_avg", dict(DISPARITY="d", DX="dx.txt", DY="dy.txt", BEG_ROW="5", END_ROW="5")),
        ]
        for name, params in cases:
            with self.subTest(name=name, params=params), self.assertRaises(ValidationError):
                form(name, **params)


PREFIX = os.environ.get("PLANETARY_TEST_ASP_PREFIX")


@unittest.skipUnless(PREFIX and not CommandJobs.disabled_reason(), "需要本机 ASP 与命令写入隔离")
class RasterCommandJobs(CommandFixture):
    def test_real_geodiff_register_and_calculate(self):
        from test_production_rasters import run_gdal

        self.service.dependencies.configure({"prefix": PREFIX, "isisdata": os.environ.get("PLANETARY_TEST_ISISDATA")})
        run_gdal(self.root, PREFIX, """
from osgeo import gdal, osr
gdal.UseExceptions()
s = osr.SpatialReference()
s.ImportFromProj4("+proj=eqc +a=1737400 +b=1737400 +units=m +no_defs")
for name, level in (("left", 10), ("right", 13)):
    d = gdal.GetDriverByName("GTiff").Create(name+".tif", 64, 64, 1, gdal.GDT_Float32)
    d.SetProjection(s.ExportToWkt())
    d.SetGeoTransform([-32,1,0,32,0,-1])
    d.GetRasterBand(1).Fill(level)
    d = None
""", "")
        for name in ("left", "right"):
            self.service.catalog.import_path(self.tid, str(self.root/(name+".tif")))
        ids = {Path(p["path"]).stem:p["id"] for p in self.service.catalog.references(self.tid)}
        diff = self.execute("geodiff", DEM1=ids["left"], DEM2=ids["right"], OUTPUT="delta")
        self.assertEqual(diff["outputs"][0]["name"], "delta-diff.tif")
        result = self.execute("image_calc", IMAGES=[self.register(diff)], OUTPUT="abs.tif", CALC="abs(var_0)")
        report = run_gdal(self.root, PREFIX, """
from osgeo import gdal
import sys
gdal.UseExceptions()
d = gdal.Open(sys.argv[1])
print(int(d.GetSpatialRef().GetSemiMajor()), (d.ReadAsArray() == 3).sum())
""", result["outputs"][0]["path"])
        self.assertEqual(report.strip(), "1737400 4096")
