"""Independent checks of fusion accounting, registration and ray geometry."""
import itertools
import json
import math
from pathlib import Path
import random
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from planetary_workbench.domain import ValidationError
from planetary_workbench import production_derived,production_targets
try:
    import numpy as np
    from planetary_workbench import terrain_model as model
except ImportError:
    np=None


class Options(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"),"需要 Node 运行融合交互")
    def test_dialog_handoff(self):
        subprocess.run(["node",str(Path(__file__).with_name("terrain_handoff.cjs"))],check=True,timeout=15)

    def test_binding_must_match_lola_record(self):
        from planetary_workbench import terrain_fusion,lola_catalog
        from planetary_workbench.domain import validate_region
        region=validate_region(dict(kind="rectangle",bounds=dict(west=39,east=39.01,south=-88.008,north=-88)))
        row=lola_catalog.candidate(region,"LDEM_128")
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/"terrain.tif"
            path.write_bytes(b"test")
            ref=dict(path=str(path),size=4)
            manifest=dict(format="workbench_lola_v1",product=row,height_units="m",
                height_reference="sphere_1737400",source_sha256="c"*64,tiff_bytes=4,tiff_sha256="d"*64)
            def resolve(**options):
                path.with_suffix(".lola.json").write_text(json.dumps(manifest|options))
                return terrain_fusion.lola(None,dict(region=region))
            with patch.object(production_derived,"resolve_reference",return_value=ref):
                self.assertEqual(resolve()["lola_id"],"LDEM_128")
                for changed in (dict(product=dict(row,id="LDEM_4")),dict(product=dict(row,width=4)),
                                dict(product=dict(row,label_url="")),dict(source_sha256=None),
                                dict(tiff_sha256=1),dict(tiff_bytes=4.0)):
                    with self.subTest(changed=changed),self.assertRaises(ValidationError):
                        resolve(**changed)

    def test_explicit_sources(self):
        raw=dict(mode="terrain_fusion",parent_id="f"*32,pair_ids=["d"*16])
        opts=production_derived.options(raw)
        self.assertFalse(opts["fill_lola"])
        self.assertFalse(opts["interpolate_m"])
        self.assertEqual("report",opts["align"])
        for invalid in [dict(fill_lola=True),dict(pair_ids=["x"]),dict(pair_ids=[]),dict(pair_ids=raw["pair_ids"]*2),
                        dict(maximum_sigma=float("nan")),dict(maximum_lr=0),dict(parent_id="../"),
                        dict(align="xyz"),dict(cell_pixels=True),dict(edge_pixels=-1),dict(path="/tmp/foo")]:
            with self.subTest(case=invalid),self.assertRaises(ValidationError):
                production_derived.options(raw|invalid)

    def test_filled_cannot_meet_delivery_target(self):
        values=dict(production_targets.presets()["precise"]["values"],coverage=80,max_gap_m2=10)
        s=dict(targets=dict(version=1,settings=values),images=[],steps=[dict(id="merged",kind="dem",label="测试")])
        f=dict(stereo=dict(valid_pixels=61,area_pixels=100,resolution_m=5,largest_gap_m2=900),
               histogram=dict(pairs=[39,30,31],disjoint=[39,61],observations=[39,0,30,31]))
        raster=dict(f["stereo"],valid_pixels=98,largest_gap_m2=3)
        report=production_targets.check(s,[dict(id="merged",result=dict(fusion=f,raster=raster))])["results"][0]
        self.assertEqual([report[k] for k in ("coverage","completeness","repeat_coverage","disjoint_coverage")],[61,98,31,0])
        self.assertFalse(report["coverage_ok"])
        self.assertFalse(report["gap_ok"])
        self.assertEqual(report["accuracy_status"],"not_evaluated")


@unittest.skipIf(np is None,"需要 NumPy")
class Graph(unittest.TestCase):
    def test_blossom_equals_exhaustive(self):
        exact=model.independent_pairs
        self.assertEqual(exact(["ab","ac","bc"]),1)
        self.assertEqual(exact(["ab","ac","bd"]),2)
        rng=random.Random(41)
        def slow(edges):
            if not edges:
                return 0
            u,v=edges[0]
            reduced=[e for e in edges if u not in e and v not in e]
            return max(1+slow(reduced),slow(edges[1:]))
        for i in range(140):
            s=rng.sample(list(itertools.combinations(range(9),2)),rng.randrange(1,16))
            self.assertEqual(exact(s),slow(s))

    def test_duplicated_product_and_left_camera_do_not_add_votes(self):
        edges=["ab","ba","ac","bd"]
        flags=np.array([[1,1,0],[1,1,0],[1,0,0],[0,1,0]],bool)
        a=model.support_counts(flags,edges,{})
        np.testing.assert_array_equal(a,[[2,2,0],[3,3,0],[1,1,0]])


@unittest.skipIf(np is None,"需要 NumPy")
class Estimates(unittest.TestCase):
    def test_weak_geometry_high_error_parallel_and_absent(self):
        # Orthographic tangent cameras at opposing angles a on a plane.
        a=np.radians([12,.41,0,np.nan])
        pts=np.array([[0.,0.,1737400.]]*len(a))
        J=np.zeros((len(a),2,2,3));C=np.zeros((len(a),2,3))
        for i,sign in enumerate((-1,1)):
            J[:,i,0,0]=np.cos(a)
            J[:,i,0,2]=sign*np.sin(a)
            J[:,i,1,1]=1.
            C[:,i,0]=-sign*np.sin(a)
            C[:,i,2]=np.cos(a)
        angle,sigma=model.measurement(pts,pts[:,None]+C*100000,J,.5)
        np.testing.assert_allclose(angle[:3],[24.,.82,0.],atol=1e-9)
        np.testing.assert_allclose(sigma[:2],.5/(np.sqrt(2)*np.sin(a[:2])))
        self.assertGreater(sigma[1],sigma[0]*20)
        self.assertTrue(np.isnan(sigma[2:]).all())
        _,larger=model.measurement(pts,pts[:,None]+C*100000,J,.5,4.)
        self.assertTrue((larger[:2]>sigma[:2]).all())

    def test_insufficient_gradient_or_wrong_shift(self):
        r=np.random.default_rng(622)
        gx,gy=r.normal(0,.25,(2,600))
        blocks=np.arange(600)//5
        d=5.-3*gx+4*gy+r.normal(0,.07,len(gx))
        d[:6]+=45.
        result=model.registration(d,gx,gy,blocks,5,10,True)
        self.assertEqual(result["status"],"horizontal_review")
        np.testing.assert_allclose([result["dx_m"],result["dy_m"]],[3,-4],atol=.1)
        self.assertEqual(result["correction_m"],0)
        result=model.registration(gx*0+3,gx,gy,blocks,5,10,True)
        self.assertEqual(result["status"],"adjusted")
        self.assertAlmostEqual(result["correction_m"],-3)
        flat=model.registration(gx*0+4,gx*0,gy*0,blocks,5,10,False)
        self.assertEqual(flat["horizontal"],"flat")
        self.assertIsNone(flat["dx_m"])
        self.assertEqual(flat["correction_m"],0)
        single=model.registration(gx*0+2,gx,gy*0,blocks,5,10,True)
        self.assertEqual(single["status"],"rank_deficient")
        self.assertEqual(single["correction_m"],0)


    def test_dual_source_conflict_holes_shadow_only_and_shared(self):
        # x0 shared NAC and independent SC; x1 large conflict; x2 SC only; x3 hole
        z=np.array([[10.,10.,np.nan,np.nan],[12.,np.nan,np.nan,np.nan],[11.,42.,8.,np.nan]])[:,None,:]
        q=np.ones_like(z)
        result=model.combine(z,q,q,q*20,["ab","ac","de"],["nac","nac","shadowcam"],10,5,{})
        np.testing.assert_array_equal(result["sources"],[[3,0,2,0]])
        np.testing.assert_array_equal(result["counts"][:,0,:],[[3,0,1,0],[5,0,2,0],[2,0,1,0]])
        np.testing.assert_allclose(result["weights"][:,0,0],[.25,.25,.5])
        self.assertEqual(result["flags"][0,1],4)
        self.assertTrue(np.isnan(result["height"][0,1]))
        self.assertTrue(np.isnan(result["height"][0,3]))
        np.testing.assert_array_equal(result["by_sensor"]["difference"][:,:2],[[0,-32]])

    def test_correlated_majority_does_not_override_single_pair(self):
        z=np.array([10.,10.1,55.])[:,None,None]
        q=np.ones_like(z)
        def combine(edges):
            return model.combine(z,q,q,q*20,edges,["shadowcam"]*3,10,5,{})
        self.assertTrue(np.isnan(combine(["ab","ac","de"])["height"][0,0]))
        result=combine(["ab","cd","ef"])
        self.assertAlmostEqual(10.05,result["height"][0,0],places=5)
        self.assertEqual(8,result["flags"][0,0])
        self.assertEqual(0.,result["weights"][2,0,0])

    def test_replicated_votes_do_not_break_independent_tie(self):
        z=np.array([2.,2.,2.,19.,19.])[:,None,None]
        q=np.ones_like(z)
        for edges in (["ab","ac","de","fg","hi"],["ab","ba","de","fg","hi"]):
            out=model.combine(z,q,q,q*20,edges,["nac"]*5,10,5,{})
            self.assertTrue(np.isnan(out["height"][0,0]))
            self.assertEqual(out["flags"][0,0],1)

    def test_inverse_projection_both_poles_and_antimeridian(self):
        try:
            from planetary_workbench.production_raster import point_cells
        except ImportError:
            self.skipTest("需要 GDAL")
        r=np.array([0,1,5,10,11,22,49])
        c=r[::-1]
        for name,lat in [("Moon_North_Polar",90),("Moon_South_Polar",-90),("Moon_Equidistant_Cylindrical",20)]:
            g=dict(name=name,radius_m=1737400,center_lonlat=[179.999,lat],width=50,height=50,
                   extent=[-250,-250,250,250],resolution_m=10.)
            p=model.xyz(g,r,c,np.arange(len(r)))
            rows,cols=point_cells(p.T,np.linalg.norm(p,axis=1),g)
            np.testing.assert_array_equal(r,rows)
            np.testing.assert_array_equal(c,cols)

