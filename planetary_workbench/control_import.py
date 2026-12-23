"""Import already measured original-pixel endpoints without rematching them.

Each track has one independent sample/line per image.  A star with an explicit
reference is the minimal link set for multiview observations.  No additional
pairwise correspondences are synthesized. Checks sharing an endpoint may be
kept together in the same holdout, never used as extra fit constraints.
"""
import csv
import hashlib
import io
import re
from collections import Counter, defaultdict
from pathlib import Path

from . import control_edges, control_measurements as cm
from . import control_reference as ref
from .domain import ValidationError
from .production_inputs import describe_camera
from .selection_bridges import topology

MAX_TEXT = 6*1024**2
MAX_ROWS = 60000
REQUIRED = {"point_id", "sample_1based", "line_1based"}
FIELDS = REQUIRED | set(ref.COLUMNS) | {"image_id","product_id","file","purpose","window","source","image_sha256",
                     "sigma_x","sigma_y","rho","view_count","task_id","run_id","version"}
CODE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,31}")


def _aliases(images):
    keys = {key:defaultdict(set) for key in ("image_id","product_id","file")}
    for i, img in enumerate(images):
        keys["image_id"][img["id"]].add(i)
        keys["file"][img["name"]].add(i)
        keys["product_id"][img["product"]].add(i)
        if Path(img["path"]).suffix.lower()==".cub":
            try:
                meta = describe_camera(Path(img["path"]), declared=True, geometry_only=True)
            except (ValidationError, OSError):
                continue
            keys["product_id"][meta["product_id"]].add(i)
            if meta["sensor"]=="shadowcam":
                keys["product_id"][meta["observation"]].add(i)
    return keys


def _image(row, keys, images):
    indices = set(range(len(images)))
    for field, lookup in keys.items():
        value = row.get(field,"")
        if value:
            if field!="image_id" and value.startswith("'") and value[1:].lstrip().startswith(("=","+","-","@")):
                value=value[1:]
            indices &= lookup.get(value,set())
    if len(indices)!=1:
        raise ValidationError("影像无法唯一对应，请核对已选文件、产品号和本地 ID")
    i=indices.pop()
    sha=row.get("image_sha256")
    if sha and (not re.fullmatch(r"[0-9a-f]{64}",sha) or sha!=images[i].get("sha256",sha)):
        raise ValidationError("影像摘要与原量测不符，不能跨底片版本套用")
    return i


def _track(row, images, keys, records, run_id, digest, verified):
    code=row["point_id"]
    purpose=row.get("purpose") or "fit"
    window=row.get("window","")
    source=row.get("source") or "csv"
    if not CODE.fullmatch(code) or code in ("constructor","prototype","toString","valueOf"):
        raise ValidationError("点号限 1–32 位英文字母、数字、点、短横线或下划线，以字母或数字开头")
    if purpose not in cm.PURPOSES:
        raise ValidationError("用途请用 fit、tune 或 check")
    if any(len(v)>80 or not v.isprintable() for v in (window,source)):
        raise ValidationError("来源和窗口编号须为可见文字，最长 80 字")
    t=records.setdefault(code,dict(track_id=code,kind="tie",purpose=purpose,locked=False,
                                   measures=[],links=[],origin=digest,window=window,method=source))
    ground=ref.parse(row)
    if not t["measures"] and ground:
        t.update(kind=ground["kind"],ground=ground)
    if t.get("ground")!=ground:
        raise ValidationError(f"{code} 的地控记录不一致，请在每一景填入同一组地控字段")
    if (t["purpose"],t["window"],t["method"])!=(purpose,window,source):
        raise ValidationError(f"{code} 的量测用途、窗口或来源不一致，请整条轨迹分组")
    i=_image(row,keys,images)
    if any(m["index"]==i for m in t["measures"]):
        raise ValidationError(f"{code} 在第 {i+1} 景有重复量测")
    x,y=float(row["sample_1based"])-1,float(row["line_1based"])-1
    cm.validate_xy(images[i] if verified else dict(images[i],width=500000,height=500000),x,y)
    m=cm.measure(dict(images=images,run_id=run_id),code,i,x,y,"csv")
    for name,lo,hi in (("sigma_x",.001,1000),("sigma_y",.001,1000),("rho",-.999,.999)):
        if row.get(name):
            v=float(row[name])
            if not lo<=v<=hi:
                raise ValidationError("标准差须为 0.001–1000 像素，相关系数限 ±0.999")
            m[name]=v
    if t["measures"]:
        t["links"].append(sorted((t["measures"][0]["index"],i)))
    else:
        t["reference"]=i
    t["measures"].append(m)
    return i


def parse(text, images, run_id=None):
    if not isinstance(text,str) or not 0<len(text.encode("utf-8"))<=MAX_TEXT:
        raise ValidationError("请选择非空 UTF-8 量测 CSV，最大 6 MiB")
    digest=hashlib.sha256(text.encode()).hexdigest()
    keys=_aliases(images)
    rows=csv.DictReader(io.StringIO(text.removeprefix("\ufeff"),newline=""),strict=True)
    records={}
    counts=Counter()
    try:
        fields=rows.fieldnames or []
        if (len(fields)!=len(set(fields)) or not REQUIRED.issubset(fields) or
                not set(fields)&set(keys) or set(fields)-FIELDS):
            raise ValidationError("CSV 须有 point_id、sample_1based、line_1based 及 product_id、image_id 或 file。请检查重复或未知列")
        for j,row in enumerate(rows,1):
            if j>MAX_ROWS or None in row or None in row.values():
                raise ValidationError("列数不符或超过 60000 条量测")
            counts[_track(row, images, keys, records, run_id, digest, run_id is not None)]+=1
    except ValidationError as exc:
        raise ValidationError(f"量测 CSV 第 {max(rows.line_num,1)} 行 · {exc}") from exc
    except (ValueError,csv.Error,OverflowError) as exc:
        raise ValidationError(f"量测 CSV 第 {rows.line_num} 行 · 请检查分隔符、坐标和数值") from exc
    for code,t in records.items():
        if not t["links"] and t["kind"]!="xyz":
            raise ValidationError(f"点 {code} 缺少另一景原像量测")
        t["measures"].sort(key=lambda m:m["index"])
        t["links"].sort()
    cm._reserved(records)
    links=Counter(tuple(edge) for t in records.values() if t["purpose"]=="fit" for edge in t["links"])
    if not 1<=len(links)<=control_edges.MAX_EDGES:
        raise ValidationError("需要至少一条拟合连接，最多支持 768 条直接连接")
    missing=set(range(len(images)))-set(counts)
    if missing:
        raise ValidationError(f"所选第 {min(missing)+1} 景未出现在量测表中，请移除或补充量测")
    schedule=dict(schema=2,mode="import",count=len(links),total=len(images)*(len(images)-1)//2,
                  pairs=[dict(left=a,right=b,planned=True,reason="import",measurements=n)
                         for (a,b),n in sorted(links.items())],statistics={"import":len(links)},
                  possible=topology(range(len(images)),links),max_matches=0,sha256=digest,
                  rows=sum(counts.values()),ground=ref.summary(records),tracks=dict(Counter(t["purpose"] for t in records.values())))
    return schedule,records
