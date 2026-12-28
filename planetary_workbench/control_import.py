"""Import already measured original-pixel endpoints without rematching them.

Each track has one independent sample/line per image. New multiview tables
record direct pairs. Only legacy tables use the first observation as the
centre of a star. Checks sharing an endpoint may be kept together in the
same holdout, never used as extra fit constraints.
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
                     "sigma_x","sigma_y","rho","view_count","task_id","run_id","version",
                     "direct_image_ids","reference_image_id"}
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
    if not row["sample_1based"].strip() or not row["line_1based"].strip():
        raise ValidationError(f"点 {code} 的列或行为空，请填写从 1 起算的实测坐标，或删除此点没有量测的影像行")
    x,y=float(row["sample_1based"])-1,float(row["line_1based"])-1
    cm.validate_xy(images[i] if verified else dict(images[i],width=500000,height=500000),x,y)
    m=cm.measure(dict(images=images,run_id=run_id),code,i,x,y,"csv")
    for name,lo,hi in (("sigma_x",.001,1000),("sigma_y",.001,1000),("rho",-.999,.999)):
        if row.get(name):
            v=float(row[name])
            if not lo<=v<=hi:
                raise ValidationError("标准差须为 0.001–1000 像素，相关系数限 ±0.999")
            m[name]=v
    if not t["measures"]:
        t["reference"]=i
    t["measures"].append(m)
    return i


def _links(t,neighbors,reference,images):
    """New exports list reciprocal direct observations. Legacy rows form a star."""
    code=t["track_id"]
    indices={images[m["index"]]["id"]:m["index"] for m in t["measures"]}
    if reference:
        if reference not in indices:
            raise ValidationError(f"点 {code} 的参考影像没有量测")
        t["reference"]=indices[reference]
    if neighbors is None:
        ref=t["reference"]
        return sorted(sorted((ref,i)) for i in indices.values() if i!=ref)
    edges=[]
    for i,other_ids in neighbors.items():
        for key in other_ids:
            j=indices.get(key)
            if j is None or i==j or images[i]["id"] not in neighbors[j]:
                raise ValidationError(f"点 {code} 的直接连接须由两景互相列出，不能缺景或连接自己")
            if i<j:
                edges.append([i,j])
    if topology(indices.values(),edges)["count"]!=1:
        raise ValidationError(f"点 {code} 的直接连接不完整，请核对 direct_image_ids")
    return sorted(edges)


def parse(text, images, run_id=None):
    if not isinstance(text,str) or not 0<len(text.encode("utf-8"))<=MAX_TEXT:
        raise ValidationError("请选择非空 UTF-8 量测 CSV，最大 6 MiB")
    digest=hashlib.sha256(text.encode()).hexdigest()
    keys=_aliases(images)
    rows=csv.DictReader(io.StringIO(text.removeprefix("\ufeff"),newline=""),strict=True)
    records={}
    counts=Counter()
    declarations={}
    neighbors=defaultdict(dict)
    provenance=None
    try:
        fields=rows.fieldnames or []
        if (len(fields)!=len(set(fields)) or not REQUIRED.issubset(fields) or
                not set(fields)&set(keys) or set(fields)-FIELDS):
            raise ValidationError("CSV 须有 point_id、sample_1based、line_1based 及 product_id、image_id 或 file。请检查重复或未知列")
        if "reference_image_id" in fields and "direct_image_ids" not in fields:
            raise ValidationError("含参考影像的量测表缺少 direct_image_ids 列，无法还原直接连接")
        for j,row in enumerate(rows,1):
            if j>MAX_ROWS or None in row or None in row.values():
                raise ValidationError("列数不符或超过 60000 条量测")
            source=tuple(row.get(k,"") for k in ("task_id","run_id","version"))
            if provenance is not None and provenance!=source:
                raise ValidationError("请勿混用不同任务、控制网或版本的量测")
            provenance=source
            i=_track(row, images, keys, records, run_id, digest, run_id is not None)
            counts[i]+=1
            code=row["point_id"]
            declared=(row.get("view_count",""),row.get("reference_image_id",""))
            if declarations.setdefault(code,declared)!=declared:
                raise ValidationError(f"点 {code} 的景数或参考影像不一致")
            if "direct_image_ids" in row:
                values=row["direct_image_ids"].split(";") if row["direct_image_ids"] else []
                if len(set(values))!=len(values):
                    raise ValidationError(f"点 {code} 的直接连接重复")
                neighbors[code][i]=set(values)
    except ValidationError as exc:
        raise ValidationError(f"量测 CSV 第 {max(rows.line_num,1)} 行 · {exc}") from exc
    except (ValueError,csv.Error,OverflowError) as exc:
        raise ValidationError(f"量测 CSV 第 {rows.line_num} 行 · 请检查分隔符、坐标和数值") from exc
    for code,t in records.items():
        count,reference=declarations[code]
        if count and count!=str(len(t["measures"])):
            raise ValidationError(f"点 {code} 的量测景数与 view_count 不一致，请核对是否缺行")
        t["links"]=_links(t,neighbors.get(code),reference,images)
        if not t["links"] and t["kind"]!="xyz":
            raise ValidationError(f"点 {code} 缺少另一景原像量测")
        t["measures"].sort(key=lambda m:m["index"])
    cm._reserved(records)
    cm.verify_pixel_roles(records)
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
