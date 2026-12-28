"""用临时研究区与内存数据库核对生产分块建议，全程不读写影像。"""
import json
import sqlite3
import unittest
from types import SimpleNamespace

from planetary_workbench import coverage_grid, effective_coverage, production_grid, production_plan
from planetary_workbench.domain import ValidationError, validate_region


class TilingSuggestionTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        effective_coverage.ensure_schema(self.db)
        self.service = SimpleNamespace(
            searches=SimpleNamespace(connection=lambda: self.db),
            store=SimpleNamespace(get_task=lambda tid: dict(revision=7, region=self.region)))
        self.area(8192, 4096)

    def area(self, width, height):
        self.region = validate_region(dict(kind="polar_rectangle", pole="south", extent=[0, 0, width, height]))

    def save(self, **prefs):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO effective_settings VALUES(?,?,?)",
                            ("task", coverage_grid.key(self.region), json.dumps(prefs)))

    def suggest(self, mode="geometry", res=1, **kw):
        request = dict(mode=mode, resolution_m=res, **kw)
        return production_grid.recommend_tiles(self.service, "task", request)

    def test_grid_request_is_scoped_to_saved_aoi_and_accepted_by_real_options(self):
        self.save(mode="grid", rows=2, cols=4, edits=[dict(action="split", ids=["R1C1"])])
        plan = self.suggest()
        self.assertEqual((plan["revision"], plan["edits"], plan["tile_size"]), (7, 1, 2048))
        self.assertFalse(plan["warning"])
        opts = production_plan.options(dict(mode="geometry", resolution_m=1, image_ids=["input"],
                                            tile_size=plan["tile_size"]))
        grid = production_grid.make_grid(self.region, opts["resolution_m"], tile_size=opts["tile_size"])
        for key, value in grid["tiling"].items():
            self.assertEqual(value, plan["grids"][0][key])
        self.area(1024, 512)
        self.assertIn("暂无", self.suggest()["source"])
        self.assertEqual(self.suggest()["grids"][0]["max_length_m"], 1024)
        self.save(mode="grid", rows=2, cols=1)
        self.assertIn("原行列数", self.suggest()["warning"])

    def test_size_and_shared_edge_match_both_spacings(self):
        self.save(mode="size", size_km=2.5, sample_m=30, overlap_m=100)
        self.assertEqual(self.suggest("dem", 1)["tile_size"], 2048)
        shared = self.suggest("stereo_dom", 1, dem_resolution_m=4)
        self.assertEqual(shared["tile_size"], 512)
        image, dem = shared["grids"]
        self.assertEqual([g["resolution_m"] for g in (image, dem)], [1, 4])
        self.assertEqual((dem["rows"], dem["cols"]), (2, 4))
        self.assertEqual((dem["support"]["rows"], dem["support"]["cols"]), (3, 5))

    def test_support_may_require_larger_blocks_while_resolution_is_unchanged(self):
        self.area(4096, 2048)
        self.save(mode="size", size_km=.128)
        self.assertEqual(self.suggest("dem")["tile_size"], 128)
        self.assertEqual(self.suggest("ortho")["tile_size"], 256)
        self.assertIn("原边长过小", self.suggest("ortho")["warning"])
        self.area(4097, 2048)
        self.save(mode="size", size_km=.128)
        self.assertEqual(self.suggest("dem")["tile_size"], 256)
        self.assertEqual(self.suggest("dom", sun_m=512)["grids"][0]["support"]["rows"], 14)
        self.area(131070, 256)
        with self.assertRaisesRegex(ValidationError, "131072"):
            self.suggest("ortho")

    def test_follow_through_terrain_to_ortho_and_queue(self):
        from planetary_workbench import compute_chain, final_ortho
        self.save(mode="size", size_km=1.024)
        edge = self.suggest("dem", 4)["tile_size"]
        dem = production_grid.make_grid(self.region, 4, tile_size=edge)
        self.assertEqual(edge, 256)
        self.assertEqual(production_grid.inherited_edge(self.region, dem, 1), 1024)
        snap = dict(region=self.region, grids={"output": dem}, camera_solution={"version":1},
                    options={"mode":"dem","pairs":[1]}, targets={"settings":{"dom_m":1}})
        recipe = compute_chain.template(snap)
        self.assertEqual(recipe["stages"][1]["settings"]["tile_size"], 1024)
        self.assertEqual(dem["tiling"]["edge"], 256)
        raw = dict(image_ids=["a"], surface="stereo", resolution_m=1, follow_tiles=True)
        self.assertTrue(final_ortho.settings(raw)["follow_tiles"])
        with self.assertRaises(ValidationError):
            final_ortho.settings(dict(raw, tile_size=128))
        with self.assertRaises(ValidationError):
            production_grid.inherited_edge(self.region, {}, 1)

    def test_reject_inapplicable_inputs(self):
        for req in (dict(mode="camera"), dict(mode="mosaic"), dict(mode="stereo_dom"),
                    dict(mode="ortho", trace_m=550), dict(res=.01), dict(tile_size=128)):
            with self.subTest(req=req), self.assertRaises(ValidationError):
                self.suggest(**req)
