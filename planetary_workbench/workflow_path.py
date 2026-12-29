"""Task overview milestones and a single, explicitly approved local handoff."""
import hashlib
import json

from . import production, selection_apply
from .domain import ConflictError, ValidationError


def _identity(parts):
    return hashlib.sha256(json.dumps(parts, sort_keys=True, allow_nan=False).encode()).hexdigest()


def _handoff(d, refs, top, plan):
    # Status can change while waiting. The route, batch, source version and
    # approved input set cannot. Never silently follow a newer run or plan.
    if (d["route"]!=d["goal_route"] or d["unverified_chain"] or d["warnings"]
            or d["selected_inputs"]!=len(d["selected_ids"])):
        return None
    base=[d["task_id"],d["revision"],d["route"],d["targets"],
          [[r.get(k) for k in ("id","size","mtime_ns","metadata_signature")]
           for r in refs if r["selected"]]]
    if top:
        if (not top["preparation"] or not top["matches_selection"] or not top["current"]
                or not top["target_match"] or top["invalid"] or top.get("camera_conflict")
                or top.get("removed_cameras")
                or (not top["active"] and not top.get("camera_inputs"))
                or d.get("network",{}).get("via_camera") and d["network"].get("matches")):
            return None
        return dict(kind="camera",id=top["id"],pending=top["active"],count=top["inputs"],
                    key=_identity(base+[top["id"],top.get("attempt"),top["hash"],top["mode"],plan and plan.get("version")]))
    if not plan or not plan.get("manifest_id") or not plan.get("batch"):
        return None
    b=plan["batch"]
    if (not b.get("plan_sha256") or b["status"] not in ("queued","running","completed")
            or plan["local_changed"] or plan["linked"]>=plan["count"] or plan["stale"]
            or plan["revision"]!=d["revision"] or not set(d["selected_ids"]).issubset(plan["input_ids"])
            or plan["targets"]!=(d["targets"]["version"] if d["targets"].get("settings") else None)
            or (d["route"]!="catalog" and ("stereo" in plan)!=(d["route"]=="dem"))):
        return None
    return dict(kind="batch",id=b["id"],pending=b["status"]!="completed",count=plan["count"],
                key=_identity(base+[plan["version"],plan["search_id"],plan["manifest_id"],
                                    b["id"],b.get("attempts"),b["plan_sha256"],plan["input_ids"]]))


def describe(d,refs):
    route=d["route"]
    history=d["lineage"]
    top=history[0] if history else None
    plan=d.get("acquisition",{}).get("selection")
    stages=[]
    def add(name,state="wait",detail="",run=None):
        stages.append(dict(name=name,state=state,detail=detail,run=run and run["id"]))
    def phase(name,*modes):
        r=next((v for v in history if v["mode"] in modes and v["related"]),None)
        if not r:
            add(name)
            return
        state="review"
        if not (r["invalid"] or r.get("camera_conflict") or not r["current"] or not r["target_match"]
                or d["unverified_chain"]):
            if r["active"]:
                state="active"
            elif r["status"]=="succeeded":
                state="done"
        add(name,state,f'{r["completed"]}/{r["total"]} 步',r)

    if route!="catalog" or d["has_region"]:
        if top and top.get("output_scope") == "images":
            add("出图范围", "record", "按影像范围")
        elif d["has_region"]:
            add("研究区", "done", "已保存")
        else:
            add("研究区", "optional", "可跳过")
    # 没有本地影像的检索任务先展示获取进度，不能把文件审计当作检索前置步骤。
    acquisition=d.get("acquisition")
    if route=="catalog" and acquisition and not d.get("catalog_count") and not plan and not d.get("audit"):
        searches=acquisition.get("searches",0)
        manifests=acquisition.get("manifests",0)
        batches=sum((acquisition.get("transfers") or {}).values())
        if d["has_region"] or searches or manifests or batches:
            for name,count,unit in (("在线检索",searches,"次"),("下载清单",manifests,"份"),("传输批次",batches,"批")):
                add(name,"record" if count else "wait",f"{count} {unit}" if count else "")
        return dict(stages=stages,handoff=None)
    n=d["selected_inputs"]
    if top and top["related"]:
        if top.get("ortho_inputs"):
            review=d["unverified_chain"] or top["invalid"]
            add("上游正射","review" if review else "record",f'{top["ortho_inputs"]} 景 · '+("待核对" if review else "已冻结"),top)
        elif top["inputs"]:
            add("运行输入","record",f'{top["inputs"]} 景 · 已冻结',top)
        elif d["unverified_chain"] or top["invalid"]:
            add("运行输入","review","请核对来源",top)
        else:
            add("运行输入","record","上游成果" if top.get("reference") else "查看记录",top)
    elif n:
        issue=d["known_problem_inputs"] or d["label_review"]["conflicts"] or d["label_review"]["non_moon"]
        add("本地勾选","review" if issue else "record",f"{n} 景")
    elif plan and not plan["stale"]:
        add("方案关联","record" if plan["linked"]==plan["count"] else "wait",
            f'{plan["linked"]}/{plan["count"]} 景')
    else:
        add("本地输入","wait","待选择")
    if route=="catalog":
        audit=d["audit"] or {}
        done=audit.get("current") and audit.get("status")=="completed"
        add("属性审计","done" if done else "active" if audit.get("status") in production.ACTIVE else "wait")
    elif route=="mosaic" or (route=="dom" and top and top["related"] and top["mode"]=="mosaic"):
        phase("镶嵌","mosaic")
    elif route in ("dem","stereo_dom"):
        net=d.get("network",{})
        if (top and (top["preparation"] or top.get("solution"))) or (not top and n>2):
            if not top or top["preparation"]:
                phase("相机准备","camera","ortho","dom")
            linked=net.get("matches") and net.get("current") and net.get("version")
            add("控制网","review" if linked and net["components"]>1 else "record" if linked else "wait",
                str(net["components"])+" 个分量" if linked else "")
            add("相机解","record" if linked and net.get("solution_state")=="succeeded" else "wait",
                "已绑定" if net.get("linked") else "待复核" if net.get("solution") else "")
        phase("立体重建","dem","pairs","stereo_dom")
        if any(r["mode"] in ("pairs","terrain_fusion") for r in history) or (not top and n>2):
            phase("地形融合","terrain_fusion")
        if route=="stereo_dom":
            phase("正射","final_ortho","stereo_dom")
            phase("DOM","dom_fusion","stereo_dom")
    else:
        ref = d.get("reference_dem") or {}
        # 已绑定仅表示文件和声明就绪，实际出图范围由生产方案校验。
        bound = ref.get("metadata_ready") or ref.get("preparation_ready")
        add("参考地形", "record" if bound else "wait",
            "已绑定，出图时核对覆盖" if bound and not ref.get("preparation_ready") else "")
        phase("正射","ortho","dom")
        if route=="dom":
            phase("DOM","dom_fusion","dom","mosaic")
    if route!="catalog":
        ready=top and top["related"] and top["layers"] and not top["preparation"]
        add("成果复核","review" if ready else "wait","看覆盖与精度" if ready else "")
    return dict(stages=stages,handoff=_handoff(d,refs,top,plan))


def register(service,tid,body,*,receipt=None):
    """No download, selection or production side effects. Registration is idempotent."""
    from .workflow_board import board
    if not isinstance(body,dict) or set(body)!={"key"} or not isinstance(body["key"],str):
        raise ValidationError("请从任务总览核对并登记当前批次")
    d=board(service,tid,{})
    follow=d.get("follow")
    if receipt is None and follow and follow["active"]:
        raise ConflictError("本任务正在后台接续，请先核对登记进度。")
    if receipt is not None and (not follow or follow["receipt"]!=receipt or follow["status"]!="registering"):
        raise ConflictError("已停止后台登记。")
    hand=d["path"]["handoff"]
    if not hand or hand["kind"]!="batch" or hand["pending"] or hand["key"]!=body["key"]:
        raise ConflictError("当前方案、输入或批次已变化，请刷新任务总览再确认。")
    p=d["acquisition"]["selection"]
    job=service.transfers.get(tid,hand["id"])
    if (job["status"]!="completed" or job["attempts"]!=p["batch"]["attempts"]
            or job["plan_sha256"]!=p["batch"]["plan_sha256"]
            or job["manifest_id"]!=p["manifest_id"] or job["search_id"]!=p["search_id"]):
        raise ConflictError("批次尚未完成或已改变，请重新核对下载记录。")
    result=service.transfers._import_job(job,service.catalog,preserve_removals=True)
    if result["errors"] or result.get("truncated") or result.get("skipped_groups"):
        raise ValidationError("已保留登记成功的文件，请回下载批次复核剩余项。"+
                              "、".join((result["errors"]+result.get("skip_reasons",[]))[:2]))
    # Compare-and-swap in saved() protects the pinned plan during metadata checks.
    plan=selection_apply.saved(service,tid,p["search_id"],manifest_id=p["manifest_id"],refresh=True,
                               pin=(d["revision"],p["version"]))
    if (not plan or plan["version"]!=p["version"] or plan["revision"]!=d["revision"]
            or service.store.get_task(tid)["revision"]!=d["revision"]):
        raise ConflictError("影像已登记，选片方案或任务已变化，请重新核对分组。")
    return dict(added=result["added"],linked=len(plan["input_ids"]),remaining=len(plan["pending"]),
                manifest=p["manifest_id"],stereo=bool(p.get("stereo")))
