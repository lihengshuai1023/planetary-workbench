"""Frozen comparison-only data shares the tuning status, not its scientific use."""
import csv
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import TestCase

from planetary_workbench import delivery_pdf, delivery_plan, delivery_present, result_assessment, result_report, result_review
from planetary_workbench.auditstate import atomic_json, fingerprint
from planetary_workbench.domain import ValidationError
from planetary_workbench.height_sampling import sampling
from test_delivery_pdf import Canvas
from test_result_assessment import book


OLD = "旧运行没有联合相机解的完整溯源，无法排除相关性。"


def fixture(root, laser, status="tuning"):
    source = book()
    source.path = root / ("a"*32)
    source.layer("final/product").update(title="DEM",unit="m")
    source.snap.update(revision=1)
    source.grids["output"].update(name="Moon_South_Polar",wkt="test")
    source.steps["final"]["files"]=[]
    path=root/("b"*32)
    path.mkdir()
    link=dict(id=source.rid,hash=source.state["hash"],revision=1,reports={"final":fingerprint(source.steps["final"])})
    sample=dict(n=20,orbits=1,rmse=6.0183)
    stats=dict(role="product",label="立体 DEM",sha256="b"*64,valid=20,count=20,stats=sample,all_common=sample)
    purpose="check" if status in ("external_samples","held_out") else "tune"
    check=dict(status=status,purpose=purpose,n_common=20,layers=[stats],related=[OLD,"共同轨道改正","Other warning"])
    record=dict(id="residuals",kind="height_check",files=[],result=dict(validation=check))
    snap=dict(task_id=root.name,revision=1,steps=[dict(id=record["id"],kind="height_check")],upstream=link,
              options=dict(mode="height_check",step_id="final"),images=[],laser={"purpose":purpose,**laser})
    state=dict(id=path.name,task_id=root.name,revision=1,status="succeeded",count=1,updated_at="2026-01-01",
               completed=[record],hash=fingerprint(snap))
    atomic_json(path/"snapshot.json",snap)
    atomic_json(path/"state.json",state)
    grid=dict(name="Moon_South_Polar",resolution_m=4,width=6,height=6,wkt="test")
    layer=dict(step=record["id"],kind="height_check",grid="output",title="高差",unit="m")
    child=NS(snap=snap,state=state,rid=path.name,version="v",layer=lambda _:layer,invalid={},
             grids=dict(output=grid),steps={record["id"]:record})
    return source,child


class HeightPresentation(TestCase):
    def test_tendency_describes_mean_difference_in_sample_only(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            parent,child=fixture(root,{"comparison_only":True})
            record=child.steps["residuals"]["result"]["validation"]
            layer=record["layers"][0]
            # Ten samples at -3 and ten at -5, not a single influential return.
            q=layer["stats"]
            q.update(bias=-4.,median=-4.,minimum=-5.,maximum=-3.,rmse=17**.5)
            child.snap["options"]["diameter_m"]=record["diameter_m"]=0
            child.state["hash"]=fingerprint(child.snap)
            atomic_json(root/child.rid/"state.json",child.state)
            atomic_json(root/child.rid/"snapshot.json",child.snap)
            before=fingerprint(child.state)
            facts=result_report.height_tendency(record,child.snap["options"])
            self.assertIn("样本处 DEM 平均低 4 m",facts["title"])
            self.assertIn("水平位置",facts["advice"])
            self.assertAlmostEqual(facts["share"],16/17)
            proof=result_review.quality(NS(books=NS(get=lambda *_:child)),parent,{"final"})
            summary=result_assessment._inspection(proof,parent.steps["final"])
            self.assertEqual(summary["sample"]["tendency"],facts)
            self.assertTrue(summary["single_track"])
            self.assertEqual(summary["concentrated"],0)
            self.assertIsNone(summary["sample"]["sample_target"])
            qa=dict(diagnostic=None,map=dict(valid=0,area=36,width=6,height=6,range=[None,None],
                                             colors=None,m_per_px=4,step=1,north_deg=None))
            doc=result_report.make([child],"residuals/product",delivery_plan.BASE_OPTS,[],qa,[])
            delivery_present.html_report(root,doc)
            self.assertIn(facts["title"],(root/"report.html").read_text("utf8"))
            self.assertEqual(fingerprint(child.state),before)
            self.assertIsNone(result_report.height_tendency(record,dict(diameter_m=5)))
            def modified(**changes):
                return result_report.height_tendency(dict(record,layers=[dict(layer,stats={**q,**changes})]))
            self.assertIn("平均高 4 m",modified(bias=4.,median=4.,minimum=3.,maximum=5.)["title"])
            for changes in (dict(median=0),dict(n=2),dict(median=None),dict(bias=True),
                            dict(bias=-5.),dict(bias=-.1,maximum=4.),dict(bias=float("nan")),
                            dict(minimum=-15.,maximum=4.),dict(median=-8.),
                            dict(bias=-2.,median=1.,minimum=-4.,maximum=1.,rmse=2.5)):
                with self.subTest(changes=changes):
                    self.assertIsNone(modified(**changes))
            proof["vertical"]*=2
            self.assertNotIn("sample",result_assessment._inspection(proof,parent.steps["final"]))

    def test_largest_absolute_residual_and_settings_follow_the_verified_report(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            source,child=fixture(root,{"comparison_only":True})
            details=child.steps["residuals"]["result"]["validation"]
            layer=details["layers"][0]
            layer["stats"].update(minimum=-15.,maximum=3.,rmse=4.)
            details["diameter_m"]=child.snap["options"]["diameter_m"]=5.
            child.state["hash"]=fingerprint(child.snap)
            atomic_json(root/child.rid/"state.json",child.state)
            atomic_json(root/child.rid/"snapshot.json",child.snap)
            original=fingerprint(child.state)
            views=NS(books=NS(get=lambda *_:child))
            field,=delivery_plan.checks(views,[source])
            self.assertEqual(field["diameter_m"],5.)
            row,=result_review.quality(views,source)["vertical"]
            self.assertEqual(row["peak"]["magnitude"],15.)
            self.assertAlmostEqual(row["peak"]["share"],225/320)
            proof=result_review.quality(views,source,{"final"})
            result=result_assessment._inspection(proof,source.steps["final"])
            self.assertEqual(result["concentrated"],1)
            self.assertEqual(result["sample"]["peak"],row["peak"])
            for item in (field,row,result["sample"]):
                self.assertEqual(item["id"],child.rid)
                self.assertEqual(item["sampling_source"],"matched")
                self.assertEqual(item["diameter_m"],5.)
            proof["vertical"]*=2
            both=result_assessment._inspection(proof,source.steps["final"])
            self.assertNotIn("sample",both)
            self.assertEqual(both["concentrated"],2)
            qa=dict(diagnostic=None,map=dict(valid=0,area=36,width=6,height=6,range=[None,None],
                                             colors=None,m_per_px=4,step=1,north_deg=None))
            doc=result_report.make([child],"residuals/product",delivery_plan.BASE_OPTS,[],qa,[])
            delivery_present.html_report(root,doc)
            text=(root/"report.html").read_text("utf8")
            self.assertIn("最大绝对高差 15",text)
            self.assertIn("直径 5 m",text)
            self.assertIn("高程检验 "+child.rid[:8],text)
            delivery_present.csv_report(root,doc)
            with (root/"height.csv").open(encoding="utf-8-sig") as f:
                row=next(csv.DictReader(f))
            self.assertEqual(float(row["diameter_m"]),5.)
            self.assertEqual(row["sampling_source"],"matched")
            self.assertEqual(row["usage"],"仅作高程对照")
            self.assertIn("一个点占高差平方和的 70.3%",text)
            self.assertEqual(fingerprint(child.state),original)
            for change in ({"minimum":None},{"maximum":-20},{"rmse":1.},{"n":4},{"rmse":True},
                           {"maximum":float("nan")},{"minimum":float("inf")},{"rmse":0.}):
                self.assertIsNone(result_report.height_peak(dict(layer,stats={**layer["stats"],**change})))
            self.assertEqual(result_report.height_peak(dict(valid=1,stats=dict(n=1,minimum=0,maximum=0,rmse=0))),
                             dict(magnitude=0,share=0.))

    def test_boundary_support_is_part_of_candidate_count(self):
        with TemporaryDirectory() as folder:
            root=Path(folder)
            source,child=fixture(root,{"comparison_only":True})
            layer=child.steps["residuals"]["result"]["validation"]["layers"][0]
            layer.update(count=22,reasons=dict(valid=20,missing_cell=0,missing_neighbour=0,outside=0,edge=2),
                         mask_edge=dict(centre=1,neighbour=1))
            qa=dict(diagnostic=None,map=dict(valid=0,area=36,width=6,height=6,range=[None,None],
                                             colors=None,m_per_px=4,step=1,north_deg=None))
            doc=result_report.make([child],"residuals/product",delivery_plan.BASE_OPTS,[],qa,[])
            delivery_present.html_report(root,doc)
            self.assertIn("所在格中心在区外 1 点，插值邻格超出研究区 1 点", (root/"report.html").read_text("utf8"))
            delivery_present.csv_report(root,doc)
            with (root/"height.csv").open(encoding="utf-8-sig") as f:
                stats,common,*_=list(csv.DictReader(f))
            self.assertEqual([stats[k] for k in ("count","valid","edge","mask_centre","mask_neighbour")],
                             ["22","20","2","1","1"])
            self.assertEqual(common["edge"],"")
            self.assertEqual(delivery_present.boundary_note(dict(layer,count=20)),"")
            self.assertIn("旧记录",delivery_present.boundary_note(dict(reasons={"missing_cell":2})))

    def test_broken_sampling_data_cannot_be_mistaken_for_center_or_independent(self):
        self.assertEqual(sampling({},{}),dict(sampling_source="unknown"))
        self.assertEqual(sampling({},dict(diameter_m=0)),dict(sampling_source="unknown"))
        self.assertEqual(sampling(dict(diameter_m=5),{}),dict(diameter_m=5,sampling_source="snapshot"))
        for bad in (None,True,False,-1,"0",float("nan"),float("inf"),201):
            self.assertEqual(sampling(dict(diameter_m=bad),{}),dict(sampling_source="conflict"))
            self.assertEqual(sampling(dict(diameter_m=0),dict(diameter_m=bad)),dict(sampling_source="conflict"))
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            source,child=fixture(root,dict(kind="external",orbits=2),"external_samples")
            v=child.steps["residuals"]["result"]["validation"]
            v.update(purpose="check",repeated=False,related=[],target_m=7.,meets_sample_target=True,
                     diameter_m=5.,external=dict(independent=True,outside=0,max_sigma_m=.1,max_sigma_xy_m=.2))
            child.snap["options"]["diameter_m"]=0
            child.state["hash"]=fingerprint(child.snap)
            atomic_json(root/child.rid/"state.json",child.state)
            atomic_json(root/child.rid/"snapshot.json",child.snap)
            views=NS(books=NS(get=lambda *_:child))
            info,=delivery_plan.checks(views,[source])
            self.assertEqual(info["sampling_source"],"conflict")
            with self.assertRaisesRegex(ValidationError,"取样"):
                delivery_plan._check_book(views,source.tid,info)
            review=result_review.quality(views,source,{"final"})
            self.assertFalse(review["vertical"])
            self.assertIn("final",review["incomplete"])
            out=result_report.validation(v,child.snap["options"])
            self.assertEqual(out["status"],"dependent")
            self.assertEqual(out["recorded_status"],"external_samples")
            self.assertEqual(out["recorded_diameter_m"],5.)
            self.assertNotIn("diameter_m",out)
            self.assertIsNone(out["meets_sample_target"])

    def test_inspection_and_export_choice_use_the_same_frozen_marker(self):
        for flag, status, expected in [({},"tuning",False),({"comparison_only":True},"tuning",True),
                                       ({"comparison_only":1},"tuning",False),({"comparison_only":True},"reused",False)]:
            with self.subTest(flag=flag,status=status), TemporaryDirectory() as tmp:
                source,child=fixture(Path(tmp),flag,status)
                views=NS(books=NS(get=lambda *_:child))
                menu,=delivery_plan.checks(views,[source])
                target,=result_review.quality(views,source)["vertical"]
                evidence=result_review.quality(views,source,{"final"})
                summary=result_assessment._inspection(evidence,source.steps["final"])
                self.assertTrue(summary["single_track"])
                self.assertFalse(summary["external"] or summary["held"])
                for item in [menu,target,summary["sample"]]:
                    self.assertEqual(item.get("comparison_only") is True,expected)
                    self.assertEqual(item["status"],status)
                self.assertEqual(menu["record"],fingerprint(child.state["completed"]))

    def test_print_and_new_export_keep_status_and_source_records(self):
        for flags,status,label in [({},"tuning","调参验证"),({"comparison_only":True},"tuning","仅作高程对照"),
                                   ({"comparison_only":True},"reused","重复使用检查组")]:
            with self.subTest(flag=flags,status=status),TemporaryDirectory() as tmp:
                folder=Path(tmp)
                source,child=fixture(folder,flags,status)
                old=fingerprint(child.state)
                qa=dict(diagnostic=None,map=dict(valid=0,area=36,width=6,height=6,range=[None,None],
                                                 colors=None,m_per_px=4,step=1,north_deg=None))
                doc=result_report.make([child],"residuals/product",delivery_plan.BASE_OPTS,[],qa,[])
                self.assertEqual(doc["status"]["evidence"],status)
                self.assertEqual(doc["status"]["absolute"],"not_evaluated")
                self.assertEqual(doc["executions"][0]["laser"],dict(flags,purpose="tune"))
                self.assertEqual(dict(delivery_present.facts(doc)["limits"])["数据用途"],label)
                canvas=Canvas()
                canvas.image=lambda *_:None
                page=delivery_pdf.Layout(folder,doc,canvas)
                page.overview()
                self.assertTrue(any(label==text for sheet in canvas.pages for _,text in sheet))
                delivery_present.html_report(folder,doc)
                text=(folder/"report.html").read_text("utf8")
                self.assertIn(label,text)
                self.assertNotIn(OLD,json.dumps(doc,ensure_ascii=False))
                self.assertNotIn(OLD,text)
                for warning in ("无法确认","共同轨道改正","Other warning"):
                    self.assertIn(warning,text)
                self.assertIn("无法检验轨间差异",text)
                if flags:
                    self.assertNotIn("调参验证",text)
                if status=="reused":
                    self.assertNotIn("仅作高程对照",text)
                delivery_present.csv_report(folder,doc)
                with (folder/"height.csv").open(encoding="utf-8-sig") as f:
                    rows=list(csv.DictReader(f))
                self.assertEqual(rows[0]["status"],status)
                self.assertNotIn("comparison_only",rows[0])
                # Attaching this check must not change the primary DEM's evidence.
                linked=result_report.make([source,child],"final/product",delivery_plan.BASE_OPTS,[],qa,[])
                self.assertEqual(linked["status"]["evidence"],"not_evaluated")
                table,=[s for s in delivery_present.details(linked) if s["title"].startswith("高程分组检验")]
                self.assertTrue(table["note"].startswith(label))
                self.assertEqual(doc["executions"][0],linked["executions"][1])
                self.assertEqual(old,fingerprint(child.state))
                self.assertEqual(child.state["hash"],fingerprint(child.snap))

    def test_independence_requires_complete_evidence_for_every_display(self):
        for missing in ("independent","related","repeated","purpose","related_null","reuse","shared","claimed","complete"):
            with self.subTest(missing=missing),TemporaryDirectory() as tmp:
                root=Path(tmp)
                source,child=fixture(root,dict(kind="external",orbits=2),"external_samples")
                v=child.steps["residuals"]["result"]["validation"]
                v.update(purpose="check",repeated=False,related=[],target_m=7.,meets_sample_target=True,
                         external=dict(independent=True,outside=0,max_sigma_m=.1,max_sigma_xy_m=.2))
                if missing=="independent":
                    del v["external"]["independent"]
                elif missing=="related_null":
                    v["related"]=None
                elif missing=="reuse":
                    v["repeated"]=True
                elif missing=="shared":
                    v["related"]=["共享来源"]
                elif missing=="claimed":
                    v["external"]["independent"]=1
                elif missing=="purpose":
                    v["purpose"]="tune"
                elif missing!="complete":
                    del v[missing]
                atomic_json(root/child.rid/"state.json",child.state)
                original=fingerprint(child.state)
                views=NS(books=NS(get=lambda *_:child))
                menu,=delivery_plan.checks(views,[source])
                proof=result_review.quality(views,source,{"final"})
                summary=result_assessment._inspection(proof,source.steps["final"])
                expected="external_samples" if missing=="complete" else "dependent"
                self.assertEqual(menu["status"],expected)
                self.assertEqual(summary["sample"]["status"],expected)
                self.assertIs(summary["sample"]["sample_target"],True if missing=="complete" else None)
                doc=result_report.make([child],"residuals/product",delivery_plan.BASE_OPTS,[],
                                      dict(diagnostic=None,map=dict(area=20,valid=20)),[])
                exported=doc["executions"][0]["history"][0]["results"]["validation"]
                self.assertEqual(exported["status"],expected)
                self.assertIs(exported["meets_sample_target"],True if missing=="complete" else None)
                for raw in (False,True):
                    # Old reports can be presented without re-running the export.
                    if raw:
                        doc["status"]["evidence"]=v["status"]
                        doc["executions"][0]["history"][0]["results"]["validation"]=v
                    label=dict(delivery_present.facts(doc)["limits"])["数据用途"]
                    note=delivery_present.details(doc)[0]["note"]
                    self.assertEqual("声明独立" in label,missing=="complete")
                    self.assertEqual("仅该样本符合" in note,missing=="complete")
                self.assertEqual(fingerprint(child.state),original)

    def test_all_missing_retains_comparison_and_distinguishes_candidate_tracks(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            source,child=fixture(root,dict(comparison_only=True,orbits=12),"not_evaluated")
            v=child.steps["residuals"]["result"]["validation"]
            v["layers"][0].update(valid=0,stats=None,all_common=None)
            v["groups"]={"gentle":dict(count=5,stats=None)}
            v["n_common"]=0
            atomic_json(root/child.rid/"state.json",child.state)
            menu,=delivery_plan.checks(None,[source])
            self.assertTrue(menu.get("comparison_only"))
            self.assertEqual(menu["status"],"not_evaluated")
            views=NS(books=NS(get=lambda *_:child))
            proof=result_review.quality(views,source,{"final"})
            summary=result_assessment._inspection(proof,source.steps["final"])
            self.assertTrue(summary["empty_comparison"])
            self.assertEqual(summary["usable"],0)
            doc=result_report.make([child],"residuals/product",delivery_plan.BASE_OPTS,[],
                                   dict(diagnostic=None,map=dict(area=20,valid=0)),[])
            self.assertEqual(doc["status"]["evidence"],"not_evaluated")
            self.assertEqual(doc["executions"][0]["laser"]["orbits"],12)
            label="仅作高程对照 · 无有效样本"
            self.assertEqual(dict(delivery_present.facts(doc)["limits"])["数据用途"],label)
            table,*rest=delivery_present.details(doc)
            self.assertTrue(table["note"].startswith(label))
            self.assertEqual(table["rows"][0][1:4],["20","0","0"])
            self.assertIn("0 / 12",table["note"])
            self.assertEqual(table["rows"][-1][1:4],["5","0","0"])
            delivery_present.csv_report(root,doc)
            with (root/"height.csv").open(encoding="utf-8-sig") as f:
                rows=list(csv.DictReader(f))
            for row,n in ((rows[0],"20"),(rows[-1],"5")):
                self.assertEqual([row[k] for k in ("count","valid","n","orbits","rmse","edge","mask_centre")],
                                 [n,"0","0","0","","",""])
            self.assertIsNone(delivery_present.group_valid({"layers":[{"valid":1}]},{"count":3,"stats":None}))
            self.assertEqual(delivery_present.group_valid({"layers":[{"valid":1}]},{"count":3,"valid":0}),0)
            self.assertNotIn("tune",str(rest))
            self.assertIn("仅作高程对照",str(rest))

    def test_missing_orbit_counts_are_not_zero(self):
        with TemporaryDirectory() as tmp:
            _,child=fixture(Path(tmp),{})
            v=child.steps["residuals"]["result"]["validation"]
            del v["layers"][0]["stats"]["orbits"]
            doc=result_report.make([child],"residuals/product",delivery_plan.BASE_OPTS,[],
                                   dict(diagnostic=None,map=dict(area=20,valid=20)),[])
            table=delivery_present.details(doc)[0]
            self.assertEqual(table["rows"][0][1:4],["20","20","未知"])
            self.assertIn("未知 / 未知",table["note"])

    def test_legacy_verdict_rechecks_reference_uncertainty_and_counts_everywhere(self):
        for change,expected in (({},True),({"unknown_slope":1},None),({"max_sigma_m":3.},None),
                                ({"max_projected_sigma_m":5.},None),({"max_projected_sigma_m":3.-1e-13},None),
                                ({"max_projected_sigma_m":None},None),
                                ({"unknown_slope":0,"max_projected_sigma_m":2.9},True)):
            with self.subTest(change=change),TemporaryDirectory() as tmp:
                root=Path(tmp)
                source,child=fixture(root,dict(kind="external"),"external_samples")
                v=child.steps["residuals"]["result"]["validation"]
                v.update(purpose="check",repeated=False,related=[],target_m=3.,meets_sample_target=True,
                         n_common=1,external=dict(independent=True,**change))
                q=dict(n=1,rmse=2.)
                v["layers"][0].update(valid=1,count=5,reasons={"valid":1},stats=q,all_common=q)
                atomic_json(root/child.rid/"state.json",child.state)
                original=fingerprint(child.state)
                views=NS(books=NS(get=lambda *_:child))
                proof=result_review.quality(views,source,{"final"})
                summary=result_assessment._inspection(proof,source.steps["final"])
                self.assertIs(summary["sample"]["sample_target"],expected)
                self.assertEqual(summary["sample"]["rmse"],2.)
                self.assertIs(result_report.height_decision(v),expected)
                doc=result_report.make([child],"residuals/product",delivery_plan.BASE_OPTS,[],
                                      dict(diagnostic=None,map=dict(area=5,valid=1)),[])
                results=doc["executions"][0]["history"][0]["results"]
                self.assertIs(results["validation"]["meets_sample_target"],expected)
                for report in (results["validation"],v):
                    results["validation"]=report
                    section=delivery_present.details(doc)[0]
                    self.assertEqual("仅该样本符合" in section["note"],bool(expected))
                    self.assertEqual(section["rows"][0][5],"2")
                self.assertEqual(fingerprint(child.state),original)

    def test_conflicting_orbit_totals_cannot_establish_multiple_tracks_or_a_verdict(self):
        for external in (False,True):
            with self.subTest(external=external),TemporaryDirectory() as tmp:
                root=Path(tmp)
                laser=dict(kind="external" if external else "rdr",orbits=1)
                source,child=fixture(root,laser,"external_samples" if external else "held_out")
                v=child.steps["residuals"]["result"]["validation"]
                v.update(purpose="check",repeated=False,related=[],target_m=4.,meets_sample_target=True)
                if external:
                    v["external"]=dict(independent=True,orbits=2)
                v["layers"][0]["stats"].update(orbits=2,minimum=-3.,maximum=-3.,bias=-3.,median=-3.,rmse=3.)
                atomic_json(root/child.rid/"state.json",child.state)
                before=fingerprint(child.state)
                views=NS(books=NS(get=lambda *_:child))
                detail,=result_review.quality(views,source)["vertical"]
                self.assertIsNone(detail["orbits"])
                self.assertIsNone(detail["rmse"])
                self.assertTrue(detail["stats_conflict"])
                self.assertEqual(detail["external"],external)
                self.assertNotIn("peak",detail)
                self.assertIsNone(result_report.height_tendency(v,laser=laser))
                self.assertIsNone(result_report.height_decision(v,laser))
                proof=result_review.quality(views,source,{"final"})
                summary=result_assessment._inspection(proof,source.steps["final"])
                self.assertTrue(summary["incomplete"])
                self.assertEqual(summary["usable"],0)
                doc=result_report.make([child],"residuals/product",delivery_plan.BASE_OPTS,[],
                                     dict(diagnostic=None,map=dict(area=20,valid=20)),[])
                results=doc["executions"][0]["history"][0]["results"]
                cleaned=results["validation"]
                self.assertIsNone(cleaned["meets_sample_target"])
                self.assertIsNone(cleaned["layers"][0]["stats"])
                for report in (cleaned,v):
                    results["validation"]=report
                    note=delivery_present.details(doc)[0]["note"]
                    self.assertIn("不一致",note)
                    self.assertNotIn("仅该样本符合",note)
                    self.assertNotIn("2 / 1",note)
                delivery_present.csv_report(root,doc)
                with (root/"height.csv").open(encoding="utf-8-sig") as f:
                    self.assertFalse(any(row["rmse"] for row in csv.DictReader(f)))
                self.assertEqual(fingerprint(child.state),before)

    def test_missing_track_totals_and_explicit_conflicts(self):
        for used in (None,1,2,0,True,-1,4):
            layer=dict(count=6,valid=3,stats=dict(n=3,orbits=used))
            with self.subTest(used=used):
                self.assertEqual(result_report.height_count_conflict(layer,candidates=(1,)),
                                 used is not None and (type(used) is not int or used!=1))
                self.assertEqual(result_report.height_count_conflict(layer),
                                 used is not None and (type(used) is not int or used not in (1,2)))
        self.assertTrue(result_report.height_count_conflict(dict(count=20,valid=0,stats=dict(orbits=1))))
        self.assertFalse(result_report.height_count_conflict(dict(count=20,valid=0,stats=dict(orbits=0)),
                                                              candidates=(12,)))

    def test_quality_lists_only_unavailable_associated_checks_for_review(self):
        with TemporaryDirectory() as tmp:
            source,child=fixture(Path(tmp),dict(orbits=2))
            views=NS(books=NS(get=lambda *_:child))
            original=result_review.quality(views,source)
            self.assertNotIn("unavailable_vertical",original)
            self.assertEqual(original["vertical"][0]["orbits"],1)
            child.invalid["residuals"]="stale"
            missing=result_review.quality(views,source)
            self.assertEqual(missing["vertical"],[])
            self.assertEqual(missing["unavailable_vertical"],[dict(step="final",id=child.rid)])
            self.assertEqual(result_review.quality(views,source,{"final"})["incomplete"],["final"])

    def test_legacy_inconsistent_counts_hide_residuals_without_changing_source(self):
        for change in ({"valid":0},{"reasons":{"valid":0}},{"stats":{"n":2,"rmse":2.5}},
                       {"reasons":{"edge":5}}):
            with self.subTest(change=change),TemporaryDirectory() as tmp:
                root=Path(tmp)
                source,child=fixture(root,dict(kind="external"),"external_samples")
                v=child.steps["residuals"]["result"]["validation"]
                q=dict(n=1,rmse=2.5,bias=2.5,minimum=2.5,maximum=2.5)
                v.update(purpose="check",repeated=False,related=[],target_m=3.,meets_sample_target=True,
                         external=dict(independent=True),n_common=1,groups={"gentle":dict(valid=1,count=5,stats=q)})
                layer=v["layers"][0]
                layer.update(valid=1,count=5,stats=q,all_common=q,paired=q,paired_final=q)
                layer.update(change)
                atomic_json(root/child.rid/"state.json",child.state)
                original=fingerprint(child.state)
                views=NS(books=NS(get=lambda *_:child))
                proof=result_review.quality(views,source,{"final"})
                summary=result_assessment._inspection(proof,source.steps["final"])
                self.assertTrue(summary["incomplete"])
                self.assertEqual(summary["usable"],0)
                self.assertFalse(any(row.get("rmse") is not None for row in result_review.quality(views,source)["vertical"]))
                self.assertIsNone(result_report.height_decision(v))
                self.assertIsNone(result_report.height_peak(layer))
                doc=result_report.make([child],"residuals/product",delivery_plan.BASE_OPTS,[],
                                      dict(diagnostic=None,map=dict(area=5,valid=1)),[])
                results=doc["executions"][0]["history"][0]["results"]
                clean=results["validation"]
                self.assertIsNone(clean["meets_sample_target"])
                self.assertIsNone(clean["layers"][0]["stats"])
                delivery_present.csv_report(root,doc)
                with (root/"height.csv").open(encoding="utf-8-sig") as f:
                    self.assertFalse(any(row["rmse"] for row in csv.DictReader(f)))
                for report in (clean,v):
                    results["validation"]=report
                    section=delivery_present.details(doc)[0]
                    self.assertNotIn("仅该样本符合",section["note"])
                    self.assertIn("不一致",section["note"])
                    self.assertNotIn("2.5",str(section["rows"]))
                    self.assertNotIn("2.5",str(delivery_present.facts(doc)["cards"]))
                self.assertEqual(fingerprint(child.state),original)

    def test_stale_subsets_are_not_mixed_with_verified_main_statistics(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            _,child=fixture(root,dict(comparison_only=True),"not_evaluated")
            v=child.steps["residuals"]["result"]["validation"]
            old=dict(n=1,rmse=2.5)
            layer=v["layers"][0]
            layer.update(valid=0,stats=None,all_common=None,paired=old,paired_final=old)
            v.update(n_common=0,groups={"gentle":dict(count=2,valid=1,stats=old)})
            clean=result_report.validation(v)
            self.assertIsNone(clean["groups"]["gentle"]["stats"])
            for kind in ("paired","paired_final"):
                self.assertIsNone(clean["layers"][0][kind])
            doc=result_report.make([child],"residuals/product",delivery_plan.BASE_OPTS,[],
                                  dict(diagnostic=None,map=dict(area=20,valid=0)),[])
            table=delivery_present.details(doc)[0]
            self.assertEqual(table["rows"][-1][2:6],["0","0","—","—"])
            self.assertIn("不一致",table["note"])
            layer.update(valid=2,stats=dict(n=2,rmse=2.),all_common=dict(n=3,rmse=4.),paired_final=dict(n=2,rmse=3.))
            v.update(status="tuning",n_common=3)
            clean=result_report.validation(v)
            self.assertEqual(clean["layers"][0]["stats"]["rmse"],2.)
            self.assertEqual(clean["groups"]["gentle"]["stats"],old)
            for kind in ("all_common","paired","paired_final"):
                self.assertIsNone(clean["layers"][0][kind])
