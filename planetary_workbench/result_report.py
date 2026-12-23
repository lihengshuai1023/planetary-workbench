"""Portable science record. Never serialise a task, run snapshot or log verbatim."""
from pathlib import Path
import re

from .auditstate import fingerprint
from . import production_targets
from .result_issues import REASONS
from .store import now

SCHEMA="lunar-quality/1"
STATS="n orbits bias median rmse mae nmad p90 p95 minimum maximum exceeded"
RASTER=("resolution_m area_pixels valid_pixels missing_pixels coverage_percent largest_gap_pixels "
        "largest_gap_m2 min max mean source_count_histogram")
SETTINGS=("mode resolution_m dem_resolution_m tile_size nac_spice confirm_calibrated confirm_ortho "
          "bundle windows auto_margin matching blend balance fallback transition halo_guard seam_tone seam_pairs guard_edges max_shift_px favour_texture "
          "feather_px seam_cost rules ortho_ids purpose diameter_m alert_m steep_deg step_id surface "
          "min_angle pixel_sigma position_sigma maximum_ray_error maximum_lr maximum_sigma conflict_m "
          "edge_pixels cell_pixels min_points max_bias_m align use_lola fill_lola interpolate_m "
          "local_review pair_ids trace_m sun_m sun_guided source_review weighting weight_base tune_run")
GROUPS=("stereo interpolation lola mixed steep gentle unknown_slope sunward nightward unknown_solar")
KINDS=dict(dem="DEM",ortho="单景正射",geometry="球面投影",mosaic="正射镶嵌",dom_fusion="显示融合",
           terrain_pair="单对质检",reference="参考地形",height_check="高程检验")


def safe(value):
    """Reject embedded local paths/URIs/control characters in free text.
    Geometry, field names and generated relative output references are separate.
    """
    if isinstance(value,str):
        if (len(value)>260 or any(ord(c)<32 for c in value) or "\\" in value
                or re.search(r"""(?:^|[\s:=：（(\["'，·])/(?!$)|://|^~/|(?:^|/)\.\.(?:/|$)|~?/+(?:home|tmp|mnt|media|var|run|etc|opt|root|Users|srv|data|Volumes|private)/""",value)):
            return "未列出"
        return value
    if isinstance(value,(tuple,list)):
        return [safe(i) for i in value]
    if isinstance(value,dict):
        return {str(k):safe(v) for k,v in value.items() if safe(str(k))==str(k) and
                str(k).lower() not in ("token","key","password","api_key","authorization","secret","path","name","file","directory","environment","argv","command","args","stdout","stderr",
                          "log","logs","stdout_tail","stderr_tail","error","url","absolute_path","message")}
    return value


def subset(d,keys):
    return {k:safe(d[k]) for k in keys.split() if k in d} if d else {}


def validation(report):
    data=subset(report,"status purpose diameter_m steep_deg alert_m quadrature repeated assessment "
                       "coverage_cells n_common cells related target_m")
    data["absolute"]="not_evaluated"
    data["layers"]=[]
    for src in report.get("layers",[]):
        row=subset(src,"role label sha256 count valid coverage reasons lost gained")
        for k in ("stats","all_common","paired","paired_final"):
            row[k]=subset(src.get(k),STATS) or None
        data["layers"].append(row)
    data["groups"]={k:dict(count=r.get("count"),stats=subset(r.get("stats"),STATS) or None)
                    for k,r in report.get("groups",{}).items() if k in GROUPS.split()}
    return data


def assessment(report):
    data=subset(report,"unit height_reference intersection_error_m blend algorithm alignment candidate rematch_scope reused_from")
    if report.get("raster"):
        data["raster"]=subset(report["raster"],RASTER)
    if report.get("validation"):
        data["validation"]=validation(report["validation"])
    if report.get("fusion"):
        f=report["fusion"]
        data["fusion"]={**subset(f,"histogram counts flags source_codes shared conflicts sources alignment risks registration weighting direct disjoint_multiple"),
                        "stereo":subset(f.get("stereo"),RASTER)}
    if report.get("display"):
        d=report["display"]
        data["display"]={**subset(d,"counts weights_per_source flags cell_px series appearance refinement registration transition seam_pairs solar edge_rule source_review"),
                         "eligible":subset(d.get("eligible"),RASTER),
                         "sources":[subset(q,"id step product series selected offset low median high noise") for q in d["sources"]]}
    for key,fields in (("screening","pair_id valid raw_pixels accepted_pixels counts flags geometry scope"),
                       ("rematched","generation method strategy core source direct delta eligible_area target"),
                       ("rematch_conflicts","original remaining with_stereo without_stereo new_inside new_outside"),
                       ("rematch_delta","product stereo risks fill support"),
                       ("terrain_support","kernel verified flags counts missing available trace clear solar terrain_source fill_history"),
                       ("refresh","changed gained lost stable changed_layers unchanged_tiles blocks recomputed verified reasons full_replay affected retained_transfer"),
                       ("rework","changed gained lost stable changed_layers unchanged_tiles blocks recomputed verified seam_edit")):
        if key in report:
            data[key]=subset(report[key],fields)
    return data


def image_evidence(image,state):
    record=subset(image,"id product_id instrument observation sensor level samples lines unit start stop "
                        "attached_camera camera_sha256 label_sha256")
    record["sha256"]=state.get("input_hashes",{}).get(image.get("id"))
    kernels=[]
    for field in ("lro_archive","lro_support"):
        for kind,item in image.get(field,{}).items():
            if isinstance(item,dict):
                name=Path(item.get("name") or item.get("path") or "").name
                kernels.append(dict(kind=safe(kind),file=safe(name),**subset(item,"md5 sha256 start stop size")))
    if kernels:
        record["kernels"]=kernels
    return record


def execution(book):
    s,r=book.snap,book.state
    stages={q["id"]:q for q in s["steps"]}
    checks=production_targets.check(s,r["completed"],book.invalid)
    settings=subset((s.get("targets") or {}).get("settings"),
                    "dem_m dom_m vertical_m horizontal_m coverage repeat max_gap_m2 fills")
    camera=s.get("camera_solution") or {}
    link=s.get("upstream") or {}
    rework=s.get("rework") or {}
    env=s.get("environment",{})
    history=[]
    for step in r["completed"]:
        if step["id"] in book.invalid:
            continue
        frozen=stages[step["id"]]
        history.append(dict(**subset(frozen,"id kind index dependencies tools"),
            results=assessment(step.get("result") or {}),
            files=[subset(f,"role size sha256") for f in step["files"]],
            record_sha256=fingerprint(step)))
    evidence={}
    if "weight_source" in s:
        weights=s["weight_source"]
        trial=weights.get("tune",{})
        evidence["weight_source"]=dict(baseline=subset(weights["source"],"id hash revision"),
            calibration=subset(trial,"prior points orbits fallback diameter_m mean_squared_difference"),
            group=subset(trial.get("laser"),"collection reviewed sha256 purpose orbit_version n"),
            validation=subset(trial.get("source"),"id hash revision"))
    if s.get("camera_review") or s.get("selection_forecast"):
        from .pair_evidence import report
        evidence["selection_evidence"]=safe(report(s,r,book.invalid))
    return dict(**evidence,id=book.rid,revision=s["revision"],version=book.version,status=r["status"],
        plan_sha256=r["hash"],region_sha256=fingerprint(s.get("region")),schema=s.get("schema"),software=s.get("version"),
        mode=s["options"]["mode"],parameters=subset(s["options"],SETTINGS),
        upstream=subset(link,"id hash revision"),rework=subset(rework,"action step window source_id diameter_m vertices support affected generation full_replay halo"),
        parent=subset(rework.get("source"),"id hash revision"),
        rematch=subset(s.get("rematch"),"history group window core locate affected generation strategy method margin reused"),
        match_parent=subset(s.get("rematch",{}).get("source"),"id hash revision"),
        refresh=subset(s.get("refresh"),"old_parent window project affected edge blocks recompute reasons"),
        comparison=subset(s.get("refresh",{}).get("source"),"id hash revision"),
        camera=subset(camera.get("binding") or s.get("binding"),"run_id version id solution_sha256"),
        network_sha256=camera.get("network_sha256"),
        shape=subset(camera.get("surface"),"sha256 kind"),
        cameras=[subset(c,"id product_id sha256 correction camera_sha256 adjustment_sha256") for c in camera.get("updated",[])],
        sources=[image_evidence(im,r) for im in s["images"]],
        reference=subset(s.get("reference"),"id sha256 height_reference unit"),
        laser=subset(s.get("laser"),"collection reviewed sha256 kind frame purpose n orbit_version"),
        tool_versions=safe(env.get("versions",{})),auxiliary=safe(env.get("auxiliary",{})),
        grids={k:{**subset(g,"name width height extent resolution_m radius_m proj"),"wkt":g["wkt"],
                    "aoi":g.get("mask")} for k,g in book.grids.items()},
        invalid=list(book.invalid),history=history,targets=settings,
        evaluation=[{k:safe(v) for k,v in item.items() if k!="label"} for item in (checks or {}).get("results",[])])


def layer_info(book,key):
    a=book.layer(key)
    fields="id step role kind title type unit sensor sha256 size grid bands codes bits height_reference"
    return dict(run=book.rid,**subset(a,fields))


def planar_data(r,include_points):
    """Expose aggregate evidence by default. No local paths or free-text provenance."""
    from .auditstate import fingerprint
    out=subset(r,"id schema created purpose frame evidence reasons notes limit_m stats groups cells target_m meets_sample_target area_accuracy")
    out.update(raster_sha256=r["basis"]["sha256"],source_fingerprint=fingerprint(r["source"]),
               registration=(r.get("peer") or {}).get("sha256"))
    if include_points:
        out["rows"]=[]
        for i,p in enumerate(r["rows"],1):
            data=subset(p,"id status lon_deg lat_deg sigma_xy_m column row ref_column ref_row light sensor product terrain quality east_m north_m radial_m")
            x,y=p["image"].get("xy") or (None,None)
            u,v=p["ref"].get("xy") or (None,None)
            data.update(index=i,image_x=x,image_y=y,ref_x=u,ref_y=v,
                        over=(p["radial_m"]>r["limit_m"] if p["status"]=="ok" and r["limit_m"] is not None else None))
            out["rows"].append(data)
    return out


def make(books,key,opts,rasters,qa,assets):
    root=books[0]
    status=root.state["status"]
    focus=layer_info(root,key)
    rec=root.steps[focus["step"]]
    result=assessment(rec["result"])
    validation_info=result.get("validation")
    scope="sampled" if validation_info else "area"
    overview=result.get("raster",{})
    complete=overview.get("coverage_percent")
    raw=result.get("fusion",{}).get("stereo",{}).get("coverage_percent")
    usable=result.get("display",{}).get("eligible",{}).get("coverage_percent")
    if focus["kind"]=="dem" and not result.get("fusion") and not result.get("candidate"):
        raw=complete
    if result.get("candidate"):
        basis="重匹配候选含外扩，未经逐对筛选与替换。仅供复核，请用重新融合后的 DEM 进行验收。"
        complete=None
    elif raw is not None and "fusion" in result:
        basis="格网化纯立体覆盖单独统计。局部插值和 LOLA 补缺仅计入最终完整率。"
    elif focus["kind"]=="height_check":
        basis="有检核值的格网比例反映取样分布。高差为 DEM 减 LOLA，缺测格不视为零误差。"
    elif focus["kind"]=="dom_fusion":
        basis="可用来源覆盖与含回退的显示完整率分列。定量原值按传感器和物理单位分开。"
    else:
        basis="研究区按冻结网格的像元中心统计，剔除外部和内环。格网有值不保证每格有直接量测。"
    runs=[execution(b) for b in books]
    target=next((r for r in runs[0]["evaluation"] if r["id"]==focus["step"]),{})
    limitations=[basis,"栅格值与覆盖率按各自单位报告。分辨率、交会误差和相对残差不能证明独立绝对精度。"]
    if not target:
        limitations.append("本步骤未记录可直接核对的生产目标。")
    if qa["diagnostic"]:
        d=qa["diagnostic"]
        if d.get("kernel") and not d.get("kernel_verified"):
            limitations.append("插值邻域依据旧成果掩膜反推，实际核尚未核验。")
        if d.get("spike_step_m"):
            limitations.append("相邻高差风险可能包含真实地形，未据此删除原值。")
    if validation_info:
        limitations.extend(validation_info.get("related",[]))
    if status!="succeeded" or root.invalid:
        limitations.append("本次只交付仍有效的已完成步骤，整次生产未完全通过。")
    return dict(schema=SCHEMA,produced_at=now(),primary=focus,scope=scope,unit_length="m",
        reference=dict(body="Moon",radius_m=1737400,coordinates="零基行列，中心偏移 0.5，东经为正"),
        status=dict(run=status,coverage=target.get("coverage_ok"),spacing=target.get("spacing_ok"),
            gap=target.get("gap_ok"),absolute="not_evaluated",
            evidence=validation_info["status"] if validation_info else "not_evaluated"),
        coverage=dict(stereo_percent=raw,eligible_percent=usable,complete_percent=complete,
            target_percent=runs[0]["targets"].get("coverage"),repeat_percent=target.get("repeat_coverage")),
        issues=qa["diagnostic"],sample_issues=qa.get("largest",[]),map=qa["map"],
        reasons={k:dict(bit=n,title=t,action=a) for k,(n,t,a) in REASONS.items()},
        limitations=limitations,inputs_included=assets,files=rasters,executions=runs,
        output={k:opts[k] for k in ("format","gpkg","qgis","pdf","diagnose","contour_m")},
        repeat_note="复算还需要同版本的输入、控制与相机、地形、辅助数据和工具。参考本目录的版本摘要。")
