"""Small frozen records only. No worker, raster access or real point sets."""
import csv
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import TestCase

from planetary_workbench import delivery_plan, delivery_present, result_assessment, result_report, result_review
from planetary_workbench.auditstate import atomic_json, fingerprint
from test_height_presentation import fixture


class FrozenEvidence(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.dem,self.check=fixture(self.root,dict(kind="external",n=7,orbits=2,independent=True),"external_samples")
        self.snap=self.check.snap
        self.snap["options"].update(purpose="check",external=True,confirm_final=True,diameter_m=0)
        self.snap["validation"]=dict(assessment="1"*64,repeated=False,related=[],target_m=3.)
        self.report=self.check.steps["residuals"]["result"]["validation"]
        self.report.update(self.snap["validation"],diameter_m=0,n_common=6,meets_sample_target=True,
                           external=dict(independent=True,orbits=2,outside=12,max_sigma_m=.2,max_projected_sigma_m=.3))
        stats=dict(n=6,orbits=2,bias=-2.,median=-2.,minimum=-2.,maximum=-2.,rmse=2.)
        self.report["layers"][0].update(count=7,valid=6,stats=stats,all_common=stats,
            reasons=dict(valid=6,edge=1,outside=0,missing_cell=0,missing_neighbour=0))
        self.report["groups"]=dict(gentle=dict(count=3,valid=2,stats=dict(n=2,orbits=1,rmse=1.)))

    def inspect(self,expected,*,bad_counts=False):
        c=self.check
        c.state["hash"]=fingerprint(self.snap)
        atomic_json(self.root/c.rid/"state.json",c.state)
        atomic_json(self.root/c.rid/"snapshot.json",self.snap)
        original=deepcopy((self.snap,c.state))
        views=NS(books=NS(get=lambda *_:c))
        direct=delivery_plan._primary_inspection([c],dict(step="residuals"))
        menu,=delivery_plan.checks(views,[self.dem])
        row,=result_review.quality(views,self.dem)["vertical"]
        proof=result_review.quality(views,self.dem,{"final"})
        summary=result_assessment._inspection(proof,self.dem.steps["final"])
        for item in (direct,menu,row,proof["vertical"][0]):
            self.assertEqual(item["status"],expected)
        claim=self.report.get("meets_sample_target") if expected=="external_samples" else None
        self.assertIs(proof["vertical"][0]["sample_target"],claim)
        self.assertEqual(summary["external"],int(expected=="external_samples"))
        self.assertEqual(summary["held"],int(expected=="held_out"))
        if bad_counts:
            self.assertTrue(summary["incomplete"] and summary["stats_conflict"])
            self.assertEqual(summary["usable"],0)
            self.assertIsNone(row["rmse"])
            self.assertNotIn("tendency",row)
        else:
            self.assertEqual(summary["sample"]["status"],expected)
            self.assertIs(summary["sample"]["sample_target"],claim)
            self.assertEqual(summary["sample"]["rmse"],2.)
        qa=dict(diagnostic=None,map=dict(area=10,valid=5))
        doc=result_report.make([c],"residuals/product",delivery_plan.BASE_OPTS,[],qa,[])
        attached=result_report.make([self.dem,c],"final/product",delivery_plan.BASE_OPTS,[],qa,[])
        self.assertEqual(doc["status"]["evidence"],expected)
        self.assertEqual(attached["status"]["evidence"],"not_evaluated")
        self.assertEqual(doc["executions"][0],attached["executions"][1])
        v=doc["executions"][0]["history"][0]["results"]["validation"]
        self.assertEqual(v["status"],expected)
        self.assertIs(v.get("meets_sample_target"),claim)
        self.assertEqual(v["layers"][0]["stats"] is None,bad_counts)
        self.assertEqual(v["groups"]["gentle"]["stats"] is None,bad_counts)
        usage=dict(delivery_present.facts(doc)["limits"])["数据用途"]
        note=delivery_present.details(doc)[0]["note"]
        if expected=="dependent":
            self.assertNotIn("声明独立",usage)
            self.assertNotIn("留出组",usage)
            self.assertEqual(v["recorded_status"],self.report["status"])
            self.assertNotIn("仅该样本符合",note)
            self.assertNotIn("样本超限",note)
        with TemporaryDirectory(dir=self.root) as tmp:
            delivery_present.csv_report(Path(tmp),doc)
            with (Path(tmp)/"height.csv").open(encoding="utf-8-sig") as f:
                rows=list(csv.DictReader(f))
        self.assertEqual({r["status"] for r in rows},{expected})
        self.assertEqual(bool(rows[0]["rmse"]),not bad_counts)
        self.assertEqual(original,(self.snap,c.state))
        return note

    def test_frozen_total_is_all_candidates_not_valid_points_or_a_subset(self):
        self.assertIn("仅该样本符合",self.inspect("external_samples"))
        for n in (5,6,8,True,"7"):
            with self.subTest(n=n):
                self.snap["laser"]["n"]=n
                self.assertIsNone(result_report.height_decision(self.report,self.snap["laser"]))
                self.assertIsNone(result_report.height_tendency(self.report,laser=self.snap["laser"]))
                self.assertIn("统计记录不一致",self.inspect("dependent",bad_counts=True))

    def test_independence_contradictions_preserve_only_descriptive_statistics(self):
        for key in ("collection","reviewed"):
            self.snap["options"][key]=self.snap["laser"][key]="a"*32
        for section,key,value in (("laser","independent",False),("laser","purpose","tune"),
                                  ("laser","outside",8),("laser","max_sigma_m",.7),
                                  ("laser","kind","rdr"),("options","external",False),
                                  ("laser","reviewed","b"*32),("options","collection","b"*32),
                                  ("options","purpose","tune"),("options","confirm_final",False),
                                  ("validation","repeated",True),("validation","related",["已参与拟合"]),
                                  ("validation","assessment","9"*64),("validation","target_m",4.)):
            with self.subTest(field=(section,key)):
                original=self.snap[section]
                self.snap[section]={**original,key:value}
                try:
                    self.assertIn("冻结",self.inspect("dependent"))
                finally:
                    self.snap[section]=original
        self.snap["laser"]["independent"]=False
        self.report.update(meets_sample_target=False,target_m=1.)
        self.snap["validation"]["target_m"]=1.
        self.inspect("dependent")

    def test_comparison_only_never_becomes_a_held_out_group(self):
        self.report.update(status="held_out",meets_sample_target=None)
        self.report.pop("external")
        self.snap["options"].pop("external")
        self.snap["laser"]=dict(kind="csv",purpose="check",orbits=2,n=7)
        self.inspect("held_out")
        self.snap["laser"]["comparison_only"]=True
        self.assertIn("仅作高程对照",self.inspect("dependent"))
        self.snap["laser"]["purpose"]="tune"
        self.snap["options"].update(purpose="tune",confirm_final=False)
        self.inspect("dependent")

    def test_legacy_absence_is_not_a_conflict_and_explicit_limits_survive_reopening(self):
        self.snap.pop("validation")
        self.snap["laser"]={}
        self.snap["options"]=dict(mode="height_check",step_id="final")
        self.assertIn("仅该样本符合",self.inspect("external_samples"))
        for marker in ({"independent":False},{"comparison_only":True},{"n":6},{"purpose":"tune"}):
            with self.subTest(marker=marker):
                old=deepcopy(self.report)
                clean=result_report.checked_height(self.report,marker)
                self.assertEqual(clean["status"],"dependent")
                self.assertIsNone(clean["meets_sample_target"])
                self.assertEqual(result_report.checked_height(clean,marker),clean)
                self.assertEqual(self.report,old)

    def test_conflict_in_a_secondary_layer_does_not_erase_verified_primary_values(self):
        top=self.report["layers"][0]
        pair=dict(n=2,rmse=1.4)
        other=dict(top,role="nac",label="NAC",count=8,reasons=dict(edge=2),paired=pair,paired_final=pair)
        self.report["layers"].append(other)
        self.inspect("external_samples")
        safe=result_report.checked_height(self.report,self.snap["laser"])
        self.assertIsNone(safe["n_common"])
        good,bad=safe["layers"]
        self.assertEqual(good["stats"]["rmse"],2.)
        self.assertIsNone(good["all_common"])
        self.assertTrue(bad["stats_conflict"])
        for field in ("stats","all_common","paired","paired_final"):
            self.assertIsNone(bad[field])
        self.assertIsNotNone(other["stats"])

    def test_older_records_and_multiple_checks_of_one_dem_are_independent(self):
        # Old archived reports can be opened again without re-exporting.
        self.inspect("external_samples")
        doc=result_report.make([self.check],"residuals/product",delivery_plan.BASE_OPTS,[],
                               dict(diagnostic=None,map=dict(area=10,valid=5)),[])
        old=doc["executions"][0]
        old["laser"]["independent"]=False
        self.assertNotIn("声明独立",str(delivery_present.facts(doc)["limits"]))
        self.assertNotIn("仅该样本符合",delivery_present.details(doc)[0]["note"])
        with TemporaryDirectory(dir=self.root) as tmp:
            delivery_present.csv_report(Path(tmp),doc)
            with (Path(tmp)/"height.csv").open(encoding="utf-8-sig") as f:
                self.assertEqual({row["status"] for row in csv.DictReader(f)},{"dependent"})
        self.assertEqual(old["history"][0]["results"]["validation"]["status"],"external_samples")
        # A second check with no recorded purpose can still be viewed as a comparison.
        other=deepcopy(self.check)
        other.rid=other.state["id"]="c"*32
        del other.steps["residuals"]["result"]["validation"]["purpose"]
        (self.root/other.rid).mkdir()
        atomic_json(self.root/other.rid/"state.json",other.state)
        atomic_json(self.root/other.rid/"snapshot.json",other.snap)
        by_id={b.rid:b for b in (other,self.check)}
        views=NS(books=NS(get=lambda _,rid:by_id[rid]))
        proof=result_review.quality(views,self.dem,{"final"})
        self.assertEqual({e["id"]:e["sample_target"] for e in proof["vertical"]},
                         {self.check.rid:True,other.rid:None})
        summary=result_assessment._inspection(proof,self.dem.steps["final"])
        self.assertEqual((summary["records"],summary["usable"],summary["external"]),(2,2,1))
        self.assertNotIn("sample",summary)
