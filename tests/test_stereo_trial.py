"""真实 ASP 的运行入口与试匹配的窗选、诊断和计分边界。"""
import unittest

import numpy as np

from planetary_workbench.domain import ValidationError, rectangle
from planetary_workbench.match_site import average, choose
from planetary_workbench.production_grid import make_grid
from planetary_workbench.production_plan import options, processing_steps
from planetary_workbench.stereo_trial import compare, needs_reference, site_extent, resample, clip_grid
from planetary_workbench.stereo_windows import grid_points


BASE = dict(mode="stereo_dom",image_ids=["a","b"],resolution_m=1,dem_resolution_m=5,auto_margin=300)
IMAGES = [dict(level="calibrated",attached_camera=True,product_id=k) for k in ("a","b")]


def trial(**kw):
    return dict(BASE,trial=dict(methods=["asp_bm","local_mgm"],zone="center",width_m=800),**kw)


class TrialPlan(unittest.TestCase):
    def test_frozen_methods_share_camera_windows_and_optional_adjustment(self):
        for bundle in (True,False):
            opts = options(trial(bundle=bundle))
            self.assertEqual(options(opts),opts)
            rows = processing_steps(opts,IMAGES)
            self.assertEqual(sum(r["kind"]=="camera" for r in rows),2)
            self.assertEqual([r["id"] for r in rows[-2:]],["trial-asp_bm","trial-local_mgm"])
            self.assertTrue(all(r["kind"] not in ("dem","mosaic","ortho") for r in rows))
            self.assertIn("parallel_stereo",rows[-1]["tools"])
            self.assertIn("stereo",rows[-2]["tools"])
            self.assertEqual(rows[-1]["dependencies"],(["bundle"] if bundle else ["camera-01","camera-02"])+["trial-site"])
            if bundle:
                self.assertEqual(rows[-3]["dependencies"],["camera-01","camera-02","trial-site"])
            self.assertFalse(needs_reference(opts))

    def test_terrain_modes_and_trial_are_explicit(self):
        args=trial()
        args["trial"]["zone"]="steep"
        self.assertTrue(needs_reference(options(args)))
        for mode in ("map_mgm","map_bm"):
            opts=options(dict(BASE,matching=mode,map_spacing_m=1))
            self.assertTrue(needs_reference(opts))
            rows=processing_steps(opts,IMAGES)
            self.assertIn("mapproject_single",next(r for r in rows if r["kind"]=="stereo")["tools"])
        for data in [
            {"trial":{"methods":[]}},
            {"trial":{"methods":["asp_mgm","asp_mgm"]}},
            {"trial":{"methods":["bad"]}},
            {"matching":"local_mgm","map_spacing_m":2},
            {"matching":"map_bm"},
            {"trial":{"methods":["asp_mgm"],"zone":"unsafe"}},
            {"trial":{"methods":["asp_mgm"],"zone":"flat","width_m":1}},
            {"trial":{"methods":["asp_bm"]},"auto_margin":None},
            {"trial":{"methods":["asp_bm"]},"auto_margin":None,"windows":[[0,0,128,5000]]*2},
        ]:
            with self.subTest(data=data),self.assertRaises(ValidationError):
                options(dict(BASE,**data))

    def test_positioning_near_pole_never_leaves_frozen_grid(self):
        grid=make_grid(rectangle({"west":27.4,"east":28.7,"south":-89.108,"north":-89.087}),8)
        xmin,ymin,xmax,ymax=grid["extent"]
        extent=site_extent(grid,[xmax-1,ymin],512)
        self.assertEqual(extent,[xmax-512,ymin,xmax,ymin+512])
        area=clip_grid(grid,extent)
        self.assertEqual(area["width"],64)
        points=grid_points(area)
        self.assertGreater(len(points),5)
        self.assertTrue(all(27.39<lon<28.71 and -89.109<lat<-89.086 for lat,lon in points))
        projected=resample(area,1.5,128)
        self.assertLessEqual(projected["extent"][0],extent[0]-192)
        self.assertGreaterEqual(projected["extent"][3],extent[3]+192)

    def test_low_signal_texture_and_slope_selection(self):
        y,x=np.indices((40,40))
        g=dict(height=40,width=40,extent=[0,0,40,40],resolution_m=1)
        good=np.ones((40,40),bool)
        signal=np.where(x<15,.001*x,10+x).astype(float)
        signal[:,30:]=np.nan
        for zone in ("dark","weak"):
            found=choose(g,good,zone,8,[(signal,good)]*2)
            self.assertLess(found["point"][0],15)
            self.assertEqual(found["samples"],64)
        terrain=np.where(x<20,0,x*1.)
        flat=choose(g,good,"flat",8,[(terrain,good)])
        steep=choose(g,good,"steep",8,[(terrain,good)])
        self.assertLess(flat["score"],steep["score"])
        self.assertTrue(flat["point"][0]<20<steep["point"][0])
        avg,n=average(np.arange(1600).reshape((40,40)),good,4)
        self.assertEqual(n.min(),64)
        self.assertAlmostEqual(avg[0,0],avg[3,3])
        with self.assertRaises(ValueError):
            choose(g,~good,"flat",8,[(terrain,good)])

    def test_ranking_excludes_failed_and_invalid_and_does_not_replace_missing_with_zero(self):
        def row(key,coverage,p95,lr,seconds):
            disparity={"left_right_px":{"mean":lr} if lr is not None else None}
            cloud=dict(direct_percent=coverage,intersection_m={"p95":p95},disparity=disparity)
            return dict(id=key,kind="trial",result=dict(trial=dict(method=key,success=True,seconds=seconds,cloud=cloud)))
        records=[row("bm",80,.1,.2,9),row("mgm",92,.3,None,30),row("map",100,.01,.01,2),
                 dict(id="local",kind="trial",result=dict(trial=dict(success=False)))]
        result=compare(records,{"map":"已失效"})
        self.assertEqual((result["method"],result["eligible"],result["metrics"]),("mgm",2,["p95"]))
        self.assertIsNone(compare(records,{"bm","mgm","map"})["method"])
