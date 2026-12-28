"""Synthetic, independently prescribed offsets. These are not lunar truth."""
import csv
from io import StringIO
import json
import math
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from planetary_workbench import planar_check as xy
from planetary_workbench.domain import ValidationError
from test_production_rasters import PREFIX,AVAILABLE,prepare,run_gdal,wait_for

HEADER="id,lon_deg,lat_deg,sigma_xy_m,column,row,light\n"
ROW="E01,0.005,0.005,0.5,1,1,shadow\n"


class RecordTest(unittest.TestCase):
    def test_draft_restores_incomplete_fields_only_on_original_image(self):
        book=SimpleNamespace(tid="t",rid="a",version="v1")
        meta=dict(task_id="t",run="a",version="v1",layer="image",purpose="check",peer=None,
                  source='参照,"样本"',source_version="2026",limit_m=0,index=1)
        def draft(context,relative=False):
            out=StringIO()
            writer=csv.writer(out)
            writer.writerow([*(xy.REL_HEADER if relative else xy.CSV_HEADER),xy.DRAFT_COLUMN])
            writer.writerow(["P1",0,1,*([] if relative else [.5]),0,1,"light",json.dumps(context,ensure_ascii=False)])
            writer.writerow(["",0,None,*([] if relative else [None]),1,None,"unknown",""])
            return out.getvalue()
        data=xy._parse(book,"image",draft(meta),False)
        self.assertEqual(data["draft"],meta)
        self.assertEqual(data["rows"][1]["column"],1)
        self.assertIsNone(data["rows"][1]["row"])
        self.assertEqual(data["rows"][0]["lon_deg"],0)
        self.assertEqual(xy._parse(book,"image",HEADER+ROW,False),dict(rows=xy.records(HEADER+ROW,False)))
        for changes in (dict(task_id="other"),dict(run="b"),dict(version="v2"),dict(layer="B"),
                        dict(confirm=True),dict(index=2),dict(limit_m=math.inf)):
            with self.subTest(changes=changes),self.assertRaises(ValidationError):
                xy._parse(book,"image",draft(meta|changes),False)
        for raw in (draft(meta),data["rows"]):
            with self.assertRaises(ValidationError):
                xy.records(raw,False)
        relative=dict(meta,purpose="relative",peer=dict(run="b",version="v2",layer="other",band=1))
        self.assertEqual(xy._parse(book,"image",draft(relative,True),True)["draft"],relative)
        with self.assertRaises(ValidationError):
            xy._parse(book,"image",draft(dict(relative,peer=None),True),True)

    def test_unmeasured_points_do_not_consume_holdout(self):
        with tempfile.TemporaryDirectory() as root,patch.object(xy,"_network",side_effect=lambda *a:({},[])):
            layer=dict(kind="mosaic",id="layer",type="image",grid="g",sha256="sha")
            book=SimpleNamespace(path=Path(root)/"run",rid="a",tid="t",snap={},layer=lambda k:layer,
                state=dict(hash="h",status="succeeded",updated_at="2025-01-01T00:00:00+00:00"),
                grids={"g":dict(extent=[0,0,2,2])})
            rows=xy.records(HEADER+ROW+"E02,-0.004,0,.2,,,",False)
            data=dict(layer="layer",purpose="check",source="参照",source_version="1",confirm=True,frame=xy.survey.FRAME)
            with self.assertRaisesRegex(ValidationError,"没有量测点"):
                xy.run(None,book,dict(data,rows=rows[1:]))
            samples=[dict(status="ok",image={},ref={"xy":[1,1]},east_m=0,north_m=0,radial_m=0),
                     dict(status="unmeasured",image={},ref={})]
            settings=xy._validate_request(book,data)
            with xy._connect(book,True) as db:
                report=xy._report(db,book,settings,rows,samples,layer,"one")
                self.assertEqual(report["stats"]["statuses"],{"ok":1,"unmeasured":1})
                second=[dict(rows[1],column=0,row=0)]
                self.assertFalse(xy._audit(db,book,settings,second)[1])
                self.assertTrue(xy._audit(db,book,settings,rows[:1])[1])
                with self.assertRaisesRegex(ValidationError,"不能用于调参"):
                    xy._audit(db,book,dict(settings,purpose="tune"),rows[:1])

    def test_cross_group_dom_checks_secondary_ground_controls_and_order(self):
        from planetary_workbench import control_network as control, joint_adjustment as joint
        def camera(k):
            return dict(id=k,run_id=k,solution_sha256=k,version=1)
        snap=dict(ortho_bindings=[camera("a"),camera("b")],upstream=dict(id="run1"),
                  additional_parents=[dict(id="run2")],
                  scenes=[dict(source_run="run2",camera_id="b"),dict(source_run="run1",camera_id="a")])
        pts=[dict(id="point",lon_deg=10,lat_deg=-82)]
        ref=dict(ground=dict(id="other-id",source="experiment",lon_deg=10,lat_deg=-82),status="fit")
        def record(run):
            return dict(network_sha256=run,solution_sha256=run,version=1),{}
        def version(run,*args):
            return dict(overrides={"1":ref} if run=="b" else {}),run
        with (patch.object(control,"_run",side_effect=lambda root,tid,k:k),
              patch.object(control,"_state"),patch.object(control,"_version",side_effect=version),
              patch.object(joint,"_work",side_effect=lambda run,k:run),patch.object(joint,"_read",side_effect=record)):
            proof,issues=xy.network_history(None,"t",snap,"external",pts)
            self.assertEqual([p["network_sha256"] for p in proof["components"]],["a","b"])
            self.assertIn("存在拟合用地控点。",issues)
            snap["ortho_bindings"].reverse()
            proof,issues=xy.network_history(None,"t",snap,"external",pts)
            self.assertIsNone(proof)
            self.assertIn("未逐组对应",issues[0])

    def test_distribution_excludes_hole_and_indexes_original_rows(self):
        g=dict(extent=[0,0,4,4],mask=dict(type="Polygon",coordinates=[
            [[0,0],[4,0],[4,4],[0,4],[0,0]],[[1,1],[1,2],[2,2],[2,1],[1,1]]]))
        a=dict(status="ok",ref=dict(xy=[.5,3.5]),radial_m=3.)
        cells=xy._distribution(g,[a,{"status":"void"},dict(a,radial_m=4.)],3.5)
        self.assertEqual(len(cells),16)
        self.assertEqual(cells[0],dict(in_region=True,n=2,rmse_m=math.sqrt(12.5),over=1,worst=2))
        self.assertEqual(cells[1],dict(in_region=True,n=0,rmse_m=None,over=0,worst=None))
        self.assertFalse(cells[9]["in_region"])
        self.assertIsNone(xy._distribution(dict(extent=g["extent"]),[],None)[0]["in_region"])

    def test_parse_incomplete_location_and_aliases(self):
        rows=xy.records("\ufeff"+HEADER+ROW+"E02,-0.004,0,.2,,,",False)
        self.assertIsNone(rows[1]["column"])
        self.assertEqual(rows[0]["light"],"shadow")
        for data in [HEADER+"E02,-0.004,0,.2,1,,",HEADER+"=bad,0,0,.3,1,2,",
                     HEADER+"a,0,-90,1,,,\nb,99,-90,1,,,", HEADER+"x,180,0,.2,,,\ny,-180,0,.2,,,",
                     HEADER+"a,0,0,1,2,3,\nb,0,1,1,2,3,",HEADER+ROW+"e01,-.01,0,.3,,,",
                     HEADER+ROW+"extra,invalid,1",HEADER+ROW.replace(".005","nan",1)]:
            with self.subTest(data=data),self.assertRaises(ValidationError):
                xy.records(data,False)
        self.assertEqual(xy.records("id,ref_column,ref_row,column,row\nA,0,0,1.5,5",True)[0]["column"],1.5)

    def test_pairs_use_exact_same_points_pole_and_robust_stats(self):
        a=dict(id="e1",status="ok",lon_deg=7,lat_deg=90,sigma_xy_m=.2,east_m=None,north_m=None,radial_m=5)
        left=dict(purpose="tune",frame=xy.survey.FRAME,source="a",rows=[a,{**a,"id":"b"},{**a,"id":"c"}])
        right={**left,"rows":[{**a,"radial_m":2},{**a,"id":"b","sigma_xy_m":3},{**a,"id":"d"}]}
        pair=xy.compare(left,right)
        self.assertEqual((pair["count"],pair["mismatch"]),(1,1))
        self.assertEqual(pair["current"]["radial"]["rmse"],2)
        self.assertEqual(pair["previous"]["east"]["n"],0)
        s=xy._stats([-2,-1,0,1,2])
        self.assertAlmostEqual(s["rmse"],math.sqrt(2))
        self.assertAlmostEqual(s["nmad"],1.4826)


SPHERICAL=r"""
import sys,json
import numpy as np
sys.path.insert(0,sys.argv[1])
import planar_samples as samples
def tested(grid, base, end, expected):
    # Numerically prescribed projected endpoints, independent of the inverse.
    orig=samples._measure
    try:
        samples._measure=lambda *args: [dict(status='ok',ll=end)]
        p=samples.sample(dict(entry=dict(grid=grid),measured=[],context={},reference=[base]))[0]
    finally:
        samples._measure=orig
    assert p['status']=='ok',p
    if expected is None:
        assert p['east_m'] is None and p['north_m'] is None and p['radial_m']>0,p
    else:
        assert abs(p['east_m']-expected[0])<1e-5 and abs(p['north_m']-expected[1])<1e-5, p
for sign in [1,-1]:
    g=dict(proj=f'+proj=stere +lat_0={sign*90} +lon_0=0 +k=1 +R=1737400 +units=m +no_defs',
           mask=dict(type='Polygon',coordinates=[[[-40000,-40000],[40000,-40000],[40000,40000],[-40000,40000],[-40000,-40000]]]))
    tested(g,[43,sign*90],[0,sign*89.8],None)
    tested(g,[79,sign*89.9],[79,sign*89.901],[0,sign*np.pi*1737400/180000])
g['proj']='+proj=eqc +lon_0=180 +lat_ts=0 +R=1737400 +units=m +no_defs'
tested(g,[179.99,0],[-179.99,0],[np.pi*1737400/9000,0])
print("OK")
"""


@unittest.skipUnless(PREFIX and AVAILABLE,"需安装 GDAL 科研环境与区域依赖")
class RegisteredTest(unittest.TestCase):
    def test_spherical(self):
        science=Path(__file__).resolve().parents[1]/"planetary_workbench"
        with tempfile.TemporaryDirectory() as wd:
            self.assertIn("OK",run_gdal(Path(wd),PREFIX,SPHERICAL,science))

    def setUp(self):
        wd=tempfile.TemporaryDirectory()
        self.addCleanup(wd.cleanup)
        self.service,self.tid,self.ids=prepare(Path(wd.name),PREFIX)
        self.reader=self.service.results
        self.addCleanup(self.reader.close)
        self.a=self.build("first")
        self.grid=self.a["grids"]["output"]
        self.spec=dict(layer=self.a["layers"][0]["id"],version=self.a["version"])

    def build(self,blend):
        jobs=self.service.production
        opts=dict(mode="mosaic",image_ids=self.ids,resolution_m=30,confirm_ortho=True,blend=blend)
        plan=jobs.plan(self.tid,opts)
        rid=jobs.start(self.tid,dict(options=opts,hash=plan["hash"]))["id"]
        state=wait_for(jobs,self.tid,rid,timeout=25)
        self.assertEqual(state["status"],"succeeded")
        return self.reader.request(self.tid,rid,"layers",{})

    def call(self,name,**args):
        return self.reader.request(self.tid,self.a["run"],"xy_"+name,self.spec|args)

    def test_registration_ledger_and_reuse(self):
        x0,y0,x1,y1=self.grid["extent"]
        c,r=(120-x0)/30-.5,(y1-120)/30-.5
        ref=math.degrees(120/1737400)
        q=dict(id="test",lon_deg=ref,lat_deg=ref,sigma_xy_m=.5,column=c+.1,row=r-4/30,light="light")
        rows=[q,dict(q,id="hole",lon_deg=0,lat_deg=0,column=c+1),
              dict(q,id="missing",lon_deg=-ref,column=None,row=None),dict(q,id="off",lat_deg=-ref,row=-12)]
        spec=dict(purpose="dependent",source="模拟已知差",source_version="v1",rows=rows,limit_m=4,frame=xy.survey.FRAME)
        self.assertEqual(self.call("setup")["history"],[])
        one=self.call("run",**spec)
        p=one["rows"][0]
        for k,x in (("east_m",3),("north_m",4),("radial_m",5)):
            self.assertAlmostEqual(p[k],x,places=5)
        self.assertEqual(one["stats"]["over"],1)
        self.assertEqual([p["status"] for p in one["rows"]],["ok","ref_outside","unmeasured","off_image"])
        self.assertEqual(one["evidence"],"dependent")
        view=self.reader.books.get(self.tid,self.a["run"])
        inspected=self.reader.request(self.tid,self.a["run"],"quality",{"hash":view.state["hash"]})
        self.assertEqual(inspected["version"],view.version)
        self.assertEqual(inspected["vertical"],[])
        evidence=inspected["planar"][0]
        self.assertEqual((evidence["id"],evidence["status"]),(one["id"],"dependent"))
        self.assertAlmostEqual(evidence["rmse"],5,places=5)
        with self.assertRaises(ValidationError):
            self.reader.request(self.tid,self.a["run"],"quality",{"hash":"stale"})
        self.assertEqual(sum(z["n"] for z in one["distribution"]),one["stats"]["n"])
        from planetary_workbench import result_report,delivery_present
        report=result_report.planar_data(one,False)
        self.assertNotIn("rows",report)
        self.assertTrue(all("worst" not in z for z in report["distribution"]))
        with tempfile.TemporaryDirectory() as out:
            from planetary_workbench import production_delivery
            doc=dict(files=[],executions=[],planar=report,primary=dict(run=self.a["run"]),
                     issues=None,inputs_included=[],output=dict(gpkg=False,qgis=False,pdf=False))
            folder=Path(out)
            (folder/"quality").mkdir()
            for name in ("report.json","report.html","quality/overview.png"):
                (folder/name).write_bytes(b"fixture")
            delivery_present.csv_report(folder,doc)
            with (Path(out)/"planar-regions.csv").open(encoding="utf-8-sig") as f:
                regions=list(csv.DictReader(f))
            self.assertEqual(len(regions),16)
            self.assertEqual(sum(int(z["valid"]) for z in regions),report["stats"]["n"])
            self.assertEqual(sum(int(z["over"]) for z in regions),report["stats"]["over"])
            self.assertFalse((Path(out)/"quality"/"planar-points.csv").exists())
            unexpected=folder/"quality"/"planar-points.csv"
            unexpected.write_bytes(b"unapproved detail")
            with self.assertRaisesRegex(ValidationError,"未登记"):
                production_delivery.manifest(folder,doc,lambda:None)
            unexpected.unlink()
            with self.assertRaisesRegex(ValidationError,"缺少文件"):
                production_delivery.manifest(folder,dict(doc,planar=dict(report,rows=rows)),lambda:None)
            production_delivery.manifest(folder,doc,lambda:None)
            self.assertIn("  planar-regions.csv",(folder/"SHA256SUMS").read_text())
        self.assertEqual(self.call("run",**spec)["id"],one["id"])
        self.assertEqual(self.call("read",id=one["id"]),one)
        for extra in [dict(confirm=True),dict(purpose="check"),dict(frame="Earth"),dict(version="wrong"),
                      dict(path="/tmp/file"),dict(source="../\n"),dict(rows=[dict(q,row=None)])]:
            with self.subTest(extra=str(extra)), self.assertRaises(ValidationError):
                self.call("run",**(spec|extra))
        with patch.object(xy,"_network",return_value=({},[])):
            check=spec|dict(purpose="check",confirm=True)
            other=self.call("run",**check)
            self.assertEqual(other["evidence"],"dependent")
            self.assertTrue(other["reasons"])
            untouched=check|dict(rows=[dict(q,id="other",lat_deg=ref*.95)])
            held=self.call("run",**untouched)
            self.assertEqual(held["evidence"],"external_samples")
            self.assertEqual(held["area_accuracy"],"not_evaluated")
            self.assertEqual(held["reference_sigma_max_m"],.5)
            unknown=self.call("run",**(check|dict(source_version="",rows=[dict(q,id="formerly",lat_deg=ref*.9)])))
            self.assertEqual(unknown["evidence"],"dependent")
            with self.assertRaises(ValidationError):
                xy.compare(held,unknown)
            repeat=self.call("run",**(untouched|dict(limit_m=3)))
            self.assertEqual(repeat["evidence"],"dependent")
            with self.assertRaises(ValidationError):
                self.call("run",**(untouched|dict(purpose="tune",confirm=False)))
        self.assertEqual(self.call("compare",id=other["id"],previous=one["id"])["count"],1)
        self.assertEqual(len(self.call("setup")["history"]),5)

    def test_relative_reads_both_versions(self):
        b=self.build("mean")
        x0,_,_,y1=self.grid["extent"]
        c,r=(120-x0)/30-.5,(y1-120)/30-.5
        spec=dict(purpose="relative",peer=dict(run=b["run"],version=b["version"],layer=b["layers"][0]["id"]),
                  rows=[dict(id="a",column=c,row=r,ref_column=c-1,ref_row=r)])
        data=self.call("run",**spec)
        self.assertAlmostEqual(data["stats"]["east"]["mean"],30,places=5)
        self.assertEqual(data["evidence"],"relative")
        self.assertNotEqual(data["rows"][0]["image"]["value"],data["rows"][0]["ref"]["value"])
        with self.assertRaises(ValidationError):
            self.call("run",**(spec|dict(peer=dict(run=self.a["run"],**self.spec))))
        with self.assertRaises(ValidationError):
            self.reader.request(self.tid,b["run"],"xy_read",dict(id=data["id"],version=b["version"],layer=self.spec["layer"]))

