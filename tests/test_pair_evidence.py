"""The comparison must keep estimates, accepted stereo cells and fill separate."""
import csv
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from planetary_workbench import pair_evidence as evidence, pair_survey, delivery_present
from planetary_workbench.domain import ValidationError
from planetary_workbench.pair_geometry import options
from planetary_workbench.production_plan import processing_steps
from test_production_pairs import make,image


class Evidence(unittest.TestCase):
    def setUp(self):
        opts=make()
        images=[image(i) for i in "abc"]
        steps=processing_steps(opts,images)
        details=[dict(p,expected=10*i+50,scenes=[p["left"],p["right"]],angle=dict(median=18.),unknown=3)
                 for i,p in enumerate(opts["pairs"])]
        review=dict(hash="c"*64,options=options(dict(repeat=2,spacing=5)),target_version=1,
                    cells=dict(samples=721,block_m=32.),support=dict(sufficient=0),coverage=17,
                    areas=dict(unknown=4),details=details[::-1],previous=dict(coverage=20.,version=2,repeat=2))
        self.plan=dict(camera_review=review,options=opts,steps=steps,images=images)
        self.completed=[dict(id=q["id"],kind=q["kind"],
                             result=dict(raster=dict(coverage_percent=30.*i),cloud=dict(direct_percent=13.*i)))
                        for i in range(2) for q in steps[3+2*i:5+2*i]]
        self.state=dict(completed=self.completed)
        self.selected=[s["pair"] for s in steps if s["kind"]=="dem"]

    def test_order_and_invalidation(self):
        out=evidence.report(self.plan,self.state,{})
        self.assertEqual([p["expected"] for p in out["pairs"]],[50,60])
        self.assertFalse(any({"primary","backup_below"} & p.keys() for p in out["pairs"]))
        self.assertEqual([p["dem"] for p in out["pairs"]],[0.,30.])
        bad={self.completed[2]["id"]:"changed"}
        out=evidence.report(self.plan,self.state,bad)
        self.assertEqual(out["pairs"][1]["status"],"invalid")
        self.assertIsNone(out["pairs"][1]["direct"])
        self.assertIsNone(out["pairs"][1]["dem"])
        with self.assertRaises(ValidationError):
            evidence.freeze(self.plan,self.state,bad,self.selected)
        self.plan["camera_review"]["details"][0].update(left="z")
        with self.assertRaises(ValidationError):
            evidence.report(self.plan,self.state,{})
        self.assertIsNone(evidence.report({},self.state,{}))

    def test_standby_does_not_add_support(self):
        self.selected[1].update(primary=1,backup_for=self.selected[0]["id"],backup_below=45.5)
        state=dict(completed=self.completed[:2],standby=[e["id"] for e in self.completed[2:]])
        info=evidence.report(self.plan,state,{})
        alt=info["pairs"][1]
        self.assertEqual((alt["status"],alt["primary"],alt["backup_below"]),("standby",1,45.5))
        self.assertIsNone(alt["dem"])
        self.assertEqual(info["predicted"],17)
        with self.assertRaises(ValidationError):
            evidence.freeze(self.plan,state,{},self.selected)
        part=evidence.freeze(self.plan,state,{},self.selected[:1])
        self.assertEqual(len(part["pairs"]),1)

    def test_group_area_is_not_a_sum_or_a_whole_task_percentage(self):
        info=evidence.freeze(self.plan,self.state,{},self.selected[1:])
        batches=[dict(forecast=info,run="a",camera="A",selected=["x"]),
                 dict(run="b",camera="B",selected=["y"])]
        child=dict(selection_forecast=dict(batches=batches),targets=dict(version=2))
        f=dict(stereo=dict(area_pixels=100,valid_pixels=90),direct=80,fill=dict(lola=5,interpolation=0),
               histogram=dict(pairs=[10,80,10],disjoint=[10,90]),
               group_support={"a":dict(area_pixels=50,pairs=[10,40],disjoint=[10,40]),
                              "b":dict(area_pixels=60,pairs=[0,60],disjoint=[0,60])})
        state=dict(completed=[dict(id="merged",kind="dem",result=dict(fusion=f,raster=dict(area_pixels=100,valid_pixels=95)))])
        data=evidence.report(child,state,{})
        a,b=data["batches"]
        self.assertEqual(data["observed"]["stereo_percent"],90)
        self.assertEqual(a["retained"]["repeat_percent"],0)
        self.assertEqual(a["retained"]["stereo_percent"],80)
        self.assertEqual(b["retained"]["stereo_percent"],100)
        self.assertTrue(a["subset"])
        self.assertNotIn("forecast",b)
        run=dict(id="c"*32,history=[],selection_evidence=data)
        self.assertIn("原核心区",str(list(delivery_present._selection_sections(run))))
        with tempfile.TemporaryDirectory() as tmp:
            delivery_present.csv_report(Path(tmp),dict(files=[],executions=[run]))
            with (Path(tmp)/"selection-groups.csv").open(encoding="utf-8-sig") as stream:
                rows=list(csv.DictReader(stream))
            self.assertEqual([r["predicted_percent"] for r in rows],["17",""])
        self.assertNotIn("retained",evidence.report(child,state,{"merged":"bad"})["batches"][0])

    def test_subset_and_interpolation(self):
        info=evidence.freeze(self.plan,self.state,{},self.selected[1:])
        child=dict(selection_forecast=info,targets=dict(version=2),rematch=dict(window=[1,1]))
        f=dict(stereo=dict(area_pixels=100,valid_pixels=30),direct=24,fill=dict(lola=20,interpolation=6),
               histogram=dict(pairs=[70,30,0],disjoint=[70,30]))
        state=dict(completed=[dict(id="merged",kind="dem",result=dict(fusion=f,raster=dict(area_pixels=100,valid_pixels=56)))])
        row=evidence.report(child,state,{})
        self.assertTrue(row["subset"] and row["rematched"] and row["target_changed"])
        self.assertEqual(row["predicted"],17)
        self.assertEqual(row["observed"]["repeat_percent"],0)
        self.assertEqual(row["observed"]["complete_percent"],56)
        self.assertEqual(row["observed"]["stereo_percent"],30)
        self.assertEqual(row["observed"]["direct_percent"],24)
        self.assertEqual(row["observed"]["absolute"],"not_evaluated")
        self.assertNotIn("observed",evidence.report(child,state,{"merged":"stale"}))
        f["histogram"]["pairs"]=[70,30,15]
        with self.assertRaises(ValidationError):
            evidence.report(child,state,{})

    def test_signed_report_fields_and_tabular_export(self):
        self.plan['camera_review']['before']=dict(hash='b'*64,coverage=72,repeat=1,settings_equal=False,terrain_equal=True)
        e=evidence.report(self.plan,self.state,{})
        run=dict(id="d"*32,history=[],selection_evidence=e)
        sections=list(delivery_present._selection_sections(run))
        self.assertEqual(len(sections),2)
        self.assertIn("不能只归因于平差",str(sections))
        with tempfile.TemporaryDirectory() as temp:
            folder=Path(temp)
            delivery_present.csv_report(folder,dict(files=[],executions=[run]))
            with (folder/"pair-estimates.csv").open(encoding="utf-8-sig") as f:
                pair=list(csv.DictReader(f))
            self.assertEqual(len(pair),2)
            self.assertEqual(pair[0]["dem_percent"],"0.0")
            with (folder/"selection.csv").open(encoding="utf-8-sig") as f:
                summary=list(csv.DictReader(f))
            self.assertEqual(summary[0]["measured_repeat_percent"],"")
            self.assertEqual(summary[0]["predicted_percent"],"17")
            self.assertEqual(summary[0]["preflight_percent"],"72")
            self.assertEqual(summary[0]["online_percent"],"20.0")
            from planetary_workbench.production_delivery import manifest
            other=["report.json","report.html","quality/overview.png"]
            for file in other:
                (folder/file).parent.mkdir(exist_ok=True)
                (folder/file).write_bytes(b"test")
            doc=dict(files=[],inputs_included=[],output=dict(gpkg=False,qgis=False,pdf=False),issues=[],
                     executions=[dict(run,mode="dem")],primary=dict(run=run["id"]))
            (folder/"unexpected.csv").write_bytes(b"not listed")
            with self.assertRaisesRegex(ValidationError,"unexpected.csv"):
                manifest(folder,doc,lambda:None)
            (folder/"unexpected.csv").unlink()
            n,_=manifest(folder,doc,lambda:None)
            self.assertEqual(n,9)

    def test_original_review_and_image_extent_are_identified_separately(self):
        snap=dict(self.plan,output_scope="images")
        data=evidence.report(snap,self.state,{})
        self.assertEqual(data["output_scope"],"images")
        run=dict(id="d"*32,history=[],selection_evidence=data,output_scope="images")
        for section in delivery_present._selection_sections(run):
            self.assertIn("不能直接比较",section["note"])
        with tempfile.TemporaryDirectory() as temp:
            folder=Path(temp)
            delivery_present.csv_report(folder,dict(files=[],executions=[run]))
            for name in ("pair-estimates.csv","selection.csv"):
                with (folder/name).open(encoding="utf-8-sig") as f:
                    row=next(csv.DictReader(f))
                self.assertEqual((row["prediction_scope"],row["output_scope"]),("task","images"))

    def test_local_repair_denominator_not_compared(self):
        doc=dict(options=dict(repair={"job":"gap"}),groups=[dict(scenes=["a","b"])])
        with patch("planetary_workbench.selection_apply.saved",return_value=doc):
            self.assertIsNone(pair_survey.comparison(None,None,{}))
