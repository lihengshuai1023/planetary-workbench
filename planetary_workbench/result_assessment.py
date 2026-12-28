"""Read-only, product-specific evidence for the results summary.

All numbers refer to the frozen run. A completed process, a gap-free display and
a small image residual are deliberately not grades of absolute accuracy.
"""
import math
import re

from . import production, production_targets, result_review
from .domain import ValidationError
from .result_issues import REASONS
from .result_report import height_evidence, height_reference_issue, terrain_proximity
from .result_view import check_keys

KIND = {"dem":"DEM", "ortho":"DOM", "mosaic":"DOM", "dom_fusion":"DOM", "geometry":"球面投影"}
# Manual analysis remains available when automatic analysis has no budget.
RECORD_ERRORS = (OSError, ValueError, IndexError, TypeError, KeyError, AttributeError, OverflowError)


def _count(n):
    return type(n) is int and n >= 0


def _number(n):
    return type(n) in (float, int) and 0 <= n < math.inf


def _counts(stats, grid):
    if not isinstance(stats, dict):
        return None
    area, valid = stats.get("area_pixels"), stats.get("valid_pixels")
    res = stats.get("resolution_m")
    if (not _count(area) or not 0 < area <= grid["width"]*grid["height"]
            or not _count(valid) or valid > area
            or (res is not None and (not _number(res) or not math.isclose(res, grid["resolution_m"])))):
        return None
    return dict(area=area, valid=valid, missing=area-valid)


def _spatial(d, grid):
    """Reject cropped or internally inconsistent indexes, including empty AOIs."""
    if not d or d.get("clipped") is not False:
        return None
    counts = _counts(dict(area_pixels=d.get("pixels"),valid_pixels=d.get("valid")), grid)
    gap = d.get("gap") or {}
    if not counts or not all(_count(x) for x in (
            d.get("missing"), d.get("valid_risk"), gap.get("count"), gap.get("interior"),
            gap.get("interior_cells"), gap.get("largest"))):
        return None
    m, n = counts["missing"], gap["count"]
    i, cells = gap["interior"], gap["interior_cells"]
    if (d["missing"] != m or d["valid_risk"] > counts["valid"] or
            not 0 <= i <= n <= m or not i <= cells <= m-(n-i) or
            bool(i) != bool(cells) or bool(n-i) != bool(m-cells) or
            not gap["largest"] <= m or bool(m) != bool(gap["largest"])):
        return None
    return dict(counts=counts, interior=i, edge=n-i, interior_cells=cells, edge_cells=m-cells,
                largest=gap["largest"], flagged=d["valid_risk"])


def _inspection(proof, step):
    """Summarise by evidence type, never pick the most favourable error."""
    z = step["kind"] == "dem"
    rows = [r for r in proof["vertical" if z else "planar"] if r["step"] == step["id"]]
    incomplete = step["id"] in proof["incomplete"]
    usable = []
    conflicts = False
    for r in rows:
        if z and r.get("stats_conflict"):
            conflicts = incomplete = True
            continue
        if not _count(r["n"]) or not _count(r["total"]) or r["n"] > r["total"]:
            incomplete = True
            continue
        if not r["n"]:
            continue
        level = r["status"]
        if not _number(r["rmse"]) or level not in (
                ("held_out","external_samples","tuning","correlated","reused","dependent") if z
                else ("external_samples","tune","dependent","relative")):
            incomplete = True
            continue
        orbits = r.get("orbits")
        if z and (not _count(orbits) or not 1 <= orbits <= r["n"]):
            orbits = None
        if z:
            level=height_evidence(r,independent=r.get("external_independent"))
        elif level=="external_samples" and r.get("purpose")!="check":
            level="dependent"
        target = r.get("target_m")
        meets = r.get("sample_target")
        note = (r.get("target_note") or height_reference_issue(r)) if z else None
        sample = (meets if level=="external_samples" and type(meets) is bool and not note
                  and _number(target) and target > 0 and meets == (r["rmse"] <= target) else None)
        ident=r.get("id")
        if not isinstance(ident,str) or not re.fullmatch("[0-9a-f]{32}" if z else "[0-9a-f]{64}",ident):
            ident=None
        usable.append(dict(id=ident,status=level, n=r["n"], total=r["total"], rmse=r["rmse"],
                           groups=orbits if z else None, grouped=bool(r.get("external")),
                           sample_target=sample, target_m=target if sample is not None else None))
        if note:
            usable[-1]["target_note"]=note
        if z and r.get("sampling_source") in ("matched","snapshot") and _number(r.get("diameter_m")):
            usable[-1].update(diameter_m=r["diameter_m"],sampling_source=r["sampling_source"])
        peak=r.get("peak")
        if (z and isinstance(peak,dict) and _number(peak.get("magnitude")) and
                _number(peak.get("share")) and peak["share"]<=1):
            usable[-1]["peak"]=peak
            if r.get("tendency") and peak["share"]<.5:
                usable[-1]["tendency"]=r["tendency"]
        if level=="tuning" and r.get("comparison_only") is True:
            usable[-1]["comparison_only"]=True
    summary = dict(records=len(rows), usable=len(usable), incomplete=incomplete,
                   exceeded=sum(e["sample_target"] is False for e in usable))
    if conflicts:
        summary["stats_conflict"]=True
    if len(usable) == 1:
        summary["sample"] = usable[0]
    if z:
        summary["concentrated"]=sum(e["n"]>2 and e.get("peak",{}).get("share",0)>=.5 for e in usable)
        # Count records only. Repeated inspections can use exactly the same points.
        if len(usable)>1:
            summary["comparisons"]=sum(e.get("comparison_only") is True for e in usable)
            summary["trends"]=sum("tendency" in e for e in usable)
    if z and rows and not incomplete and all(r["n"]==0 and r["status"]=="not_evaluated"
            and r.get("comparison_only") is True for r in rows):
        summary["empty_comparison"]=True
    summary["external"] = sum(e["status"]=="external_samples" for e in usable)
    summary["held"] = sum(e["status"]=="held_out" for e in usable)
    summary["single_track"] = z and any(e["groups"]==1 and not e["grouped"] for e in usable)
    summary["single_group"] = z and any(e["groups"]==1 and e["grouped"] for e in usable)
    summary["unknown_groups"] = z and any(e["groups"] is None for e in usable)
    return summary


def _basis(kind, result, mode, grid, counts, warnings):
    """Separate final completeness from what is eligible for the mapping goal."""
    if kind == "dem" and (mode == "terrain_fusion" or "fusion" in result):
        fusion = result.get("fusion") or {}
        stereo = _counts(fusion.get("stereo"),grid)
        if not counts or not stereo or stereo["area"] != counts["area"] or stereo["valid"] > counts["valid"]:
            warnings.append("无法核对纯立体覆盖，补缺和人工采纳均不能计为立体观测。")
            return dict(type="stereo")
        fill, reviewed = fusion.get("fill") or {}, fusion.get("reviewed",{})
        sources = [fill.get("interpolation"), fill.get("lola"),
                   reviewed.get("nac",0), reviewed.get("shadowcam",0)]
        if (not all(map(_count,sources)) or set(fill)-{"interpolation","lola"} or set(reviewed)-{"nac","shadowcam"} or
                stereo["valid"]+sum(sources) != counts["valid"]):
            warnings.append("纯立体、补缺及人工采纳记录与最终格数无法核对，请查来源图。")
            return dict(type="stereo", valid=stereo["valid"], incomplete=True)
        direct = fusion.get("direct")
        return dict(type="stereo", valid=stereo["valid"], interpolation=sources[0], lola=sources[1],
                    reviewed=sum(sources[2:]), direct=direct if _count(direct) and direct<=stereo["valid"] else None)
    if kind == "dom_fusion":
        display = result.get("display") or {}
        usable = _counts(display.get("eligible"),grid)
        if not counts or not usable or usable["area"] != counts["area"] or usable["valid"] > counts["valid"]:
            warnings.append("缺少可核对的可用影像统计，显示有值不代表可用于量测。")
            return dict(type="usable")
        fallback = (display.get("counts") or {}).get("fallback")
        if not _count(fallback) or fallback+usable["valid"] != counts["valid"]:
            warnings.append("可用影像与回退格数无法和显示范围核对，请检查主景与质量图。")
            return dict(type="usable",valid=usable["valid"],incomplete=True)
        return dict(type="usable",valid=usable["valid"],fallback=fallback)
    return dict(type="raster",valid=counts and counts["valid"])


def _goal(report, step):
    if not report:
        return None
    settings = report["settings"]
    row = next((r for r in report["results"] if r["id"]==step),None)
    if not row:
        return dict(unknown=True)
    required = ["spacing_ok","coverage_ok"]
    if settings["max_gap_m2"] is not None:
        required.append("gap_ok")
    return dict(unknown=any(row[k] is None for k in required),
                below=[k for k in required if row[k] is False],
                repeat=settings["repeat"], repeat_basis=row.get("repeat_basis"),
                coverage=settings["coverage"], measured=row["repeat_coverage"],
                spacing=row["spacing_target"], gap_m2=settings["max_gap_m2"])

# A reason can overlap other reasons. Use the final mask for the missing count.
PRIORITY = ("inconsistent","conflict","rejected","screened","no_points","neighbour",
            "centre","outside","registration","spike","weak","seam","support","display",
            "unverified","indirect","unknown","fill")
ADVICE = {
    "spike":"查看异常位置，先对照原像和点云，陡坡也可能有真实高差。",
    "conflict":"先看高差冲突区，核对配准和像对来源后再决定是否采纳。",
    "centre":"先核对正射所用地形的空白位置，再决定是否补测。",
    "neighbour":"先看缺口周围的高程。中心有值时，插值邻域仍可能不完整。",
    "unknown":"先定位空白，再核对影像范围和上游记录。仅凭缺测不能判断缺少影像。",
    "unverified":"先看尚未检验的位置，确认相机、地形和配准依据。",
}


def _findings(step, counts, d):
    """Prefer spatial measurements. Large products can still have recorded evidence."""
    result = step["result"]
    support = result.get("terrain_support") or {}
    disp = (result.get("display") or {}).get("counts") or {}
    fallback = {k:v for k,v in (support.get("missing") or {}).items()
                if k in ("centre","neighbour","outside") and _count(v) and v<=counts["missing"]}
    fallback.update(inconsistent=(support.get("counts") or {}).get("contradictory"),
                    registration=disp.get("displacement"), unverified=disp.get("registration_unknown"),
                    conflict=(result.get("fusion") or {}).get("conflicts"))
    totals = (d or {}).get("totals") or {}
    review = (d or {}).get("review") or {}
    out = []
    for k in PRIORITY:
        n = totals.get(k) or fallback.get(k)
        if not _count(n) or not 0 < n <= counts["area"]:
            continue
        title, advice = REASONS[k][1:]
        # The reason can be the union of within-NAC, within-ShadowCam and
        # cross-source conflicts. Never open just the first subset for a total.
        mapped = _count(totals.get(k)) and totals[k] == n
        groups = [(name,rec) for name,rec in review.items() if rec.get("reason")==k and rec.get("windows")]
        category = (groups[0][0] if mapped and len(groups)==1 and groups[0][1].get("pixels",n)==n else None)
        if k=="neighbour" and not ((d or {}).get("kernel_verified") or support.get("verified")):
            title = "疑似地形邻域不全"
        if k=="fill" and step["kind"]!="dem":
            title = "正射受补缺地形影响"
        if k=="weak" and (result.get("fusion") or {}).get("fill"):
            title = "立体支撑次数不足"
        out.append(dict(code=k, pixels=n, title=title, advice=ADVICE.get(k,advice), category=category, mapped=mapped))
    return out


def _measurements(book, step, counts, d):
    """Use only this DEM's own stereo parent, never a neighbouring pair."""
    if step["kind"]!="dem" or not counts or step["result"].get("fusion"):
        return None
    stage = next(s for s in book.snap["steps"] if s["id"]==step["id"])
    parents = [book.steps[k] for k in stage.get("dependencies",[]) if k in book.steps
               and book.steps[k]["kind"]=="stereo" and k not in book.invalid]
    cloud = (parents[0]["result"].get("cloud") or {}) if len(parents)==1 else {}
    m = {}
    if cloud.get("region_cells")==counts["area"]:
        occupied = cloud.get("occupied_cells")
        if _count(occupied) and occupied<=counts["area"]:
            m["occupied"]=occupied
        ray = cloud.get("intersection_m") or {}
        if (_count(ray.get("count")) and ray["count"]>0 and ray["count"]==cloud.get("inside_points")
                and _number(ray.get("mean"))):
            m["point_mean_m"]=ray["mean"]
        cutoff=step["result"].get("triangulation_cutoff_m")
        if _number(cutoff) and cutoff>0:
            m["triangulation_cutoff_m"]=cutoff
    error = step["result"].get("intersection_error_m") or {}
    if (error.get("area_pixels")==counts["area"] and _count(error.get("valid_pixels"))
            and 0<error["valid_pixels"]<=counts["area"] and _number(error.get("mean"))):
        m["grid_mean_m"]=error["mean"]
    if d and d.get("direct") in ("record","cloud"):
        v = d["totals"]
        hit, empty, indirect = (v.get(k) for k in ("rejected","no_points","indirect"))
        if (all(_count(n) for n in (hit,empty,indirect)) and hit+empty<=counts["missing"]
                and indirect<=counts["valid"]):
            m.update(with_points=hit,without_points=empty,indirect=indirect,
                     unknown=counts["missing"]-hit-empty)
            gap=d.get("ungridded_ray_m")
            if (len(parents)==1 and d["direct"]=="record" and isinstance(gap,dict)
                    and _count(gap.get("n")) and 0<gap["n"]<=hit
                    and _number(gap.get("minimum")) and _number(gap.get("maximum"))
                    and gap["minimum"]<=gap["maximum"]):
                m["ungridded_ray_m"]={k:gap[k] for k in ("n","minimum","maximum")}
            if d.get("direct_unknown")==0:
                m["occupied"]=counts["valid"]-indirect+hit
    if m.get("with_points") and cloud.get("region_cells")==counts["area"]:
        if source:=_screening_source(book,step):
            m.update(can_screen=True,screen_bytes=source["bytes"])
    return m


def _screening_source(book, step):
    """Offer a check on demand only for a small, single stereo source."""
    if (step.get("kind")!="dem" or step["id"] in book.invalid or step["result"].get("fusion")
            or step["result"].get("candidate")):
        return None
    cutoff=step["result"].get("triangulation_cutoff_m")
    if cutoff is not None and (not _number(cutoff) or cutoff<=0):
        return None
    stage=next((s for s in book.snap["steps"] if s["id"]==step["id"]),{})
    parents=[sid for sid in stage.get("dependencies",()) if book.steps.get(sid,{}).get("kind")=="stereo"]
    if len(parents)!=1 or parents[0] in book.invalid:
        return None
    parent=book.steps[parents[0]]
    key,count=step["id"]+"/product",parents[0]+"/direct_count"
    a,b=book.layers.get(key),book.layers.get(count)
    if not a or not b or a["grid"]!=b["grid"]:
        return None
    grid=book.grids[a["grid"]]
    cloud=parent["result"].get("cloud") or {}
    files=[f for f in parent.get("files",()) if f["role"]=="product" and f["name"].endswith(".tif")]
    # Only the two small raster grids are read in full. Point clouds are
    # counted in 512 x 512 blocks on explicit expansion of the evidence.
    if (len(files)!=1 or "tiling" in grid or not 0<grid["width"]*grid["height"]<=1024**2 or
            not all(_count(cloud.get(k)) and cloud[k] for k in ("width","height","inside_points"))
            or not cloud["inside_points"]<=cloud["width"]*cloud["height"]<=12*1024**2):
        return None
    sizes=[t.get("size") for t in (a,b,files[0])]
    if not all(_count(n) and n>0 for n in sizes) or sum(sizes)>160*1024**2:
        return None
    return dict(key=key,count=count,parent=parents[0],file=files[0],cutoff=cutoff,bytes=sum(sizes),
                shape=[cloud["height"],cloud["width"]],inside=cloud.get("inside_points"))


def screening(views,book,query):
    """Recount original cloud returns in empty DEM cells, never regrid the DEM."""
    check_keys(query,("version","step","sha256","updated_at","attempt"))
    state=book.state
    if (query["version"]!=book.version or state["status"] in production.ACTIVE
            or any(state.get(k)!=query[k] for k in ("attempt","updated_at"))
            or not isinstance(query["step"],str)):
        raise ValidationError("运行版本发生变化，请刷新记录后再核对。")
    step=book.steps.get(query["step"])
    source=_screening_source(book,step) if step else None
    if not source or book.layer(source["key"])["sha256"]!=query["sha256"]:
        raise ValidationError("无法核实本版的小点云、原始落点或筛选记录，请刷新后再试。")
    book.verify()
    def cloud(full=False):
        folder=production.directory(production.directory(book.path,"results"),source["parent"])
        return production.artifact(folder,source["file"],full=full)
    point=cloud(True)
    for key in (source["key"],source["count"]):
        book.file(key,full=True)
    req=dict(action="screening",entry=book.entry(source["key"],mask=True),direct=book.entry(source["count"]),
             cloud=dict(path=str(point),attrs=source["file"]["attrs"]),shape=source["shape"],inside=source["inside"],
             cutoff=source["cutoff"])
    result=views.analysis.run(views.prefix(),req,seconds=90)
    cloud()
    book.file(source["key"])
    book.file(source["count"])
    book.verify()
    return dict(**query,run=book.rid,hash=state["hash"],evidence=result)


def _relative_adjustment(book):
    from .result_report import run_adjustment
    local = run_adjustment(book)
    if not local:
        return None
    data = next(r for r in book.state["completed"] if r["id"]=="bundle")["result"]
    values = []
    for camera in data.get("adjustment") or []:
        a,b = camera.get("initial") or {},camera.get("final") or {}
        if all(_number(c.get("median_px")) and _count(c.get("count")) and c["count"] for c in (a,b)):
            values.append(dict(before=a["median_px"],after=b["median_px"],n=b["count"],old_n=a["count"]))
    return dict(network=local.get("version"),pairs=values if len(values)==2 else [])


def _product(views, book, step, proof, targets):
    kind, sid = step["kind"], step["id"]
    key = sid+"/product"
    layer = book.layer(key)
    grid = book.grids[layer["grid"]]
    raw = step["result"].get("raster")
    counts = _counts(raw,grid)
    warnings = []
    d = spatial = None
    try:
        d, origin = views.issues.overview(book,key)
        if d is not None:
            spatial = _spatial(d,grid)
            if not spatial:
                origin = "unavailable"
    except RECORD_ERRORS:
        origin = "unavailable"
    # Recheck the product even when GDAL, ancillary data or scratch space failed.
    book.file(key)
    mismatch = bool(spatial and counts and counts != spatial["counts"])
    if mismatch:
        warnings.append("登记统计与当前栅格不符，请刷新记录并核对成果文件。")
        counts = spatial = None
    elif spatial and not counts:
        warnings.append("原记录缺少可核对的统计，覆盖按本版栅格重新计数。")
        counts = spatial["counts"]
    if not spatial:
        d = None
    if not counts and not mismatch:
        warnings.append("登记统计不足，请点「核查空间风险」核对栅格。大图可在地图上框选。")
    if origin == "unavailable" and counts:
        warnings.append("空间证据暂时无法读取，覆盖仅依据登记统计。请在成果地图重新核查。")
    if d and d.get("missing_evidence"):
        warnings.append("来源、风险或覆盖次数图不全，部分接缝风险未核对。")
    if d and d.get("kernel") and not d.get("kernel_verified"):
        warnings.append("插值邻域按现有地形和缺测形状推测，需核对原投影参数。")
    if kind in ("ortho","mosaic") and (note:=terrain_proximity(d)):
        warnings.append(note)
    if kind == "geometry":
        warnings.append("球面投影未消除地形位移，请用参考 DEM 正射后再做地物量测。")
    terrain = step["result"].get("terrain_support") or {}
    if terrain.get("fill_history") == "unknown":
        warnings.append("参考地形的补缺历史未核验。")
    mode = book.snap["options"]["mode"]
    basis = _basis(kind,step["result"],mode,grid,counts,warnings)
    issues = _findings(step,counts,d) if counts else []
    grade = _inspection(proof,step)
    goal = _goal(targets,sid) if basis.get("valid") is not None and not basis.get("incomplete") else None
    status, advice = _decision(kind,counts,basis,issues,goal,grade,spatial,warnings)
    scope={}
    if book.snap.get("output_scope")=="images":
        scope["output_scope"]="images"
        if counts and not counts["valid"]:
            status="影像出图范围内没有有效值"
            if not issues:
                advice="定位空白区，核对有效信号、匹配和地形支撑。"
    subset = grid.get("partition_scope") or book.grids.get("output",{}).get("partition_scope")
    if spatial:
        del spatial["counts"]
    return dict(**scope, id=sid, sha256=layer["sha256"], kind=kind, name=KIND[kind], label=layer["step_title"],
                status=status, advice=advice, warnings=warnings, origin=origin, spacing=grid["resolution_m"],
                partitioned=bool(subset), counts=counts, spatial=spatial, basis=basis, findings=issues,
                inspection=grade, goal=goal, measurements=_measurements(book,step,counts,d))


def _decision(kind, counts, basis, issues, goal, grade, spatial, warnings):
    if not counts:
        return "统计待核对", warnings[0]
    if not counts["valid"]:
        return "研究区没有有效值", issues[0]["advice"] if issues else "定位空白区，核对输入与研究区是否重叠。"
    if basis.get("valid") is None or basis.get("incomplete"):
        return "来源待核对", warnings[-1]
    if not basis["valid"]:
        if basis["type"] == "stereo":
            return "缺少纯立体覆盖", "请核对像对和补缺来源，当前高程不能作为纯立体结果。"
        return "仅有回退显示", "请复核影像质量与遮挡，补选可用正射影像。"
    if grade["exceeded"]:
        return "样本误差超出目标", "在下方「核对本版检验记录」查看超限位置和取样依据。"
    prominent = next((r for r in issues if r["code"] not in ("unknown","unverified","indirect","fill")),None)
    if prominent:
        return prominent["title"], prominent["advice"]
    if goal and goal.get("below"):
        reasons = {"spacing_ok":"格距偏大","coverage_ok":"覆盖不足","gap_ok":"连续缺口过大"}
        return reasons[goal["below"][0]], "查看指标差距，先核对范围和覆盖次数，再调整成图方案。"
    if counts["missing"]:
        if spatial and not spatial["interior"]:
            return "缺口均触边", "先核对边界处的影像和地形范围，再决定是否补测。"
        return "有缺口", "先定位缺口，核对本次覆盖是否足以用于目标区域。"
    if kind == "geometry":
        return "仅供球面定位", "如需量测地物位置，请用参考 DEM 重新正射。"
    if issues:
        return "来源需复核", issues[0]["advice"]
    if basis["valid"] < counts["valid"]:
        if basis["type"]=="usable":
            return "含低质量回退", "先查看回退位置，定量量测请查分源原值。"
        return "含补缺或人工采纳", "对照纯立体和最终地形，核对新增高程的来源。"
    if (goal and goal.get("unknown")) or warnings or grade["incomplete"]:
        return "依据不全", "展开依据，补查缺少的记录。"
    if grade.get("concentrated"):
        if grade["usable"]>1:
            return "高差受单点影响较大", "查看标有单点占比的检验，核对最大高差位置和周边地形。"
        return "高差受单点影响较大", "打开检验记录，点「定位最大高差」核对该点和周边地形。"
    return ("统计范围内均有值", "查看样本分布后再判断量测用途。" if grade["external"] or grade["held"]
            else "需要量测时，请用独立检查点核验"+("高程。" if kind=="dem" else "平面位置。"))


def assess(views, book, query):
    """At most one elevation product and one image; no automatic sweep across scenes."""
    from . import stereo_geometry
    check_keys(query,("steps","status","attempt","updated_at"),("stereo_peer",))
    peer=query.get("stereo_peer")
    if peer is not None and not stereo_geometry.candidates(peer):
        raise ValidationError("请选择本任务的双景成图记录。")
    state, snap = book.state, book.snap
    opts = snap["options"]
    if (state["status"] in production.ACTIVE or "trial" in opts or "trial_pairs" in opts
            or any(state.get(k) != query[k] for k in ("attempt","updated_at","status"))):
        raise ValidationError("运行尚未结束或记录已变化，请刷新后重新核对。")
    ids = query["steps"]
    if not isinstance(ids,list) or not 1 <= len(ids) <= 2 or not all(isinstance(s,str) for s in ids):
        raise ValidationError("请分别选择一个高程成果和一个影像成果。")
    steps = []
    for sid in ids:
        s = book.steps.get(sid)
        if not s or s["kind"] not in KIND or sid in book.invalid or s["result"].get("candidate"):
            raise ValidationError("成果记录失效或仅为临时候选，请刷新并核对步骤。")
        steps.append(s)
    if len({s["kind"]=="dem" for s in steps}) != len(ids):
        raise ValidationError("每次只核对一项高程和一项影像成果。")
    try:
        proof = result_review.quality(views,book,set(ids))
    except RECORD_ERRORS:
        proof = dict(planar=[], vertical=[], incomplete=ids)
    try:
        targets = production_targets.check(snap,state["completed"],book.invalid)
    except RECORD_ERRORS:
        # A damaged optional historical goal must not hide extent or gap evidence.
        targets = dict(settings={},results=[])
    products = [_product(views,book,s,proof,targets) for s in steps]
    for step, product in zip(steps, products):
        if step["kind"] == "dem" and product.get("counts",{}):
            counts = product["counts"]
            evidence = proof if _count(counts.get("valid")) and counts["valid"] else None
            if geometry := stereo_geometry.inspect(views,book,step,peer,evidence=evidence):
                product["geometry"] = geometry
    book.verify()
    try:
        adjustment = _relative_adjustment(book)
    except RECORD_ERRORS:
        adjustment = None
        for p in products:
            p["warnings"].append("平差记录不完整，无法核对本次相机改正依据。")
    return dict(task_id=book.tid,run=book.rid,hash=state["hash"],revision=state["revision"],
                status=state["status"],attempt=state.get("attempt"),updated_at=state.get("updated_at"),
                version=book.version,products=products,adjustment=adjustment)
