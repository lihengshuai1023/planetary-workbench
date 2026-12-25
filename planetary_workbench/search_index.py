"""大检索按景存储。计数和排序使用窄列，只为当前页、勾选及详情读取原始记录。"""

import json
from datetime import timezone
from itertools import islice

from .domain import ValidationError

SCHEMA = """CREATE TABLE IF NOT EXISTS search_scenes (
    search_id TEXT, scene TEXT, position INTEGER, canonical TEXT, product TEXT, identifiers TEXT,
    observed TEXT, resolution REAL, kind TEXT, kinds TEXT, incidence REAL, emission REAL,
    relation TEXT, coverage REAL, outline INTEGER, data TEXT, min_bytes INTEGER DEFAULT -1, PRIMARY KEY(search_id,scene))"""
INSERT = 'INSERT INTO search_scenes VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)'


def ensure_schema(db):
    db.execute(SCHEMA)
    # 旧分批记录懒读取，启动时不重写大批原始足迹。NULL 表示没有可靠维度。
    if not any(row[1] == "min_bytes" for row in db.execute("PRAGMA table_info(search_scenes)")):
        db.execute("ALTER TABLE search_scenes ADD COLUMN min_bytes INTEGER DEFAULT -1")


def build(staging, document, groups, report, *, audit=None, stored=False):
    """在独立临时库中复核和建索引，不持有工作台写锁。"""
    from .online_search import (_normalize_rows, _review_scenes, _observed_time,
                                _result_type, _coverage, scene_rows, scene_key)
    staging.execute(SCHEMA)
    summary = None
    position = 0
    blocks = 0
    while True:
        chunk = list(islice(groups, 500))
        if not chunk and summary is not None:
            break
        report(stage='review', reviewed=position)
        if not stored:
            if document["criteria"]["source"]=="combined":
                chunk = [_normalize_rows(group, {"source":source}) for source, group in chunk]
            else:
                chunk = [_normalize_rows(group, document['criteria']) for group in chunk]
        if audit:
            chunk = audit.apply(chunk)
        items = [v for group in chunk for v in group]
        reviewed, stats = _review_scenes(items, document.get('region_snapshot'))
        blocks += 1
        if summary is None:
            summary = stats
        else:
            for name, value in stats['counts'].items():
                summary['counts'][name] += value
            summary['vertices_checked'] += stats['vertices_checked']
        iterator = iter(reviewed)
        for group in chunk:
            members = list(islice(iterator, len(group)))
            row, = scene_rows(members)
            moment = _observed_time(row)
            staging.execute(INSERT, (
                document['id'], scene_key(row['id']), position, row['id'],
                row.get('scene_id', row['product_id']).casefold(),
                '|'.join(p['product_id'].casefold() for p in members),
                moment.astimezone(timezone.utc).isoformat() if moment else None,
                row['resolution_m'], _result_type(row), '|'.join(_result_type(p) or '' for p in members),
                row['incidence_deg'], row['emission_deg'], row['region_relation']['status'], _coverage(row),
                int(bool(row['footprint'])), json.dumps(members, ensure_ascii=False, allow_nan=False, separators=(',', ':')),
                min(row['size_estimates'].values(), default=None)))
            position += 1
    staging.commit()
    if audit:
        audit.finish(document)
    summary['blocks'] = blocks
    document.update(storage='scenes', total_loaded=position, spatial_review=summary,
                    merged_products=document['received'] - position)
    report(stage='save', reviewed=position)


def publish(db, staging, search_id):
    db.execute('DELETE FROM search_scenes WHERE search_id=?', (search_id,))
    db.executemany(INSERT, staging.execute('SELECT * FROM search_scenes ORDER BY rowid'))


def stored_groups(db, search_id):
    """重算覆盖时保留已补齐的几何和来源，不用原始 WKB 覆盖核验结果。"""
    # 分段取完后释放 SQLite 读锁，避免等待官方标签时阻塞勾选的保存。
    position = -1
    while True:
        rows = db.execute("""SELECT position,data FROM search_scenes WHERE search_id=? AND position>?
                             ORDER BY position LIMIT 500""", (search_id,position)).fetchall()
        if not rows:
            return
        for position, data in rows:
            yield json.loads(data)


def members(db, search_id, product_id):
    from .online_search import scene_key
    row = db.execute('SELECT data FROM search_scenes WHERE search_id=? AND scene=?',
                     (search_id, scene_key(product_id))).fetchone()
    return json.loads(row[0]) if row else []


def selected_rows(db, search_id, selected):
    from .online_search import scene_rows
    rows = db.execute('SELECT data FROM search_scenes WHERE search_id=? AND canonical IN '
                      '(SELECT value FROM json_each(?)) ORDER BY position', (search_id, json.dumps(list(selected))))
    for row in rows:
        yield from scene_rows(json.loads(row[0]))


def selection_page(db, search_id, selected, offset, limit):
    """全部勾选只取规范 ID，按原始顺序为当前页读取含足迹的记录。"""
    from .online_search import scene_key, scene_rows
    keys = json.dumps([scene_key(key) for key in selected])
    ids = [row[0] for row in db.execute(
        'SELECT canonical FROM search_scenes WHERE search_id=? AND scene IN '
        '(SELECT value FROM json_each(?)) ORDER BY position', (search_id, keys))]
    return ids, [next(scene_rows(members(db, search_id, key))) for key in ids[offset:offset+limit]]


def select(db, search_id, ids):
    from .online_search import scene_rows
    canonical = {r[0] for r in db.execute(
        "SELECT canonical FROM search_scenes WHERE search_id=? AND canonical IN (SELECT value FROM json_each(?))",
        (search_id, json.dumps(list(ids))))} if len(ids)>10 else set()
    for key in set(ids)-canonical:
        products = members(db, search_id, key)
        if not any(v['id'] == key for v in products):
            raise ValidationError('所选产品不属于此检索记录')
        canonical.add(next(scene_rows(products))['id'])
    return canonical


def page(db, document, selected, offset, text, relation, minimum, order, product_type, estimates=None,
         min_effective=None, effective_status="all", conditions=None, min_scene_rate=None, *, ids_only=False):
    from . import effective_coverage as ec, image_filters, search_footprints
    estimates=estimates or {}
    def meta(value):
        return estimates.get(ec.scene_id(value),{})
    from .online_search import _ORDER_ALIASES, scene_key, scene_rows, preview_row, selected_outlines
    where, params = ['search_id=?'], [document['id']]
    if text:
        where.append('instr(identifiers,?)>0')
        params.append(text.casefold())
    if relation == 'intersects':
        where.append("relation IN ('intersects','touches')")
    elif relation in ('footprint_pending', 'footprint_estimated'):
        if not document.get('footprint_audit') and relation == 'footprint_pending':
            from .search_spatial import matches
            db.create_function("pending_outline", 1, lambda data: matches(
                next(scene_rows(json.loads(data))), "footprint_pending"), deterministic=True)
            where.append("outline IS NOT 1 AND pending_outline(data)")
        else:
            where.append("json_extract(data,'$[0].footprint_audit.status')=?")
            params.append(relation.removeprefix('footprint_'))
    elif relation != 'all':
        where.append('relation=?')
        params.append(relation)
    if product_type:
        where.append('instr(kinds,?)>0')
        params.append(product_type)
    if effective_status != "all":
        db.create_function("mask_pass", 1, lambda k:ec.matches(meta(k), None, effective_status), deterministic=True)
        where.append('mask_pass(canonical)')
    image_filters.online_sql(conditions or {}, where, params)
    base, base_params = ' AND '.join(where), params.copy()
    threshold = any(v is not None for v in (minimum, min_effective, min_scene_rate))
    if minimum is not None:
        where.append('coverage>=?')
        params.append(minimum)
    if min_effective is not None or min_scene_rate is not None:
        db.create_function("rate_pass", 1, lambda k:ec.matches(meta(k), min_effective, "all", min_scene_rate),
                           deterministic=True)
        where.append('rate_pass(canonical)')
    where = ' AND '.join(where)
    if ids_only:
        return selected, {r[0] for r in db.execute("SELECT canonical FROM search_scenes WHERE "+where, params)}
    excluded = dict(unknown=0, below=0)
    outside = set(selected)
    if threshold:
        count = 0
        for key, geo in db.execute("SELECT canonical,coverage FROM search_scenes WHERE "+base,
                                   base_params):
            reason = ec.threshold_reason(geo, meta(key), minimum, min_effective, min_scene_rate)
            if reason:
                excluded[reason] += 1
            else:
                count += 1
                outside.discard(key)
    else:
        count = db.execute('SELECT count(*) FROM search_scenes WHERE '+where, params).fetchone()[0]
        if selected:
            outside.difference_update(row[0] for row in db.execute(
                "SELECT canonical FROM search_scenes WHERE "+where+
                " AND canonical IN (SELECT value FROM json_each(?))", [*params, json.dumps(list(selected))]))
    document.update(excluded_by_threshold=excluded, outside_selection=sorted(outside))
    ordering = 'position'
    if order != 'source':
        key, _, direction = _ORDER_ALIASES.get(order, order).rpartition('_') if isinstance(order, str) else ('', '', '')
        expressions = {
            'selected': 'canonical IN (SELECT value FROM json_each(?))',
            'product': 'product', 'observed': 'observed', 'resolution': 'resolution', 'type': 'kind',
            'incidence': 'incidence', 'emission': 'emission', 'coverage': 'coverage',
            'relation': "CASE relation WHEN 'disjoint' THEN 0 WHEN 'touches' THEN 1 WHEN 'intersects' THEN 2 END",
        }
        if key in ('effective', 'scene_rate'):
            field = 'coverage' if key == 'effective' else 'scene_rate'
            db.create_function("mask_rate",1,lambda k:meta(k).get(field),deterministic=True)
            expressions[key]="mask_rate(canonical)"
        if key == 'size':
            # 新记录直接按窄列排序。只有旧记录按大小排序时才解析原始数据。
            from .online_search import image_size_estimates
            db.create_function("min_image_bytes", 1,
                               lambda data: min(image_size_estimates(json.loads(data)).values(), default=None),
                               deterministic=True)
            expressions["size"] = "CASE WHEN min_bytes=-1 THEN min_image_bytes(data) ELSE min_bytes END"
        if key not in expressions or direction not in ('asc','desc'):
            raise ValidationError('不支持的候选排序方式')
        if key == 'selected':
            params.append(json.dumps(list(selected)))
        ordering = expressions[key] + ' ' + direction + ' NULLS LAST, position'
    def read(sql, args):
        for record in db.execute(sql, args):
            yield from scene_rows(json.loads(record[0]))
    # 排序和深分页只搬动行号，避免 SQLite 把原始元数据与足迹一起写进临时排序文件。
    sql = 'SELECT rowid FROM search_scenes WHERE '+where+' ORDER BY '+ordering+' LIMIT 50 OFFSET ?'
    visible = []
    for (rowid,) in db.execute(sql, [*params, min(offset,count)]):
        item = next(read('SELECT data FROM search_scenes WHERE rowid=?', (rowid,)))
        if value:=meta(item["id"]):
            item["effective"]=value
        visible.append(preview_row(item, selected))
    footprints = []
    if len(selected) > search_footprints.INLINE_LIMIT:
        document["footprint_summary"] = search_footprints.summary(document, selected, db=db)
    elif selected:
        picked = read('SELECT data FROM search_scenes WHERE search_id=? AND scene IN '
                      '(SELECT value FROM json_each(?)) ORDER BY position',
                      (document['id'], json.dumps([scene_key(k) for k in selected])))
        footprints = selected_outlines(picked, document.setdefault("footprint_centers", []))
    document.pop('query_batches', None)
    document.update(matched=count, offset=offset, has_more=offset+50<count, selected_count=len(selected),
                    items=visible, footprints=footprints)
    return document
