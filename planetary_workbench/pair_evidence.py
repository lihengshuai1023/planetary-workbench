"""Carry the *original* selection assumptions to the observed DEM evidence.

No raster prediction is inferred from an individual coverage percentage. Full
combination estimates remain labelled as such even when only a subset is used.
"""
from .domain import ValidationError
from .production_pairs import status


def _percent(count,area):
    if count is None or not area:
        return None
    return 100*count/area


def batch(snapshot,state,invalid,rows=None):
    review=snapshot.get("camera_review")
    if not review:
        return None
    source=review["options"]
    fields="repeat coverage spacing mask min_angle max_angle pixel_sigma position_sigma rmse visibility_m"
    opts={k:source[k] for k in fields.split()}
    if source.get("repeat_basis")=="disjoint":
        opts["repeat_basis"]="disjoint"
    forecast=dict(hash=review["hash"],settings=opts,block_m=review["cells"]["block_m"],
                  samples=review["cells"]["samples"],predicted=review["coverage"],
                  disjoint=review["support"]["sufficient"],unknown=review["areas"]["unknown"],
                  target_version=review["target_version"],pairs=[])
    if pre:=review.get("before"):
        forecast["preflight"]={k:pre[k] for k in ("hash","coverage","repeat","settings_equal","terrain_equal")}
        if pre.get("repeat_basis")=="disjoint":
            forecast["preflight"]["repeat_basis"]="disjoint"
    if p:=review.get("previous"):
        forecast["online"]={k:p.get(k) for k in ("version","mode","mask","coverage","repeat")}
        if p.get("repeat_basis")=="disjoint":
            forecast["online"]["repeat_basis"]="disjoint"
    if rows is None:
        rows=status(snapshot,state,invalid)
    reports={r["id"]:r["result"] for r in state["completed"] if r["id"] not in invalid}
    pairs={(d["left"],d["right"]):d for d in review["details"]}
    if len(pairs)!=len(rows):
        raise ValidationError("选片记录与已保存的立体分组数量不符")
    for row in rows:
        ids=tuple(snapshot["images"][i]["id"] for i in row["indices"])
        if ids not in pairs:
            raise ValidationError("像对内容或顺序与相机复核记录不符")
        entry=pairs[ids]
        success=row["status"]=="succeeded"
        cloud=reports.get(row["stereo"],{}).get("cloud",{}) if success else {}
        forecast["pairs"].append(dict(
            id=row["id"],number=row["number"],sensor=row["sensor"],scenes=entry["scenes"],
            expected=entry["expected"],unknown=entry["unknown"],shared=row["shared"],
            angle=(entry.get("angle") or {}).get("median"),sigma=(entry.get("sigma") or {}).get("median"),
            dem=row["coverage"] if success else None,direct=cloud.get("direct_percent"),
            status=row["status"]))
        # Primary-only runs keep the exact forecast shape used by older snapshots.
        if row.get("primary") is not None:
            forecast["pairs"][-1].update(primary=row["primary"],backup_below=row.get("backup_below"))
            if row.get("spatial"):
                forecast["pairs"][-1]["spatial"]=row["spatial"]
    return forecast


def freeze(source,state,invalid,selected):
    """Only freeze measured data and IDs belonging to the chosen upstream steps."""
    summary=batch(source,state,invalid)
    if not summary:
        return None
    lookup={p["id"]:p for p in summary["pairs"]}
    required=[g["id"] for g in selected]
    if (len(set(required))!=len(required) or
            any(pid not in lookup or lookup[pid]["status"]!="succeeded" for pid in required)):
        raise ValidationError("请只选择有有效实算成果的复核像对")
    summary.update(original_count=len(lookup),pairs=[lookup[k] for k in required])
    return summary


def report(snapshot,state,invalid,rows=None):
    if snapshot.get("camera_review"):
        result=batch(snapshot,state,invalid,rows)
        if snapshot.get("output_scope")=="images":
            result["output_scope"]="images"
        return result
    forecast=snapshot.get("selection_forecast")
    if not forecast:
        return None
    targets=snapshot.get("targets") or {}
    if "batches" in forecast:
        result={"batches":[],"rematched":bool(snapshot.get("rematch"))}
        for part in forecast["batches"]:
            source=part.get("forecast")
            item=dict(part)
            if source:
                item.update(subset=len(source["pairs"])!=source["original_count"],
                            target_changed=source["target_version"]!=targets.get("version"))
            result["batches"].append(item)
        repeat=targets.get("settings",{}).get("repeat",1)
        result["repeat"]=repeat
    else:
        result={**forecast,"subset":len(forecast["pairs"])!=forecast["original_count"],
                "rematched":bool(snapshot.get("rematch")),
                "target_changed":forecast["target_version"]!=targets.get("version")}
        repeat=forecast["settings"]["repeat"]
    if snapshot.get("output_scope")=="images":
        result["output_scope"]="images"
    merged=next((s["result"] for s in state["completed"] if s["id"] not in invalid and
                 s["kind"]=="dem" and s["result"].get("fusion")),None)
    if not merged:
        return result
    fusion=merged["fusion"]
    stereo=fusion["stereo"]
    n=stereo["area_pixels"]
    counts=fusion["histogram"]
    if not n or n!=merged["raster"]["area_pixels"] or any(
            sum(counts[key])!=n or sum(counts[key][1:])!=stereo["valid_pixels"]
            for key in ("pairs","disjoint")):
        raise ValidationError("融合实算的覆盖次数统计与格网不符，请复查该次运行")
    for part in result.get("batches",()):
        group=fusion.get("group_support",{}).get(part["run"])
        if not group:
            continue
        total=group["area_pixels"]
        if (not 0<total<=n or any(sum(group[k])!=total or any(v<0 for v in group[k])
                for k in ("pairs","disjoint")) or group["pairs"][0]!=group["disjoint"][0]):
            raise ValidationError("原分区的有效支撑次数与格网不符，请复查跨组融合")
        needed=part.get("forecast",{}).get("settings",{}).get("repeat",repeat)
        part["retained"]=dict(area_pixels=total,repeat=needed,
             stereo_percent=_percent(total-group["pairs"][0],total),
             repeat_percent=_percent(sum(group["pairs"][needed:]),total),
             disjoint_percent=_percent(sum(group["disjoint"][needed:]),total))
    result["observed"]=dict(
        area_pixels=n,stereo_percent=_percent(stereo["valid_pixels"],n),
        direct_percent=_percent(fusion["direct"],n),
        multiple_percent=_percent(sum(counts["pairs"][2:]),n),
        disjoint_multiple_percent=_percent(sum(counts["disjoint"][2:]),n),
        repeat_percent=_percent(sum(counts["pairs"][repeat:]),n),
        disjoint_percent=_percent(sum(counts["disjoint"][repeat:]),n),
        complete_percent=_percent(merged["raster"]["valid_pixels"],n),
        interpolation_percent=_percent(fusion["fill"]["interpolation"],n),
        lola_percent=_percent(fusion["fill"]["lola"],n),absolute="not_evaluated")
    return result
