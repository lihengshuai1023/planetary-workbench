"""按明确的立体组合预览研究区。没有分析证据的格子不能算作有效覆盖。"""
from . import coverage_grid as cg, effective_coverage as ec
from .domain import ConflictError, ValidationError
from .selection_solver import Candidate, additional, exposure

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


def recommend(service, task_id, result, indices, field, outlines):
    """只在本次列出的本地像对内补覆盖。待核验范围不挤占已有成像依据的候选。"""
    if result["source"] != "local" or not result.get("effective_key"):
        raise ValidationError("请保存研究区并重新筛选本地像对")
    grid, scenes, _, possible, candidates, _, details, _ = measure(
        service, task_id, result, indices, field, outlines)
    choices = {}
    for index, candidate, detail in zip(indices, candidates, details):
        a, b = candidate.scenes
        if (exposure(a) == exposure(b) or scenes[a]["sensor"] != scenes[b]["sensor"]
                or candidate.angle is not None and not 0 < candidate.angle < 90):
            continue
        verified = not detail["reason"]
        bits = candidate.qualified if verified else possible[a] & possible[b]
        if bits & grid.inside:
            # 与智能选片的角度和分辨率比默认值一致，仅排序，不覆盖用户指定的筛选范围。
            preferred = (candidate.angle is not None and 10 <= candidate.angle <= 60
                         and candidate.ratio is not None and candidate.ratio <= 3)
            choices[index] = (candidate, verified, preferred, bits & grid.inside)
    selected, used = [], set()
    covered = confirmed = weak = 0
    limited = False
    # 按净增覆盖、初筛评分、共享输入和原表顺序消除平局。每次只增加有新贡献的对。
    while choices and covered != grid.inside:
        best = None
        for i, (candidate, verified, preferred, bits) in choices.items():
            gain = (bits & ~covered).bit_count()
            if not gain:
                continue
            added = len(set(candidate.scenes) - used)
            if len(used) + added > 64:
                limited = True
                continue
            rank = (verified, preferred, gain, candidate.quality, -added, -i)
            if best is None or rank > best[0]:
                best = rank, i
        if best is None:
            break
        _, index = best
        candidate, verified, preferred, bits = choices.pop(index)
        selected.append(index)
        used.update(candidate.scenes)
        covered |= bits
        if verified:
            confirmed |= bits
        if not preferred:
            weak += 1
    if not selected:
        raise ValidationError("当前列表没有能增加研究区覆盖的同源像对，请核对范围、成像要求和像对条件。")
    message = (f"从列表 {len(indices)} 对中按新增覆盖推荐 {len(selected)} 对、{len(used)} 景。"
               f"预计可重建 {grid.percent(confirmed):.2f}%，另有 {grid.percent(covered & ~confirmed):.2f}% 待核验。")
    if weak:
        message += f"其中 {weak} 对交会角或分辨率比未知或超出建议范围（10–60°、不超过 3 倍），建议先试匹配。"
    if result.get("matched", 0) > len(indices):
        message += "未列出的像对未参与推荐。"
    if limited:
        message += "已受单次 64 景上限限制，可另分批处理。"
    return dict(indices=selected, message=message)
