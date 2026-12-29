"""Reproducible delivery, optional sensitive data, cancellation and stale versions."""
import csv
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
    def test_round_before_normalizing_north_at_map_centre(self):
        from planetary_workbench.delivery_present import caption
        for angle in (0., -1e-12, 359.9999999999, 720.01):
            text=caption(dict(map=dict(step=1,north_deg=angle)))
            self.assertIn("真北朝上",text)
            self.assertNotIn("360°",text)
        self.assertIn("359.9°",caption(dict(map=dict(step=1,north_deg=-.1))))
        self.assertIn("极点处方位未定义",caption(dict(map=dict(step=1,north_deg=None))))

    def test_start_error_does_not_publish_unstarted_job(self):
        from types import SimpleNamespace
        from planetary_workbench import production_delivery as delivery
        tasks=delivery.Delivery(None)
        plan=SimpleNamespace(sign="s",books=[SimpleNamespace(rid="r")],choices={})
        with patch.object(plans,"Plan",return_value=plan), patch.object(
                threading.Thread,"start",side_effect=RuntimeError("no threads")) as start:
            for _ in range(2):
                with self.assertRaisesRegex(ValidationError,"启动"):
                    tasks.request("t","r","start",dict(hash="s",plan={}))
            self.assertEqual(start.call_count,2)
        self.assertFalse(tasks.jobs)
        tasks.close()

    def test_comparison_records_every_camera_and_only_registered_tables(self):
        from planetary_workbench import delivery_present as present, production_delivery as delivery
        def camera(k):
            return dict(id=k,run_id="control-"+k,version=3,solution_sha256=k*64,network_sha256="d"*64)
        a=dict(run="a"*32,layer="merged/product",cameras=[camera("a"),camera("b")],
               unit="m",alignment="native",weighting=dict(mode="local",enabled=False))
        b=dict(a,run="b"*32,cameras=[camera("c")])
        comparison=dict(area=24,common=0,versions=[a,b],results=[{}],weights=dict(cells=0,contributions=[None,None]))
        info=list(present.comparison_sections(comparison))
        self.assertIn("没有共同有效格",info[0]["note"])
        doc=dict(executions=[],primary=dict(run=a["run"]),inputs_included=[],files=[],issues=None,
                 comparison=comparison,output=dict(gpkg=False,pdf=False,qgis=False))
        with tempfile.TemporaryDirectory() as temp:
            folder=Path(temp)
            (folder/"quality").mkdir()
            for k in ("report.json","report.html","quality/overview.png"):
                (folder/k).write_bytes(b"test")
            present.csv_report(folder,doc)
            with (folder/"comparison-cameras.csv").open(encoding="utf-8-sig") as f:
                refs=list(csv.DictReader(f))
            self.assertEqual([(r["label"],r["group"],r["control_run"]) for r in refs],
                             [("A","1","control-a"),("A","2","control-b"),("B1","1","control-c")])
            with (folder/"comparison.csv").open(encoding="utf-8-sig") as f:
                row=next(csv.DictReader(f))
            self.assertEqual((row["weighting"],row["weighting_enabled"],row["rmse"]),("local","False",""))
            extra=folder/"comparison-unregistered.csv"
            extra.write_text("not in the report")
            with self.assertRaisesRegex(ValidationError,"未登记"):
                delivery.manifest(folder,doc,lambda:None)
            extra.unlink()
            delivery.manifest(folder,doc,lambda:None)
            self.assertIn("  comparison-cameras.csv",(folder/"SHA256SUMS").read_text())

    def test_attachment_consent_and_schema(self):
        primary={"type":"elevation"}
        for opts in ({"inputs":True},{"clouds":True},{"spots":True},{"joint_points":True},{"extras_ack":"yes"},{"format":"zip"},
                     {"file":"manual.tif"},{"contour_m":float("nan")},{"contour_m":7,"gpkg":False},
                     {"pdf":1},{"qgis":True,"format":"none"},{"check":"../x"},{"xy_points":True},{"xy":"bad"}):
            with self.subTest(opts=opts),self.assertRaises(ValidationError):
                plans.options({"pdf":False}|opts,primary)
        self.assertTrue(plans.options(dict(pdf=False,extras_ack=True,inputs=True),primary)["inputs"])
        with self.assertRaises(ValidationError):
            plans.options(dict(pdf=False,contour_m=5),dict(type="image"))

    def test_joint_table_is_a_separate_consent_even_when_only_exporting_a_report(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as d:
            path=Path(d).resolve()/"results"/"merged"
            path.mkdir(parents=True)
            table=path/"joint-points.csv"
            table.write_bytes(b"x_m,y_m,height_m\n1,2,3\n")
            record=dict(role="joint_points",name=table.name,attrs=archive.attrs(table.stat()),
                        size=table.stat().st_size,sha256=hashlib.sha256(table.read_bytes()).hexdigest())
            step=dict(id="merged",kind="dem",files=[record])
            root=SimpleNamespace(snap={},rid="current",state=dict(completed=[]),invalid=set())
            parent=SimpleNamespace(snap={},rid="parent",state=dict(completed=[step]),invalid=set(),path=path.parent.parent)
            opts=plans.options(dict(pdf=False,format="none",extras_ack=True),{"type":"elevation"})
            self.assertEqual(plans.assets_for([root,parent],opts),[])
            opts["joint_points"]=True
            with self.assertRaisesRegex(ValidationError,"逐点联合表"):
                plans.assets_for([root],opts)
            asset,=plans.assets_for([root,parent],opts)
            self.assertEqual((asset["role"],asset["size"],asset["run"]),("joint-points",record["size"],"parent"))
            parent.invalid.add("merged")
            with self.assertRaisesRegex(ValidationError,"逐点联合表"):
                plans.assets_for([root,parent],opts)
            parent.invalid.clear()
            table.write_bytes(b"x_m,y_m,height_m\n4,5,6\n")
            with self.assertRaises(ValidationError):
                plans.production.artifact(path,record,full=True)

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
        self.production,self.ids=service.production,ids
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

    def test_restart_recovers_only_verified_delivery_without_consent(self):
        from planetary_workbench import production_delivery as delivery
        from planetary_workbench.auditstate import atomic_json, fingerprint
        from planetary_workbench.service import WorkbenchService

        def reopened():
            service=WorkbenchService(self.production.store.data_dir)
            self.addCleanup(service.results.close)
            return service.results.request(self.tid,self.rid,"delivery_status",{})

        self.assertEqual(reopened(),{"status":"none"})
        self.start(format="none",gpkg=False,diagnose=False,inputs=True,extras_ack=True)
        done=self.wait()
        self.assertEqual(done["status"],"succeeded",done["activity"])
        self.assertEqual(reopened(),done)
        self.assertTrue(done["choices"]["options"]["inputs"])
        self.assertFalse(done["choices"]["options"]["extras_ack"])
        self.assertNotIn("stamps",done)
        root=Path(done["path"])
        temporary=root.with_name("断开")
        root.rename(temporary)
        self.assertEqual(reopened()["status"],"stale")
        temporary.rename(root)
        self.assertEqual(reopened()["status"],"succeeded")
        file=self.production._run(self.tid,self.rid)/delivery.RECEIPT
        original=file.read_bytes()
        for field in ("task_id","run","path","target","consent","stamps"):
            saved=json.loads(original)
            data=saved["receipt"]
            if field=="task_id":saved[field]="another-task"
            if field=="run":data[field]="a"*32
            if field=="path":data[field]=str(self.root)
            if field=="target":data["choices"]["groups"][0]["run"]="f"*32
            if field=="consent":data["choices"]["options"]["extras_ack"]=True
            if field=="stamps":saved["stamps"]["../report.json"]=saved["stamps"]["report.json"]
            saved.pop("digest")
            atomic_json(file,dict(saved,digest=fingerprint(saved)))
            with patch.object(delivery,"output_current",side_effect=AssertionError("unexpected disk access")):
                self.assertEqual(reopened(),{"status":"none","history_unavailable":True},field)
        file.write_bytes(b"{")
        self.assertEqual(reopened(),{"status":"none","history_unavailable":True})
        file.write_bytes(original)
        self.assertEqual(reopened(),done)
        # A new batch replaces only the receipt, while keeping the old directory.
        self.start(format="none",gpkg=False,diagnose=False)
        newer=self.wait()
        self.assertNotEqual(newer["id"],done["id"])
        self.assertTrue(root.is_dir())
        self.assertEqual(reopened(),newer)
        (Path(newer["path"])/"report.json").write_text("{}")
        self.assertEqual(reopened()["status"],"stale")

    def test_history_write_failure_preserves_export_and_warns(self):
        with patch("planetary_workbench.production_delivery._save_receipt",side_effect=OSError("read-only")):
            self.start(format="none",gpkg=False,diagnose=False)
            item=self.wait()
        self.assertEqual(item["status"],"succeeded")
        self.assertTrue(item["history_unavailable"])
        self.assertTrue((Path(item["path"])/"SHA256SUMS").is_file())

    def test_stale_unregistered_and_no_files_on_cancel_or_failure(self):
        link=self.root/"link"
        link.symlink_to(self.target,target_is_directory=True)
        group=self.request["groups"][0]
        self.assertEqual(self.q("status")["status"],"none")
        for invalid in (dict(directory=str(link)),dict(directory=str(self.root/"state")),
                        dict(groups=[]),dict(groups=[dict(group,layers=["other-layer"])]),
                        dict(groups=[dict(group,record="0"*64)]),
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

    def test_saved_comparison_recomputes_same_cells_without_shipping_peers(self):
        # Two tiny, independent jobs with the same support and a hole. The
        # read-only count layer is comparable even though radiometry is unknown.
        opts=dict(mode="mosaic",image_ids=self.ids,resolution_m=30,confirm_ortho=True,blend="mean")
        plan=self.production.plan(self.tid,opts)
        peer=self.production.start(self.tid,dict(options=opts,hash=plan["hash"]))["id"]
        self.assertEqual(wait_for(self.production,self.tid,peer,timeout=25)["status"],"succeeded")
        b=self.reader.request(self.tid,peer,"layers",{})
        layer=next(v for v in b["layers"] if v["role"]=="count")
        ref=dict(run=peer,version=b["version"],sha256=layer["sha256"],layer=layer["id"],band=1)
        data=dict(version=self.main["version"],layer=layer["id"],band=1,peers=[ref])
        action=lambda kind,body:self.reader.request(self.tid,self.rid,"series_"+kind,body)
        action("save",data)
        expected=action("compare",data)
        selection=self.q("setup",**self.main)["series"]
        token=selection["items"][0]["id"]
        self.assertEqual(selection["items"][0]["count"],2)
        self.assertGreater(expected["common"],0)
        self.start(series=token,format="none",gpkg=False,pdf=plans.capabilities()["pdf"])
        job=self.wait()
        self.assertEqual(job["status"],"succeeded",job["activity"])
        root=Path(job["path"])
        doc=json.loads((root/"report.json").read_text())
        self.assertNotIn(str(self.root),json.dumps(doc))
        self.assertEqual(doc["files"],[])
        self.assertEqual([v["run"] for v in doc["comparison"]["versions"]],[self.rid,peer])
        self.assertEqual(doc["comparison"]["common"],expected["common"])
        self.assertEqual(doc["comparison"]["results"][0]["rmse"],0)
        self.assertIn("多版本共同样本对比",(root/"report.html").read_text())
        self.assertIn("comparison.csv",(root/"SHA256SUMS").read_text())
        if plans.capabilities()["pdf"]:
            self.assertTrue((root/"report.pdf").read_bytes().startswith(b"%PDF"))
        with (root/"comparison.csv").open(encoding="utf-8-sig") as f:
            rows=list(csv.DictReader(f))
        self.assertEqual([(r["label"],r["run"]) for r in rows],[("A",self.rid),("B1",peer)])
        self.assertEqual(int(rows[1]["common_cells"]),expected["common"])
        action("save",dict(data,peers=[]))
        with self.assertRaisesRegex(ValidationError,"对照组"):
            self.start(series=token)

    def test_public_product_and_opt_in_inputs(self):
        receipt=self.q("plan",**dict(self.request,options=dict(inputs=True,extras_ack=True,pdf=False)))
        started=self.start(inputs=True,extras_ack=True)
        result=self.wait()
        self.assertEqual(result["status"],"succeeded",result["activity"])
        for job in (started,result):
            self.assertEqual((job["task_id"],job["run"],job["plan_hash"]),(self.tid,self.rid,receipt["hash"]))
            self.assertEqual(job["choices"]["groups"][0]["record"],receipt["runs"][0]["record"])
        self.assertEqual((result["assets"],result["asset_bytes"]),(receipt["assets"],receipt["asset_bytes"]))
        self.assertEqual(receipt["source_bytes"],sum(row["size"] for row in receipt["layers"]))
        self.assertFalse(result["choices"]["options"]["extras_ack"])
        folder=Path(result["path"])
        self.assertTrue((folder/"quality"/"quality.gpkg").exists())
        data=json.loads((folder/"report.json").read_text())
        self.assertEqual(data["reference"]["radius_m"],1737400)
        self.assertEqual(data["status"]["absolute"],"not_evaluated")
        self.assertNotIn(str(self.root),json.dumps(data,ensure_ascii=False))
        self.assertEqual(len(data["inputs_included"]),2)
        self.assertEqual(result["asset_bytes"],sum((folder/r["file"]).stat().st_size for r in data["inputs_included"]))
        self.assertEqual(result["bytes"],sum(p.stat().st_size for p in folder.rglob("*") if p.is_file()))
        self.assertNotIn("source",data["inputs_included"][0])
        self.assertEqual(data["map"]["area"],data["issues"]["pixels"])
        self.assertTrue(any(q["id"].endswith("/contributors") for q in data["files"]))
        self.assertTrue((folder/"mosaic-sources.csv").is_file())
        self.assertIn("普通镶嵌来源",(folder/"report.html").read_text())
        main=next(r for r in data["files"] if r["id"]==self.main["layer"])
        from planetary_workbench.raster_metadata import assess_header, probe_raster
        header = probe_raster(folder / main["file"], PREFIX)
        self.assertEqual(header["workbench_product"], "mosaic")
        self.assertEqual(header["workbench_role"], "product")
        self.assertFalse(assess_header(header)["candidate"])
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
        self.assertEqual((second["assets"],second["asset_bytes"]),(0,0))
        other=Path(second["path"])
        self.assertNotEqual(other,folder)
        self.assertTrue((other/"report.html").exists())
        self.assertFalse((other/"inputs").exists())
        self.assertFalse(list(other.rglob("*.tif")))
        self.assertFalse(list(other.rglob("*.gpkg")))
        self.assertEqual((folder/"SHA256SUMS").read_text().splitlines(),entries)
        # Losing a removable drive must not leave an active success action.
        moved=other.with_name("临时移走")
        other.rename(moved)
        self.assertEqual(self.q("status")["status"],"stale")
        other.symlink_to(moved,target_is_directory=True)
        self.assertEqual(self.q("status")["status"],"stale")
        other.unlink()
        moved.rename(other)
        self.assertEqual(self.q("status")["status"],"succeeded")
        report=other/"report.json"
        original=report.read_bytes()
        report.write_bytes(b" "+original[1:])
        stale=self.q("status")
        self.assertEqual((stale["status"],stale["id"]),("stale",second["id"]))
        self.assertNotIn("stamps",stale)
        self.assertEqual((folder/"SHA256SUMS").read_text().splitlines(),entries)
