"""External point surveys, isolated from laser control, tuning and gap filling.

The browser uploads a bounded table. Neither a file path nor any point value
is passed in the queued plan. Only the read-only inspection consumes the data.
"""
import csv
from contextlib import closing
from io import StringIO
import sqlite3

from . import control_reference as survey, planar_check
from .archive_files import attrs
from .auditstate import atomic_json,fingerprint
from .domain import ValidationError
from .laser_geometry import Area
from .production import directory,document,locked
from .store import now

HEADER=("id","group","lon_deg","lat_deg","height_m","sigma_xy_m","sigma_h_m")


def parse(text,area):
    if not isinstance(text,str) or not 0<len(text.encode("utf8"))<=40000:
        raise ValidationError("请提供 UTF-8 编码、40,000 字节以内的外部检核点 CSV")
    reader=csv.DictReader(StringIO(text.lstrip("\ufeff")),strict=True)
    seen=set()
    points=[]
    count=0
    try:
        if sorted(reader.fieldnames or [])!=sorted(HEADER):
            raise ValidationError("请按外部检核模板填写 "+",".join(HEADER))
        for count,row in enumerate(reader,1):
            if count>500 or None in row or None in row.values():
                raise ValidationError("单次最多 500 点，请检查行数及列数")
            group=planar_check._text(row["group"],64,"关联观测组")
            values=survey.normalize(dict(kind="xyz",id=row["id"],source="survey",frame=survey.FRAME,
                 **{k:float(row[k]) for k in survey.PLANAR+survey.VERTICAL}))
            lon,lat=values["lon_deg"],values["lat_deg"]
            ident=values["id"]
            keys={("id",ident.casefold()),("xy",*planar_check._location(lon,lat))}
            if keys&seen:
                raise ValidationError("外部点号或坐标重复，请按同一地物只保留一次量测")
            seen.update(keys)
            x,y,inside,_=area.locate(lon,lat)
            if inside:
                points.append(dict(id=ident,group=group,lon=lon,lat=lat,height=values["height_m"],
                    sigma_xy_m=values["sigma_xy_m"],sigma_h_m=values["sigma_h_m"],x=x,y=y,cell=area.cell(x,y)))
    except ValidationError as exc:
        raise ValidationError(f"CSV 第 {reader.line_num} 行，{exc}") from exc
    except (ValueError,csv.Error) as exc:
        raise ValidationError(f"CSV 第 {reader.line_num} 行无法解析，请核对数值和列名") from exc
    if not points:
        raise ValidationError("没有落在当前研究区的外部点，请核对东经、行星中心纬度和区域")
    return sorted(points,key=lambda p:(p["group"].casefold(),p["id"].casefold())),count-len(points)


def freeze(root,task,body):
    fields={"csv","source","version","frame","reference","independent","revision"}
    if (not isinstance(body,dict) or set(body)!=fields or body["revision"]!=task["revision"] or
            body["frame"]!=survey.FRAME or body["reference"]!="sphere_1737400" or
            type(body["independent"]) is not bool or not task.get("region")):
        raise ValidationError("请核对当前任务、研究区、MOON_ME_DE421 框架及 1737400 米参考球")
    if not isinstance(body["source"],str) or not isinstance(body["version"],str):
        raise ValidationError("请用文字记录资料来源和版本")
    source=planar_check._text(body["source"].strip() or "未提供",100,"资料来源")
    version=planar_check._text(body["version"].strip() or "未提供",48,"资料版本")
    independent=body["independent"] and "未提供" not in (source,version)
    area=Area(task["region"],0)
    points,outside=parse(body["csv"],area)
    payload=dict(schema=1,task=task["id"],region_hash=fingerprint(task["region"]),points=points,
                 outside=outside,source=source,version=version,frame=body["frame"],area=area.describe(),
                 reference=body["reference"],independent=independent)
    seal=fingerprint(payload)
    key=seal[:32]
    try:
        with locked(root/"laser.lock"):
            folder=directory(directory(root,"surveys",True),key,True)
            path=folder/"survey.json"
            if path.is_symlink():
                raise ValidationError("外部检核点路径无效")
            if not path.exists():
                atomic_json(path,dict(content=payload,created=now()))
            return summary(root,key,task)
    except BlockingIOError as exc:
        raise ValidationError("点表正由其他任务核对，请稍后重试") from exc


def _read(base,key):
    folder=directory(directory(base,"surveys"),key)
    record=document(folder/"survey.json")
    info=record["content"]
    seal=fingerprint(info)
    if seal[:32]!=key or info["task"]!=base.name or info["schema"]!=1:
        raise ValidationError("外部检核点表或版本已变化")
    return folder,info,seal,record["created"]


def summary(root,key,task):
    _,doc,seal,created=_read(root,key)
    return dict(id=key,frozen=seal,created=created,name=doc["source"]+" · "+doc["version"],
                previous=doc["region_hash"]!=fingerprint(task["region"]),kind="external",frame=doc["frame"],
                outside=doc["outside"],independent=doc["independent"],core_by_role=dict(check=len(doc["points"])))


def proof(base,opts,region,grid):
    key=opts["collection"]
    folder,data,seal,created=_read(base,key)
    if (seal!=opts["reviewed"] or data["region_hash"]!=fingerprint(region) or
            data["frame"]!=survey.FRAME or data["reference"]!="sphere_1737400" or
            data["area"]["proj"]!=grid["proj"] or grid["radius_m"]!=1737400):
        raise ValidationError("外部检核版本、研究区、框架或高程基准与 DEM 不一致")
    points=data["points"]
    groups=sorted({p["group"].casefold() for p in points})
    # Keep one receipt per ground location as well as the source digest.
    # Renaming a survey, changing an ID or resubmitting a subset cannot make
    # a previously exposed location a new blind check.
    locations=sorted(fingerprint(["survey",*planar_check._location(p["lon"],p["lat"])]) for p in points)
    proof=dict(collection=key,kind="external",purpose="check",reviewed=seal,frozen=created,
               source=fingerprint(locations),sha256=fingerprint(points),attrs=attrs((folder/"survey.json").stat()),
               orbits=len(groups),orbit_version=fingerprint(groups),n=len(points),frame=data["frame"],
               name=data["source"]+" · "+data["version"],independent=data["independent"],
               outside=data["outside"],area=data["area"]["cells"],bounds=data["area"]["bounds"],
               cells=sorted({p["cell"] for p in points}),max_sigma_m=max(p["sigma_h_m"] for p in points),
               max_sigma_xy_m=max(p["sigma_xy_m"] for p in points))
    return folder,data,proof


def exposure(root,data,assessment,claim=False,repeated=False):
    """One local transaction per set. Persist only hashes, never coordinates."""
    keys=set()
    for p in data["points"]:
        keys.add(fingerprint(["xy",*planar_check._location(p["lon"],p["lat"])]))
        keys.add(fingerprint(["group",data["source"].casefold(),p["group"].casefold()]))
        keys.add(fingerprint(["id",data["source"].casefold(),p["id"].casefold()]))
    folder=directory(directory(root,"laser"),".inspections",True)
    dest=folder/"survey-receipts.sqlite"
    with locked(folder/"external.lock",wait=True):
        if any(dest.with_name(dest.name+s).is_symlink() for s in ("","-wal","-shm","-journal")):
            raise ValidationError("外部检核使用记录路径异常")
        if not claim and not dest.exists():
            return False
        try:
            with closing(sqlite3.connect(dest.as_uri()+("?mode=rwc" if claim else "?mode=ro"),uri=True)) as db,db:
                db.execute("PRAGMA trusted_schema=OFF")
                if claim:
                    db.execute("CREATE TABLE IF NOT EXISTS receipts(id TEXT PRIMARY KEY, assessment TEXT NOT NULL)")
                    db.execute("BEGIN IMMEDIATE")
                for key in keys:
                    prior=db.execute("SELECT assessment FROM receipts WHERE id=?",(key,)).fetchone()
                    if prior and prior[0]!=assessment:
                        if not claim:
                            return True
                        if not repeated:
                            raise ValidationError("本组点已用于其他检验，请重新预演，按重复检验处理")
                if claim:
                    db.executemany("INSERT OR IGNORE INTO receipts VALUES(?,?)",((k,assessment) for k in keys))
        except sqlite3.Error as e:
            raise ValidationError("外部检核使用记录无法核对，已停止") from e
    return False


def lineage(root,source,data):
    rows=[dict(id=p["id"],lon_deg=p["lon"],lat_deg=p["lat"]) for p in data["points"]]
    _,reasons=planar_check.network_history(root,source["task_id"],source,data["source"],rows,vertical=True)
    if "未提供" in (data["source"],data["version"]):
        reasons.append("缺少资料来源或版本，请核实后使用另一组未参与检验的点。")
    if not data["independent"]:
        reasons.append("未确认独立来源和用途隔离，仅作相关或模拟对照。")
    if source.get("reference") or source["options"].get("use_lola") or (source.get("weight_source") or {}).get("tune"):
        reasons.append("配准、调权或补缺曾使用参考资料，外部点与这些资料的关系无法自动排除。")
    if ((source.get("camera_solution") or {}).get("surface") or {}).get("kind")=="radius_cube":
        reasons.append("相机使用过形状面，尚不能排除共同基准影响。")
    return reasons


def export(data,output):
    groups={}
    columns=("id","orbit","product","version","channel","utc","quality","lon","lat","x","y","height",
             "cell","solar","slope","sigma_xy_m","sigma_h_m")
    with output.open("x",encoding="utf8",newline="") as f:
        writer=csv.DictWriter(f,columns)
        writer.writeheader()
        for p in data["points"]:
            group=p["group"]
            index=groups.setdefault(group.casefold(),len(groups)+1)
            writer.writerow(dict({k:v for k,v in p.items() if k!="group"},product=group,orbit=index,version=data["version"]))
