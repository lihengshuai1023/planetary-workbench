"""Conservative, immutable repair variants of registered DEM and DOM jobs.

Normal parent remains the exact ortho or stereo batch. The comparison run
provides calibrated fields, unaffected tiles, and a provenance link. No inode
is shared. Keep this separate from checkpoint recovery of interrupted jobs.
"""
from datetime import datetime
import math
from pathlib import Path
import re

from .auditstate import fingerprint
from .domain import ValidationError
from . import production_derived as derived


def settings(raw,mode):
    if mode not in (derived.TERRAIN,derived.DISPLAY) or not isinstance(raw,dict):
        raise ValidationError("请从已完成的融合 DEM 或 DOM 上圈选返工范围")
    keys={"id","hash","window","action"}
    dom=mode==derived.DISPLAY
    actions=("lock","exclude") if dom else ("clear","interpolate","lola","accept","revoke")
    if dom:
        keys.add("step")
        if "vertices" in raw:
            keys.add("vertices")
    elif raw.get("action")=="interpolate":
        keys.add("diameter_m")
    elif raw.get("action") in ("accept","revoke"):
        keys.update(("sensor","reason"))
        reason=raw.get("reason")
        if (raw.get("sensor") not in ("nac","shadowcam") or not isinstance(reason,str)
                or not reason.strip() or len(reason)>180 or not reason.isprintable()):
            raise ValidationError("请选择复核来源，并用不超过 180 字说明采纳或撤回依据")
    if (set(raw)!=keys or raw.get("action") not in actions or not isinstance(raw["id"],str)
            or not re.fullmatch("[0-9a-f]{32}",raw["id"]) or not isinstance(raw["hash"],str)
            or not re.fullmatch("[0-9a-f]{64}",raw["hash"])):
        raise ValidationError("返工动作或父版本有误，请从运行记录重新打开")
    check_window(raw)
    if "diameter_m" in keys:
        d=raw["diameter_m"]
        if type(d) not in (int,float) or not 0<d<=2000:
            raise ValidationError("内洞最大直径需大于零且不超过 2000 米")
    return dict(raw)


def check_window(raw):
    window=raw["window"]
    if (not isinstance(window,list) or len(window)!=4 or
            any(type(v) is not int or v<0 for v in window) or min(window[2:])<1):
        raise ValidationError("请在原格网上框选非空的返工范围")
    if "vertices" in raw:
        from shapely.geometry import Polygon
        pts=raw["vertices"]
        if (not isinstance(pts,list) or not 3<=len(pts)<=512
                or any(not isinstance(p,list) or len(p)!=2 or
                       any(type(v) is not int or not 0<=v<=2**31-1 for v in p) for p in pts)):
            raise ValidationError("请在原图上沿像元边界绘制 3 至 512 个顶点")
        x,y,w,h=window
        poly=Polygon(pts)
        if (not poly.is_valid or not poly.area or len({tuple(p) for p in pts})!=len(pts)
                or poly.bounds!=(x,y,x+w,y+h)):
            raise ValidationError("接缝边界自交、顶点重复或外框不符，请撤销最后一点或重画")


def grow(g,win,n):
    x,y,w,h=win
    left,top=max(0,x-n),max(0,y-n)
    return [left,top,min(x+w+n,g["width"])-left,min(y+h+n,g["height"])-top]


def _tiles(g,window,edge):
    x,y,w,h=window
    a,b=x//edge*edge,y//edge*edge
    right=min(g["width"],math.ceil((x+w)/edge)*edge)
    bottom=min(g["height"],math.ceil((y+h)/edge)*edge)
    return [a,b,right-a,bottom-b],math.ceil((right-a)/edge)*math.ceil((bottom-b)/edge)


def _source(root,tid,op):
    from .production import directory,read_status,snapshot_for,inspect_report
    path=directory(directory(directory(root,"production"),tid),op["id"])
    state=read_status(path)
    if state["status"]!="succeeded" or state["hash"]!=op["hash"]:
        raise ValidationError("原版本未完整成功或已改变，请先核实运行记录")
    snap=snapshot_for(path,state)
    if (not state["completed"] or len(state["completed"])!=len(snap["steps"])
            or snap["steps"][-1]["id"] not in ("merged","display")):
        raise ValidationError("原运行没有完整的融合成果")
    report=inspect_report(path,state,snap["steps"][-1],state["completed"][:-1])
    if report!=state["completed"][-1]:
        raise ValidationError("原成果报告和登记版本不一致")
    files=[derived.registered(path,report,f["role"]) for f in report["files"] if f["role"]!="preview"]
    return snap,report,derived.freeze_parent(path,state,[report],files)


def _edit(win,g,op):
    x,y,w,h=win
    a,b=g["width"],g["height"]
    pts=op.get("vertices",[[x,y],[x+w,y],[x+w,y+h],[x,y+h]])
    return dict(step=op["step"],action=op["action"],vertices=[[u/a,v/b] for u,v in pts])


def _preview(plan,link,rule,window,prefix):
    """Count the exact edit support. Use the old selection and the requested original ortho."""
    from .production_inputs import check_source
    from .result_view import Reader
    scene=next(s for s in plan["scenes"] if s["step"]==rule["step"])
    files={f["role"]:f for f in link["files"]}
    from .dom_groups import origin
    source,step=origin(plan,scene)
    image=next(f for f in source["files"] if f["id"]==step+"/product")
    selected=next(s for s in plan["rework"]["statistics"]["sources"] if s["step"]==rule["step"])
    req=dict(action="seam_preview",grid=plan["grids"]["output"],window=window,
             rule=rule,scene=selected["id"],ortho=str(check_source(image)),
             layers={k:str(check_source(files[k])) for k in ("product","count","source") if k in files})
    if "weights" in files and "source" in files:
        req.update(weights=str(check_source(files["weights"])),sources=len(plan["scenes"]))
    reader=Reader()
    try:
        info=reader.run(prefix,req,seconds=120)
    finally:
        reader.close()
    if not info["area"]:
        raise ValidationError("所画接缝区没有覆盖研究区内的像元中心，请放大后重画")
    if not info["available"]:
        reason="锁定会使整区缺测" if rule["action"]=="lock" else "排除后也无法改善接缝"
        raise ValidationError(f"该影像在所画范围内没有可用原值，{reason}。请换一景或调整边界")
    return info


def _conflicts(plan,link,op,prefix):
    from .production_inputs import check_source
    from .result_view import Reader
    from .production import digest
    info=plan["rework"]["statistics"].get("weighting") or {}
    if (not prefix or not info.get("enabled") or info.get("issues") or
            info.get("version")!="local_plane_v1" or
            {g["sensor"] for g in plan["groups"]}!={"nac","shadowcam"}):
        raise ValidationError("仅可复核配准与证据齐全的双源局部调权版本，请先检查原融合结果")
    layers={f["role"]:str(check_source(f)) for f in link["files"]}
    reader=Reader()
    try:
        detail=reader.run(prefix,dict(action="terrain_review",grid=plan["grids"]["output"],
                          layers=layers,operation=op),seconds=120)
    finally:
        reader.close()
    if not detail["change"]:
        target="可采纳的强候选" if op["action"]=="accept" else "已采纳的冲突格"
        raise ValidationError(f"框内所选来源没有{target}。请核对来源和范围，普通复查格不能直接采用")
    plan["algorithm"]["terrain_review.py"]=digest(Path(__file__).with_name("terrain_review.py"))
    plan["rework"]["conflict_edit"]=detail
    name="NAC" if op["sensor"]=="nac" else "ShadowCam"
    action="采纳" if op["action"]=="accept" else "撤回"
    plan["title"]=f"DEM 冲突复核 · {action} {name} · {detail['change']} 格"
    plan["warnings"][0]=("只改变最终地形、来源及人工采纳标记。纯立体覆盖、像对贡献、支撑、风险和模型误差均保留。"
                         "未决或仅需复查的格不会写入。人工复核不证明高程精度。")


def _fill_preview(plan,link,op,prefix,conflict):
    from .production_inputs import check_source
    from .result_view import Reader
    repair=plan["rework"]
    if not prefix or repair["recompute"]>12:
        plan["warnings"].append("未逐格预演。请缩小到 12 个返工块内并确认科研环境可用，再核对预计增减。")
        return
    layers={f["role"]:str(check_source(f)) for f in link["files"]
            if f["role"] in ("product","source","fill","stereo","risks")}
    req=dict(action="terrain_fill_preview",grid=plan["grids"]["output"],operation=op,
             edge=repair["edge"],halo=repair["halo"],layers=layers,conflict_m=conflict)
    if op["action"]=="lola":
        req["reference"]=str(check_source(plan["reference"]))
    reader=Reader()
    try:
        info=reader.run(prefix,req,seconds=120)
    finally:
        reader.close()
    repair["fill_preview"]=info
    if not any(info[k] for k in ("gained","lost","changed","retagged")):
        plan["warnings"].append("当前规则预计不会改变高程或补缺标记。请核对选区及边界支撑，或改用补片和重匹配。")


def prepare(root,task,opts,plan,*,prefix=None):
    """Every field except the selected edit must be identical to the base."""
    from .production import digest
    from . import dom_fusion
    op=opts["rework"]
    snap,report,link=_source(root,task["id"],op)
    comparable=lambda o:{k:v for k,v in o.items() if k not in ("rework","refresh","rematch")}
    if (comparable(snap["options"])!=comparable(opts) or
            any(snap.get(k)!=plan.get(k) for k in ("upstream","additional_parents","grids","scenes","series","binding","ortho_bindings",
                         "images","camera_solution","reference","targets","groups","cell_pixels"))):
        raise ValidationError("原输入、范围、上游结果、相机或全局参数已变化，需要另开完整方案")
    g=plan["grids"]["output"]
    x,y,w,h=window=op["window"]
    W,H=g["width"],g["height"]
    if x+w>W or y+h>H:
        raise ValidationError("框选超出原成果范围")
    area=W*H
    note=plan["warnings"]
    opts0=snap.get("rework",{})
    repair=dict(source=link,step=report["id"],window=window,action=op["action"],
                generation=opts0.get("generation",0)+1)
    if (opts0.get("preprojected")
            or any("map_spacing_m" in row for row in snap.get("rematch",{}).get("history",[]))):
        repair["preprojected"]=True
    plan["rework"]=repair
    thumb=report["result"]
    if opts["mode"]==derived.DISPLAY:
        if op["step"] not in opts["ortho_ids"]:
            raise ValidationError("锁定或排除前请从该版本的正射列表中选择一景")
        sizes=len(plan["scenes"])
        edge=max(96,min(512,int(math.sqrt(1_600_000/sizes))))
        d=thumb["display"]
        if d.get("edge_px",edge)!=edge:
            raise ValidationError("父版分块尺寸已改变，请另开完整方案")
        if d.get("registration",{}).get("skipped_blocks",0) and not any(
                a["role"]=="registration_grid" for a in link["files"]):
            raise ValidationError("旧版本配准检查未覆盖全部窗口且没有冻结状态网格，请先另存一次完整融合")
        # 5 red/black ICM iterations move evidence at most ten cells.
        stride=d["cell_px"]
        halo=max(opts["feather_px"]*2+4,stride*12+8)
        if opts["blend"]=="adaptive":
            # Includes compact tone/quality support and six pixel label moves.
            halo+=36
        halo+=dom_fusion.display_halo(opts)
        edits=opts0.get("edits",[])+[_edit(window,g,op)]
        if len(opts["rules"])+len(edits)>100:
            raise ValidationError("已达 100 个接缝区域，请合并规则后另开完整版本")
        dom_fusion._rule(edits[-1],opts["ortho_ids"])
        repair.update(edits=edits,statistics={k:d[k] for k in ("registration","sources","cell_px")})
        repair["statistics"]["filter_method"]=d.get("filter_method","running")
        if prefix:
            support=_preview(plan,link,edits[-1],window,prefix)
            repair["support"]=support
            if support.get("loss"):
                note.append(f"所选规则预计至少失去 {support['loss']} 个原显示格。请核对边界或改选来源。")
        if "vertices" in op:
            repair["vertices"]=op["vertices"]
            note.append("仅按手绘多边形内的像元中心应用接缝规则。重算范围包含外框和融合邻域。")
        # A legacy render cannot be assumed numerically identical. Replay it
        # with the frozen calibration and check all nominally unaffected cells.
        repair["full_replay"]=d.get("patch_version")!=1 or any(
            snap.get("algorithm",{}).get(k)!=plan["algorithm"][k] for k in
            (["dom_model.py","dom_render.py"]+(["dom_transition.py"] if opts.get("transition") else [])
             +(["dom_profiles.py"] if opts.get("halo_guard") or opts.get("seam_tone") else [])
             +(["dom_seam_tone.py"] if opts.get("seam_tone") else [])
             +(["dom_review.py"] if opts.get("source_review") else [])
             +(["dom_pairs.py"] if opts.get("seam_pairs") else [])))
        note.append("沿用父版匀光、相对配准与相机。新规则只改变圈选地段及接缝、纹理与融合支撑所需邻域。")
        if repair["full_replay"]:
            note.append("旧版缺少相同的分块算法记录，将复算全图并核验影响范围外的值。无法保持一致时停止，原版保留。")
        repair["affected"]=grow(g,window,halo)
        note.append("按原位置核对新旧接缝。建议随后复核判读图与定量原值。")
        plan["title"]="局部接缝 · "+("锁定" if op["action"]=="lock" else "排除")+" "+op["step"]
    else:
        edge=384
        fills=(plan.get("targets") or {}).get("settings",{}).get("fills")
        if op["action"] in ("interpolate","lola") and fills is not None and op["action"] not in fills:
            raise ValidationError("该版生产目标未允许这种补缺。请保留缺测或修改目标后重新检查完整融合")
        if op["action"]=="lola" and not plan.get("reference",{}):
            raise ValidationError("原版未使用核验过的 LOLA，请先在完整融合中绑定参考地形")
        limit=op.get("diameter_m",0.)
        if limit>64*g["resolution_m"]:
            raise ValidationError(f"内洞最大直径不能超过 {64*g['resolution_m']:g} 米")
        halo=math.ceil(limit/g["resolution_m"])+3 if limit else 0
        repair.update(affected=window,full_replay=False,statistics=thumb["fusion"])
        if edits:=thumb.get("rematch_edits"):
            if not {"edit_index","edit_review"}<={f["role"] for f in link["files"]}:
                raise ValidationError("历史修改的复核图缺失，请核对原重匹配记录")
            repair["rematch_edits"]=dict(edits,inherited_from=edits.get("inherited_from",link["id"]))
        note[:]=["复用已核验的纯立体、各传感器、像对支撑和风险层。仅改变框内缺测或原有补缺格。"
                 "缺口跨选区边界、冲突、陡变或缺可靠边界时跳过插值，补缺不计入立体覆盖。",
                 "旧正射、融合和检验仍关联原版。使用新地形时需要重新正射并核验；独立检查必须重新核实样本隔离。"]
        if op["action"]=="lola":
            note.append("LOLA 补缺只用于完整率。不能使用同源测高点证明独立精度。")
        if op["action"] in ("accept","revoke"):
            _conflicts(plan,link,op,prefix)
        else:
            if "reviewed" in thumb["fusion"]:
                plan["algorithm"]["terrain_review.py"]=digest(Path(__file__).with_name("terrain_review.py"))
                note.append("保留此前人工采纳的冲突格。需要撤回时请选择复核冲突候选。")
            plan["title"]="DEM 局部返工 · "+{"clear":"撤去补缺","interpolate":"小内洞插值","lola":"LOLA 补缺"}[op["action"]]
        plan["estimate"]=max(area*(76+4*len(plan["groups"])),sum(f["size"] for f in link["files"])*2)+256*1024**2
    tiled,n=_tiles(g,repair["affected"],edge)
    total=math.ceil(W/edge)*math.ceil(H/edge)
    repair.update(halo=halo,read_window=grow(g,window,halo),tiled=tiled,edge=edge,blocks=total,
                  recompute=total if repair["full_replay"] else n,
                  seconds_reference=max(0.,(datetime.fromisoformat(report["finished_at"])-
                                              datetime.fromisoformat(report["started_at"])).total_seconds()))
    repair["estimated_seconds"]=round(repair["seconds_reference"]*(.4+.6*repair["recompute"]/total),1)
    if opts["mode"]==derived.TERRAIN and op["action"] in ("interpolate","lola","clear"):
        _fill_preview(plan,link,op,prefix,opts["conflict_m"])
    for script in ("production_rework.py","rework_raster.py"):
        plan["algorithm"][script]=digest(Path(__file__).with_name(script))
    note.append("新建独立运行与结果目录。重读并核验未改块，生成新的统计和预览。原版本可随时重开。")


def verify(run,snapshot,full,poll):
    from .production import digest
    from .production_inputs import check_source
    info=snapshot["rework"]
    job=snapshot["options"]["rework"]
    if job["id"]==run.name:
        raise ValidationError("返工来源不能指向当前版本")
    _,_,link=_source(run.parents[2],snapshot["task_id"],job)
    if link!=info["source"]:
        raise ValidationError("返工的父版本或文件登记已变化，原版保持不变")
    if full:
        for f in link["files"]:
            if digest(check_source(f),poll)!=f["sha256"]:
                raise ValidationError("父版本文件摘要变化，请核对 "+f["role"])


def request(ctx):
    from .production import digest
    from .production_inputs import check_source
    for name in ("production_rework.py","rework_raster.py"):
        if digest(Path(__file__).with_name(name))!=ctx.plan["algorithm"][name]:
            raise ValidationError("返工算法已变化，请重新检查方案")
    info=ctx.plan["rework"]
    paths={f["role"]:str(check_source(f)) for f in info["source"]["files"]}
    return {k:v for k,v in info.items() if k!="source"}|dict(files=paths)

