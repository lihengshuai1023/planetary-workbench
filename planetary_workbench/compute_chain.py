"""Validated links between existing frozen production runs.

Each link resolves its source only when that run is complete. No paths,
final holdout groups or mutable commands can be supplied by the browser.
"""
import math
import os
from pathlib import Path

from . import compute_engine as engine,compute_resources as res,compute_queue as queue
from . import production,production_derived as derived
from . import terrain_fusion,final_ortho,dom_fusion
from .archive_files import attrs
from .auditstate import fingerprint
from .domain import ValidationError,ConflictError
from .production_grid import make_grid

DEM,ORTHO,DOM=derived.TERRAIN,derived.ORTHO,derived.DISPLAY
LABELS={DEM:"DEM 质检与融合",ORTHO:"最终地形正射",DOM:"DOM 择优融合"}
FUSION=("terrain_model.py","terrain_raster.py","terrain_fusion.py","terrain_merge.py",
        "production_raster.py","coverage_metrics.py")
SCRIPTS=sorted(set(FUSION+final_ortho.SCRIPTS+dom_fusion.SCRIPTS+
                ("production_derived.py","compute_chain.py","production_grid.py","production_targets.py")))
FUSION_FIELDS=("min_angle","min_points","maximum_ray_error","maximum_lr","maximum_sigma",
               "pixel_sigma","position_sigma","align","conflict_m","max_bias_m","edge_pixels")
ORTHO_FIELDS=("surface","resolution_m","tile_size","trace_m")
DISPLAY_FIELDS=("blend","balance","fallback","max_shift_px","favour_texture","feather_px","seam_cost")


def choices(plan):
    opts=plan["options"]
    if "trial" in opts:
        return []
    mode=opts["mode"]
    if mode=="dem" and opts.get("pairs") and plan.get("camera_solution"):
        return [DEM,ORTHO,DOM]
    if mode==DEM and plan.get("camera_solution") and not plan["camera_solution"].get("components"):
        return [ORTHO,DOM]
    if mode in ("ortho","dom","stereo_dom",ORTHO):
        return [DOM]
    return []


def stamp(service,stages,*,trace=False):
    report=service.dependencies.report()
    if not report.get("selected_prefix"):
        raise ValidationError("接续生产需要可用的基础配置")
    base=Path(report["selected_prefix"])
    inputs=["python"]
    if ORTHO in stages:
        inputs+=["mapproject_single","campt"]
    tools={}
    for name in inputs:
        f=base/"bin"/name
        if not f.is_file():
            raise ValidationError(f"后续步骤缺少 {name}，请先检查基础配置")
        if not os.access(f,os.X_OK):
            raise ValidationError(f"后续步骤无法执行 {name}，请检查文件权限")
        tools[name]=attrs(f.stat())
    geometry=None
    if DEM in stages or trace:
        # Same native camera dependencies used by terrain_fusion and by
        # final_ortho only when terrain or sunlight tracing is enabled.
        from . import height_native
        geometry=height_native.describe(report)
    return fingerprint(dict(root=str(base),tools=tools,
               geometry=geometry,
               packages={x["name"]:x.get("version") for x in report.get("packages",[])},
               data=next((a["path"] for a in report.get("auxiliary",[]) if a["name"]=="ISISDATA"),None),
               scripts={name:production.digest(Path(__file__).with_name(name)) for name in SCRIPTS}))


def validate_stage(stage):
    engine.validate_keys(stage,"mode settings")
    mode=stage["mode"]
    settings=stage["settings"]
    fake=dict(mode=mode,parent_id="1"*32)
    if mode==DEM:
        engine.validate_keys(settings," ".join(FUSION_FIELDS))
        terrain_fusion.settings({**fake,**settings,"pair_ids":["0"*16]})
    elif mode==ORTHO:
        optional=["sun_m"] if isinstance(settings,dict) and "sun_m" in settings else []
        engine.validate_keys(settings," ".join([*ORTHO_FIELDS,*optional]))
        final_ortho.settings({**fake,**settings,"image_ids":["scene"]})
    elif mode==DOM:
        optional=[k for k in ("transition","halo_guard","seam_tone","protect_peaks","seam_pairs","sun_guided","guard_edges","source_review") if isinstance(settings,dict) and k in settings]
        engine.validate_keys(settings," ".join([*DISPLAY_FIELDS,*optional]))
        dom_fusion.settings({**fake,**settings,"ortho_ids":["ortho-1"]})
    else:
        raise ValidationError("不支持该接续步骤")
    return dict(mode=mode,settings=dict(settings))


def template(snap):
    modes=choices(snap)
    if not modes:
        raise ValidationError("本方案没有可自动接续的后续步骤")
    goal=snap.get("targets",{}).get("settings",{}) if snap.get("targets") else {}
    dem=snap["grids"]["output"]
    step=goal.get("dom_m",dem["resolution_m"])
    params={DEM:{k:terrain_fusion.DEFAULTS[k] for k in FUSION_FIELDS},
            ORTHO:dict(surface="stereo",resolution_m=step,tile_size=1024,trace_m=0,sun_m=0),
            DOM:{**{k:dom_fusion.DEFAULTS[k] for k in DISPLAY_FIELDS},'transition':False,'halo_guard':False,'seam_tone':False,'protect_peaks':False,'seam_pairs':False,'sun_guided':False,'guard_edges':False,'source_review':False}}
    params[DEM]["min_points"]=1
    if ORTHO in modes and dem.get("tiling"):
        from .production_grid import inherited_edge
        try:
            params[ORTHO]["tile_size"]=inherited_edge(snap["region"],dem,step)
        except ValidationError:
            # 用户可能只接续到地形融合，不能因初始正射格距超限挡住这一阶段。
            # 接续到正射时 freeze 按用户实际设置重新检查格网。
            params[ORTHO]["tile_size"]=8192
    # Carry forward this survey's geometric model only when the whole
    # uncertainty model is representable by the terrain screener.
    survey=(snap.get("camera_review") or {}).get("options") or {}
    if DEM in modes and survey:
        p=params[DEM]
        p["min_angle"]=survey.get("min_angle",p["min_angle"])
        pixel,position=survey.get("pixel_sigma"),survey.get("position_sigma")
        if (pixel is not None and position is not None and .001<=pixel<=25 and 0<=position<=1000):
            p.update(pixel_sigma=pixel,position_sigma=position,maximum_sigma=survey.get("rmse"))
    return dict(coverage=0.,stages=[dict(mode=m,settings=params[m]) for m in modes])


def freeze(svc,snap,recipe):
    engine.validate_keys(recipe,"stages coverage pause_before" if isinstance(recipe,dict) and "pause_before" in recipe else "stages coverage")
    seq,coverage=recipe["stages"],recipe["coverage"]
    if (not isinstance(seq,list) or not 1<=len(seq)<=3 or type(coverage) not in (int,float)
            or not 0<=coverage<=100):
        raise ValidationError("请选择接续到哪一步，并填写 0–100 的最低覆盖率")
    stages=[]
    for stage in seq:
        # Resolve the UI's request only against the server's frozen grid.
        # The approval and downstream payload always contain a concrete size.
        if isinstance(stage,dict) and stage.get("mode")==ORTHO:
            params=stage.get("settings")
            if isinstance(params,dict) and params.get("tile_size")=="parent":
                from .production_grid import inherited_edge
                edge=inherited_edge(snap["region"],snap["grids"]["output"],params.get("resolution_m"))
                stage=dict(stage,settings=dict(params,tile_size=edge))
        stages.append(validate_stage(stage))
    modes=[s["mode"] for s in stages]
    if modes!=choices(snap)[:len(stages)]:
        raise ValidationError("接续顺序或来源不匹配，请从当前生产方案重新设置")
    stops=recipe.get("pause_before",[])
    if not isinstance(stops,list) or any(m not in modes for m in stops) or len(set(stops))!=len(stops):
        raise ValidationError("请在本次接续步骤中选择需要人工复核的环节")
    g=snap["grids"]["output"]
    count=len(snap["images"])
    if not 1<=count<=64:
        raise ValidationError("自动接续支持 1–64 景，请在运行记录中分批选择")
    settings={x["mode"]:x["settings"] for x in stages}
    if ORTHO in modes:
        proj=settings[ORTHO]
        if proj["trace_m"]>512*g["resolution_m"]:
            raise ValidationError(f"本版地形的遮挡检查距离应在 {512*g['resolution_m']:g} m 内")
        sun=proj.get("sun_m",0)
        if sun and not g["resolution_m"]<=sun<=512*g["resolution_m"]:
            raise ValidationError(f"太阳方向的检查距离请填 {g['resolution_m']:g}–{min(20000,512*g['resolution_m']):g} 米，或填 0 关闭")
        output=make_grid(snap["region"],proj["resolution_m"],kind="output",tile_size=proj["tile_size"],
                         partition_scope=g.get("partition_scope"))
        if output["proj"]!=g["proj"]:
            raise ValidationError("接续后的正射网格投影与原地形不一致")
        if proj["surface"]=="product" and DEM in modes:
            # Automated pair screening never introduces extra fill decisions.
            proj["surface"]="stereo"
    else:
        output=g
    if DOM in modes and settings[DOM].get("seam_pairs") and count<2:
        raise ValidationError("接缝两景复核至少需要两景正射，请关闭复核或调整输入")
    if DOM in modes and settings[DOM].get("sun_guided"):
        source=settings.get(ORTHO,snap["options"])
        if not source.get("sun_m"):
            raise ValidationError("光照择优需要先在正射步骤设置大于 0 的太阳方向检查距离，或取消光照择优")
    n=g["height"]*g["width"]
    pixels=output["height"]*output["width"]
    volume=sum(im["size"] for im in snap["images"])
    disk=0
    if DEM in modes:
        disk+=n*(36*len(snap["options"]["pairs"])+212)+volume
    if ORTHO in modes:
        disk+=2*volume+sum(im["samples"]*im["lines"]*4 for im in snap["images"])+n*36+pixels*(12*count+36)
    if ORTHO in modes and settings[ORTHO].get("sun_m"):
        disk+=n*8+pixels*10*count+count*65536
    if DOM in modes:
        disk+=pixels*(106+count*14+(15 if settings[DOM].get("transition") else 0)+(11 if settings[DOM].get("halo_guard") else 6 if settings[DOM].get("seam_tone") else 0)
                      +(25 if settings[DOM].get("seam_pairs") else 0)+(6 if settings[DOM].get("sun_guided") else 0)
                      +(16 if settings[DOM].get("source_review") else 0))+256*res.MIB
    trace=ORTHO in modes and bool(settings[ORTHO]["trace_m"] or settings[ORTHO].get("sun_m"))
    return dict(stages=stages,coverage=coverage,initial_modes=modes,trace=trace,stamp=stamp(svc,modes,trace=trace),
                pause_before=[m for m in modes if m in stops],
                estimated_mib=math.ceil(disk/res.MIB),image_count=count,
                output_shape=[output["width"],output["height"]])


def configure(q,tid,op,body):
    fields={"chain_defaults":"id","chain_check":"id recipe",
            "chain_save":"id recipe hash","chain_clear":"id"}[op]
    if op!="chain_defaults" and isinstance(body,dict) and "prior" in body:
        fields+=" prior"
    engine.validate_keys(body,fields)
    with q.store.connection() as db:
        q.store._active_task(db,tid)
        job=queue.checked(db,queue.entry(db,body["id"],True),tid)
    if job["status"]!="held" or job["engine"]!="production":
        raise ConflictError("仅能为待启动的影像处理设置接续流程")
    prior=queue.public(job).get("chain_approval")
    if op!="chain_defaults" and body.get("prior")!=prior:
        raise ConflictError("接续设置已变化，请关闭后重新打开，核对复核步骤。")
    if op=="chain_clear":
        frozen=None
    else:
        plan=q.svc.production.plan(tid,job["payload"]["options"])
        if job["info"]["token"]!=plan["hash"] or not plan["runnable"]:
            raise ConflictError("原方案已变化或无法运行，请回到对应页面重新检查")
        snap=plan["snapshot"]
        if op=="chain_defaults":
            result=dict(defaults=template(snap),current=job.get("chain"),prior=prior,
                        targets=snap.get("targets"),
                        follow_tiles=bool(snap["grids"]["output"].get("tiling")))
            if snap.get("camera_change"):
                from . import camera_recipes, camera_change
                try:
                    result["previous"]=camera_recipes.previous(q.svc.store.data_dir,tid,snap)
                except camera_change.WARN:
                    result["previous"]=dict(items=[],note="原运行记录不完整，请按当前方案设置后续步骤。")
            return result
        frozen=freeze(q.svc,snap,body["recipe"])
        token=fingerprint([job["id"],plan["hash"],frozen,prior])
        if op=="chain_check":
            return dict(hash=token,recipe=frozen,labels=[LABELS[m] for m in frozen["initial_modes"]])
        if token!=body["hash"]:
            raise ConflictError("后续步骤、输入或软件已变化，请重新检查接续参数")
    with q.write() as db:
        row=queue.entry(db,job["id"])
        if (row["status"]!="held" or row["updated_at"]!=job["updated_at"] or
                queue.public(row).get("chain_approval")!=queue.public(job).get("chain_approval")):
            raise ConflictError("该项已开始调度或设置已变化，请刷新队列")
        queue.save(db,row,chain=frozen)
        return queue.public(row)


def _require_coverage(result,minimum):
    pure=result.get("fusion",{}).get("stereo",{})
    valid,area=pure.get("valid_pixels",0),pure.get("area_pixels")
    if type(valid) is not int or valid<0 or (area is not None and
            (type(area) is not int or area<1 or valid>area)):
        raise ValidationError("纯立体覆盖的有效格数或区域格数异常，请先核对上游 DEM 报告")
    if not valid:
        raise ValidationError("没有有效的纯立体格，无法接续正射。请核对像对和成果地图，补缺不计入。")
    # New reports retain counts. Only older reports need the rounded percentage.
    actual=100*valid/area if area else pure.get("coverage_percent")
    if type(actual) not in (int,float) or not 0<=actual<=100:
        raise ValidationError("缺少可信的纯立体覆盖率，请先核对上游 DEM 报告")
    if actual>=minimum:
        return
    count=f"（{valid}/{area} 格）" if area else ""
    total=result.get("raster",{})
    extra=""
    if (area and total.get("area_pixels")==area and type(total.get("valid_pixels")) is int
            and valid<total["valid_pixels"]<=area):
        extra=f'最终有效 {total["valid_pixels"]} 格。'
    # A rounded percentage can display exactly the minimum even when the raw count falls short.
    rate=f"{actual:.8f}".rstrip("0").rstrip(".")
    if float(rate)>=minimum:
        rate=str(actual)
    raise ValidationError(f"纯立体覆盖 {rate}%{count}，低于门槛 {minimum}%。"
                          f"{extra}补缺不计入门槛，请在成果地图核对缺口。")


def connect(snap,state,stage,coverage):
    """Resolve only reviewed, successfully published outputs of this exact run."""
    if state["status"]!="succeeded":
        raise ValidationError("上游尚未全部成功，先核对失败项和备用像对")
    spec=validate_stage(stage)
    kind=spec["mode"]
    if not choices(snap) or kind!=choices(snap)[0]:
        raise ValidationError("实际成果与接续顺序不一致")
    opts=dict(spec["settings"],mode=kind,parent_id=state["id"])
    if kind==DEM:
        from .production_pairs import status
        rows=status(snap,state,{})
        if not rows or any(p["status"] not in ("succeeded","standby") for p in rows):
            raise ValidationError("原像对组仍有未完成、失效或失败的分支")
        ids=[p["id"] for p in rows if p["status"]=="succeeded"]
        if not ids:
            raise ValidationError("没有通过上游核对的像对")
        opts["pair_ids"]=ids
    elif kind==ORTHO:
        from .production_targets import require_stereo
        require_stereo(snap,state["completed"])
        record=next((s for s in state["completed"] if s["id"]=="merged"),None)
        _require_coverage((record or {}).get("result",{}),coverage)
        opts.update(image_ids=[i["id"] for i in snap["images"]])
    elif kind==DOM:
        steps=snap.get("steps",[])
        if (not isinstance(steps,list) or
                any(not isinstance(s,dict) or not s.get("kind") or not isinstance(s.get("id"),str)
                    for s in steps+state["completed"])):
            raise ValidationError("正射步骤记录不完整，请先核对原方案和运行记录")
        orthos=[s for s in state["completed"] if s["kind"]=="ortho"]
        # Only planned orthos are required. Pair branches can legitimately
        # remain on standby and are handled separately by production_pairs.
        ids=[s["id"] for s in orthos]
        if len(ids)!=len(set(ids)) or ("steps" in snap and [s["id"] for s in steps if s["kind"]=="ortho"]!=ids):
            raise ValidationError("上游正射成果与原方案不一致，请先在运行记录核对缺项")
        counts=[s.get("result",{}).get("raster",{}).get("valid_pixels") for s in orthos]
        if not orthos or any(type(n) is not int or n<=0 for n in counts):
            raise ValidationError("部分正射无有效格，请在原运行核对地形和影像范围")
        opts["ortho_ids"]=ids
    return opts


def prepare_child(q,job):
    """Resolve outside the database lock. A cancel or another claim wins at commit."""
    tid=job["task_id"]
    chain=job["chain"]
    src,state=engine._bound_state(q.svc,job,read_only=True)
    snap=production.snapshot_for(src,state)
    if (state["status"]!="succeeded" or snap["revision"]!=job["info"]["revision"] or
            snap["revision"]!=q.store.get_task(tid)["revision"]):
        raise ConflictError("任务或来源版本已变，请从原运行记录重新选择成果")
    if not engine.complete_production(snap,state,job["info"]["steps"]):
        raise ValidationError("上游步骤、失败分支或备用像对记录与方案不符，已停止接续。请核对原运行。")
    if production.invalid_steps(src,state,snap):
        raise ValidationError("上游存在失效步骤，先核对成果文件")
    if stamp(q.svc,chain["initial_modes"],trace=chain.get("trace",False))!=chain["stamp"]:
        raise ConflictError("自动接续所用程序或科研环境已变化")
    stage,*tail=chain["stages"]
    opts=connect(snap,state,stage,chain["coverage"])
    proposal=q.svc.production.plan(tid,opts)
    _verify_child(snap,state,opts,proposal["snapshot"])
    host=res.capacity(q.root)
    payload=dict(options=opts,hash=proposal["hash"])
    info=engine.preview(q.svc,tid,"production",payload,host,reserve=True)
    # Planning may take long enough for the run to be taken over, or the
    # workbench environment to change. Do not authorize the new inputs.
    _,latest=engine._bound_state(q.svc,job,read_only=True)
    if (any(latest.get(k)!=state.get(k) for k in ("status","revision","count","completed","standby",
            "branch_errors","pending_errors","input_hashes","backup_decisions","backup_spatial"))
            or stamp(q.svc,chain["initial_modes"],trace=chain.get("trace",False))!=chain["stamp"]):
        raise ConflictError("核对期间上游成果或科研环境已变化，请重新核对")
    extra=dict(precursor=job["id"],root=job.get("root",job["id"]),
               chain=dict(chain,stages=tail) if tail else None)
    return info,payload,extra


def _verify_child(snap,state,opts,child):
    parent=child["upstream"]
    if child["revision"]!=snap["revision"]:
        raise ConflictError("核对期间任务版本已变化，请从原运行记录重新选择成果")
    if (not derived.same_extent(snap,child) or
            snap["grids"]["output"].get("partition_scope")!=child["grids"]["output"].get("partition_scope")):
        raise ConflictError("接续的出图范围与上游不符，请核对影像范围、研究区及选定分区")
    if (parent["id"]!=state["id"] or parent["hash"]!=state["hash"] or
            parent.get("revision")!=state["revision"] or child["options"]!=derived.options(opts)):
        raise ValidationError("接续的上游标识不一致")
    # A subset of authentic reports can still silently omit a completed pair
    # or strip. Compare the whole set, excluding unused backup branches.
    kind=opts["mode"]
    if kind==DEM:
        wanted={key for s in snap["steps"] if s["kind"]=="dem" and s["pair"]["id"] in opts["pair_ids"]
                for key in (s["id"],s["dependencies"][0])}
        membership=[g["id"] for g in child["groups"]]==opts["pair_ids"] and len(wanted)==2*len(opts["pair_ids"])
    elif kind==ORTHO:
        wanted={"merged"}
        membership=[im["id"] for im in child["images"]]==opts["image_ids"]
    else:
        wanted=set(opts["ortho_ids"])
        membership=[scene["step"] for scene in child["scenes"]]==opts["ortho_ids"]
    reports={s["id"]:fingerprint(s) for s in state["completed"] if s["id"] in wanted}
    if not membership or set(reports)!=wanted or reports!=parent["reports"]:
        raise ConflictError("上游像对、影像或成果记录不完整或已变化，请重新核对")
    prev=snap.get("binding") or (snap.get("camera_solution") or {}).get("binding")
    current=child.get("binding") or (child.get("camera_solution") or {}).get("binding")
    if current!=prev:
        raise ValidationError("接续不允许更换相机改正版本")


def _current_link(db,job):
    try:
        live=queue.entry(db,job["id"])
    except ValidationError:
        return None  # Cancelled and removed while the plan was being prepared.
    if (live["status"]=="linking" and live["updated_at"]==job["updated_at"]
            and not live.get("request") and not live.get("successor")):
        return live


def advance(q,job):
    try:
        with q.store.connection() as db:
            if not _current_link(db,job):
                return
        info,payload,extra=prepare_child(q,job)
        with q.write() as db:
            live=_current_link(db,job)
            if not live:
                return
            if q.store._active_task(db,job["task_id"])["revision"]!=info["revision"]:
                raise ConflictError("接续前任务版本发生变化")
            child=queue.create(db,job["task_id"],info,payload,info["minimum"],live["priority"],extra=extra)
            review=info["mode"] in live["chain"].get("pause_before",[])
            if review:
                queue.save(db,child,status="held",manual_review=True,review_source=live.get("run_id"),
                           message="请查看上一步成果，复核后单独启动。批量启动会跳过此项。")
            else:
                queue.save(db,child,status="ready",message="已核验上游，等待分配资源")
            queue.save(db,live,status="succeeded",message=("已完成 · 等待复核后启动" if review else "已完成 · 接续")+
                       LABELS[info["mode"]],successor=child["id"])
    except Exception as exc:
        with q.write() as db:
            live=_current_link(db,job)
            if live:
                queue.save(db,live,status="blocked",message="本步已完成，后续待核对 · "+str(exc)[:650])

