"""Offline integration of footprint selection and the frozen production grid."""
from pathlib import Path
from unittest import TestCase, skipUnless
from unittest.mock import patch

from planetary_workbench import production_plan as pp
from planetary_workbench.auditstate import fingerprint
from planetary_workbench.camera_sampling import grid_points
from planetary_workbench.domain import ValidationError
from test_shapefiles import AVAILABLE
from test_production_rasters import PREFIX


@skipUnless(AVAILABLE, "需要几何依赖")
class ImagePlans(TestCase):
    def setUp(self):
        from test_processed_pairs import ProcessedPairs
        self.data = d = ProcessedPairs()
        self.addCleanup(d.doCleanups)
        d.setUp()
        self.addCleanup(d.service.downloads.close)
        self.report = dict(selected_prefix=str(d.root / "none"), auxiliary=[])

    def plan(self, ids, **args):
        return pp.make_plan(self.data.catalog, self.report, self.data.tid,
                            dict(mode="dem", resolution_m=5, image_ids=ids,
                                 output_scope="images") | ({} if args.get("mode") == "mosaic" else {"confirm_calibrated":True}) | args)["snapshot"]

    def test_summary_keeps_risks_visible_and_full_details_in_snapshot(self):
        d = self.data
        cameras = d.publish(d.publish(d.raw, "calibrate"), "camera", sampled=True)
        plan = pp.make_plan(d.catalog, self.report, d.tid,
                            dict(mode="stereo_dom", resolution_m=5, dem_resolution_m=10,
                                 image_ids=cameras, confirm_calibrated=True, output_scope="images"))
        snap = plan["snapshot"]
        self.assertEqual(plan["hash"], fingerprint(snap))
        notes = set(plan["process_note_indices"])
        more = " ".join(snap["warnings"][i] for i in notes)
        visible = " ".join(w for i, w in enumerate(snap["warnings"]) if i not in notes)
        self.assertIn("不按任务研究区裁切", more)
        self.assertIn("按有效像元镶嵌", more)
        self.assertIn("全幅", visible)
        self.assertIn("交会误差", visible)

    def test_no_saved_region_and_switch_back_to_task(self):
        d = self.data
        cameras = d.publish(d.publish(d.raw, "calibrate"), "camera", sampled=True)
        with patch("planetary_workbench.production_footprints.sample_missing", side_effect=AssertionError):
            s = self.plan(cameras)
            self.assertEqual(s["output_scope"], "images")
            self.assertIsNone(s["task_region"])
            self.assertEqual(s["extent_evidence"]["kind"], "stereo_overlap")
            self.assertGreater(s["grids"]["output"]["width"], 100)
            self.assertEqual(fingerprint(s), fingerprint(self.plan(cameras)))
            self.assertFalse(d.service.store.get_task(d.tid).get("region"))
            d.service.store.update_task(d.tid, dict(task=dict(name="外部区域"), revision=1,
                                                bounds=dict(west=1, east=1.005, south=1, north=1.005)))
            original = d.service.store.get_task(d.tid)["region"]
            s2 = self.plan(cameras)
            self.assertEqual(s2["region"], s["region"])
            self.assertEqual(s2["task_region"], original)
            pairs = d.review(input_ids=cameras, output_scope="images")
            self.assertTrue(pairs["region"])
            self.assertNotEqual(pairs["region"], original)
            self.assertEqual(len(pairs["items"]), 1)
            legacy = pp.make_plan(d.catalog, self.report, d.tid,
                dict(mode="dem", resolution_m=5, confirm_calibrated=True, image_ids=cameras))["snapshot"]
            self.assertNotIn("output_scope", legacy)
            self.assertEqual(legacy["region"], original)
            self.assertLess(legacy["grids"]["output"]["width"], s2["grids"]["output"]["width"])

    def test_three_camera_inputs_full_frame_two_pairs_no_repeat_and_partial_refused(self):
        from test_processed_pairs import cube
        d = self.data
        for i in range(3):
            d.catalog.import_path(d.tid, str(cube(d.root / f"cam{i}.cub", i, "camera")))
        ids = [r["id"] for r in d.catalog.list(d.tid) if Path(r["path"]).name.startswith("cam")]
        a, b, c = ids
        pairs = [dict(left=a, right=b), dict(left=b, right=c)]
        campt = Path(self.report["selected_prefix"]) / "bin/campt"
        campt.parent.mkdir(parents=True)
        campt.touch(mode=0o700)
        def sample(*args):
            return dict(status="measured",points=[
                dict(sample=x,line=y,longitude=x/100000,latitude=y/1000) for x,y in grid_points(3072,8)])
        with patch("planetary_workbench.camera_sampling.measure", side_effect=sample) as check:
            snap = self.plan(ids, pair_mode="local", pairs=pairs)
            self.assertEqual(check.call_count, 3)
        self.assertNotIn("auto_margin", snap["options"])
        self.assertEqual(snap["extent_evidence"]["pair_count"], 2)
        self.assertEqual([step["kind"] for step in snap["steps"]].count("dem"), 2)
        self.assertEqual(snap["steps"], pp.processing_steps(snap["options"], snap["images"]))
        with patch("planetary_workbench.camera_sampling.measure", return_value={}):
            with self.assertRaisesRegex(ValidationError, "采样不完整"):
                self.plan(ids, pair_mode="local", pairs=pairs)

    def test_cannot_mix_task_blocks_or_unprojected_steps_with_image_scope(self):
        for change in (dict(mode="camera"), dict(mode="calibrate"), dict(partition_scope={})):
            with self.assertRaisesRegex(ValidationError, "影像范围"):
                self.plan(self.data.raw, **change)

    @skipUnless(PREFIX, "需本机 GDAL 读取临时 GeoTIFF 头")
    def test_mosaic_and_reference_ortho_without_a_task_boundary(self):
        import json
        from test_production_rasters import BUILD, REGION, run_gdal
        from planetary_workbench.production_grid import make_grid
        from planetary_workbench.domain import validate_region
        d = self.data
        run_gdal(d.root, PREFIX, BUILD, json.dumps(make_grid(validate_region(REGION), 30)))
        self.report["selected_prefix"] = PREFIX
        for name in ("elevation", "left", "right"):
            d.catalog.import_path(d.tid, str(d.root / (name+".tif")))
        refs = {Path(i["path"]).stem: i["id"] for i in d.catalog.references(d.tid)}
        snap = self.plan([refs["left"], refs["right"]], mode="mosaic",
                         resolution_m=30, confirm_ortho=True)
        self.assertIsNone(snap["task_region"])
        self.assertEqual(snap["extent_evidence"]["kind"], "image_union")
        self.assertEqual(snap["steps"][-1]["kind"], "mosaic")
        for header in (dict(workbench_role="count"), dict(workbench_role="product", height_reference="sphere_1737400"),
                       dict(workbench_product="issue_bits"), dict(workbench_product="dem")):
            with self.subTest(header=header), patch.object(pp, "probe_raster", return_value=header):
                with self.assertRaisesRegex(ValidationError, "不能将"):
                    self.plan([refs["left"], refs["right"]], mode="mosaic", resolution_m=30, confirm_ortho=True)
        cameras = d.publish(d.publish(d.raw, "calibrate"), "camera", sampled=True)
        d.catalog.inspect_raster(d.tid, refs["elevation"], PREFIX)
        config = dict(product_id=refs["elevation"], height_units="m", height_reference="sphere_1737400")
        d.service.store.update_task(d.tid, dict(task=dict(name="局部地形", reference_dem=config),
                                                region=None, revision=1))
        for mode in ("ortho","dom"):
            snap = self.plan(cameras, mode=mode)
            self.assertIsNone(snap["task_region"])
            self.assertTrue(snap["extent_evidence"]["reference_clipped"])
            self.assertIn("参考 DEM 只覆盖部分", "".join(snap["warnings"]))
            self.assertLess(snap["grids"]["output"]["width"],100)
        # 同一份地形小于找片范围，按影像仍可出图。主动切回按区才拦截。
        d.service.store.update_task(d.tid, dict(task=dict(name="局部地形", reference_dem=config),
                                               bounds=dict(west=-.03, east=.03, south=-.03, north=.03),
                                               revision=2))
        for mode in ("ortho","dom"):
            snap = self.plan(cameras, mode=mode)
            self.assertTrue(snap["task_region"])
            self.assertTrue(snap["extent_evidence"]["reference_clipped"])
            with self.assertRaisesRegex(ValidationError, "研究区超出已绑定的参考 DEM.*按影像范围出图"):
                pp.make_plan(d.catalog, self.report, d.tid,
                             dict(mode=mode, resolution_m=5, image_ids=cameras, confirm_calibrated=True))
