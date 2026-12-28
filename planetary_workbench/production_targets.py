"""按任务保存的生产目标。估算、产品覆盖检查和独立精度检验分开记录。"""
import json
import math

from .domain import ConflictError, ValidationError
from .production_grid import pixel_size
from .store import now


PRESETS = {
    "trial": ("快速试算", 40, 10, 80, 1),
    "standard": ("标准生产", 10, 2, 95, 1),
    "precise": ("高精度", 5, 1, 98, 2),
    "joint": ("极区与多源", 10, 2, 95, 2),
    "reference": ("已有 DEM 正射", 10, 2, 98, 1),
    "repair": ("局部补测", 10, 2, 100, 1),
}


def presets():
    return {key: dict(title=label, values=dict(preset=key, dem_m=dem, dom_m=dom,
                        coverage=coverage, repeat=repeat, vertical_m=None, horizontal_m=None,
                        max_gap_m2=None, fills=[], budget=None, seconds_per_mpx=None))
            for key, (label, dem, dom, coverage, repeat) in PRESETS.items()}


def validate(data):
    if not isinstance(data, dict) or set(data)-{"repeat_basis"} != set(presets()["standard"]["values"]):
        raise ValidationError("生产目标字段不完整，请重新打开生产目标")
    if data.get("repeat_basis","pairs") not in ("pairs","disjoint"):
        raise ValidationError("请选择合格像对或互不共景像对作为 DEM 覆盖次数依据")
    if not isinstance(data["preset"], str) or data["preset"] not in PRESETS:
        raise ValidationError("请选择生产预设")
    if type(data["repeat"]) is not int or not 1 <= data["repeat"] <= 8:
        raise ValidationError("最低有效覆盖次数须为 1–8 的整数")
    if (not isinstance(data["fills"], list) or any(k not in ("lola", "interpolate") for k in data["fills"])
            or len(set(data["fills"])) != len(data["fills"])):
        raise ValidationError("补缺方式须选择 LOLA、局部插值或均不选")
    result = dict(data, dem_m=pixel_size(data["dem_m"]), dom_m=pixel_size(data["dom_m"]))
    # Avoid changing the hashes of legacy targets and their downstream snapshots.
    if result.get("repeat_basis")=="pairs":
        del result["repeat_basis"]
    for field, minimum, maximum, name in (
        ("coverage", .001, 100, "目标覆盖率（%）"),
        ("horizontal_m", .01, 10000, "平面 RMSE（米）"),
        ("vertical_m", .01, 10000, "高程 RMSE（米）"),
        ("max_gap_m2", 0, 1e14, "最大连续缺口（平方米）"),
        ("budget", 0, 1e16, "新增下载预算（字节）"),
        ("seconds_per_mpx", .001, 86400, "相同工序每百万输入像元耗时（秒）"),
    ):
        value = data[field]
        if value is None and field != "coverage":
            continue
        if type(value) not in (float, int) or not minimum <= value <= maximum:
            raise ValidationError(f"{name}须在 {minimum:g}–{maximum:g} 之间")
    if result["budget"] is not None:
        result["budget"] = math.floor(result["budget"])
    return result


def _record(db, task_id, version=None):
    if version is not None and (type(version) is not int or not 1 <= version < 2**63):
        raise ValidationError("请选择已保存的生产目标版本")
    row = db.execute("SELECT version,saved_at,settings FROM production_targets WHERE task_id=? "
                     "AND (? IS NULL OR version=?) ORDER BY version DESC LIMIT 1",
                     (task_id, version, version)).fetchone()
    if row is None:
        if version is not None:
            raise ValidationError("本任务没有该生产目标版本，请重新打开任务")
        return dict(version=0, saved_at=None, settings=None)
    return dict(version=row["version"], saved_at=row["saved_at"], settings=json.loads(row["settings"]))


def get(store, task_id, version=None):
    with store.connection() as db:
        store._active_task(db, task_id)
        return _record(db, task_id, version)


def freeze(store, task_id, version):
    if version is None:
        raise ValidationError("生产目标未保存，请保存后再使用")
    record = get(store, task_id, version)
    if not record["settings"]:
        raise ValidationError("该版本已停用目标，请重新打开任务")
    return record


def save(store, task_id, data):
    if (not isinstance(data, dict) or set(data) != {"version", "settings"}
            or type(data["version"]) is not int):
        raise ValidationError("请重新载入生产目标后保存")
    settings = validate(data["settings"]) if data["settings"] is not None else None
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        store._active_task(db, task_id)
        current = _record(db, task_id)
        if data["version"] != current["version"]:
            raise ConflictError("生产目标已在其他窗口更新，关闭后重新打开以载入最新版本")
        if settings != current["settings"]:
            db.execute("INSERT INTO production_targets(task_id,version,saved_at,settings) VALUES(?,?,?,?)",
                       (task_id, data["version"] + 1, now(), json.dumps(settings, allow_nan=False)))
        return _record(db, task_id)


def selection_inputs(opts, record):
    """共用目标时以冻结的版本为准，避免切换任务后隐式沿用旧值。"""
    values = record["settings"]
    opts.update(target=values["coverage"], repeat=values["repeat"], budget=values["budget"])
    opts.pop("repeat_basis",None)
    if opts["mode"]!="single" and values.get("repeat_basis")=="disjoint":
        opts["repeat_basis"]="disjoint"
    if opts["mode"] == "precision":
        if values["vertical_m"] is None:
            raise ValidationError("请先在生产目标中填写高程 RMSE，或改用同源立体模式")
        if not isinstance(opts.get("precision", {}), dict):
            raise ValidationError("请核对精度预估参数")
        opts["precision"] = dict(opts.get("precision", {}), spacing=values["dem_m"],
                                 rmse=values["vertical_m"], allow_lola="lola" in values["fills"])


def predict(snapshot):
    """按用户以同机同工序记录的吞吐量估时。无依据的量保持未知。"""
    settings = snapshot["targets"]["settings"]
    opts = snapshot["options"]
    if "trial" in opts:
        snapshot["budget"].update(input_mpx=None, estimated_seconds=None)
        return
    mode = opts["mode"]
    warnings = snapshot["warnings"]
    for key, goal, name in (
        ("resolution_m", "dem_m" if mode == "dem" else "dom_m", "输出像元"),
        ("dem_resolution_m", "dem_m", "DEM 格距"),
    ):
        if key in opts and opts[key] != settings[goal]:
            warnings.append(f"{name}为 {opts[key]:g} m，与生产目标 {settings[goal]:g} m 不同。可在「生产目标」重新套用")
    repeat = settings["repeat"]
    images = snapshot["images"]
    if "pairs" in opts:
        warnings.append("多像对分别验收。共景可能导致误差相关，立体覆盖次数与无共景保障分开报告")
        if settings.get("repeat_basis")=="disjoint":
            warnings.append(f"DEM 按每格至少 {repeat} 对互不共景验收。同次曝光的左右片归为同一观测。")
    elif mode in ("stereo_dom", "dem") and repeat > 1:
        warnings.append(f"本次只生成 1 对的 DEM，需合并其他合格像对后再检查 {repeat} 次覆盖")
    elif mode in ("dom", "mosaic", "ortho") and len(images) < repeat:
        warnings.append(f"仅有 {len(images)} 景输入，达不到至少 {repeat} 景覆盖")
    rate = settings["seconds_per_mpx"]
    def pixels(image):
        width,height=image.get("samples"),image.get("lines")
        if type(width) is int and type(height) is int and width>0 and height>0:
            return width*height
        return None
    counts=[pixels(image) for image in images]
    if "pairs" in opts:
        by_id=dict(zip(opts["image_ids"],counts))
        counts=[by_id[p[k]] for p in opts["pairs"] for k in ("left","right")]
    snapshot["budget"].update(input_timing(counts,rate))


def input_timing(counts, rate):
    if not counts or not all(counts):
        return dict(input_mpx=None,estimated_seconds=None)
    megapixels=sum(counts)/1e6
    return dict(input_mpx=round(megapixels,5), estimated_seconds=math.ceil(megapixels*rate) if rate else None)


def support_goal(snapshot):
    """Only the sampling rule is required by the local or isolated raster worker."""
    settings=(snapshot.get("targets") or {}).get("settings") or {}
    if settings.get("repeat",1)<=1:
        return {}
    basis=settings.get("repeat_basis","pairs") if snapshot["options"]["mode"]=="terrain_fusion" else "observations"
    return {"support_goal":dict(repeat=settings["repeat"],basis=basis)}


def _repeat_coverage(hist, repeat, n, valid):
    if (not isinstance(hist,(list,tuple)) or not hist or any(type(v) is not int or v<0 for v in hist)
            or sum(hist)!=n or sum(hist[1:])!=valid):
        return None
    return 100*sum(hist[repeat:])/n


def _gap_area(value, missing):
    # 原始无值区和次数不足区都按整格计数，有缺口时面积不可能为零。
    if (type(value) in (int,float) and math.isfinite(value) and value>=0
            and (missing>0)==(value>0)):
        return value
    return None


def check(snapshot, completed, invalid=()):
    """只对确有依据的栅格检查。拒绝用影像数、回投误差或 DEM 格距证明独立精度。"""
    if (snapshot.get("targets") or {}).get("settings") is None:
        return None
    record = snapshot["targets"]
    settings = record["settings"]
    by_id = {s["id"]: s for s in snapshot["steps"]}
    images = snapshot["images"]
    observations = {(i.get("sensor"), i.get("observation")) for i in images if i.get("observation")}
    independent_ids = bool(images) and len(observations) == len(images)
    results = []
    for step in completed:
        if step["id"] in invalid or step["result"].get("candidate"):
            continue
        kind = by_id[step["id"]]["kind"]
        if kind not in ("dem", "mosaic", "ortho", "geometry", "dom_fusion"):
            continue
        stats = step["result"].get("raster") or {}
        final=stats
        fusion=step["result"].get("fusion")
        display=step["result"].get("display")
        # 融合层不能用补缺或仅供显示的最终栅格代替纯立体、可用影像统计。
        if ((kind=="dom_fusion" and not display) or
                (kind=="dem" and snapshot.get("options",{}).get("mode")=="terrain_fusion" and not fusion)):
            continue
        if fusion is not None:
            stats=fusion.get("stereo") or {}
        elif display is not None:
            stats=display.get("eligible") or {}
        n,valid,resolution=stats.get("area_pixels"),stats.get("valid_pixels"),stats.get("resolution_m")
        if (type(n) is not int or n<=0 or type(valid) is not int or not 0<=valid<=n
                or type(resolution) not in (int,float) or not math.isfinite(resolution) or resolution<=0):
            continue
        is_dem = kind == "dem"
        spacing = settings["dem_m" if is_dem else "dom_m"]
        repeat = settings["repeat"]
        histogram = stats.get("source_count_histogram")
        pct = 100 * valid / n
        multi = None
        if fusion:
            counts=fusion.get("histogram")
            def coverage(key):
                hist=counts.get(key) if isinstance(counts,dict) else None
                return _repeat_coverage(hist,repeat,n,valid)
            basis=settings.get("repeat_basis","pairs")
            multi=coverage(basis)
        elif repeat == 1:
            multi = pct
        elif is_dem or kind in ("ortho", "geometry"):
            multi = 0
        else:
            measured=_repeat_coverage(histogram,repeat,n,valid)
            if independent_ids or display or measured==0:
                multi=measured
        gap = _gap_area(stats.get("largest_gap_m2"),n-valid)
        limit = settings["max_gap_m2"]
        # A count histogram alone does not describe the location of weak cells.
        # Retain the original hole statistic for legacy reports.
        support=stats.get("support_gap") or {}
        rule=basis if fusion else "observations"
        support_gap=gap if repeat==1 or multi==pct else None
        if (multi is not None and isinstance(support,dict) and support.get("repeat")==repeat and support.get("basis")==rule
                and type(support.get("missing_pixels")) is int
                and support.get("missing_pixels")==n-round(multi*n/100)):
            support_gap=_gap_area(support.get("largest_gap_m2"),support["missing_pixels"])
        threshold_gap=support_gap if fusion or display or (histogram and independent_ids) else gap
        gap_ok=None if limit is None or threshold_gap is None else threshold_gap<=limit
        if limit is not None and gap is not None and gap>limit:
            gap_ok=False
        results.append(dict(id=step["id"], label=by_id[step["id"]]["label"], kind=kind,
                            spacing=stats["resolution_m"], spacing_target=spacing,
                            spacing_ok=stats["resolution_m"] <= spacing, coverage=pct,
                            repeat_coverage=multi, coverage_ok=None if multi is None else multi >= settings["coverage"],
                            largest_gap_m2=gap, largest_support_gap_m2=support_gap, gap_ok=gap_ok,
                            accuracy_target=settings["vertical_m" if is_dem else "horizontal_m"],
                            accuracy_status="not_evaluated"))
        if display or fusion:
            filled=final.get("valid_pixels")
            complete=(100*filled/n if type(filled) is int and 0<=filled<=n and final.get("area_pixels",n)==n else None)
            results[-1].update(basis="usable" if display else "stereo",completeness=complete)
        if fusion:
            results[-1].update(repeat_basis=basis,pair_coverage=coverage("pairs"),
                observation_coverage=coverage("observations"),disjoint_coverage=coverage("disjoint"))
    result=dict(version=record["version"], results=results, settings=settings)
    if snapshot.get("output_scope")=="images":
        result["output_scope"]="images"
    subset=snapshot.get("grids",{}).get("output",{}).get("partition_scope")
    if subset:
        result["partition_ids"]=subset["tile_ids"]
    return result


def require_stereo(snapshot, completed):
    """Automatic ortho must pass the same frozen coverage tests as result review."""
    if (snapshot.get("targets") or {}).get("settings") is None:
        return
    report=check(snapshot,completed)
    goal=report["settings"]
    row=next((item for item in report["results"] if item["id"]=="merged" and item.get("basis")=="stereo"),None)
    issues=[]
    if not row:
        issues.append("缺少纯立体支撑记录")
    else:
        if not row["spacing_ok"]:
            issues.append(f"DEM 格距 {row['spacing']:g} m 超过目标 {row['spacing_target']:g} m")
        if row["coverage_ok"] is not True:
            basis="互不共景" if goal.get("repeat_basis")=="disjoint" else "合格"
            measured=row["repeat_coverage"]
            evidence="未核验" if measured is None else f"{measured:.5g}%"
            issues.append(f"≥{goal['repeat']} 对{basis}覆盖 {evidence}，要求 ≥{goal['coverage']:g}%")
        if goal["max_gap_m2"] is not None and row["gap_ok"] is not True:
            area=row["largest_support_gap_m2"]
            evidence="未核验" if area is None else f"{area:g} m²"
            issues.append(f"最大连续支撑缺口 {evidence}，上限 {goal['max_gap_m2']:g} m²")
    if issues:
        raise ValidationError(f"生产目标 v{report['version']} 未通过，已停止自动正射。" + "。".join(issues)
                              + "。请核对支撑图并补选像对，或人工复核后单独设置正射。")
