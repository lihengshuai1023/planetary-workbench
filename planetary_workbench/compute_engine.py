"""Use existing plan compilers and worker checkpoints for queued runs."""
from pathlib import Path

from . import compute_resources as resources,production,command_jobs
from .auditstate import fingerprint
from .domain import ConflictError,ValidationError
from .pipelines import Flow

TYPES=("production","pipeline","command")


def validate_keys(obj,fields):
    if not isinstance(obj,dict) or set(obj)!=set(fields.split()):
        raise ValidationError("请重新检查方案，再从对应页面加入计算队列")


def command_plan(svc,tid,kind,payload):
    if kind=="command":
        validate_keys(payload,"name params token")
        plan=svc.commands._plan(tid,dict(name=payload["name"],params=payload["params"]))
    elif kind=="pipeline":
        scoped=isinstance(payload,dict) and "steps" in payload
        validate_keys(payload,"recipe ids token steps" if scoped else "recipe ids token")
        if scoped and not isinstance(payload["steps"],list):
            raise ValidationError("请选择要运行的流程步骤并重新检查")
        options={"steps":payload["steps"]} if scoped else {}
        plan=Flow(svc,tid,payload["recipe"],**options).compile(payload["ids"])
    else:
        raise ValidationError("请选择影像处理、命令或自定义流程")
    if payload["token"]!=fingerprint(plan):
        raise ConflictError("输入、流程参数或环境已变化，请重新预览命令或流程")
    return plan


def outline(kind,plan):
    if kind=="production":
        from .stereo_trial import METHODS,ZONES
        def method(k):
            if k=="asp_bm":return "BM · 块匹配"
            if k=="asp_mgm":return "MGM · 多方向匹配"
            return METHODS[k][0] if k in METHODS else k
        opts=plan["options"]
        titles=[str(i.get("product_id") or Path(i.get("path","")).name or i.get("id","")[:8]) for i in plan["images"]]
        cues=[f"{len(titles)} 景"] if titles else []
        if opts.get("spice_web") and any(i.get("spice_web") for i in plan["images"]):
            cues.append("WEB 开启，执行时向 ISIS 服务发送影像标签")
        if opts.get("pairs"):
            cues.append(f"试验 {len(opts['trial_pairs'])} / {len(opts['pairs'])} 对" if "trial_pairs" in opts
                        else f"{len(opts['pairs'])} 对")
        if opts.get("output_scope")=="images" or plan.get("output_scope")=="images":
            cues.append("按影像范围输出")
        for k,label in (("resolution_m",""),("dem_resolution_m","地形 ")):
            if opts.get(k):
                cues.append(f"{label}{opts[k]:g} m/像元")
        if opts.get("blend"):
            cues.append({"mean":"有效值均值","first":"首个有效值"}.get(opts["blend"],str(opts["blend"])))
        if trial:=opts.get("trial"):
            zones=trial.get("zones") or [trial.get("zone","area")]
            cues.append("仅试匹配 · "+"、".join(ZONES.get(k,k) for k in zones))
            if trial.get("width_m"):
                cues.append(f"目标宽 {trial['width_m']:g} 米")
            cues.append(" / ".join(method(k) for k in trial["methods"]))
        elif opts.get("pair_methods"):
            cues.append("逐对匹配 · "+" / ".join(dict.fromkeys(method(k or opts["matching"]) for k in opts["pair_methods"])))
        elif opts.get("matching"):
            cues.append(method(opts["matching"]))
        if network:=opts.get("control_network"):
            cues.append("控制网平差 · "+network["version"][:8])
        elif opts.get("bundle"):
            cues.append("自动双景相对平差")
        if opts.get("parent_id"):
            cues.append("上游 "+opts["parent_id"][:8])
        if titles:
            cues.append("、".join(titles[:2])+("…" if len(titles)>2 else ""))
    elif kind=="pipeline":
        chosen=plan.get("requested_steps")
        cues=[str(len(plan["input_ids"]))+" 份输入"]
        if chosen is not None:
            cues.append("选中第 "+ "、".join(str(i+1) for i in chosen)+" 步")
        if plan.get("skipped"):
            # 同一步可能只对部分景生效。按调用统计，按原模板序号列出实际要执行的命令。
            active=[s["step_no"] for s in plan["steps"] if "reuse" not in s]
            cues.extend((f"实际执行 {len(active)} 次",f"条件跳过 {len(plan['skipped'])} 次"))
            if (cached:=len(plan["steps"])-len(active)):
                cues.append(f"复用 {cached} 次")
            cues.append("、".join(f"{i}. {s['name']}" for i,s in enumerate(plan["recipe"]["steps"],1)
                                  if i in active))
        else:
            cues.append(" → ".join(s["name"] for i,s in enumerate(plan["recipe"]["steps"])
                                   if chosen is None or i in chosen))
    else:
        cues=[str(len(plan["sources"]))+" 份输入"]
        params=plan["params"]
        if plan.get("name")=="spiceinit" and params.get("WEB")=="true":
            cues.append("WEB 开启，执行时向 ISIS 服务发送影像标签")
        for k in ("TO","OUTPUT","METHOD","DEVICE","THREADS","SAMPLES"):
            if k in params and isinstance(params[k],(str,int,float)):
                cues.append(f"{k}={params[k]}")
    return " · ".join(cues)[:245]


def input_keys(root,plan):
    """Only path identities are stored. Include future archive cache names."""
    from .data_inventory import _key
    paths=set()
    def add(path):
        if isinstance(path,str) and path.startswith("/"):
            paths.add(_key(Path(path).resolve()))
    def collect(obj):
        if isinstance(obj,dict):
            add(obj.get("path"))
            for item in (obj.get("lro_archive") or {}).values() if isinstance(obj.get("lro_archive"),dict) else ():
                if isinstance(item,dict) and item.get("md5") and item.get("name"):
                    add(str(root/"lro-spice"/(item["md5"]+"-"+item["name"])))
            for field,value in obj.items():
                if field not in ("grids","region","params","argv"):
                    collect(value)
        elif isinstance(obj,(list,tuple)):
            for value in obj:
                collect(value)
    collect(plan)
    return sorted(paths)


def preview(svc,tid,kind,payload,host,*,reserve=False,fuse_dem=False):
    task=svc.store.get_task(tid)
    from .compute_chain import choices
    from .node_contract import available
    if kind=="production":
        validate_keys(payload,"options hash")
        proposal=svc.production.plan(tid,payload["options"])
        if payload["hash"]!=proposal["hash"]:
            raise ConflictError("生产方案已变化，请在影像处理中重新检查")
        if not proposal["runnable"]:
            raise ValidationError("。".join(proposal["blockers"]))
        plan=proposal["snapshot"]
        title,token=plan["title"],proposal["hash"]
        count=len(plan["steps"])
        # Online LRO staging may write shared .part files. Keep an exclusive
        # production lock for any job that may touch that cache.
        shared=not (plan["budget"].get("lro_bytes") or plan["options"].get("nac_spice") or
                    any(i.get("lro_archive") for i in plan["images"]))
        rationale="含联网核缓存准备，独占影像处理通道" if not shared else "按方案估算临时文件和输出"
        mode=plan["options"]["mode"]
    else:
        plan=command_plan(svc,tid,kind,payload)
        title,token=plan["name"],payload["token"]
        count=len(plan.get("steps",[])) or 1
        mode=plan["engine"]
        shared=True
        rationale="包含输入副本。命令输出量取决于实际参数，必要时请调大预留"
    if plan["task_id"]!=tid or plan["revision"]!=task["revision"]:
        raise ConflictError("任务版本已变化，请按当前版本复查")
    if fuse_dem:
        # Freeze the existing, editable first link only, against exactly the
        # same verified plan used to reserve the upstream job.
        from . import compute_chain
        if (kind!="production" or mode!="dem" or "trial" in plan["options"]
                or plan["options"].get("pair_mode")=="local"
                or len(plan["options"].get("pairs", ()))<2
                or not plan["options"].get("camera_solution")
                or (plan.get("camera_solution") or {}).get("binding")!=plan["options"]["camera_solution"]):
            raise ValidationError("批量融合需从同一联合平差版本带入至少两对正式 DEM 像对")
        recipe=compute_chain.template(plan)
        recipe["stages"]=recipe["stages"][:1]
        fusion=compute_chain.freeze(svc,plan,recipe)
    spec=resources.suggest(kind,plan,host)
    info=dict(engine=kind,mode=mode,task_name=task["name"],revision=task["revision"],title=title,
                steps=count,token=token,shared=shared,minimum=spec,rationale=rationale,summary=outline(kind,plan),
                node=available(plan) if kind=="production" else None,
                auto_gpu=resources.gpu_mode(kind,plan)=="auto",profile=resources.profile(kind,plan),
                follow=choices(plan) if kind=="production" else [])
    if kind=="production" and plan["options"].get("trial"):
        info["trial"]=True
    if fuse_dem:
        info["_fusion"]=fusion
    if reserve:
        info["_input_keys"]=input_keys(svc.store.data_dir,plan)
    return info


def locate(svc,item):
    engine=svc.production if item["engine"]=="production" else svc.commands
    return engine._run(item["task_id"],item["run_id"])


def _bound_state(svc,item,*,read_only=False):
    path=locate(svc,item)
    prod=item["engine"]=="production"
    if read_only:
        state=production.document(path/"state.json")
    else:
        state=production.read_status(path) if prod else command_jobs._state(path)
    slot=state.get("compute")
    allocation=item.get("allocation")
    if (state.get("id")!=item["run_id"] or state.get("task_id")!=item["task_id"] or
            not isinstance(slot,dict) or not isinstance(allocation,dict) or not allocation.get("ticket") or
            slot.get("id")!=item["id"] or slot.get("ticket")!=allocation["ticket"]):
        raise ConflictError("原运行已由其他方式继续，请打开原记录核对进度")
    if prod and state["hash"]!=item["info"]["token"]:
        raise ConflictError("队列方案与实际生产版本不符")
    if item["engine"]=="pipeline" and state.get("plan_hash")!=item["info"]["token"]:
        raise ConflictError("队列方案与实际流程版本不符")
    return path,state


def saved_steps(svc,item):
    """只读列出上次保存的步骤，能否复用仍以启动时的完整校验为准。"""
    path,state=_bound_state(svc,item,read_only=True)
    if item["engine"]=="pipeline":
        return [dict(label=name) for name in state["step_names"][:state["completed_steps"]]]
    snapshot=production.snapshot_for(path,state)
    invalid=production.invalid_steps(path,state,snapshot)
    labels={step["id"]:step["label"] for step in snapshot["steps"]}
    return [dict(label=labels.get(step["id"],step["id"]),issue=invalid.get(step["id"]))
            for step in state["completed"]]


def complete_production(snapshot,state,expected):
    """Check the exact steps, including an unused backup's stereo and DEM."""
    standby=state.get("standby",[])
    done=state.get("completed")
    if (not isinstance(standby,list) or not isinstance(done,list) or not done or
            len(done)+len(standby)!=expected or state.get("branch_errors") or state.get("pending_errors")):
        return False
    steps=snapshot["steps"]
    by_id={s["id"]:s for s in steps}
    ids=[s.get("id") for s in done if isinstance(s,dict)]+standby
    if (len(steps)!=expected or not all(isinstance(key,str) and key for key in ids) or
            len(set(ids))!=expected or set(ids)!=set(by_id)):
        return False
    inactive=set(standby)
    if any(not (by_id[key].get("pair") or {}).get("backup_for") for key in inactive):
        return False
    for row in done:
        step=by_id[row["id"]]
        if row.get("kind")!=step.get("kind") or inactive.intersection(step.get("dependencies",[])):
            return False
    # A reusable bundle may predate a decision to leave the backup on
    # standby. A completed stereo, however, always requires its own DEM.
    for key in inactive:
        step=by_id[key]
        if step.get("kind")=="dem":
            producers=[by_id[p] for p in step["dependencies"] if by_id[p]["kind"]=="stereo"]
            if (len(producers)!=1 or producers[0]["id"] not in inactive or
                    producers[0].get("pair")!=step["pair"]):
                return False
    return True


def _complete(path,state,item,count):
    expected=item["info"]["steps"]
    if item["engine"]=="command":
        return True  # A single command has no step counter.
    if item["engine"]=="pipeline":
        # Legacy flows without checkpoint counts only reported the final state.
        return (state.get("step_count",expected)==expected and
                ("completed_steps" not in state or count==expected))
    try:
        return complete_production(production.snapshot_for(path,state),state,expected)
    except (ValueError,KeyError,OSError,TypeError,AttributeError):
        return False


def inspect(svc,item):
    path,state=_bound_state(svc,item)
    prod=item["engine"]=="production"
    slot=state["compute"]
    # Only native run states may drive the queue. A damaged state file
    # saying "ready" or "linking" must never authorize another launch.
    status=state.get("status")
    if status not in (*production.ACTIVE,*production.RETRYABLE,"succeeded"):
        return "stale","原运行状态无效，请打开运行记录核对",item["completed"],slot
    msg=(state.get("error") or state.get("activity")) if prod else state.get("message")
    if prod:
        steps=state.get("completed",[])
        count=len(steps) if isinstance(steps,list) else None
    else:
        count=state.get("completed_steps",0)
    if type(count) is not int or count<0:
        if status not in production.ACTIVE:
            status="stale"
        return status,"原运行步骤计数无效，请核对运行记录",item["completed"],slot
    if status=="succeeded":
        if not _complete(path,state,item,count):
            return "stale","完成记录与计划步骤不符，请核对运行记录",min(count,item["info"]["steps"]),slot
        count=item["info"]["steps"]
    return status,str(msg or "")[:900],count,slot


def launch(svc,item):
    kind,tid,payload=item["engine"],item["task_id"],item["payload"]
    allocation=item["allocation"]
    task=svc.store.get_task(tid)
    if task["revision"]!=item["info"]["revision"]:
        raise ConflictError("任务版本已变化，请重新检查方案")
    if item["info"]["token"]!=payload["hash" if kind=="production" else "token"]:
        raise ConflictError("待执行内容与已确认方案不符")
    if item.get("resume"):
        # A run can also be continued manually from the run history. Its
        # latest checkpoint must still belong to this queue attempt.
        _bound_state(svc,dict(item,allocation=item.get("prior_allocation")),read_only=True)
    if kind=="production":
        if item.get("resume"):
            return svc.production.control(tid,item["run_id"],"resume",allocation=allocation)
        return svc.production.start(tid,payload,allocation=allocation)
    if kind=="pipeline" and item.get("resume"):
        return svc.commands.resume(tid,item["run_id"],allocation=allocation)
    plan=command_plan(svc,tid,kind,payload)
    return svc.commands._launch(tid,plan,payload["token"],allocation=allocation)


def stop(svc,item,request):
    inspect(svc,item)
    tid,rid=item["task_id"],item["run_id"]
    if item["engine"]=="production":
        svc.production.control(tid,rid,request)
    else:
        svc.commands.cancel(tid,rid,pause=request=="pause")

