import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from planetary_workbench.domain import ConflictError, ValidationError
from planetary_workbench.store import TaskStore
from planetary_workbench.selection_solver import Candidate, solve


def reference_sizes(a):
    todo = set(zip(*a.nonzero()))
    sizes = []
    while todo:
        stack = [todo.pop()]
        size = 0
        while stack:
            i, j = stack.pop()
            size += 1
            for cell in ((i+1,j), (i-1,j), (i,j+1), (i,j-1)):
                if cell in todo:
                    todo.remove(cell)
                    stack.append(cell)
        sizes.append(size)
    return sizes


class Holes(unittest.TestCase):
    def test_support_gaps_include_thin_cells_not_mask_holes(self):
        import numpy as np
        try:
            from osgeo import gdal
        except ImportError:
            self.skipTest("GDAL")
        from planetary_workbench.production_raster import support_gap
        mask=gdal.GetDriverByName("MEM").Create("",4,132)
        counts=gdal.GetDriverByName("MEM").Create("",4,132)
        area=np.ones((132,4),np.uint8)
        values=area*2
        values[126:131,1]=1
        values[125,0]=0
        values[127,1]=0
        area[130,1]=0
        mask.GetRasterBand(1).WriteArray(area)
        counts.GetRasterBand(1).WriteArray(values)
        req=dict(grid=dict(resolution_m=3),support_goal=dict(repeat=2,basis="disjoint"))
        metrics=support_gap(req,mask,counts)
        self.assertEqual(metrics,dict(repeat=2,basis="disjoint",missing_pixels=5,largest_gap_pixels=4,largest_gap_m2=36))

    def test_streaming_matches_flood_fill(self):
        import numpy as np
        from planetary_workbench.coverage_metrics import GapCounter
        rng = np.random.default_rng(23)
        for p in [0, .3, .51, .7, .95, 1]:
            for _ in range(10):
                gap = rng.random((32, 39)) < p
                sizes = reference_sizes(gap)
                counter = GapCounter()
                for strip in np.array_split(gap, 6):
                    counter.feed(strip)
                self.assertEqual(counter.largest, max(sizes,default=0))
                self.assertEqual(counter.pixels, int(gap.sum()))
                self.assertEqual(counter.report(1.5)["largest_gap_m2"], counter.largest*2.25)

    def test_selection_sites_do_not_cross_holes_or_diagonal_contacts(self):
        import numpy as np
        from planetary_workbench.coverage_metrics import largest_components
        rng=np.random.default_rng(171)
        for p in [0,.2,.6,.9,1]:
            a=rng.random((21,26))<p
            count,sites=largest_components(a)
            sizes=sorted(reference_sizes(a),reverse=True)
            self.assertEqual(count,len(sizes))
            self.assertEqual([int(item.sum()) for item in sites],sizes[:5])
            covered=np.zeros_like(a)
            for site in sites:
                self.assertFalse((site&(~a|covered)).any())
                self.assertEqual(len(reference_sizes(site)),1)
                covered|=site
        a=np.eye(8,dtype=bool)
        count,sites=largest_components(a,3)
        self.assertEqual(count,8)
        self.assertTrue(all(site[i,i] for i,site in enumerate(sites)))

    def test_gap_after_target_and_pruning(self):
        items = [Candidate((k,),10) for k in 'abc']
        masks = dict(a=0b11110000,b=0b0010,c=0b0100)
        opts = dict(gap_ok=lambda bits: (bits & 0b0110) != 0)
        plan = solve(items, masks, [], 255, target=50, **opts)
        self.assertTrue(plan['satisfied'])
        self.assertEqual(len(plan['chosen']),2)
        self.assertFalse(solve(items[:1], masks, [], 255, target=50, **opts)['satisfied'])

class TargetVersions(unittest.TestCase):
    def setUp(self):
        from planetary_workbench import production_targets as goals
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = TaskStore(Path(folder.name))
        self.tid = self.store.create_task({"name":"试算"})["id"]
        self.goals = goals
        self.settings = goals.presets()["standard"]["values"]

    def test_versions_isolated_and_checked(self):
        other = self.store.create_task({"name":"另一任务"})["id"]
        record = self.goals.save(self.store,self.tid,dict(version=0,settings=self.settings))
        self.assertEqual(record["version"],1)
        stale = dict(version=0,settings=None)
        with self.assertRaises(ConflictError):
            self.goals.save(self.store,self.tid,stale)
        self.assertEqual(self.goals.get(self.store, other)["version"],0)
        with self.assertRaises(ValidationError):
            self.goals.freeze(self.store,other,1)
        self.goals.save(self.store,self.tid,dict(version=1,settings=None))
        reopened=TaskStore(self.store.data_dir)
        self.assertIsNone(self.goals.get(reopened,self.tid)["settings"])
        self.assertEqual(record,self.goals.freeze(reopened,self.tid,1))

    def test_estimates_and_limits(self):
        for args in [dict(repeat=True),dict(coverage=float("nan")),dict(fills=["patch"]),
                     dict(budget=-1),dict(max_gap_m2=-3),dict(horizontal_m=0),dict(dem_m=False)]:
            with self.subTest(args=args), self.assertRaises(ValidationError):
                self.goals.validate(self.settings|args)
        values = dict(self.settings, vertical_m=7, budget=0, seconds_per_mpx=3.2)
        record = self.goals.save(self.store,self.tid,dict(version=0,settings=values))
        opts = dict(mode="precision", target=99, precision=dict(disparity=.6))
        self.goals.selection_inputs(opts,record)
        self.assertEqual(opts["target"],95)
        self.assertEqual(opts["precision"]["rmse"],7)
        self.assertEqual(opts["budget"],0)
        snapshot = dict(options={"mode":"dem"}, budget={}, warnings=[],targets=record,
                        images=[dict(samples=1000,lines=5000)])
        self.goals.predict(snapshot)
        self.assertEqual(snapshot["budget"]["estimated_seconds"],16)

    def test_disable_and_reapply_leave_old_snapshot_unchanged(self):
        values=dict(self.settings,repeat=2,repeat_basis="disjoint",budget=0,vertical_m=5,fills=["lola"])
        old=self.goals.save(self.store,self.tid,dict(version=0,settings=values))
        self.assertEqual(self.goals.save(self.store,self.tid,dict(version=1,settings=values)),old)
        options=dict(mode="precision",precision=dict(disparity=.5,pose=0))
        self.goals.selection_inputs(options,old)
        self.assertEqual(options["repeat_basis"],"disjoint")
        self.assertTrue(options["precision"]["allow_lola"])
        disabled=self.goals.save(self.store,self.tid,dict(version=1,settings=None))
        self.assertIsNone(self.goals.check(dict(targets=disabled),[]))
        with self.assertRaises(ValidationError):
            self.goals.freeze(self.store,self.tid,2)
        latest=self.goals.save(self.store,self.tid,dict(version=2,settings=dict(self.settings,vertical_m=6)))
        self.goals.selection_inputs(options,latest)
        self.assertNotIn("repeat_basis",options)
        self.assertIsNone(options["budget"])
        self.assertEqual(options["precision"],dict(disparity=.5,pose=0,spacing=10,rmse=6,allow_lola=False))
        self.assertEqual(self.goals.freeze(self.store,self.tid,1),old)

    def test_unknown_size_and_partial_pair_estimates(self):
        snapshot=dict(targets=dict(settings=dict(self.settings,seconds_per_mpx=2)),budget={},warnings=[],
                      options=dict(mode="dem",image_ids=["A","B","C"],pairs=[dict(left="A",right="B")]),
                      images=[dict(samples=1000,lines=1000),dict(samples=1000,lines=500),dict(samples=None,lines=123)])
        self.goals.predict(snapshot)
        self.assertEqual(snapshot["budget"],dict(input_mpx=1.5,estimated_seconds=3))
        snapshot["options"]["pairs"].append(dict(left="A",right="C"))
        self.goals.predict(snapshot)
        self.assertEqual(snapshot["budget"],dict(input_mpx=None,estimated_seconds=None))
        for field in ("coverage","max_gap_m2","dem_m","repeat","budget","vertical_m","seconds_per_mpx"):
            with self.subTest(field=field), self.assertRaises(ValidationError):
                self.goals.validate(self.settings|{field:"12 m"})

    def test_unverified_coverage_counts_cannot_pass_or_fail(self):
        settings=dict(self.settings,repeat=2,coverage=80)
        images=[dict(sensor="NAC",observation=k) for k in ("a","b")]
        step=dict(id="display",kind="mosaic",label="显示")
        snap=dict(targets=dict(version=1,settings=settings),images=images,steps=[step])
        raster=dict(area_pixels=100,valid_pixels=20,resolution_m=2)
        completed=[dict(id="display",result=dict(raster=raster))]
        def rows():
            return self.goals.check(snap,completed)["results"]
        for hist in ([80,0,100],[80,0,-1],[80,None,20],[80,False,20],None):
            raster["source_count_histogram"]=hist
            with self.subTest(hist=hist):
                self.assertIsNone(rows()[0]["coverage_ok"])
        raster["source_count_histogram"]=[80,0,20]
        self.assertFalse(rows()[0]["coverage_ok"])
        raster["valid_pixels"]=None
        self.assertEqual(rows(),[])
        raster["valid_pixels"]=100
        step["kind"]="dom_fusion"
        self.assertEqual(rows(),[])
        completed[0]["result"]["display"]=dict(eligible=dict(raster,source_count_histogram=[0,20,80]))
        self.assertTrue(rows()[0]["coverage_ok"])

    def test_contradictory_support_gap_stops_automatic_ortho(self):
        settings=dict(self.settings,repeat=2,max_gap_m2=0,coverage=80)
        snap=dict(targets=dict(version=1,settings=settings),images=[],options=dict(mode="terrain_fusion"),
                  steps=[dict(id="merged",kind="dem",label="地形")])
        support=dict(missing_pixels=20,repeat=2,basis="pairs",largest_gap_m2=0)
        pure=dict(area_pixels=100,valid_pixels=100,resolution_m=5,largest_gap_m2=0,support_gap=support)
        result=dict(raster=pure)
        completed=[dict(id="merged",result=result)]
        self.assertEqual(self.goals.check(snap,completed)["results"],[])
        result["fusion"]=dict(stereo=pure,histogram=dict(pairs=[0,20,80]))
        self.assertIsNone(self.goals.check(snap,completed)["results"][0]["gap_ok"])
        with self.assertRaisesRegex(ValidationError,"未核验"):
            self.goals.require_stereo(snap,completed)
        support["largest_gap_m2"]=25
        with self.assertRaisesRegex(ValidationError,"25"):
            self.goals.require_stereo(snap,completed)
        settings["max_gap_m2"]=25
        self.goals.require_stereo(snap,completed)


class TargetHandoff(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"),"需要 Node 运行表单逻辑")
    def test_dialog_roundtrip_and_late_responses(self):
        subprocess.run(["node",str(Path(__file__).with_name("targets_handoff.cjs"))],check=True,timeout=15)

    def test_precision_inclusive_threshold_and_unmeasurable_cells(self):
        import numpy as np
        from planetary_workbench.coverage_grid import RADIUS
        from planetary_workbench.selection_precision import Precision
        grid=SimpleNamespace(w=1,h=1,scale=1,extent=(-.5,-.5,.5,.5),
                             proj=f"+proj=laea +lon_0=0 +lat_0=0 +R={RADIUS} +units=m +no_defs",
                             expand=lambda bits:np.array([[bool(bits)]]))
        left=dict(scene="A",resolution=3,observer=[RADIUS+100000,0,0])
        right=dict(scene="B",resolution=3,observer=[RADIUS+100000,30000,0])
        opts=dict(spacing=10,rmse=1,disparity=.1,pose=0)
        # 3 × 0.1 / 0.3 数学上等于 1，浮点运算常得 1.0000000000000002。
        self.assertEqual(Precision(grid,opts).evaluate(left,right,1,16.7),(1,1.0))
        below=Precision(grid,dict(opts,rmse=.99999999))
        self.assertEqual(below.evaluate(left,right,1,16.7),(0,None))
        self.assertEqual((below.unknown,below.weak),(0,1))
        hidden=Precision(grid,opts)
        self.assertEqual(hidden.evaluate(left,dict(right,observer=[-RADIUS-100000,0,0]),1,16.7),(0,None))
        self.assertEqual((hidden.unknown,hidden.weak),(1,0))
        self.assertNotIn("交会弱或预计误差超标",hidden.summary()["reasons"])

