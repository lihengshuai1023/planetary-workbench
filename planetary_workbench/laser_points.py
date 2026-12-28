"""Per-spot quality, units, clipping and deduplication for LOLA RDR data."""
from collections import Counter
from contextlib import closing
import csv
from dataclasses import dataclass
import hashlib
import math
import re
import sqlite3

from .domain import ValidationError
from .laser_geometry import RADIUS
from .laser_orbits import instant

MAX_ROWS=12_000_000
FIELDS=("id","orbit","product","version","utc","channel","quality","frame","lon","lat","height",
        "x","y","cell","core","solar","slope","sigma_h","sigma_xy","source","source_row","group_basis","native_id")
SCHEMA="""CREATE TABLE spots(
 id TEXT PRIMARY KEY,orbit INT,product TEXT,version TEXT,utc TEXT,channel INT,quality INT,frame INT,
 lon REAL NOT NULL,lat REAL NOT NULL,height REAL NOT NULL,x REAL NOT NULL,y REAL NOT NULL,
 cell INT NOT NULL,core INT NOT NULL,solar REAL,slope REAL,sigma_h REAL,sigma_xy REAL,
 source INT NOT NULL,source_row INT NOT NULL,group_basis TEXT NOT NULL,native_id TEXT) WITHOUT ROWID"""
INSERT="INSERT OR IGNORE INTO spots VALUES ("+",".join(["?"]*len(FIELDS))+")"
REQUIRED_ODE={"coordinated_universal_time","pt_longitude","pt_latitude","pt_radius","s","flg","frm"}
CUSTOM={"point_id","longitude","latitude","height_m","radius_m","orbit","utc","channel","quality",
        "product_id","version","solar_incidence_deg","slope_deg","sigma_h_m","sigma_xy_m"}


@dataclass
class Point:
    id:str
    lon:float
    lat:float
    height:float
    row:int
    orbit:int|None=None
    product:str|None=None
    version:str|None=None
    utc:str|None=None
    channel:int|None=None
    quality:int|None=None
    frame:int|None=None
    solar:float|None=None
    slope:float|None=None
    sigma_h:float|None=None
    sigma_xy:float|None=None
    group_basis:str="unknown"
    native_id:str|None=None


def _number(text,lo,hi,integer=False):
    if text is None or not text.strip():
        return None
    n=(int if integer else float)(text)
    if not lo<=n<=hi:
        raise ValueError(f"取值应为 {lo} 至 {hi}")
    return n


def _code(text):
    if not text:
        return None
    if len(text)>128 or not text.isprintable():
        raise ValueError("编号为空或含特殊字符")
    return text


def _frame_key(text,channel):
    if not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:[.]\d{1,10})?Z?",text):
        raise ValueError("观测时刻须为 ISO UTC")
    instant(text)
    seconds,_,tail=text.rstrip("Z").partition(".")
    return f"LOLA:{seconds}.{tail.rstrip('0') or '0'}:{channel}"


def _ode(row,number,orbits):
    time=row["coordinated_universal_time"]
    channel=_number(row["s"],1,5,True)
    if channel is None:
        raise ValueError("缺少光斑通道")
    sid=_frame_key(time,channel)
    orbit,product,version=orbits.at(time)
    solar=float(row["sol_inc"]) if row.get("sol_inc") else None
    if solar is not None and not 0<=solar<=180:
        solar=None
    return Point(sid,float(row["pt_longitude"]),float(row["pt_latitude"]),
                 round(1000*float(row["pt_radius"])-RADIUS,6),number,orbit,product,version,time,channel,
                 _number(row["flg"],-32768,65535,True),_number(row["frm"],0,999,True),solar,
                 group_basis="ascending_utc" if orbit else "unknown")


def _custom(row,number,orbits):
    time=row.get("utc")
    channel=_number(row.get("channel"),1,5,True)
    orbit=_number(row.get("orbit"),1,10**7,True)
    product=_code(row.get("product_id"))
    version=_code(row.get("version"))
    native_id=sid=_code(row.get("point_id"))
    if not sid and not (time and channel):
        raise ValueError("须有稳定的 point_id 或同时提供 UTC 和 channel")
    basis="declared" if orbit else "unknown"
    if time:
        key=_frame_key(time,channel)
        assigned,source,tag=orbits.at(time)
        if assigned and orbit and assigned!=orbit:
            raise ValueError("所填轨号与该时刻的升交点轨号不符")
        if source and product and product.startswith("LOLARDR_") and product!=source:
            raise ValueError("产品编号与 RDR 索引时段不符")
        if assigned:
            orbit=assigned
            basis="ascending_utc"
        if channel:
            sid=key
        if not product:
            product,version=source,tag
    height=float(row["height_m"]) if "height_m" in row else float(row["radius_m"])-RADIUS
    return Point(sid,float(row["longitude"]),float(row["latitude"]),height,number,
                 orbit,product,version,time or None,channel,_number(row.get("quality"),-32768,65535,True),
                 solar=_number(row.get("solar_incidence_deg"),0,180),slope=_number(row.get("slope_deg"),0,90),
                 sigma_h=_number(row.get("sigma_h_m"),.0001,1e4),sigma_xy=_number(row.get("sigma_xy_m"),0,1e5),
                 group_basis=basis,native_id=native_id)


def _columns(rows,opts,official=False):
    fields=[s.lower().strip() for s in next(rows,[])]
    names=set(fields)
    is_ode=REQUIRED_ODE<=names
    if len(names)!=len(fields) or not fields or "" in fields:
        raise ValidationError("请提供带唯一列名的 UTF-8 光斑 CSV")
    if not is_ode:
        if official or opts["kind"]!="csv":
            raise ValidationError("未识别 ODE 逐点表，请选 Point per Row CSV")
        if (not {"longitude","latitude"}<=names or len({"height_m","radius_m"}&names)!=1
                or not names<=CUSTOM):
            raise ValidationError("请使用一套明确的米制列名，至少含 longitude、latitude 和 height_m 或 radius_m"
                                  +("。未知列 "+"、".join(sorted(names-CUSTOM)[:6]) if names-CUSTOM else ""))
        if opts.get("frame") not in ("MOON_ME_DE421","MOON_ME","unverified"):
            raise ValidationError("导入本地点表前请确认月球坐标框架和基准")
    return fields,is_ode


def check_csv(path,opts,job):
    """估算时只检查表头和首条非空记录的列数，逐点质量仍在取点阶段核验。"""
    with path.open("r",encoding="utf-8-sig",newline="") as f:
        rows=csv.reader(f,strict=True)
        fields,_=_columns(rows,opts)
        for number,line in enumerate(rows,2):
            if number%2048==0:
                job.check()
            if line:
                if len(line)!=len(fields):
                    raise ValidationError(f"点表第 {number} 行列数不符，可能不完整")
                return
    raise ValidationError("本地 CSV 没有光斑记录，请在表头下填写数据后重新导入")


def _csv(path,orbits,opts,job,stats,*,official=False):
    with path.open("r",encoding="utf-8-sig",newline="") as f:
        rows=csv.reader(f,strict=True)
        fields,is_ode=_columns(rows,opts,official)
        batch=[]
        for number,line in enumerate(rows,2):
            if not line:
                continue
            if number%2048==0:
                job.check()
            stats["read"]+=1
            if len(line)!=len(fields):
                raise ValidationError(f"点表第 {number} 行列数不符，可能不完整")
            row={k:v.strip() for k,v in zip(fields,line)}
            try:
                p=(_ode if is_ode else _custom)(row,number,orbits)
            except (ValueError,OverflowError) as exc:
                raise ValidationError(f"点表第 {number} 行无法识别，请核对 UTC、通道、数值和单位。{exc}") from exc
            if p.quality is not None and p.quality!=0:
                stats["bad_quality"]+=1
            elif p.quality is None and (is_ode or not opts.get("allow_unflagged")):
                stats["unknown_quality"]+=1
            elif not (-180<=p.lon<=360 and -90<=p.lat<=90 and -25000<=p.height<=25000):
                stats["bad_value"]+=1
            else:
                batch.append(p)
            if len(batch)==8192:
                yield batch
                batch=[]
        if batch:
            yield batch


def _xyzi(path,area,orbits,job,stats):
    np=area.np
    if path.stat().st_size%32 or path.stat().st_size==0:
        raise ValidationError("PGDA XYZI 应为连续 4 列小端双精度数值，每点 32 字节")
    limit=path.stat().st_size//32
    if area.grid["name"]!="Moon_South_Polar":
        raise ValidationError("PGDA 南极点云仅用于南极投影区，请使用 ODE 检索其他位置")
    w,s,e,n=area.extent
    with path.open("rb") as f:
        seen=0
        while seen<limit:
            job.check()
            job.update(stage="逐块核对 XYZI 产品与南极坐标",total=limit,done=seen)
            block=np.fromfile(f,count=min(262144,limit-seen)*4,dtype="<f8").reshape(-1,4)
            if not len(block):
                raise ValidationError("点云提前结束，请核对文件大小")
            x,y,z,r=block.T
            ok=(np.isfinite(block).all(axis=1)&(np.abs(z)<=25000)&(np.hypot(x,y)<=1100000)&
                (r==np.floor(r))&(r>=90000000)&(r<1e9))
            # Wrong endian and text imports must not silently produce empty
            # point sets. Reject an obviously unrelated payload up front.
            if seen==0 and not ok.any():
                raise ValidationError("文件与 PGDA 的南极 XYZI 小端双精度格式不符")
            stats["read"]+=len(ok)
            stats["bad_value"]+=int((~ok).sum())
            near=ok&(x>=w)&(x<=e)&(y>=s)&(y<=n)
            stats["outside"]+=int(ok.sum()-near.sum())
            chosen=np.flatnonzero(near)
            for i in range(0,len(chosen),8192):
                job.check()
                take=chosen[i:i+8192]
                lon,lat=area.project(x[take],y[take],inverse=True)
                batch=[]
                for j,lo,la in zip(take,lon,lat):
                    rid=int(r[j])
                    orbit,product,version=orbits.by_id(rid)
                    key=hashlib.sha256(block[j].tobytes()).hexdigest()[:32]
                    batch.append(Point(f"PGDA:{rid}:{key}",float(lo),float(la),float(z[j]),int(seen+j+1),orbit,
                                       product or f"RDR_ID_{rid}",version,
                                       group_basis="rdr_interval" if orbit else "unknown"))
                yield batch
            seen+=len(ok)


def _insert(db,batch,area,origin,stats):
    x,y,core,inside=area.locate([p.lon for p in batch],[p.lat for p in batch])
    for p,u,v,interior,in_buffer in zip(batch,x,y,core,inside,strict=True):
        if not in_buffer:
            stats["outside"]+=1
            continue
        if stats["points"]>=MAX_ROWS:
            raise ValidationError("区内光斑超过 1200 万，请分区导入")
        lon=(p.lon+180)%360-180
        a,b=float(u),float(v)
        cell=area.cell(a,b) if interior else -1
        record=(p.id,p.orbit,p.product,p.version,p.utc,p.channel,p.quality,p.frame,lon,p.lat,p.height,
                a,b,cell,int(interior),p.solar,p.slope,p.sigma_h,p.sigma_xy,origin,p.row,p.group_basis,p.native_id)
        if not db.execute(INSERT,record).rowcount:
            old=db.execute("SELECT * FROM spots WHERE id=?",(p.id,)).fetchone()
            if not old or old[:19]!=record[:19] or old[-2:]!=record[-2:]:
                raise ValidationError(f"同一光斑 {p.id} 存在不同位置、来源或高程，请核对产品版本后重新导入")
            stats["duplicates"]+=1
            continue
        stats["points"]+=1
        stats["core" if interior else "buffer"]+=1
        if p.orbit is None:
            stats["unassigned"]+=1
        if p.quality is None:
            stats["unflagged"]+=1


def collect(path,sources,area,orbits,options,job):
    """Write a private scratch SQLite database. Caller publishes on success only."""
    stats=Counter(dict(points=0,core=0,buffer=0,read=0,bad_quality=0,bad_value=0,unknown_quality=0,
                       unassigned=0,unflagged=0,outside=0,duplicates=0))
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute("PRAGMA synchronous=FULL")
        db.execute(SCHEMA)
        for i,source in enumerate(sources):
            job.check()
            job.update(stage=f"按光斑位置裁剪第 {i+1} / {len(sources)} 份数据",done=i,total=len(sources))
            if source["count"]==0 and options["kind"]=="ode":
                continue
            prior=stats["read"]
            kind=options["kind"]
            if kind in ("xyzi","pgda80","pgda60"):
                batches=_xyzi(source["path"],area,orbits,job,stats)
            else:
                batches=_csv(source["path"],orbits,options,job,stats,official=kind=="ode")
            for rows in batches:
                job.check()
                _insert(db,rows,area,i,stats)
                job.update(points=stats["points"])
            if kind=="csv" and stats["read"]==prior:
                raise ValidationError("本地 CSV 没有光斑记录，请在表头下填写数据后重新导入")
            if source["count"] is not None and stats["read"]-prior!=source["count"]:
                raise ValidationError("读取记录数与光斑来源不符，请重新获取点表")
            db.commit()
        _finalize(db,stats,job)
    return dict(stats)


def _finalize(db,stats,job):
    job.check()
    db.execute("CREATE INDEX by_orbit ON spots(orbit,cell)")
    db.execute("CREATE INDEX by_point ON spots(x,y)")
    db.execute("CREATE UNIQUE INDEX native ON spots(native_id) WHERE native_id IS NOT NULL")
    stats["orbits"]=db.execute("SELECT count(distinct orbit) FROM spots").fetchone()[0]
    stats["core_orbits"]=db.execute("SELECT count(distinct orbit) FROM spots WHERE core").fetchone()[0]
    stats["cell_count"]=db.execute("SELECT count(distinct cell) FROM spots WHERE core").fetchone()[0]
    stats["declared"]=db.execute("SELECT count(*) FROM spots WHERE group_basis='declared'").fetchone()[0]
    stats["min_h"],stats["max_h"]=db.execute("SELECT min(height),max(height) FROM spots").fetchone()
    db.commit()
    if db.execute("PRAGMA quick_check").fetchone()[0]!="ok":
        raise ValidationError("点集完整性检查失败，请重试")
    if stats["points"]+stats["bad_quality"]+stats["unknown_quality"]+stats["bad_value"]+stats["outside"]+stats["duplicates"]!=stats["read"]:
        raise ValidationError("光斑计数不一致，本次点集未保存")


def subset(source,path,area,job,total):
    """Keep exact shot IDs, original units, flags and row lineage on a smaller grid."""
    stats=Counter(dict(points=0,core=0,buffer=0,read=0,bad_quality=0,bad_value=0,unknown_quality=0,
                       unassigned=0,unflagged=0,outside=0,duplicates=0))
    with closing(readonly(source)) as incoming,closing(sqlite3.connect(path)) as db:
        db.execute(SCHEMA)
        incoming.set_progress_handler(lambda:int(job.stop.is_set()),100000)
        db.set_progress_handler(lambda:int(job.stop.is_set()),100000)
        rows=incoming.execute("SELECT "+",".join(FIELDS)+" FROM spots")
        while batch:=rows.fetchmany(8192):
            job.check()
            x,y,core,inside=area.locate([p[8] for p in batch],[p[9] for p in batch])
            records=[]
            for p,u,v,central,keep in zip(batch,x,y,core,inside,strict=True):
                if not keep:
                    continue
                a,b=float(u),float(v)
                cell=area.cell(a,b) if central else -1
                records.append((*p[:11],a,b,cell,int(central),*p[15:]))
                stats["core" if central else "buffer"]+=1
                stats["unassigned"]+=p[1] is None
                stats["unflagged"]+=p[6] is None
            db.executemany("INSERT INTO spots VALUES ("+",".join(["?"]*len(FIELDS))+")",records)
            stats["points"]+=len(records)
            stats["read"]+=len(batch)
            stats["outside"]+=len(batch)-len(records)
            job.update(total=total,done=stats["read"],points=stats["points"])
        if stats["read"]!=total:
            raise ValidationError("原点集实际记录数与登记数不符")
        if not stats["core"]:
            raise ValidationError("在当前范围内未找到通过质检的光斑，请扩大研究区或重新检索")
        _finalize(db,stats,job)
    return dict(stats)


def readonly(path):
    if path.is_symlink() or not path.is_file():
        raise ValidationError("找不到已登记的光斑文件，请检查本地数据")
    db=sqlite3.connect(path.resolve().as_uri()+"?mode=ro&immutable=1",uri=True)
    db.execute("PRAGMA trusted_schema=OFF")
    db.row_factory=sqlite3.Row
    return db

