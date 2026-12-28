"""以已保存研究区和已声明的月球参考 DEM 为基础，独立生成通视估算。"""
import hashlib
import json
import math
import re
import subprocess
import tempfile
import uuid
from pathlib import Path

from . import stereo_pairs as pairs
from .auditstate import atomic_json, fingerprint
from .dependencies import child_environment
from .diagnostics import diagnostic_slot
from .domain import ValidationError, ConflictError
from .environment import small_json
from .production import directory
from .production_grid import make_grid
from .production_inputs import check_source, reference
from .raster_metadata import reference_status
from .store import now

PRODUCTS = {"visibility.tif": "image/tiff", "preview.png": "image/png"}
COLORS = [(236,241,247),(17,139,132),(226,100,45),(130,145,166)]


def _grid(task, resolution, distance, count):
    region = task.get("region")
    if not region:
        raise ValidationError("请先保存研究区")
    if resolution is None:
        coarse = make_grid(region,1000)
        resolution = max(1,math.ceil(distance/110),math.ceil(max(coarse["width"],coarse["height"])*1000/180))
    if type(resolution) in (int,float) and resolution>1000:
        raise ValidationError("研究区过大，请分区检查或缩短分析距离")
    grid = make_grid(region,resolution)
    width,height = grid["width"],grid["height"]
    steps = math.ceil(distance/(.7*resolution))
    if distance<resolution:
        raise ValidationError("分析距离不能小于一个像元的间距")
    if (max(width,height)>1024 or steps>600 or width*height*steps*count>24000000
            or max(width,height)*resolution>300000):
        raise ValidationError("分析规模过大，请增大分析间距、缩短分析距离或缩小研究区")
    return grid


def _views(service, task_id, body, grid):
    if body["source"]=="manual":
        return [dict(azimuth=pairs.number(body.get("azimuth"),0,360,"方位角"),
                     elevation=pairs.number(body.get("elevation"),0,90,"仰角"))]
    ids=body["ids"]
    rows={row["id"]:row for row in pairs.records(service,task_id,body["source"],body.get("search_id"),
                                                requested=ids) if row is not None}
    if set(rows)!=set(ids):
        raise ValidationError("影像不属于本任务或元数据已变，请重新选择影像")
    _,sh,Transformer,shape,_=pairs.dependencies()
    mask=shape(grid["mask"])
    project=Transformer.from_crs(pairs.GEO,grid["proj"],always_xy=True)
    views=[]
    for key in ids:
        r=rows[key]
        if not r["observer"] or not r["footprint"]:
            raise ValidationError(r["product"]+" 缺少星下点、轨道高度或足迹，请改用指定方向")
        try:
            poly=pairs.projected(r["footprint"],project,grid["center_lonlat"])
            mask=mask.intersection(poly)
        except (ValueError,TypeError,sh.errors.GEOSException) as exc:
            raise ValidationError("影像足迹无法在研究区投影中裁切") from exc
        views.append({"observer":r["observer"],"product":r["product"],"observed_at":r["observed_at"],
                      "supplemented":r["supplemented"]})
    pieces=[p for p in sh.get_parts(mask) if p.geom_type=="Polygon" and p.area>0]
    if not pieces:
        raise ValidationError("所选影像在研究区没有共同覆盖面")
    from shapely.geometry import mapping, MultiPolygon
    grid["mask"]=mapping(MultiPolygon(pieces))
    return views


def _preview(work, directory_path, grid):
    from PIL import Image
    size=grid["width"],grid["height"]
    pixels=(work/"preview.bin").read_bytes()
    if len(pixels)!=math.prod(size) or max(pixels)>3:
        raise ValidationError("可见性预览尺寸或分类无效")
    img=Image.frombytes("P", size, pixels)
    img.putpalette([v for rgb in COLORS for v in rgb])
    img.save(directory_path/"preview.png")


def _command(prefix, work, fd, request):
    env=child_environment(prefix)
    env.update(HOME=str(work),TMPDIR=str(work),GDAL_PAM_ENABLED="NO",PROJ_NETWORK="OFF",
               GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR",GDAL_NUM_THREADS="1")
    cmd=[str(Path(prefix)/"bin/python"),"-I","-B",str(Path(__file__).with_name("terrain_worker.py"))]
    try:
        proc=subprocess.run(cmd,env=env,cwd=work,input=json.dumps(request),pass_fds=(fd,),
                            capture_output=True,text=True,timeout=120)
        if proc.returncode:
            raise ValidationError("地形分析未完成 · "+proc.stderr.strip()[-500:])
        return json.loads(proc.stdout)
    except (OSError,subprocess.SubprocessError,json.JSONDecodeError) as exc:
        raise ValidationError("地形分析失败或超时，请检查 GDAL 环境或缩小范围") from exc


def _checked_ids(service,task_id,body):
    """核对提交时看到的成员，按固定 ID 分析。明确指定像对时不依赖目录勾选。"""
    if body["source"]=="local":
        return pairs.checked_local_ids(service,task_id,body["selected_ids"])
    sid,key=body.get("search_id"),body["selection_key"]
    if not isinstance(sid,str) or not 0<len(sid)<=128 or not isinstance(key,str):
        raise ValidationError("请先核对检索勾选")
    try:
        _,document,selection=service.searches._record(task_id,sid)
        ids=pairs.require_selection(document,selection,key)
    except (ConflictError,KeyError) as exc:
        raise ConflictError("检索勾选已变化，请核对影像后再分析") from exc
    if not 1<=len(ids)<=2:
        raise ValidationError("请先勾选一至两幅可识别的影像")
    return [r["id"] for r in service.searches._selected(document,ids)]


def analyze(service,task_id,body):
    if not isinstance(body,dict) or body.get("source") not in ("online","local","manual"):
        raise ValidationError("请指定地形分析方向")
    manual = body["source"]=="manual"
    keys={"source","resolution_m","distance_m","revision"}
    keys.update(("azimuth","elevation") if manual else ("search_id","ids"))
    checked=None
    if not manual and "ids" not in body:
        field="selection_key" if body["source"]=="online" else "selected_ids"
        if field in body:
            checked=body
            ids=_checked_ids(service,task_id,body)
            body=body.copy()
            del body[field]
        else:
            rows=pairs.records(service,task_id,body["source"],body.get("search_id"),selected=True)
            ids=[row["id"] if row else None for row in rows]
        if not 1<=len(ids)<=2 or not all(ids):
            raise ValidationError("请先勾选一至两幅可识别的影像")
        body={**body,"ids":ids}
    ids=body.get("ids",[])
    if (set(body)-keys or not manual and (not isinstance(ids,list) or len(ids) not in (1,2)
            or not all(isinstance(v,str) and 0<len(v)<=256 for v in ids) or len(set(ids))!=len(ids))):
        raise ValidationError("地形分析参数无效，请指定方向或一至两幅影像")
    task=service.store.get_task(task_id)
    if type(body.get("revision")) is not int or body["revision"]!=task["revision"]:
        raise ConflictError("研究区或参考地形已变更，请重新打开任务")
    distance=pairs.number(body.get("distance_m"),1,100000,"分析距离（米）")
    grid=_grid(task,body.get("resolution_m"),distance,len(ids) or 1)
    config=task.get("reference_dem")
    if not config:
        raise ValidationError("请先在本地输入检查并绑定参考 DEM，在研究区声明高程约定后保存")
    product=service.catalog.detail(task_id,config["product_id"])
    status=reference_status(task,product)
    if not status["metadata_ready"]:
        raise ValidationError("；".join(status["blockers"]))
    dem=reference(product)
    prefix=service.environment().get("selected_prefix")
    if not prefix:
        raise ValidationError("请先在「基础配置」中指定含 GDAL 和 NumPy 的处理环境")
    views=_views(service,task_id,body,grid)
    root=service.store.data_dir
    task_folder=directory(directory(root,"terrain",True),task_id,True)
    ident=uuid.uuid4().hex
    target=task_folder/ident
    request={"path":dem["path"],"views":views,"grid":grid,"distance_m":distance}
    with diagnostic_slot(root) as fd, tempfile.TemporaryDirectory(dir=task_folder) as stage:
        work=Path(stage)
        check_source(dem)
        result=_command(prefix,work,fd,request)
        check_source(dem)
        publish=work/"publish"
        publish.mkdir()
        _preview(work,publish,grid)
        (work/"visibility.tif").rename(publish/"visibility.tif")
        report={**result,"id":ident,"task_id":task_id,"created_at":now(),"revision":task["revision"],
                "reference":dem,"region_sha256":fingerprint(task["region"]),"path":str(target/"visibility.tif"),
                "views":views,"options":body,"distance_m":distance,"grid":{k:v for k,v in grid.items() if k!="mask"},
                "coverage_note":status["coverage"]["detail"],
                "sha256":{name:hashlib.sha256((publish/name).read_bytes()).hexdigest() for name in PRODUCTS}}
        atomic_json(publish/"report.json",report)
        if checked is not None:
            _checked_ids(service,task_id,checked)
        if service.store.get_task(task_id)["revision"] != task["revision"]:
            raise ConflictError("分析过程中任务已变化，未发布旧结果")
        publish.rename(target)
    service.inventory.record_use([dem["path"]],task_id)
    return report


def _valid_stats(item):
    if not isinstance(item,dict):
        return False
    counts=[item.get(name) for name in ("clear","blocked","unknown")]
    return (all(type(n) is int and n>=0 for n in counts)
            and type(item.get("total")) is int and sum(counts)==item["total"]>0)


def _valid_view(view):
    if not isinstance(view,dict):
        return False
    if "product" in view:
        return isinstance(view["product"],str) and bool(view["product"])
    return (type(view.get("azimuth")) in (int,float) and 0<=view["azimuth"]<=360
            and type(view.get("elevation")) in (int,float) and 0<=view["elevation"]<=90)


def _report(folder, task_id):
    path=folder/"report.json"
    if path.is_symlink() or folder.is_symlink() or not path.is_file():
        raise ValidationError("分析记录不是工作台文件")
    try:
        record=small_json(path,131072)
        views,stats=record["views"],record["individual"]
        if (record["task_id"]==task_id and record["id"]==folder.name
                and isinstance(record["created_at"],str) and type(record["revision"]) is int
                and isinstance(views,list) and len(views) in (1,2) and all(map(_valid_view,views))
                and isinstance(stats,list) and len(stats)==len(views) and all(map(_valid_stats,stats))
                and _valid_stats(record["combined"]) and isinstance(record["sha256"],dict)
                and type(record["distance_m"]) in (int,float) and 1<=record["distance_m"]<=100000
                and isinstance(record["grid"],dict) and type(record["grid"]["resolution_m"]) in (int,float)
                and 0<record["grid"]["resolution_m"]<=1000):
            # 与服务端对整份历史的序列化约束一致，隔离非有限值等损坏数据。
            json.dumps(record,allow_nan=False)
            return record
    except (OSError,ValueError,KeyError,RecursionError):
        pass
    raise ValidationError("地形分析记录不完整")


def history(service,task_id):
    service.store.get_task(task_id)
    root=service.store.data_dir/"terrain"/task_id
    if not root.exists():
        return []
    root=directory(directory(service.store.data_dir,"terrain"),task_id)
    reports=[]
    for folder in root.iterdir():
        if re.fullmatch("[a-f0-9]{32}",folder.name):
            try:
                reports.append(_report(folder,task_id))
            except ValidationError:
                # 独立保存的结果彼此不依赖，单份记录损坏不应阻塞其它预览和导出。
                continue
    return sorted(reports,key=lambda r:r["created_at"],reverse=True)[:50]


def artifact(service,task_id,ident,name):
    service.store.get_task(task_id)
    if not re.fullmatch("[a-f0-9]{32}",ident) or name not in PRODUCTS:
        raise ValidationError("地形分析结果无效")
    folder=directory(directory(directory(service.store.data_dir,"terrain"),task_id),ident)
    report=_report(folder,task_id)
    path=folder/name
    if not path.is_symlink() and path.is_file() and path.stat().st_size<=8*1024**2:
        data=path.read_bytes()
        if hashlib.sha256(data).hexdigest()==report["sha256"].get(name):
            return data, PRODUCTS[name]
    raise ValidationError("地形分析结果已缺失或变化，请重新分析")
