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
        opts=plan["options"]
        titles=[str(i.get("product_id") or Path(i.get("path","")).name or i.get("id","")[:8]) for i in plan["images"]]
        cues=[f"{len(titles)} 景"] if titles else []
        if opts.get("pairs"):
            cues.append(f"{len(opts['pairs'])} 对")
        for k,label in (("resolution_m",""),("dem_resolution_m","地形 ")):
            if opts.get(k):
                cues.append(f"{label}{opts[k]:g} m/像元")
        if opts.get("blend"):
            cues.append({"mean":"有效值均值","first":"首个有效值"}.get(opts["blend"],str(opts["blend"])))
        if opts.get("matching"):
            cues.append(opts["matching"])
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


def preview(svc,tid,kind,payload,host,*,reserve=False):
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
    spec=resources.suggest(kind,plan,host)
    info=dict(engine=kind,mode=mode,task_name=task["name"],revision=task["revision"],title=title,
                steps=count,token=token,shared=shared,minimum=spec,rationale=rationale,summary=outline(kind,plan),
                node=available(plan) if kind=="production" else None,
                auto_gpu=resources.gpu_mode(kind,plan)=="auto",
                follow=choices(plan) if kind=="production" else [])
    if reserve:
        info["_input_keys"]=input_keys(svc.store.data_dir,plan)
    return info


def locate(svc,item):
    engine=svc.production if item["engine"]=="production" else svc.commands
    return engine._run(item["task_id"],item["run_id"])


def inspect(svc,item):
    path=locate(svc,item)
    prod=item["engine"]=="production"
    state=production.read_status(path) if prod else command_jobs._state(path)
    slot=state.get("compute",{})
    if (state.get("id")!=item["run_id"] or state.get("task_id")!=item["task_id"] or
            slot.get("id")!=item["id"] or slot.get("ticket")!=item["allocation"]["ticket"]):
        raise ConflictError("原运行已由其他方式继续，请打开原记录核对进度")
    if prod and state["hash"]!=item["info"]["token"]:
        raise ConflictError("队列方案与实际生产版本不符")
    msg=(state.get("error") or state.get("activity")) if prod else state.get("message")
    count=len(state.get("completed",[])) if prod else state.get("completed_steps",0)
    if state["status"]=="succeeded":
        count=item["info"]["steps"]
    return state["status"],str(msg or "")[:900],count,slot


def launch(svc,item):
    kind,tid,payload=item["engine"],item["task_id"],item["payload"]
    allocation=item["allocation"]
    svc.store.get_task(tid)
    if item["info"]["token"]!=payload["hash" if kind=="production" else "token"]:
        raise ConflictError("待执行内容与已确认方案不符")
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

