"""在当前检索范围内合并已缓存的有效区。只读，不发起分析或下载。"""

import json
import zlib
from heapq import nsmallest
from itertools import islice

from . import coverage_grid as cg, search_index, effective_partitions
from .domain import ValidationError
from .effective_coverage import PALETTE, _fresh, scene_id, study
from .online_search import scene_key, scene_rows
from .search_spatial import preview_outline


def _candidates(db, doc, selected, scope, ids):
    """大检索只取规范编号，展示清单确定后再读至多 50 条原始记录。"""
    keys = None
    if scope != "all":
        keys = {scene_key(k) for k in (ids if scope == "page" else selected)}
    if doc.get("storage") == "scenes":
        sql = "SELECT canonical FROM search_scenes WHERE search_id=?"
        args = [doc["id"]]
        if keys is not None:
            sql += " AND scene IN (SELECT value FROM json_each(?))"
            args.append(json.dumps(list(keys)))
        rows = ((r[0], None) for r in db.execute(sql + " ORDER BY position", args))
    else:
        rows = ((row["id"], row) for row in scene_rows(doc["items"])
                if keys is None or scene_key(row["id"]) in keys)
    if scope == "page":
        page = dict(rows)
        if set(ids) != page.keys():
            raise ValidationError("当前页包含不属于本次检索的影像，请刷新后重试")
        rows = ((k, page[k]) for k in ids)
    # 同一观测的多个产品只贡献一次。缓存按原始产品的景号索引。
    scenes = {}
    for key, row in rows:
        product = row["product_id"] if row else key.split(":", 1)[-1]
        scenes.setdefault(scene_id(product), (len(scenes), key, row))
    return scenes


def _samples(db, task_id, grid, scenes):
    """按景流式读取位掩膜，不读取预览、纹理等其他大字段。"""
    keys = iter(scenes)
    while batch := list(islice(keys, 256)):
        for row in db.execute(
                """SELECT scene,metadata,mask,examined FROM effective_masks
                   WHERE task_id=? AND region=? AND scene IN (SELECT value FROM json_each(?))""",
                (task_id, grid.key, json.dumps(batch))):
            meta = json.loads(row["metadata"])
            if not _fresh(meta):
                continue
            bits = None
            checked=None
            if meta.get("coverage") is not None or meta.get("status")=="partial":
                unpack = zlib.decompressobj()
                try:
                    decoded = unpack.decompress(row["mask"] or b"", grid.bytes + 1)
                except zlib.error:
                    decoded = b""
                if (len(decoded) != grid.bytes or not unpack.eof or unpack.unused_data
                        or meta.get("grid_cells", grid.n) != grid.n):
                    meta = dict(status="failed", reason="缓存掩膜缺失或网格不一致，请重新分析")
                else:
                    bits = int.from_bytes(decoded, "little") & grid.inside
                    if meta.get("status")=="partial":
                        from .effective_partitions import unpack as unpack_bits
                        try:
                            checked=int.from_bytes(unpack_bits(row["examined"],grid.bytes),"little") & grid.inside
                            if not checked or bits & ~checked:
                                raise ValidationError("分区掩膜不一致")
                        except ValidationError:
                            meta=dict(status="failed",reason="分区缓存损坏，请重新分析")
                            checked=bits=None
                    else:
                        meta["coverage"] = grid.percent(bits)
            yield row["scene"], meta, bits, checked


def scope_args(body):
    scope, ids = body.get("scope"), body.get("ids", [])
    if (scope not in ("selected", "page", "all") or not isinstance(ids, list)
            or len(ids) > 50 or any(not isinstance(k, str) or not 1 <= len(k) <= 240 for k in ids)
            or (scope == "page") != bool(ids)):
        raise ValidationError("请选择当前页、已勾选或全部候选的分析结果")
    return scope,ids


def overview(service, task_id, search_id, body):
    from .effective_coverage import settings
    if body.get("overview") is not True or set(body) - {"overview", "scope", "ids"}:
        raise ValidationError("请选择当前页、已勾选或全部候选的分析结果")
    scope,ids=scope_args(body)
    searches = service.searches
    _, doc, selected = searches._record(task_id, search_id)
    region = study(doc, service.store.get_task(task_id))
    if not region:
        raise ValidationError("请先保存研究区，或按研究区重新检索")
    options=settings(searches,task_id,region)
    grid = cg.Grid(region,(options or {}).get("sample_m",0))
    checked = {scene_key(key) for key in selected}
    items, layers = [], {}
    counts = dict(known=0, unknown=0, failed=0, partial=0)
    union = repeated = scene_known = 0
    with searches.connection() as db:
        scenes = _candidates(db, doc, selected, scope, ids)

        def results():
            nonlocal union, repeated, scene_known
            for scene, meta, bits, checked in _samples(db, task_id, grid, scenes):
                if meta.get("scene_rate") is not None:
                    scene_known += 1
                if bits is not None:
                    counts["partial" if checked is not None else "known"] += 1
                    # 先与此前并集相交，得到至少两景有值的格子，不假定构成立体像对。
                    repeated |= union & bits
                    union |= bits
                elif meta.get("status") == "failed":
                    counts["failed"] += 1
                elif meta.get("status") == "unknown":
                    counts["unknown"] += 1
                else:
                    continue
                yield bits is None, scenes[scene][0], scene, meta

        for _, _, scene, meta in nsmallest(50, results()):
            _, key, row = scenes[scene]
            if row is None:
                row = next(scene_rows(search_index.members(db, search_id, key)))
            summary = {k: v for k, v in meta.items() if not k.startswith("local_")}
            items.append(dict(id=key, scene=scene, footprint=preview_outline(row, estimates=False), meta=summary,
                              selected=scene_key(key) in checked, region_relation=row.get("region_relation"),
                              observed_at=row.get("observed_at"), resolution_m=row.get("resolution_m"),
                              instrument=row.get("instrument")))
    coverage = overlap = None
    if counts["known"] or counts["partial"]:
        coverage, overlap = grid.percent(union), grid.percent(repeated)
        layers["valid"] = cg.overlay(grid, union, PALETTE["valid"])
        layers["common"] = cg.overlay(grid, repeated, PALETTE["common"])
    # 沿用概览网格，只返回资源摘要。预览分块时才查询各块覆盖和贡献影像。
    try:
        plan = effective_partitions.plan_grid(grid, options)
        estimate = dict(count=len(plan.tiles), workers=plan.workers, memory_mb=plan.memory_mb_estimate)
    except ValidationError as error:
        estimate = dict(error=str(error))
    return dict(grid=grid.description(), partition_options=options, partition_estimate=estimate,
                items=items, layers=layers, total=len(scenes),
                pending=len(scenes)-sum(counts.values()), scene_known=scene_known,
                coverage=coverage, overlap=overlap, **counts)
