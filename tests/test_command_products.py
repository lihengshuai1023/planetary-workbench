"""离线核查命令和逐景流程中的正式终图，使用冻结参数及发布记录小样。"""

import copy
import unittest
from unittest.mock import patch

from planetary_workbench import pipelines
from planetary_workbench.asp_library import compile_args
from planetary_workbench.command_products import final_images
from planetary_workbench.pipeline_worker import _filename


def source(ext=".cub", key="raw"):
    return dict(id=key, local="input-001"+ext, metadata="signature")


def linked(index, name):
    return dict(id="link", local="input-001."+name.split(".")[-1], from_step=index, output=name)


def call(engine, name, files, inputs, **params):
    return dict(engine=engine, name=name, outputs=files, sources=inputs, params=params)


def publish(*names):
    return [dict(name=name, importable=True) for name in names]


def flow(*steps):
    files, calls = [], []
    for n, (cmd, batch, step_no) in enumerate(steps, 1):
        calls.append(dict(cmd, batch=batch, step_no=step_no))
        files.extend(dict(item, original_name=item["name"], name=_filename(n, item["name"]),
                          step=n, batch=batch, step_no=step_no) for item in publish(*cmd["outputs"]))
    return dict(engine="pipeline", steps=calls), files


def compiled_files(plan):
    files = []
    for n, cmd in enumerate(plan["steps"], 1):
        names = ["input-001.cub"] if cmd["name"] == "spiceinit" else cmd["outputs"]
        files.extend(dict(name=_filename(n, name), original_name=name, importable=True,
                          step=n, batch=cmd["batch"], step_no=cmd["step_no"]) for name in names)
    return files


class CommandProducts(unittest.TestCase):
    def test_compile_calibration_to_in_place_camera_then_group_mosaic(self):
        from test_native_commands import NativeCommands, field

        fixture = NativeCommands()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture.tool("shadowcamcal", field("FROM", "cube")+field("TO", "cube", "output"), "")
        fixture.tool("automos", field("FROMLIST")+field("MOSAIC", "cube", "output"), "")
        ids = [fixture.image, fixture.model, fixture.local("second.cub")]
        recipe = dict(title="逐景定标与相机", steps=[
            dict(name="shadowcamcal", params=dict(TO="cal"), bindings=dict(FROM=dict(kind="each"))),
            dict(name="spiceinit", params=fixture.spices(),
                 bindings=dict(FROM=dict(kind="step", step=0, output="cal.cub"),
                               MODEL=dict(kind="input", index=1)))])
        with patch.object(fixture.jobs, "disabled_reason", return_value=""):
            plan = pipelines.Flow(fixture.service, fixture.tid, recipe).compile(ids)
            for step in plan["steps"][1::2]:
                self.assertEqual(step["params"]["FROM"], step["sources"][0]["id"])
            self.assertEqual([f["name"] for f in final_images(plan, compiled_files(plan))],
                             ["002-input-001.cub", "004-input-001.cub"])
            recipe["steps"].append(dict(name="automos", params=dict(MOSAIC="mosaic.cub"),
                bindings=dict(FROMLIST=dict(kind="group", step=1, output="input-001.cub"))))
            plan = pipelines.Flow(fixture.service, fixture.tid, recipe).compile(ids)
            self.assertEqual([f["name"] for f in final_images(plan, compiled_files(plan))], ["005-mosaic.cub"])
        fake = call("ISIS", "automos", ["m.cub"], [source()], TO="m.cub")
        self.assertEqual(final_images(fake, publish("m.cub")), publish("m.cub"))

    def test_skipped_child_does_not_promote_parent_to_image(self):
        from test_pipeline_variables import DynamicFlow

        fixture = DynamicFlow()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        del fixture.parent["when"]
        plan = pipelines.Flow(fixture.f.service, fixture.tid, fixture.recipe).compile(fixture.ids)
        self.assertEqual([f["name"] for f in compiled_files(plan)],
                         ["001-A-1.cub", "002-A-final.cub", "003-B-2.cub"])
        self.assertEqual([f["name"] for f in final_images(plan, compiled_files(plan))], ["002-A-final.cub"])

    def test_isis_only_requested_product_and_changed_spice_copy(self):
        cmd = call("ISIS", "shadowcamcal", ["cal.cub"], [source()], FROM="raw", TO="cal.cub+Real")
        files = publish("extra.cub", "cal.cub", "cal-debug.cub")
        self.assertEqual(final_images(cmd, files), [files[1]])
        self.assertEqual(final_images(cmd, [dict(files[1], issue="已变化")]), [])
        files[1]["importable"] = False
        self.assertEqual(final_images(cmd, files), [])
        model = dict(source(key="radius"), local="input-002.cub", reference="MODEL")
        spice = call("ISIS", "spiceinit", [], [model, source()], FROM="raw", MODEL="radius")
        files = publish("input-002.cub", "input-001.cub", "unrelated.cub")
        self.assertEqual(final_images(spice, files), [files[1]])
        self.assertEqual(final_images(spice, files[:1]), [])

    def test_declared_and_importable_is_insufficient(self):
        for engine, name in (("ISIS", "stats"), ("ISIS", "makecube"), ("custom", "crop"),
                             ("ASP", "geodiff"), ("ASP", "stereo"), ("ASP", "pc_filter"),
                             ("ASP", "disp_avg"), ("ASP", "corr_eval"), ("GDAL", "unverified")):
            cmd = call(engine, name, ["a.tif"], [source()], TO="a.tif", OUTPUT="a.tif")
            self.assertEqual(final_images(cmd, publish("a.tif")), [], name)
        cmd = call("GDAL", "gdal_translate", ["ortho.tif"], [source()], OUTPUT="ortho")
        files = publish("ortho.tif")
        self.assertEqual(final_images(cmd, files), files)
        for change in (dict(trial=True), dict(dry_run=True), dict(sources=[]),
                       dict(sources=[{"local": "aux.cub"}]), dict(outputs=["other.tif"])):
            self.assertEqual(final_images(dict(cmd, **change), files), [])

    def test_cloud_to_dem_only_excludes_error_and_count_layers(self):
        stereo = call("ASP", "stereo", ["p-PC.tif"], [source(), source(key="second")], OUTPUT="p")
        params = dict(CLOUDS=["input-001.tif"], OUTPUT="terrain", ERRORIMAGE="true",
                      FILTER="median", TEXTURES=["input-002.tif"])
        _, outputs = compile_args("point2dem", params)
        dem = call("ASP", "point2dem", outputs, [linked(0, "p-PC.tif"), source(".tif")], **params)
        plan, files = flow((stereo, 1, 1), (dem, 1, 2))
        self.assertEqual([r["name"] for r in final_images(plan, files)],
                         ["002-terrain-median-DEM.tif", "002-terrain-median-DRG.tif"])
        for method in ("count", "stddev", "nmad"):
            params.update(FILTER=method)
            _, outputs = compile_args("point2dem", params)
            cmd = call("ASP", "point2dem", outputs, [source(".tif")], **params)
            self.assertEqual(final_images(cmd, publish(*outputs)), [])
            mosaic = call("ASP", "dem_mosaic", ["m.tif"], [source(".tif")], OUTPUT="m.tif", METHOD=method)
            self.assertEqual(final_images(mosaic, publish("m.tif")), [])

    def test_expanded_calls_have_distinct_names_and_per_file_consumption(self):
        crop = call("ISIS", "crop", ["out.cub"], [source()], TO="out")
        project = call("ASP", "mapproject_single", ["map.tif"], [linked(0, "out.cub")], OUTPUT="map.tif")
        cmd, files = flow((crop, 1, 1), (crop, 2, 1), (project, 0, 2))
        before = copy.deepcopy((cmd, files))
        self.assertEqual(final_images(cmd, files), files[1:])
        self.assertEqual(before, (cmd, files))
        self.assertEqual(final_images(dict(cmd, requested_steps=[0]), files), [])
        for attrs in (dict(batch=1), dict(step_no=2), dict(step=3), dict(name="other.cub")):
            self.assertEqual(final_images(cmd, [files[0], dict(files[1], **attrs), files[2]]), files[2:])

    def test_custom_and_generated_ancestry_excluded_across_conversion(self):
        for engine, tool in (("custom", "custom_scene"), ("ISIS", "makecube")):
            earlier = call(engine, tool, ["out.cub"], [source()], TO="out")
            next_ = call("GDAL", "gdalwarp", ["map.tif"], [linked(0, "out.cub")], OUTPUT="map.tif")
            other = call("ISIS", "automos", ["mos.cub"], [source()], MOSAIC="mos.cub")
            cmd, files = flow((earlier, 1, 1), (next_, 1, 2), (other, 0, 3))
            self.assertEqual(final_images(cmd, files), files[2:])
