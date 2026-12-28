"""Recover just the editable downstream settings of the previous camera run.

An offer is never a production approval. It contains no paths, camera files,
manual masks, quality estimates, check points, registration or fill decisions.
Compare against a full automatic handoff at each step. An old partial selection
or an unknown setting must not silently turn into a different selection.
"""
from . import camera_change as change
from . import compute_chain as chain
from . import production_derived as derived
from .domain import ValidationError


def stage(parent, state, child):
    opts = child["options"]
    mode = opts["mode"]
    if mode not in chain.LABELS or mode not in chain.choices(parent):
        return None
    if {"rematch","rework","refresh","weighting","weight_base","tune_run"} & opts.keys():
        return None
    if mode == chain.DEM and (opts.get("use_lola") or opts.get("fill_lola") or opts.get("interpolate_m")):
        return None
    if mode == chain.DOM and opts.get("rules"):
        return None
    defaults = chain.template(parent)["stages"][0]
    if defaults["mode"] != mode:
        return None
    for key in defaults["settings"]:
        if key in opts:
            defaults["settings"][key] = opts[key]
    followed=mode==chain.ORTHO and opts.get("follow_tiles") is True
    if followed:
        # A direct run can resolve its block size from its parent. Recover
        # only the actual frozen choice, never a new grid's default.
        from .production_grid import TILE_SIZES
        size=child["grids"]["output"].get("tiling",{}).get("edge")
        if type(size) is not int or size not in TILE_SIZES:
            return None
        defaults["settings"]["tile_size"]=size
    # A branch that used only a subset of pairs/cameras, or extra edits,
    # cannot be reproduced by the full automated stage. Check the actual
    # handoff from its original parent before offering any parameters.
    handoff = chain.connect(parent, state, defaults, 0.)
    previous_options = derived.options(opts)
    if mode == chain.ORTHO:
        previous_options.setdefault("sun_m", 0)
        if followed:
            previous_options.pop("follow_tiles")
            previous_options["tile_size"]=size
    if derived.options(handoff) != previous_options:
        return None
    if mode == chain.ORTHO:
        # No accepted DEM stage has any backfill. A new chain starting at
        # stereo always uses the unfilled surface, even if previously named
        # 'product' when both old surfaces were identical.
        defaults["settings"]["surface"] = "stereo"
    return defaults


def previous(root, tid, snap):
    info = snap.get("camera_change")
    if not info:
        return None
    result = dict(source=info["source"], items=[], omitted=0)
    base = change.folder(root, tid)
    original, prior = change.load(base, info["source"])
    if original["hash"] != info["hash"] or prior["camera_solution"]["binding"] != info["previous"]:
        raise ValidationError("原批次方案或相机引用发生变化")
    if not derived.same_extent(snap,prior):
        return dict(result, note="出图范围已改变，请按新方案设置后续步骤。")
    for k in ("mode","image_ids","pairs","resolution_m","dem_resolution_m"):
        if snap["options"].get(k) != prior["options"].get(k):
            return dict(result, note="底片、像对分组或格距已改变，请按新方案设置后续步骤。")
    if any(p.get("backup_for") is not None for p in prior["options"].get("pairs", [])):
        return dict(result, note="备用对的启用取决于本次实际覆盖，请按新方案核对后续设置。")
    branches = change.downstream(base, original)
    result["omitted"] = len(branches["unreadable"])
    # downstream() is breadth first. An ineligible parent automatically
    # excludes all of its descendants. Never read height-check measurements.
    seen = {original["id"]: (original, prior, [])}
    for item in branches["runs"]:
        if item["mode"] not in chain.LABELS:
            continue
        old = seen.get(item["parent"])
        if not old or item["status"] != "succeeded":
            result["omitted"] += 1
            continue
        state, parent, path = old
        try:
            current, child = change.load(base, item["id"])
            ref = child["upstream"]
            binding = child.get("binding") or (child.get("camera_solution") or {}).get("binding")
            if (current["status"] != "succeeded" or current["hash"] != item["hash"]
                    or any(ref[k] != state[k] for k in ("id","revision","hash"))
                    or child["options"]["parent_id"] != state["id"] or binding != info["previous"]
                    or not derived.same_extent(child,prior)):
                raise ValidationError("原运行已变化")
            settings = stage(parent, state, child)
            if settings is None:
                raise ValidationError("原分支含额外设置或采用了部分输入")
        except change.WARN:
            result["omitted"] += 1
            continue
        route = path + [settings]
        seen[current["id"]] = (current, child, route)
        result["items"].append(dict(id=current["id"], created=item["created"], stages=route))
    result["items"].sort(key=lambda i:(len(i["stages"]),i["created"]), reverse=True)
    return result
