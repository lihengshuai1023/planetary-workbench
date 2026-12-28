"""Bind per-scene crater catalogues to the orthophotos used for back-projection."""
import csv
import hashlib
import io
import math
import tempfile
from pathlib import Path

from .auditstate import atomic_json, fingerprint
from .domain import ValidationError
from .production import digest, document
from .production_inputs import reference,check_source

TRANSFER=Path(__file__).with_name("crater_transfer.py")
LINKER=Path(__file__).with_name("crater_links.py")
YOLO=("id","x","y","w","h","conf","r")
ARCHIVE=("id","image_id","x_px","y_px","width_px","height_px","diameter_proxy_px",
         "score","x_m","y_m","saturation_proxy_fraction","location_definition")
LIMIT=120000
UPLOAD=6*1024**2
PARAMS=dict(methods=["vote","graph"],signal="directional",confidence=.45,min_diameter=8.,max_diameter=512.,ratio=2.,
            cell=384,cap=12,allocation="balance",gate=6.,minimum=4,neighbors=7,min_side=16.,
            max_side=700.,shape=.04,distortion=18.,max_saturation=None)
BOUNDS={
    "confidence":(0,1,"最低检测置信度"),"min_diameter":(1,4096,"最小直径"),
    "max_diameter":(2,32768,"最大直径"),"ratio":(1.01,4,"最大直径比"),
    "cell":(128,1024,"分配格宽"),"cap":(1,60,"每格名额"),
    "gate":(.2,50,"平移一致阈值"),"minimum":(3,64,"最少投票数"),
    "neighbors":(2,10,"近邻数"),"min_side":(1,512,"最短三角边"),
    "max_side":(2,4096,"最长三角边"),"shape":(.002,.15,"边长比容差"),
    "distortion":(1,128,"三角顶点偏差"),"max_saturation":(.001,1,"饱和风险比例上限")}


def options(raw,search):
    if not isinstance(raw,dict) or set(raw)-PARAMS.keys():
        raise ValidationError("请核对撞击坑匹配设置")
    opts=dict(PARAMS,**raw,search=search,window_limit=180)
    methods=opts["methods"]
    if (not isinstance(methods,list) or not methods or not all(k in ("vote","graph") for k in methods)
            or len(set(methods))!=len(methods) or opts["allocation"] not in ("cap","balance")):
        raise ValidationError("请选择位置投票或三角图，以及有效的分区方式")
    if opts["signal"] not in ("directional","intensity","agree"):
        raise ValidationError("请核实撞击坑局部精配方法")
    for key,(lo,hi,caption) in BOUNDS.items():
        v=opts[key]
        if v is None and key=="max_saturation":
            continue
        integer=type(PARAMS[key]) is int
        if type(v) not in ((int,) if integer else (int,float)) or not lo<=v<=hi:
            raise ValidationError(f"{caption}应在 {lo} 至 {hi} 之间"+("，仅填整数" if integer else ""))
    if opts["min_diameter"]>=opts["max_diameter"] or opts["min_side"]>=opts["max_side"]:
        raise ValidationError("最小直径和最短三角边应小于各自的上限")
    if opts["gate"]>=search:
        raise ValidationError("请将撞击坑平移一致阈值调小到搜索半径以内，或增大搜索半径")
    return opts


def parse(raw,grid,opts,name):
    """No silent half-pixel shifts, missing fields or reassignment by basename."""
    try:
        reader=csv.DictReader(io.StringIO(raw.decode("utf-8-sig"),newline=""),strict=True)
        schema=tuple((v or "").strip() for v in reader.fieldnames or ())
        if schema not in (YOLO,ARCHIVE):
            raise ValidationError(f"{name} 请选择含 id, x, y, w, h, conf, r 的 YOLO 检测表或带地图坐标的历史检测表")
        reader.fieldnames=schema
        seen=set()
        source=None
        unknown=0
        rows=[]
        for r in reader:
            if None in r or None in r.values() or len(seen)>=LIMIT:
                raise ValueError
            key=r["id"].strip()
            if not key or len(key)>80 or not key.isprintable() or key in seen:
                raise ValueError
            seen.add(key)
            saturation=None
            if schema==YOLO:
                x,y,w,h,score,radius=(float(r[k]) for k in YOLO[1:])
                if not 0<radius<=1e6:
                    raise ValueError
            else:
                x,y,w,h,diameter,score,xm,ym=(float(r[k]) for k in ARCHIVE[2:10])
                if not math.isclose(diameter,math.sqrt(w*h),abs_tol=.01,rel_tol=.001):
                    raise ValueError
                label=r["image_id"]
                if not label or source is not None and label!=source:
                    raise ValueError
                source=label
                scale=grid["resolution_m"]
                actual=grid["extent"][0]+scale*x,grid["extent"][3]-scale*y
                if not math.dist(actual,(xm,ym))<=max(.00001,scale*.001):
                    raise ValidationError(f"{name} 第 {reader.line_num} 行地图位置与当前正射格网不符，不能使用其他范围的检测表")
                if r["saturation_proxy_fraction"].strip():
                    saturation=float(r["saturation_proxy_fraction"])
                    if not 0<=saturation<=1:
                        raise ValueError
            if not (0<=x<grid["width"] and 0<=y<grid["height"] and 0<=score<=1 and
                    0<w<=1e6 and 0<h<=1e6):
                raise ValueError
            if saturation is None:
                unknown+=1
            diameter=math.sqrt(w*h)
            if (score<opts["confidence"] or not opts["min_diameter"]<=diameter<=opts["max_diameter"]
                    or saturation is not None and opts["max_saturation"] is not None and saturation>=opts["max_saturation"]):
                continue
            rows.append(dict(id=key,xy=(x,y),score=score,diameter=diameter))
    except (csv.Error,TypeError,ValueError,ArithmeticError) as exc:
        if isinstance(exc,ValidationError):
            raise
        line=reader.line_num if "reader" in locals() else 1
        raise ValidationError(f"{name} 第 {line} 行无效。请核对 UTF-8、框中心、宽高、置信度和编号，最多 {LIMIT} 条") from exc
    return rows,dict(total=len(seen),eligible=len(rows),saturation_unknown=unknown,
                     source=source,kind="yolo" if schema==YOLO else "map",sha256=hashlib.sha256(raw).hexdigest())


def available(service,task_id,body):
    """List same-task command outputs only for the matching production step."""
    from .control_ground import _source
    if (not isinstance(body,dict) or set(body)!={"ids","run"} or not isinstance(body["ids"],list)
            or not 2<=len(body["ids"])<=64 or not all(isinstance(i,str) for i in body["ids"])
            or len(set(body["ids"]))!=len(body["ids"])):
        raise ValidationError("请选择同一正射运行的相机影像")
    task=service.store.get_task(task_id)
    refs={r["id"]:r for r in service.catalog.references(task_id)}
    if not all(i in refs for i in body["ids"]):
        raise ValidationError("相机已不在本地目录，需从运行与成果重新登记")
    images=[reference(refs[i]) for i in body["ids"]]
    source=_source(service,task,body["run"],images)
    by_path={r["path"]:r["id"] for r in refs.values()}
    jobs={}
    issues=[]
    skipped=0
    for state in service.commands.history(task_id,include_logs=False,issues=issues):
        if state.get("status")!="succeeded" or state.get("name")!="yolo_crater":
            continue
        # Picking a candidate must not require every older job to be readable.
        # _bound still verifies the selected job against the original plan/files.
        records=state.get("detections")
        if (not isinstance(records,list) or not records or
                any(not isinstance(d,dict) or type(d.get("count")) is not int or d["count"]<0
                    or not all(isinstance(d.get(k),str) and d[k] for k in ("id","csv","image_sha256"))
                    for d in records) or len({d["id"] for d in records})!=len(records)):
            skipped+=1
            continue
        for d in records:
            jobs.setdefault((d.get("id"),d.get("image_sha256")),[]).append(
                dict(id=state["id"],name=d["csv"],count=d["count"],created_at=state["created_at"]))
    if skipped:
        issues.append(f"有 {skipped} 批检测记录不完整或重复，已跳过")
    items=[]
    for i,view in zip(images,source["ortho"]):
        key=by_path.get(view["path"])
        items.append(dict(camera=i["id"],step=view["step"],id=key,name=Path(view["path"]).name,
                          sha256=view["sha256"],jobs=jobs.get((key,view["sha256"]),[])))
    current={v["path"] for v in source["ortho"]}
    previous=[dict(id=key,name=Path(r["path"]).name,path=r["path"]) for key,r in refs.items()
              if r["path"] not in current and Path(r["path"]).suffix.lower() in (".tif",".tiff")]
    return dict(items=items,hash=source["run_sha256"],previous=previous,issues=issues)


def _bound(service,task,view,job):
    from .command_jobs import _input
    from .control_network import checked_bytes
    original=next((v for v in service.catalog.references(task) if v["path"]==view["path"]),None)
    current=_input(original,1,dict(name="正射图",type="filename",suffixes=(".tif",".tiff")))
    candidate=service.commands._detections(task,[job],[current])[0]
    if current["sha256"]!=view["sha256"] or view["attrs"]!=current["attrs"]:
        raise ValidationError("检测时的正射图与本次相机或影像版本不一致，请重新核验")
    return checked_bytes(Path(candidate["path"]),candidate["sha256"],64*1024**2)


def _previous(service,task,source,key,view,value,opts):
    """Bind a registered prior ortho, never accept a client-provided path."""
    from . import camera_native as native
    ref=next((f for f in service.catalog.references(task) if f["id"]==key),None)
    if not ref or Path(ref["path"]).suffix.lower() not in (".tif",".tiff"):
        raise ValidationError("请从当前任务本地输入中选择当时用于检测的正射 GeoTIFF")
    if any(v["path"]==ref["path"] for v in source["ortho"]):
        raise ValidationError("已选相机的当前正射图不能充当旧版检测底图，请核对来源")
    old=reference(ref)
    original=check_source(old)
    current=check_source(view)
    old["sha256"]=digest(original)
    profile=native.describe_runtime(service.environment(),tools=())
    with tempfile.TemporaryDirectory(prefix="crater-") as folder:
        root=Path(folder)
        runtime=native.Runtime(root,profile)
        def execute(**kw):
            atomic_json(root/"transfer.json",dict(original=str(original),current=str(current),**kw))
            out=root/"moved.json"
            out.unlink(missing_ok=True)
            runtime.run([str(runtime.prefix/"bin/python"),"-I","-B",str(TRANSFER)],"检测图位置核对",timeout=240)
            return document(out)
        geometry=execute()
        rows,info=parse(value,geometry["grid"],opts,old["name"])
        offset=geometry["offset_px"]
        # Do not search patches outside the support of the current ortho.
        search=opts["search"]
        w,h=geometry["current"]["width"],geometry["current"]["height"]
        relevant=[r for r in rows if -search<=r["xy"][0]+offset[0]<w+search and
                  -search<=r["xy"][1]+offset[1]<h+search]
        if len(relevant)*(2*search+49)**2>3000000000 or len(relevant)>24000:
            raise ValidationError(f"{old['name']} 单景待核对 {len(relevant)} 个候选。请缩小搜索半径、提高最低置信度或使用当前正射图重新检测")
        moved=execute(rows=relevant,radius=search)
    check_source(old)
    check_source(view)
    report=moved["report"]
    report["rejected"]["outside"]=report["rejected"].get("outside",0)+len(rows)-len(relevant)
    if not report["kept"]:
        raise ValidationError(f"{old['name']} 没有候选通过旧图与当前正射图双向复核。请核对观测、范围与搜索半径，或改用当前正射图检测")
    info["transfer"]=dict(report,geometry=geometry,name=old["name"],id=key,
                          sha256=old["sha256"],algorithm=digest(TRANSFER))
    return moved["rows"],info,old


def prepare(service,task,body,source,images,search,other_methods):
    if not isinstance(body,dict) or set(body)-{"catalogues","params","confirmed"}:
        raise ValidationError("无效的撞击坑检测表来源")
    opts=options(body.get("params",{}),search)
    keys={row["id"]:i for i,row in enumerate(images)}
    tables=body.get("catalogues")
    if not isinstance(tables,dict) or len(tables)<2 or set(tables)-keys.keys():
        raise ValidationError("请至少为两景选中的相机提供各自的检测表")
    frozen={}
    stats=[]
    previous={}
    count=size=0
    for key,item in sorted(tables.items(),key=lambda pair:keys[pair[0]]):
        index=keys[key]
        view=source["ortho"][index]
        if (not isinstance(item,dict) or item.get("image_sha256")!=view["sha256"] or
                set(item) not in ({"image_sha256","job"},{"image_sha256","text"},{"image_sha256","text","original"})):
            raise ValidationError("检测表和选中正射图版本对应关系有误，请刷新清单")
        if "job" in item:
            value=_bound(service,task,view,item["job"])
        else:
            if body.get("confirmed") is not True or not isinstance(item["text"],str):
                raise ValidationError("请确认导入表逐一对应当前正射图，坐标为左上像元外角起算的框中心")
            value=item["text"].encode()
            size+=len(value)
            if not value or size>UPLOAD:
                raise ValidationError("手动导入检测表合计须在 6 MiB 以内，较大表请选择本任务的检测记录")
        name=Path(view["path"]).name
        if "original" in item:
            prior=item["original"]
            if not isinstance(prior,str) or prior in previous:
                raise ValidationError("每幅旧检测图只能关联本次的一景正射图，请逐一核实")
            rows,info,previous[prior]=_previous(service,task,source,prior,view,value,opts)
        else:
            rows,info=parse(value,source["grid"],opts,name)
        count+=len(rows)
        if count>LIMIT:
            raise ValidationError("筛后超过 12 万个撞击坑候选，请提高置信度或分批构网")
        frozen[str(index)]=rows
        stats.append(dict(info,index=index,name=name,job=item.get("job"),image_sha256=view["sha256"]))
    if sum(len(v)>=opts["minimum"] for v in frozen.values())<2 and not other_methods:
        raise ValidationError("有效检测数量不足以匹配两景。请核对表和检测筛选条件，或同时开启纹理提名")
    report=dict(inputs=stats,settings=opts,algorithm=digest(LINKER))
    report["signature"]=fingerprint(report)
    return dict(report,rows=frozen,previous=list(previous.values())),report

