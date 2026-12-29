"""所选有效区 → 成图。只用小型自造区域和临时栅格。"""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from planetary_workbench import production_scope,production_plan
from planetary_workbench.domain import ValidationError, validate_region
from planetary_workbench.effective_partitions import make
from planetary_workbench.production_grid import make_grid,recommend_tiles,inherited_edge
from test_production_rasters import REGION, PREFIX, AVAILABLE, prepare, wait_for


def selection(region,ids,**params):
    p=make(region,dict(mode="grid",rows=2,cols=2,overlap_m=40)|params)
    return dict(options=p.options,grid_key=p.grid.key,tile_ids=ids)


@unittest.skipUnless(AVAILABLE,"需要分区与投影依赖")
class ProductionScope(unittest.TestCase):
    def setUp(self):
        self.region=validate_region(REGION)

    def test_checked_cores_match_aoi_with_hole_and_disjoint_windows(self):
        from shapely.geometry import shape
        scope=selection(self.region,["R1C1","R3C3"],rows=3,cols=3)
        grid=make_grid(self.region,5,partition_scope=scope)
        area=shape(grid["mask"])
        self.assertEqual(len(area.geoms),2)
        self.assertAlmostEqual(area.area,2*202.1565**2,delta=20)
        partial=make_grid(self.region,5,partition_scope=dict(scope,tile_ids=["R2C2"]))
        center=shape(partial["mask"])
        self.assertEqual(len(center.geoms[0].interiors),1)
        self.assertLess(partial["width"],grid["width"])
        self.assertEqual(partial["wkt"],grid["wkt"])

    def test_stereo_camera_window_uses_frozen_subset_or_explicit_trial(self):
        from planetary_workbench.stereo_windows import location_points,ground_points
        region=self.region
        west=make_grid(region,5,partition_scope=selection(region,["R1C1"]))
        east=make_grid(region,5,partition_scope=selection(region,["R2C2"]))
        plan=dict(region=region,grids=dict(output=west))
        coords=location_points(plan)
        self.assertTrue(coords)
        self.assertTrue(all(lat>=-1e-6 and (lon>359 or lon<1e-6) for lat,lon in coords))
        self.assertEqual(location_points(plan,east),location_points(dict(plan,grids=dict(dem=east,output=west))))
        self.assertNotEqual(location_points(plan,east),coords)
        self.assertEqual(location_points(dict(region=region)),ground_points(region))

    def test_polar_and_dateline_subsets_share_parent_grid(self):
        from shapely.geometry import shape
        import shapely as sh
        for region in (dict(kind="polar_rectangle",pole="south",extent=[-500,-500,500,500]),
                       dict(kind="rectangle",bounds=dict(west=179.99,east=-179.99,south=-.01,north=.01))):
            region=validate_region(region)
            base=make_grid(region,5)
            scope=selection(region,["R1C1"])
            clips=[]
            for key in ("R1C1","R1C2","R2C1","R2C2"):
                part=make_grid(region,5,partition_scope=dict(scope,tile_ids=[key]))
                self.assertEqual(part["proj"],base["proj"])
                self.assertLess(part["width"],base["width"])
                self.assertTrue(all(n%5==0 for n in part["extent"]))
                clips.append(shape(part["mask"]))
            cover=sh.union_all(clips)
            self.assertLess(abs(sum(a.area for a in clips)-cover.area),1e-6)
            self.assertLess(cover.symmetric_difference(shape(base["mask"])).area,.5)

    def test_preview_and_different_output_resolutions_reuse_edits(self):
        region=validate_region(dict(kind="polar_rectangle",pole="north",extent=[-1000,-1000,1000,1000]))
        scope=selection(region,["M2"],edits=[dict(action="split",ids=["R1C1"]),
                                         dict(action="merge",ids=["R1C1.1","R1C1.2"])])
        task=SimpleNamespace(store=SimpleNamespace(get_task=lambda tid:dict(region=region,revision=1)))
        raw=dict(mode="stereo_dom",resolution_m=2,dem_resolution_m=4,partition_scope=scope)
        suggested=recommend_tiles(task,"task",raw)
        self.assertIn("仅所选 1 块",suggested["source"])
        self.assertTrue(all(o["max_length_m"]<=1010 for o in suggested["grids"]))
        opts=production_plan.options(dict(raw,image_ids=["A","B"],tile_size=512))
        dem=make_grid(region,4,tile_size=512,partition_scope=opts["partition_scope"])
        self.assertEqual(dem["partition_scope"],scope)
        edge=inherited_edge(region,dem,2)
        output=make_grid(region,2,tile_size=edge,partition_scope=dem["partition_scope"])
        self.assertEqual(edge,1024)
        self.assertLessEqual(output["height"],252)
        self.assertEqual(output,json.loads(json.dumps(output)))

    def test_previous_sampling_revision_keeps_exact_frozen_tile_geometry(self):
        from planetary_workbench import coverage_grid
        scope=selection(self.region,["R2C1"],sample_m=5)
        old=dict(scope,grid_key=coverage_grid.key(self.region,5,version=2))
        planned=make_grid(self.region,20,partition_scope=scope)
        restored=make_grid(self.region,20,partition_scope=old)
        self.assertEqual(restored["partition_scope"],old)
        self.assertEqual(restored["mask"],planned["mask"])
        with self.assertRaises(ValidationError):
            make_grid(self.region,20,partition_scope=dict(old,options=dict(old["options"],sample_m=6)))

    def test_no_implicit_fallback_to_entire_task(self):
        scope=selection(self.region,["R1C1"])
        for change in (dict(tile_ids=[]),dict(tile_ids=["R0C0"]),dict(tile_ids=["R1C1","R1C1"]),
                       dict(grid_key="f"*64),dict(options=dict(scope["options"],sample_m=7)),
                       dict(tile_ids=["/tmp/bad"]),dict(geometry="injected")):
            with self.subTest(change=change),self.assertRaises(ValidationError):
                make_grid(self.region,20,partition_scope=scope|change)

    @unittest.skipUnless(PREFIX,"需要 GDAL 前缀")
    def test_mosaic_output_is_clipped_to_selected_tiles(self):
        with tempfile.TemporaryDirectory() as d:
            svc,tid,ids=prepare(Path(d),PREFIX)
            try:
                region=svc.store.get_task(tid)["region"]
                scope=selection(region,["R1C1","R2C2"])
                opts=dict(mode="mosaic",resolution_m=30,confirm_ortho=True,image_ids=ids,partition_scope=scope)
                jobs=svc.production
                plan=jobs.plan(tid,opts)
                self.assertTrue(plan["runnable"],plan["blockers"])
                run=jobs.start(tid,{"options":opts,"hash":plan["hash"]})
                state=wait_for(jobs,tid,run["id"],timeout=25)
                self.assertEqual(state["status"],"succeeded",state.get("error"))
                grid=state["snapshot"]["grids"]["output"]
                self.assertEqual(grid["partition_scope"],production_scope.validate(scope))
                result=state["completed"][0]["result"]["raster"]
                self.assertEqual(result["area_pixels"],192)
                self.assertEqual(result["valid_pixels"],192)
                self.assertEqual(state["registered_steps"], ["mosaic"])
                self.assertEqual(state["auto_register"]["added"], 1)
            finally:
                svc.downloads.close()
                svc.results.close()
