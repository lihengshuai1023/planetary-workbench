"""按保存的核心块并集推荐。原格网、全区缓存和任务本身保持不变。"""
from copy import copy

from . import effective_partitions as ep
from .domain import ValidationError


def restrict(grid, scope):
    import shapely as sh

    if scope["grid_key"] != grid.key:
        raise ValidationError("分区与当前有效区网格不同，请按选块分析后再选片")
    plan = ep.plan_grid(grid, scope["options"])
    tiles, target = ep.target_for(plan, scope["tile_ids"])
    cropped = copy(grid)
    # 与生产裁切采用相同的整数边界，避免显示用的舍入坐标产生细缝。
    from shapely.affinity import affine_transform
    windows = (tile["window"] for tile in tiles)
    core = sh.union_all([sh.box(x, y, x+w, y+h) for x, y, w, h in windows])
    core = affine_transform(core, [grid.scale, 0, 0, -grid.scale, grid.extent[0], grid.extent[3]])
    cropped.area = grid.area.intersection(core)
    if not target or not cropped.area.is_valid or cropped.area.area <= 0:
        raise ValidationError("所选核心块未覆盖研究区，请重新预览分区")
    cropped.inside = target
    cropped.n = target.bit_count()
    active = grid.expand(target).ravel()[grid.indices]
    cropped.indices, cropped.x, cropped.y = grid.indices[active], grid.x[active], grid.y[active]
    return cropped, plan, tiles


def relation(grid, outline):
    import shapely as sh
    from .stereo_pairs import projected

    if outline:
        try:
            poly = projected(outline, grid.forward)
            area = poly.intersection(grid.area).area
            status = "intersects" if area > 0 else "touches" if poly.touches(grid.area) else "disjoint"
            return dict(status=status, coverage_percent=min(100., 100*area/grid.area.area))
        except (ValueError, TypeError, sh.errors.GEOSException):
            pass
    return dict(status="not_checked")


def _partial(searches, tid, scene, record, grid, plan, tiles, mask, progress,quality=None):
    """只在所有所选核心格已读时使用部分缓存。质量按所选区原值估算，不写回全区。"""
    import numpy as np

    old = ep.restore(searches, tid, plan.grid, scene)
    if (not old or grid.inside & ~old["checked"]
            or old["meta"].get("checked_at") != record["meta"].get("checked_at")):
        return
    record["mask"] = valid = old["valid"] & grid.inside
    meta = record["meta"]
    meta.update(status="estimated", partition_estimate=True,
                reason="所选块已查。信号和纹理按选块内缓存估算，边界邻域可能不完整。")
    if mask == "mask" and quality is None:
        return
    if not valid:
        record[mask] = 0
        return
    # 使用同一拉伸范围，只在所选块计算。未选区域的样本不作为质量依据。
    values = np.zeros((grid.h, grid.w), dtype="<f4")
    values[grid.expand(old["valid"])] = old["values"]
    selected = copy(plan)
    selected.tiles = tiles
    session = ep.Session(selected, [], lambda:progress(), lambda **_:None)
    meta["quality"] = session.quality(values, grid.expand(valid), record)
    if quality is not None:
        quality.record(scene,record)


def clip_records(searches, tid, grid, plan, tiles, records, mask, progress,quality=None):
    for idx, (scene, record) in enumerate(records.items()):
        if idx % 64 == 0:
            progress(stage="核对所选块中的成像证据")
        meta = record["meta"]
        if meta.get("status") == "partial":
            _partial(searches, tid, scene, record, grid, plan, tiles, mask, progress,quality)
        meta["grid_cells"] = grid.n
        for plane in ("mask", "signal", "texture"):
            bits = record.get(plane)
            if bits is None:
                continue
            record[plane] = bits & grid.inside
            if plane == "mask":
                meta.update(cells=record[plane].bit_count(), coverage=grid.percent(bits))
            else:
                meta[plane] = grid.percent(bits)
        for unused in set(("signal","texture","noisy","directional")) - {mask}:
            record.pop(unused, None)
