"""按明确的立体组合预览研究区。没有分析证据的格子不能算作有效覆盖。"""
from . import coverage_grid as cg, effective_coverage as ec
from .domain import ConflictError, ValidationError
from .selection_solver import Candidate, additional

COLORS = {
    "dem": [38, 210, 149, 194], "redundant": [49, 155, 255, 213],
    "unknown": [186, 144, 243, 178], "gap": [250, 86, 75, 166],
    "geometry": [255, 204, 70, 179],
}


def measure(service, task_id, result, indices, field, outlines):
    if (not isinstance(indices, list) or not 1 <= len(indices) <= len(result["items"])
            or any(type(i) is not int or not 0 <= i < len(result["items"]) for i in indices)
            or len(set(indices)) != len(indices) or field not in ("mask", "signal", "texture")):
        raise ValidationError("请选择本次筛选列表中的像对和成像要求")
    region = result["region"]
    grid = ec.active_grid(service.searches, task_id, region)
    if grid.key != result["effective_key"]:
        raise ConflictError("有效区采样网格已更改，请重新筛选像对")
    pairs = [result["items"][i] for i in indices]
    scenes = {s["scene"]: s for p in pairs for s in (p["left"], p["right"])}
    records = ec.read(service.searches, task_id, grid.key, masks=True, ids=scenes,
                      mask_fields=("mask",) if field == "mask" else ("mask", field))
    pending = []
    possible = {}
    for key, scene in scenes.items():
        if key not in outlines:
            bits = grid.footprint(result["footprints"][scene["id"]])
            if bits is None:
                raise ValidationError("无法将影像 " + key + " 投影至当前研究区")
            outlines[key] = bits
        record = records.get(key, {})
        possible[key] = outlines[key]
        for name in ("mask", field):
            if record.get(name) is not None:
                possible[key] &= record[name]
        if record.get(field) is None or record.get("mask") is None:
            pending.append(scene["id"])

    # 每一对先求交，再按像对求并。共景不能产生用户未选择的新像对。
    union = duplicate = geometry = unknown = 0
    by_exposure, contributions, candidates = {}, [], []
    for i, pair in zip(indices, pairs):
        a, b = pair["left"]["scene"], pair["right"]["scene"]
        common = outlines[a] & outlines[b]
        geometry |= common
        bits = possible[a] & possible[b]
        angle = pair["angle"]
        reason = ""
        if angle is not None and not 0 < angle < 90:
            reason = "交会角不适合立体重建"
            bits = 0
        elif angle is None or pair["ratio"] is None:
            reason = "观测方向或分辨率待核验"
        elif pair["left"]["id"] in pending or pair["right"]["id"] in pending:
            reason = "成像条件待核验"
        if reason:
            unknown |= bits
            bits = 0
        candidate = Candidate((a, b), pair["score"], angle, pair["ratio"], qualified=bits)
        candidates.append(candidate)
        unique = additional(candidate, bits, by_exposure, commit=True)
        duplicate |= union & unique
        contributions.append(dict(index=i, gain=grid.percent(bits & ~union),
                                  coverage=grid.percent(bits), reason=reason))
        union |= bits
    unknown &= ~union
    areas = dict(dem=union, redundant=duplicate, unknown=unknown,
                 gap=grid.inside & ~(union | unknown), geometry=geometry)
    return grid, scenes, records, possible, candidates, pending, contributions, areas


def estimate(service, task_id, result, indices, field, outlines):
    grid, _, _, _, _, pending, contributions, areas = measure(service, task_id, result, indices, field, outlines)
    return dict(region=result["region"], grid=grid.description(), pending=pending, contributions=contributions,
                areas={k: grid.percent(bits) for k, bits in areas.items()},
                layers={k: cg.overlay(grid, bits, COLORS[k]) for k, bits in areas.items() if bits})
