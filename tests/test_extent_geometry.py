"""随影像成图，仅用合成足迹、离线的微型原像和栅格头。"""
import unittest
from pathlib import Path
from unittest.mock import Mock

from planetary_workbench.dem_coverage import boundary_coverage
from planetary_workbench.domain import ValidationError
from planetary_workbench.production_extent import derive, MissingFootprints
from planetary_workbench.production_grid import make_grid, polar_projection
from planetary_workbench.production_inputs import describe_camera, reference
from test_shapefiles import AVAILABLE, WKT


def rectangle(w, s, e, n):
    ring = [[w, s], [w, n], [e, n], [e, s], [w, s]]
    return dict(type="Polygon", coordinates=[ring])


def estimate(ids, mode, outlines=None, *, pairs=None, **kwargs):
    opts = dict(mode=mode, resolution_m=5, image_ids=list(ids))
    if pairs:
        opts.update(pairs=[dict(left=a, right=b) for a, b in pairs], dem_resolution_m=8)
    return derive(None, "", opts, [dict(id=i) for i in ids], outlines=outlines, **kwargs)


def projected_header(x=-500, y=500, side=100, hemisphere="south"):
    return dict(geotransform=[x, 10, 0, y, 0, -10], width=side, height=side,
                wkt=polar_projection(hemisphere)[2])


@unittest.skipUnless(AVAILABLE, "需要投影和几何依赖")
class ExtentGeometry(unittest.TestCase):
    def test_trial_centres_follow_the_ordered_pair_not_union_or_subset_index(self):
        from types import SimpleNamespace
        from pyproj import Proj
        from planetary_workbench.stereo_trial import _choose
        outlines = {"a": rectangle(0, 0, .02, .01), "b": rectangle(.01, 0, .04, .01),
                    "c": rectangle(.03, 0, .05, .01)}
        opts = dict(mode="dem", image_ids=list("abc"), resolution_m=5, trial={"zone":"center"},
                    pairs=[dict(left="a",right="b"),dict(left="c",right="b")])
        region, evidence = derive(None, "", opts, [dict(id=i) for i in "abc"], outlines=outlines)
        grid = make_grid(region, 5)
        for pair, expected in (("cb",.035),("ab",.015),("bc",None)):
            ctx = SimpleNamespace(plan=dict(images=[dict(id=i) for i in pair], extent_evidence=evidence))
            if expected is None:
                with self.assertRaisesRegex(ValidationError, "共同试窗"):
                    _choose(ctx, grid, "center")
            else:
                xy = _choose(ctx, grid, "center")["point"]
                self.assertAlmostEqual(Proj(grid["proj"])(*xy, inverse=True)[0], expected, places=6)

    def test_pairwise_overlap_union_not_intersection_of_all(self):
        from shapely.geometry import Point, shape
        outlines = {"a": rectangle(0, 0, .02, .01), "b": rectangle(.01, 0, .04, .01),
                    "c": rectangle(.03, 0, .05, .01)}
        for mode in ("dem", "stereo_dom"):
            region, report = estimate("abc", mode, outlines, pairs=["ab", "bc"])
            self.assertEqual(report["pair_count"], 2)
            self.assertEqual(report["padding_m"], 16)
            self.assertEqual([s["id"] for s in report["sources"]], list("abc"))
            mask = shape(region["geometry"])
            for lon in (.015, .035):
                self.assertTrue(mask.covers(Point(lon, .005)))
            for lon in (.005, .025, .045):
                self.assertFalse(mask.covers(Point(lon, .005)))
        for mode in ("ortho", "dom", "geometry"):
            region, report = estimate("abc", mode, outlines)
            self.assertEqual(report["pair_count"], 0)
            self.assertTrue(shape(region["geometry"]).covers(Point(.025, .005)))
        with self.assertRaisesRegex(ValidationError, "第 2 对.*共同面积"):
            estimate("abc", "dem", outlines, pairs=["ab", "ac"])

    def test_use_registered_camera_grid_and_compatible_catalog_only(self):
        from test_processed_pairs import ProcessedPairs
        data = ProcessedPairs()
        self.addCleanup(data.doCleanups)
        data.setUp()
        self.addCleanup(data.service.downloads.close)

        def read(ids):
            images = []
            for key in ids:
                row = data.catalog.detail(data.tid, key)
                images.append({**reference(row), **describe_camera(Path(row["path"]), declared=True)})
            opts = dict(mode="dem", resolution_m=5, image_ids=ids)
            return derive(data.catalog, data.tid, opts, images)[1]

        calibrated = data.publish(data.raw, "calibrate")
        cameras = data.publish(calibrated, "camera", sampled=True)
        self.assertFalse(data.catalog.store.get_task(data.tid).get("region"))
        self.assertEqual([s["source"] for s in read(cameras)["sources"]], ["camera_grid"]*2)
        data.search(wrong_date=True)
        with self.assertRaisesRegex(ValidationError, "缺少可核实"):
            read(calibrated)
        data.search()
        self.assertEqual([s["source"] for s in read(calibrated)["sources"]], ["footprint"]*2)
        self.assertFalse(data.catalog.store.get_task(data.tid).get("region"))

    def test_camera_action_only_for_missing_non_attached_inputs(self):
        opts = dict(mode="dem", resolution_m=5, image_ids=["a", "b"])
        for attached in (True, False):
            with self.assertRaises(MissingFootprints) as raised:
                derive(None, "", opts, [dict(id="a"), dict(id="b", attached_camera=attached)],
                       outlines={"a": rectangle(10, 0, 11, 1)})
            self.assertEqual(raised.exception.can_prepare, not attached)
            self.assertIn("1 景", str(raised.exception))

    def test_only_sample_missing_ids_and_fail_closed(self):
        outline = rectangle(0, 0, .02, .01)
        sample = Mock(return_value={"b": outline})
        region, _ = estimate("ab", "dem", {"a": outline}, fallback=sample)
        sample.assert_called_once_with(["b"])
        self.assertGreater(make_grid(region, 5)["width"], 0)
        with self.assertRaisesRegex(ValidationError, "1 景.*b"):
            estimate("ab", "dem", {"a": outline}, fallback=lambda _: {})
        with self.assertRaises(ValidationError):
            estimate("ab", "dem", {"a": outline, "b": rectangle(0, 0, 0, 0)})
        with self.assertRaisesRegex(ValidationError, "缺少边界"):
            estimate("ab", "mosaic", headers={"a": projected_header()})

    def test_touching_only_part_does_not_grow_into_false_overlap(self):
        a = dict(type="MultiPolygon", coordinates=[
            rectangle(0, 0, .01, .01)["coordinates"], rectangle(.04, 0, .05, .01)["coordinates"]])
        b = rectangle(.005, 0, .04, .01)
        region, info = estimate("ab", "dem", dict(a=a, b=b))
        self.assertEqual(info["pair_count"], 1)
        self.assertLess(region["bounds"]["east"], .011)

    def test_antimeridian_and_clipped_partial_reference(self):
        outline = rectangle(179.8, -.1, -179.9, .1)
        region, _ = estimate("ab", "dem", dict(a=outline, b=outline))
        self.assertTrue(region["wraps"])
        self.assertLess(make_grid(region, 5)["width"], 1900)
        terrain = dict(geotransform=[179.85, .001, 0, .1, 0, -.001], width=180, height=100, wkt=WKT)
        region, report = estimate("a", "ortho", dict(a=outline), reference_header=terrain)
        self.assertTrue(report["reference_clipped"])
        self.assertTrue(region["wraps"])
        self.assertEqual(boundary_coverage(region, terrain)["status"], "boundary_samples_inside")
        self.assertLess(make_grid(region, 5)["width"], 1100)

    def test_nearly_global_reference_retains_correct_side_of_longitude_edge(self):
        outline = rectangle(-.05, -.1, .05, .1)
        terrain = dict(geotransform=[0, .1, 0, 1, 0, -.1], width=3000, height=20, wkt=WKT)
        region, report = estimate("a", "ortho", dict(a=outline), reference_header=terrain)
        self.assertTrue(report["reference_clipped"])
        self.assertEqual(boundary_coverage(region, terrain)["status"], "boundary_samples_inside")
        self.assertAlmostEqual(region["bounds"]["west"], 0)
        self.assertGreater(region["bounds"]["east"], .05)

    def test_polar_mosaic_outer_edges_and_unrelated_reference(self):
        for pole in ("north", "south"):
            headers = dict(a=projected_header(hemisphere=pole), b=projected_header(x=0, hemisphere=pole))
            region, info = estimate("ab", "mosaic", headers=headers)
            self.assertEqual(region["pole"], pole)
            self.assertEqual(info["padding_m"], 0)
            grid = make_grid(region, 5)
            self.assertEqual((grid["width"], grid["height"]), (300, 200))
        with self.assertRaisesRegex(ValidationError, "没有共同面积"):
            estimate("a", "mosaic", headers=headers, reference_header=projected_header(x=1500))

    def test_reference_around_pole_and_missing_polar_cap(self):
        from shapely.geometry import Point, shape
        for terrain, width, center in (
                (dict(geotransform=[-180, 1, 0, 90, 0, -1], width=360, height=180, wkt=WKT), 200, True),
                (dict(geotransform=[0, 1, 0, 0, 0, -.001], width=360, height=89995, wkt=WKT), 200, False),
                (dict(geotransform=[0, 1, 0, -89.99, 0, -.001], width=360, height=10, wkt=WKT), 122, True),
                (projected_header(-100, 100, 20), 40, True)):
            with self.subTest(geotransform=terrain["geotransform"]):
                region, info = estimate("a", "mosaic", headers=dict(a=projected_header()), reference_header=terrain)
                self.assertEqual(info["reference_clipped"], width != 200 or not center)
                self.assertEqual(boundary_coverage(region, terrain)["status"], "boundary_samples_inside")
                grid = make_grid(region, 5)
                self.assertEqual(grid["width"], width)
                self.assertEqual(shape(grid["mask"]).covers(Point(0, 0)), center)

    def test_polar_reference_meridian_sector_and_inner_edge(self):
        for west, south in ((-60, -89.99), (180, -90)):
            terrain = dict(geotransform=[west, .01, 0, -89.95, 0, -.001], width=12000,
                           height=round((-89.95-south)*1000), wkt=WKT)
            region, info = estimate("a", "mosaic", headers=dict(a=projected_header()), reference_header=terrain)
            self.assertTrue(info["reference_clipped"])
            self.assertEqual(boundary_coverage(region, terrain)["status"], "boundary_samples_inside")

    def test_polar_reprojection_keeps_all_five_curved_raster_edges(self):
        from shapely.geometry import Point, shape
        headers = {key: dict(geotransform=[i*.2, .001, 0, 85, 0, -.001], wkt=WKT, width=100, height=100)
                   for i, key in enumerate("abcde")}
        region, info = estimate("abcde", "mosaic", headers=headers)
        mask = shape(make_grid(region, 5)["mask"])
        project = polar_projection("north")[3]
        self.assertLessEqual(info["padding_m"], 5/4)
        for header in headers.values():
            west = header["geotransform"][0]
            for dx in (0, .05, .1):
                for lat in (84.9, 85):
                    self.assertTrue(mask.covers(Point(project(west+dx, lat))))
