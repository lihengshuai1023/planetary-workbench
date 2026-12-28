"""在线勾选足迹按来源顺序分页，分页游标只计入可显示的影像。"""

import hashlib
import json
from functools import lru_cache

from .domain import ConflictError, ValidationError
from .search_spatial import preview_outline

INLINE_LIMIT = 200
PAGE_SIZE = 500
CENTER_LIMIT = 500


def center(row):
    """目录中心只供定位，不能当成轮廓或从中推算覆盖率。"""
    lon, lat = row.get("center_longitude"), row.get("center_latitude")
    if (type(lon) in (int, float) and type(lat) in (int, float)
            and -180 <= lon <= 360 and -90 <= lat <= 90):
        return dict(scene=row.get("product_id"), xy=[(lon+180)%360-180, lat])


def feature(row, outline):
    metadata = dict(footprint=outline)
    if (row.get("footprint_audit") or {}).get("status") == "estimated":
        metadata["footprint_estimated"] = True
    return dict(selected=True, metadata=metadata)


def _snapshot(document):
    # 离线复核会在原检索编号下替换足迹。
    return (document.get("task_id"), document["id"], document.get("created_at"),
            document.get("response_sha256"), (document.get("spatial_review") or {}).get("checked_at"))


def _key(document, scenes):
    payload = json.dumps((_snapshot(document), sorted(scenes)), separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


@lru_cache(maxsize=4)
def _positions(snapshot):
    """每景只缓存来源位置和可选的目录中心，不缓存原始轮廓或影像。"""
    return {}


def _available(document, scenes, db, rows):
    from .online_search import scene_key, scene_rows

    index = _positions(_snapshot(document))
    missing = {scene for scene in scenes if scene not in index}
    def remember(scene, position, row):
        if row is None or preview_outline(row):
            index[scene] = (position, None)
        else:
            point = center(row)
            index[scene] = (position, point) if point else None
    if missing and rows is not None:
        for position, row in enumerate(rows):
            scene = scene_key(row["id"])
            if scene in missing:
                remember(scene, position, row)
    elif missing:
        # 新索引用窄列判定。旧版 outline=0 可能仍可从原始 WKB 恢复极区轮廓，
        # 只解码首次勾选的这部分记录，翻页和增减勾选不重复扫描。
        for scene, position, data in db.execute(
                """SELECT scene, position, CASE WHEN (outline IS NOT 1 AND outline IS NOT 2)
                      OR (? AND instr(data,'"pending"')>0) THEN data END
                   FROM search_scenes WHERE search_id=? AND scene IN (SELECT value FROM json_each(?))""",
                (not document.get("footprint_index"), document["id"], json.dumps(list(missing)))):
            remember(scene, position, next(scene_rows(json.loads(data))) if data is not None else None)
    outlines, points = [], []
    for scene in scenes:
        entry = index.get(scene)
        if entry is None:
            continue
        if entry[1] is None:
            outlines.append(entry[0])
        else:
            points.append(entry)
    return outlines, points


def summary(document, selected, *, db=None, rows=None):
    """大检索传入 db，旧 JSON 传入筛选前的全部逐景行。"""
    from .online_search import scene_key

    scenes = {scene_key(k) for k in selected}
    available, points = _available(document, scenes, db, rows)
    return dict(total=len(scenes), available=len(available), key=_key(document, scenes),
                centers=min(len(points), CENTER_LIMIT), center_total=len(points))


def page(searches, task_id, search_id, offset, key):
    from .online_search import scene_key, scene_rows, stored_selection

    if type(offset) is not int or offset < 0 or not isinstance(key, str) or not key:
        raise ValidationError("勾选足迹分页参数无效")
    searches.store.get_task(task_id)
    with searches.connection() as db:
        # 同一次只读事务内核对勾选并读取对应行，避免与离线复核交错。
        db.execute("BEGIN")
        record = db.execute("SELECT document, selection FROM searches WHERE task_id=? AND id=?",
                            (task_id, search_id)).fetchone()
        if record is None:
            raise KeyError(search_id)
        document = json.loads(record["document"])
        scenes = {scene_key(k) for k in json.loads(record["selection"])}
        rows = None
        if document.get("storage") != "scenes":
            rows = list(scene_rows(document["items"]))
            scenes.intersection_update(scene_key(v["id"]) for v in rows)
        if key != _key(document, scenes):
            # 旧勾选中偶有已不在索引的产品。正常批次不额外查询规范 ID。
            if rows is None:
                scenes = {scene_key(k) for k in stored_selection(db, document, record["selection"])}
            if rows is not None or key != _key(document, scenes):
                raise ConflictError("勾选或足迹已更新，请刷新检索结果后重新查看")
        positions, points = _available(document, scenes, db, rows)
        batch = sorted(positions)[offset:offset + PAGE_SIZE]
        if offset < min(len(points), CENTER_LIMIT):
            points.sort(key=lambda pair:pair[0])
        centers = [point for _, point in points[offset:min(CENTER_LIMIT, offset + PAGE_SIZE)]]
        if rows is not None:
            picked = (rows[i] for i in batch)
        else:
            result = db.execute(
                """SELECT data FROM search_scenes WHERE search_id=?
                   AND position IN (SELECT value FROM json_each(?)) ORDER BY position""",
                (search_id, json.dumps(batch)))
            picked = (next(scene_rows(json.loads(r[0]))) for r in result)
        items = [feature(row, outline)
                 for row in picked if (outline := preview_outline(row))]
    end = offset + PAGE_SIZE
    more = end < max(len(positions), min(CENTER_LIMIT, len(points)))
    return dict(items=items, centers=centers, offset=offset, next_offset=end if more else None, key=key)
