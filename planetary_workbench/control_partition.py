"""Audit spatial holdouts across grids in one lunar map projection.

The control extractor operates in zero-based pixel-centre coordinates. A
change of sampling may move a cell boundary, even with the same AOI. Check
the two actual grids and every endpoint before comparing validation scores.
"""
import math

from .control_ground import partition
from .domain import ValidationError


def describe(grid, opts):
    """Compact, immutable description of the split used by ground_match.zone."""
    # Early runs had one reserved group and no explicit role field.
    opts = {"holdout": "check", **opts}
    split = partition(grid, opts)
    return dict(proj=grid["proj"], extent=grid["extent"], resolution_m=grid["resolution_m"],
                width=grid["width"], height=grid["height"], block=opts["block"],
                stride=opts["stride"], seed=opts["seed"], holdout=opts.get("holdout", "check"),
                **split)


def rescale(previous, grid):
    """Find integral block settings for the identical nominal ground spacing."""
    if not previous["stride"]:
        raise ValidationError("原版本未预留空间格，不能用作跨网留出对照")
    if grid["proj"] != previous["proj"]:
        raise ValidationError("两版正射的月球投影不同，不能沿用同一空间分组")
    span = previous["block"] * previous["resolution_m"]
    block = round(span / grid["resolution_m"])
    if not (256 <= block <= 2048 and
            math.isclose(span, block * grid["resolution_m"], rel_tol=1e-12, abs_tol=1e-8)):
        raise ValidationError("原留出格宽无法换算为当前正射的 256 至 2048 个整像元，请核对格距")
    options = {key:previous[key] for key in ("holdout", "seed", "stride")}
    options["block"] = block
    new = describe(grid, options)
    if any(new[k] != previous[k] for k in ("cols","rows","offsets","tune","fit","check")):
        raise ValidationError("两版正射图幅的分组格数不同，不能沿用同一空间分组")
    # Old and new block starts, expressed in map metres. The .5 is essential
    # because the extractor's point (0,0) is the first pixel centre.
    def origin(g):
        half = g["resolution_m"] / 2
        return g["extent"][0]+half, g["extent"][3]-half
    shift = [b-a for a,b in zip(origin(previous),origin(new),strict=True)]
    if max(map(abs,shift)) >= span/2:
        raise ValidationError("空间格原点偏移已达半格，请在相同图幅中重建分区")
    return dict(options=options, shift_m=shift, block_m=span, grid=new)


def role(g, i, j):
    """Integer cell assignment, including the row-ordered tune/check split."""
    stride = g["stride"]
    if not stride or (i+2*j+g["seed"]) % stride:
        return "fit"
    if g["holdout"] != "both":
        return g["holdout"]
    period, off = divmod(j,stride)
    index = period*g["offsets"][-1]+g["offsets"][off]+i//stride
    return "check" if index%2 else "tune"


def locate(g, xy, pad_m=0.):
    """Return the holdout role or a reason to exclude this position."""
    res = g["resolution_m"]
    span = g["block"] * res
    x = xy[0]-g["extent"][0]
    y = g["extent"][3]-xy[1]
    if not (0 <= x < g["width"]*res and 0 <= y < g["height"]*res):
        return "outside"
    x, y = max(0., x-.5*res), max(0., y-.5*res)
    i, j = math.floor(x/span), math.floor(y/span)
    group = role(g,i,j)
    if pad_m <= 0 or not g["stride"]:
        return group
    for a in range(max(0,i-1), min(g["cols"],i+2)):
        for b in range(max(0,j-1), min(g["rows"],j+2)):
            if role(g,a,b) == group:
                continue
            dx = max(a*span-x, x-(a+1)*span, 0.)
            dy = max(b*span-y, y-(b+1)*span, 0.)
            if math.hypot(dx,dy) <= pad_m:
                return "boundary"
    return group


def reuse(old, grid):
    """Prevent silent movement of final-check cells across sampling grids."""
    scale = rescale(old, grid)
    scale["aligned"] = all(abs(v) < 1.e-7 for v in scale["shift_m"])
    if old["holdout"] != "tune" and not scale["aligned"]:
        raise ValidationError("旧版含终检组且分区原点有偏移。请使用原网格，或为本次检验另留未使用的分区")
    return scale


def compatible(source, target):
    """Require matching frozen study geometry, not just the same tile count."""
    if source["region_sha256"] != target["region_sha256"]:
        raise ValidationError("研究区或内环不同，请使用同一区域的正射版本")
    if source.get("previous") or target.get("previous"):
        raise ValidationError("所选正射已使用改正相机，请选用原始相机正射构建的控制网，避免重复改正")
    old = describe(source["grid"], source["options"])
    expected = reuse(old, target["grid"])
    current = describe(target["grid"], target["options"])
    if current != expected["grid"]:
        raise ValidationError("两版调参分区不同，请在构建时沿用原网的格宽、留出方式、间隔及偏移")
    if not current["tune"]:
        raise ValidationError("空间分区未留调参格，不能使用终检组代替调参组")
    return old, current, expected["shift_m"]


def suggest(service, task_id, data):
    """Return spacing presets only. Never read observations, adjust, or start a run."""
    from .auditstate import fingerprint
    from .control_network import _state, _id
    from .production import document, read_status, snapshot_for

    if not isinstance(data,dict) or set(data)!={"network","production"}:
        raise ValidationError("请选择一个已保存的地形辅助控制网和目标正射版本")
    folder=service.control._folder(task_id,_id(data["network"]))
    state=_state(folder,refresh=False)
    if not state.get("guided") or state["status"]!="succeeded" or not state.get("versions"):
        raise ValidationError("请选择已完成的地形辅助控制网")
    plan=document(folder/"plan.json")
    if (plan["task_id"]!=task_id or plan["id"]!=state["id"]
            or fingerprint(plan)!=state["plan_sha256"]):
        raise ValidationError("原控制网参数已变化，请刷新历史记录")
    prior=plan["guided"]
    destination=service.production._run(task_id,_id(data["production"]))
    status=read_status(destination)
    target=snapshot_for(destination,status)
    if (target["options"]["mode"] not in ("ortho","dom")
            or not any(s["kind"]=="ortho" for s in status["completed"])):
        raise ValidationError("请先完成目标版本的正射投影")
    if prior["region_sha256"]!=fingerprint(target["region"]):
        raise ValidationError("研究区或内环不同，请使用同一区域的正射版本")
    old=describe(prior["grid"],prior["options"])
    scale=reuse(old,target["grids"]["output"])
    return dict(network=state["id"],production=destination.name,old_run=state["guided"],
                old_px=old["block"],old_resolution=old["resolution_m"],
                resolution=scale["grid"]["resolution_m"],options=scale["options"],
                shift_m=scale["shift_m"],aligned=scale["aligned"],block_m=scale["block_m"],
                cells={k:old[k] for k in ("rows","cols","fit","tune","check")})
