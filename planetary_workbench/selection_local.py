"""核对本地登记影像。文件名只用于缩小范围，复用结论来自内嵌标签和文件核验。"""
from collections import defaultdict
import hashlib
from pathlib import Path
import re

from .domain import ValidationError
from .labels import indexed_xml
from .pds4 import Observation
from .production_inputs import reference, describe_camera, check_source
from .stereo_pairs import identity, utc


def registered(store, task_id):
    # 只读取仍有活动任务引用的登记文件，不扫描用户其他目录。
    with store.connection() as db:
        rows=db.execute("""SELECT p.id,p.path,p.size,p.mtime_ns,p.metadata_signature,
            json_extract(p.metadata,'$.product_id') AS product_id,
            json_extract(p.metadata,'$.label_metadata.fields.product_id') AS label_product,
            json_extract(p.metadata,'$.label_metadata.fields.target') AS target,
            json_array_length(p.metadata,'$.label_conflicts') AS conflicts,
            MAX(tp.task_id=?) AS current
            FROM products p JOIN task_products tp ON tp.product_id=p.id
            WHERE tp.task_id NOT IN (SELECT task_id FROM deleted_tasks)
            GROUP BY p.id ORDER BY current DESC,p.path""",(task_id,)).fetchall()
    return [dict(v) for v in rows]


def _verify_workbench(service,path,ref,poll):
    """ShadowCam CUB 的 Float32 本身不足以证明已定标。核对工作台步骤回执。"""
    from .production import document, artifact
    if not path.is_relative_to(service.store.data_dir/"production") or path.parent.parent.name!="results":
        return False
    try:
        step=document(path.parent/"step.json")
        if step["kind"] not in ("calibrate","camera","ortho"):
            return False
        file=next(v for v in step["files"] if v["role"]=="product" and v["name"]==path.name)
        return artifact(path.parent,file,full=True,poll=poll)==path and file["attrs"]==ref["attrs"]
    except (ValueError,KeyError,StopIteration,OSError,ValidationError):
        return False


def _digest(path, offset, expected, poll):
    # 核对归档随数据提供的像素校验值，不能拿整文件摘要与像元摘要互比。
    if not expected:
        return False
    digest=hashlib.md5(usedforsecurity=False)
    with path.open("rb") as f:
        f.seek(offset)
        while piece:=f.read(4*1024**2):
            digest.update(piece)
            poll()
    if digest.hexdigest().lower()!=expected.lower():
        raise ValidationError("归档提供的校验值不一致")
    return True


def matches_digest(ref, offset, expected, poll, cache):
    """同一次核验只复用相同文件属性、字节范围和预期值的成功结果。"""
    if not expected:
        return False
    path=check_source(ref)
    key=(path,tuple(ref["attrs"]),offset,expected)
    if cache is None or key not in cache:
        if not _digest(path,offset,expected,poll):
            return False
        check_source(ref)
        if cache is not None:
            if len(cache)>=4096:
                del cache[next(iter(cache))]
            cache[key]=True
    return True


def verify(service, item, row, mask, mode, poll, *, digest_cache=None):
    if item["conflicts"] or str(item["target"] or "moon").lower()!="moon":
        raise ValidationError("标签存在冲突或目标天体不符")
    ref=reference(item)
    path=Path(ref["path"])
    scene=identity(row["product_id"])
    if not scene or row["instrument"]!=("ShadowCam" if scene.endswith("S") else "LROC NAC"):
        raise ValidationError("来源仪器和观测编号不符")
    if path.suffix.lower() in (".tif",".tiff"):
        if mode!="single":
            raise ValidationError("正射栅格不能作为立体或联合解算的原始相机")
        if mask.get("product_kind")=="geometry":
            raise ValidationError("球体粗投影只供估算足迹，正式正射需原片或已定标相机")
        if mask.get("product_kind")=="asp_ortho":
            raise ValidationError("外部 ASP 正射仅供估算覆盖和纹理，正式生产仍需核对原片与相机")
        if not mask.get("native_check") or mask.get("local_id")!=item["id"] or ref["attrs"]!=mask.get("local_attrs"):
            raise ValidationError("当前研究区尚未复核这份正射栅格的内嵌来源和覆盖范围")
        check_source(ref)
        return dict(ref,level="ortho",unit=mask.get("unit"),state="ready",reason="同景已配准正射影像，按本地像元复核",
                    current=bool(item["current"]),rank=5,scene=scene)
    data=describe_camera(path,declared=True)
    if identity(data["product_id"])!=scene or data["sensor"]!=("shadowcam" if scene.endswith("S") else "nac"):
        raise ValidationError("内嵌编号、左右相机或仪器与候选不符")
    if any("CORRUPTION" in v or "MISSINGDATA" in v for v in data["warnings"]):
        raise ValidationError("内嵌质量标记为数据损坏或缺失")
    a,b=utc(data["start"]),utc(row.get("observed_at"))
    if b is not None and (a is None or abs(a-b)>2):
        raise ValidationError("观测起始时间不相符")
    raw=row.get("raw_metadata") or {}
    height=raw.get("lines" if scene.endswith("S") else "image_lines")
    width=raw.get("line_samples")
    if height and int(height)!=data["lines"]:
        raise ValidationError("行数不符，可能是裁切片，不能代替整景")
    if width and int(width)!=data["samples"] and not (scene.endswith("S") and data["samples"]==3072):
        raise ValidationError("列数不符，不能确认覆盖范围一致")
    xml=indexed_xml(path,item["metadata_signature"])
    level=data["level"]
    checked=matches_digest(ref,data.get("pixel_offset",0),data.get("pixel_md5"),poll,digest_cache)
    certified=False
    if xml:
        label=Observation(xml).label(path,verified_link=True)
        fields=label["fields"]
        if identity(str(fields.get("product_id","")))!=scene or str(fields.get("target","")).upper()!="MOON":
            raise ValidationError("配套标签不是同一月球观测")
        if any(fields.get(k) not in (None,data[k]) for k in ("samples","lines")):
            raise ValidationError("配套标签的尺寸和影像不符")
        certified=(fields.get("level")=="CDR" and str(fields.get("instrument","")).upper()=="SHADOWCAM")
        checked=matches_digest(ref,0,label["pds4"].get("md5_checksum"),poll,digest_cache) or checked
    state="preprocess"
    priority={"edr":1,"cdr":2,"calibrated":3}[level]
    if level=="calibrated" and data["sensor"]=="shadowcam" and not certified:
        if _verify_workbench(service,path,ref,poll):
            checked=True
        elif path.stem.upper()==scene+"C" and not xml and data["samples"]==3072:
            return dict(ref,scene=scene,state="label",level=level,unit=data["unit"],rank=0,
                        current=bool(item["current"]),reason="同景浮点 CUB，缺少 CDR 证明，仅补配套 XML，核实后才可使用")
        else:
            raise ValidationError("无法核实 ShadowCam 定标状态，请检查原始 EDR 或配套 XML")
    if data["attached_camera"] and level=="calibrated":
        state,priority="ready",4
    reason={"edr":"原片可用，需定标和相机初始化","cdr":"定标产品可用，需转换并初始化相机",
            "calibrated":"已定标、含相机表" if state=="ready" else "已定标，需初始化相机"}[level]
    reason+=" · "+("摘要通过" if checked else "已核对内嵌标签、尺寸与文件结构，无独立像元校验值")
    check_source(ref)
    return dict(ref,scene=scene,level=level,state=state,unit=data["unit"],rank=priority,
                reason=reason,current=bool(item["current"]),sensor=data["sensor"],
                instrument=data["instrument"],attached_camera=data["attached_camera"],
                product_id=data["product_id"],label_sha256=data["label_sha256"],checksum_verified=checked)


def reconcile(service,task_id,rows,records,mode,poll=lambda:None,*,preferred=None,digest_cache=None):
    candidates=defaultdict(list)
    rejects=defaultdict(list)
    local_masks={v["meta"]["local_id"]:s for s,v in records.items() if v.get("meta",{}).get("local_id")}
    for item in registered(service.store,task_id):
        path=Path(item["path"])
        if path.suffix.lower() not in (".img",".cub",".tif",".tiff"):
            continue
        match=re.match(r"(M[0-9]{9,10}[LRS])[EC]?(?:[_\-.]|$)",path.name,re.I)
        keys={identity(str(item[k] or "")) for k in ("product_id","label_product")}
        if match:
            keys.add(match[1].upper())
        if item["id"] in local_masks:
            keys.add(local_masks[item["id"]])
        if not keys-{None} and path.suffix.lower() in (".cub",".img"):
            # 无标准文件名又未做过元数据审计的登记文件，从自身标签中恢复编号。
            poll()
            try:
                ref=reference(item)
                keys.add(identity(describe_camera(check_source(ref),declared=True)["product_id"]))
            except (ValidationError,OSError,ValueError,TypeError,KeyError,OverflowError,RuntimeError):
                continue
        for scene in sorted((keys-{None}) & rows.keys()):
            poll()
            try:
                result=verify(service,item,rows[scene],records.get(scene,{}).get("meta",{}),mode,poll,
                              digest_cache=digest_cache)
                candidates[scene].append(result)
            except (ValidationError,OSError,ValueError,TypeError,KeyError,OverflowError,RuntimeError) as exc:
                poll()  # 取消分析的请求不能被当成本地文件验证失败。
                rejects[scene].append(dict(path=str(path),reason=str(exc)[:300]))
    output={}
    for s in rows:
        # 已保存的原片仍有效时，登记相机 CUB 不应替换这份输入。
        pinned=(preferred or {}).get(s)
        hit=max(candidates[s],key=lambda it:(it["id"]==pinned,it["rank"],it["current"]),default=None)
        if not hit:
            hit=dict(scene=s,state="invalid" if rejects[s] else "download",
                     reason=rejects[s][0]["reason"] if rejects[s] else "已登记的本地目录没有可核实的同景影像")
        hit.update(available=hit["state"] in ("ready","preprocess"),alternates=len(candidates[s])-int(bool(candidates[s])),
                   rejected=rejects[s][:4])
        output[s]=hit
    return output


def link(service,task_id,files,*,select=True,revision=None):
    """只将本次核验通过的本地文件关联并勾选。保留用户先前的勾选。"""
    with service.store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        active=service.store._active_task(db,task_id)
        if revision is not None and active["revision"]!=revision:
            raise ValidationError("任务已更新，请重新核对影像")
        link_db(db,task_id,files,select=select)


def link_db(db,task_id,files,*,select=True):
    for item in files:
        check_source(item)
        product=db.execute("SELECT * FROM products WHERE id=?",(item["id"],)).fetchone()
        if not product or reference(dict(product))["attrs"]!=item["attrs"] or product["path"]!=item["path"]:
            raise ValidationError("索引已变化，请重新核对本地影像")
        db.execute("""INSERT INTO task_products(task_id,product_id,selected) VALUES(?,?,?)
            ON CONFLICT(task_id,product_id) DO UPDATE SET selected=1 WHERE excluded.selected=1""",
            (task_id,item["id"],int(select)))
