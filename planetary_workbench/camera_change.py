"""Trace an immutable production branch and stage a different camera solution.

Only a registered solution can supply cameras. Old output files, checkpoints,
selection receipts and validation scores never become inputs to the new run.
"""
from collections import Counter
import math
import re

from . import joint_adjustment as joint
from .auditstate import fingerprint
from .domain import ValidationError,ConflictError
from .production import directory,document,snapshot_for
from .production_derived import MODES,PARENTS

RUN=re.compile("[0-9a-f]{32}")
HASH=re.compile("[0-9a-f]{64}")
WARN=(KeyError,ValueError,TypeError,OSError,ValidationError,ConflictError)
MODELS={"dem","stereo_dom","ortho","dom","geometry","camera"}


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
    path=directory(base,rid)
    state=document(path/"state.json")
    return state,snapshot_for(path,state)


def trace(base,rid):
    seen=set()
    state,snap=load(base,rid)
    while True:
        if state["id"] in seen or len(seen)>len(MODES):
            raise ValidationError("上游引用存在循环，请重新核实来源")
        seen.add(state["id"])
        mode=snap["options"]["mode"]
        if mode not in MODES:
            break
        ref=snap.get("upstream",{})
        if not ref.get("id") or ref["id"]!=snap["options"].get("parent_id"):
            raise ValidationError("当前成果没有完整的相机来源记录，请从立体或正射运行打开")
        state,snap=load(base,ref["id"])
        if (state["hash"]!=ref["hash"] or state["revision"]!=ref["revision"]
                or snap["options"]["mode"] not in PARENTS[mode]):
            raise ValidationError("下游记录与原始生产方案不符，请从原运行打开")
    o=snap["options"]
    solution=snap.get("camera_solution")
    if (not solution or solution.get("binding")!=o.get("camera_solution") or
            mode not in MODELS or "trial" in o):
        raise ValidationError("请从使用联合平差相机的正式立体或正射运行打开")
    ids=o["image_ids"]
    if (not ids or ids!=[r["image_id"] for r in solution["updated"]]
            or ids!=[r["id"] for r in snap["images"]] or len(set(ids))!=len(ids)):
        raise ValidationError("原始相机与输入次序不一致，请从控制网重新选择底片")
    if state["status"] not in ("succeeded","partial","failed","cancelled","interrupted"):
        raise ConflictError("原始生产仍在运行或暂停，请先核对其运行状态")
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
            row=dict(id=child["id"],hash=child["hash"],parent=parent["id"],
                     mode=snap["options"]["mode"],status=child["status"],
                     title=snap["title"],created=child["created_at"])
            graph.setdefault((parent["id"],parent["hash"]),[]).append(row)
        except WARN:
            issues.append(path.name)
    result=[]
    pending=[(state["id"],state["hash"])]
    seen=set()
    while pending:
        key=pending.pop()
        if key in seen:
            continue
        seen.add(key)
        for item in graph.get(key,[]):
            result.append(item)
            pending.append((item["id"],item["hash"]))
    return dict(runs=result,counts=dict(Counter(r["mode"] for r in result)),unreadable=issues)


def model(opts):
    if "height" not in opts:
        return "Jigsaw"
    h=opts["height"]
    method="视线垂面平移" if h.get("motion")=="transverse" else "三维平移"
    return method+(" · 无附加约束" if h.get("apply")=="unconstrained" else " · 有约束")


def catalog(service,tid,rid):
    task=service.store.get_task(tid)
    base=folder(service.store.data_dir,tid)
    state,snap=trace(base,rid)
    old=snap["camera_solution"]["binding"]
    candidates=[]
    issues=[]
    for run in service.control.history(tid,refresh=False):
        try:
            jobs=service.adjustments.history(tid,run["id"],refresh=False)
        except WARN:
            issues.append(run["id"])
            continue
        for s in jobs:
            if s["status"]!="succeeded" or s["id"]==old["id"]:
                continue
            candidates.append(dict(binding={k:s[k] for k in old},created=s["created_at"],
                                  method=model(s["options"]),mode=s["options"]["mode"],
                                  same_network=s["run_id"]==old["run_id"]))
    candidates.sort(key=lambda v:v["created"],reverse=True)
    candidates.sort(key=lambda v:not v["same_network"])
    return dict(source=state["id"],hash=state["hash"],title=state["title"],binding=old,
                candidates=candidates,issues=issues,revision=task["revision"],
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
                return c["adjustment"]["translation_m"]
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
    if not valid(binding,dict(run_id=RUN,version=RUN,id=RUN,solution_sha256=HASH)):
        raise ValidationError("请从列表选择有效版本")
    if task.get("region")!=snap.get("region"):
        raise ConflictError("研究区与本次运行已不同。请从控制网按当前研究区重新复核相机和像对")
    o=snap["options"]
    new=joint.frozen(root,task["id"],binding,o["image_ids"])
    prior=snap["camera_solution"]
    cameras=compare(prior,new)
    pairs=impact(snap,cameras)
    proof=dict(schema=1,source=state["id"],hash=state["hash"],previous=prior["binding"],
              binding=binding,revision=task["revision"],cameras=cameras,pairs=pairs,
              same_shape=prior["surface"]==new["surface"],
              previous_review=o.get("camera_review"),source_mode=o["mode"])
    return proof,new


def preview(service,tid,rid,body):
    if (not isinstance(body,dict) or set(body)!={"binding","source","hash","revision"} or
            type(body["revision"]) is not int):
        raise ValidationError("请选择原始运行和新的相机版本")
    root=service.store.data_dir
    task=service.store.get_task(tid)
    state,snap=trace(folder(root,tid),rid)
    if (state["id"]!=body["source"] or body["hash"]!=state["hash"] or body["revision"]!=task["revision"]):
        raise ConflictError("运行或任务发生变化，请重新预演相机切换")
    proof,new=resolve(root,task,state,snap,body["binding"])
    ref=dict(source=state["id"],hash=state["hash"],proof=fingerprint(proof))
    o=snap["options"]
    # Keep only settings for the draft. The previous signed receipt and
    # approval switches are deliberately excluded.
    fields=("mode","image_ids","pairs","resolution_m","dem_resolution_m","tile_size","matching",
            "auto_margin","map_spacing_m","custom_match","batch_size","blend","trace_m","sun_m","target_version")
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
    if proof["previous_review"] and not opts.get("camera_review"):
        raise ValidationError("原方案使用了平差后选片。请先用新版相机重新复核并应用像对，旧版覆盖估算不能沿用")
    proof.update(current_pairs=opts.get("pairs"),review=opts.get("camera_review"),
                 planned_ids=opts["image_ids"],source_revision=snap["revision"])
    return proof
