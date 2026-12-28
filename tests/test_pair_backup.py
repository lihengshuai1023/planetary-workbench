"""A deliberate overlap, an unrelated backup and a useful backup on a tiny DEM."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from test_production_pairs import BranchTests as _Branch,make
from test_production_rasters import REGION
from planetary_workbench.domain import validate_region
from planetary_workbench.production_grid import make_grid
from planetary_workbench import pair_backup as pb, production_pairs

try:
    import numpy as np
    from osgeo import gdal
    from planetary_workbench import production_raster as raster
except ImportError:
    np=None


@unittest.skipIf(np is None,"需要 GDAL")
class Backups(unittest.TestCase):
    def test_rerank_then_stop_and_reopen(self):
        sim=_Branch()
        sim.setUp()
        self.addCleanup(sim.doCleanups)
        main,old=make()["pairs"]
        rows=[main,dict(old,backup_for=0,backup_below=95),
              dict(left="a",right="c",backup_for=0,backup_below=95)]
        # BranchTests has a two-pair helper. Build the third branch explicitly.
        ctx=sim.ctx
        ctx.opts=make(rows)
        grid=make_grid(validate_region(REGION),30,kind="dem")
        h,w=grid["height"],grid["width"]
        ctx.plan.update(grids={"output":grid},options=ctx.opts,
                        steps=production_pairs.steps(ctx.opts,ctx.plan["images"]))
        ctx.env["prefix"]=sys.prefix
        ctx.fds=()
        data=dict(samples=2,scale=30,proj=grid["proj"],left=grid["extent"][0],top=grid["extent"][3],width=w,
                  at=pb._encode(np.array([w*2+2,w*2+w-3],"<u4")),weight=pb._encode(np.array([1,1],"<u4")),
                  expected={"old":"AQ==","useful":"Ag=="})
        ctx.plan["camera_review"]=dict(details=[dict(key=k) for k in ("main","old","useful")],spatial_support=data)
        numbers=[]
        repaired=False
        def stage(worker):
            if worker.step["kind"]!="dem":
                return sim.stage(worker)
            p=worker.step["pair"]["number"]
            numbers.append(p)
            a=np.full((h,w),-1e30,dtype="f4")
            if p==1:
                a[:,:w if repaired else w//2]=12
            elif p==3:
                a[:,w//2:]=34
            ds=raster.make_tiff(str(worker.work/"tiny.tif"),grid)
            ds.GetRasterBand(1).WriteArray(a)
            ds=None
            worker.deliver("tiny.tif","dem.tif")
            return dict(raster=dict(coverage_percent=100 if repaired and p==1 else 50))
        from planetary_workbench.production_worker import STAGES
        with patch.dict(STAGES,{"dem":stage}):
            for iteration in range(2):
                self.assertEqual(production_pairs.run(ctx)["status"],"succeeded")
                self.assertEqual(numbers,[1,3])
                a,b,c=production_pairs.status(ctx.plan,ctx.state,{})
                self.assertEqual(b["status"],"standby")
                self.assertEqual(c["spatial"]["estimated_gain"],50)
                self.assertTrue(b["spatial"]["satisfied"])
                self.assertEqual(b["spatial"]["available"],b["spatial"]["area"])
                self.assertLess(b["spatial"]["area"],h*w)  # preserve the hole
                self.assertEqual(production_pairs.match_steps(ctx.plan,ctx.state["completed"])[-1]["id"],c["dem"])
            # A targeted retry of the primary must re-check the union with
            # the retained replacement, not report its dormant sibling as failed.
            (ctx.run/"results"/a["dem"]/"dem.tif").write_bytes(b"broken")
            ctx.state.update(retry_pair=a["id"],pending_errors={a["dem"]:"damaged"})
            self.assertEqual(production_pairs.run(ctx)["status"],"succeeded")
            self.assertEqual(numbers,[1,3,1])
            self.assertEqual(ctx.state["branch_errors"],{})
            self.assertTrue(ctx.state["backup_spatial"][b["id"]]["satisfied"])

            # The primary now satisfies the threshold on its own. Old
            # estimates belong only to branches that were actually run.
            repaired=True
            (ctx.run/"results"/a["dem"]/"dem.tif").write_bytes(b"broken")
            ctx.state.update(retry_pair=a["id"],pending_errors={a["dem"]:"damaged"})
            self.assertEqual(production_pairs.run(ctx)["status"],"succeeded")
            self.assertEqual(numbers,[1,3,1,1])
            a,b,c=production_pairs.status(ctx.plan,ctx.state,{})
            self.assertEqual(b["status"],"standby")
            self.assertNotIn("spatial",b)
            self.assertNotIn("trigger",b)
            self.assertEqual(c["spatial"]["estimated_gain"],50)

    def test_missing_direct_points_drive_standby_even_on_filled_dem(self):
        # The raster was interpolated everywhere, but only the left sample
        # has a measured point. Candidate #3 reaches the other sample.
        data=dict(samples=2,weight=pb._encode(np.array([1,1],"<u4")),
                  expected={"left":"AQ==","right":"Ag=="})
        report=dict(details=[dict(key=k) for k in ("main","left","right")],spatial_support=data)
        candidates=[dict(id=key,number=i,backup_for="first",backup_below=90)
                    for i,key in enumerate(("left","right"),2)]
        done={"dem-first":dict(result={"raster":{"coverage_percent":100}}),
              "stereo-first":dict(result={"cloud":{"direct_percent":50}})}
        def observe(entries,evidence):
            return dict(area_pixels=2,valid_pixels=2,direct_pixels=1,largest_gap_m2=0),np.array([6,2],"u1")
        ranked=pb.evaluate(report,dict(backup_limits={"min_direct":80}),candidates,done,observe)
        self.assertEqual(ranked[0][1]["id"],"right")
        self.assertEqual([r[-1]["estimated_gain"] for r in ranked],[50,0])
        self.assertIn("直接落点",ranked[0][2])

    def test_unknown_quality_is_not_replaced_by_high_coverage(self):
        candidate=dict(id="third",number=3,backup_for="first",backup_below=80)
        done={"dem-"+s:dict(result={"raster":{"coverage_percent":100}}) for s in ("first","second")}
        done.update({"stereo-"+s:dict(result={"cloud":{}}) for s in ("first","second")})
        ranked=pb.evaluate({},dict(backup_limits={"max_lr_px":.5}),[candidate],done,
                           lambda *_:self.fail("unverified evidence must not be used"),["second"])
        self.assertEqual(ranked[0][-1]["decision"],"run")
        self.assertIn("未知",ranked[0][-2])

    def rank(self,codes,limits,*,coverage=95,valid=7,direct=5,gap=2):
        # One large predicted swath and two sparse alternatives. Bit 4
        # indicates point support, bit 8 the largest four-connected DEM hole.
        data=dict(samples=3,weight=pb._encode(np.array([5,2,1],"<u4")),
                  expected={"broad":"AQ==","medium":"Ag==","small":"BA=="})
        report=dict(details=[dict(key=k) for k in ("main","broad","medium","small")],spatial_support=data)
        choices=[dict(id=k,number=i,backup_for="first",backup_below=coverage)
                 for i,k in enumerate(data["expected"],2)]
        raster=dict(area_pixels=8,valid_pixels=valid,largest_gap_m2=gap)
        done={"dem-first":dict(result={"raster":raster}),
              "stereo-first":dict(result={"cloud":{"direct_percent":None if direct is None else direct*12.5}})}
        def observe(*_):
            return dict(raster,direct_pixels=direct),np.array(codes,"u1")
        return pb.evaluate(report,dict(backup_limits=limits),choices,done,observe)

    def test_rank_by_unsatisfied_spatial_conditions_only(self):
        for threshold in (0,45,62.5):
            ranked=self.rank([2,6,5],{"min_direct":threshold})
            self.assertEqual(ranked[0][1]["id"],"small")
            self.assertEqual(ranked[0][-1]["basis"],["dem"])
            self.assertEqual(ranked[0][-1]["estimated_gain"],12.5)
        # A direct point that didn't survive gridding can't add another
        # occupied cell. The DEM coverage threshold is already met.
        ranked=self.rank([5,2,6],{"min_direct":75},coverage=80)
        self.assertEqual(ranked[0][1]["id"],"medium")
        self.assertEqual(ranked[0][-1]["basis"],["direct"])
        self.assertEqual(ranked[0][-1]["estimated_gain"],25)
        ranked=self.rank([2,2,2],{"min_direct":75},coverage=80,direct=None)
        self.assertTrue(ranked[0][-1]["direct_unknown"])
        self.assertNotIn("estimated_gain",ranked[0][-1])
        self.assertEqual(ranked[0][-1]["decision"],"run")

    def test_only_prioritize_largest_component_if_limit_exceeded(self):
        for limit,winner in [(1,"small"),(2,"broad")]:
            ranked=self.rank([1,6,9],{"max_gap_m2":limit})
            self.assertEqual(ranked[0][1]["id"],winner)
            if limit<2:
                self.assertEqual(ranked[0][-1]["largest_gain"],12.5)

    def test_sparse_gap_labels_are_exact_across_rows_and_strips(self):
        from planetary_workbench.coverage_metrics import GapCounter
        from planetary_workbench.pair_support_raster import _GapSamples
        a=np.array([[1,0,1,0,1],[1,1,1,0,1],[0,0,0,1,0],[0,0,0,0,0],[1,1,1,1,1]],bool)
        y,x=np.indices(a.shape)
        points=np.array(list(zip(x.flat,y.flat))+[(4,4),(-1,3),(6,1)])
        for n in [1,2,5]:
            gaps=GapCounter()
            track=_GapSamples(points)
            for i in range(0,len(a),n):
                gaps.feed(a[i:i+n],track)
            track([],{}, {})
            self.assertEqual(gaps.largest,5)
            self.assertEqual(track.sizes.tolist(),
                             [5,0,5,0,2, 5,5,5,0,2, 0,0,0,1,0, 0,0,0,0,0, 5,5,5,5,5, 5,0,0])


# The helper is not an additional test class in this module.
def load_tests(loader,tests,pattern):
    return loader.loadTestsFromTestCase(Backups)
