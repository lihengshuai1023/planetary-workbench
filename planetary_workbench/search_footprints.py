"""在线勾选足迹按来源顺序分页，分页游标只计入可显示的影像。"""

import hashlib
import json
from functools import lru_cache

from .domain import ConflictError, ValidationError
from .search_spatial import preview_outline

INLINE_LIMIT = 200
PAGE_SIZE = 500


def feature(row, outline):
    metadata = dict(footprint=outline)
    if row.get("footprint_audit", {}).get("status") == "estimated":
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
    """每个近期快照只记景号对应的来源位置，None 表示没有可用足迹。"""
    return {}


def _available(document, scenes, db, rows):
    from .online_search import scene_key, scene_rows

    index = _positions(_snapshot(document))
    missing = {scene for scene in scenes if scene not in index}
    if missing and rows is not None:
        for position, row in enumerate(rows):
            scene = scene_key(row["id"])
            if scene in missing:
                index[scene] = position if preview_outline(row) else None
    elif missing:
        # 新索引用窄列判定。旧版 outline=0 可能仍可从原始 WKB 恢复极区轮廓，
        # 只解码首次勾选的这部分记录，翻页和增减勾选不重复扫描。
        for scene, position, data in db.execute(
                """SELECT scene, position, CASE WHEN outline IS NOT 1 THEN data END
                   FROM search_scenes WHERE search_id=? AND scene IN (SELECT value FROM json_each(?))""",
                (document["id"], json.dumps(list(missing)))):
            if data is not None and not preview_outline(next(scene_rows(json.loads(data)))):
                position = None
            index[scene] = position
    return sorted(index[s] for s in scenes if index.get(s) is not None)


def summary(document, selected, *, db=None, rows=None):
    """大检索传入 db，旧 JSON 传入筛选前的全部逐景行。"""
    from .online_search import scene_key

    scenes = {scene_key(k) for k in selected}
    available = _available(document, scenes, db, rows)
    return dict(total=len(scenes), available=len(available), key=_key(document, scenes))


def page(searches, task_id, search_id, offset, key):
    from .online_search import scene_key, scene_rows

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
            raise ConflictError("勾选或足迹已更新，请刷新检索结果后重新查看")
        positions = _available(document, scenes, db, rows)
        batch = positions[offset:offset + PAGE_SIZE]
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
    end = offset + len(batch)
    return dict(items=items, offset=offset, next_offset=end if end < len(positions) else None, key=key)
