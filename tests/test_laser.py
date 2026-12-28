"""Laser acquisition: authoritative units, frame margins, frozen groups and recovery."""
from contextlib import closing
from copy import deepcopy
import csv
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import struct
import tempfile
import time
import unittest
from unittest.mock import patch

from planetary_workbench import laser,laser_sources as src,laser_points as points,laser_split
from planetary_workbench.auditstate import fingerprint
from planetary_workbench.domain import ValidationError,ConflictError,validate_region,rectangle
from planetary_workbench.laser_geometry import Area,boxes
from planetary_workbench.laser_orbits import Orbits
from planetary_workbench.production import digest,locked
from planetary_workbench.service import WorkbenchService
from test_meridian_regions import AVAILABLE,polar,POLY

DOMAIN=dict(west=-.1,east=.1,south=-.1,north=.1)
NRB=""" No.     Event UTC A-NODE     Event SCLK A-NODE
=====  ====================  ====================
  285  2009 JUL 18 05:12:58    1/0269586778.28227
  286  2009 JUL 18 07:12:58    1/0269586778.28227
  287  2009 JUL 18 09:12:58    1/0269586778.28227
  289  2009 JUL 18 13:12:58    1/0269586778.28227
"""
UTC="2009-07-18T06:12:59.12345678"
HEADER="Coordinated_Universal_Time,Pt_Longitude, Pt_Latitude, Pt_Radius, Flg, S,Frm, Sol_INC\n"
ROW=UTC+",359.999,0.002,1737.377643,0,3,10,91.4\n"
INDEX=["LROLOL_1XXX","DATA/LOLA_RDR/LRO_CO/LOLARDR_091990514.LBL","COMMISSIONING","MOON","LOLARDR_091990514_DAT",
       "V1.04","2014-07-24T02:51:53","LRO-L-LOLA-3-RDR-V1.0","DATA","2009-07-18T05:13:59.926","2009-07-18T07:13:17.926","2556815","2563973"]
BOX=[98,-89.34,99,-89.33]
TAG=["lolardr_262451140_dat","2026-09-02T13:37:45.583Z","6941881691"]
LABEL="LolaRDR_-89N-89N_98E99E_20261219T083752330_pts_csv"
LINK="https://oderest.rsl.wustl.edu/output/20261219t083747469/"+LABEL


class Body(io.BytesIO):
    def __init__(self,url,value,code=200,headers=None):
        self.url=url
        self.status=code
        self.headers={"Content-Length":str(len(value)),**(headers or {})}
        super().__init__(value)
    def geturl(self):return self.url


class Fake(unittest.TestCase):
    def setUp(self):
        root=tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root=Path(root.name)
        self.job=laser.Job("estimate","task")
        self.nrb=self.root/"orbit.nrb"
        self.index=self.root/"rdrindex.tab"
        self.nrb.write_text(NRB)
        with self.index.open("w") as f:
            csv.writer(f).writerow(INDEX)

    def test_polar_density_timeout_splits_only_incomplete_tiles(self):
        opts=dict(buffer_m=0,margin_m=0)
        def plan():
            return src.plan_ode(self.root,None,opts,self.job)
        def gds(box,mode,job):
            if mode=="p":
                try:
                    raise TimeoutError("slow")
                except TimeoutError as exc:
                    raise ValidationError("点表超时") from exc
            return dict(count=src.POLAR_COUNT+1 if box==BOX else 5)
        with patch.object(src,"boxes",side_effect=lambda *_:[(BOX,BOX)]), \
             patch.object(src,"catalog_snapshot",return_value=TAG),patch.object(src,"gds",side_effect=gds):
            p=plan()
            self.assertEqual(p["total"],2)
            key,folder,_=src._tile(self.root,TAG,p["parts"][0]["box"],self.job)
            hashes={s:src.store_file(folder,s,b"fixture") for s in ("spots.lbl","spots.csv")}
            src._publish(folder,key,hashes,box=p["parts"][0]["box"],count=5,release=TAG)
            with self.assertRaisesRegex(ValidationError,"细分"):
                src.acquire_ode(self.root,p,self.job)
            p2=plan()
            self.assertEqual((p2["total"],p2["cached"]),(3,1))
            self.assertEqual(p2["parts"][0]["key"],key)
            self.assertNotIn(p["parts"][1]["key"],[v["key"] for v in p2["parts"]])
            (folder/"spots.csv").write_bytes(b"invalid")
            self.assertEqual(plan()["cached"],0)

    def test_orbit_identity_requires_mapping(self):
        o=Orbits(self.nrb,self.index)
        self.assertEqual(o.by_id(91990514),(285,INDEX[4],"V1.04"))
        self.assertEqual(o.at(UTC),o.by_id(91990514))
        self.assertEqual(Orbits().by_id(91990514),(None,None,None))
        for t in ["2009-07-18T10:12:58","2009-07-18T09:12:58","2009-07-18T03:13:25","2026-10-03T22:21:45"]:
            self.assertIsNone(o.at(t)[0])

    def test_gds_requires_exact_aoi_csv_with_coherent_label(self):
        result=dict(Status="Success",Count="91",ResultFiles={"ResultFile":[dict(URL=LINK+"."+s,SizeKB="15") for s in ("lbl","csv")]},
                    QuerySummary=dict(query="LOLARDR",results="P",westernlon=98,easternlon=99,minlat=-89.34,maxlat=-89.33))
        def read(*args,**kw):return json.dumps(dict(GDSResults=result)).encode(),{}
        with patch.object(src,"fetch",side_effect=read):
            self.assertEqual(src.gds(BOX,"p",self.job)["count"],91)
            for key,value in (("minlat",-89.32),("results","c")):
                with patch.dict(result["QuerySummary"],{key:value}),self.assertRaises(ValidationError):
                    src.gds(BOX,"p",self.job)
            result["ResultFiles"]["ResultFile"][0]["URL"]=LINK.replace("wustl.edu","wustl.edu.invalid")+".lbl"
            with self.assertRaises(ValidationError):src.gds(BOX,"p",self.job)
        label=('TARGET_NAME = "Moon"\nINSTRUMENT_NAME = "Lunar Orbiter Laser Altimeter"\n'
               'FILE_RECORDS = 92\nRECORD_BYTES = 324\n^TABLE = ("'+LABEL+'.csv",2)\n')
        for name,unit in (("POINT_LONGITUDE","DEGREES"),("POINT_LATITUDE","DEGREES"),("POINT_RADIUS","KILOMETERS"),
                          ("POINT_SHOT_FLAG","NONE"),("POINT_SHOT_NUMBER","NONE")):
            label+=f"OBJECT = COLUMN\n NAME = {name}\n UNIT = '{unit}'\nEND_OBJECT = COLUMN\n"
        src.verify_label(label.encode(),LABEL+".csv",91,29808)
        for bad in (label.replace("KILOMETERS","METERS"),label.replace("92","91"),label.replace("Moon","Earth")):
            with self.assertRaises(ValidationError):
                src.verify_label(bad.encode(),LABEL+".csv",91,29808)

    def test_range_guard_budget_and_version(self):
        link=src.PGDA.format(80)
        with patch.object(src,"request",return_value=Body(link,b"ABC")):
            with self.assertRaisesRegex(ValidationError,"分段"):
                src.fetch(link,self.job,3,byte_range=(0,2))
        self.job.limit=2
        with patch.object(src,"request",return_value=Body(link,b"ABC")):
            with self.assertRaisesRegex(ValidationError,"预算"):
                src.fetch(link,self.job,10)
        self.job.limit=None
        with patch.object(src,"request",return_value=Body(link,b"ABC",206,{"Content-Range":"bytes 0-2/15"})):
            with self.assertRaisesRegex(ValidationError,"版本"):
                src.fetch(link,self.job,3,byte_range=(0,2),expect=dict(bytes=14,etag=None,modified=None))

    def test_missing_reviewed_cache_never_starts_unplanned_download(self):
        version=dict(bytes=128,modified="date",etag="a")
        url=src.PGDA.format(80)
        plan=dict(kind="pgda80",version=version,url=url,key=fingerprint([url,version]),cached=1,download=0)
        key=fingerprint(["gds_point_v1",BOX,TAG])
        tiles=dict(release=TAG,parts=[dict(key=key,box=BOX,count=1,cached=True)])
        with patch.object(src,"fetch",side_effect=AssertionError("整包不应自动重下")), \
                patch.object(src,"gds",side_effect=AssertionError("缓存分片不应自动重下")):
            with self.assertRaisesRegex(ValidationError,"重新估算"):
                src.acquire_pgda(self.root,plan,self.job)
            with self.assertRaisesRegex(ValidationError,"重新估算"):
                src.acquire_ode(self.root,tiles,self.job)

    def test_whole_cloud_resume_only_verified_ranges(self):
        data=bytes(range(128));calls=[]
        version=dict(bytes=128,modified="date",etag="a")
        url=src.PGDA.format(80)
        plan=dict(kind="pgda80",version=version,url=url,key=fingerprint([url,version]))
        def fetch(link,job,n,byte_range,expect):
            a,b=byte_range
            calls.append(a)
            self.assertEqual(expect,version)
            if len(calls)==3:raise InterruptedError("stop")
            return data[a:b+1],version
        with patch.object(src,"PART",32),patch.object(src,"fetch",side_effect=fetch):
            with self.assertRaises(InterruptedError):
                src.acquire_pgda(self.root,plan,self.job)
            path=self.root/plan["key"]/"cloud.part"
            self.assertEqual(path.stat().st_size,64)
            with path.open("r+b") as f:f.write(b"!")
            saved,info=src.acquire_pgda(self.root,plan,self.job)
            self.assertEqual(calls,[0,32,64,0,64,96])
            self.assertEqual(saved.read_bytes(),data)
            self.assertEqual(src.acquire_pgda(self.root,plan,self.job),(saved,info))
            self.assertEqual(src.cache_hash(saved,info),digest(saved))
            self.assertEqual(len(calls),6)

    def test_unreadable_partial_journal_does_not_break_explicit_pgda_retry(self):
        version=dict(bytes=32,modified="date",etag="a")
        url=src.PGDA.format(80)
        key=fingerprint([url,version])
        plan=dict(kind="pgda80",version=version,url=url,key=key,cached=0,download=32)
        folder=self.root/key
        folder.mkdir()
        (folder/"cloud.part").write_bytes(b"x"*32)
        (folder/"cloud.json").write_text(json.dumps(dict(key=key,blocks=None)))
        data=bytes(range(32))
        with patch.object(src,"fetch",return_value=(data,version)) as fetch:
            target,_=src.acquire_pgda(self.root,plan,self.job)
        self.assertEqual(target.read_bytes(),data)
        fetch.assert_called_once()


@unittest.skipUnless(AVAILABLE,"optional spatial dependencies")
class Geography(unittest.TestCase):
    def setUp(self):
        Fake.setUp(self)

    def read(self,source,area=None,options=None,n=1):
        db=self.root/"new.db"
        if db.exists():db.unlink()
        a=area or Area(rectangle(DOMAIN),0)
        stats=points.collect(db,[dict(path=source,count=None)]*n,a,Orbits(self.nrb,self.index),
                             options or dict(kind="ode"),self.job)
        with closing(points.readonly(db)) as fh:
            return stats,[dict(x) for x in fh.execute("select * from spots")]

    def test_margin_seam_holes_and_pole(self):
        a=Area(validate_region(POLY),0)
        _,_,mask,_=a.locate([179.1,180,-179.9,-178.3],[0,0,0,0])
        self.assertEqual(mask.tolist(),[True,False,False,True])
        for pole in ("south","north"):
            r=validate_region(polar(pole,hole=True))
            a=Area(r,0)
            lov,lat=a.project([0,100,605],[0,0,0],inverse=True)
            self.assertEqual(a.locate(lov,lat)[2].tolist(),[False,True,False])
            self.assertTrue(a.polygons())
            parts=boxes(r,0,150)
            self.assertTrue(any(b[0]==0 and b[2]==360 for b,_ in parts))
        parts=boxes(rectangle(dict(west=-.001,east=.001,south=-.001,north=.001)),10,120)
        self.assertEqual(len(parts),2)
        self.assertEqual(parts[0][0][0],0)
        self.assertEqual(parts[-1][0][2],360)
        for box,_ in parts:self.assertLess(box[1],-.004)

    def test_pgda_projection_checked_before_download(self):
        region=rectangle(dict(west=-.1,east=.1,south=-60.01,north=-59.95))
        with patch.object(src,"fetch",side_effect=AssertionError("不适合的投影不应获取整包")), \
                self.assertRaisesRegex(ValidationError,"南极投影"):
            src.plan_pgda(self.root,region,"pgda60",self.job)

    def test_distinct_channels_metres_and_flags(self):
        f=self.root/"spots.csv"
        f.write_text(HEADER+ROW+ROW.replace(",3,10",",2,10")+ROW.replace(",0,3,",",1,3,")+
                     ROW.replace("1737.377643","1737377.643")+ROW.replace("359.999","359.87"))
        stats,rows=self.read(f,n=2)
        self.assertEqual([stats[k] for k in ("points","bad_value","bad_quality","outside","duplicates")],[2,2,2,2,2])
        self.assertEqual({r["channel"] for r in rows},{2,3})
        self.assertEqual(rows[0]["solar"],91.4)
        self.assertAlmostEqual(rows[0]["height"],-22.357)
        self.assertEqual(rows[0]["orbit"],285)
        self.assertAlmostEqual(rows[0]["lon"],-.001)
        f.write_text(HEADER+ROW+ROW.replace("1737.377643","1737.377644"))
        with self.assertRaisesRegex(ValidationError,"同一光斑"):self.read(f)

    def test_xyzi_points_are_not_product_ids(self):
        r=validate_region(polar("south",hole=True))
        f=self.root/"p.xyzi"
        data=[(105.,2.,-33.,91990514.),(104.,2.,-32.,91990514.),(0.,4.,1.,91990514.),(710.,3.,0.,91990514.),
              (110.,2.,-30.,91994000.)]
        f.write_bytes(b"".join(struct.pack("<4d",*v) for v in data))
        stats,rows=self.read(f,Area(r,0),dict(kind="xyzi"),n=2)
        self.assertEqual(stats["points"],3)
        self.assertEqual(stats["duplicates"],3)
        self.assertEqual(stats["unassigned"],1)
        self.assertEqual(sorted(r["orbit"] for r in rows if r["orbit"] is not None),[285,285])
        f.write_bytes(f.read_bytes()[:-1])
        with self.assertRaisesRegex(ValidationError,"32 字节"):self.read(f,Area(r,0),dict(kind="xyzi"))


@unittest.skipUnless(AVAILABLE,"optional spatial dependencies")
class Frozen(unittest.TestCase):
    def setUp(self):
        Fake.setUp(self)
        self.app=WorkbenchService(self.root/"state")
        self.l=self.app.laser
        self.t=self.app.store.create_task(dict(name="LOLA"))
        self.tid=self.t["id"]
        self.t=self.app.store.update_task(self.tid,dict(task=dict(name="LOLA"),revision=1,bounds=DOMAIN))
        self.file=self.root/"测高 光斑.csv"
        self.file.write_text(
            "point_id,longitude,latitude,radius_m,orbit,quality,solar_incidence_deg,slope_deg\n"+
            "".join(f"o{i}_{j},{i*.005},{j*.01},{1737400+i+j},{i},0,{86+i},{3*j}\n"
                    for i in range(1,13) for j in range(1,9))+
            "unassigned,0,0,1737200,,0,89,0\nmissing,0,0,1737400,6,,89,2\n")
        self.config=dict(path=str(self.file),kind="csv",frame="MOON_ME_DE421",revision=2)

    def run_op(self,op,body):
        x=self.l.submit(self.tid,op,body)
        end=time.monotonic()+10
        while x["running"] and time.monotonic()<end:
            time.sleep(.01)
            x=self.l.status(self.tid)
        self.assertIn("result",x,x.get("error"))
        return x["result"]

    def test_failed_start_preserves_last_result_and_allows_retry(self):
        self.run_op("estimate",self.config)
        before=self.l.status(self.tid)
        with patch("threading.Thread.start",side_effect=RuntimeError("no threads")):
            with self.assertRaisesRegex(ValidationError,"启动"):
                self.l.submit(self.tid,"estimate",self.config)
        self.assertEqual(self.l.status(self.tid),before)
        self.run_op("estimate",self.config)
        self.assertNotEqual(self.l.status(self.tid)["id"],before["id"])

    def test_local_suffixes_do_not_allow_trailing_spaces(self):
        fields = dict(self.config,nrb=str(self.root/"轨道.nrb"),index=str(self.root/"产品.tab"))
        for key in ("nrb","index"):
            Path(fields[key]).write_bytes(b"sample")
        for key in ("path","nrb","index"):
            wrong = fields[key] + " "
            Path(wrong).write_bytes(b"other")
            with self.subTest(key=key), self.assertRaisesRegex(ValidationError,"空白"):
                laser.settings({**fields,key:wrong})

    def test_empty_local_sources_rejected_without_publishing(self):
        root=self.l._root(self.tid,True)
        cloud=self.root/"short.xyzi"
        for size in (0,6,33):
            cloud.write_bytes(b"x"*size)
            with self.subTest(size=size),self.assertRaises(ValidationError):
                laser.estimate(self.t,dict(self.config,path=str(cloud),kind="xyzi"),root,self.job)
        cloud.write_bytes(b"x"*32)
        with self.assertRaisesRegex(ValidationError,"南极投影"):
            laser.estimate(self.t,dict(self.config,path=str(cloud),kind="xyzi"),root,self.job)
        self.file.write_text("point_id,longitude,latitude,height_m,quality\n\n")
        with self.assertRaisesRegex(ValidationError,"没有光斑记录"):
            laser.estimate(self.t,self.config,root,self.job)
        self.file.write_text("point_id,longitude,latitude,height_m,longitude\na,0,0,1,0\n")
        with self.assertRaisesRegex(ValidationError,"唯一列名"):
            laser.estimate(self.t,self.config,root,self.job)
        self.assertFalse(self.l.history(self.tid)["collections"])
        self.file.write_text("point_id,longitude,latitude,height_m,quality\na,0,0,1,1\n")
        plan=laser.estimate(self.t,self.config,root,self.job)
        item=laser.acquire(self.t,dict(reviewed=plan["reviewed"]),root,self.job)
        self.assertEqual(item["stats"]["bad_quality"],1)

    def test_estimate_history_does_not_restore_foreign_or_inconsistent_source(self):
        from planetary_workbench.auditstate import atomic_json
        self.run_op("estimate",self.config)
        file=self.l._root(self.tid)/"estimate.json"
        other=self.app.store.create_task(dict(name="副本"))["id"]
        self.app.store.update_task(other,dict(task=dict(name="副本"),revision=1,bounds=DOMAIN))
        (self.l._root(other,True)/"estimate.json").write_bytes(file.read_bytes())
        self.assertIsNone(self.l.history(other)["estimate"])
        record=json.loads(file.read_text())
        record["public"]["options"]["path"]=str(self.root/"other.csv")
        atomic_json(file,record)
        self.assertIsNone(self.l.history(self.tid)["estimate"])
        self.assertTrue(self.l.history(self.tid)["issues"])

    def test_reuse_skips_unreadable_neighbors_and_incomplete_freeze(self):
        from planetary_workbench.auditstate import atomic_json
        plan=self.run_op("estimate",self.config)
        item=self.run_op("acquire",dict(reviewed=plan["reviewed"]))
        body=dict(collection=item["id"],options=dict(seed=37))
        split=self.run_op("partition",body)
        self.assertEqual(self.l.status(self.tid)["collection"],item["id"])
        frozen=self.run_op("freeze",dict(body,reviewed=split["reviewed"]))
        source=self.l._root(self.tid)/"datasets"
        other=self.app.store.create_task(dict(name="无效邻接记录"))["id"]
        (self.l._root(other,True)/"datasets").symlink_to(source)
        request=dict(revision=2,buffer_m=0)
        found=self.run_op("find-local",request)
        self.assertEqual([row["collection"] for row in found["items"]],[item["id"]])
        self.assertEqual(found["skipped"],1)
        frozen.pop("created")
        atomic_json(source/item["id"]/"frozen.json",frozen)
        found=self.run_op("find-local",request)
        self.assertFalse(found["items"])
        self.assertEqual(found["skipped"],2)
        self.assertTrue(self.l.history(self.tid)["issues"])

    def test_subset_preserves_orbits_source_and_earlier_final_use(self):
        from planetary_workbench import laser_reuse,height_check
        from planetary_workbench.auditstate import atomic_json
        plan=self.run_op("estimate",self.config)
        item=self.run_op("acquire",dict(reviewed=plan["reviewed"]))
        body=dict(collection=item["id"],options=dict(seed=37,manual={"1":"omit","2":"check"}))
        part=self.run_op("partition",body)
        part=self.run_op("freeze",dict(body,reviewed=part["reviewed"]))
        source=self.l._root(self.tid)
        folder=source/"datasets"/item["id"]
        atomic_json(folder/"final-inspection.json",{"assessment":"a"*64,"run":"old"})
        self.tid=self.app.store.create_task(dict(name="小区"))["id"]
        task=self.app.store.update_task(self.tid,dict(task=dict(name="小区"),revision=1,
                  bounds=dict(west=-.02,east=.055,south=-.01,north=.06)))
        request=dict(buffer_m=20,revision=2)
        found=self.run_op("find-local",request)
        self.assertEqual(len(found["items"]),1)
        pick=found["items"][0]
        self.assertFalse(pick["existing"])
        self.assertTrue(pick["checked"])
        args=dict(request,**{k:pick[k] for k in ("origin","collection","reviewed")})
        with patch.object(src,"request",side_effect=AssertionError("复用已有点集不应联网")):
            saved=self.run_op("reuse",args)
            self.assertEqual(self.run_op("reuse",args),saved)
        self.assertEqual(saved["source_hash"],item["source_hash"])
        self.assertTrue(0<saved["stats"]["core"]<item["stats"]["core"])
        self.assertEqual(saved["query"]["download"],0)
        new=self.l._root(self.tid)
        key=saved["id"]
        split=self.l.view(self.tid,dict(collection=key))["frozen"]
        before={k:r for k,r,*_ in part["groups"]}
        self.assertEqual(split["inherited"],part["reviewed"])
        self.assertTrue(all(before[k]==r for k,r,*_ in split["groups"]))
        pointdir=new/"datasets"/key
        hist=height_check.previous_check(self.root/"state",pointdir,item["source_hash"])
        self.assertEqual(hist["assessment"],"a"*64)
        with self.assertRaisesRegex(ValidationError,"复用提示"):
            height_check._expose(self.root/"state",pointdir,item["source_hash"],
                                 dict(assessment="b"*64,repeated=False),"new")
        height_check._expose(self.root/"state",pointdir,item["source_hash"],
                             dict(assessment="b"*64,repeated=True),"new")
        self.assertEqual(height_check._history(pointdir),hist)
        # Even if the frozen file is lost, never allow reallocating final shots.
        (pointdir/"frozen.json").rename(pointdir/"missing")
        with self.assertRaises(ConflictError):
            laser._partition(new,task,dict(collection=key,options={}),self.job,False)
        self.assertTrue(self.l.history(self.tid)["issues"])
        self.assertFalse(self.run_op("find-local",dict(request,buffer_m=8000))["items"])
        with self.assertRaisesRegex(ValidationError,"完整研究区"):
            laser_reuse.apply(self.l,task,new,dict(args,buffer_m=8000),self.job)
        with self.assertRaises(ConflictError):
            laser_reuse.apply(self.l,task,new,dict(args,revision=1),self.job)
        with self.assertRaises(ValidationError):
            laser_reuse.apply(self.l,task,new,dict(args,reviewed="a"*64),self.job)

    def test_reuse_hole_and_wrong_pole_not_hidden_by_bounds(self):
        from planetary_workbench import laser_reuse
        from planetary_workbench.polar_rectangle import rectangle as polar_box
        region=validate_region(POLY)
        meta=dict(region=region,area=Area(region,0).describe())
        self.assertFalse(laser_reuse.contains(meta,Area(validate_region(dict(POLY,holes=[])),0)))
        self.assertTrue(laser_reuse.contains(meta,Area(validate_region(dict(kind="rectangle",
            bounds=dict(west=179.7,east=-179.6,south=.6,north=.9))),0)))
        meta=dict(region=polar_box("south",[-1000,-1000,1000,1000]))
        meta["area"]=Area(meta["region"],0).describe()
        self.assertTrue(laser_reuse.contains(meta,Area(polar_box("south",[-500,-500,500,500]),200)))
        self.assertFalse(laser_reuse.contains(meta,Area(polar_box("north",[-500,-500,500,500]),200)))

    def test_no_leakage_across_freeze_reopen_or_reimport(self):
        with patch.object(src,"request",side_effect=AssertionError("禁止本机导入联网")):
            plan=self.run_op("estimate",self.config)
            item=self.run_op("acquire",dict(reviewed=plan["reviewed"]))
        self.assertEqual((item["stats"]["core"],item["stats"]["unassigned"],item["stats"]["unknown_quality"]),(97,1,1))
        body=dict(collection=item["id"],options=dict(seed=37,manual={"1":"omit","2":"check"}))
        part=self.run_op("partition",body)
        self.assertEqual(self.run_op("partition",body),part)
        self.assertEqual(dict((k,r) for k,r,*_ in part["groups"])[1],"omit")
        self.assertEqual(dict((k,r) for k,r,*_ in part["groups"])[2],"check")
        changed=dict(body,options=dict(seed=56),reviewed=part["reviewed"])
        with self.assertRaises(ConflictError):
            laser._partition(self.l._root(self.tid),self.t,changed,self.job,True)
        binding=dict(collection=item["id"],reviewed=part["reviewed"])
        result=self.run_op("freeze",dict(body,reviewed=part["reviewed"]))
        self.assertEqual(self.l.view(self.tid,dict(collection=item["id"]))["frozen"],result)
        with self.assertRaises(ConflictError):
            laser._partition(self.l._root(self.tid),self.t,body,self.job,False)
        plan=self.run_op("estimate",dict(self.config,max_bytes=4096))
        again=self.run_op("acquire",dict(reviewed=plan["reviewed"]))
        self.assertEqual(again["id"],item["id"])
        other=WorkbenchService(self.root/"state").laser
        out,meta,reviewed=other.read(self.tid,binding,self.job.check)
        used,observed=set(),set()
        with closing(points.readonly(out/"spots.db")) as db:
            for role in laser_split.ROLES:
                rows=list(laser_split.selected(db,reviewed,role))
                ids={r["id"] for r in rows}
                orbits={r["orbit"] for r in rows}
                self.assertNotIn(None,orbits);self.assertNotIn(1,orbits)
                self.assertTrue(orbits and ids)
                self.assertFalse(orbits & used or ids & observed)
                used.update(orbits);observed.update(ids)
            self.assertEqual(len(observed),88)
            self.assertNotIn("unassigned",observed)
            self.assertEqual(len(laser_split.sample(db,meta["stats"],orbit=2,limit=2)["points"]),2)
        self.app.store.update_task(self.tid,dict(revision=2,task=dict(name="changed"),bounds=dict(DOMAIN,north=.15)))
        self.assertTrue(other.history(self.tid)["collections"][0]["previous"])
        self.assertIsNone(other.history(self.tid)["estimate"])
        (out/"spots.db").write_bytes(b"damaged")
        with self.assertRaisesRegex(ValidationError,"校验失败"):other.read(self.tid,binding,self.job.check)

    def test_budget_whole_guard_cancel_and_changed_local_file(self):
        plan=self.run_op("estimate",self.config)
        root=self.l._root(self.tid)
        self.file.write_bytes(b"damaged")
        with self.assertRaisesRegex(ValidationError,"冻结输入"):
            laser._snapshot(self.t,root,dict(reviewed=plan["reviewed"]))
        self.job.stop.set()
        with self.assertRaises(InterruptedError):self.job.check()
        conf=dict(revision=2,kind="pgda80",online_orbits=False)
        with patch.object(src,"plan_pgda",return_value=dict(kind="pgda80",estimated=1,download=2,cached=0,total=1)):
            p=self.run_op("estimate",dict(conf,max_bytes=1))
            with self.assertRaisesRegex(ValidationError,"预算"):
                laser._snapshot(self.t,root,dict(reviewed=p["reviewed"]))
            p=self.run_op("estimate",conf)
            with self.assertRaisesRegex(ValidationError,"整包"):
                laser._snapshot(self.t,root,dict(reviewed=p["reviewed"]))

    def test_only_disposable_spot_table_is_cleanable(self):
        plan=self.run_op("estimate",self.config)
        item=self.run_op("acquire",dict(reviewed=plan["reviewed"]))
        root=self.l._root(self.tid)
        folder,_=laser.dataset(root,item["id"])
        key=fingerprint(["gds_point_v1",BOX,TAG])
        cache=root/"cache"/key
        cache.mkdir()
        file=cache/"spots.csv"
        file.write_text(HEADER+ROW)
        src._publish(cache,key,{"spots.csv":digest(file)},query=src.GDS+"?query=lolardr&results=p",
                     box=BOX,release=TAG,urls=dict(csv=LINK+".csv"))
        self.assertTrue(self.app.inventory.refresh()["complete"])
        names=[file,folder/"spots.db",self.file]
        params=dict(ids=[hashlib.sha256(str(p).encode()).hexdigest() for p in names])
        with locked(root/"laser.lock"):
            self.assertEqual(self.app.cleanup.preview(params)["eligible_count"],0)
        report=self.app.cleanup.preview(params)
        self.assertEqual(report["eligible_count"],1,report)
        self.assertEqual(self.app.cleanup.execute(dict(token=report["token"],confirm=True))["removed_count"],1)
        self.assertFalse(file.exists())
        self.assertTrue(self.file.exists())
        self.assertEqual(self.l.view(self.tid,dict(collection=item["id"]))["total"],97)

    def test_declared_coverage_unknown_and_no_fake_orbit(self):
        with self.assertRaises(ValidationError):laser_split._allocate({},laser_split.parameters({}))
        v={5:{"total":10}}
        with self.assertRaises(ValidationError):laser_split._allocate(v,laser_split.parameters({}))
        self.assertEqual(laser_split._allocate(v,laser_split.parameters(dict(tune=0,check=0))),{5:"control"})

