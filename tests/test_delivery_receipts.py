"""Independent local tasks and frozen evidence. No production archive or user data."""
import hashlib
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from planetary_workbench import archive_files as archive, delivery_plan as plans, production_delivery as delivery, workflow_product
from planetary_workbench import height_check, production, production_derived, result_index, result_review
from planetary_workbench.auditstate import atomic_json, fingerprint
from planetary_workbench.domain import ConflictError, ValidationError
from test_production_rasters import AVAILABLE, PREFIX, REGION, prepare, wait_for


class Attachments(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name).resolve()
        self.options=plans.options(dict(pdf=False,format="none",joint_points=True,inputs=True,
                                        clouds=True,spots=True,extras_ack=True),dict(type="elevation"))
        self.root=self.book("repaired")
        self.parent=self.book("original")
        self.image=self.file(self.path,"shared.img",b"test image","input")
        for book in (self.root,self.parent):
            book.snap["images"]=[dict(self.image,path=str(self.path/"shared.img"),id="same")]
            book.state["input_hashes"]={"same":self.image["sha256"]}
        self.add(self.root,"local-dem","dem","product","candidate.tif",candidate=True)
        self.table=self.add(self.root,"merged","dem","joint_points","joint-points.csv")
        self.add(self.parent,"merged","dem","joint_points","joint-points.csv")
        self.cloud=self.add(self.parent,"cloud-1","stereo","product","cloud.tif")
        self.spots=self.add(self.parent,"exam","height_check","spots","spot-residuals.csv")

    def book(self,name):
        return SimpleNamespace(rid=name,path=self.path/name,invalid={},
            snap=dict(options=dict(mode="terrain_fusion",point_fusion=True)),state=dict(completed=[]))

    def file(self,path,name,data,role):
        path.mkdir(parents=True,exist_ok=True)
        f=path/name
        f.write_bytes(data)
        return dict(name=name,role=role,size=len(data),attrs=archive.attrs(f.stat()),
                    sha256=hashlib.sha256(data).hexdigest())

    def add(self,book,sid,kind,role,name,**results):
        item=self.file(book.path/"results"/sid,name,(name+"\n").encode(),role)
        book.state["completed"].append(dict(id=sid,kind=kind,result=results,files=[item]))
        return item

    def test_unique_files_and_role_evidence(self):
        rows=plans.assets_for([self.root,self.parent],self.options)
        self.assertEqual([(r["run"],r["role"]) for r in rows],
            [("repaired","input"),("repaired","joint-points"),("original","cloud"),("original","spots")])
        self.assertEqual(sum(a["size"] for a in rows),sum(r["size"] for r in (self.image,self.table,self.cloud,self.spots)))
        for book in (self.root,self.parent):
            menu=plans.inventory(book.snap,book.state,book.invalid)
            self.assertTrue(menu["joint_points"])
            self.assertEqual(menu["unavailable"],{})
            self.assertTrue(all(set(r)=={"role","id","size","sha256"} for r in menu["attachments"]))
        self.assertNotIn("local-dem",[r["id"] for r in rows])

    def test_ambiguous_or_changed_evidence_does_not_block_plain_reports(self):
        for fault in (dict(size=self.table["size"]+1),dict(size=True),dict(sha256=""),
                      dict(role="wrong"),dict(name="other.csv"),dict(attrs=[])):
            with self.subTest(fault=fault):
                before=self.table.copy()
                self.table.update(fault)
                with self.assertRaises(ValidationError):
                    plans.assets_for([self.root,self.parent],self.options)
                self.assertEqual(plans.assets_for([self.root,self.parent],plans.BASE_OPTS),[])
                inventory=plans.inventory(self.root.snap,self.root.state,{})
                self.assertFalse(inventory["joint_points"])
                self.assertIn("joint_points",inventory["unavailable"])
                self.table.update(before)
        self.root.state["completed"][-1]["files"].append(self.table.copy())
        with self.assertRaisesRegex(ValidationError,"重复"):
            plans.assets_for([self.root,self.parent],self.options)

    def test_cross_role_digest_collision_cannot_silently_drop_an_attachment(self):
        self.spots["sha256"]=self.cloud["sha256"]
        with self.assertRaisesRegex(ValidationError,"角色"):
            plans.assets_for([self.root,self.parent],self.options)

    def test_report_only_joint_copy_and_exact_manifest(self):
        package=self.path/"交付"
        (package/"quality").mkdir(parents=True)
        for k in ("report.json","report.html","quality/overview.png"):
            (package/k).write_bytes(b"test")
        asset,=plans.assets_for([self.parent],{"joint_points":True})
        row=delivery.extra(asset,package,lambda:None)
        self.assertEqual((row["run"],row["role"],row["id"]),("original","joint-points","merged"))
        self.assertEqual((package/row["file"]).stat().st_size,self.table["size"])
        self.assertNotIn("source",row)
        doc=dict(executions=[],primary=dict(run="r"),files=[],issues=None,inputs_included=[row],
                 output=dict(gpkg=False,pdf=False,qgis=False))
        delivery.present.csv_report(package,doc)
        for changes in ([row,row],[row,dict(row,file="inputs/other.csv")],[dict(row,size=row["size"]-1)],
                        [dict(row,sha256="0"*64)],[dict(row,role="unknown")],[dict(row,run="")]):
            with self.subTest(rows=changes),self.assertRaises(ValidationError):
                delivery.manifest(package,dict(doc,inputs_included=changes),lambda:None)
        count,size=delivery.manifest(package,doc,lambda:None)
        files=[p for p in package.rglob("*") if p.is_file()]
        self.assertEqual((count,size),(len(files),sum(p.stat().st_size for p in files)))

    def test_height_checks_require_the_same_parent_report_not_just_a_dem_hash(self):
        terrain=dict(id="merged",result=dict(valid=10))
        source=SimpleNamespace(rid="a"*32,path=self.path/("a"*32),layers={"merged/product":{"kind":"dem"}},
            snap={"options":{"mode":"terrain_fusion"}},state=dict(hash="b"*64,revision=1),
            steps={"merged":terrain},layer=lambda key:dict(sha256="c"*64,title="DEM"),invalid={})
        path=self.path/("d"*32)
        path.mkdir()
        link=dict(id=source.rid,hash=source.state["hash"],revision=1,reports={"merged":fingerprint(terrain)})
        validation=dict(status="held_out",purpose="check",layers=[dict(sha256="c"*64)])
        files=[dict(self.spots),dict(self.spots,name="mean-height-residual.tif",role="product",sha256="d"*64)]
        step=dict(id="check",kind="height_check",files=files,result=dict(validation=validation))
        state=dict(id=path.name,task_id=self.path.name,revision=1,status="succeeded",count=1,
                   updated_at="2026-01-01",completed=[step])
        def read(parent):
            snap=dict(task_id=self.path.name,revision=1,steps=[dict(id="check")],upstream=parent,
                      options=dict(mode="height_check",step_id="merged"))
            atomic_json(path/"snapshot.json",snap)
            atomic_json(path/"state.json",dict(state,hash=fingerprint(snap)))
            return plans.checks(None,[source])
        check,=read(link)
        self.assertEqual(check["attachments"][0]["role"],"spots")
        self.assertEqual(check["items"][0]["id"],"check/product")
        self.assertEqual(check["record"],fingerprint([step]))
        for stale in (dict(revision=2),dict(hash="e"*64),dict(reports={}),dict(reports={"merged":"2"*64})):
            with self.subTest(stale=stale):
                self.assertEqual(read({**link,**stale}),[])


class HeightReceipts(unittest.TestCase):
    """Read real frozen manifests and file attributes, without opening a raster or starting a job."""
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder=Path(tmp.name).resolve()
        self.output=folder/"交付"
        self.output.mkdir()
        self.tid="test"
        self.root=folder/"db"/"production"/self.tid
        jobs=SimpleNamespace(_run=lambda tid,rid:self.root.parent/tid/rid,
                             store=SimpleNamespace(data_dir=folder/"db"))
        self.views=SimpleNamespace(books=result_index.Books(jobs),production=jobs,prefix=lambda:"offline")
        # The registered products are the subject of the check, not a live laser point database.
        for mock in (patch.object(height_check,"verify",return_value=(None,None)),
                     patch.object(plans,"capabilities",return_value=dict(pdf=False,qgis=False))):
            mock.start()
            self.addCleanup(mock.stop)
        self.dem=self.make_run("a"*32)
        self.center=self.make_run("b"*32,0)
        self.wide=self.make_run("c"*32,5)

    def make_run(self,rid,diameter=None):
        exam=diameter is not None
        mode,sid=("height_check","residuals") if exam else ("dem","dem")
        step=dict(id=sid,kind=mode,label=sid,index=None,dependencies=[])
        grid=dict(width=2,height=2,extent=[0,0,2,2],name="Moon",proj="test",wkt="test",
                  radius_m=1737400,resolution_m=1,mask={})
        snap=dict(task_id=self.tid,title=mode,revision=1,options=dict(mode=mode),steps=[step],
                  images=[],grids=dict(output=grid))
        result=dict(raster=dict(valid_pixels=3,area_pixels=4))
        folder=self.root/rid/"results"/sid
        folder.mkdir(parents=True)
        def asset(name,role):
            path=folder/name
            path.write_bytes((rid+name).encode())
            return dict(name=name,role=role,size=path.stat().st_size,attrs=archive.attrs(path.stat()),
                        sha256=production.digest(path))
        files=[asset("product.tif","product")]
        if exam:
            dem=self.dem
            parent=dem.steps["dem"]
            original=production_derived.registered(dem.path,parent,"product")
            snap["options"].update(step_id="dem",parent_id=dem.rid,purpose="tune",diameter_m=diameter)
            snap.update(upstream=production_derived.freeze_parent(dem.path,dem.state,[parent],[original]),
                        laser=dict(comparison_only=True,purpose="tune"))
            stats=dict(n=2,orbits=1,rmse=1.)
            layer=dict(role="product",valid=2,count=2,sha256=original["sha256"],stats=stats)
            result["validation"]=dict(layers=[layer],purpose="tune",status="tuning",diameter_m=diameter)
            files.append(asset("spot-residuals.csv","spots"))
        record=dict(step,result=result,files=files,inputs={},parents={},plan_hash=fingerprint(snap))
        state=dict(task_id=self.tid,id=rid,status="succeeded",revision=1,hash=fingerprint(snap),
                   count=1,completed=[record],input_hashes={},updated_at="2026-12-27")
        atomic_json(folder/"step.json",record)
        atomic_json(self.root/rid/"state.json",state)
        atomic_json(self.root/rid/"snapshot.json",snap)
        book=self.views.books.get(self.tid,rid)
        self.assertEqual(book.invalid,{})
        return book

    def menu(self):
        with patch.object(production,"digest",side_effect=AssertionError("menu read a full product")):
            return plans.setup(self.views,self.dem,"dem/product")

    def request(self,exam,fmt="none"):
        src=self.dem
        return dict(version=src.version,layer="dem/product",directory=str(self.output),
                    groups=[dict(run=src.rid,version=src.version,record=fingerprint(src.state["completed"]),
                                 layers=[] if fmt=="none" else ["dem/product"])],
                    options=dict(pdf=False,gpkg=False,format=fmt,check=exam.rid if exam else None))

    def plan(self,exam,fmt="none"):
        return plans.Plan(self.views,self.tid,self.dem.rid,self.request(exam,fmt))

    def test_primary_inspection_uses_the_same_frozen_evidence_as_an_attachment(self):
        attached={c["id"]:c for c in self.menu()["checks"]}
        for check in (self.center,self.wide):
            with patch.object(production,"digest",side_effect=AssertionError("unexpected raster read")):
                menu=plans.setup(self.views,check,"residuals/product")
            self.assertFalse(menu["checks"])
            source=menu["runs"][0]["inspection"]
            self.assertEqual(source["parent"],self.dem.rid)
            self.assertEqual(source["step"],"dem")
            for k in ("status","comparison_only","sampling_source","diameter_m"):
                self.assertEqual(source[k],attached[check.rid][k])
            request=dict(version=check.version,layer=menu["selected"],directory=str(self.output),
                groups=[dict(run=g["run"],version=g["version"],record=g["record"],layers=[]) for g in menu["runs"]],
                options=dict(pdf=False,gpkg=False,format="none"))
            plan=plans.Plan(self.views,self.tid,check.rid,request)
            self.assertIsNone(plan.choices["options"]["check"])
            self.assertEqual(plan.choices["groups"],request["groups"])
            self.assertEqual([g["record"] for g in plan.description["runs"]],[g["record"] for g in request["groups"]])
        self.assertEqual(list(self.output.iterdir()),[])

    def test_primary_inspection_does_not_guess_a_diameter_or_dem(self):
        check=self.center
        report=check.steps["residuals"]["result"]["validation"]
        def summary():
            return plans.setup(self.views,check,"residuals/product")["runs"][0]["inspection"]
        del report["diameter_m"]
        self.assertEqual(summary()["sampling_source"],"snapshot")
        self.assertEqual(summary()["diameter_m"],0)
        report.update(diameter_m=5,status="held_out",purpose="check",repeated=False,related=[])
        conflict=summary()
        self.assertEqual(conflict["sampling_source"],"conflict")
        self.assertNotIn("diameter_m",conflict)
        self.assertEqual(conflict["status"],"dependent")
        self.assertNotIn("comparison_only",conflict)
        del check.snap["options"]["diameter_m"]
        report["diameter_m"]=0
        unknown=summary()
        self.assertEqual(unknown["sampling_source"],"unknown")
        self.assertNotIn("diameter_m",unknown)
        report["layers"][0]["sha256"]="0"*64
        self.assertNotIn("parent",summary())
        del report["layers"]
        self.assertNotIn("parent",summary())
        del check.steps["residuals"]["result"]["validation"]
        self.assertEqual(summary(),dict(status=None,sampling_source="unknown"))

    def test_two_diameters_share_dem_but_not_receipts(self):
        menu=self.menu()
        self.assertEqual(menu["unavailable_checks"],0)
        self.assertEqual([(c["id"],c["diameter_m"]) for c in menu["checks"]],
                         [(self.center.rid,0),(self.wide.rid,5)])
        for fmt in ("none","tif"):
            center,wide=self.plan(self.center,fmt),self.plan(self.wide,fmt)
            self.assertNotEqual(center.sign,wide.sign)
            for item,plan in zip(menu["checks"],(center,wide),strict=True):
                source=plan.description["runs"][-1]
                saved=plan.choices["groups"][-1]
                self.assertEqual(item["id"],plan.choices["options"]["check"])
                self.assertEqual(item["version"],source["snapshot"])
                self.assertEqual(item["index_version"],source["version"])
                self.assertEqual((saved["run"],saved["version"],saved["record"]),
                                 (item["id"],item["index_version"],item["record"]))
                self.assertEqual(saved["layers"],[] if fmt=="none" else ["residuals/product"])
        self.assertEqual(list(self.output.iterdir()),[])

    def test_changed_files_removed_before_selection_and_still_count_as_missing_evidence(self):
        for rid,name in zip("def",("spot-residuals.csv","product.tif","step.json"),strict=True):
            with self.subTest(name=name):
                check=self.make_run(rid*32,7)
                self.assertIn(check.rid,[x["id"] for x in self.menu()["checks"]])
                path=check.path/"results"/"residuals"/name
                info=path.stat()
                # Same size and mtime, but the registered file was replaced.
                other=path.with_suffix(".swap")
                other.write_bytes(b"x"*info.st_size)
                os.utime(other,ns=(info.st_atime_ns,info.st_mtime_ns))
                other.replace(path)
                menu=self.menu()
                self.assertEqual([x["id"] for x in menu["checks"]],[self.center.rid,self.wide.rid])
                self.assertEqual(menu["unavailable_checks"],"def".index(rid)+1)
                with self.assertRaises(ValidationError):
                    self.plan(check)
        evidence=result_review.quality(self.views,self.dem,{"dem"})
        self.assertEqual(evidence["incomplete"],["dem"])
        self.assertEqual(len(evidence["vertical"]),2)
        self.assertEqual(len(self.plan(self.center).books),2)
        self.assertEqual(len(self.plan(None).books),1)

    def test_reregistered_table_invalidates_preview_even_without_attachment(self):
        initial=self.menu()["checks"][0]
        body=self.request(self.center)
        tasks=delivery.Delivery(self.views)
        self.addCleanup(tasks.close)
        preview=tasks.request(self.tid,self.dem.rid,"plan",body)
        self.assertEqual((preview["assets"],preview["files"]),(0,0))
        path=self.center.path
        state=production.document(path/"state.json")
        step=state["completed"][0]
        folder=path/"results"/step["id"]
        item=next(f for f in step["files"] if f["role"]=="spots")
        table=folder/item["name"]
        table.write_bytes(b"z"*item["size"])
        item.update(attrs=archive.attrs(table.stat()),sha256=production.digest(table))
        atomic_json(folder/"step.json",step)
        atomic_json(path/"state.json",state)
        updated=self.menu()["checks"][0]
        for field in ("id","index_version","version","diameter_m"):
            self.assertEqual(initial[field],updated[field])
        self.assertNotEqual(initial["record"],updated["record"])
        with patch.object(delivery,"Job",side_effect=AssertionError("started stale export")):
            with self.assertRaisesRegex(ValidationError,"来源已变化"):
                tasks.request(self.tid,self.dem.rid,"start",dict(plan=body,hash=preview["hash"]))
        refreshed=tasks.request(self.tid,self.dem.rid,"plan",body)
        self.assertNotEqual(refreshed["hash"],preview["hash"])
        self.assertEqual(refreshed["runs"][-1]["record"],updated["record"])
        self.assertEqual(list(self.output.iterdir()),[])

    def test_old_delivery_is_checked_independently_of_live_selection(self):
        plan=self.plan(self.center)
        job=delivery.Job(plan)
        folder=self.output/f"Moon-{self.dem.rid[:8]}-{job.key[:8]}"
        folder.mkdir()
        stamps={}
        for name in ("manifest.json","SHA256SUMS","report.json"):
            (folder/name).write_bytes(b"{}")
            stamps[name]=archive.attrs((folder/name).stat())
        receipt=dict(job.data,status="succeeded",percent=100,cancellable=False,path=str(folder),
                     bytes=6,count=3,assets=0,asset_bytes=0,facts=dict(title="historic"))
        delivery._save_receipt(self.dem.path,receipt,stamps)
        def history():
            return delivery._last_receipt(self.views.production,self.tid,self.dem.rid)
        (self.center.path/"results"/"residuals"/"spot-residuals.csv").unlink()
        self.assertEqual([c["id"] for c in self.menu()["checks"]],[self.wide.rid])
        self.assertEqual(history(),receipt)
        (folder/"report.json").unlink()
        self.assertEqual(history()["status"],"stale")


@unittest.skipUnless(AVAILABLE and PREFIX,"需要配置小样 GDAL 环境")
class SharedInputs(unittest.TestCase):
    def test_same_inputs_are_independent_tasks(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path=Path(tmp.name)
        output=path/"交付"
        output.mkdir()
        service,tid,ids=prepare(path,PREFIX)
        self.addCleanup(service.results.close)
        jobs=service.production
        other=service.store.create_task({"name":"另一个任务"})["id"]
        service.store.update_task(other,{"revision":1,"task":{"name":"同源任务"},"region":REGION})
        for key in ("left","right"):
            service.catalog.import_path(other,str(path/(key+".tif")))
        self.assertEqual(set(ids),{row["id"] for row in service.catalog.references(other)})

        def query(task,run,action,body):
            return service.results.request(task,run,"delivery_"+action,body)

        def setup(task):
            opts=dict(mode="mosaic",confirm_ortho=True,image_ids=ids,resolution_m=30,blend="first")
            plan=jobs.plan(task,opts)
            run=jobs.start(task,dict(options=opts,hash=plan["hash"]))["id"]
            state=wait_for(jobs,task,run,timeout=25)
            self.assertEqual(state["status"],"succeeded",state["error"])
            view=service.results.request(task,run,"layers",{})
            product=next(a for a in view["layers"] if a["role"]=="product")
            ref=dict(layer=product["id"],version=view["version"])
            setup=query(task,run,"setup",ref)
            self.assertEqual(setup["task_id"],task)
            groups=[dict(run=g["run"],version=g["version"],layers=[]) for g in setup["runs"]]
            body=dict(ref,directory=str(output),groups=groups,
                      options=dict(format="none",inputs=True,extras_ack=True,pdf=False,gpkg=False))
            receipt=query(task,run,"plan",body)
            self.assertEqual(receipt["task_id"],task)
            self.assertEqual(receipt["version"],view["version"])
            self.assertEqual(receipt["assets"],2)
            self.assertEqual(receipt["asset_bytes"],sum(f["size"] for f in receipt["attachments"]))
            self.assertEqual(receipt["attachments"],[dict(f,run=run) for f in setup["runs"][0]["attachments"]])
            self.assertEqual(receipt["runs"][0]["record"],setup["runs"][0]["record"])
            item=dict(id=run,revision=state["revision"],version=0,hash=state["hash"],attempt=state["attempt"],restore=None)
            change=workflow_product.change(jobs,task,dict(item,action="preview"))
            return run,body,receipt,dict(item,action="confirm",receipt=change["receipt"]),Path(state["directory"])/product["step"]/product["name"]

        a,one,da,pa,first=setup(tid)
        b,two,db,pb,second=setup(other)
        self.assertNotEqual(da["hash"],db["hash"])
        self.assertNotEqual(pa["receipt"],pb["receipt"])
        with self.assertRaises(ValidationError):
            query(other,b,"start",dict(hash=da["hash"],plan=two))
        with self.assertRaises(ConflictError):
            workflow_product.change(jobs,other,dict(pb,receipt=pa["receipt"]))
        self.assertNotIn("versions",jobs.list(other))
        workflow_product.change(jobs,tid,pa)
        self.assertTrue(jobs.list(tid)["versions"]["ready"])
        self.assertNotIn("versions",jobs.list(other))
        workflow_product.change(jobs,other,pb)
        release=dict(action="preview",version=1,revision=pa["revision"],id=None,hash=None,attempt=None,restore=None)
        proof=workflow_product.change(jobs,tid,release)
        workflow_product.change(jobs,tid,dict(release,action="confirm",receipt=proof["receipt"]))
        restore=dict(pa,action="preview",version=2,restore=1)
        del restore["receipt"]
        preview=workflow_product.change(jobs,tid,restore)
        # Simulate a file change after the main file has been hashed but before
        # the version has been saved. Never mutate the shared raw input.
        original=workflow_product._affected
        def mutated(*args):
            result=original(*args)
            first.touch()
            return result
        with patch.object(workflow_product,"_affected",side_effect=mutated):
            with self.assertRaisesRegex(ValidationError,"已失效"):
                workflow_product.change(jobs,tid,dict(restore,action="confirm",receipt=preview["receipt"]))
        self.assertEqual(jobs.list(tid)["versions"]["version"],2)
        with self.assertRaises(ValidationError):
            query(tid,a,"plan",one)
        self.assertFalse(jobs.list(tid)["versions"]["ready"])
        self.assertTrue(jobs.list(other)["versions"]["ready"])
        self.assertTrue(second.is_file())
        self.assertEqual(query(other,b,"plan",two)["hash"],db["hash"])
        self.assertEqual(list(output.iterdir()),[])
