"""Bind an optional finer orthophoto series to a camera review.

Only same-task, nominal cameras from the same exposures and reference surface
can be paired. No ground control, final check, or corrected ortho is a source.
"""
import math
from pathlib import Path

from . import control_ground, control_partition, joint_orthos, joint_transfer as transfer
from .auditstate import fingerprint
from .control_network import _id
from .domain import ValidationError
from .production import artifact, digest, directory, invalid_steps, read_status, snapshot_for
from .production_inputs import check_source

WORKER=Path(__file__).with_name("ground_patches.py")
require=transfer.require


def fingerprint_method():
    return fingerprint([digest(WORKER),digest(control_ground.WORKER),
                        digest(WORKER.with_name("joint_remeasure.py"))])


def settings(request,resolution):
    keys={"run","radius_m","secondary_m","search_m"}
    require(isinstance(request,dict) and set(request)==keys,
            "请选择重测正射、两种窗口半径和搜索范围")
    _id(request["run"])
    require(all(type(request[k]) in (float,int) and 0<request[k]<=1e6 for k in keys-{"run"}),
            "请输入大于零的窗口半径和搜索半径，单位为米")
    a,b=(round(request[k]/resolution) for k in ("radius_m","secondary_m"))
    c=math.ceil(request["search_m"]/resolution-1e-10)
    require(6<=a<b<=160,
            f"两种窗口半径需对应 6–160 个正射像素（{6*resolution:g}–{160*resolution:g} 米），第二个窗口需更大")
    require(5<=c<=96,f"搜索半径需对应 5–96 个正射像素（{5*resolution:g}–{96*resolution:g} 米）")
    return dict(radius_px=a,second_px=b,reach_px=c)


def _selected(snapshot,state,source,products):
    require(state["status"]=="succeeded" and snapshot["options"]["mode"] in ("ortho","dom")
            and not snapshot.get("camera_solution") and "upstream" not in snapshot,
            "请选择已完成的原相机正射，不能使用平差后的影像")
    require(source["region_sha256"]==fingerprint(snapshot["region"]),
            "两次正射的研究区或内环不一致")
    names=[im["product_id"] for im in snapshot["images"]]
    require(len(names)==len(products)==len(set(products)) and set(names)==set(products),
            "两次正射的原始曝光清单不一致，请使用同批全部影像")
    grid=snapshot["grids"]["output"]
    require(grid["resolution_m"]<source["grid"]["resolution_m"],
            "请选择比当前构网格距更小的逐景正射")
    return control_partition.reuse(control_partition.describe(source["grid"],source["options"]),grid)


def choices(service,task,target,*,notes=None):
    """List possible runs cheaply, leaving file and camera proof to preview."""
    result=[]
    if notes is None:
        notes=[]
    if not target.get("camera") or not target.get("region_sha256"):
        notes.append("这版缺少原相机或研究区记录，请选择带完整来源的地形辅助控制网。")
        return result
    try:
        split=control_partition.describe(target["grid"],target["options"])
        if target.get("previous"):
            notes.append("已使用改正相机。请切换到原相机构建的控制网，避免重复改正。")
            return result
        if not split["tune"]:
            notes.append("原网没有调参格。请在构网时预留调参组，不能改用拟合或终检点。")
            return result
        prod=service.production
        original=prod._run(task,target["run"])
        snapshot=snapshot_for(original,read_status(original))
        names=[im["product_id"] for im in snapshot["images"]]
        listing=prod.list(task)
    except (OSError,ValueError,KeyError,TypeError,AttributeError,ValidationError):
        notes.append("无法读取构网时的正射或分组记录，请在运行与成果中核对原版正射。")
        return result
    if listing.get("issues"):
        notes.append("部分运行记录无法读取，请到运行与成果核对。")
    for st in listing["items"]:
        if st["id"]==target["run"]:
            continue
        label=st["id"][:8]
        try:
            folder=prod._run(task,st["id"])
            state=read_status(folder)
            snap=snapshot_for(folder,state)
            if snap["options"]["mode"] not in ("ortho","dom"):
                continue
            res=snap["grids"]["output"]["resolution_m"]
            if res>=split["resolution_m"]:
                continue
            label=f"{res:g} 米 · {label}"
            if state["status"]!="succeeded":
                message={"paused":"已暂停，请在运行与成果中继续","failed":"失败，请查看运行记录并重试",
                         "cancelled":"已停止，请重新运行","interrupted":"已中断，请检查断点"}.get(
                         state["status"],"尚未完成，请完成后刷新")
                notes.append(f"{label} · {message}")
                continue
            try:
                _selected(snap,state,target,names)
            except ValidationError as exc:
                notes.append(f"{label} · {exc}")
                continue
            result.append(dict(run=folder.name,resolution_m=res,created_at=st["created_at"]))
        except (OSError,ValueError,KeyError,TypeError,AttributeError,ValidationError):
            notes.append(f"{label} · 无法核对快照，请在运行与成果中检查该记录。")
    return result


def views(root,task,ref,source,mapping):
    folder=directory(directory(directory(Path(root),"production"),task),_id(ref))
    state=read_status(folder)
    snap=snapshot_for(folder,state)
    require(snap["task_id"]==state["task_id"]==task and state["id"]==ref,
            "正射归属或运行编号不一致")
    products=[m["product"] for m in mapping]
    split=_selected(snap,state,source,products)
    bad=invalid_steps(folder,state,snap)
    by_name={}
    steps={s["id"]:s for s in snap["steps"]}
    for item in state["completed"]:
        key=item["id"]
        stage=steps[key]
        if stage["kind"]!="camera" or key in bad:
            continue
        files=[f for f in item["files"] if f["role"]=="product"]
        name=snap["images"][stage["index"]]["product_id"]
        require(len(files)==1 and name not in by_name,"正射缺少唯一相机文件")
        by_name[name]=dict(path=str(artifact(folder/"results"/key,files[0])))
    require(by_name.keys()==set(products),"部分相机已变化，请检查所选重测正射的运行记录")
    bundle=control_ground._bindings(folder,state,snap,bad,[by_name[p] for p in products])
    done={s["id"]:s for s in state["completed"]}
    bundle["products"]=products
    bundle["units"]=[done[ref["step"]]["result"]["unit"] for ref in bundle["ortho"]]
    return bundle,split


def anchors(net,tracks,source):
    """Read original, unedited observations only, per link, in measurement order."""
    for key,t in tracks.items():
        require(t["purpose"]=="tune","重测只对调参点开放")
        item=net.get("overrides",{}).get(key,{})
        points={m["index"]:m for m in item.get("measures",[]) if m["active"]}
        for a,b in t["edges"]:
            positions=None
            if (a in points and b in points and item.get("status")=="tune" and
                    all((points[i]["sample"],points[i]["line"])==tuple(t["sl"][i]) for i in (a,b))):
                try:
                    ev=joint_orthos.observation(net,item,[a,b],points)
                    joint_orthos.locations(ev,source["grid"],False,129)
                    positions=ev["xy"]
                except ValidationError:
                    pass
            yield (key,a,b),positions


def prepare(root,task,request,source,net,tracks,mapping,originals,cameras):
    require(isinstance(request,dict),"请选择较细的逐景正射")
    bundle,split=views(root,task,request.get("run"),source,mapping)
    fine=transfer.originals(root,task,bundle,dict(images=bundle["camera"]))
    pairs=transfer.correspond(originals,fine,cameras,
                              excluded=[m["prior"] for m in mapping if m.get("component",0) is None])
    for pair,m in zip(pairs,mapping,strict=True):
        if "component" in m:
            pair["component"]=m["component"]
    require(all(m["product"]==f["product"] and m["prior"]==f["prior"]
                for m,f in zip(mapping,pairs,strict=True)), "重测相机与原版顺序不符")
    res=bundle["grid"]["resolution_m"]
    params=settings(request,res)
    count=sum(bool(xy) for _,xy in anchors(net,tracks,source))
    require(count,"没有保留原始正射位置的直接调参点。请用地形辅助构网，原像编辑后不能沿用旧位置")
    opts=source["options"]
    return dict(request=request,base_run=source["run"],settings=params,grid=split["grid"],shift_m=split["shift_m"],
                count=count,run_sha256=bundle["run_sha256"],binding=fingerprint(bundle),
                sensor_pairs=pairs,algorithm=fingerprint_method(),
                thresholds={k:opts[k] for k in ("correlation","peak_gap","consistency","ground_px","roundtrip_px")})


def verify(root,plan,source,prior,cameras,poll,advance):
    detail=plan["remeasure"]
    bundle,_=views(root,plan["task_id"],detail["request"]["run"],source,plan["scene_map"])
    require(fingerprint(bundle)==detail["binding"],"重测正射、相机或地形版本变化，请重新核对")
    for pair in detail["sensor_pairs"]:
        i=pair["target"]
        poll()
        advance(f"核对重测相机和正射 {i+1}/{len(bundle['ortho'])} · {pair['product']}")
        transfer.verify_pair(prior["images"][pair["prior"]],bundle["camera"][i],cameras[i],
                             pair,poll,prior_verified=True)
    for record in [bundle["terrain"],*bundle["ortho"]]:
        require(digest(check_source(record),poll)==record["sha256"],"重测正射或地形内容与冻结版本不符")
    return bundle


def unchanged(bundle):
    for record in [bundle["terrain"],*bundle["ortho"],*bundle["camera"]]:
        check_source(record)

