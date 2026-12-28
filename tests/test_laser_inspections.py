"""Small, offline first-use checks. All point files, ledgers and runs are disposable."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import csv
import json
import sqlite3
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import patch

from planetary_workbench import height_check as check, laser, laser_inspections as ledger, laser_reuse
from planetary_workbench import production_derived, result_assessment
from planetary_workbench.auditstate import atomic_json
from planetary_workbench.domain import rectangle, ValidationError
from planetary_workbench.production_grid import make_grid
from test_meridian_regions import AVAILABLE
from test_production_rasters import PREFIX, run_gdal


@skipUnless(AVAILABLE,"需要本地空间组件")
class FirstUse(TestCase):
    def setUp(self):
        wd=tempfile.TemporaryDirectory()
        self.addCleanup(wd.cleanup)
        self.root=Path(wd.name)
        self.region=rectangle(dict(west=-.01,east=.01,south=-.01,north=.01))
        self.grid=make_grid(self.region,30)
        self.db=self.root/"laser"/".inspections"/ledger.NAME
        self.enterContext(patch("planetary_workbench.laser_sources.request",side_effect=AssertionError("离线测试")))

    def ingest(self,name,*,task="a",orbit=285,hour=6,lon=".001",height=11,channel=1,
               declared=False,pid="p",extra=(),manual=None,buffer=0):
        tid=task*32
        base=self.root/"laser"/tid
        base.mkdir(parents=True,exist_ok=True)
        task=dict(id=tid,revision=1,region=self.region)
        job=laser.Job("estimate",tid)
        opts=dict(path=str(self.root/name),kind="csv",frame="MOON_ME_DE421",revision=1,buffer_m=buffer)
        if not declared:
            nrb=self.root/f"{orbit}-{hour}.nrb"
            if not nrb.exists():
                nrb.write_text(" No.     Event UTC A-NODE     Event SCLK A-NODE\n=====  ====================  ====================\n"+
                    "".join(f"  {orbit+i}  2009 JUL 18 {hour-1+2*i:02d}:12:58    1/0269586778.28227\n"
                            for i in range(4)))
            opts["nrb"]=str(nrb)
        with Path(opts["path"]).open("w",encoding="utf8",newline="") as f:
            w=csv.writer(f)
            w.writerow(["point_id","longitude","latitude","height_m","utc","channel","quality","orbit"])
            for i,x in enumerate((lon,".002",".003")):
                w.writerow([pid+str(i),x,0,height+i,"" if declared else f"2009-07-18T{hour+2*i:02d}:12:59Z",
                            "" if declared else channel,0,orbit+i])
            w.writerows(extra)
        plan=laser.estimate(task,opts,base,job)
        item=laser.acquire(task,dict(reviewed=plan["reviewed"]),base,job)
        roles=manual or {str(orbit+i):k for i,k in enumerate(("check","tune","control"))}
        args=dict(collection=item["id"],options=dict(manual=roles))
        part=laser._partition(base,task,args,job,False)
        frozen=laser._partition(base,task,dict(args,reviewed=part["reviewed"]),job,True)
        opts=check.settings(dict(mode="height_check",parent_id="b"*32,step_id="dem",
            purpose="check",confirm_final=True,collection=item["id"],reviewed=frozen["reviewed"]))
        folder,_,proof=check._proof(self.root,tid,opts,self.region,self.grid)
        return SimpleNamespace(task=task,folder=folder,split=frozen,opts=opts,proof=proof,source=item["source_hash"])

    def previous(self,a):
        return check.previous_check(self.root,a.folder,a.source)

    def claim(self,a,code="a",repeated=False,**kwargs):
        return check._expose(self.root,a.folder,a.source,dict(assessment=code*64,repeated=repeated),
                             code*32,**kwargs)

    def prepare(self,a,**changes):
        opts=check.settings(a.opts|changes)
        source=dict(task_id=a.task["id"],grids=dict(dem=self.grid),options={})
        result=dict(unit="m",height_reference="sphere_1737400")
        state=dict(status="succeeded",completed=[dict(id="dem",kind="dem",result=result)])
        spec=dict(id="m",role="product",sha256="a"*64)
        catalog=SimpleNamespace(store=SimpleNamespace(data_dir=self.root))
        with (patch.object(production_derived,"registered",return_value=spec),
              patch.object(production_derived,"freeze_parent",return_value=dict(files=[spec]))):
            plan=check.prepare(catalog,a.task,{},opts,self.root,state,source,[])
        return dict(plan,options=opts,task_id=a.task["id"],region=self.region)

    def ctx(self,plan,code):
        run=self.root/"production"/plan["task_id"]/(code*32)
        work=run/"work"
        work.mkdir(parents=True)
        return SimpleNamespace(run=run,work=work,opts=plan["options"],plan=plan,poll=lambda:None,save=lambda **kw:None)

    def test_preview_rename_both_planned_before_first_use_and_restart(self):
        a,b=self.ingest("原表.csv"),self.ingest("改名.csv")
        self.assertNotEqual(a.source,b.source)
        self.assertEqual(a.proof["sha256"],b.proof["sha256"])
        self.assertEqual(a.split["groups"],b.split["groups"])
        first,pending=self.prepare(a),self.prepare(b)
        self.assertFalse(first["validation"]["repeated"] or pending["validation"]["repeated"])
        self.assertFalse(self.db.exists())
        self.assertIsNone(self.previous(b))
        original=self.ctx(first,"1")
        check.request(original,{"m":"dem.tif"})
        self.assertEqual(self.previous(b)["run"],original.run.name)
        stale=self.ctx(pending,"2")
        with self.assertRaisesRegex(ValidationError,"复用提示"):
            check.request(stale,{"m":"dem.tif"})
        self.assertFalse((stale.work/"spots.csv").exists())
        self.assertIsNone(check._history(b.folder))
        refreshed=self.prepare(b)
        self.assertTrue(refreshed["validation"]["repeated"])
        self.assertTrue(any("盲检" in s for s in refreshed["warnings"]))
        second=self.ctx(refreshed,"3")
        payload,_=check.request(second,{"m":"dem.tif"})
        self.assertTrue(payload["validation"]["repeated"])
        self.assertEqual((second.work/"spots.csv").read_bytes(),(original.work/"spots.csv").read_bytes())
        self.assertEqual(self.prepare(a)["validation"],first["validation"])
        self.assertTrue(self.prepare(a,alert_m=5)["validation"]["repeated"])
        self.assertTrue(self.prepare(b)["validation"]["repeated"])
        check.request(self.ctx(first,"4"),{"m":"dem.tif"})
        self.assertEqual(self.previous(a)["run"],original.run.name)

    def test_orbit_or_sample_across_tasks_after_collection_removal(self):
        a=self.ingest("first.csv",extra=[["other",.006,0,41,"2009-07-18T06:38:15Z",4,0,285]])
        self.claim(a)
        a.folder.rename(self.root/"archived")
        # Another shot along the same orbit. Another version of the same shot
        # with an edited orbit table. A subset with the time columns stripped.
        for b in (self.ingest("track.csv",task="b",channel=2,lon="-.003",height=12),
                  self.ingest("time.csv",task="c",orbit=410,pid="z",lon=".006",height=70),
                  self.ingest("location.csv",task="d",orbit=511,pid="later",declared=True,lon=".006")):
            self.assertTrue(self.previous(b))
            with self.assertRaises(ValidationError):
                self.claim(b,"b")
        # Same coordinates, distinct timed shots and distinct orbits.
        c=self.ingest("unrelated.csv",task="c",orbit=713,hour=12)
        self.assertIsNone(self.previous(c))
        self.claim(c,"c")

    def test_local_reuse_finder_flags_copies_and_propagates_cancellation(self):
        a=self.ingest("original.csv")
        b=self.ingest("copy.csv",task="b")
        c=self.ingest("independent.csv",task="c",orbit=710,hour=12)
        self.claim(a)
        items=[dict(p.task,name=p.folder.name) for p in (a,b,c)]
        api=SimpleNamespace(store=SimpleNamespace(data_dir=self.root,list_tasks=lambda:items),
                            _root=lambda tid:self.root/"laser"/tid)
        options=dict(revision=1,buffer_m=0)
        job=laser.Job("find-local",c.task["id"])
        found=laser_reuse.locate(api,c.task,options,job)
        self.assertEqual(found["skipped"],0)
        self.assertEqual({r["source"]:r["checked"] for r in found["items"]},
                         {a.source:True,b.source:True,c.source:False})
        self.assertIsNone(check._history(b.folder))
        with patch.object(ledger,"lookup",side_effect=InterruptedError("已停止核对")):
            with self.assertRaises(InterruptedError):
                laser_reuse.locate(api,c.task,options,job)

    def test_tune_control_and_buffer_are_not_consumed_as_checks(self):
        a=self.ingest("A.csv",buffer=100,manual={"285":"check","286":"tune","287":"control","288":"check"},
                      extra=[["buffer",.011,0,22,"","",0,288]])
        self.assertIn([288,"check",0,1],a.split["groups"])
        plan=self.prepare(a,purpose="tune",confirm_final=False)
        self.assertNotIn("laser_inspections.py",plan["algorithm"])
        check.request(self.ctx(plan,"1"),{"m":"dem.tif"})
        self.assertFalse(self.db.exists())
        self.assertIsNone(self.previous(a))
        self.claim(a)
        for orbit in (286,287,288):
            b=self.ingest(f"{orbit}.csv",task="c",orbit=orbit,hour=8+2*(orbit-286),lon=".002")
            self.assertIsNone(self.previous(b))
        self.claim(b,"b")

    def test_missing_time_fallback_handles_wrap_in_both_directions(self):
        a=self.ingest("declared.csv",declared=True,lon="359.999")
        self.claim(a)
        b=self.ingest("timestamp.csv",orbit=600,hour=12,lon="-.001",height=90)
        self.assertTrue(self.previous(b))
        c=self.ingest("same-id.csv",orbit=900,hour=14,lon="-.004",declared=True)
        self.assertIsNone(self.previous(c))

    def test_fallback_comparison_does_not_reclassify_original(self):
        for i,missing in enumerate((False,True)):
            with self.subTest(first_lacks_utc=missing):
                x=str(.003+.001*i)
                a=self.ingest(f"original{i}.csv",orbit=300+20*i,hour=6+2*i,lon=x,declared=missing)
                b=self.ingest(f"copy{i}.csv",task="b",orbit=600+20*i,hour=6+2*i,lon=x,declared=not missing)
                original=self.prepare(a)
                self.assertFalse(original["validation"]["repeated"])
                check.request(self.ctx(original,str(i+1)),{"m":"dem.tif"})
                compare=self.prepare(b)
                self.assertTrue(compare["validation"]["repeated"])
                check.request(self.ctx(compare,str(i+3)),{"m":"dem.tif"})
                self.assertEqual(self.prepare(a)["validation"],original["validation"])
                check.request(self.ctx(original,str(i+5)),{"m":"dem.tif"})
                self.assertTrue(self.prepare(b)["validation"]["repeated"])
                self.assertTrue(self.prepare(a,alert_m=4)["validation"]["repeated"])

    def test_legacy_local_and_shared_receipts_and_persistent_transfer(self):
        a=self.ingest("A.csv")
        b=self.ingest("B.csv",task="d",orbit=620,hour=12,lon="-.005")
        shared=check._archive(self.root,b.source,True)/"final-inspection.json"
        legacy=a.folder/"final-inspection.json"
        atomic_json(legacy,dict(assessment="a"*64,run="old"))
        atomic_json(shared,dict(assessment="b"*64,run="other"))
        files={p:p.read_bytes() for p in (legacy,shared)}
        copy=self.ingest("C.csv",task="c",pid="later")
        subset=self.ingest("D.csv",task="d",orbit=700,declared=True,lon="-.005")
        self.assertEqual(self.previous(copy)["run"],"old")
        self.assertEqual(self.previous(subset)["run"],"other")
        self.assertFalse(self.db.exists())
        other=self.ingest("E.csv",orbit=810,hour=14,lon=".008")
        self.claim(other,"e")
        for path,content in files.items():
            self.assertEqual(path.read_bytes(),content)
        a.folder.rename(self.root/"old")
        b.folder.rename(self.root/"other")
        self.assertEqual(self.previous(copy)["run"],"old")
        self.assertEqual(self.previous(subset)["run"],"other")

    def test_conflicting_legacy_first_uses_stay_repeated_after_migration(self):
        pair=[self.ingest("first.csv"),self.ingest("copy.csv",task="b")]
        plans=[self.prepare(item) for item in pair]
        for item,plan in zip(pair,plans):
            atomic_json(item.folder/"final-inspection.json",dict(assessment=plan["validation"]["assessment"]))
        self.assertNotEqual(plans[0]["validation"]["assessment"],plans[1]["validation"]["assessment"])
        for item in pair:
            self.assertTrue(self.prepare(item)["validation"]["repeated"])
        self.assertFalse(self.db.exists())
        self.claim(self.ingest("other.csv",task="c",orbit=700,hour=14),"c")
        for item,plan in zip(pair,plans):
            self.assertTrue(self.prepare(item)["validation"]["repeated"])
            with self.assertRaisesRegex(ValidationError,"复用提示"):
                check._expose(self.root,item.folder,item.source,plan["validation"],"stale")

    def test_concurrent_claim_only_one_can_be_first(self):
        a=self.ingest("A.csv")
        b=self.ingest("B.csv",task="b",lon=".005",channel=3)
        meet=threading.Barrier(2)
        def claim(item,code):
            meet.wait(timeout=5)
            try:
                self.claim(item,code)
            except ValidationError as error:
                self.assertIn("复用提示",str(error))
                return False
            return True
        with ThreadPoolExecutor(max_workers=2) as pool:
            both=[pool.submit(claim,a,"a"),pool.submit(claim,b,"b")]
            self.assertEqual(sum(f.result(timeout=15) for f in both),1)
        self.assertEqual(self.previous(a)["assessment"],self.previous(b)["assessment"])

    def test_cancel_first_transaction_and_retry_without_partial_usage(self):
        a=self.ingest("A.csv")
        b=self.ingest("B.csv",task="b")
        scan=ledger._batches
        def interrupt(*args):
            yield next(scan(*args))
            raise InterruptedError("在登记轨号之后取消")
        with patch.object(ledger,"_batches",interrupt),self.assertRaises(InterruptedError):
            self.claim(a)
        self.assertIsNone(self.previous(a))
        self.assertIsNone(self.previous(b))
        with closing(sqlite3.connect(self.db)) as db:
            for name in ("used","claims","indexed"):
                self.assertEqual(db.execute("SELECT count(*) FROM "+name).fetchone()[0],0)
        self.claim(b,"b")
        self.assertEqual(self.previous(a)["run"],"b"*32)

    def test_collision_in_later_batch_and_new_shots_of_a_repeated_check(self):
        a=self.ingest("old.csv",declared=True,lon=".007")
        self.claim(a)
        rows=[[str(i),i/1e5,0,10,"","",0,604] for i in range(260)]
        rows.append(["last",.007,0,44,"","",0,604])
        b=self.ingest("large.csv",task="b",declared=True,orbit=604,extra=rows)
        c=self.ingest("independent.csv",task="c",declared=True,orbit=800,lon=".0006")
        with self.assertRaisesRegex(ValidationError,"复用提示"):
            self.claim(b,"b")
        # The unrelated early rows in the rejected plan have not been exposed.
        self.assertIsNone(self.previous(c))
        self.claim(b,"b",repeated=True)
        self.assertEqual(self.previous(c)["run"],"b"*32)

    def test_preview_does_not_read_heights_or_write_point_data_to_receipts(self):
        a=self.ingest("first.csv",pid="secret-spot",height=18373)
        b=self.ingest("second.csv",orbit=501,hour=12,lon=".003")
        connect=ledger.laser_points.readonly
        def ids_only(path):
            db=connect(path)
            def permission(action,table,column,*_):
                if action==sqlite3.SQLITE_READ and table=="spots" and column not in {
                        "id","orbit","channel","utc","lon","lat","core"}:
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK
            db.set_authorizer(permission)
            return db
        with patch.object(ledger.laser_points,"readonly",ids_only):
            self.claim(a)
            before=(self.db.read_bytes(),self.db.stat().st_mtime_ns)
            self.assertIsNone(self.previous(b))
            self.assertFalse(self.prepare(b)["validation"]["repeated"])
            self.assertEqual(before,(self.db.read_bytes(),self.db.stat().st_mtime_ns))
        stored=self.db.read_bytes()
        for raw in (b"secret-spot",b"2009-07-18",b"first.csv",b"18373",str(self.root).encode()):
            self.assertNotIn(raw,stored)

    def test_commit_before_receipt_writes_still_prevents_reuse(self):
        a=self.ingest("A.csv")
        b=self.ingest("B.csv",task="b",lon=".004")
        with patch.object(check,"atomic_json",side_effect=OSError("disk")),self.assertRaises(OSError):
            self.claim(a)
        self.assertIsNone(check._history(a.folder))
        self.assertEqual(self.previous(b)["assessment"],"a"*64)
        with self.assertRaises(ValidationError):
            self.claim(b,"b")
        check._expose(self.root,a.folder,a.source,dict(assessment="a"*64,repeated=False),"different-run")
        self.assertEqual(check._history(a.folder)["run"],"a"*32)

    @skipUnless(PREFIX,"需要本机 GDAL")
    def test_duplicate_stays_a_comparison_after_actual_raster_sampling(self):
        a=self.ingest("first.csv")
        self.claim(a)
        b=self.ingest("copy.csv",task="e")
        ctx=self.ctx(self.prepare(b),"d")
        payload,_=check.request(ctx,{"m":"dem.tif"})
        req=dict(payload,grid=self.grid,options=ctx.opts,run_id=ctx.run.name,code=str(Path(check.__file__).parent))
        code="""
import sys,json
import numpy as np
from osgeo import gdal
gdal.UseExceptions()
req=json.loads(sys.argv[1])
sys.path.insert(0,req["code"])
import height_residuals as h
g=req["grid"]
ds=h.tr.layer("dem.tif",g,"dem","test")
z=np.full((g["height"],g["width"]),14.)
h.tr.write(ds,0,0,z,np.ones_like(z,bool))
ds=None
print(json.dumps(h.evaluate(req)["validation"]))
"""
        report=json.loads(run_gdal(ctx.work,PREFIX,code,json.dumps(req)))
        self.assertEqual((report["status"],report["absolute"]),("reused","not_evaluated"))
        stats=report["layers"][0]["stats"]
        self.assertAlmostEqual(stats["rmse"],3)
        row=dict(step="dem",n=stats["n"],total=1,rmse=stats["rmse"],orbits=stats["orbits"],
                 status=report["status"],purpose="check",repeated=report["repeated"])
        grade=result_assessment._inspection(dict(vertical=[row],incomplete=[]),dict(kind="dem",id="dem"))
        self.assertEqual((grade["held"],grade["external"],grade["single_track"]),(0,0,True))

    def test_incompatible_ledger_prevents_preview_and_execution(self):
        a=self.ingest("first.csv")
        b=self.ingest("second.csv",task="b")
        pending=self.prepare(b)
        self.claim(a)
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("PRAGMA user_version=400")
        with self.assertRaisesRegex(ValidationError,"版本不兼容"):
            self.prepare(b)
        ctx=self.ctx(pending,"1")
        with self.assertRaisesRegex(ValidationError,"版本不兼容"):
            check.request(ctx,{"m":"dem.tif"})
        self.assertFalse((ctx.work/"spots.csv").exists())

    def test_corrupt_ledger_or_link_does_not_authorize_a_fresh_check(self):
        a=self.ingest("A.csv")
        self.db.parent.mkdir()
        self.db.write_bytes(b"invalid")
        with self.assertRaises(ValidationError):
            self.previous(a)
        with self.assertRaises(ValidationError):
            self.claim(a)
        self.assertIsNone(check._history(a.folder))
        self.db.rename(self.db.with_suffix(".invalid"))
        self.db.symlink_to(a.folder/"spots.db")
        with self.assertRaises(ValidationError):
            self.previous(a)
        with self.assertRaises(ValidationError):
            self.claim(a)
