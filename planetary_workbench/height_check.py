"""Freeze a read-only comparison of DEMs with withheld, ungridded laser spots."""
from contextlib import closing
import csv
from pathlib import Path
import re

from . import laser, laser_inspections, laser_points, laser_split, production_derived as derived
from .archive_files import attrs
from .auditstate import atomic_json, fingerprint
from .domain import ValidationError
from .production import directory, digest, locked
from .store import now

DEFAULTS = dict(purpose="tune", diameter_m=0., alert_m=None, steep_deg=20., confirm_final=False)
SCRIPTS = ("height_check.py", "height_residuals.py", "terrain_raster.py", "production_raster.py",
           "terrain_model.py", "coverage_metrics.py")


def _scripts(opts):
    if opts.get("external"):
        return (*SCRIPTS,"height_external.py")
    if opts["purpose"]=="check":
        return (*SCRIPTS,"laser_inspections.py")
    return SCRIPTS


def settings(raw):
    base = {"mode", "parent_id", "collection", "reviewed", "step_id"}
    if "external" in raw:
        if raw["external"] is not True or raw.get("purpose")!="check" or raw.get("diameter_m",0)!=0:
            raise ValidationError("外部检核表仅限冻结后的逐点检查，不能调参、拟合或按激光光斑取样")
        base.add("external")
    if set(raw)-base-DEFAULTS.keys() or not base.issubset(raw):
        raise ValidationError("请选择已完成的 DEM 和冻结的激光点分组")
    for key, pat in (("collection", "[a-f0-9]{32}"), ("reviewed", "[a-f0-9]{64}"),
                     ("step_id", "(?:dem(?:-[a-f0-9]{16})?|merged)")):
        if not isinstance(raw[key], str) or not re.fullmatch(pat, raw[key]):
            raise ValidationError("请选择当前任务中的 DEM 和完整的整轨版本")
    opts = {**DEFAULTS, **raw}
    if opts["purpose"] not in ("tune", "check"):
        raise ValidationError("只允许调参验证组或最终检查组参与检验")
    if opts["confirm_final"] is not (opts["purpose"] == "check"):
        raise ValidationError("请在成果与参数已冻结后明确确认使用最终检查轨道。调参时请选择调参验证组")
    for field, label, low, high in (("diameter_m", "光斑直径", 0, 200),
                                     ("alert_m", "逐点高差提示值", .001, 10000),
                                     ("steep_deg", "陡坡分界角", 0.1, 89.9)):
        v = opts[field]
        if field == "alert_m" and v is None:
            continue
        if type(v) not in (int, float) or not low <= v <= high:
            raise ValidationError(f"{label}须在 {low} 到 {high} 之间")
    return opts


def _proof(root, tid, opts, region, grid, verify=None):
    base = directory(directory(root, "laser"), tid)
    if opts.get("external"):
        from . import height_external
        return height_external.proof(base,opts,region,grid)
    path, meta, split = laser.partition(base, opts["collection"], opts["reviewed"], verify)
    if meta["frame"] not in ("MOON_ME_DE421", "MOON_ME", "RDR_product"):
        raise ValidationError("点表坐标框架未核实。请确认月球 ME 框架及高程基准后重新导入")
    if (meta["region_hash"] != fingerprint(region) or meta["area"]["proj"] != grid["proj"]
            or meta["area"]["radius_m"] != grid["radius_m"] or grid["radius_m"] != 1737400):
        raise ValidationError("点集与成果的区域、月球投影或半径不同，请选择同一研究区的点集")
    purpose = opts["purpose"]
    compare=laser_split.comparison_only(split)
    if compare and purpose!="tune":
        raise ValidationError("该点集仅作高程对照，不能用于最终检查。请改用调参对照或选择有终检轨道的点集。")
    part = split["summary"][purpose]
    if not part["core"]:
        raise ValidationError(laser_split.LABELS[purpose]+"组在研究区内没有可用光斑，请更换冻结点集或用途")
    orbits = [k for k,role,n,total in split["groups"] if role == purpose and n]
    if len({row[0] for row in split["groups"]}) != len(split["groups"]) or not orbits:
        raise ValidationError("控制、调参、终检必须按整轨隔离，请核对分组版本")
    db = path / "spots.db"
    if not db.is_file() or db.is_symlink():
        raise ValidationError("激光点集缺失或已被替换，请恢复原始点集")
    evidence = dict(collection=meta["id"], name=meta["name"], reviewed=split["reviewed"],
                    frozen=split["created"], source=meta["source_hash"], sha256=meta["sha256"],
                    kind=meta["kind"], frame=meta["frame"], purpose=purpose, attrs=attrs(db.stat()),
                    n=part["core"], orbits=len(orbits), orbit_version=fingerprint(orbits),
                    cells=part["cells"], area=meta["area"]["cells"], bounds=meta["area"]["bounds"],
                    declared=meta["stats"]["declared"], unflagged=meta["stats"]["unflagged"])
    if compare:
        evidence["comparison_only"]=True
    return path, split, evidence


def _lineage(root, source, evidence):
    """Tie any fitted control surface to the exact split the user chose."""
    from . import joint_adjustment as joint
    tag = source.get("camera_solution")
    reasons = []
    tuned = source.get("weight_source", {}).get("tune")
    if tuned:
        used = tuned["laser"]
        if any(used[k] != evidence[k] for k in ("collection", "reviewed", "source", "sha256")):
            raise ValidationError("融合权重使用过调参组。请选择同一冻结分组，防止调参轨道进入终检")
        reasons.append("该调参组已参与融合权重拟合，调参高差只用于同点对照。" if evidence["purpose"]=="tune"
                       else "融合用同点源的调参组估计权重。本组整轨隔离，仍可能受共同轨道改正影响。")
    if tag:
        parts=tag.get("components",[tag])
        if not parts or not all(c.get("binding") and c.get("network_sha256") for c in parts):
            raise ValidationError("上游 DEM 缺少完整的分组相机版本，无法排除控制轨道")
        for part in parts:
            key = part["binding"]
            folder = joint._work(joint._run(root, source["task_id"], key["run_id"]), key["id"])
            state, model = joint._read(folder)
            if (state["solution_sha256"] != key["solution_sha256"] or state["version"] != key["version"]
                    or state["network_sha256"] != part["network_sha256"]):
                raise ValidationError("相机解和上游 DEM 版本不一致")
            control = model.get("laser")
            if control:
                if any(control[k] != evidence[k] for k in ("collection", "reviewed", "source", "sha256")):
                    raise ValidationError("该相机使用过激光控制面。请选平差时冻结的原点集，避免控制轨道进入检验")
                reasons.append("相机用同一点源的控制组求解，本次只读取其他整轨。轨道改正仍可能相关。")
        if tag.get("surface", {}).get("kind") == "radius_cube":
            reasons.append("相机使用过形状面，无法排除其包含同源测高资料。")
    else:
        reasons.append("旧运行没有联合相机解的完整溯源，无法排除相关性。")
    if source.get("reference") or source["options"].get("use_lola"):
        reasons.append("使用过参考地形。配准及参考地形补缺处的高差只反映一致性。")
    if (source.get("rework",{}).get("preprojected")
            or any("map_spacing_m" in row for row in source.get("rematch",{}).get("history",[]))):
        reasons.append("局部重匹配使用过参考地形预投影，无法排除与测高点同源的影响。")
    if evidence["kind"] in ("xyzi","pgda60","pgda80"):
        reasons.append("点云经共同改正，整轨留出仍可能有相关性。")
    if evidence["declared"] or evidence["unflagged"]:
        reasons.append("含声明的轨号或未提供逐点质量标志，需复核点源。")
    return list(dict.fromkeys(reasons))


def _history(path):
    return laser_inspections.receipt(path)


def _archive(root,source,create=False):
    """A source can have many jobs and many clips, but only one first exposure."""
    if not isinstance(source,str) or not re.fullmatch(r"[0-9a-f]{64}",source):
        raise ValidationError("激光点来源摘要无效")
    try:
        return directory(directory(directory(root,"laser"),".inspections",create),source,create)
    except KeyError:
        if create:
            raise
        return None


def _source_check(root,folder,source,assessment=""):
    archive=_archive(root,source)
    shared=archive and _history(archive)
    local=_history(folder)
    if shared and shared["assessment"]!=assessment:
        return shared
    return local or shared


def previous_check(root,folder,source,*,assessment="",poll=lambda:None):
    first=_source_check(root,folder,source,assessment)
    if folder.parent.name!="datasets" or first and first["assessment"]!=assessment:
        return first
    # An exact replay of an old receipt may still overlap another legacy check.
    return laser_inspections.lookup(root,folder,source,assessment=assessment,poll=poll) or first


def inherit_check(root,source_root,folder,source):
    """Bring legacy per-collection exposure receipts forward, never edit the source."""
    first=_source_check(source_root,folder,source)
    if first:
        archive=_archive(root,source,True)
        with locked(archive/"inspection.lock",wait=True):
            if _history(archive) is None:
                atomic_json(archive/"final-inspection.json",first)


def _expose(root,folder,source,validation,run_id,*,poll=lambda:None):
    archive=_archive(root,source,True)
    with locked(archive/"inspection.lock",wait=True),locked(folder/"inspection.lock",wait=True):
        shared=_history(archive)
        local=_history(folder)
        if not validation["repeated"] and any(
                i and i.get("assessment")!=validation["assessment"] for i in (shared,local)):
            raise ValidationError(laser_inspections.STALE)
        record=dict(assessment=validation["assessment"],run=run_id,created=now())
        prior=None
        if folder.parent.name=="datasets":
            prior=laser_inspections.lookup(root,folder,source,claim=record,
                                           repeated=validation["repeated"],poll=poll)
        first=shared or local or prior or record
        if shared is None:
            atomic_json(archive/"final-inspection.json",first)
        if local is None:
            atomic_json(folder/"final-inspection.json",first)


def verify(run, plan, full=False, poll=lambda: None):
    path, split, proof = _proof(run.parents[2], plan["task_id"], plan["options"],
                                plan["region"], plan["grids"]["output"], poll if full else None)
    if proof != plan["laser"]:
        raise ValidationError("检验光斑或冻结版本发生变化，已停止使用")
    return path, split


def prepare(catalog, task, report, opts, path, state, source, invalid):
    root = catalog.store.data_dir
    step = next((s for s in state["completed"] if s["id"] == opts["step_id"] and s["kind"] == "dem"), None)
    if not step or step["id"] in invalid:
        raise ValidationError("该 DEM 尚未完成或已失效，请恢复成果或选择其他已完成步骤")
    if opts["purpose"] == "check" and state["status"] not in ("succeeded", "partial"):
        raise ValidationError("终检需要已经结束的运行，请先完成生产再冻结检验")
    result = step["result"]
    if result.get("unit") != "m" or result.get("height_reference") != "sphere_1737400":
        raise ValidationError("上游成果缺少相对月球 1737400 米球面高程依据，请先核实基准和单位")
    grid = source["grids"].get("dem") or source["grids"]["output"]
    if opts["diameter_m"] > grid["resolution_m"] * 16:
        raise ValidationError("光斑跨越超过 16 格，请核对米制直径及当前 DEM 格距")
    external=opts.get("external")
    rule=source.get("laser_preflight")
    if not external and rule and (not rule["compatible"] or
                                  any(opts[k]!=rule[k] for k in ("collection","reviewed"))):
        raise ValidationError(rule["message"])
    base, split, proof = _proof(root, task["id"], opts, task["region"], grid)
    if external:
        from . import height_external
        reasons=height_external.lineage(root,source,split)
    else:
        reasons = _lineage(root, source, proof)
    if proof.get("comparison_only"):
        reasons.insert(0,"仅作高程对照。区内高差只供比较，不参与平差或融合权重拟合，不能作为独立精度。")
    target = (source.get("targets") or {}).get("settings", {}).get("vertical_m")
    files, layers = [], []
    roles = [("product","最终 DEM" if "fusion" in result else "立体 DEM")]
    if "fusion" in result:
        roles.append(("stereo", "纯立体融合"))
        for key, label in (("nac","仅 NAC"), ("shadowcam","仅 ShadowCam")):
            if key in result["fusion"]["by_sensor"]:
                roles.append((key,label))
        files.append(derived.registered(path, step, "fill"))
    for role, title in roles:
        spec = derived.registered(path, step, role)
        layers.append(dict(role=role, label=title, sha256=spec["sha256"]))
        files.append(spec)
    parent = derived.freeze_parent(path, state, [step], files)
    options_hash = fingerprint(dict(upstream=parent, laser=proof, options=opts))
    previous = previous_check(root,base,proof["source"],assessment=options_hash) if opts["purpose"]=="check" else None
    repeated = bool(previous and previous.get("assessment") != options_hash)
    if external:
        repeated |= height_external.exposure(root,split,options_hash)
    if repeated:
        reasons.append("部分点位或观测组曾用于其他检验。更改点号、摘取子集或换任务不能恢复盲检。"
                       if external else "点源、终检轨道或光斑与以往终检重合。本次只作对照。如需盲检，请选未使用过的整轨。")
    label = "仅作高程对照" if proof.get("comparison_only") else laser_split.LABELS[opts["purpose"]]
    warnings = reasons + ["按光斑中心及所选直径取样。邻域不完整即缺测，点覆盖率不代表面积覆盖率。",
                           "点源与轨道系统误差尚未独立核实。仅报告有样本位置的高差，不能判定全域绝对精度。"]
    scripts = {k:digest(Path(__file__).with_name(k)) for k in _scripts(opts)}
    if external:
        label="外部点检核"
        warnings=reasons+["仅使用外部检核表，按点位双线性取样。缺少必要邻域就记缺测。"
                          "来源独立性依赖使用声明与可核实的记录，仅对有值样本报告高差。"]
        warnings.append(f"剔除区外点 {proof['outside']} 个。参照高程 σ 最大 {proof['max_sigma_m']:g} m，"
                        f"平面单轴 σ 最大 {proof['max_sigma_xy_m']:g} m。统计包含参照误差和坡度影响。")
        if target is not None and proof["max_sigma_m"]>=target:
            warnings.append("部分参照点的高程标准差不小于目标 RMSE，样本高差不能证明产品达标。")
    pixels = grid["width"]*grid["height"]
    return dict(title="DEM 高程检验 · "+label, grids=dict(output=grid), images=[], reference=None,
                estimate=proof["n"]*(2100+len(layers)*140)+pixels*25, upstream=parent, laser=proof,
                layers=layers, warnings=warnings, algorithm=scripts,
                validation=dict(role=label, target_m=target, related=reasons, repeated=repeated,
                                assessment=options_hash, camera=(source.get("camera_solution") or {}).get("binding"),
                                **({"components":source["camera_solution"]["components"]}
                                   if (source.get("camera_solution") or {}).get("components") else {})))


def steps(plan):
    if plan["options"].get("external"):
        return [dict(id="residuals", kind="height_check", index=None, tools=["python"],
                     label="外部点高差及分源检核", dependencies=[])]
    return [dict(id="residuals", kind="height_check", index=None, tools=["python"],
                 label="逐光斑高程检验与同点对照", dependencies=[])]


def _safe(cell):
    if isinstance(cell, str) and cell.lstrip().startswith(("=", "@", "+", "-")):
        return "'"+cell
    return cell


def export_points(path, split, purpose, expected, output, poll):
    # The raster interpreter never receives a DB handle or the other groups.
    columns = ("id", "orbit", "product", "version", "channel", "utc", "quality", "lon", "lat",
               "x", "y", "height", "cell", "solar", "slope")
    n = 0
    with closing(laser_points.readonly(path/"spots.db")) as db, output.open("x", encoding="utf8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(columns)
        for rec in laser_split.selected(db, split, purpose):
            if not rec["core"]:
                continue
            if not n % 2048:
                poll()
            writer.writerow([_safe(rec[k]) for k in columns])
            n += 1
    if n != expected:
        raise ValidationError("研究区内留出光斑数量与冻结分组不符，未发布检验结果")


def request(ctx, paths):
    plan = ctx.plan
    external=ctx.opts.get("external")
    for name in _scripts(ctx.opts):
        if digest(Path(__file__).with_name(name)) != plan["algorithm"].get(name):
            raise ValidationError("检验版本发生变化，请重新检查方案")
    folder, split = verify(ctx.run, plan)
    if ctx.opts["purpose"] == "check":
        # Mark exposure before the first final value can be read. Reusing
        # these orbits on another output does not restore blind status.
        if not external:
            ctx.save(activity="核对终检轨道和光斑是否曾用于其他版本")
        _expose(ctx.run.parents[2],folder,plan["laser"]["source"],plan["validation"],ctx.run.name,
                poll=getattr(ctx,"poll",lambda:None))
    if external:
        from . import height_external
        height_external.exposure(ctx.run.parents[2],split,plan["validation"]["assessment"],True,plan["validation"]["repeated"])
        ctx.save(activity="核对外部点、观测组和历史记录")
        height_external.export(split,ctx.work/"spots.csv")
    else:
        ctx.save(activity="提取研究区内的高程对照光斑" if plan["laser"].get("comparison_only") else
                 "核对整轨隔离，提取研究区内的"+plan["validation"]["role"]+"光斑")
        export_points(folder, split, ctx.opts["purpose"], plan["laser"]["n"], ctx.work/"spots.csv", ctx.poll)
    files = {r["role"]:paths[r["id"]] for r in plan["upstream"]["files"]}
    req = dict(layers=plan["layers"], files=files, validation=plan["validation"], laser=plan["laser"])
    ctx.save(activity="逐点采样，核对共同有效位置与未检验范围")
    return req, "height_residuals.py"

