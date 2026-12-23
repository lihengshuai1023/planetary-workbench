"""Asynchronous, read-only camera replays sharing the existing control slot."""
import os
from pathlib import Path
import shutil
import sys
import tempfile
import traceback
import uuid

from . import joint_adjustment as joint, joint_transfer as transfer
from .auditstate import atomic_json, fingerprint
from .control_network import _id, HEX, checked_bytes
from .domain import ConflictError, ValidationError
from .production import ACTIVE, directory, document, locked
from .store import now


def work_for(run, ident):
    return directory(directory(run,"readbacks"), _id(ident))


def history(run):
    if not (run/"readbacks").exists():
        return []
    records = [joint.status(w) for w in directory(run,"readbacks").iterdir()
               if HEX.fullmatch(w.name) and not w.is_symlink() and (w/"state.json").is_file()]
    return sorted(records, key=lambda s:s["created_at"], reverse=True)


def choices(service, task, run):
    """Offer existing same-task joint versions. Check actual eligibility at preview."""
    candidates = []
    target = document(run/"plan.json").get("guided")
    transfer.require(target, "请从地形辅助控制网中选择调参量测版本")
    for net in service.control.history(task):
        if net["status"] != "succeeded" or not net.get("guided"):
            continue
        cases = service.adjustments.history(task, net["id"])
        if not cases:
            continue
        original = document(service.control._folder(task,net["id"])/"plan.json").get("guided")
        if not original:
            continue
        reason = None
        try:
            transfer.control_partition.compatible(original, target)
            transfer.require(len(original["camera"]) == len(target["camera"]),
                             "当前整组影像与相机解的景数不同")
        except ValidationError as exc:
            reason = str(exc)
        for solution in cases:
            if (solution["status"] == "succeeded" and solution["options"]["mode"] == "joint"
                    and not solution["options"].get("height")):
                candidates.append(dict(created_at=solution["created_at"], scenes=len(net["inputs"]),
                          resolution=original["grid"]["resolution_m"], reason=reason,
                          source={k:solution[k] for k in ("run_id","version","id","solution_sha256")}))
    candidates.sort(key=lambda s:s["created_at"], reverse=True)
    from . import joint_fine_source
    notes=[]
    finer=joint_fine_source.choices(service,task,target,notes=notes)
    return dict(sources=candidates,history=history(run),finer=finer,fine_notes=notes,
                block_m=target["grid"]["resolution_m"]*target["options"]["block"],
                resolution_m=target["grid"]["resolution_m"])


def start(root, task, run, body):
    transfer.require(isinstance(body,dict) and set(body)-{"remeasure"} == {"reviewed","version","source"},
                     "请先核对原相机与调参组")
    try:
        with locked(run.parents[1]/"slot.lock", grace=.4) as slot:
            args = {k:v for k,v in body.items() if k!="reviewed"}
            plan = transfer.prepare(root,task,run.name,args)[0]
            transfer.require(fingerprint(plan) == body["reviewed"], "两网版本或条件已变化，请重新核对")
            transfer.require(shutil.disk_usage(root).free >= plan["estimate_bytes"],
                             "临时空间不足，请先清理工作台存储")
            work = directory(directory(run,"readbacks",True), uuid.uuid4().hex, True)
            plan["id"] = work.name
            atomic_json(work/"plan.json",plan)
            state = {k:plan[k] for k in ("task_id","run_id","version","id","network_sha256","source")}
            state.update(created_at=now(),completed=0,status="queued",message="准备复核已有相机",
                         total=4+len(plan["scene_map"])+plan["tested_scenes"],plan_sha256=fingerprint(plan))
            if "remeasure" in plan:
                r=plan["remeasure"]
                state["remeasure"]=dict(run=r["request"]["run"],resolution_m=r["grid"]["resolution_m"],
                                         request=r["request"])
                state["total"]+=len(plan["scene_map"])+plan["tested_scenes"]+(r["count"]+255)//256+1
            return joint.launch(work,slot,state,"planetary_workbench.joint_transfer_jobs","相机复核")
    except BlockingIOError as exc:
        raise ConflictError("已有构网、联合平差或相机复核在运行，请等待完成或停止后再试") from exc


def cancel(work):
    with locked(work/"publish.lock",wait=True):
        state = joint.status(work)
        if state["status"] not in ACTIVE:
            raise ConflictError("此次复核已结束，可查看历史结果")
        atomic_json(work/"cancel.json",dict(at=now()))
        return dict(state,message="正在停止并清理临时副本…")


def validate(work, state, token):
    plan = document(work/"plan.json")
    transfer.require(plan["schema"] == transfer.SCHEMA and token == state["plan_sha256"] == fingerprint(plan)
            and (plan["id"],plan["run_id"],plan["task_id"]) == (work.name,work.parents[1].name,work.parents[2].name)
            and all(plan[k] == state[k] for k in ("id","run_id","task_id","version","source","network_sha256")),
            "复核快照、量测或相机版本已变化")
    return plan


def detail(work, *, export=False):
    state = joint.status(work)
    if state["status"] != "succeeded":
        transfer.require(not export, "复核未完成，没有可导出的逐点表")
        return dict(state=state)
    plan = validate(work,state,state["plan_sha256"])
    result = document(work/"review.json")
    transfer.require(fingerprint(result) == state["result_sha256"]
                     and state["plan_sha256"] == result["plan_sha256"], "复核结果与版本摘要不一致")
    if export:
        return checked_bytes(work/"tune.csv",result["csv_sha256"],transfer.MAX_CSV)
    return dict(state=state,plan=plan,result=result)


def support(service, work, body, *, export_local=False):
    from . import joint_support
    data = detail(work)
    state = data["state"]
    result = data.get("result",{})
    transfer.require(result.get("locations") == "adjusted_endpoints",
                     "这次记录没有保存两端位置。请重新复核已有相机")
    cameras = [{"product_id":r["product"]} for r in data["plan"]["scene_map"]]
    local = None
    if isinstance(body,dict) and "nearby" in body:
        body = dict(body)
        from . import joint_neighborhood
        local = joint_neighborhood.options(body.pop("nearby"))
    opts = joint_support.choices(body,state["result_sha256"],len(cameras))
    groups = result["screened"]["groups"]
    transfer.require(opts["purpose"] == "tune" and opts["group"] in groups,
                     "请选择本次复核已通过空间隔离的调参样本")
    region = result["region"]
    if opts["area"] == "current":
        task = service.store.get_task(state["task_id"])
        if task["revision"] != body["revision"]:
            raise ConflictError("任务范围已变化，请重新打开任务后查看")
        region = task.get("region")
        transfer.require(region, "请先保存当前研究区")
    raw = checked_bytes(work/"tune.csv",result["csv_sha256"],transfer.MAX_CSV)
    context = joint_neighborhood.load(service.control.root,data,local) if local else None
    info = joint_support.summarize(raw,cameras,region,opts,groups[opts["group"]],replay=True,
                                   nearby=context,export=data if export_local else None)
    if export_local:
        return info
    info["origin"] = {key:state[key] for key in ("run_id","version","network_sha256")}
    return info


class Cancelled(Exception):
    pass


def execute(work, token):
    state = joint.status(work, refresh=False)

    def poll():
        if (work/"cancel.json").exists():
            raise Cancelled()

    def advance(message):
        poll()
        state.update(status="running",message=message,completed=min(state["total"]-1,state["completed"]+1))
        atomic_json(work/"state.json",state)
    try:
        poll()
        plan = validate(work,state,token)
        with tempfile.TemporaryDirectory(dir=work,prefix="scratch-") as tmp:
            scratch = Path(tmp)
            result = transfer.evaluate(work.parents[4],plan,scratch,poll,advance)
            result["plan_sha256"] = token
            with locked(work/"publish.lock",wait=True):
                poll()
                atomic_json(work/"review.json",result)
                (scratch/"tune.csv").rename(work/"tune.csv")
                if "remeasure" in result:
                    (scratch/"remeasure.jsonl").rename(work/"remeasure.jsonl")
                common = result["screened"]["groups"].get("all",{}).get("complete",0)
                message = f"复核完成 · {common} 组量测对可同时比较四种方法" if common else "复核完成，未取得共同样本"
                state.update(status="succeeded",message=message,completed=state["total"],
                             result_sha256=fingerprint(result),finished_at=now())
                atomic_json(work/"state.json",state)
        return
    except Cancelled:
        status, message = "cancelled", "已停止。原相机与控制网未改动"
    except Exception as exc:
        traceback.print_exc()
        status, message = "failed", str(exc)[:1500] or "复核失败，请检查相机与形状面记录"
    state.update(status=status,message=message,finished_at=now())
    atomic_json(work/"state.json",state)


if __name__ == "__main__":
    path,token,slot,worker = sys.argv[1:]
    work = Path(path)
    if not HEX.fullmatch(work.name) or work.parent.name != "readbacks" or work.parents[3].name != "control":
        raise ValidationError("复核任务目录异常")
    for fd, target in ((slot,work.parents[3]/"slot.lock"),(worker,work/"worker.lock")):
        if not os.path.samestat(os.fstat(int(fd)),target.stat()):
            raise ValidationError("复核后台锁与工作目录不符")
    execute(work,token)


def _comparison_input(run, ident):
    """Authenticate a saved report and the surface used at replay time."""
    work = work_for(run, ident)
    data = detail(work)
    transfer.require("result" in data, "请选择两份已完成的复核记录")
    p = data["plan"]
    transfer.require(p["task_id"] == run.parent.name and p["run_id"] == run.name and p["id"] == ident,
                     "复核报告与当前任务或控制网不符")
    source = p["source"]
    origin = transfer._run(run.parents[2], p["task_id"], source["run_id"])
    state, result = joint._read(joint._work(origin, source["id"]))
    transfer.require(all(state[k] == v for k,v in source.items()) and
                     result["plan_sha256"] == p["source_plan"] and
                     result["network_sha256"] == p["prior_sha256"] and
                     result["diagnostics"]["projection"] == data["result"]["projection"],
                     "复核的来源解、投影或控制网版本不一致")
    surface = result["surface"]
    transfer.require(surface["kind"] == "ellipsoid" or
                     surface["kind"] == "radius_cube" and surface.get("sha256"),
                     "缺少形状面版本，暂不能进行同点对比")
    data["surface"] = (surface["kind"], surface.get("sha256"))
    return data


def compare(run, current, body, *, export=False, spatial=None):
    """B is the currently open report. A is a user-selected baseline."""
    from . import joint_contrast as contrast
    expected = {"baseline","token"} if export or spatial else {"baseline","a_sha256","b_sha256"}
    transfer.require(isinstance(body,dict) and set(body)==expected, "请选择同一量测版本的两个复核结果")
    first = _comparison_input(run, body["baseline"])
    second = _comparison_input(run, current)
    hashes = [d["state"]["result_sha256"] for d in (first,second)]
    token = fingerprint(hashes)
    ok = body["token"]==token if export or spatial else [body["a_sha256"],body["b_sha256"]]==hashes
    transfer.require(ok, "复核结果已经变化，请刷新后重新对比")
    contrast.compatible(first,second)

    def read(data):
        work = work_for(run,data["state"]["id"])
        raw = checked_bytes(work/"tune.csv",data["result"]["csv_sha256"],transfer.MAX_CSV)
        return contrast.read(raw,data)

    a,b = first["plan"],second["plan"]
    scenes = [r["product"] for r in b["scene_map"]]
    if spatial:
        from . import joint_support
        service, opts, location = spatial
        opts = joint_support.choices(opts,token,len(scenes))
        transfer.require(opts["purpose"]=="tune" and opts["scope"]=="common" and
                         opts["group"] in ("all","nac","shadowcam","cross") and location in ("A","B"),
                         "请指定两版共同调参量测及 A 版或 B 版的坐标")
        region = second["result"]["region"]
        if opts["area"] == "current":
            task = service.store.get_task(b["task_id"])
            if task["revision"] != spatial[1]["revision"]:
                raise ConflictError("任务范围已变化，请刷新后查看对比")
            region = task.get("region")
            transfer.require(region,"请先保存当前研究区")
    # Validate the requested group, role and AOI before reading both large tables.
    rows = list(contrast.match(read(first),read(second)))
    if export:
        return contrast.export(rows,a,b)
    if spatial:
        info = contrast.spatial(rows,scenes,opts,region,location)
        info["origin"] = {k:b[k] for k in ("run_id","version","network_sha256")}
        return info
    report = contrast.report(rows,len(scenes))
    report.update(token=token,products=scenes,origin={k:b[k] for k in ("run_id","version","network_sha256")},
                  cameras=[p["source"]["id"] for p in (a,b)],
                  omitted_tracks=[p["omitted"] for p in (a,b)],
                  fit_gap_m=[p["spacing_m"] for p in (a,b)],pad_m=[p["pad_m"] for p in (a,b)],
                  roundtrip_px=[p["tolerance"] for p in (a,b)])
    return report
