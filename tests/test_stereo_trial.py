"""真实 ASP 的运行入口与试匹配的窗选、诊断和计分边界。"""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from planetary_workbench import stereo_trial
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
    def test_trial_checks_actual_pixel_centres_in_the_clipped_area(self):
        from shapely.geometry import MultiPolygon, box, mapping
        def grid(shape, n=1024):
            return dict(width=n, height=n, extent=[0,0,n,n], resolution_m=1,
                        mask=mapping(MultiPolygon([shape])))
        outer=box(0,0,1024,1024)
        thin=grid(outer.difference(box(.4,.4,1023.6,1023.6)))
        small=grid(box(.01,.01,.3,.3),1)
        centre=dict(zone="center",width_m=256)
        for settings in [centre,dict(zone="area"),dict(zone="weak",width_m=256),
                         dict(centre,zone="weak",zones=["weak","center"])]:
            for candidate in [thin,small]:
                with self.subTest(settings=settings),self.assertRaisesRegex(ValidationError,"像元中心.*孔洞.*DEM"):
                    stereo_trial.check_trial_grid(candidate,settings)
        valid=grid(outer.difference(box(100,100,924,924)))
        stereo_trial.check_trial_grid(valid,centre)
        # 大范围两端有有效格子，中心窄带没有。不能用全区证据认可中心窗。
        strip=grid(box(0,511.8,1024,512.2).union(box(0,400,20,624)).union(box(1004,400,1024,624)))
        stereo_trial.check_trial_grid(strip,dict(zone="area"))
        with self.assertRaisesRegex(ValidationError,"像元中心"):
            stereo_trial.check_trial_grid(strip,centre)
        extent=site_extent(valid,stereo_trial._choose(None,valid,"center")["point"],256)
        self.assertEqual(clip_grid(valid,extent)["mask"],valid["mask"])
        self.assertEqual(valid["extent"],[0,0,1024,1024])
        # 只有末端一个格心也应允许，不得按面积或抽样命中数额外设门槛。
        stereo_trial.check_trial_grid(grid(box(1023.4,.4,1023.6,.6)),dict(zone="area"))

    def test_trial_centre_preflight_precedes_source_and_tool_access(self):
        from planetary_workbench.production_plan import make_plan
        region=rectangle(dict(west=0,east=.00001,south=0,north=.00001))
        catalog=SimpleNamespace(store=SimpleNamespace(get_task=lambda _:dict(region=region)))
        with self.assertRaisesRegex(ValidationError,"没有研究区像元中心"):
            make_plan(catalog,dict(selected_prefix="unused"),"test",trial())

    def test_trial_size_limit_applies_to_final_dem_not_raw_scene_or_single_edge(self):
        from shapely.geometry import box, mapping
        import shapely
        # 只传网格描述，不生成栅格。格数刚好达上限的窗允许，增一列即拒绝。
        grid=dict(width=4097,height=4096,extent=[0,0,4097,4096],resolution_m=1,
                  mask=mapping(box(0,0,4097,4096)))
        for zone in ("weak","center"):
            stereo_trial.check_trial_grid(grid,dict(zone=zone,width_m=4096))
            with self.assertRaisesRegex(ValidationError,"DEM 网格过大"):
                stereo_trial.check_trial_grid(grid,dict(zone=zone,width_m=4096.001))
        with self.assertRaisesRegex(ValidationError,"DEM 网格过大"):
            stereo_trial.check_trial_grid(grid,dict(zone="area"))
        # 恢复旧运行也须在调用影像选窗工具前拒绝必然超限的位置。
        ctx=SimpleNamespace(plan=dict(grids=dict(dem=grid)),grid={},step={},
                            opts=dict(trial=dict(zone="dark",width_m=4097)))
        with self.assertRaisesRegex(ValidationError,"DEM 网格过大"):
            stereo_trial.prepare(ctx)
        for w,h in [(131072,1),(1,131072)]:
            # 极窄窗口只有末端一个格心，不能漏判，也不分配整行或整列。
            narrow=dict(grid,width=w,height=h,extent=[0,0,w,h],mask=mapping(box(w-.6,.4,w-.4,.6)))
            with patch.object(shapely,"intersects_xy",wraps=shapely.intersects_xy) as calls:
                stereo_trial.check_trial_grid(narrow,dict(zone="area"))
            self.assertLessEqual(max(np.size(a)*np.size(b) for (_,a,b),_ in calls.call_args_list),65536)

    def test_decimal_grid_centres_and_hole_pruning(self):
        from shapely.geometry import box, mapping
        import shapely
        # 西、北起算分别恰好落在正、负方向的小数边界。
        cell=dict(width=1,height=1,extent=[.1,-.2,.2,-.1],resolution_m=.1)
        good=dict(cell,mask=mapping(box(.11,-.15,.15,-.11)))
        bad=dict(cell,mask=mapping(box(.11,-.15,.149999,-.11)))
        stereo_trial.check_trial_grid(good,dict(zone="area"))
        with self.assertRaisesRegex(ValidationError,"像元中心"):
            stereo_trial.check_trial_grid(bad,dict(zone="area"))
        ring=box(0,0,512,512).difference(box(.4,.4,511.6,511.6))
        hollow=dict(width=512,height=512,extent=[0,0,512,512],resolution_m=1,mask=mapping(ring))
        with patch.object(shapely,"intersects_xy",wraps=shapely.intersects_xy) as visits:
            with self.assertRaisesRegex(ValidationError,"像元中心"):
                stereo_trial.check_trial_grid(hollow,dict(zone="area"))
            visits.assert_not_called()

    def test_bad_centre_does_not_block_independent_positions_or_change_frozen_plan(self):
        from shapely.geometry import box, mapping
        from planetary_workbench import production_plan
        strip=box(0,31.8,128,32.2).union(box(0,10,15,54)).union(box(113,10,128,54))
        grid=dict(width=128,height=64,extent=[0,0,128,64],resolution_m=1,mask=mapping(strip))
        spec=trial()
        spec.update(dem_resolution_m=1)
        spec["trial"].update(width_m=32,zones=["center","weak"])
        task=dict(name="test",revision=1,region=rectangle(dict(west=0,east=1,south=0,north=1)))
        catalog=SimpleNamespace(store=SimpleNamespace(get_task=lambda _:task,data_dir=Path.cwd()))
        images=[dict(row,name=row["product_id"],size=10,samples=128,lines=64) for row in IMAGES]
        with (patch.object(production_plan,"make_grid",return_value=grid),
              patch.object(production_plan,"_images",return_value=images),
              patch.object(production_plan,"_environment",return_value={}),
              patch("shutil.disk_usage",return_value=SimpleNamespace(free=10**12))):
            plan=production_plan.make_plan(catalog,dict(selected_prefix="unused",auxiliary=[]),"test",spec)
        self.assertTrue(plan["runnable"])
        self.assertIn("中心窗没有",plan["extent_warnings"][0])
        self.assertNotIn(plan["extent_warnings"][0],plan["snapshot"]["warnings"])
        self.assertNotIn("process_note_indices",plan["snapshot"])
        notes,alerts=[],[]
        for i,w in enumerate(plan["snapshot"]["warnings"]):
            (notes if i in plan["process_note_indices"] else alerts).append(w)
        self.assertEqual(len(notes),3)
        self.assertIn("MGM 按瓦片","".join(notes))
        self.assertIn("外扩 300","".join(notes))
        self.assertIn("交会误差不能代替","".join(alerts))
        self.assertIn("综合推荐","".join(alerts))
        with self.assertRaisesRegex(ValidationError,"像元中心"):
            stereo_trial.check_trial_grid(grid,dict(zone="center",width_m=32))
        # 运行时逐窗检查。相同位置只查一次格心，不能复用其他影像的实际相机窗口。
        ctx=SimpleNamespace(plan=plan["snapshot"],grid={},step=dict(zone="center"),
                            opts=plan["snapshot"]["options"],work=Path("unused"),
                            dependency=lambda *a:None,deliver=lambda *a:None)
        with (patch.object(stereo_trial,"atomic_json"),
              patch.object(stereo_trial,"_may_have_pixel",wraps=stereo_trial._may_have_pixel) as hits,
              patch("planetary_workbench.stereo_windows.locate",return_value={"window":[0,0,64,64]}) as locate):
            with self.assertRaisesRegex(ValidationError,"像元中心"):
                stereo_trial.prepare(ctx)
            locate.assert_not_called()
            ctx.step["zone"]="weak"
            with patch.object(stereo_trial,"_choose",return_value={"point":[8,32]}):
                for _ in range(2):
                    self.assertEqual(stereo_trial.prepare(ctx)["site"]["extent"],[0,16,32,48])
            self.assertEqual(hits.call_count,2)
            self.assertEqual(locate.call_count,4)
        self.assertEqual(production_plan.fingerprint(ctx.plan),plan["hash"])

    def test_multiple_zones_keep_distinct_camera_windows(self):
        from planetary_workbench.production_plan import estimate
        images=[dict(i,size=10,samples=8000,lines=8000) for i in IMAGES]
        grid=dict(output=dict(width=1000,height=1000))
        zones=["center","dark","weak","steep","flat"]
        for bundle in (False,True):
            raw=trial(bundle=bundle)
            old=options(raw)
            raw["trial"]["zones"]=zones
            opts=options(raw)
            self.assertEqual(options(opts),opts)
            self.assertTrue(needs_reference(opts))  # DEM-dependent site isn't the first one
            self.assertGreater(estimate(images,opts,grid),estimate(images,old,grid))
            rows=processing_steps(opts,images)
            self.assertEqual(sum(r["kind"]=="camera" for r in rows),2)
            self.assertEqual(len(rows),len({s["id"] for s in rows}))
            for z in zones:
                group=[s for s in rows if s.get("zone")==z]
                site=group[0]
                self.assertEqual(site["id"],"trial-site-"+z)
                self.assertEqual("mapproject_single" in site["tools"],z in ("weak","dark"))
                self.assertEqual([s["method"] for s in group[-2:]],opts["trial"]["methods"])
                for step in group[-2:]:
                    deps=["bundle-"+z] if bundle else ["camera-01","camera-02"]
                    self.assertEqual(step["dependencies"],[*deps,site["id"]])
                if bundle:
                    self.assertEqual(group[1]["dependencies"],["camera-01","camera-02",site["id"]])

    def test_multi_window_plan_rejects_ambiguous_or_manual_positions(self):
        for groups in (None,[],["center"],["center","center"],["center","area"],["center",{}],
                       ["center","outside"],["weak","dark"],"center,dark"):
            raw=trial()
            raw["trial"]["zones"]=groups
            with self.subTest(groups=groups),self.assertRaises(ValidationError):
                options(raw)
        raw=trial(windows=[[0,0,256,256]]*2,auto_margin=None)
        raw["trial"]["zones"]=["center","weak"]
        with self.assertRaises(ValidationError):
            options(raw)

    def test_multiple_window_summary_requires_repeated_comparisons_and_complete_winner(self):
        from planetary_workbench.production_pairs import trials
        cfg=dict(zones=["center","weak","dark"],methods=["asp_bm","asp_mgm","local_mgm"])
        opts=options(dict(BASE,trial=cfg))
        steps=processing_steps(opts,IMAGES)
        snap=dict(options=opts,steps=steps)
        records={}
        for step in steps:
            key=step["id"]
            if step["kind"]=="trial_site":
                i=cfg["zones"].index(step["zone"])
                result=dict(site=dict(extent=[i,0,i+1,1]))
            elif step["kind"]=="trial":
                method=step["method"]
                direct=dict(asp_bm=80,asp_mgm=90,local_mgm=60)[method]
                cloud=dict(direct_percent=direct,disparity={},intersection_m=dict(p95=2))
                result=dict(trial=dict(success=True,seconds=3,method=method,cloud=cloud))
            else:
                continue
            records[key]=dict(id=key,kind=step["kind"],result=result)
        def summary(invalid=None):
            return trials(snap,dict(completed=list(records.values())),invalid or {})
        self.assertEqual(summary()["method"],"asp_mgm")
        # Highest direct coverage on its two good sites must not compensate
        # for a failed third site, even with excellent run times.
        last=records["trial-asp_mgm-dark"]["result"]["trial"]
        last.update(success=False,seconds=0)
        row=summary()
        self.assertEqual(row["method"],"asp_bm")
        self.assertEqual(row["ranking"][-1]["successes"],2)
        self.assertIsNone(row["ranking"][-1]["score"])
        last["success"]=True
        last["cloud"]["inside_points"]=None
        self.assertEqual(summary()["method"],"asp_bm")
        del last["cloud"]["inside_points"]
        del last["cloud"]["direct_percent"]
        self.assertEqual(summary()["method"],"asp_bm")
        records["trial-local_mgm-dark"]["result"]["trial"]["success"]=False
        records["trial-asp_bm-center"]["result"]["trial"]["success"]=False
        self.assertIsNone(summary()["method"])
        self.assertIn("所有可用窗口",summary()["reason"])
        self.assertIsNone(summary({"trial-asp_mgm-center":"损坏"})["method"])
        records["trial-site-dark"]["result"]["site"]["extent"]=[0,0,1,1]
        records["trial-site-weak"]["result"]["site"]["extent"]=[0,0,1,1]
        row=summary()
        self.assertEqual(row["usable"],1)
        self.assertEqual([w["status"] for w in row["windows"]],["partial","duplicate","duplicate"])
        self.assertIsNone(row["method"])
        del records["trial-asp_bm-weak"]
        self.assertEqual(summary()["windows"][1]["status"],"pending")
        self.assertIsNone(summary()["method"])

    def test_overlap_counts_a_site_once_regardless_of_run_order(self):
        from types import SimpleNamespace
        from planetary_workbench.production_pairs import _trial_outcome,trials
        from planetary_workbench.stereo_trial import compare_windows
        from itertools import permutations
        zones=["center","weak","dark"]
        extents={"center":[0,0,256,256],"weak":[1,0,257,256],"dark":[300,0,556,256]}
        config=dict(methods=["asp_mgm","local_mgm"],zones=zones)
        steps=[]
        records={}
        for zone in zones:
            for method in [None]+config["methods"]:
                key=f"{zone}-{method}"
                kind="trial" if method else "trial_site"
                step=dict(id=key,zone=zone,kind=kind,method=method)
                steps.append(step)
                result=dict(site=dict(extent=extents[zone]))
                if method:
                    cloud=dict(direct_percent=100,disparity={},intersection_m=dict(p95=.2))
                    result=dict(trial=dict(success=True,method=method,seconds=2,cloud=cloud))
                records[key]=dict(id=key,kind=kind,result=result)
        def compare_sites(sites):
            return compare_windows(dict(config,zones=sites),steps,records,{},{})

        pair=compare_sites(zones[:2])
        self.assertEqual(pair["usable"],1)
        self.assertIsNone(pair["method"])
        self.assertAlmostEqual(pair["windows"][1]["overlap_fraction"],255/256)
        self.assertIn("重叠",pair["windows"][1]["reason"])
        tied=compare_sites(zones)
        self.assertIsNone(tied["method"],"a method name cannot break a tie")
        self.assertIsNone(tied["windows"][0]["method"])
        self.assertIsNone(tied["crop_overlap"])
        first=records["center-None"]["result"]["site"]
        last=records["dark-None"]["result"]["site"]
        first["windows"]=[[40,0,400,400],[0,20,400,400]]
        last["windows"]=[[0,0,400,400],[0,0,400,400]]
        self.assertEqual(compare_sites(zones)["crop_overlap"],[.9,.95])
        first["windows"][0][3]=None
        self.assertIsNone(compare_sites(zones)["crop_overlap"])
        self.assertEqual(tied["tie_break"],"tied")
        record=records["center-local_mgm"]["result"]["trial"]
        record.pop("seconds")
        self.assertEqual(compare_sites(zones)["tie_break"],"missing_time")
        self.assertIsNone(compare_sites(zones)["method"])
        record["seconds"]=1
        row=compare_sites(zones)
        self.assertEqual((row["tie_break"],row["method"]),("seconds","local_mgm"))
        self.assertTrue(row["windows"][0]["time_decided"])
        extents["weak"][:]=extents["center"]
        records["weak-local_mgm"]["result"]["trial"]["success"]=False
        for order in permutations(zones):
            opts=dict(trial=dict(config,zones=list(order)))
            ctx=SimpleNamespace(plan=dict(options=opts,steps=steps),opts=opts,state=dict(completed=list(records.values())))
            summary=trials(ctx.plan,ctx.state,{})
            self.assertEqual(summary["usable"],2)
            self.assertEqual(summary["method"],"local_mgm")
            self.assertEqual(_trial_outcome(ctx,{})["status"],"partial")
            self.assertTrue(next(w for w in summary["windows"] if w["zone"]=="weak")["duplicate_partial"])
        extents["weak"][:]=[128,0,384,256]
        self.assertEqual(compare_sites(zones[:2])["max_overlap"],.5)
        extents["weak"][:]=[163,85,213,147]
        self.assertEqual(compare_sites(zones[:2])["usable"],1)
        # Keep two distinct extremes instead of the bridge overlapping both.
        extents["weak"][:]=[-120,0,136,256]
        extents["dark"][:]=[120,0,376,256]
        summary=compare_sites(zones)
        self.assertEqual(summary["usable"],2)
        self.assertEqual(summary["windows"][0]["status"],"duplicate")
        self.assertAlmostEqual(summary["max_overlap"],16/256)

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

    def test_decimal_pixel_edges_at_trial_size_limit(self):
        for start,end in ((.3,384.3),(-384.3,-.3)):
            grid={"extent":[start,0,end,100],"resolution_m":.1}
            self.assertEqual(resample(grid,.1,128)["width"],4096)
            grid["extent"][2]=end+.0001
            self.assertEqual(resample(grid,.1,128)["width"],4097)
        grid={"extent":[0,0,140,140],"resolution_m":1.4}
        self.assertEqual(site_extent(grid,[0,0],60.2),[0,0,60.2,60.2])

    def test_oversized_preprojection_only_fails_affected_method(self):
        with tempfile.TemporaryDirectory() as root:
            ctx=SimpleNamespace(step={"method":"map_mgm"},opts={"map_spacing_m":.1},
                                work=Path(root),deliver=lambda *_:None)
            def trial_projection(*_):
                return stereo_trial._project(ctx,{"extent":[0,0,600,600]},[],True)
            with patch.object(stereo_trial,"execute",side_effect=trial_projection):
                record=stereo_trial.run(ctx)["trial"]
            self.assertFalse(record["success"])
            self.assertIn("预投影网格过大",record["failure"])
            with patch.object(stereo_trial,"execute",side_effect=ValidationError("输入已变")):
                with self.assertRaisesRegex(ValidationError,"输入已变"):
                    stereo_trial.run(ctx)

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
        empty=compare(records,{"bm","mgm","map"})
        self.assertIsNone(empty["method"])
        self.assertEqual(empty["metrics"],[])
