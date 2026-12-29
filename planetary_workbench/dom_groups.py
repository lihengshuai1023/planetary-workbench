"""Keep the source run explicit when several final-ortho jobs share one terrain."""
import re

from . import production_derived as derived
from .domain import ValidationError


def validate(opts):
    extra=opts.get("ortho_runs",[])
    ids=opts.get("ortho_ids")
    if not isinstance(extra,list) or len(extra)>31 or "ortho_runs" in opts and not extra:
        raise ValidationError("可追加 1–31 组同一地形上的最终正射")
    seen=set()
    for r in extra:
        if (not isinstance(r,dict) or set(r)!={"id","hash"} or
                not isinstance(r["id"],str) or not re.fullmatch("[a-f0-9]{32}",r["id"]) or
                not isinstance(r["hash"],str) or not re.fullmatch("[a-f0-9]{64}",r["hash"]) or
                r["id"] in seen or r["id"]==opts["parent_id"]):
            raise ValidationError("正射来源重复或版本不完整，请重新选择")
        seen.add(r["id"])
    if (not isinstance(ids,list) or not 1<=len(ids)<=64 or not all(
            isinstance(k,str) and re.fullmatch("(?:[a-f0-9]{32}:)?ortho-[0-9]{1,3}",k) for k in ids)
            or len(ids)!=len(set(ids)) or {k.partition(":")[0] for k in ids if ":" in k}!=seen
            or all(":" in k for k in ids)):
        raise ValidationError("请选择 1–64 份不同的正射，当前运行和每个追加组均需勾选至少一景")


def common(source):
    """Different processing tile sizes may describe exactly the same grid."""
    binding=(source.get("camera_solution") or {}).get("binding")
    if source["options"]["mode"]!=derived.ORTHO or not binding or not binding.get("id"):
        raise ValidationError("融合需要带有已核验相机版本的最终正射")
    terrain=source["upstream"]
    role=source["options"]["surface"]
    files=[f for f in terrain["files"] if f["step"]=="merged" and f["role"]==role]
    if (len(files)!=1 or not files[0].get("sha256") or not terrain.get("reports",{}).get("merged")
            or source["options"].get("parent_id",terrain["id"])!=terrain["id"]
            or role not in ("product","stereo")):
        raise ValidationError("最终正射缺少对应的地形摘要，请从同一融合版本重新正射")
    # A null task_region is an explicitly unbounded task. Missing scope fields
    # on older runs mean the saved region itself was the requested area.
    scope={}
    if source.get("output_scope")=="images":
        if not source.get("region") or "task_region" not in source or source["grids"]["output"].get("partition_scope"):
            raise ValidationError("最终正射的影像出图范围记录不完整或与分区冲突，请核对原组")
        scope=dict(output_scope="images",task_region=source["task_region"])
    elif "output_scope" in source or "task_region" in source or source["options"].get("output_scope")=="images":
        raise ValidationError("最终正射的出图范围记录不一致，请核对原组")
    return dict(parent=terrain["id"],hash=terrain["hash"],report=terrain["reports"]["merged"],
                role=role,sha256=files[0]["sha256"],region=source["region"],targets=source.get("targets"),
                grid={k:v for k,v in source["grids"]["output"].items() if k!="tiling"},**scope)


def check_ortho(image,result,binding,ref):
    """A single final-ortho run needs the same lineage checks as an appended run."""
    name=image["product_id"]
    derived.require_pixels(result.get("raster"),name)
    if result.get("camera_binding")!=binding or result.get("terrain_sha256")!=ref["sha256"]:
        raise ValidationError(f"{name} 的地形或相机版本与最终正射记录不符，请按原组重新正射")


def candidates(snap,state,ref,*,with_reports=False):
    """Use identical eligibility rules in the task overview and the input picker.

    This reads reports only. The selected files are verified again in prepare().
    """
    indices={s["id"]:s["index"] for s in snap["steps"] if s["kind"]=="ortho"}
    binding=snap["camera_solution"]["binding"]
    for step in state["completed"]:
        if step["id"] not in indices:
            continue
        image=snap["images"][indices[step["id"]]]
        r=step["result"]
        strip=(image["sensor"],image.get("observation"),image.get("instrument"))
        if not all(strip) or r.get("unit")!=image["unit"]:
            continue
        try:
            check_ortho(image,r,binding,ref)
        except ValidationError:
            continue
        item=dict(step=step["id"],name=image["product_id"],sensor=image["sensor"],
                  unit=image["unit"],sun=bool(((r.get("terrain_support") or {}).get("solar") or {}).get("positions")))
        if with_reports:
            item["report"]=derived.fingerprint(step)
        yield strip,item


def cohort(snap,state):
    from .auditstate import fingerprint
    ref=common(snap)
    return fingerprint(ref),{key for key,_ in candidates(snap,state,ref)}


def catalog(service,tid,rid):
    """Fast candidate list only. Preparing the plan reopens and verifies all selected records."""
    from . import production
    task=service.store.get_task(tid)
    path=service.production._run(tid,rid)
    source=production.snapshot_for(path,production.read_status(path))
    if not derived.matches_region(source,task):
        raise ValidationError("任务研究区已变化，请核对原正射的出图范围")
    ref=common(source)
    other=[]
    for folder in path.parent.iterdir():
        if (folder==path or not re.fullmatch("[a-f0-9]{32}",folder.name) or
                folder.is_symlink() or not folder.is_dir()):
            continue
        try:
            state=production.document(folder/"state.json")
            if state["status"] in production.ACTIVE:
                continue
            snap=production.snapshot_for(folder,state)
            if snap["options"]["mode"]!=derived.ORTHO or common(snap)!=ref:
                continue
            items=[item for _,item in candidates(snap,state,ref,with_reports=True)]
            if items:
                other.append(dict(id=folder.name,hash=state["hash"],created=state["created_at"],items=items,
                                  camera=snap["camera_solution"]["binding"]["id"]))
        except (ValueError,KeyError,OSError,AttributeError,IndexError,TypeError):
            continue
    return sorted(other,key=lambda r:r["created"],reverse=True)


def prepare(catalog,task,report,opts,path,state,source,invalid):
    from . import dom_fusion
    from .production import digest
    from pathlib import Path
    ref=common(source)
    if ref["region"]!=task.get("region"):
        raise ValidationError("原始正射的出图范围已变化")
    groups=[(path,state,source,invalid)]
    for item in opts["ortho_runs"]:
        branch=derived.parent(catalog.store.data_dir,task["id"],item["id"],derived.DISPLAY)
        if branch[1]["hash"]!=item["hash"] or common(branch[2])!=ref:
            raise ValidationError("追加的正射版本、地形、格网或生产目标不同，请选用同一最终地形和输出范围")
        groups.append(branch)
    local={k:v for k,v in opts.items() if k not in ("ortho_runs","refresh","rework")}
    # Collect immutable inputs independently. Joint blend, rules and support
    # requirements are assessed once, on the combined scene list.
    parents=[]
    scenes={}
    seen=set()
    bindings=[]
    for n,(folder,history,snap,bad) in enumerate(groups):
        rid=folder.name
        prefix=rid+":" if n else ""
        keys=[k[len(prefix):] for k in opts["ortho_ids"] if (k.startswith(prefix) if n else ":" not in k)]
        part=dom_fusion.collect(dict(local,ortho_ids=keys),folder,history,snap,bad)
        parents.append(part["upstream"])
        binding=part["binding"]
        bindings.append(binding)
        indices={s["id"]:s["index"] for s in snap["steps"] if s["kind"]=="ortho"}
        for scene in part["scenes"]:
            step=scene["step"]
            image=snap["images"][indices[step]]
            key=(scene["sensor"],scene["observation"],image.get("instrument"))
            if not key[2] or key in seen:
                raise ValidationError(f"{scene['product']} 缺少相机身份或重复使用同一条带，请只保留一份正射")
            seen.add(key)
            named=prefix+step
            files={k:(rid+"/" if n else "")+v for k,v in scene["files"].items()}
            scenes[named]=dict(scene,step=named,source_run=rid,source_step=step,files=files,camera_id=binding["id"])
    shared=bindings[0] if all(b==bindings[0] for b in bindings) else None
    data=dom_fusion.compose(opts,source,dict(upstream=parents[0],binding=shared,
                            scenes=[scenes[k] for k in opts["ortho_ids"]]))
    data.update(additional_parents=parents[1:],ortho_bindings=bindings)
    data["algorithm"]["dom_groups.py"]=digest(Path(__file__))
    data["warnings"].insert(0,f"合用 {len(groups)} 组最终正射 · 同一地形 {ref['parent'][:8]}。"
                              "逐景保留相机版本，在重叠区检查相对配准。不同单位分开输出。")
    return data


def origin(snapshot,scene):
    """Resolve only a scene frozen into the snapshot, without interpreting a user path."""
    primary=snapshot["upstream"]
    rid=scene.get("source_run",primary["id"])
    link=next((r for r in [primary,*snapshot.get("additional_parents",[])] if r["id"]==rid),None)
    step=scene.get("source_step",scene["step"])
    if link is None or scene["step"]!=("" if rid==primary["id"] else rid+":")+step:
        raise ValidationError("原正射组或步骤与当前来源不一致")
    key=scene["files"]["product"]
    if "source_run" in scene and key!=("" if rid==primary["id"] else rid+"/")+step+"/product":
        raise ValidationError("原正射影像与来源标识不一致")
    return link,step
