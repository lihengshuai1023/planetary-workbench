"""Reproducible delivery, optional sensitive data, cancellation and stale versions."""
import hashlib
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from planetary_workbench import archive_files as archive, delivery_plan as plans, result_report as report
from planetary_workbench.domain import ValidationError
from test_production_rasters import PREFIX,AVAILABLE,prepare,wait_for,run_gdal,READ


class PortableTest(unittest.TestCase):
    def test_attachment_consent_and_schema(self):
        primary={"type":"elevation"}
        for opts in ({"inputs":True},{"clouds":True},{"spots":True},{"extras_ack":"yes"},{"format":"zip"},
                     {"file":"manual.tif"},{"contour_m":float("nan")},{"contour_m":7,"gpkg":False},
                     {"pdf":1},{"qgis":True,"format":"none"},{"check":"../x"},{"xy_points":True},{"xy":"bad"}):
            with self.subTest(opts=opts),self.assertRaises(ValidationError):
                plans.options({"pdf":False}|opts,primary)
        self.assertTrue(plans.options(dict(pdf=False,extras_ack=True,inputs=True),primary)["inputs"])
        with self.assertRaises(ValidationError):
            plans.options(dict(pdf=False,contour_m=5),dict(type="image"))

    def test_public_science_summary_hides_machine_details(self):
        values=[{"log":"anything","stderr_tail":"raw","argv":["--file"],"password":"s","other":"/mnt/project"},
                {"URL":"https://example.net", "file":"bad","nested":{"directory":"/home/test/dir","n":21}}]
        self.assertEqual(report.safe(values),[{"other":"未列出"},{"nested":{"n":21}}])
        for v in ("/home/me","a:/mnt/d","路径/tmp/abc","file:///data/tmp","~/.config/file","x/../path","abc\nq"):
            with self.subTest(v=v):
                self.assertEqual(report.safe(v),"未列出")
        self.assertEqual(report.safe(["I/F","pair-01/product","m/px"]),["I/F","pair-01/product","m/px"])
        d=report.validation(dict(status="correlated",absolute=True,layers=[dict(stats=dict(
                rmse=3.14,command="/tmp/a"))]))
        self.assertEqual(d["layers"][0]["stats"],{"rmse":3.14})
        self.assertEqual(d["absolute"],"not_evaluated")

    def test_rematch_reports_missing_stereo_separately(self):
        from planetary_workbench import delivery_present as present
        stats=dict(original=12,remaining=4,with_stereo=5,without_stereo=3,new_inside=1,new_outside=2,path="/private")
        data=report.assessment(dict(rematch_conflicts=stats))
        self.assertNotIn("path",data["rematch_conflicts"])
        run=dict(id="b"*32,evaluation=[],plan_sha256="c"*64,history=[dict(id="merged",kind="dem",results=data)])
        sections=present.details(dict(primary=dict(step="merged"),executions=[run],repeat_note="",files=[]))
        row=next(s for s in sections if s["title"]=="指定高差冲突复查")
        self.assertEqual(row["rows"],[["12","4","5","3","1","2"]])

    def test_display_edit_splits_selected_and_neighbouring_changes(self):
        from planetary_workbench import delivery_present as present
        inside=dict(changed=7,gained=3,lost=5,switched=11,primary_before=18,primary_after=4)
        near=dict(inside,lost=0,switched=2)
        edit=dict(action="exclude",product="SC-test",selected=inside,surrounding=near,path="/private")
        data=report.assessment(dict(rework=dict(seam_edit=edit,changed=14,gained=6,lost=5,
                               verified=7,recomputed=3,unchanged_tiles=4)))
        self.assertNotIn("path",data["rework"]["seam_edit"])
        run=dict(id="b"*32,evaluation=[],plan_sha256="c"*64,rework=dict(support=dict(loss=4)),
                 history=[dict(id="display",kind="dom_fusion",results=data)])
        sections=present.details(dict(primary=dict(step="display"),executions=[run],repeat_note="",files=[]))
        table=next(s for s in sections if s["title"].startswith("局部接缝变化"))
        self.assertEqual(table["rows"],[["选区内","3","5","7","11","18","4"],["周边","3","0","7","2","18","4"]])
        self.assertIn("至少失去 4 格",table["note"])

    def test_seam_report_and_manifest_use_the_same_edges(self):
        from planetary_workbench import delivery_present as present, production_delivery as delivery
        import csv
        ref={key:{stage:dict(n=17,mean=9.25,p90=13) for stage in present.SEAM_STAGES}
             for key in present.SEAM_GROUPS}
        ref["changed_pixels"]=5
        data=report.assessment(dict(display=dict(refinement=ref,sources=[])))
        run=dict(id="b"*32,mode="dom_fusion",history=[dict(id="display",kind="dom_fusion",results=data)])
        doc=dict(executions=[run],primary=dict(run=run["id"]),inputs_included=[],files=[],issues=None,
                 output=dict(gpkg=False,pdf=False,qgis=False))
        with tempfile.TemporaryDirectory() as temp:
            folder=Path(temp)
            (folder/"quality").mkdir()
            for k in ("report.json","report.html","quality/overview.png"):
                (folder/k).write_bytes(b"test")
            present.csv_report(folder,doc)
            with (folder/"seams.csv").open(encoding="utf-8-sig") as f:
                rows=list(csv.DictReader(f))
            self.assertEqual(len(rows),3*len(present.SEAM_GROUPS))
            self.assertEqual([r["stage"] for r in rows if r["edges"]=="union"],list(present.SEAM_STAGES))
            self.assertEqual(rows[0]["mean_abs_jump"],"9.25")
            self.assertEqual(rows[-1]["changed_source_pixels"],"5")
            delivery.manifest(folder,doc,lambda:None)
            self.assertIn("  seams.csv",(folder/"SHA256SUMS").read_text())

    def test_publish_never_replaces_a_destination(self):
        with tempfile.TemporaryDirectory() as wd:
            root=Path(wd)
            out=root/"Moon-a"
            staged=root/"pending"
            staged.mkdir()
            (staged/"report").write_bytes(b"demo")
            out.mkdir()
            with archive.directory(root) as fd:
                with self.assertRaises(FileExistsError):
                    archive.rename_new(fd,staged.name,out.name)
                self.assertFalse(list(out.iterdir()))
                archive.rename_new(fd,staged.name,"Moon-b")
            self.assertEqual((root/"Moon-b"/"report").read_bytes(),b"demo")


@unittest.skipUnless(PREFIX and AVAILABLE,"需要科研 GDAL 与区域依赖")
class DeliveryTest(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.target=self.root/"接收 空格"
        self.target.mkdir()
        service,tid,ids=prepare(self.root,PREFIX)
        self.reader=service.results
        self.addCleanup(self.reader.close)
        o=dict(mode="mosaic",image_ids=ids,resolution_m=30,confirm_ortho=True,blend="first")
        plan=service.production.plan(tid,o)
        run=service.production.start(tid,dict(options=o,hash=plan["hash"]))
        state=wait_for(service.production,tid,run["id"],timeout=25)
        self.assertEqual(state["status"],"succeeded")
        self.tid=tid
        self.rid=run["id"]
        view=self.reader.request(tid,self.rid,"layers",{})
        fn=next(f for f in view["layers"] if f["role"]=="product")
        self.file=Path(state["directory"])/fn["step"]/fn["name"]
        self.main=dict(version=view["version"],layer=fn["id"])
        setup=self.q("setup",**self.main)
        groups=[dict(run=g["run"],version=g["version"],layers=[x["id"] for x in g["items"]])
                for g in setup["runs"]]
        self.request=dict(self.main,groups=groups,directory=str(self.target),options=dict(pdf=False))

    def q(self,action,**data):
        return self.reader.request(self.tid,self.rid,"delivery_"+action,data)

    def start(self,**opts):
        plan=dict(self.request,options={"pdf":False}|opts)
        signature=self.q("plan",**plan)["hash"]
        return self.q("start",hash=signature,plan=plan)

    def wait(self):
        t=time.monotonic()
        data=self.q("status")
        while data["status"]=="running" and time.monotonic()-t<45:
            time.sleep(.05)
            data=self.q("status")
        self.assertNotEqual(data["status"],"running")
        return data

    def test_stale_unregistered_and_no_files_on_cancel_or_failure(self):
        link=self.root/"link"
        link.symlink_to(self.target,target_is_directory=True)
        group=self.request["groups"][0]
        self.assertEqual(self.q("status")["status"],"none")
        for invalid in (dict(directory=str(link)),dict(directory=str(self.root/"state")),
                        dict(groups=[]),dict(groups=[dict(group,layers=["other-layer"])]),
                        dict(version="old"),dict(groups=[group,group]),dict(directory="relative"),
                        dict(layer="../a"),dict(options={"check":"0"*32,"pdf":False})):
            with self.subTest(invalid=invalid),self.assertRaises(ValidationError):
                self.q("plan",**(self.request|invalid))
        sig=self.q("plan",**self.request)["hash"]
        with self.assertRaises(ValidationError):
            self.q("start",hash=sig,plan=dict(self.request,options=dict(pdf=False,format="tif")))
        barrier=threading.Event()
        def delay(*args):
            self.assertTrue(barrier.wait(15))
            args[2]()
        with patch("planetary_workbench.production_delivery.assemble",delay):
            try:
                job=self.start()
                with self.assertRaises(ValidationError):
                    self.q("cancel",id="old")
                with self.assertRaises(ValidationError):
                    self.start()
                self.assertFalse(self.q("cancel",id=job["id"])["cancellable"])
            finally:
                barrier.set()
            self.assertEqual(self.wait()["status"],"cancelled")
        self.assertEqual(list(self.target.iterdir()),[])
        with patch("planetary_workbench.production_delivery.child",side_effect=ValidationError("回读失败")):
            self.start()
            data=self.wait()
            self.assertEqual(data["status"],"failed")
            self.assertIn("回读失败",data["activity"])
        self.assertEqual(list(self.target.iterdir()),[])
        self.file.touch()
        with self.assertRaises(ValidationError):
            self.q("start",hash=sig,plan=self.request)

    def test_public_product_and_opt_in_inputs(self):
        self.start(inputs=True,extras_ack=True)
        result=self.wait()
        self.assertEqual(result["status"],"succeeded",result["activity"])
        self.assertFalse(result["choices"]["options"]["extras_ack"])
        folder=Path(result["path"])
        self.assertTrue((folder/"quality"/"quality.gpkg").exists())
        data=json.loads((folder/"report.json").read_text())
        self.assertEqual(data["reference"]["radius_m"],1737400)
        self.assertEqual(data["status"]["absolute"],"not_evaluated")
        self.assertNotIn(str(self.root),json.dumps(data,ensure_ascii=False))
        self.assertEqual(len(data["inputs_included"]),2)
        self.assertNotIn("source",data["inputs_included"][0])
        self.assertEqual(data["map"]["area"],data["issues"]["pixels"])
        main=next(r for r in data["files"] if r["id"]==self.main["layer"])
        original=run_gdal(self.root,PREFIX,READ,self.file)
        saved=run_gdal(self.root,PREFIX,READ,folder/main["file"])
        self.assertEqual(json.loads(saved)[:4],json.loads(original)[:4])
        self.assertEqual(json.loads(saved)[-1],1737400)
        entries=(folder/"SHA256SUMS").read_text().splitlines()
        self.assertEqual(len(entries)+1,result["count"])
        for line in entries:
            sha,file=line.split("  ",1)
            self.assertEqual(hashlib.sha256((folder/file).read_bytes()).hexdigest(),sha)
        self.start(format="none",gpkg=False,diagnose=False)
        second=self.wait()
        self.assertEqual(second["status"],"succeeded",second["activity"])
        other=Path(second["path"])
        self.assertNotEqual(other,folder)
        self.assertTrue((other/"report.html").exists())
        self.assertFalse((other/"inputs").exists())
        self.assertFalse(list(other.rglob("*.tif")))
        self.assertFalse(list(other.rglob("*.gpkg")))
        self.assertEqual((folder/"SHA256SUMS").read_text().splitlines(),entries)
