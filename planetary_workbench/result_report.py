"""Portable science record. Never serialise a task, run snapshot or log verbatim."""
from pathlib import Path
import math
import re

from .auditstate import fingerprint
from .height_sampling import sampling
from . import production_targets
from .result_issues import REASONS
from .store import now

SCHEMA="lunar-quality/1"
STATS="n orbits bias median rmse mae nmad p90 p95 minimum maximum exceeded"
RASTER=("resolution_m area_pixels valid_pixels missing_pixels coverage_percent largest_gap_pixels "
        "largest_gap_m2 min max mean source_count_histogram")
SETTINGS=("mode output_scope resolution_m dem_resolution_m tile_size nac_spice spice_web confirm_calibrated confirm_ortho "
          "bundle windows auto_margin matching blend balance fallback transition halo_guard seam_tone protect_peaks seam_pairs guard_edges max_shift_px favour_texture "
          "feather_px seam_cost rules ortho_ids purpose diameter_m alert_m steep_deg step_id surface "
          "min_angle pixel_sigma position_sigma maximum_ray_error maximum_lr maximum_sigma conflict_m "
          "edge_pixels cell_pixels min_points max_bias_m align point_fusion use_lola fill_lola interpolate_m "
          "local_review pair_ids trace_m sun_m sun_guided source_review weighting weight_base tune_run external")
GROUPS=("stereo interpolation lola mixed reviewed reviewed_interpolation reviewed_lola reviewed_mixed "
        "steep gentle unknown_slope sunward nightward unknown_solar")
KINDS=dict(calibrate="辐射定标",camera="相机检查",dem="DEM",ortho="单景正射",geometry="球面投影",mosaic="正射镶嵌",dom_fusion="显示融合",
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


def comparison_only(record, status):
    # The frozen laser group shares the tuning slot, never its fitting rights.
    laser=record.get("laser")
    return status in ("tuning","not_evaluated") and isinstance(laser,dict) and laser.get("comparison_only") is True


def height_evidence(record, *, independent=None):
    """Read-only interpretation shared by inspection, delivery and reports."""
    status=record.get("status")
    if status in ("external_samples","held_out"):
        ext=record.get("external")
        if isinstance(ext,dict):
            independent=ext.get("independent")
        if (record.get("sampling_source")=="conflict" or record.get("comparison_only") is True
                or record.get("purpose")!="check" or record.get("repeated") is not False
                or record.get("related")!=[] or status=="external_samples" and independent is not True):
            return "dependent"
    return status


def terrain_proximity(d):
    """Quantify a spatial association without assigning a cause or a repair."""
    if not d or d.get("kernel"):
        return None
    n=d.get("near_missing_height")
    unknown=(d.get("totals") or {}).get("unknown")
    missing=d.get("missing")
    if (all(type(k) is int for k in (n,unknown,missing)) and 0<n<=unknown<=missing):
        return (f"原因待核对的 {unknown:,} 格中，{n:,} 格的中心有高程，周围两格内有高程缺口。"
                "先核对正射用的地形，邻近缺口本身不能证明缺测原因。")
    return None


def orbit_counts(record,laser=None):
    """Candidate orbit/group counts, when recorded in the snapshot or report."""
    return tuple(src["orbits"] for src in (laser,record.get("external"))
                 if isinstance(src,dict) and src.get("orbits") is not None)


def height_count_conflict(layer,limit=None,*,candidates=(),expected=None):
    """Only explicit disagreements invalidate statistics. Older fields may be absent."""
    stats=layer.get("stats") or {}
    reasons=layer.get("reasons") or {}
    if layer.get("stats_conflict") or not isinstance(stats,dict) or not isinstance(reasons,dict):
        return True
    total=layer.get("count")
    if expected is not None:
        # Every full layer uses all in-region candidates, including boundary
        # misses. Common samples, slope bins and other subsets do not.
        if type(expected) is not int or not 0<=expected<2**53 or total is not None and total!=expected:
            return True
        if total is None:
            total=expected
    counts=[v for v in (layer.get("valid"),stats.get("n"),reasons.get("valid")) if v is not None]
    missing=[reasons.get(k) for k in ("outside","edge","missing_cell","missing_neighbour")]
    if any(type(v) is not int or not 0<=v<2**53 for v in [total,*counts,*missing] if v is not None):
        return True
    if len(set(counts))>1:
        return True
    n=counts[0] if counts else None
    # Older summaries may lack one of the counts. Never invent tracks or assume
    # that all candidate tracks had a usable elevation.
    used=stats.get("orbits")
    if any(type(v) is not int or not 0<=v<2**53 for v in (*candidates,used) if v is not None):
        return True
    if candidates and (len(set(candidates))!=1 or total is not None and
                       (candidates[0]>total or candidates[0]==0<total)):
        return True
    if used is not None and (n is not None and (used>n or used==0<n)
                             or candidates and used>candidates[0]):
        return True
    if type(limit) is int and n is not None and n>limit:
        return True
    if 0 in (n,total,limit) and any(v is not None for k,v in stats.items() if k not in ("n","orbits","exceeded")):
        return True
    if total is None:
        return False
    accounted=sum(v for v in missing if v is not None)
    if n is None:
        return accounted>total
    return n+accounted>total or None not in missing and n+accounted!=total


def height_layer_conflict(layer,record,laser=None):
    return height_count_conflict(layer,candidates=orbit_counts(record,laser),
                                 expected=laser.get("n") if isinstance(laser,dict) else None)


def guarded_height(record,laser=None,options=None,frozen=None):
    """A reported holdout cannot override explicit restrictions frozen before sampling.

    Missing optional fields on old runs supply neither restrictions nor new proof.
    Keep the signed measurements for comparisons if their counts still agree.
    """
    status=record.get("status")
    if status not in ("external_samples","held_out"):
        return record
    laser=laser if isinstance(laser,dict) else {}
    options=options if isinstance(options,dict) else {}
    frozen=frozen if isinstance(frozen,dict) else {}
    external=status=="external_samples"
    ref=record.get("external")
    layers=record.get("layers")
    layer=layers[0] if isinstance(layers,list) and layers and isinstance(layers[0],dict) else {}
    if height_layer_conflict(layer,record,laser):
        note="请核对冻结点集和检验报告中的候选点数、有效点数及分组。"
    elif not layer or layer.get("valid")==0 or layer.get("count")==0 or laser.get("n")==0:
        note="原记录缺少有效检核点，无法核实样本结论。"
    elif laser.get("comparison_only") is True:
        note="冻结点集仅作高程对照，不能用于独立终检。"
    elif (laser.get("comparison_only",False) is not False or
          any(src.get("purpose","check")!="check" for src in (options,laser)) or
          options.get("confirm_final",True) is not True):
        note="冻结方案未确认使用终检组，请核对点集用途。"
    elif ("kind" in laser and (laser["kind"]=="external")!=external or
          options.get("external",external) is not external or
          not external and isinstance(ref,dict)):
        note="检验报告与冻结点集的来源类型不一致，请核对点集版本。"
    elif external and laser.get("independent",True) is not True:
        note="冻结点集未确认来源独立，高差仅供对照。"
    elif frozen.get("repeated",False) is not False:
        note="冻结记录显示终检样本可能已使用，请核对检验历史。"
    elif frozen.get("related",[])!=[]:
        note="冻结方案未排除同源影响，请核对控制、配准和补缺资料。"
    elif (any(k in options and k in laser and options[k]!=laser[k] for k in ("collection","reviewed")) or
          any(k in frozen and k in record and frozen[k]!=record[k] for k in ("assessment","target_m")) or
          isinstance(ref,dict) and any(k in laser and k in ref and laser[k]!=ref[k]
                                       for k in ("max_sigma_m","max_sigma_xy_m","outside"))):
        note="检验依据与冻结记录不一致，请核对本次点集和方案版本。"
    elif height_evidence(record)=="dependent":
        # Portable reports from earlier releases may still carry the unqualified status.
        note="原检验记录不足以确认样本独立，高差仅供对照。"
    else:
        return record
    related=record.get("related")
    result=dict(record,status="dependent",recorded_status=status,
                related=[*(related if isinstance(related,list) else []),note])
    if "meets_sample_target" in record:
        result["meets_sample_target"]=None
    return result


def checked_height(record,laser=None):
    """Hide only conflicting statistics and dependent subsets, leaving the frozen record untouched."""
    record=guarded_height(record,laser)
    layers=record.get("layers") or []
    bad=[height_layer_conflict(layer,record,laser) for layer in layers]
    if not layers:
        return record
    primary=layers[0].get("valid")
    common=record.get("n_common")
    limit=min((l["valid"] for l in layers if type(l.get("valid")) is int),default=None)
    common_bad=any(bad) or any(height_count_conflict(dict(valid=common,stats=l.get("all_common")),limit)
                              for l in layers)
    # The two paired summaries refer to the same intersection of this layer with the product.
    pairs=[]
    for layer,conflict in zip(layers,bad):
        pair=layer.get("paired") or {}
        final=layer.get("paired_final") or {}
        invalid=bad[0] or conflict or any(
            height_count_conflict(dict(count=layer.get("valid"),stats=q),primary) for q in (pair,final))
        pairs.append(invalid or (pair.get("n") is not None and final.get("n") is not None and pair["n"]!=final["n"]))
    groups=record.get("groups") or {}
    bad_groups={k for k,g in groups.items() if bad[0] or height_count_conflict(g,primary)}
    if not common_bad and not bad_groups and not any(pairs):
        return record
    result=dict(record,stats_conflict=True,layers=[dict(l) for l in layers],
                groups={k:dict(g,stats=None) if k in bad_groups else g for k,g in groups.items()})
    if common_bad:
        result["n_common"]=None
    if bad[0] and "meets_sample_target" in result:
        result["meets_sample_target"]=None
    for layer,conflict,pair_bad in zip(result["layers"],bad,pairs):
        if conflict:
            layer.update(stats=None,stats_conflict=True)
            layer.pop("coverage",None)
        if common_bad:
            layer["all_common"]=None
        if pair_bad:
            layer.update(paired=None,paired_final=None)
    return result


def height_reference_issue(record):
    """Recheck explicit limits in an older verdict using the production tolerances."""
    ext=record.get("external")
    target=record.get("target_m")
    if (not isinstance(ext,dict) or type(target) not in (int,float) or not 0<target<math.inf
            or (record.get("layers") or [{}])[0].get("valid")==0):
        return ""
    group=(record.get("groups") or {}).get("unknown_slope") or {}
    if (("unknown_slope" in ext and (type(ext["unknown_slope"]) is not int or ext["unknown_slope"]!=0))
            or group.get("valid") or (group.get("stats") or {}).get("n")):
        return "部分有效点的坡度影响未核实，目前只作对照。"
    for key in ("max_sigma_m","max_projected_sigma_m"):
        if key not in ext:
            continue
        value=ext[key]
        if type(value) not in (int,float) or not 0<=value<math.inf:
            return "参照高程误差待核对。"
        if value>=target or key=="max_projected_sigma_m" and math.isclose(value,target,rel_tol=1e-12):
            return "参照高程误差达到或超过目标，请换用精度更高的独立点表。"
    return ""


def height_peak(layer):
    """Report a sample extreme, without assigning an accuracy verdict."""
    if not isinstance(layer,dict) or not isinstance(q:=layer.get("stats"),dict) or height_count_conflict(layer):
        return None
    n,lo,hi,rms=(q.get(k) for k in ("n","minimum","maximum","rmse"))
    if (type(n) is not int or not 0<n<2**53 or type(layer.get("valid")) is not int or layer["valid"]!=n
            or any(type(v) not in (int,float) or not -1.e29<v<1.e29 for v in (lo,hi,rms))
            or lo>hi or rms<0):
        return None
    maximum=max(abs(lo),abs(hi))
    if maximum<rms*(1-1e-10) or maximum>rms*math.sqrt(n)*(1+1e-9):
        return None
    share=(maximum/rms)**2/n if rms else 0.
    return dict(magnitude=maximum,share=min(1.,share))


def height_tendency(report,options=None,laser=None):
    """Describe a signed sample offset without treating it as a map correction."""
    if not isinstance(report,dict) or report.get("sampling_source")=="conflict":
        return None
    if options is not None and sampling(options,report)["sampling_source"]=="conflict":
        return None
    layers=report.get("layers")
    if not isinstance(layers,list) or not layers:
        return None
    layer=layers[0]
    peak=height_peak(layer)
    if not peak or peak["share"]>=.5 or height_layer_conflict(layer,report,laser):
        return None
    n=layer["valid"]
    count=layer.get("count")
    stats=layer["stats"]
    if n<3 or type(count) is not int or not n<=count<2**53:
        return None
    bias,median,rms=(stats.get(k) for k in ("bias","median","rmse"))
    if (any(type(v) not in (int,float) or not stats["minimum"]<=v<=stats["maximum"] for v in (bias,median))
            or bias*median<=0 or not rms or abs(bias)>rms*(1+1e-10)):
        return None
    # MSE = mean(error)^2 + variance(error). No significance test or accuracy grade.
    share=min(1.,(bias/rms)**2)
    value=format(abs(bias),".2f" if abs(bias)>=.01 else ".3f").rstrip("0").rstrip(".")
    if share<.5 or value=="0":
        return None
    return dict(bias=bias,share=share,title="样本处 DEM 平均"+("低 " if bias<0 else "高 ")+value+" m",
                advice="平均高差与中位数同向。先核对高程基准和水平位置，不能据此推定整图偏移。")


def height_decision(record,laser=None):
    """Display only a recorded verdict supported by the same valid sample."""
    record=guarded_height(record,laser)
    claim=record.get("meets_sample_target")
    if height_evidence(record)!="external_samples" or type(claim) is not bool:
        return None
    layer=(record.get("layers") or [{}])[0]
    if height_reference_issue(record):
        return None
    stats=layer.get("stats") or {}
    n,total=layer.get("valid"),layer.get("count")
    rmse,target=stats.get("rmse"),record.get("target_m")
    if (type(n) is int and type(total) is int and 0<n<=total and type(stats.get("n")) is int and stats["n"]==n
            and type(target) in (int,float) and 0<target<float("inf")
            and type(rmse) in (int,float) and 0<=rmse<float("inf") and claim==(rmse<=target)):
        return claim
    return None


def validation(report,options=None,laser=None,frozen=None):
    original=report.get("status")
    report=guarded_height(report,laser,options,frozen)
    data=subset(report,"status purpose diameter_m steep_deg alert_m quadrature repeated assessment "
                       "coverage_cells n_common cells related target_m meets_sample_target")
    if options is not None:
        how=sampling(options,report)
        if "diameter_m" not in how and "diameter_m" in data:
            data["recorded_diameter_m"]=data.pop("diameter_m")
        data.update(how)
    evidence={**report,"sampling_source":data.get("sampling_source")}
    if original in ("held_out","external_samples") and height_evidence(evidence)=="dependent":
        data["recorded_status"]=original
        data["status"]="dependent"
    if "meets_sample_target" in data:
        data["meets_sample_target"]=height_decision(evidence,laser)
    if isinstance(data.get("related"),list):
        data["related"]=["上游未记录联合相机解，无法确认 DEM 与测高点相互独立。"
                         if note=="旧运行没有联合相机解的完整溯源，无法排除相关性。" else note
                         for note in data["related"] if isinstance(note,str)]
    else:
        data.pop("related",None)
    if isinstance(report.get("external"),dict) or report.get("status")=="external_samples":
        ext=report.get("external")
        data["external"]=subset(ext if isinstance(ext,dict) else None,"outside max_sigma_m max_sigma_xy_m max_projected_sigma_m unknown_slope independent orbits slope_method")
    data["absolute"]="not_evaluated"
    data["layers"]=[]
    for src in report.get("layers",[]):
        row=subset(src,"role label sha256 count valid coverage reasons lost gained")
        if isinstance(src.get("mask_edge"),dict):
            row["mask_edge"]=subset(src["mask_edge"],"centre neighbour")
        for k in ("stats","all_common","paired","paired_final"):
            row[k]=subset(src.get(k),STATS) or None
        data["layers"].append(row)
    data["groups"]={k:dict(count=r.get("count"),valid=r.get("valid"),stats=subset(r.get("stats"),STATS) or None)
                    for k,r in report.get("groups",{}).items() if k in GROUPS.split()}
    return checked_height(data,laser)


def assessment(report,options=None,laser=None,frozen=None):
    data=subset(report,"unit height_reference intersection_error_m triangulation_cutoff_m blend algorithm alignment candidate rematch_scope reused_from")
    if report.get("raster"):
        data["raster"]=subset(report["raster"],RASTER)
        if info:=report["raster"].get("contributors"):
            data["contributors"]=subset(info,"encoding bands blend used")
            data["contributors"]["available"]=report["raster"].get("input_pixels")
    if report.get("validation"):
        data["validation"]=validation(report["validation"],options,laser,frozen)
    if edits:=report.get("rematch_edits"):
        data["rematch_edits"]=subset(edits,"version kept pending inherited_from")
        data["rematch_edits"]["rows"]=[dict(subset(row,"id action kept pending"),
            issues=[subset(item,"code first window count") for item in row.get("issues",[])])
            for row in edits.get("rows",[])]
    if report.get("fusion"):
        f=report["fusion"]
        data["fusion"]={**subset(f,"histogram counts flags source_codes shared conflicts sources alignment risks registration weighting direct disjoint_multiple fill reviewed"),
                        "stereo":subset(f.get("stereo"),RASTER)}
        if f.get("pairs"):
            data["fusion"]["pairs"]=[subset(p,"id number band pixels weight points source_run source_number source_pair camera_id")
                                     for p in f["pairs"]]
        if f.get("cloud"):
            # Table contents and paths are opt-in delivery attachments.
            data["fusion"]["cloud"]=subset(f["cloud"],"points contributing_pairs reference frame source_grid xy_applied")
    if report.get("display"):
        d=report["display"]
        data["display"]={**subset(d,"counts weights_per_source flags cell_px series appearance refinement registration transition seam_pairs solar edge_rule source_review"),
                         "eligible":subset(d.get("eligible"),RASTER),
                         "sources":[subset(q,"id step product series selected offset low median high noise") for q in d["sources"]]}
    for key,fields in (("screening","id sensor number pair_id valid raw_pixels accepted_pixels counts flags geometry scope aggregation lr_available"),
                       ("rematched","generation method strategy core source direct screened_points delta eligible_area target"),
                       ("rematch_conflicts","original remaining with_stereo without_stereo new_inside new_outside"),
                       ("rematch_delta","product stereo risks fill support"),
                       ("terrain_support","kernel verified flags counts missing available trace clear solar terrain_source fill_history"),
                       ("refresh","changed gained lost stable changed_layers unchanged_tiles blocks recomputed verified reasons full_replay affected retained_transfer"),
                       ("rework","changed gained lost stable changed_layers unchanged_tiles blocks recomputed verified seam_edit conflict_edit")):
        if key in report:
            data[key]=subset(report[key],fields)
    return data


def image_evidence(image,state):
    record=subset(image,"id product_id instrument observation sensor level samples lines unit start stop "
                        "attached_camera camera_sha256 label_sha256")
    record["sha256"]=state.get("input_hashes",{}).get(image.get("id"))
    kernels=[]
    for field in ("lro_archive","lro_support","scene_kernels"):
        for kind,item in image.get(field,{}).items():
            if isinstance(item,dict):
                name=Path(item.get("name") or item.get("path") or "").name
                kernels.append(dict(kind=safe(kind),file=safe(name),**subset(item,"md5 sha256 start stop size")))
    if kernels:
        record["kernels"]=kernels
    return record


def run_adjustment(book):
    """Two camera corrections computed here, distinct from a registered solution."""
    snap=book.snap
    opts=snap.get("options",{})
    if (opts.get("bundle") is not True or snap.get("camera_solution") or snap.get("binding")
            or snap.get("ortho_bindings") or "bundle" in book.invalid):
        return None
    rows=[s for s in book.state.get("completed",[]) if s.get("id")=="bundle" and s.get("kind")=="bundle"]
    if len(rows)!=1:
        return None
    step=rows[0]
    info={"basis":"run_bundle"}
    for role in ("left_adjust","right_adjust"):
        hashes=[f.get("sha256") for f in step["files"] if f.get("role")==role]
        if len(hashes)!=1 or not isinstance(hashes[0],str) or not re.fullmatch("[0-9a-f]{64}",hashes[0]):
            return None
        info[role+"_sha256"]=hashes[0]
    requested=opts.get("control_network")
    frozen=snap.get("control_network")
    used=step.get("result",{}).get("control_network")
    if requested or frozen or used:
        if not all(isinstance(ref,dict) for ref in (requested,frozen,used)):
            return None
        for k in ("run_id","version"):
            value=frozen.get(k)
            if not value or value!=requested.get(k) or value!=used.get(k):
                return None
            info[k]=safe(value)
        digest=frozen.get("sha256")
        if not isinstance(digest,str) or not re.fullmatch("[0-9a-f]{64}",digest) or used.get("sha256")!=digest:
            return None
        info["network_sha256"]=digest
    return info


def execution(book):
    s,r=book.snap,book.state
    stages={q["id"]:q for q in s["steps"]}
    checks=production_targets.check(s,r["completed"],book.invalid)
    settings=subset((s.get("targets") or {}).get("settings"),
                    "dem_m dom_m vertical_m horizontal_m coverage repeat repeat_basis max_gap_m2 fills")
    if checks and checks.get("partition_ids"):
        settings["partition_ids"]=checks["partition_ids"]
    camera=s.get("camera_solution") or {}
    local=run_adjustment(book)
    link=s.get("upstream") or {}
    rework=s.get("rework") or {}
    env=s.get("environment",{})
    history=[]
    for step in r["completed"]:
        if step["id"] in book.invalid:
            continue
        frozen=stages[step["id"]]
        history.append(dict(**subset(frozen,"id kind index dependencies tools"),
            results=assessment(step.get("result") or {},s["options"],s.get("laser"),s.get("validation")),
            files=[subset(f,"role size sha256") for f in step["files"]],
            record_sha256=fingerprint(step)))
        # Old compact records can omit kind. Keep the original report but do
        # not attach measurements for an unidentified or mismatched step.
        kind = step.get("kind")
        if kind != frozen.get("kind"):
            continue
        if kind == "dem":
            from .stereo_geometry import inspect
            if geometry := inspect(None, book, step):
                history[-1]["results"]["ray_geometry"] = geometry
        if kind == "height_check" and not book.invalid:
            from .height_orbits import breakdown
            if profile := breakdown(getattr(book,"path",None), s, step):
                history[-1]["results"]["height_orbits"] = profile
    evidence={}
    if s.get("output_scope")=="images":
        evidence.update(output_scope="images",
                        task_region_sha256=fingerprint(s["task_region"]) if s.get("task_region") else None)
        if s.get("extent_evidence"):
            evidence["extent_evidence"]=subset(s["extent_evidence"],"kind padding_m pair_count reference_clipped")
    if s.get("additional_parents"):
        evidence["additional_parents"]=[subset(p,"id hash revision") for p in s["additional_parents"]]
        if s.get("ortho_bindings"):
            evidence["ortho_sources"]=[subset(p,"step source_run source_step product sensor camera_id terrain_sha256")
                                       for p in s["scenes"]]
            evidence["ortho_bindings"]=[subset(b,"run_id version id solution_sha256") for b in s["ortho_bindings"]]
    if s.get("groups") and s["options"]["mode"]=="terrain_fusion":
        sources=[]
        for p in s["groups"]:
            refs=dict(source_run=link.get("id"),source_pair=p["id"],source_number=p["number"],
                      camera_id=camera.get("binding",{}).get("id"))
            refs.update(subset(p,"id number source_run source_pair source_number camera_id sensor indices"))
            refs["products"]=[safe(s["images"][i].get("product_id")) for i in p["indices"]]
            sources.append(safe(refs))
        evidence["group_sources"]=sources
    if camera.get("components"):
        evidence["camera_components"]=[dict(**subset(c,"indices network_sha256"),
                binding=subset(c["binding"],"run_id version id solution_sha256")) for c in camera["components"]]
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
        camera=local or subset(camera.get("binding") or s.get("binding"),"run_id version id solution_sha256"),
        network_sha256=(local or camera).get("network_sha256"),
        shape=subset(camera.get("surface"),"sha256 kind"),
        cameras=[subset(c,"id product_id sha256 correction camera_sha256 adjustment_sha256") for c in camera.get("updated",[])],
        sources=[image_evidence(im,r) for im in s["images"]],
        reference=subset(s.get("reference"),"id sha256 height_reference unit"),
        laser=subset(s.get("laser"),"collection reviewed sha256 kind frame purpose n orbits orbit_version comparison_only independent"),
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
    out=subset(r,"id schema created purpose frame evidence reasons notes limit_m stats groups cells target_m meets_sample_target area_accuracy reference_sigma_max_m")
    if r.get("source_version"):
        out["source_version_fingerprint"]=fingerprint(r["source_version"])
    elif r["evidence"]=="external_samples":
        out.update(evidence="dependent",meets_sample_target=None,
                   reasons=list(r.get("reasons",[]))+["历史记录未单列资料版本，独立性待核对。"])
    if r.get("distribution"):
        out["distribution"]=[subset(cell,"in_region n rmse_m over") for cell in r["distribution"]]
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
    result=assessment(rec["result"],root.snap["options"],root.snap.get("laser"),root.snap.get("validation"))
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
        basis="格网化纯立体覆盖单独统计。人工采纳、局部插值和 LOLA 补缺仅计入最终完整率。"
    elif focus["kind"]=="height_check":
        external=result.get("validation",{}).get("external")
        reference="外部点高程" if external is not None else "LOLA"
        basis=f"有检核值的格网比例反映取样分布。高差为 DEM 减{reference}，缺测格不视为零误差。"
        if external:
            basis+=("按检查点的双线性插值面估算坡度，格线处取最大单侧坡度。"
                    if external.get("slope_method")=="bilinear_max_gradient" else
                    "旧版按附近格心估算坡度，尖脊或陡坎附近可能低估参照误差。")
    elif focus["kind"]=="dom_fusion":
        basis="可用来源覆盖与含回退的显示完整率分列。定量原值按传感器和物理单位分开。"
    else:
        area="出图范围" if root.snap.get("output_scope")=="images" else "研究区"
        basis=area+"按冻结网格的像元中心统计，剔除外部和内环。格网有值不保证每格有直接量测。"
    runs=[execution(b) for b in books]
    target=next((r for r in runs[0]["evaluation"] if r["id"]==focus["step"]),{})
    limitations=[basis,"栅格值与覆盖率按各自单位报告。分辨率、交会误差和相对残差不能证明独立绝对精度。"]
    if root.snap.get("output_scope")=="images":
        limitations.insert(0,"覆盖率、缺口和目标核对以冻结的影像出图范围为准，不能用于判定原任务研究区达标。")
    if runs[0]["targets"].get("partition_ids"):
        limitations.append("本次仅统计选定分区，分区覆盖率和空洞不能用于判定整个研究区达标。")
    if target.get("repeat_basis")=="disjoint":
        limitations.append("DEM 最低次数按互不共景像对计算。共享姿轨、地形或控制参数仍可能引入相关误差。")
        if target.get("repeat_coverage") is None:
            limitations.append("缺少可核对的无共景计数，规定次数覆盖尚未核验。")
    if not target:
        limitations.append("本步骤未记录可直接核对的生产目标。")
    if qa["diagnostic"]:
        d=qa["diagnostic"]
        if d.get("kernel") and not d.get("kernel_verified"):
            limitations.append("插值邻域依据旧成果掩膜反推，实际核尚未核验。")
        if focus["kind"] in ("ortho","mosaic") and (note:=terrain_proximity(d)):
            limitations.append(note)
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
        coverage=dict(**subset(runs[0],"output_scope"),stereo_percent=raw,eligible_percent=usable,complete_percent=complete,
            largest_gap_m2=target.get("largest_gap_m2"),largest_support_gap_m2=target.get("largest_support_gap_m2"),
            target_percent=runs[0]["targets"].get("coverage"),repeat_percent=target.get("repeat_coverage"),
            repeat_basis=target.get("repeat_basis"),repeat_minimum=runs[0]["targets"].get("repeat"),
            pair_percent=target.get("pair_coverage"),disjoint_percent=target.get("disjoint_coverage"),
            partition_ids=runs[0]["targets"].get("partition_ids")),
        issues=qa["diagnostic"],sample_issues=qa.get("largest",[]),map=qa["map"],
        reasons={k:dict(bit=n,title=t,action=a) for k,(n,t,a) in REASONS.items()},
        limitations=limitations,inputs_included=assets,files=rasters,executions=runs,
        output={k:opts[k] for k in ("format","gpkg","qgis","pdf","diagnose","contour_m")},
        repeat_note="复算还需要同版本的输入、控制与相机、地形、辅助数据和工具。参考本目录的版本摘要。")
