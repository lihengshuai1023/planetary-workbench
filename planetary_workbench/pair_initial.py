"""Local embedded-camera estimates before dense reconstruction or joint adjustment.

These records can nominate edges for control matching but are never a frozen
camera solution. A saved preflight is scoped to the original registered images.
"""
import json
from pathlib import Path
import time

from . import camera_native, production_plan
from .auditstate import fingerprint
from .domain import ConflictError, ValidationError
from .labels import parse_label
from .production import digest
from .production_inputs import _value, check_source
from .stereo_pairs import identity


def validate(ids):
    if (not isinstance(ids,list) or not 2<=len(ids)<=64 or
            any(not isinstance(i,str) or not 1<=len(i)<=128 for i in ids) or len(set(ids))!=len(ids)):
        raise ValidationError("请勾选 2–64 景不同的本地相机 CUB。请先取消其他影像、标签与地形文件的勾选")


def _records(service,task,ids,confirm):
    images=production_plan._images(task,service.catalog,dict(mode="camera",image_ids=ids,
                                    confirm_calibrated=confirm),None)
    for im in images:
        if im["level"]!="calibrated" or not im["attached_camera"] or Path(im["path"]).suffix.lower()!=".cub":
            raise ValidationError(im["name"]+" 还没有原幅定标相机。请在影像处理完成相机初始化，再登记相机 CUB")
        im["scene"]=identity(im["product_id"])
    return images


def inspect(service,tid,body):
    if not isinstance(body,dict) or set(body)-{"ids","revision"} or type(body.get("revision")) is not int:
        raise ValidationError("请重新选择需要复核的本地输入")
    task=service.store.get_task(tid)
    if task["revision"]!=body["revision"]:
        raise ConflictError("任务已变更，请先重新打开任务")
    if not task.get("region"):
        raise ValidationError("请先在研究区框选并保存目标范围")
    ids=body.get("ids") if "ids" in body else [p["id"] for p in service.catalog.references(tid) if p["selected"]]
    validate(ids)
    cameras=[]
    seen=set()
    issues=[]
    for key in ids:
        try:
            im,=_records(service,task,[key],True)
            if not im["scene"] or im["scene"] in seen:
                raise ValidationError(im["name"]+" 的机位重复或不明，请为每景保留一个版本")
            seen.add(im["scene"])
            cameras.append(dict(image_id=key,product_id=im["product_id"],sensor=im["sensor"],
                                name=im["name"],scene=im["scene"],observation=im["observation"]))
        except (OSError,ValueError,KeyError) as exc:
            issues.append(dict(image_id=key,reason=str(exc)))
    return dict(task=tid,revision=task["revision"],cameras=cameras,issues=issues,
                confirm=any(c["sensor"]=="shadowcam" for c in cameras))


def images(service,task,ids,confirm,surface,environment,poll,cache):
    if type(confirm) is not bool:
        raise ValidationError("请确认 ShadowCam 定标状态")
    items=_records(service,task,ids,confirm)
    shape=None
    if surface=="camera":
        file=check_source(items[0])
        with file.open("rb") as f:
            entry=_value(parse_label(f)[0],"SHAPEMODEL",("ISISCUBE","KERNELS"))
        if not entry:
            raise ValidationError("首景缺少形状面说明，请改用任务参考 DEM")
        shape=camera_native.surface(entry,environment["data"])
    updated=[]
    for i,image in enumerate(items):
        path=check_source(image)
        poll(stage="核对本地相机 · "+image["scene"],completed=i,total=len(items))
        key=(task["id"],image["id"],tuple(image["attrs"]))
        if key not in cache:
            sha=digest(path,poll)
            check_source(image)
            if len(cache)>=128:
                cache.pop(next(iter(cache)))
            cache[key]=sha
        source=image.copy()
        image.update(original=source,camera_sha256=cache[key])
        updated.append(dict(source,image_id=image["id"],sha256=cache[key],correction="embedded"))
    return items,dict(binding=None,network_sha256=None,updated=updated,surface=shape)


def save(service,tid,record):
    prov=record["provenance"]
    ids=[v[0] for v in prov["sources"]]
    key=fingerprint(record)
    with service.store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        task=service.store._active_task(db,tid)
        if task["revision"]!=prov["revision"]:
            raise ConflictError("任务已变化，请重新取样")
        db.execute("INSERT OR IGNORE INTO camera_preflight VALUES (?,?,?,?,?)",
                   (tid,key,time.time_ns()//1000000,fingerprint(sorted(ids)),json.dumps(record,allow_nan=False)))
        if fingerprint(json.loads(db.execute("SELECT record FROM camera_preflight WHERE task_id=? AND digest=?",
                                              (tid,key)).fetchone()[0]))!=key:
            raise ConflictError("本地复核记录已变化，请核查任务数据")
    return key


def _records_for(service,tid,ids):
    with service.store.connection() as db:
        service.store._active_task(db,tid)
        for row in db.execute("SELECT * FROM camera_preflight WHERE task_id=? AND membership=? ORDER BY created_ms DESC,digest",
                              (tid,fingerprint(sorted(ids)))):
            try:
                record=json.loads(row["record"])
                prov=record["provenance"]
                if (record["schema"]!=1 or prov["task"]!=tid or prov["initial"] is not True or
                        prov.get("binding") is not None or fingerprint(record)!=row["digest"] or
                        sorted(v[0] for v in prov["sources"])!=sorted(ids)):
                    raise ValueError
            except (ValueError,KeyError,TypeError,IndexError,AttributeError):
                record=None
            yield row["digest"],row["created_ms"],record


def history(service,tid,body):
    if set(body)-{"initial","ids","revision","target_version","partition_scope"}:
        raise ValidationError("请使用已登记的相机查看历史复核")
    ids=body.get("ids")
    validate(ids)
    task=service.store.get_task(tid)
    attrs={im["id"]:im["attrs"] for im in _records(service,task,ids,True)}
    items,issues=[],[]
    for key,ts,entry in _records_for(service,tid,ids):
        if entry is None:
            issues.append("记录 "+key[:8]+" 无法读取或内容发生变化")
            continue
        prov=entry["provenance"]
        r=entry["report"]
        sources=prov["sources"]
        current=(prov["revision"]==task["revision"]==body.get("revision") and
                 prov.get("partition_scope")==body.get("partition_scope") and
                 body.get("target_version")==r["target_version"] and
                 all(attrs.get(i)==a for i,_,a in sources) and
                 (r["options"]["surface"]!="camera" or sources[0][0]==ids[0]))
        items.append(dict(hash=key,modified=ts,current=current,revision=prov["revision"],
                          settings=r["options"],coverage=r["coverage"],target_version=r["target_version"],
                          surface=r["surface"]["label"],groups=[g["key"] for g in r["groups"]]))
    return dict(items=items,issues=issues)


def previous(service,source,result):
    """Prefer a like-for-like comparison even if a later exploratory run exists."""
    cameras=source["solution"]["updated"]
    inputs={c["image_id"]:c.get("input_sha256") for c in cameras}
    if not inputs or not all(inputs.values()):
        return None
    task=source["task"]
    surfaces={source["provenance"]["surface"]}
    surface=source["surface"]
    if surface["kind"]=="radius_cube" and surface.get("sha256") and surface.get("attrs"):
        # The preflight knows the path and full file identity. Freezing a solution
        # adds a content digest. Keep both seals untouched for execution checks.
        surfaces.add(fingerprint({k:v for k,v in surface.items() if k!="sha256"}))
    best=()
    selected=None
    for key,_,entry in _records_for(service,task["id"],inputs):
        if entry is None:
            continue
        prov=entry["provenance"]
        if (prov["area"]!=source["grid"].key or prov.get("partition_scope")!=source["provenance"].get("partition_scope")
                or {i:sha for i,sha,_ in prov["sources"]}!=inputs):
            continue
        old=entry["report"]
        score=(prov["surface"] in surfaces,old["options"]==result["options"])
        if score>best:
            best=score
            selected=(key,old)
            if all(score):
                break
    if selected is None:
        return None
    key,old=selected
    now={tuple(sorted((r["left"],r["right"]))):r for r in result["candidates"]}
    rows=[]
    for r in old["details"]:
        current=now.get(tuple(sorted((r["left"],r["right"]))))
        rows.append(dict(scenes=r["scenes"],estimated=r["expected"],angle=(r.get("angle") or {}).get("median"),
                         current=current["expected"] if current else None,
                         after=(current.get("angle") or {}).get("median") if current else None,
                         chosen=bool(current and current["chosen"])))
    return dict(hash=key,coverage=old["coverage"],repeat=old["options"]["repeat"],pairs=rows,
                repeat_basis=old["options"].get("repeat_basis","pairs"),
                settings_equal=best[1],terrain_equal=best[0])
