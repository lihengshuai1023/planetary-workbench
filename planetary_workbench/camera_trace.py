"""只读检查 CUB 内嵌的姿轨表。所有诊断对应缓存结点，不假设均匀行时刻。"""
import hashlib
import math
import os
from pathlib import Path
import re

import numpy as np

from .auditstate import fingerprint
from .domain import ValidationError
from .labels import parse_label, scalar

CK = "INSTRUMENTPOINTING"
SPK = "INSTRUMENTPOSITION"
TABLES = (CK, SPK, "BODYROTATION", "SUNPOSITION")
LIMIT = 32 * 1024**2
ANGLES = ("J2000Q0", "J2000Q1", "J2000Q2", "J2000Q3")
POSITION = ("J2000X", "J2000Y", "J2000Z")
SCHEMAS = {
    CK: [ANGLES+("ET",), ANGLES+("AV1","AV2","AV3","ET")],
    SPK: [POSITION+("ET",), POSITION+("J2000XV","J2000YV","J2000ZV","ET")],
}


def _columns(entries):
    """按出现次序解析重复的 Table / Field 对象，遇到歧义拒绝猜测。"""
    tables, current, field = [], None, None
    for e in entries:
        key, value, group = e["key"], e["value"], e["path"]
        if group == ["TABLE"]:
            if key == "NAME":
                current = {"fields": []}
                tables.append(current)
                field = None
            if current is None or key in current:
                raise ValueError("姿轨表字段重复或缺少表名")
            current[key] = scalar(value) or value
        elif group == ["TABLE","FIELD"] and current:
            if key == "NAME":
                field = {}
                current["fields"].append(field)
            if field is None or key in field:
                raise ValueError("姿轨表的列定义有歧义")
            field[key] = scalar(value) or ""
    result = {}
    for item in tables:
        name = item["NAME"].upper()
        if name in TABLES:
            if name in result:
                raise ValueError("同名姿轨表不唯一")
            result[name] = item
    return result


def _angle_residual(t, q):
    """两侧四元数按真实时间短弧插值，再用弦长求旋转角。首末及大转角不外推。"""
    lengths = np.linalg.norm(q,axis=1)
    if np.max(abs(lengths-1)) > 1e-5:
        raise ValueError("姿态四元数长度异常")
    if len(t) < 3:
        return None
    q = q / lengths[:,None]
    left, middle, right = q[:-2], q[1:-1], q[2:]
    dot = (left*right).sum(axis=1)
    if (np.abs(dot) < 1e-6).any():
        raise ValueError("两侧姿态的短弧方向不唯一")
    right = right*np.where(dot<0,-1.,1.)[:,None]
    a = np.arccos(np.clip(abs(dot),0,1))
    w = (t[1:-1]-t[:-2])/(t[2:]-t[:-2])
    def weight(x):
        return (x*np.sinc(x*a/np.pi)/np.sinc(a/np.pi))[:,None]
    predicted = left*weight(1-w)+right*weight(w)
    sign = np.where((middle*predicted).sum(axis=1)<0,-1.,1.)
    chord = np.linalg.norm(middle-predicted*sign[:,None],axis=1)
    values = 4e6*np.arcsin(np.clip(chord/2,0,1))
    peak = int(np.argmax(values))
    # 每个显示区间保留峰值及对应时间，以免降采样掩盖局部突变。
    groups = np.minimum(63, np.floor(64*(t[1:-1]-t[0])/(t[-1]-t[0])).astype(int))
    bins = np.full(64,np.nan)
    np.fmax.at(bins,groups,values)
    return dict(count=len(values), p50_urad=float(np.median(values)),
                p95_urad=float(np.percentile(values,95)), max_urad=float(values[peak]),
                peak_offset_s=float(t[peak+1]-t[0]), peak_span_s=float(t[peak+2]-t[peak]),
                bins=[None if np.isnan(v) else float(f"{v:.5g}") for v in bins])


def _decode(name, table, block):
    fields = table["fields"]
    cols = tuple(f["NAME"].upper() for f in fields)
    if cols not in SCHEMAS[name] or any(
        f.get("TYPE","").upper()!="DOUBLE" or f.get("SIZE")!="1" for f in fields
    ):
        raise ValueError("缓存为多项式或不支持的字段结构，未推算采样间隔")
    order = {"LSB":"<", "MSB":">"}.get(table.get("BYTEORDER","").upper())
    count = int(table.get("RECORDS","0"))
    if not order or count < 2 or count*8*len(cols)!=len(block):
        raise ValueError("记录数、字节序或表长度异常")
    values = np.frombuffer(block,dtype=order+"f8").reshape(count,len(cols))
    if not np.isfinite(values).all() or np.max(abs(values)) > 1e14:
        raise ValueError("姿轨表出现异常数值")
    times = values[:,-1]
    dt = np.diff(times)
    if (dt<=0).any():
        raise ValueError("姿轨表时间没有严格递增")
    data = dict(records=count, start_et=float(times[0]), end_et=float(times[-1]),
                median_dt_s=float(np.median(dt)), max_dt_s=float(np.max(dt)))
    if name == CK:
        data["deviation"] = _angle_residual(times,values[:,:4])
    return data


def _kernel_names(text):
    # 不展开路径、不访问标签中记录的外部核。
    files = []
    for token in text.strip("()").split(","):
        name = token.strip().strip('"').rsplit("/",1)[-1]
        if name:
            files.append(re.sub(r"^[a-f0-9]{32}-","",name,flags=re.I)[:180])
    return files[:16]


def _inspect(stream, entries, end, size):
    tables = _columns(entries)
    if not tables:
        return {"status":"unavailable","reason":"CUB 没有附带姿轨表，请先初始化相机"}
    group = {e["key"]:scalar(e["value"]) for e in entries if e["path"]==["ISISCUBE","KERNELS"]}
    geometry = [(e["path"],e["key"],e["value"]) for e in entries
                if e["path"] in (["ISISCUBE","ALPHACUBE"],["ISISCUBE","CORE","DIMENSIONS"])]
    result = {"status":"measured", "shape":group.get("SHAPEMODEL"), "grid_id":fingerprint(geometry),
              "tables":{}, "warnings":[]}
    hashes, spans = {}, []
    for name in TABLES:
        if name not in tables:
            result["warnings"].append(name+" 缺失")
            continue
        meta = tables[name]
        n, start = int(meta["BYTES"]), int(meta["STARTBYTE"])-1
        if n<=0 or n>LIMIT or start<end or start+n>size or any(start<b and a<start+n for a,b in spans):
            raise ValueError("姿轨表越界、重叠或单表超过 32 MiB")
        spans.append((start,start+n))
        stream.seek(start)
        block = stream.read(n)
        if len(block)!=n:
            raise ValueError("姿轨表数据不完整")
        sha = hashlib.sha256(block).hexdigest()
        # 二进制与坐标框架共同标识表版本。另存原始标签摘要。
        attrs = {k:v for k,v in meta.items() if k not in ("STARTBYTE","DESCRIPTION","KERNELS")}
        hashes[name] = fingerprint([sha,attrs])
        if name not in SCHEMAS:
            continue
        item = {"sha256":sha, "id":hashes[name], "quality":group.get(name+"QUALITY"),
                "kernels":_kernel_names(meta.get("KERNELS",""))}
        result["tables"][name] = item
        try:
            item.update(_decode(name,meta,block))
        except ValueError as exc:
            result["warnings"].append(name+" · "+str(exc))
    if result["warnings"]:
        result["status"] = "partial"
    if len(hashes)==len(TABLES):
        result["table_id"] = fingerprint(hashes)
    return result


def inspect(cube):
    """对旧版表降级提示，保留已完成的 campt 检查。"""
    try:
        with Path(cube).open("rb") as stream:
            before = os.fstat(stream.fileno())
            entries, _, end = parse_label(stream)
            report = _inspect(stream,entries,end,before.st_size)
            after = os.fstat(stream.fileno())
            if (before.st_mtime_ns,before.st_size)!=(after.st_mtime_ns,after.st_size):
                raise ValueError("采样时文件发生变化")
            return report
    except (ValidationError, OSError, KeyError, TypeError, ValueError, OverflowError) as exc:
        return {"status":"unavailable", "reason":"姿轨表不能解析。"+str(exc)[:200]}

def compare(base, other):
    """仅比较同观测、同相机、同裁窗且都成功的原像测点，给出月球球面位移。"""
    if not all(isinstance(r,dict) and all(isinstance(r.get(k),dict) for k in ("label_fields","trace","isis"))
               for r in (base,other)):
        return None
    f, g = base["label_fields"], other["label_fields"]
    a, b = base.get("trace",{}), other.get("trace",{})
    keys = ("instrument", "target", "observed_at", "stop_time", "samples", "lines")
    if (any(not f.get(k) or f[k]!=g.get(k) for k in keys)
            or any(type(f[k]) is not int or f[k]<1 for k in ("lines","samples"))):
        return None
    def scene(meta):
        value=meta.get("product_id")
        return re.sub(r"(?<=[SLR])[EC]$", "",value.upper()) if isinstance(value,str) else ""
    if not scene(f) or scene(f)!=scene(g) or a.get("grid_id")!=b.get("grid_id") or not a.get("grid_id"):
        return None

    def points(report):
        rows=report["isis"].get("points")
        if not isinstance(rows,list):
            return None
        result={}
        for p in rows:
            if not isinstance(p,dict):
                return None
            if p.get("error"):
                continue
            # A malformed coordinate must not become a zero displacement
            # through the trigonometric roundoff clamp below.
            if not all(type(p.get(k)) in (int,float) and lo<=p[k]<=hi for k,lo,hi in (
                    ("sample",1,f["samples"]),("line",1,f["lines"]),("latitude",-90,90),("longitude",-180,180))):
                return None
            key=p["sample"],p["line"]
            if key in result:
                return None
            result[key]=p
        return result

    first, second = points(base), points(other)
    if first is None or second is None or type(base["isis"].get("requested")) is not int:
        return None
    delta = []
    for key in first.keys() & second.keys():
        p, q = first[key], second[key]
        lat, end = math.radians(p["latitude"]), math.radians(q["latitude"])
        lon = math.radians(q["longitude"]-p["longitude"])
        h = math.sin((lat-end)/2)**2 + math.cos(lat)*math.cos(end)*math.sin(lon/2)**2
        delta.append(2*1737400*math.asin(math.sqrt(min(1,max(0,h)))))
    def changed(old,new):
        return old!=new if old and new else None
    def table(trace,field):
        tables=trace.get("tables")
        item=tables.get(field) if isinstance(tables,dict) else None
        return item.get("id") if isinstance(item,dict) else None
    changes={k:changed(table(a,k),table(b,k)) for k in (CK,SPK)}
    return dict(common=len(delta),total=base["isis"]["requested"],changed=changes,
                shape_changed=changed(a.get("shape"),b.get("shape")),
                model_changed=changed(base.get("camera_model_packages"),other.get("camera_model_packages")),
                max_m=max(delta) if delta else None,median_m=float(np.median(delta)) if delta else None,
                rms_m=math.sqrt(math.fsum(v*v for v in delta)/len(delta)) if delta else None,
                other_version=b.get("table_id"),checked_at=other.get("checked_at"))
