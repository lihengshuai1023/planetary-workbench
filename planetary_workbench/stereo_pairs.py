"""以同一任务的本地索引和已保存的检索记录筛选双景候选，不触发网络检索。"""
import heapq
import json
import math
import re
import threading
import uuid
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from . import effective_coverage as ec
from .domain import ConflictError, ValidationError
from .filechecks import inspect_reference
from .online_search import DATASETS, numeric, scene_rows
from .production_grid import make_grid, RADIUS
from .search_spatial import preview_outline, raw_outline, validate_outline

RANGES = {"min_overlap": 100, "min_effective": 100, "max_sun":180, "min_coverage": 100, "min_angle": 180, "max_angle": 180,
          "max_ratio": 1000, "max_incidence": 180, "max_days": 100000}
MAX_RESULTS = 100
GEO = "+proj=longlat +R=1737400 +no_defs"


def dependencies():
    try:
        import numpy as np
        import shapely as sh
        from pyproj import Transformer
        from shapely.geometry import shape
        from shapely.ops import transform
    except ImportError as exc:
        raise ValidationError("像对和地形分析需要 NumPy、Shapely 2 和 pyproj") from exc
    return np, sh, Transformer, shape, transform


def number(value, low, high, label):
    if type(value) not in (int, float) or not low <= value <= high:
        raise ValidationError(f"{label} 应在 {low} 至 {high} 之间")
    return float(value)


def identity(product):
    # EDR、CDR 合并为同一机位。NAC 的左右片也不能彼此组成立体像对。
    match = re.fullmatch(r"(M\d{9,10})([LRS])[EC]?", product.upper())
    if not match:
        return None
    return match[1] + match[2]


def utc(value):
    try:
        dt = datetime.fromisoformat(value)
        return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp()
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def direction(data, name):
    lon, lat = (numeric(data, f"sub_{name}_{k}") for k in ("longitude", "latitude"))
    if lon is None or lat is None or not -360 <= lon <= 360 or not -90 <= lat <= 90:
        return None
    return unit_vector(lon, lat)


def unit_vector(lon, lat):
    x, y = math.radians(lon), math.radians(lat)
    return [math.cos(x)*math.cos(y), math.sin(x)*math.cos(y), math.sin(y)]


def compact(row, local=False):
    product = str(row.get("product_id") or "")
    obs = identity(product)
    if not obs:
        return None
    fields = row.get("label_metadata", {}).get("fields", {})
    data = {**(row.get("raw_metadata") or {}), **fields, **row}
    outline = data.get("footprint")
    if row.get("footprint_audit", {}).get("status") in ("pending", "estimated"):
        outline = None
    elif not local and not outline and data.get("pgg_search"):
        from shapely.errors import GEOSException
        try:
            outline = raw_outline(data)
        except (ValueError, TypeError, RuntimeError, GEOSException):
            pass
    sub = direction(data, "spacecraft")
    distance = numeric(data, "target_center_distance_m")
    altitude = numeric(data, "spacecraft_altitude_m")
    if not local:
        if (d := numeric(data, "target_center_distance")) is not None:
            distance = d * 1000
        if (h := numeric(data, "spacecraft_altitude")) is not None:
            altitude = h * 1000
    if distance is None and altitude is not None:
        distance = RADIUS + altitude
    observer = [v*distance for v in sub] if sub and distance and RADIUS < distance < 10*RADIUS else None
    res = numeric(data, "resolution_m")
    incidence = numeric(data, "incidence_deg")
    flags = [key for key in ("dqi_uncalibratable", "dqi_missing_data", "dqi_missing_spice",
                            "dqi_corruption_detected", "dqi_fpa_out_of_bounds",
                            "status_corrupt", "status_lost_on_ground", "status_lost_on_spacecraft")
             if str(data.get(key)).lower() in ("true","1","t")]
    return dict(id=row["id"], product=product, scene=obs, sensor="ShadowCam" if obs.endswith("S") else "LROC NAC",
                observed_at=data.get("observed_at") if utc(data.get("observed_at")) is not None else None,
                resolution=res if res and 0 < res <= 100000 else None,
                incidence=incidence if incidence is not None and 0 <= incidence <= 180 else None,
                footprint=outline, observer=observer, sun=direction(data, "solar"), flags=flags,
                dim=str(data.get("dqi_under_saturated")).lower() in ("true","1","t"), supplemented=False)


def search_rows(service, task_id, search_id, selected):
    if not isinstance(search_id, str) or len(search_id)>128:
        raise ValidationError("请先打开本任务的一次检索")
    searches = service.searches
    _, doc, ids = searches._record(task_id, search_id)
    if selected:
        yield from searches._selected(doc, ids)
    elif doc.get("storage") == "scenes":
        with searches.connection() as db:
            for row in db.execute("SELECT data FROM search_scenes WHERE search_id=? ORDER BY position", (search_id,)):
                yield from scene_rows(json.loads(row[0]))
    else:
        yield from scene_rows(doc["items"])


def records(service, task_id, source, search_id, selected=False, requested=None):
    """本地只对有同一产品族、相机和相容拍摄时间的记录补字段。"""
    if source not in ("online","local") or type(selected) is not bool:
        raise ValidationError("请选择在线检索或本地输入")
    if source == "online":
        for row in search_rows(service, task_id, search_id, selected):
            if requested is None or row["id"] in requested:
                yield compact(row)
        return
    local = []
    for product in service.catalog.list(task_id):
        if (selected and not product["selected"]) or (requested is not None and product["id"] not in requested):
            continue
        if Path(product["path"]).suffix.lower() not in (".img",".cub"):
            continue
        if product["metadata"].get("label_conflicts") or inspect_reference(product,include_metadata=True)["status"] != "attributes_match":
            yield None
            continue
        meta = product["metadata"]
        if meta.get("metadata_status") == "user_sidecar_unverified":
            meta = service.catalog.detail(task_id, product["id"])["metadata"]
        item = compact({**meta, "id":product["id"]}, True)
        if item:
            local.append(item)
        else:
            yield None
    by_scene = {}
    if search_id is not None and local:
        keys = {r["scene"] for r in local}
        for row in search_rows(service, task_id, search_id, False):
            if identity(row["product_id"]) in keys:
                remote = compact(row)
                by_scene[remote["scene"]] = remote
    for item in local:
        remote = by_scene.get(item["scene"])
        if remote:
            a, b = utc(item["observed_at"]), utc(remote["observed_at"])
            if a is None or b is None or abs(a-b) <= 2:
                for key in ("footprint","observer","sun","resolution","incidence","observed_at"):
                    if item[key] is None and remote[key] is not None:
                        item[key] = remote[key]
                        item["supplemented"] = True
                item["flags"] = sorted(set(item["flags"] + remote["flags"]))
                item["dim"] |= remote["dim"]
        yield item


def _filters(payload, region):
    if not isinstance(payload, dict) or set(payload)-{"source","search_id","selected","filters","order","effective_status"}:
        raise ValidationError("像对筛选参数无效")
    if payload.get("order","score") not in ("score","effective_asc","effective_desc","coverage_asc","coverage_desc"):
        raise ValidationError("不支持的像对排序方式")
    ec.validate_filter(None,payload.get("effective_status","all"))
    params = payload.get("filters", {})
    if not isinstance(params, dict) or set(params)-RANGES.keys():
        raise ValidationError("不支持的像对筛选条件")
    out = {key:number(value, 1 if key=="max_ratio" else 0, RANGES[key], "阈值") for key,value in params.items()}
    if out.get("max_angle",180) < out.get("min_angle",0):
        raise ValidationError("交会角上限不能小于下限")
    if (out.get("min_coverage",0) or "min_effective" in out) and not region:
        raise ValidationError("需先保存研究区才能按共同覆盖率筛选")
    return out


def _system(region, entries):
    np, sh, Transformer, shape, transform = dependencies()
    grid = None
    if region:
        grid = make_grid(region, 1000)
        lon, lat = grid["center_lonlat"]
    else:
        # 对没有研究区的区域检索，选首幅可用足迹作等面积投影中心。
        lon, lat = 0, 0
        for item in entries:
            try:
                validate_outline(item["footprint"], polar=True)
                lon, lat = sh.get_coordinates(shape(item["footprint"]))[0]
                break
            except (TypeError, ValueError, sh.errors.GEOSException):
                continue
    crs = f"+proj=laea +lat_0={lat} +lon_0={lon} +R={RADIUS} +units=m +no_defs"
    forward = Transformer.from_crs(GEO, crs, always_xy=True)
    inverse = Transformer.from_crs(crs, GEO, always_xy=True)
    study = None
    if grid:
        # 对米制直边加密，保留跨缝、极区、孔洞和多部分的语义。
        mask = shape(grid["mask"])
        mask = sh.segmentize(mask,max(2000.0,mask.length/20000))
        study = transform(Transformer.from_crs(grid["proj"],crs,always_xy=True).transform,mask)
        if study.is_empty or not study.is_valid or study.area<=0:
            raise ValidationError("研究区无法在月球等面积投影中计算，请缩小范围")
    return forward, inverse, study


def projected(outline, forward, center=None):
    """在局部月球投影中重新拼合跨缝分片。拒绝自交、重叠或伸到背面的足迹。"""
    np, sh, _, shape, transform = dependencies()
    validate_outline(outline, polar=True)
    raw = shape(outline)
    coords = sh.get_coordinates(raw)
    if center is not None:
        x,y = np.radians(coords).T
        unit = np.column_stack((np.cos(x)*np.cos(y),np.sin(x)*np.cos(y),np.sin(y)))
        if np.any(unit @ unit_vector(*center) <= 0):
            raise ValueError("仅能分析面向研究区的半球")
    if np.any(coords[:,0] == 180) or np.any(np.abs(coords[:,1]) == 90):
        coords[coords[:,0] == 180,0] = -180
        coords[np.abs(coords[:,1]) == 90,0] = 0
        raw = sh.set_coordinates(raw,coords)
    geometry = transform(forward.transform,raw)
    if geometry.geom_type == "MultiPolygon":
        parts = sh.get_parts(geometry)
        if not sh.is_valid(parts).all():
            raise ValueError("足迹分片无效")
        geometry = sh.union_all(parts)
        if not math.isclose(geometry.area,sh.area(parts).sum(),rel_tol=1e-9):
            raise ValueError("足迹分片重叠")
    if not geometry.is_valid or geometry.is_empty or not 0 < geometry.area < math.pi*RADIUS**2:
        raise ValueError("足迹无效")
    # 未指定中心表示已投至 LAEA，可直接按球面 90° 对应的半径筛查。
    if center is None and np.max(np.linalg.norm(sh.get_coordinates(geometry),axis=1)) > math.sqrt(2)*RADIUS:
        raise ValueError("远离投影中心")
    return geometry


def _angle(np, left, right):
    dot = np.einsum("ij,ij->i",left,right)
    length = np.linalg.norm(left,axis=1)*np.linalg.norm(right,axis=1)
    return np.degrees(np.arccos(np.clip(dot/np.where(length>0,length,np.nan),-1,1)))


def _value(n):
    return round(float(n), 5) if math.isfinite(n) else None


def _public(item):
    return {k:item[k] for k in ("id","scene","product","observed_at","resolution","sensor","supplemented")}


def _selection_outline(row):
    """旧检索未保存跨缝足迹时，按单景投影复核，不改动原始检索或覆盖率。"""
    if row.get("footprint_audit", {}).get("status") == "pending":
        return None
    raw = row.get("raw_metadata") or {}
    outline = preview_outline(row)
    if outline or not raw.get("pgg_search"):
        return outline
    try:
        from shapely.errors import GEOSException
    except ImportError:
        return None
    try:
        outline = raw_outline(raw)
        forward, _, _ = _system(None, [{"footprint":outline}])
        projected(outline, forward)
        return outline
    except (ImportError, TypeError, ValueError, RuntimeError, GEOSException):
        return None


def selection_item(row):
    return dict(id=row["id"], scene=identity(row["product_id"]) or row["product_id"],
                **({"footprint_audit":row["footprint_audit"]} if row.get("footprint_audit") else {}),
                observed_at=row.get("observed_at"), footprint=_selection_outline(row))


def local_scene(row):
    """仅适用于同相机的标准科学影像，排除标签冲突、其他天体和衍生文件。"""
    path = Path(row["path"])
    if path.suffix.lower() not in (".img",".cub") or row["conflicts"]:
        return None
    scene = identity(row["product_id"])
    if not scene or identity(path.stem) != scene or (row["target"] or "moon").lower() != "moon":
        return None
    camera = re.sub("[^A-Z]", "", (row["instrument"] or "").upper())
    if camera:
        valid = ("SHADOWCAM",) if scene.endswith("S") else ("NAC", "LROCNAC", "NAC"+scene[-1], "LROCNAC"+scene[-1])
        if camera not in valid:
            return None
    return scene


def _matching_rows(db, sid, scenes):
    # 大检索按景号查索引，不取未匹配影像的轮廓或原始记录。
    if db.execute("SELECT 1 FROM search_scenes WHERE search_id=? LIMIT 1",(sid,)).fetchone():
        keys = []
        for scene in scenes:
            if scene.endswith("S"):
                keys.extend(DATASETS["shadowcam"][0]+":"+scene+level for level in ("","E","C"))
            else:
                keys.append(scene)
        for row in db.execute("SELECT data FROM search_scenes WHERE search_id=? AND scene IN "
                              "(SELECT value FROM json_each(?)) ORDER BY position",(sid,json.dumps(keys))):
            yield from scene_rows(json.loads(row[0]))
    else:
        doc = db.execute("SELECT document FROM searches WHERE id=?",(sid,)).fetchone()
        yield from scene_rows(row for row in json.loads(doc[0]).get("items",[])
                              if identity(row["product_id"]) in scenes)


def supplement_outlines(searches, task_id, search_id, pending, limit):
    """仅使用本任务当前和最近五次快照，避免每次勾选都重读全部历史。"""
    with searches.connection() as db:
        recent = [r[0] for r in db.execute("SELECT id FROM searches WHERE task_id=? "
                      "ORDER BY created_at DESC, rowid DESC LIMIT 5",(task_id,))]
        if search_id and db.execute("SELECT 1 FROM searches WHERE task_id=? AND id=?",(task_id,search_id)).fetchone():
            recent = [search_id] + [sid for sid in recent if sid != search_id]
        for sid in recent:
            for row in _matching_rows(db,sid,pending):
                if row.get("footprint_audit", {}).get("status") == "estimated":
                    continue
                scene = identity(row["product_id"])
                if scene not in pending or (row["instrument"]=="ShadowCam") != scene.endswith("S"):
                    continue
                outline = _selection_outline(row)
                if not outline:
                    continue
                observed = utc(row.get("observed_at"))
                for product in pending[scene][:]:
                    local = utc(product["observed_at"])
                    if product["observed_at"] and (local is None or observed is None or abs(local-observed)>2):
                        continue
                    pending[scene].remove(product)
                    if inspect_reference(product,include_metadata=True)["status"] != "attributes_match":
                        continue
                    yield dict(id=product["id"],selected=True,metadata=dict(product_id=product["product_id"],
                               footprint=outline,footprint_source="search",search_id=sid))
                    limit -= 1
                    if not limit:
                        return
                if not pending[scene]:
                    del pending[scene]
                    if not pending:
                        return


def _candidates(np, tree, clips, sensor, observations, times, result, progress):
    """空间索引仍可能命中整批候选，限制每次构造的 GEOS 交集数量。"""
    for i, geom in enumerate(clips):
        if i % 16 == 0:
            progress(stage="计算共同覆盖与交会角",completed=i,usable=len(clips),matched=result["matched"])
        js = tree.query(geom)
        js = js[(js>i) & (sensor[js]==sensor[i]) & (observations[js]!=observations[i])]
        js = js[~(np.isfinite(times[i]) & (times[js]==times[i]))]
        for start in range(0,len(js),512):
            progress(completed=i, matched=result["matched"])
            yield i, geom, js[start:start+512]


def evaluate(service, task_id, payload, progress=lambda **info:None, *, visitor=None, masks=None, include=None, uncertain=None):
    """全量候选建空间索引，分块向量化求交和评分，只保留排序最前面的建议。"""
    task = service.store.get_task(task_id)
    region = task.get("region")
    if isinstance(payload,dict) and payload.get("source")=="online" and isinstance(payload.get("search_id"),str):
        _,doc,_=service.searches._record(task_id,payload["search_id"])
        region=ec.study(doc,task)
    limits = _filters(payload,region)
    order=payload.get("order","score")
    status=payload.get("effective_status","all")
    effective_key=ec.active_key(service.searches,task_id,region)
    np, sh, _, _, _ = dependencies()
    skipped, candidates = Counter(), []
    total = 0
    for item in records(service,task_id,payload.get("source"),payload.get("search_id"),payload.get("selected",False)):
        total += 1
        if total%250==0:
            progress(stage="整理观测元数据",read=total)
        if not item:
            skipped["无法识别、文件变化或元数据冲突"]+=1
        elif include is not None and item["scene"] not in include:
            skipped["不符合选片条件"]+=1
        elif item["flags"]:
            skipped["来源标记缺失或损坏"]+=1
        elif not item["footprint"]:
            skipped["缺少足迹"]+=1
        else:
            candidates.append(item)
    forward, inverse, study = _system(region,candidates)
    entries, shapes, clips = [], [], []
    positions={}
    def priority(item):
        return (item["observer"] is not None,
                sum(item[k] is not None for k in ("observed_at","resolution","sun","incidence")),
                not item["supplemented"])

    for index,item in enumerate(candidates):
        if index%256==0:
            progress(stage="裁切影像足迹",read=total,usable=len(entries))
        try:
            poly=projected(item["footprint"],forward)
            clip=poly.intersection(study) if study is not None else poly
            if clip.area<=0:
                skipped["不覆盖当前研究区"]+=1
                continue
        except (ValueError, TypeError, sh.errors.GEOSException):
            skipped["足迹无效或超出分析半球"]+=1
            continue
        # 先验证足迹再归并同景。保留字段更完整的原始记录及对应输入 ID。
        if item["scene"] in positions:
            skipped["同景重复产品"]+=1
            slot=positions[item["scene"]]
            if priority(item)>priority(entries[slot]):
                entries[slot],shapes[slot],clips[slot]=item,poly,clip
            continue
        positions[item["scene"]]=len(entries)
        entries.append(item)
        shapes.append(poly)
        clips.append(clip)
    n=len(entries)
    matched_scenes=np.zeros(n,dtype=bool)
    geometric_scenes=np.zeros(n,dtype=bool)
    result=dict(source=payload["source"], revision=task["revision"], region=region, read=total, usable=n, skipped=dict(skipped),
                supplemented=sum(r["supplemented"] for r in entries), study_m2=study.area if study is not None else None,
                matched=0, compared=0, filters=limits, items=[], matched_ids=[], verification_ids=[], footprints={}, limit=MAX_RESULTS,
                order=order, effective_status=status, effective_known=0, effective_unknown=0,
                effective_key=effective_key)
    if masks is None:
        masks=ec.read(service.searches,task_id,effective_key,masks=True,
                      ids=positions.keys(),mask_fields=("mask",))
    mask_info=[masks.get(item["scene"],{}) for item in entries]
    def pair_mask(i,j):
        x,y=mask_info[i],mask_info[j]
        a,b=x.get("meta",{}),y.get("meta",{})
        if x.get("mask") is None or y.get("mask") is None:
            states={a.get("status","pending"),b.get("status","pending")}
            return dict(status=next((k for k in ("failed","unknown","partial","pending") if k in states),"unknown"))
        return dict(coverage=100*(x["mask"] & y["mask"]).bit_count()/a["grid_cells"],
                    status="estimated",native_check=bool(a.get("native_check") and b.get("native_check")),
                    sample_m=a["sample_m"],source_m=max(a.get("source_m") or 0,b.get("source_m") or 0))
    if n<2:
        return result
    def values(key):
        return np.array([i[key] for i in entries],dtype=float)
    def vectors(key):
        return np.array([i[key] or [np.nan]*3 for i in entries],dtype=float)
    times=np.array([utc(i["observed_at"]) for i in entries],dtype=float)
    sensor=np.array([i["sensor"] for i in entries])
    observations=np.array([i["scene"][:-1] for i in entries])
    res, incidence=values("resolution"),values("incidence")
    observers, suns=vectors("observer"),vectors("sun")
    shapes=np.asarray(shapes,dtype=object)
    clips=np.asarray(clips,dtype=object)
    areas=sh.area(shapes)
    tree=sh.STRtree(clips)
    heap=[]
    for i,geom,js in _candidates(np,tree,clips,sensor,observations,times,result,progress):
        days=np.abs(times[i]-times[js])/86400
        ratio=np.maximum(res[i],res[js])/np.minimum(res[i],res[js])
        delta=np.abs(incidence[i]-incidence[js])
        ok=np.ones(js.size,bool)
        for key,arr in (("max_ratio",ratio),("max_days",days),("max_incidence",delta)):
            if key in limits:
                ok &= (arr<=limits[key]) | (~np.isfinite(arr) if uncertain else False)
        js,days,ratio,delta=(a[ok] for a in (js,days,ratio,delta))
        if not js.size:
            continue
        result["compared"]+=len(js)
        common=sh.intersection(geom,clips[js])
        surface=sh.area(common)
        nonempty=surface>0
        if not nonempty.any():
            continue
        js,days,ratio,delta,surface,common=(a[nonempty] for a in (js,days,ratio,delta,surface,common))
        full=surface if study is None else sh.area(sh.intersection(shapes[i],shapes[js]))
        overlap=np.clip(100*full/np.minimum(areas[i],areas[js]),0,100)
        coverage=np.clip(100*surface/study.area,0,100) if study is not None else np.full(js.size,np.nan)
        points=sh.point_on_surface(common)
        x,y=inverse.transform(sh.get_x(points).tolist(),sh.get_y(points).tolist())
        x,y=np.radians(x),np.radians(y)
        ground=RADIUS*np.column_stack((np.cos(x)*np.cos(y),np.sin(x)*np.cos(y),np.sin(y)))
        a,b=observers[i]-ground,observers[js]-ground
        angle=_angle(np,a,b)
        below=(np.sum(a*ground,axis=1)<=0)|(np.sum(b*ground,axis=1)<=0)
        angle[below]=np.nan
        sun=_angle(np,np.broadcast_to(suns[i],b.shape),suns[js])
        ok=overlap+1e-9>=limits.get("min_overlap",0)
        if limits.get("min_coverage",0):
            ok &= coverage+1e-9>=limits["min_coverage"]
        if uncertain:
            missing=~np.isfinite(angle) | ~np.isfinite(ratio)
            for k,arr in (("max_days",days),("max_incidence",delta),("max_sun",sun)):
                if k in limits:
                    missing |= ~np.isfinite(arr)
            could_pass = ok & missing
            for k,arr,sign in (("min_angle",angle,-1),("max_angle",angle,1),("max_sun",sun,1)):
                if k in limits:
                    could_pass &= ~np.isfinite(arr) | (sign*arr <= sign*limits[k])
            for pos in np.flatnonzero(could_pass):
                j=int(js[pos])
                if "min_effective" not in limits or ec.matches(pair_mask(i,j),limits["min_effective"],status):
                    uncertain(entries[i],entries[j])
            ok &= ~missing
        if "min_angle" in limits:
            ok &= angle>=limits["min_angle"]
        if "max_angle" in limits:
            ok &= angle<=limits["max_angle"]
        if "max_sun" in limits:
            ok &= sun<=limits["max_sun"]
        # 可解释的初筛分值。缺失信息不给对应分项，不能以两幅出射角之差冒充交会角。
        geometry=np.clip(np.minimum(angle/10,(90-angle)/30),0,1)
        lighting=np.where(np.isfinite(sun),sun,delta)
        quality=(.25*overlap + .2*(coverage if study is not None else overlap)
                 + 30*np.nan_to_num(geometry) + 15*np.nan_to_num(1/ratio)
                 + 10*np.nan_to_num(np.clip(1-lighting/45,0,1)))
        eligible=np.flatnonzero(ok)
        # 共同有效率还未知的像对可能在补分析后达标。先按几何条件收集全部景号。
        if visitor is None and len(eligible):
            geometric_scenes[i]=True
            geometric_scenes[js[eligible]]=True
        details={}
        if masks or "min_effective" in limits or status!="all":
            for pos in eligible:
                meta=pair_mask(i,int(js[pos]))
                details[pos]=meta
                result["effective_known" if "coverage" in meta else "effective_unknown"]+=1
                if not ec.matches(meta,limits.get("min_effective"),status):
                    ok[pos]=False
            eligible=np.flatnonzero(ok)
        else:
            result["effective_unknown"]+=len(eligible)
        result["matched"]+=len(eligible)
        if len(eligible):
            # 在评分截取前聚合，避免只勾选表格所展示的前 100 对。
            matched_scenes[i]=True
            matched_scenes[js[eligible]]=True
        # 推荐器接收所有过筛组合，分页和显示前 100 项均不能限制求解范围。
        if visitor is not None:
            for pos in eligible:
                j=int(js[pos])
                left,right=entries[i],entries[j]
                if math.isfinite(times[j]) and times[j]<times[i]:
                    left,right=right,left
                visitor(left,right,float(quality[pos]),_value(angle[pos]),_value(ratio[pos]))
        if order=="score":
            eligible=eligible[np.lexsort((js[eligible],-quality[eligible]))[:MAX_RESULTS]]
        for pos in eligible:
            j=int(js[pos])
            meta=details.get(pos,{"status":"pending"})
            value=meta.get("coverage") if order.startswith("effective") else _value(coverage[pos])
            priority=0 if order=="score" else -math.inf if value is None else (-value if order.endswith("asc") else value)
            rank=(priority,float(quality[pos]),-i,-j)
            if len(heap)>=MAX_RESULTS and rank<=heap[0][0]:
                continue
            left,right=entries[i],entries[j]
            if math.isfinite(times[j]) and times[j]<times[i]:
                left,right=right,left
            ang=_value(angle[pos])
            issues=[]
            if left["dim"] or right["dim"]:
                issues.append("来源标记欠曝光")
            if ang is None:
                issues.append("观测方向待核实")
            elif ang<10 or ang>60:
                issues.append("交会角偏小" if ang<10 else "交会角偏大")
            if not math.isfinite(ratio[pos]):
                issues.append("分辨率缺失")
            elif ratio[pos]>2:
                issues.append("分辨率差异大")
            if not math.isfinite(lighting[pos]):
                issues.append("光照信息缺失")
            elif lighting[pos]>30:
                issues.append("光照差异大")
            item=dict(left=_public(left),right=_public(right),score=round(float(quality[pos]),2),effective=meta,overlap=_value(overlap[pos]),
                      coverage=_value(coverage[pos]),common_m2=_value(surface[pos]),days=_value(days[pos]),
                      angle=ang,ratio=_value(ratio[pos]),incidence_delta=_value(delta[pos]),sun_angle=_value(sun[pos]),
                      terrain_ready=bool(left["observer"] and right["observer"]),issues=issues)
            if len(heap)<MAX_RESULTS:
                heapq.heappush(heap,(rank,item))
            else:
                heapq.heapreplace(heap,(rank,item))
    result["items"]=[entry for _,entry in sorted(heap,reverse=True)]
    result["matched_ids"]=[entries[i]["id"] for i in np.flatnonzero(matched_scenes)]
    result["verification_ids"]=[entries[i]["id"] for i in np.flatnonzero(geometric_scenes)]
    # 只附上入围景已通过投影检查的完整足迹，保留极区标记。多对共用一景时只传一次。
    for pair in result["items"]:
        for side in (pair["left"], pair["right"]):
            if side["id"] not in result["footprints"]:
                outline = entries[positions[side["scene"]]]["footprint"]
                result["footprints"][side["id"]] = {k:outline[k] for k in ("type","coordinates","pole") if k in outline}
    return result


class PairReview:
    """限制同时进行的全量两两比较。停止请求只能针对当前任务的本次计算。"""

    def __init__(self, service):
        self.service = service
        self.lock = threading.Lock()
        self.active = None
        self.last_selection = None
        self.last_preview = None
        self.last_verification = None

    def verification(self, task_id, search_id, token, grid_key, selected):
        with self.lock:
            last = self.last_verification
            if self.active or not last or last[:4] != (task_id, search_id, token, grid_key):
                raise ConflictError("像对筛选或研究区已变化，请重新筛选")
            _, _, _, _, revision, selection, ids = last
        if (self.service.store.get_task(task_id)["revision"] != revision
                or selection is not None and selection != selected):
            raise ConflictError("任务或勾选范围已变化，请重新筛选像对")
        if not ids:
            raise ValidationError("没有通过几何筛选的像对，请放宽条件")
        return ids

    def coverage(self, task_id, body):
        from .pair_coverage import estimate
        if not isinstance(body, dict) or set(body) != {"token", "indices", "mask"}:
            raise ValidationError("请选择要查看的像对")
        with self.lock:
            last = self.last_preview
            if self.active or not last or last[:2] != (task_id, body["token"]):
                raise ConflictError("像对结果已更新，请重新筛选")
            _, _, result, outlines = last
        if self.service.store.get_task(task_id)["revision"] != result["revision"]:
            raise ConflictError("任务已更改，请重新筛选像对")
        return estimate(self.service, task_id, result, body["indices"], body["mask"], outlines)

    def mark(self, task_id, body):
        if (not isinstance(body,dict) or set(body)!={"token","selected"}
                or type(body["selected"]) is not bool or not isinstance(body["token"],str)):
            raise ValidationError("请选择本次像对筛选结果")
        with self.lock:
            last = self.last_selection
            if not last or self.active or (task_id,body["token"]) != last[:2]:
                raise ConflictError("像对结果已更新，请重新筛选")
            _, _, revision, source, search_id, ids = last
            if self.service.store.get_task(task_id)["revision"] != revision:
                raise ConflictError("任务已更改，请重新筛选像对")
            if not ids:
                raise ValidationError("没有符合条件的像对")
            if source=="local":
                return self.service.catalog.mark_ids(task_id,ids,body["selected"])
            return self.service.searches.mark_pair_scenes(task_id,search_id,ids,body["selected"])

    def status(self, task_id):
        with self.lock:
            if self.active and self.active["task_id"] == task_id:
                return dict(self.active)
            return {"running":False}

    def stop(self, task_id, body):
        with self.lock:
            if (not self.active or self.active["task_id"] != task_id
                    or not isinstance(body,dict) or body.get("id") != self.active["id"]):
                raise ConflictError("本次像对筛选已结束")
            self.active["stopping"] = True
        return {"stopping":True}

    def run(self, task_id, body):
        with self.lock:
            if self.active:
                raise ConflictError("已有像对筛选正在运行，请稍后再试")
            self.active = dict(task_id=task_id, id=uuid.uuid4().hex, running=True, stage="读取候选")

        def progress(**info):
            with self.lock:
                if self.active.get("stopping"):
                    raise ValidationError("已停止本次筛选，原勾选保持不变")
                self.active.update(info)

        try:
            selection = None
            if (isinstance(body,dict) and body.get("source")=="online" and body.get("selected") is True
                    and isinstance(body.get("search_id"),str)):
                selection = self.service.searches._record(task_id,body["search_id"])[2]
            result = evaluate(self.service,task_id,body,progress)
            progress()
            if self.service.store.get_task(task_id)["revision"] != result["revision"]:
                raise ConflictError("筛选期间任务已变更，请重新筛选")
            token = uuid.uuid4().hex
            ids = result.pop("matched_ids")
            verify = result.pop("verification_ids", [])
            if result["source"]=="online" and result.get("effective_key"):
                result["verification_count"]=len(verify)
                result["pending_counts"]=ec.pending_counts(self.service.searches,task_id,result["effective_key"],verify)
            if result["source"] == "local":
                result["selected_ids"] = [row["id"] for row in self.service.catalog.references(task_id)
                                          if row["selected"]]
            with self.lock:
                self.last_verification = ((task_id,body.get("search_id"),token,result["effective_key"],
                                           result["revision"],selection,verify) if result.get("verification_count") else None)
                self.last_preview = (task_id, token, result, {})
                self.last_selection = (task_id,token,result["revision"],result["source"],body.get("search_id"),ids)
            return {**result, "search_id":body.get("search_id"), "selected":body.get("selected",False),
                    "selection_token":token, "matched_scenes":len(ids)}
        finally:
            with self.lock:
                self.active = None
