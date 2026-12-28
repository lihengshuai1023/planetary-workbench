"""Trace an immutable production branch and stage a different camera solution.

Only a registered solution can supply cameras. Old output files, checkpoints,
selection receipts and validation scores never become inputs to the new run.
"""
from collections import Counter
import math
import re

from . import control_network, joint_adjustment as joint
from .auditstate import fingerprint
from .domain import ValidationError,ConflictError
from .production import directory,document,snapshot_for
from .production_derived import MODES,PARENTS,matches_region

RUN=re.compile("[0-9a-f]{32}")
HASH=re.compile("[0-9a-f]{64}")
BAD_RECORD=(KeyError,ValueError,TypeError,AttributeError,IndexError,RecursionError,OverflowError)
WARN=(*BAD_RECORD,OSError)
MODELS={"dem","stereo_dom","ortho","dom","geometry","camera"}
BINDING=dict(run_id=RUN,version=RUN,id=RUN,solution_sha256=HASH)


def valid(data,keys):
    return (isinstance(data,dict) and data.keys()==keys.keys() and
            all(isinstance(data[k],str) and pat.fullmatch(data[k]) for k,pat in keys.items()))


def settings(value,opts):
    if not valid(value,dict(source=RUN,hash=HASH,proof=HASH)) or not opts.get("camera_solution") or "trial" in opts:
        raise ValidationError("更换相机须从原生产版本预演，不能沿用旧试匹配或手工输入版本")
    return dict(value)


def folder(root,task):
    return directory(directory(root,"production"),task)


def load(base,rid):
    if not isinstance(rid,str) or not RUN.fullmatch(rid):
        raise ValidationError("请选择原运行记录")
    try:
        path=directory(base,rid)
        state=document(path/"state.json")
        snap=snapshot_for(path,state)
        if (not isinstance(snap["options"]["mode"],str) or not isinstance(snap["title"],str)
                or not isinstance(state["status"],str)
                or not isinstance(state["created_at"],str) or type(state["revision"]) is not int):
            raise ValidationError("原始运行状态或处理方式不完整，请核对来源")
        return state,snap
    except (KeyError,TypeError,AttributeError,RecursionError) as exc:
        raise ValidationError("运行记录缺失或不完整，请核对来源 "+rid[:8]) from exc


def trace(base,rid,origin=None):
    seen=set()
    state,snap=load(base,rid)
    if origin is not None and state["hash"]!=origin:
        raise ConflictError("所选运行已变化，请重新打开相机预演")
    bindings=[]
    while True:
        if state["id"] in seen or len(seen)>len(MODES):
            raise ValidationError("上游引用存在循环，请重新核实来源")
        seen.add(state["id"])
        if state["status"] not in ("succeeded","partial","failed","cancelled","interrupted"):
            raise ConflictError("生产仍在运行或暂停，请先核对其运行状态")
        mode=snap["options"]["mode"]
        if mode not in MODES:
            break
        if snap.get("additional_parents"):
            raise ValidationError("本版由多组像对合并。请从对应组的原始立体运行更换相机，完成后再核对各组并重新融合。")
        for key,field in (("camera_solution","binding"),("validation","camera")):
            if snap.get(key):
                if not isinstance(snap[key],dict):
                    raise ValidationError("下游记录缺少有效的相机信息，请核对来源")
                bindings.append(snap[key].get(field))
        bindings.append(snap.get("binding"))
        ref=snap.get("upstream")
        if not isinstance(ref,dict) or not ref.get("id") or ref["id"]!=snap["options"].get("parent_id"):
            raise ValidationError("当前成果没有完整的相机来源记录，请从立体或正射运行打开")
        state,snap=load(base,ref["id"])
        if (state["hash"]!=ref.get("hash") or state["revision"]!=ref.get("revision")
                or snap["options"]["mode"] not in PARENTS[mode]):
            raise ValidationError("下游记录与原始生产方案不符，请从原运行打开")
    o=snap["options"]
    solution=snap.get("camera_solution")
    if (not isinstance(solution,dict) or not valid(solution.get("binding"),BINDING)
            or solution["binding"]!=o.get("camera_solution") or
            mode not in MODELS or "trial" in o):
        raise ValidationError("请从使用联合平差相机的正式立体或正射运行打开")
    if any(b is not None and b!=solution["binding"] for b in bindings):
        raise ValidationError("下游记录引用了不同相机版本，请从原运行重新核对")
    ids=o.get("image_ids")
    def same_order(rows,key):
        return isinstance(rows,list) and len(rows)==len(ids) and all(
            isinstance(row,dict) and row.get(key)==i for row,i in zip(rows,ids))
    if (not isinstance(ids,list) or not ids or not all(isinstance(i,str) and i for i in ids)
            or len(set(ids))!=len(ids) or not same_order(solution.get("updated"),"image_id")
            or not same_order(snap.get("images"),"id")):
        raise ValidationError("原始相机与输入次序不一致，请从控制网重新选择底片")
    return state,snap


def downstream(base,state):
    """List all recorded children of this exact plan, not just the latest run."""
    graph={}
    issues=[]
    for path in sorted(base.iterdir()):
        if not RUN.fullmatch(path.name) or path.name==state["id"] or path.is_symlink():
            continue
        try:
            child,snap=load(base,path.name)
            parent=snap.get("upstream")
            if not parent:
                continue
            if snap["options"]["mode"] not in MODES or parent["id"]!=snap["options"].get("parent_id"):
                raise ValidationError("派生运行与直接上游不一致")
            for link in [parent,*snap.get("additional_parents",[])]:
                row=dict(id=child["id"],hash=child["hash"],parent=link["id"],
                         mode=snap["options"]["mode"],status=child["status"],
                         title=snap["title"],created=child["created_at"])
                graph.setdefault((link["id"],link["hash"],link["revision"]),[]).append((row,child["revision"]))
        except WARN:
            issues.append(path.name)
    result=[]
    pending=[(state["id"],state["hash"],state["revision"])]
    scheduled=set(pending)
    while pending:
        key=pending.pop()
        for item,revision in graph.get(key,[]):
            child=item["id"],item["hash"],revision
            if child in scheduled:
                continue
            scheduled.add(child)
            result.append(item)
            pending.append(child)
    return dict(runs=result,counts=dict(Counter(r["mode"] for r in result)),unreadable=issues)


def model(opts):
    if not isinstance(opts,dict):
        raise ValidationError("相机解缺少有效的求解方式")
    if "height" not in opts:
        return "Jigsaw"
    h=opts["height"]
    if (not isinstance(h,dict) or h.get("motion","xyz") not in ("transverse","xyz")
            or h.get("apply","constrained") not in ("constrained","unconstrained")):
        raise ValidationError("相机解的高程改正方式不明")
    method="视线垂面平移" if h.get("motion")=="transverse" else "三维平移"
    return method+(" · 无附加约束" if h.get("apply")=="unconstrained" else " · 有约束")


def _candidate(run,network,job,old,checked):
    """Read the solution manifest and network header, never full match data.

    Preview still resolves the complete selected solution through joint.frozen.
    """
    binding={k:job[k] for k in BINDING}
    if not valid(binding,BINDING):
        raise ValidationError("相机解缺少完整的版本信息")
    work=joint._work(run,job["id"])
    state,result=joint._read(work)
    if (any(state[k]!=binding[k] for k in BINDING) or result["options"]!=state["options"]
            or state["task_id"]!=network["task_id"] or state["run_id"]!=network["id"]):
        raise ValidationError("相机解版本或求解设置发生变化")
    method=model(result["options"])
    if result["options"].get("mode") not in joint.MODELS:
        raise ValidationError("相机解缺少有效的求解分组方式")
    lookup={c["image_id"]:c for c in result["cameras"]}
    ids=[c["image_id"] for c in old["updated"]]
    if len(lookup)!=len(result["cameras"]):
        raise ValidationError("相机解中的底片重复")
    if set(ids)-lookup.keys():
        return "coverage"
    cameras=[lookup[i] for i in ids]
    if len({c["group"] for c in cameras})!=1:
        return "groups"
    version=state["version"]
    if version not in checked:
        header,token=control_network._version(run,network,version,header=True)
        checked[version]=None if control_network._stale(header["images"]) else token
    if not checked[version] or checked[version]!=state["network_sha256"]:
        return "source"
    try:
        joint.verify_terrain(result["surface"])
        for camera in cameras:
            joint._camera_path(work,camera)
        compare(old,dict(binding=binding,surface=result["surface"],updated=cameras))
    except ValidationError:
        return "source"
    return dict(binding=binding,created=state["created_at"],method=method,mode=result["options"]["mode"],
                same_network=job["run_id"]==old["binding"]["run_id"])


def catalog(service,tid,rid):
    task=service.store.get_task(tid)
    base=folder(service.store.data_dir,tid)
    state,snap=trace(base,rid)
    if task["id"]!=tid or not matches_region(snap,task):
        raise ConflictError("当前任务或研究区已不同，请按当前研究区重新复核相机和像对")
    old=snap["camera_solution"]["binding"]
    candidates=[]
    issues=[]
    excluded=Counter()
    for network in service.control.history(tid,refresh=False,issues=issues):
        if network["status"]!="succeeded":
            continue
        try:
            run=service.control._folder(tid,network["id"])
            jobs=service.adjustments.history(tid,network["id"],refresh=False,issues=issues)
        except (KeyError,ValidationError) as exc:
            if isinstance(exc.__cause__,OSError):
                raise
            issues.append("控制网 "+network["id"][:8]+" 的相机版本目录无法核实")
            continue
        checked={}
        for s in jobs:
            if s["status"]!="succeeded" or (s["id"],s["run_id"])==(old["id"],old["run_id"]):
                continue
            try:
                item=_candidate(run,network,s,snap["camera_solution"],checked)
            except BAD_RECORD as exc:
                if isinstance(exc.__cause__,OSError):
                    raise
                issues.append("相机解 "+s["id"][:8]+" 无法核实，已跳过")
                continue
            if isinstance(item,str):
                excluded[item]+=1
            else:
                candidates.append(item)
    candidates.sort(key=lambda v:v["created"],reverse=True)
    candidates.sort(key=lambda v:not v["same_network"])
    return dict(source=state["id"],hash=state["hash"],title=snap["title"],binding=old,
                candidates=candidates,issues=issues,excluded=dict(excluded),revision=task["revision"],
                descendants=downstream(base,state))


def compare(old,new):
    """Compare actual pointing/translation, independent of clone path and order."""
    if old["binding"]==new["binding"]:
        raise ValidationError("请选择另一版核验通过的相机解")
    if len(old["updated"])!=len(new["updated"]):
        raise ValidationError("新版本未覆盖全部原始影像，须先将缺少的影像接入同一组")
    changes=[]
    surface=old["surface"]!=new["surface"]
    for a,b in zip(old["updated"],new["updated"]):
        if (not a.get("input_sha256") or any(a[k]!=b[k] for k in ("image_id","product_id",
                "input_sha256","prior_pointing","sensor","serial","level"))):
            raise ValidationError("两版对应的原片或姿轨不同，请先核对 "+a["product_id"]+" 的来源和相机")
        reasons=[]
        if surface:
            reasons.append("shape")
        if a["updated_pointing"]!=b["updated_pointing"]:
            reasons.append("pointing")
        def vector(c):
            if c.get("correction")=="asp_translation":
                correction=c.get("adjustment")
                v=correction.get("translation_m") if isinstance(correction,dict) else None
                if not isinstance(v,(list,tuple)) or len(v)!=3 or not all(type(x) in (int,float) and math.isfinite(x) for x in v):
                    raise ValidationError("相机平移量无效，请重新平差")
                return v
            return (0.,0.,0.)
        delta=math.dist(vector(a),vector(b))
        if not math.isfinite(delta):
            raise ValidationError("相机平移量无效，请重新平差")
        if delta:
            reasons.append("translation")
        changes.append(dict(id=a["image_id"],name=a["product_id"],changed=bool(reasons),
                       reasons=reasons,delta_m=delta,method=b["correction"]))
    return changes


def impact(snap,cameras):
    by_id={r["id"]:r for r in cameras}
    o=snap["options"]
    groups=o.get("pairs",[])
    if not groups and o["mode"] in ("dem","stereo_dom"):
        groups=[dict(zip(("left","right"),o["image_ids"]))]
    rows=[]
    for k,p in enumerate(groups):
        a,b=(by_id[p[key]] for key in ("left","right"))
        rows.append(dict(number=k+1,left=a["name"],right=b["name"],
                    changed=a["changed"] or b["changed"],backup=p.get("backup_for"),
                    threshold=p.get("backup_below")))
    return rows


def resolve(root,task,state,snap,binding):
    if not valid(binding,BINDING):
        raise ValidationError("请从列表选择有效版本")
    if state["task_id"]!=task["id"] or snap["task_id"]!=task["id"]:
        raise ConflictError("生产记录与任务不符，请重新打开相机预演")
    if not matches_region(snap,task):
        raise ConflictError("研究区与本次运行已不同。请从控制网按当前研究区重新复核相机和像对")
    o=snap["options"]
    try:
        new=joint.frozen(root,task["id"],binding,o["image_ids"])
    except (AttributeError,KeyError,TypeError,IndexError,RecursionError) as exc:
        raise ValidationError("所选相机解缺失或记录不完整，请重新打开并选择可用版本") from exc
    if new["binding"]!=binding:
        raise ConflictError("所选相机版本发生变化，请重新预演")
    prior=snap["camera_solution"]
    cameras=compare(prior,new)
    pairs=impact(snap,cameras)
    proof=dict(schema=1,source=state["id"],hash=state["hash"],previous=prior["binding"],
              binding=binding,revision=task["revision"],cameras=cameras,pairs=pairs,
              same_shape=prior["surface"]==new["surface"],
              previous_review=o.get("camera_review"),source_mode=o["mode"])
    return proof,new


def preview(service,tid,rid,body):
    if (not isinstance(body,dict) or set(body)-{"origin"}!={"binding","source","hash","revision"} or
            "origin" in body and (not isinstance(body["origin"],str) or not HASH.fullmatch(body["origin"])) or
            type(body["revision"]) is not int):
        raise ValidationError("请选择原始运行和新的相机版本")
    root=service.store.data_dir
    task=service.store.get_task(tid)
    state,snap=trace(folder(root,tid),rid,body.get("origin"))
    if (state["id"]!=body["source"] or body["hash"]!=state["hash"] or body["revision"]!=task["revision"]):
        raise ConflictError("运行或任务发生变化，请重新预演相机切换")
    proof,new=resolve(root,task,state,snap,body["binding"])
    ref=dict(source=state["id"],hash=state["hash"],proof=fingerprint(proof))
    o=snap["options"]
    # Keep only settings for the draft. The previous signed receipt and
    # approval switches are deliberately excluded.
    fields=("mode","image_ids","pairs","resolution_m","dem_resolution_m","tile_size","matching",
            "auto_margin","map_spacing_m","custom_match","batch_size","blend","trace_m","sun_m","target_version",
            "pair_methods","backup_limits","partition_scope","output_scope")
    draft={k:o[k] for k in fields if k in o}
    images=[{k:r[k] for k in ("image_id","product_id","sensor","group")} for r in new["updated"]]
    review=snap.get("camera_review",{})
    return dict(reference=ref,impact=proof,options=draft,images=images,review=review.get("options"),
                budget=snap.get("budget"),source_revision=snap["revision"],manual_window=bool(o.get("windows")))


def certify(root,task,opts):
    ref=opts["camera_change"]
    state,snap=trace(folder(root,task["id"]),ref["source"])
    proof,_=resolve(root,task,state,snap,opts["camera_solution"])
    if (state["id"]!=ref["source"] or state["hash"]!=ref["hash"] or fingerprint(proof)!=ref["proof"]):
        raise ConflictError("相机更换预演、原始记录或任务已变化。请重新预演")
    o=snap["options"]
    if (o["mode"]!=opts["mode"] or ("pairs" in o)!=("pairs" in opts)
            or not set(opts["image_ids"])<=set(o["image_ids"])):
        raise ConflictError("处理目标或底片已变化，请从控制网重新选择相机版本")
    if proof["previous_review"] and (not opts.get("camera_review") or opts["camera_review"]==proof["previous_review"]):
        raise ValidationError("原方案使用了平差后选片。请先用新版相机重新复核并应用像对，旧版覆盖估算不能沿用")
    proof.update(current_pairs=opts.get("pairs"),review=opts.get("camera_review"),
                 planned_ids=opts["image_ids"],source_revision=snap["revision"])
    return proof
