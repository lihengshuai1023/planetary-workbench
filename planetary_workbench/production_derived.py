"""Immutable downstream jobs built from registered workbench products.

A child stores the exact parent step digests, never arbitrary filenames from the
browser. It owns its outputs and does not modify the parent, even on retry.
"""
from pathlib import Path
import re
import shutil

from . import PRODUCTION_VERSION
from .auditstate import atomic_json, fingerprint
from .domain import ValidationError
from .production_inputs import check_source, reference

TERRAIN="terrain_fusion"
HEIGHT="height_check"
ORTHO="final_ortho"
DISPLAY="dom_fusion"
MODES=(TERRAIN,HEIGHT,ORTHO,DISPLAY)


def matches_region(snapshot,task):
    """Check the saved task boundary, not the grid generated from camera footprints."""
    if snapshot.get("output_scope")=="images":
        return (bool(snapshot.get("region")) and "task_region" in snapshot
                and snapshot["task_region"]==task.get("region"))
    return ("output_scope" not in snapshot and "task_region" not in snapshot
            and snapshot.get("options",{}).get("output_scope")!="images"
            and snapshot.get("region")==task.get("region"))


def same_extent(a,b):
    """An image footprint must not be silently merged with a task boundary."""
    return (a.get("region")==b.get("region") and a.get("output_scope")==b.get("output_scope")
            and (a.get("output_scope")!="images" or "task_region" in a and "task_region" in b)
            and a.get("task_region")==b.get("task_region"))


def processor(mode):
    from . import height_check, terrain_fusion, final_ortho, dom_fusion
    return {HEIGHT:height_check,TERRAIN:terrain_fusion,ORTHO:final_ortho,DISPLAY:dom_fusion}[mode]


def options(raw):
    if not isinstance(raw,dict) or raw.get("mode") not in MODES:
        raise ValidationError("请选择可用的成果处理方式")
    if not isinstance(raw.get("parent_id"),str) or not re.fullmatch("[0-9a-f]{32}",raw["parent_id"]):
        raise ValidationError("请从运行记录选择一组已核验的成果")
    if "rematch" in raw:
        from . import production_rematch
        data=dict(raw)
        change=production_rematch.settings(data.pop("rematch"),raw["mode"])
        return dict(processor(data["mode"]).settings(data),rematch=change)
    if "refresh" in raw:
        from . import production_refresh
        data=dict(raw)
        change=production_refresh.settings(data.pop("refresh"),raw["mode"])
        return dict(processor(data["mode"]).settings(data),refresh=change)
    if "rework" in raw:
        from . import production_rework
        data=dict(raw)
        change=production_rework.settings(data.pop("rework"),raw["mode"])
        return dict(processor(data["mode"]).settings(data),rework=change)
    return processor(raw["mode"]).settings(raw)


PARENTS={TERRAIN:("dem",),HEIGHT:("dem","stereo_dom",TERRAIN),ORTHO:(TERRAIN,),
         DISPLAY:("ortho","dom","stereo_dom",ORTHO)}


def parent(root,tid,rid,child_mode=TERRAIN):
    from .production import directory,read_status,snapshot_for,invalid_steps,ACTIVE
    path=directory(directory(directory(root,"production"),tid),rid)
    state=read_status(path)
    if state["status"] in ACTIVE:
        raise ValidationError("请等待上游运行结束或先暂停，再选择已完成的成果")
    snap=snapshot_for(path,state)
    if snap.get("options",{}).get("mode") not in PARENTS[child_mode]:
        raise ValidationError("上游成果类型与当前步骤不符，请重新选择")
    if "upstream" in snap and snap["options"]["mode"] not in MODES:
        raise ValidationError("上游运行存在无法识别的依赖，请核对来源")
    return path,state,snap,invalid_steps(path,state,snap)


def registered(path,report,role):
    from .production import artifact,directory
    matches=[item for item in report["files"] if item["role"]==role]
    if len(matches)!=1:
        raise ValidationError(report["label"]+" 缺少唯一的 "+role+" 文件，请重新核验上游产品")
    item=matches[0]
    filename=artifact(directory(directory(path,"results"),report["id"]),item)
    return dict(path=str(filename),id=report["id"]+"/"+role,step=report["id"],role=role,
                attrs=item["attrs"],sha256=item["sha256"],size=item["size"])


def resolve_reference(catalog,task):
    from .production_plan import _get_product
    from .raster_metadata import reference_status
    config=task.get("reference_dem")
    product=_get_product(catalog,task["id"],config["product_id"]) if config else None
    review=reference_status(task,product)
    if not review.get("preparation_ready"):
        raise ValidationError("请先在「影像处理」绑定已核验的参考 DEM。"+"，".join(review["blockers"]))
    terrain=reference(product)
    terrain["height_reference"]=config["height_reference"]
    return terrain


def freeze_parent(path,state,records,files):
    return dict(id=path.name,hash=state["hash"],revision=state["revision"],files=files,
                reports={s["id"]:fingerprint(s) for s in records})


def require_pixels(stats, title):
    """Coverage percentages are rounded. Only the underlying grid count is decisive."""
    count=stats.get("valid_pixels") if isinstance(stats,dict) else None
    area=stats.get("area_pixels") if isinstance(stats,dict) else None
    if (type(count) is not int or count<0 or
            area is not None and (type(area) is not int or count>area)):
        raise ValidationError(f"{title} 的有效格数缺失或不一致，请先核对上游成果")
    if not count:
        raise ValidationError(f"{title} 没有有效像元，请核对成图范围与上游成果")


def _verify_link(run,snapshot,link,full,poll):
    from .production import digest
    if link["id"]==run.name:
        raise ValidationError("不能把当前运行用作自身来源")
    path,state,_,invalid=parent(run.parents[2],snapshot["task_id"],link["id"],snapshot["options"]["mode"])
    current={s["id"]:s for s in state["completed"]}
    if link["hash"]!=state["hash"] or any(
            k in invalid or k not in current or fingerprint(current[k])!=v for k,v in link["reports"].items()):
        raise ValidationError("依赖的上游运行、产品或相机已变化。请重新检查方案，原运行保留")
    for rec in link["files"]:
        if rec["step"] not in link["reports"] or registered(path,current[rec["step"]],rec["role"])!=rec:
            raise ValidationError("上游成果与冻结清单不符，已停止")
        if full and digest(check_source(rec),poll)!=rec["sha256"]:
            raise ValidationError("上游文件内容有变，请核对来源 "+rec["id"])


def verify_parent(run,snapshot,*,full=False,poll=lambda:None):
    _verify_link(run,snapshot,snapshot["upstream"],full,poll)
    for link in snapshot.get("additional_parents",[]):
        _verify_link(run,snapshot,link,full,poll)
    if "rematch" in snapshot:
        from . import production_rematch
        production_rematch.verify(run,snapshot,full,poll)
    if "rework" in snapshot:
        from . import production_rework
        production_rework.verify(run,snapshot,full,poll)
    if "refresh" in snapshot:
        from . import production_refresh
        production_refresh.verify(run,snapshot,full,poll)
    if "weight_source" in snapshot:
        from . import terrain_prior
        terrain_prior.verify(run,snapshot,full,poll)
    if snapshot["options"]["mode"]==HEIGHT:
        processor(HEIGHT).verify(run,snapshot,full=full,poll=poll)
    if snapshot.get("reference"):
        check_source(snapshot["reference"])


def select_images(root,source,indices,*,with_split=False):
    from .joint_adjustment import frozen
    old=source.get("camera_solution")
    if not old:
        raise ValidationError("请先从已冻结的联合平差相机版本进行重建")
    images=[source["images"][i] for i in indices]
    if any(i.get("level")!="calibrated" or not i.get("attached_camera") for i in images):
        raise ValidationError("上游缺少原幅定标相机")
    if "components" in old:
        component=next((c for c in old["components"] if set(indices)<=set(c["indices"])),None)
        if not component:
            raise ValidationError("所选影像属于不同相机解，请在同一版内勾选并分组正射")
        old=dict(old,binding=component["binding"],network_sha256=component["network_sha256"])
    updated=frozen(root,source["task_id"],old["binding"],[i["id"] for i in images],with_split=with_split)
    if (updated["updated"]!=[old["updated"][i] for i in indices] or
        updated["network_sha256"]!=old["network_sha256"] or updated["surface"]!=old["surface"]):
        raise ValidationError("上游生产使用的相机或地形版本已发生变化，请复核后重建")
    for im in images:
        check_source(im)
        check_source(im["original"])
    return images,updated


def plan(catalog,report,task_id,raw):
    from .production_plan import _environment,RESERVE
    opts=options(raw)
    root=catalog.store.data_dir
    task=catalog.store.get_task(task_id)
    if not report.get("selected_prefix"):
        raise ValidationError("请在基础配置选择科研环境")
    path,state,source,invalid=parent(root,task_id,opts["parent_id"],opts["mode"])
    if not matches_region(source,task):
        raise ValidationError("当前研究区与上游成果不同。请恢复原研究区，或按现范围重新处理")
    scope={}
    if source.get("output_scope")=="images":
        # Keep the exact footprint from the authenticated parent even if only
        # some pairs survived. Children must never shrink the denominator.
        scope=dict(output_scope="images",task_region=source["task_region"])
        task=dict(task,region=source["region"])
    extra=processor(opts["mode"]).prepare(catalog,task,report,opts,path,state,source,invalid)
    if scope:
        caution="不能据此判断原任务研究区达标。" if scope["task_region"] else ""
        extra["warnings"].insert(0,"沿用上游影像出图范围。覆盖率和缺口仅针对该范围。"+caution)
    if opts["mode"]==TERRAIN and source.get("camera_review") and "additional_runs" not in opts:
        from .pair_evidence import freeze
        extra["selection_forecast"]=freeze(source,state,invalid,extra["groups"])
    if "rematch" in opts:
        from . import production_rematch
        production_rematch.prepare(root,task,opts,extra,prefix=report["selected_prefix"],catalog=catalog)
    if "rework" in opts:
        from . import production_rework
        production_rework.prepare(root,task,opts,extra,prefix=report["selected_prefix"])
    minimum=extra.pop("estimate")+RESERVE
    snapshot=dict(schema=1,version=PRODUCTION_VERSION,task_id=task_id,task_name=task["name"],
                  revision=task["revision"],region=task["region"],options=opts,**scope,**extra)
    snapshot["steps"]=steps(snapshot)
    blockers=[]
    snapshot["environment"]=_environment(report,snapshot["steps"],snapshot["images"],opts["mode"],
                                          snapshot["warnings"],blockers)
    if "refresh" in opts:
        from . import production_refresh
        production_refresh.prepare(root,source,snapshot)
        minimum+=sum(f["size"] for f in snapshot["refresh"]["source"]["files"])
    free=shutil.disk_usage(root).free
    if free<minimum:
        blockers.append("工作目录可用空间不足，请先清理无用数据或缩小范围")
    snapshot["budget"]=dict(estimated_bytes=minimum,lro_bytes=0,threads=2,reserve_bytes=RESERVE)
    return dict(snapshot=snapshot,hash=fingerprint(snapshot),free_bytes=free,
                blockers=blockers,runnable=not blockers)


def steps(snapshot):
    if "rematch" in snapshot:
        from . import production_rematch
        return production_rematch.steps(snapshot)
    if "rework" in snapshot:
        if "rework" not in snapshot["options"]:
            raise ValidationError("局部返工设置与快照不一致")
        if snapshot["options"]["mode"]==TERRAIN:
            label="沿用立体支撑与局部补缺"
            if "conflict_edit" in snapshot["rework"]:
                label="核实冲突依据与更新最终地形"
            return [dict(id="merged",kind="dem",label=label,tools=["python"],index=None,dependencies=[])]
    return processor(snapshot["options"]["mode"]).steps(snapshot)


def prepare(ctx):
    verify_parent(ctx.run,ctx.plan,full=True,poll=ctx.poll)
    projection=ctx.plan.get("rematch",{}).get("projection")
    if projection:
        ref=projection["reference"]
        same=[item for item in ctx.sources if item["id"]==ref["id"]]
        if same and same!=[ref]:
            raise ValidationError("预投影参考地形与同名输入版本不一致")
        if not same:
            ctx.sources.append(ref)
    ctx.state["input_hashes"]["upstream"]=fingerprint(ctx.plan["upstream"])
    if "additional_parents" in ctx.plan:
        ctx.state["input_hashes"]["additional_parents"]=fingerprint(ctx.plan["additional_parents"])
    if "weight_source" in ctx.plan:
        ctx.state["input_hashes"]["weight_source"]=fingerprint(ctx.plan["weight_source"])
    for key in ("rework","refresh","rematch"):
        if key in ctx.plan:
            ctx.state["input_hashes"]["base_version"]=fingerprint(ctx.plan[key])


def reuse_step(ctx,link):
    """Keep original TIFF metadata and require each copied file's frozen digest."""
    from .production import directory,document
    step=ctx.step["id"]
    root=directory(directory(directory(ctx.run.parent,link["id"]),"results"),step)
    record=document(root/"step.json")
    if fingerprint(record)!=link["reports"][step]:
        raise ValidationError("原版支撑记录有变")
    for f in record["files"]:
        ctx.copy(root/f["name"],f["name"],f["sha256"])
        ctx.deliver(f["name"],f["name"],f["role"])
    return dict(record["result"],reused_from=link["id"])


def execute(ctx):
    verify_parent(ctx.run,ctx.plan)
    if "refresh" in ctx.plan:
        from . import production_refresh
        production_refresh.check_scripts(ctx.plan)
    if ctx.opts["mode"]==ORTHO:
        result=processor(ORTHO).execute(ctx)
        if "refresh" in ctx.plan and ctx.step["kind"]=="ortho":
            result=production_refresh.audit_projection(ctx,result)
        verify_parent(ctx.run,ctx.plan)
        return result
    if "rematch" in ctx.plan:
        from . import production_rematch
        result=production_rematch.execute(ctx)
        if result is not None:
            verify_parent(ctx.run,ctx.plan)
            return result
    if "weight_source" in ctx.plan and "rematch" not in ctx.plan and ctx.step["kind"]=="terrain_pair":
        result=reuse_step(ctx,ctx.plan["weight_source"]["source"])
        verify_parent(ctx.run,ctx.plan)
        return result
    paths={i["id"]:str(check_source(i)) for i in ctx.plan["upstream"]["files"]}
    for link in ctx.plan.get("additional_parents",[]):
        paths.update({link["id"]+"/"+i["id"]:str(check_source(i)) for i in link["files"]})
    req,script=processor(ctx.opts["mode"]).request(ctx,paths)
    if "rematch" in ctx.plan:
        script=production_rematch.amend(ctx,req)
    if "rework" in ctx.plan:
        from . import production_rework
        req["rework"]=production_rework.request(ctx)
    if "refresh" in ctx.plan:
        req["refresh"]=production_refresh.request(ctx)
    req.update(run_id=ctx.run.name,grid=ctx.grid,options=ctx.opts,kind=ctx.step["kind"])
    if ctx.step["kind"] in ("dem","dom_fusion"):
        from .production_targets import support_goal
        req.update(support_goal(ctx.plan))
    atomic_json(ctx.work/"request.json",req)
    ctx.child_env.update(GDAL_PAM_ENABLED="NO",PROJ_NETWORK="OFF",OPENBLAS_NUM_THREADS="1",
                         OMP_NUM_THREADS="1",GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR")
    ctx.command("python","-I","-B",str(Path(__file__).with_name(script)))
    from .production import document
    record=document(ctx.work/"result.json")
    verify_parent(ctx.run,ctx.plan)
    for name,role in record.pop("files"):
        if not re.fullmatch(r"[a-zA-Z0-9_-]+\.(?:tif|csv|png)",name):
            raise ValidationError("成果文件名不符合本次处理约定")
        ctx.deliver(name,name,role)
    return record

