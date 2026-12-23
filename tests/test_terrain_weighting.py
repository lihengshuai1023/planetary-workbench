"""Opt-in spatial weighting, conflict isolation and tuning partition checks."""
import csv
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from planetary_workbench import height_check, node_contract, production_derived, terrain_prior
from planetary_workbench.domain import ValidationError

try:
    import numpy as np
    from planetary_workbench import terrain_model as model,terrain_weighting as tw
except ImportError:
    np=None


class Calibration(unittest.TestCase):
    def test_options_explicit_and_versioned(self):
        base=dict(mode="terrain_fusion",parent_id="a"*32,pair_ids=["0"*16,"1"*16])
        self.assertNotIn("weighting",production_derived.options(base))
        self.assertEqual("local",production_derived.options(dict(base,weighting="local"))["weighting"])
        fit=dict(weighting="tune",weight_base="b"*32,tune_run="c"*32)
        self.assertEqual(fit["tune_run"],production_derived.options(base|fit)["tune_run"])
        for opts in [dict(weight_base="b"*32),dict(tune_run="a"*32),fit|dict(weighting="local"),
                     dict(weighting="tune"),fit|dict(tune_run=""),dict(weighting="any"),
                     dict(weighting=None),dict(weighting="tune",nac_prior=.2),fit|dict(weight_base=8)]:
            with self.subTest(opts=opts), self.assertRaises(ValidationError):
                production_derived.options(base|opts)

    def test_equal_orbit_prior_and_zero_signal(self):
        # NAC is perfect on the oversampled track, SC on the two others.
        rows=[(1,0.,2.)]*36+[(2,2.,0.)]*4+[(3,2.,0.)]*4
        fit=terrain_prior.estimate(rows)
        self.assertAlmostEqual(fit["prior"],1/3)
        self.assertEqual((fit["points"],fit["orbits"]),(44,3))
        for sample in [rows[:36],[],[(k,1,1)for k in range(1,35)]]:
            f=terrain_prior.estimate(sample)
            self.assertTrue(f["fallback"])
            self.assertEqual(f["prior"],.5)
        with self.assertRaises(ValidationError):
            terrain_prior.estimate([(1,0,float("nan"))])
        with self.assertRaises(ValidationError):
            terrain_prior.estimate([(None,1,2)])

    def test_final_cannot_be_opened_as_tuning_and_changed_partition_fails(self):
        snap=dict(options=dict(mode="height_check",step_id="merged",purpose="check",confirm_final=True))
        with patch.object(terrain_prior,"_read",return_value=({},snap)),patch.object(height_check,"verify") as read:
            with self.assertRaises(ValidationError):
                terrain_prior._tuning(None,None,None,None,False)
            read.assert_not_called()
        evidence=dict(collection="c",reviewed="r",source="s",sha256="v",kind="ode",verified=True,
                      declared=False,unflagged=False,purpose="check")
        source=dict(options={},weight_source=dict(tune=dict(laser=dict(evidence,purpose="tune"))))
        self.assertTrue(any("调参组" in t for t in height_check._lineage(None,source,evidence)))
        with self.assertRaisesRegex(ValidationError,"冻结"):
            height_check._lineage(None,source,dict(evidence,reviewed="r2"))

    def test_csv_rechecks_actual_orbits_and_excludes_noncommon_spots(self):
        with tempfile.TemporaryDirectory() as d:
            f=Path(d)/"table.csv"
            rec=dict(core=1,id="spot1",orbit=12,cell=3,x=40.,y=15.,height=-1.)
            points=[rec,dict(rec,core=0),dict(rec,id="spot3")]
            row=dict(rec,stereo_status="valid",nac_status="valid",shadowcam_status="valid",
                     nac_dem_minus_lola_m="2.",shadowcam_dem_minus_lola_m="1.")
            def parse(records):
                with f.open("w",encoding="utf-8-sig",newline="") as stream:
                    table=csv.DictWriter(stream,fieldnames=list(row))
                    table.writeheader()
                    table.writerows(records)
                with patch("planetary_workbench.laser_split.selected",return_value=iter(points)) as reader:
                    samples=list(terrain_prior._rows(f,None,None,2,lambda:None))
                    reader.assert_called_once_with(None,None,"tune")
                    return samples
            tail=dict(row,id="spot3",stereo_status="missing_cell")
            self.assertEqual([(12,2.,1.)],parse([row,tail]))
            for bad in ([dict(row,orbit=15),tail],[row,tail,tail],[row],[tail,row]):
                with self.assertRaises(ValidationError):
                    parse(bad)

    def test_node_no_point_table_or_unapproved_scalar(self):
        o=production_derived.options(dict(mode="terrain_fusion",parent_id="a"*32,pair_ids=["b"*16,"c"*16],
                                       weighting="local"))
        roles=node_contract.review_roles(o)
        grid=dict(width=10,height=10,mask=dict(type="MultiPolygon"),resolution_m=2,radius_m=1737400,
                  wkt="Moon",extent=[1,2,3,4])
        groups=[dict(id=k,number=i+1,observations=["a","b"],pixels=100,sensor=["shadowcam","nac"][i],
                     files={role:node_contract.input_name(i*len(roles)+j)for j,role in enumerate(roles)})
                for i,k in enumerate(o["pair_ids"])]
        request=dict(options=o,grid=grid,run_id="a"*32,groups=groups,reference=None,kind="dem",nac_prior=.5)
        self.assertEqual(len(node_contract.safe_request(o["mode"],request)),18)
        self.assertIn("candidate",node_contract.expected(o["mode"],request,False))
        for change in (dict(spots="tuning.csv"),dict(nac_prior=.7),dict(nac_prior=float("nan"))):
            with self.assertRaises(ValidationError):
                node_contract.safe_request(o["mode"],request|change)
        groups[0]["files"].pop("mean-ray")
        with self.assertRaises(ValidationError):
            node_contract.safe_request(o["mode"],request)


@unittest.skipIf(np is None,"需要 NumPy")
class Estimate(unittest.TestCase):
    def test_planar_boundaries_and_missing_support(self):
        y,x=np.indices((11,14))
        z=x*8.-5*y
        c,b,n=tw.neighbourhood(z,np.s_[:,:])
        self.assertEqual(n[5,2],4)
        self.assertEqual(c[5,2],0.)
        self.assertEqual(b[5,2],0.)
        self.assertEqual(n[0,0],0)
        self.assertTrue(np.isnan(c[0,0]))
        z[5,2]+=10
        z[5,1]=np.nan
        c,b,n=tw.neighbourhood(z,np.s_[4:7,1:4])
        self.assertEqual((c[1,1],b[1,1],n[1,1]),(10.,0.,3))

    def test_failed_registration_returns_baseline_and_no_candidates(self):
        row=dict(id="a",status="adjusted",horizontal="estimated",dx_m=.1,dy_m=.2,offset_m=3.,
                 correction_m=-3.,after_vertical={"median":.01},before={"median":3.})
        self.assertFalse(tw.registration_issues([row],10,10))
        for case in (dict(dx_m=8),dict(horizontal="flat"),dict(correction_m=0),
                     dict(status="degenerate"),dict(after_vertical={"median":8})):
            self.assertTrue(tw.registration_issues([row|case],10,10))
        z=np.array([[[10.,10.]],[[15.,36.]]])
        q=np.ones_like(z)
        values=z,q,q,q*30,["ab","cd"],["nac","shadowcam"],10.,10.,{}
        old=model.combine(*values)
        fallback=model.combine(*values,local=dict(enabled=False,issues=[dict(reason="registration")]))
        np.testing.assert_array_equal(fallback["height"],old["height"])
        np.testing.assert_array_equal(fallback["diagnostics"]["decision"],[[2,3]])
        self.assertTrue(np.isnan(fallback["diagnostics"]["candidate"]).all())

    def test_local_keeps_within_source_ratios_empty_single_and_conflicts(self):
        z=np.asarray([[10,10,10,np.nan],[12,12,12,np.nan],[14,45,np.nan,np.nan]],float)[:,None]
        q=np.ones_like(z)
        edges=["ab","ac","XY"]
        sensors=["nac","nac","shadowcam"]
        args=z,q,q,q*30,edges,sensors,10.,10.,{}
        local=dict(score=q.copy(),reasons=np.zeros_like(q,"u2"),weak=q==0,prior=.25,enabled=True,spacing=10.)
        local["weak"][2,0,1]=True
        local["reasons"][2,0,1]=tw.REASONS["few_points"]
        base=model.combine(*args)
        mixed=model.combine(*args,local=local)
        for k in ("sources","flags","counts"):
            np.testing.assert_array_equal(base[k],mixed[k])
        di=mixed["diagnostics"]
        np.testing.assert_array_equal(di["decision"],[[1,4,0,0]])
        self.assertEqual(di["candidate"][0,1],11.)
        self.assertTrue(np.isnan(mixed["height"][0,1]))
        np.testing.assert_allclose(mixed["weights"].sum(axis=0),[[1.,0.,1.,0.]])
        self.assertEqual(mixed["weights"][0,0,0],mixed["weights"][1,0,0])
        self.assertAlmostEqual(mixed["weights"][0,0,0]*2,.2/(.2+.75))
        self.assertEqual(mixed["height"][0,2],base["height"][0,2])
        reverse=model.combine(z,q,q,q*30,edges,["shadowcam","shadowcam","nac"],10.,10.,{},local=dict(local,prior=.75))
        np.testing.assert_allclose(mixed["height"],reverse["height"])
        self.assertEqual(reverse["diagnostics"]["decision"][0,1],5)
        local["score"][1,0,:]=0
        abstain=model.combine(*args,local=local)
        np.testing.assert_array_equal(abstain["height"],base["height"])
        self.assertTrue(np.isnan(abstain["diagnostics"]["candidate"]).all())

    def test_repeated_pair_and_shared_exposure(self):
        z=np.asarray([[[1.]],[[2.]],[[30.]]])
        q=np.ones_like(z)
        local=dict(score=q,reasons=np.zeros_like(q,"u2"),weak=z>25,prior=.5,enabled=True,spacing=10.)
        for edges,decision in [(["ab","ba","cd"],6),(["ab","ac","de"],4)]:
            m=model.combine(z,q,q,q,edges,["nac","nac","shadowcam"],10.,10.,{},local=local)
            self.assertEqual(m["diagnostics"]["decision"].item(),decision)
            self.assertFalse(m["counts"].any())
            self.assertEqual(m["flags"].item(),4)

