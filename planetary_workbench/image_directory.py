"""共享 SER 元数据目录。用三维单位球包围盒预筛，最终相交判断仍用球面足迹。"""
from contextlib import closing
from datetime import date, timedelta
import hashlib
import json
import math
import sqlite3
import zlib

from .observation_time import in_date_range
from . import search_batches, search_window
from .domain import ValidationError
from .store import now

SOURCES = ("shadowcam", "lroc_nac")
FIRST, LAST = date.min.isoformat(), date.max.isoformat()
WORLD = (-1., 1.) * 3
SCHEMA = """
CREATE TABLE IF NOT EXISTS products(
 rid INTEGER PRIMARY KEY, product TEXT NOT NULL UNIQUE, day TEXT, resolution REAL, kind TEXT, data BLOB);
CREATE INDEX IF NOT EXISTS observed ON products(day);
CREATE VIRTUAL TABLE IF NOT EXISTS boxes USING rtree(rid,x0,x1,y0,y1,z0,z1);
CREATE TRIGGER IF NOT EXISTS drop_box AFTER DELETE ON products BEGIN
 DELETE FROM boxes WHERE rid=OLD.rid;
END;
CREATE TABLE IF NOT EXISTS coverage(lo TEXT, hi TEXT, stamp TEXT, digest TEXT, batches TEXT);
CREATE TABLE IF NOT EXISTS stats(n INTEGER, updated TEXT);
CREATE TABLE IF NOT EXISTS proofs(signature BLOB PRIMARY KEY, result BLOB) WITHOUT ROWID;
"""


def _envelope(raw):
    # 凸短弧四边形内部的方向可写成顶点凸组合的归一化。投影到中心轴
    # 的最小点积给出模长下界，包含弧段极值，不在经度接缝处截断。
    try:
        parts = search_window._parts(raw)
        if len(parts) != 1 or len(parts[0]) != 1 or len(parts[0][0]) != 5:
            return WORLD
        points = [search_window._point(*p) for p in parts[0][0][:-1]]
        turns = [search_window._dot(search_window._cross(points[i-2],points[i-1]),points[i])
                 for i in range(4)]
        if not (min(turns)>1e-12 or max(turns)<-1e-12):
            return WORLD
        axis = tuple(map(sum,zip(*points)))
        size = math.hypot(*axis)
        low = min(search_window._dot(axis,p) for p in points)/size
        if low < .5:
            return WORLD
        return tuple(v for xs in zip(*points)
                     for v in (min(min(xs),min(xs)/low)-1e-7, max(max(xs),max(xs)/low)+1e-7))
    except (ValueError, TypeError, ImportError, RuntimeError, ArithmeticError, IndexError):
        return WORLD
    except Exception as exc:
        from shapely.errors import GEOSException
        if not isinstance(exc,GEOSException):
            raise
        return WORLD


def _box(bounds):
    # 经纬矩形投到单位球，三轴极值一定在边缘、赤道或整 90 度经线上。
    west = bounds["west"]
    east = west + search_window._width(bounds)
    lat = [bounds["south"],bounds["north"]]
    if lat[0] < 0 < lat[1]:
        lat.append(0)
    lon = [west,east] + [k for k in range(-180,541,90) if west<=k<=east]
    xyz = [search_window._point(x,y) for x in lon for y in lat]
    return tuple(v for xs in zip(*xyz) for v in (max(xs)+1e-7,min(xs)-1e-7))


def _shift(day,delta):
    return (date.fromisoformat(day)+timedelta(days=delta)).isoformat()


def _gaps(ranges, lo, hi):
    for start,end in ranges:
        if start>hi:
            break
        if end<lo:
            continue
        if start>lo:
            yield lo,_shift(start,-1)
        if end>=hi:
            return
        lo = _shift(end,1)
    yield lo,hi


def _span(c):
    return c["start_date"] or FIRST,c["end_date"] or LAST


def _url(source,lo,hi,*,legacy=False):
    from .online_search import _first_url
    c = dict(source=source,start_date="" if lo==FIRST else lo,end_date="" if hi==LAST else hi,
             bounds=None,text="",max_resolution=None,product_type="",_legacy_mixed=legacy)
    return c,_first_url(c,False,True)


class Directory:
    def __init__(self, store, source):
        if source not in SOURCES:
            raise ValidationError("请选择 ShadowCam 或 LROC NAC 目录")
        self.source = source
        self.path = store.data_dir / ("ser-"+source+".sqlite3")
        self.part = self.path.with_suffix(".part")

    def info(self):
        result = dict(source=self.source, count=0, ranges=[], updated=None, latest=None, pending=None)
        if self.path.exists():
            with closing(sqlite3.connect(self.path,timeout=10)) as db:
                if db.execute("SELECT 1 FROM sqlite_master WHERE name='stats'").fetchone():
                    if stats := db.execute("SELECT n,updated FROM stats").fetchone():
                        result.update(count=stats[0],updated=stats[1],
                                      latest=db.execute("SELECT max(day) FROM products").fetchone()[0])
                        for a,b in db.execute("SELECT lo,hi FROM coverage ORDER BY lo"):
                            ranges = result["ranges"]
                            if ranges and ranges[-1][1]!=LAST and _shift(ranges[-1][1],1)==a:
                                ranges[-1][1]=b
                            else:
                                ranges.append([a,b])
        if self.part.exists():
            try:
                with closing(sqlite3.connect(self.part.as_uri()+"?mode=ro",uri=True,timeout=10)) as db:
                    if db.execute("SELECT 1 FROM sqlite_master WHERE name='sync'").fetchone():
                        if row := db.execute("SELECT lo,hi,n FROM sync").fetchone():
                            result["pending"]=dict(start=row[0],end=row[1],count=row[2])
            except sqlite3.OperationalError:
                if self.part.exists():
                    raise
        result["bytes"]=0
        for path in (self.path,self.part):
            try:
                result["bytes"]+=path.stat().st_size
            except FileNotFoundError:
                pass
        return result

    def missing(self,c):
        return list(_gaps(self.info()["ranges"],*_span(c)))

    def update(self, action, report):
        state = self.info()
        paused = state["pending"]
        if action=="resume" and paused:
            self.sync(paused["start"],paused["end"],report)
        elif action=="rebuild":
            self.sync(FIRST,LAST,report,reset=True)
        elif action=="fill":
            for a,b in _gaps(state["ranges"],FIRST,LAST):
                self.sync(a,b,report)
        elif action=="update":
            # 产品迟发，最近一个月重叠同步。另轮查最久未核对的历史段，每次最多 31 天。
            last = state["latest"]
            lo = _shift(last,-30) if last and last>"0001-02-01" else FIRST
            self.sync(lo,LAST,report)
            with closing(sqlite3.connect(self.path)) as db:
                oldest=db.execute("""SELECT lo,hi FROM coverage WHERE hi<? AND stamp<?
                    ORDER BY stamp,lo LIMIT 1""",(lo,_shift(now()[:10],-7))).fetchone()
                first_day=db.execute("SELECT min(day) FROM products").fetchone()[0]
            if oldest and first_day:
                a,b=oldest
                # 开放起点也要核对，不能因第一景之前没有历史记录而跳过。
                start=first_day if a==FIRST else a
                self.sync(a,min(b,_shift(start,30) if start<"9999-12-01" else LAST),report)
        else:
            raise ValidationError("当前没有可继续的同步，或目录操作无效")

    def sync(self,lo,hi,report,reset=False):
        from .online_search import fetch,_unpack
        criteria,url = _url(self.source,lo,hi)
        report(stage="fetch",source=self.source,received=0,requests=1,total=None,time_batches=False)
        with closing(sqlite3.connect(self.part)) as work:
            work.execute("CREATE TABLE IF NOT EXISTS sync(url TEXT,lo TEXT,hi TEXT,n INTEGER,state TEXT,ready TEXT)")
            saved = work.execute("SELECT url,state,ready,n FROM sync").fetchone()
            if not reset and saved and saved[0]!=url and self.source=="lroc_nac" and (saved[1] or saved[2]):
                # 升级前的目录断点按两种产品合计核对总数，只能按原条件续完这段。
                previous,old_url=_url(self.source,lo,hi,legacy=True)
                if saved[0]==old_url:
                    criteria,url=previous,old_url
            # 只记录了超时或空批时，没有待保留的产品，用户仍可改查较短日期。
            if reset or (saved and saved[0]!=url and not (saved[3] or saved[2])):
                work.execute("DROP TABLE IF EXISTS raw")
                work.execute("DELETE FROM sync")
                saved=None
            if saved and saved[0]!=url:
                raise ValidationError("此数据源有未完成的时间段，请先在数据管理 → 影像目录中继续同步或重建。")
            if not saved:
                work.execute("INSERT INTO sync VALUES(?,?,?,0,NULL,NULL)",(url,lo,hi))
                work.commit()
            if saved and saved[2]:
                summary=json.loads(saved[2])
            else:
                summary=search_batches.collect(work,criteria,None,url,fetch,_unpack,report,checkpoint=True)
                if summary["truncated"]:
                    work.rollback()
                    raise ValidationError("目录未同步完整，已保留断点。"+summary["batch_issue"])
                work.execute("UPDATE sync SET ready=?,n=?",(json.dumps(summary),summary["received"]))
                work.commit()
            self._publish(work,lo,hi,summary,report)
        self.part.unlink(missing_ok=True)
        return summary["batch_count"]

    def _publish(self,work,lo,hi,summary,report):
        from .online_search import numeric
        report(stage="index",processed=0,total=summary["received"])
        with closing(sqlite3.connect(self.path,timeout=15)) as db,db:
            db.executescript(SCHEMA)
            db.execute("BEGIN IMMEDIATE")
            if (lo,hi)==(FIRST,LAST):
                db.execute("DELETE FROM products")
                db.execute("DELETE FROM proofs")
            else:
                db.execute("DELETE FROM products WHERE day BETWEEN ? AND ?",(lo,hi))
            for i,(blob,) in enumerate(work.execute("SELECT data FROM raw ORDER BY rowid")):
                if i%500==0:
                    report(stage="index",processed=i,total=summary["received"])
                raw=json.loads(zlib.decompress(blob))
                moment=search_batches._instant(raw.get("start_time"))
                day=moment.date().isoformat() if moment else None
                if (lo,hi)!=(FIRST,LAST) and (not day or not lo<=day<=hi):
                    # 旧版曾将超出日期的响应标为 ready。只废弃本次临时批次，
                    # 保留正式目录和同步范围，让「继续同步」可以重查。
                    with work:
                        work.execute("DELETE FROM raw")
                        work.execute("UPDATE sync SET n=0,state=NULL,ready=NULL")
                    raise ValidationError("来源时间与请求区间不符，保留原目录。请继续同步以重新核对该时间段。")
                key=raw["identifier"]
                if self.source=="lroc_nac" and (raw.get("edr_cdr_indicator")=="CDR" or key.endswith(("LC","RC"))):
                    continue
                db.execute("DELETE FROM products WHERE product=?",(key,))
                rid=db.execute("INSERT INTO products(product,day,resolution,kind,data) VALUES(?,?,?,?,?)",
                               (key,day,numeric(raw,"resolution"),raw.get("edr_cdr_indicator"),blob)).lastrowid
                db.execute("INSERT INTO boxes VALUES(?,?,?,?,?,?,?)",(rid,*_envelope(raw)))
            updated=now()
            overlaps=db.execute("SELECT rowid,* FROM coverage WHERE hi>=? AND lo<=?",(lo,hi)).fetchall()
            for rowid,a,b,*metadata in overlaps:
                db.execute("DELETE FROM coverage WHERE rowid=?",(rowid,))
                if a<lo:
                    db.execute("INSERT INTO coverage VALUES(?,?,?,?,?)",(a,_shift(lo,-1),*metadata))
                if b>hi:
                    db.execute("INSERT INTO coverage VALUES(?,?,?,?,?)",(_shift(hi,1),b,*metadata))
            db.execute("INSERT INTO coverage VALUES(?,?,?,?,?)",
                       (lo,hi,updated,summary["response_sha256"],json.dumps(summary["query_batches"])))
            db.execute("DELETE FROM stats")
            db.execute("INSERT INTO stats SELECT count(*),? FROM products",(updated,))
            report(stage="index",processed=summary["received"],total=summary["received"])

    def candidates(self,c,staging,report):
        from .online_search import DATASETS,nac_edr_text,scene_key
        lo,hi=_span(c)
        prefix=DATASETS[self.source][0]+":"
        window=search_window.Window(c["bounds"]) if c["bounds"] else None
        sql="SELECT p.data FROM products p WHERE 1"
        args=[]
        if window:
            sql="""SELECT p.data FROM boxes b CROSS JOIN products p ON p.rid=b.rid
                   WHERE b.x0<=? AND b.x1>=? AND b.y0<=? AND b.y1>=? AND b.z0<=? AND b.z1>=?"""
            args.extend(_box(c["bounds"]))
        dated=bool(c["start_date"] or c["end_date"])
        if dated:
            sql+=" AND p.day BETWEEN ? AND ?"
            args.extend((lo,hi))
        if c["max_resolution"] is not None:
            sql+=" AND p.resolution BETWEEN 0 AND ?"
            args.append(c["max_resolution"])
        text=c["text"]
        if self.source=="lroc_nac":
            # 旧目录仍可原地查询，先在 SQL 层排除定标副本，再解压和计算足迹。
            sql+=" AND (p.kind='EDR' OR (p.kind IS NULL AND substr(p.product,-2) IN ('LE','RE')))"
            text=nac_edr_text(text)
        if text:
            sql+=" AND instr(lower(p.product),lower(?))>0"
            args.append(text)
        kept=checked=0
        report(stage="lookup",source=self.source,processed=0,candidates=0)
        with closing(sqlite3.connect(self.path)) as db:
            n,updated=db.execute("SELECT n,updated FROM stats").fetchone()
            batches=[]
            for (raw,) in db.execute("SELECT batches FROM coverage WHERE hi>=? AND lo<=? ORDER BY lo",(lo,hi)):
                batches.extend(json.loads(raw))
            for (blob,) in db.execute(sql,args):
                checked+=1
                if checked%500==0:
                    report(stage="lookup",processed=checked,candidates=kept)
                data=zlib.decompress(blob)
                raw=json.loads(data)
                # 旧目录的 day 可能来自宽松解析，限期查询时重新核对原始时刻。
                if dated and not in_date_range(raw.get("start_time"),lo,hi):
                    continue
                if window and window.intersects(raw) is False:
                    continue
                key=prefix+raw["identifier"]
                staging.execute("INSERT INTO raw VALUES(?,?,?)",(key,scene_key(key),data))
                kept+=1
        return dict(source=self.source,count=n,updated=updated,checked=checked,kept=kept),batches


def sources(c):
    return SOURCES if c["source"]=="combined" else (c["source"],)


def plan(store,c):
    """旧 API 未指定目录策略时保持原有联网语义。"""
    mode=c.get("directory_mode","online")
    if mode=="online" or (mode=="auto" and c["text"]):
        return None
    if c["product_type"]=="CDR":
        if mode=="offline":
            raise ValidationError("本地 NAC 目录按 EDR 索引。请按景号检索，下载时选择 CDR。")
        return None
    directories=[Directory(store,s) for s in sources(c)]
    missing=[d.missing(c) for d in directories]
    if any(missing):
        if mode=="offline":
            raise ValidationError("本地目录未覆盖所选数据源和日期，请缩小日期范围，或在数据管理 → 影像目录中补齐。")
        # 不将受限样本标记为完整时间段，也不因小范围低纬查询而同步整个任务期。
        if not search_window.needs_local(c["bounds"]) or c["max_resolution"]:
            return None
    return list(zip(directories,missing))


def build(searches,staging,document,plans,report):
    from contextlib import ExitStack
    from . import search_index, footprint_audit
    c=document["criteria"]
    records,batches=[],[]
    staging.execute("CREATE TABLE raw(id TEXT PRIMARY KEY, scene TEXT, data BLOB)")
    staging.execute("CREATE INDEX raw_scene ON raw(scene)")
    for directory,missing in plans:
        requests=sum(directory.sync(a,b,report) for a,b in missing)
        record,original=directory.candidates(c,staging,report)
        record["requests"]=requests
        records.append(record)
        batches.extend(original)
    staging.commit()
    n=sum(r["count"] for r in records)
    kept=sum(r["kept"] for r in records)
    digest=hashlib.sha256(json.dumps(batches,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    document.update(directory=records,spatial_strategy="local_time_v1",catalog_total=n,catalog_received=n,
                    truncated=False,received=kept,total_reported=kept,deduplicated=0,
                    query_batches=batches,batch_count=sum(r["requests"] for r in records),
                    response_sha256=digest,query_url=batches[0]["url"])
    if len(records)>1:
        document["source_counts"]={r["source"]:r["kept"] for r in records}
    with ExitStack() as stack:
        dbs={d.source:stack.enter_context(closing(sqlite3.connect(d.path))) for d,_ in plans}
        audit=footprint_audit.DirectoryAudit(searches,document,report,dbs)
        def groups():
            from .online_search import DATASETS
            source_map={DATASETS[s][0]:s for s in dbs}
            for scene, in staging.execute("SELECT scene FROM raw GROUP BY scene ORDER BY min(rowid)"):
                rows=staging.execute("SELECT id,data FROM raw WHERE scene=? ORDER BY rowid",(scene,)).fetchall()
                yield source_map[rows[0][0].split(':',1)[0]], [json.loads(data) for _,data in rows]
        search_index.build(staging,document,groups(),report,audit=audit,stored=True)
