"""月球 SER 观测元数据检索；结果独立保存，不把远端产品冒充本地输入。"""
import csv
import hashlib
import http.client
import io
import json
import math
import re
import sqlite3
import threading
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import date
from contextlib import closing, contextmanager

from .domain import ValidationError,ConflictError,validate_region
from .auditstate import fingerprint
from .store import now
from .observation_time import observation_utc
from . import search_spatial, search_batches, search_index, image_filters, __version__, effective_coverage as ec
from . import footprint_audit, search_footprints, search_window, image_directory

ENDPOINT='https://data.im-ldi.com/mds/search'
DATASETS={'shadowcam':('luna_shadowcam_pds','KPLO','ShadowCam'),
          'lroc_nac':('luna_lroc_pds_nac_edrcdr','LRO','LROC NAC')}
MAX_BYTES=16*1024**2
MAX_RESULTS=5000
_NAC_PRODUCT = re.compile(re.escape(DATASETS['lroc_nac'][0]) + r':(M[0-9]{9,10}[LR])[EC]')
_NAC_ID = re.compile(r'(M[0-9]{9,10}[LR])([EC]?)(?:\.IMG)?', re.I)


def nac_edr_text(text):
    """用完整 CDR 编号也能找到同一相机的 EDR，不改普通关键词。"""
    match = _NAC_ID.fullmatch(text.strip())
    return match[1].upper() + 'E' if match else text


def result_text(document, text):
    """新快照允许用定标编号匹配景号，不伪造未检索的 CDR 产品记录。"""
    if document.get('nac_metadata')=='EDR':
        match = _NAC_ID.fullmatch(text.strip())
        if match:
            return match[1]+'E' if match[2].upper()=='E' else match[1]
    return text


def safe_source_url(value):
    return isinstance(value,str) and bool(re.fullmatch(
        r'https://data\.im-ldi\.com/mds/[a-z_]+/[0-9]+|https://data\.im-ldi\.com/mds/shadowcam_published/M[0-9]{9}S|https://data\.lroc\.im-ldi\.com/lroc/view_lroc/[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*',value))


def expand_bounds(bounds, radius_m):
    """扩大查询窗口以寻找外侧控制连接，原研究区不变。"""
    from .production_grid import RADIUS
    angle=radius_m/RADIUS
    dlat=math.degrees(angle)
    extreme=max(abs(bounds["south"]),abs(bounds["north"]))
    north=min(90,bounds["north"]+dlat)
    south=max(-90,bounds["south"]-dlat)
    west,east=bounds["west"],bounds["east"]
    span=east-west + (360 if east<west else 0)
    dlon=180 if extreme+dlat>=90 else math.degrees(math.asin(min(1,math.sin(angle)/math.cos(math.radians(extreme)))))
    if span+2*dlon>=360:
        west,east=-180,180
    else:
        west=(west-dlon+180)%360-180
        east=(east+dlon+180)%360-180
    return dict(west=west,east=east,south=south,north=north)


def criteria(payload,task):
    allowed={'source','text','use_region','start_date','end_date','max_resolution','product_type','region','rim_m','query_bounds','directory_mode'}
    if not isinstance(payload,dict) or set(payload)-allowed:raise ValidationError('检索条件字段无效')
    if payload.get('directory_mode','online') not in ('auto','online','offline'):
        raise ValidationError('请选择目录优先、仅本地目录或联网检索')
    source=payload.get('source','shadowcam')
    if not isinstance(source,str) or source not in (*DATASETS,'combined'):raise ValidationError('请选择 ShadowCam、LROC NAC 或双源互补')
    text=payload.get('text','')
    if not isinstance(text,str) or len(text)>120 or any(ord(c)<32 for c in text):raise ValidationError('关键词应为最多 120 字符的单行文本')
    use_region=payload.get('use_region',bool(task.get('region')))
    if type(use_region) is not bool:raise ValidationError('区域选项必须为布尔值')
    rim=payload.get("rim_m",0)
    if type(rim) not in (int,float) or not 0<=rim<=100000 or rim and not use_region:
        raise ValidationError("仅按研究区检索时可向外围扩展 0 至 100000 米")
    bounds=None
    if use_region:
        if not task.get('region'):raise ValidationError('请先保存研究区，或取消按研究区检索')
        from .meridian_regions import search_bounds
        bounds=search_bounds(task['region'])
        if rim:
            bounds=expand_bounds(bounds,rim)
    if 'query_bounds' in payload:
        if rim:raise ValidationError('自定义经纬度时请直接调整边界，不可同时外扩')
        bounds=validate_region({'kind':'rectangle','bounds':payload['query_bounds']})['bounds']
    dates={}
    for key in ('start_date','end_date'):
        value=payload.get(key,'')
        if not isinstance(value,str) or (value and not re.fullmatch(r'\d{4}-\d{2}-\d{2}',value)):raise ValidationError('日期需为 YYYY-MM-DD')
        try:dates[key]=date.fromisoformat(value).isoformat() if value else ''
        except ValueError:raise ValidationError('日期需为有效 YYYY-MM-DD')
    if dates['start_date'] and dates['end_date'] and dates['start_date']>dates['end_date']:raise ValidationError('开始日期不能晚于结束日期')
    resolution=payload.get('max_resolution')
    if resolution is not None:
        if type(resolution) not in (int,float) or not math.isfinite(resolution) or not 0<resolution<=100000:raise ValidationError('最大分辨率必须为正数，单位米/像元')
    product_type=payload.get('product_type','')
    if product_type not in ('','EDR','CDR') or (source!='lroc_nac' and product_type):raise ValidationError('产品类型筛选仅支持 LROC NAC 的 EDR/CDR')
    if not any((bounds,text.strip(),*dates.values(),resolution)):raise ValidationError('至少填写区域、关键词、日期或分辨率条件')
    return {'source':source,'text':text.strip(),'use_region':use_region,'bounds':bounds,
            **({'directory_mode':payload['directory_mode']} if 'directory_mode' in payload else {}),
            **({'query_bounds':bounds} if 'query_bounds' in payload else {}),
            **dates,'max_resolution':resolution,'product_type':product_type,**({'rim_m':rim} if rim else {})}


LOCAL_STRATEGY = 'local_time_v1'


def needs_repair(document):
    return (document.get('spatial_strategy') != LOCAL_STRATEGY
            and search_window.needs_local(document.get('criteria', {}).get('bounds')))


def query_url(c, interval=None):
    dataset=DATASETS[c['source']][0];query={}
    # 产品级别是归档检索优化，不改变用户保存的条件或下载选项。
    level=c['product_type']
    if c['source']=='lroc_nac' and not level and not c.get('_legacy_mixed'):
        level='EDR'
    if c['text']:
        query['common-tsvector-text_search']=nac_edr_text(c['text']) if level=='EDR' else c['text']
    if c['bounds']:query['common-geography-pgg_search']=','.join(str(c['bounds'][k]) for k in ('west','east','south','north'))
    start,end=c['start_date'],c['end_date'];key=dataset+'-timestamptz-start_time'
    if interval:query[key]=f'rng,{interval[0]},{interval[1]}'
    elif start and end:query[key]=f'rng,{start}T00:00:00Z,{end}T23:59:59.999999Z'
    elif start:query[key]=f'rng,{start}T00:00:00Z,9999-12-31T23:59:59.999999Z'
    elif end:query[key]=f'rng,0001-01-01T00:00:00Z,{end}T23:59:59.999999Z'
    if c['max_resolution'] is not None:query[dataset+'-float8-resolution']=f'rng,0,{c["max_resolution"]}'
    if level:query[dataset+'-selectval-edr_cdr_indicator']=level
    params={'datasets':[dataset],'query':query,'map':{}}
    return ENDPOINT+'?'+urllib.parse.urlencode({'MDS_SEARCH':json.dumps(params,separators=(',',':'))})


def _first_url(remote, wrapped, window):
    if wrapped:
        return query_url(remote | {'bounds': remote['bounds'] | {'east': 180}})
    if window and not (remote['start_date'] or remote['end_date']):
        return query_url(remote, ('0001-01-01T00:00:00Z','9999-12-31T23:59:59.999999Z'))
    return query_url(remote)


class MetadataSource(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args):
        raise ValidationError('检索来源发生重定向，未跟随')


def metadata_request(url):
    if url!=ENDPOINT and not url.startswith(ENDPOINT+'?MDS_SEARCH='):
        raise ValidationError('只允许固定 SER 查询接口')
    request=urllib.request.Request(url,headers={'User-Agent':f'LunarWorkbench/{__version__} metadata-search'})
    return urllib.request.build_opener(MetadataSource()).open(request,timeout=30)


def fetch(url):
    try:
        with metadata_request(url) as response:
            if response.geturl()!=url:raise ValidationError('检索来源发生重定向，未采用结果')
            raw=response.read(MAX_BYTES+1)
    except urllib.error.HTTPError as exc:
        exc.close()
        if exc.code==429:
            raise ValidationError('SER 影像目录请求过于频繁，请稍后重试。') from exc
        raise ValidationError(f'SER 影像目录未能完成查询（HTTP {exc.code}）。') from exc
    except (OSError,http.client.HTTPException) as exc:
        reason=getattr(exc,'reason',exc)
        if isinstance(reason,TimeoutError) or str(reason).strip().lower()=='timed out':
            raise search_batches.MetadataTimeout('SER 影像目录响应超时，请稍后重试。') from exc
        raise ValidationError('SER 影像目录连接失败，请检查网络后重试。') from exc
    if len(raw)>MAX_BYTES:raise search_batches.ResponseTooLarge('检索响应超过 16 MiB，请缩小范围')
    def invalid_constant(value):raise ValueError('Nonfinite JSON value: '+value)
    try:return json.loads(raw,parse_constant=invalid_constant),hashlib.sha256(raw).hexdigest()
    except (ValueError,UnicodeError) as exc:raise ValidationError('检索来源未返回有效 JSON') from exc


def numeric(raw,key):
    try:
        if isinstance(raw[key], bool):
            return None
        value=float(raw[key])
        return value if math.isfinite(value) else None
    except (KeyError,ValueError,TypeError,OverflowError):return None


def footprint(raw):
    value=raw.get('pgg_search')
    if not value:return None,'not_provided'
    if (not isinstance(value,str) or len(value)>262144 or len(value)%2
            or not re.fullmatch('[0-9a-fA-F]+',value)):
        return None,'unsupported'
    try:
        from shapely.geometry import shape
        geometry=search_spatial.raw_outline(raw)
        search_spatial.validate_outline(geometry, polar=True)
        if not shape(geometry).is_valid:return None,'unsupported'
        try:search_spatial.validate_outline(geometry)
        except ValueError:return None,'seam_or_pole_unsupported'
        return geometry,'source_outline_unverified'
    except ImportError:return None,'optional_dependency_missing'
    except Exception:return None,'unsupported'


def _unpack(response,c):
    dataset=DATASETS[c['source']][0]
    if not isinstance(response,list) or len(response)!=1 or not isinstance(response[0],dict):raise ValidationError('SER 响应结构不支持')
    group=response[0];rows=group.get('data')
    if group.get('dataset')!=dataset or not isinstance(rows,list) or len(rows)>MAX_RESULTS:raise ValidationError('SER 数据集或结果数量不符合约定')
    try:total=int(group['total_count'])
    except (KeyError,ValueError,TypeError):raise ValidationError('来源缺少有效结果总数')
    if total<len(rows):raise ValidationError('来源结果总数与列表不一致')
    for raw in rows:
        if not isinstance(raw,dict):raise ValidationError('来源产品记录格式不支持')
        product=raw.get('identifier')
        if not isinstance(product,str) or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,200}',product):raise ValidationError('来源产品缺少有效标识')
    return rows,total


def _normalize_rows(rows,c):
    dataset,mission,instrument=DATASETS[c['source']]
    results=[];seen=set()
    for raw in rows:
        product=raw['identifier'];link=raw.get('url','')
        key=dataset+':'+product
        if key in seen:continue
        seen.add(key)
        geometry,geometry_status=footprint(raw)
        candidate='https://data.im-ldi.com'+link if isinstance(link,str) and link.startswith('/') else link
        url=candidate if safe_source_url(candidate) else None
        results.append({'id':key,'product_id':product,'mission':mission,'instrument':instrument,
                        'observed_at':raw.get('start_time'),'stop_time':raw.get('stop_time'),
                        'resolution_m':numeric(raw,'resolution'),'product_type':raw.get('edr_cdr_indicator'),
                        'incidence_deg':numeric(raw,'incidence_angle'),'emission_deg':numeric(raw,'emission_angle'),
                        'center_latitude':numeric(raw,'center_latitude'),'center_longitude':numeric(raw,'center_longitude'),
                        'source_url':url,'footprint':geometry,'footprint_status':geometry_status,
                        'quality_status':'not_evaluated','raw_metadata':raw})
    return results


def normalize(response,c,*,defer_truncated=False):
    raw,total=_unpack(response,c)
    rows=search_batches.within_dates(raw,c)
    if len(rows)!=len(raw):
        total=None
    truncated=total is None or total>len(rows)
    if defer_truncated and truncated:
        return [],total,len(rows),True
    return _normalize_rows(rows,c),total,len(rows),truncated


def _result_type(item):
    value = item.get('product_type')
    value = value.strip().upper() if isinstance(value, str) else None
    return value if value in ('EDR', 'CDR') else None


def scene_key(product_key):
    """仅 NAC 的标准 E/C 产品共享景号。L/R 和其他数据集始终分开。"""
    match = _NAC_PRODUCT.fullmatch(product_key)
    return match[1] if match else product_key


def image_size_estimates(group):
    """从 SER 像元维度推算主影像的未压缩体积。这里的结果永远不参与文件校验。"""
    sizes = {}
    for item in group:
        raw = item.get("raw_metadata") or {}
        def dimension(key):
            value = numeric(raw, key)
            return int(value) if value and 0 < value <= 1_000_000 and value.is_integer() else None

        width = dimension("line_samples")
        if not width:
            continue
        if item.get("instrument") == "ShadowCam":
            lines = dimension("lines")
            # 归档原片含偏置列，定标 CUB 为去除偏置列后的单波段 Float32。
            if width == 3144 and lines:
                sizes.update(raw=width*lines, calibrated=3072*lines*4)
        elif _NAC_PRODUCT.fullmatch(item["id"]):
            lines, bits = dimension("image_lines"), dimension("sample_bits")
            if lines and bits in (8, 16):
                role = "raw" if item["id"].endswith("E") else "calibrated"
                sizes[role] = width*lines*bits//8
                # 月面 NAC 的定标 I/F 为 16 位。只给预算估算，下载仍查官方文件页。
                if role == "raw" and bits == 8:
                    sizes.setdefault("calibrated", width*lines*2)
    return sizes


def scene_rows(items):
    """按首次出现的顺序分组，保留真实产品编号、来源页和可查询的原始产品。"""
    groups = {}
    for item in items:
        groups.setdefault(scene_key(item['id']), []).append(item)

    def priority(item):
        # 旧检索可能只复核了其中一个产品，优先保留可用来源页和已检查的足迹。
        return (bool(item.get('source_url')),
                (item.get('region_relation') or {}).get('status', 'not_checked') != 'not_checked',
                bool(item.get('footprint')), bool((item.get('raw_metadata') or {}).get('pgg_search')),
                item['product_id'].endswith('E'))

    for key, group in groups.items():
        estimates = image_size_estimates(group)
        if key == group[0]['id']:
            yield {**group[0], "size_estimates": estimates}
        else:
            primary = max(group, key=priority)
            yield {**primary, 'scene_id': key, 'product_ids': [v['product_id'] for v in group],
                   'size_estimates': estimates}


def canonical_selection(document, selected):
    """旧检索可能同时勾选 EDR 和 CDR。与结果页一样按景核对成员。"""
    if document.get("storage") == "scenes" or not selected:
        return selected
    scenes = {scene_key(key) for key in selected}
    return {row["id"] for row in scene_rows(document["items"]) if scene_key(row["id"]) in scenes}


def require_selection(document, selected, expected_key):
    ids = canonical_selection(document, selected)
    if fingerprint(sorted(ids)) != expected_key:
        raise ConflictError("检索勾选已变化，请核对候选范围并重新初筛")
    return ids


def stored_selection(db, document, raw):
    selected = set(json.loads(raw))
    if document.get("storage") == "scenes":
        return search_index.canonical_ids(db, document["id"], selected)
    return selected


def check_selection(db, task_id, document, expected_key):
    row = db.execute("SELECT selection FROM searches WHERE task_id=? AND id=?",
                     (task_id, document["id"])).fetchone()
    if not row:
        raise ConflictError("原检索已移除，请重新检索")
    return require_selection(document, stored_selection(db, document, row[0]), expected_key)


def preview_row(item, selected):
    row = {k: v for k, v in item.items() if k != "raw_metadata"}
    if (row.get("footprint_audit") or {}).get("status")=="pending":
        row.update(footprint=None,footprint_status="pending")
    elif not row.get("footprint") and (outline := search_spatial.preview_outline(item)):
        row.update(footprint=outline, footprint_status="polar_preview_unverified")
    row["selected"] = item["id"] in selected
    return row


def selected_outlines(items, centers=None):
    result = []
    for item in items:
        if outline := search_spatial.preview_outline(item):
            result.append(search_footprints.feature(item, outline))
        elif centers is not None and (point:=search_footprints.center(item)):
            centers.append(point)
    return result


def _review_scenes(items, region):
    # 一景只计入一次复核预算。数据库仍保存每份原始产品，供来源追溯和旧清单使用。
    # 新一轮选主产品前先去掉旧相交关系，避免复核后变为未检查时换主、丢失复核字段。
    items = [{k: v for k, v in item.items() if k != 'region_relation'}
             if 'region_relation' in item else item for item in items]
    scenes = list(scene_rows(items))
    reviewed, spatial = search_spatial.review(scenes, region)
    by_id = {v['id']: v for v in reviewed}
    products = []
    for item in items:
        if item['id'] in by_id:
            product = by_id[item['id']]
            # 景号与成员列表由原始编号派生，无需重复存储。
            product.pop('scene_id', None)
            product.pop('product_ids', None)
            product.pop('size_estimates', None)
        else:
            product = item
        products.append(product)
    return products, spatial


def _audit_inline(searches, document, products, report, original=None):
    groups = {}
    for item in products:
        groups.setdefault(scene_key(item["id"]), []).append(item)
    audit = footprint_audit.Audit(searches, document, report, original)
    audit.total = len(groups)
    keep = {scene_key(group[0]["id"]) for group in audit.apply(list(groups.values()))}
    audit.finish(document)
    report(stage="review")
    items, stats = _review_scenes([v for v in products if scene_key(v["id"]) in keep],
                                  document.get("region_snapshot"))
    document.update(spatial_review=stats, items=items)


def _observed_time(item):
    return observation_utc(item.get('observed_at'))


def _coverage(item):
    return numeric(item.get('region_relation'), 'coverage_percent')


_ORDER_ALIASES = {'newest': 'observed_desc', 'resolution': 'resolution_asc', 'coverage': 'coverage_desc'}
_RELATION_RANK = {'disjoint': 0, 'touches': 1, 'intersects': 2}


def _ordered_results(items, order, selected):
    if order == 'source':
        return items
    keys = {
        'selected': lambda row: row['id'] in selected,
        'product': lambda row: row.get('scene_id', row['product_id']).casefold(),
        'observed': _observed_time,
        'resolution': lambda row: numeric(row, 'resolution_m'),
        'size': lambda row: min(row.get("size_estimates", {}).values(), default=None),
        'type': _result_type,
        'incidence': lambda row: numeric(row, 'incidence_deg'),
        'emission': lambda row: numeric(row, 'emission_deg'),
        'relation': lambda row: _RELATION_RANK.get((row.get('region_relation') or {}).get('status')),
        'coverage': _coverage,
        'effective': lambda row: row.get("effective",{}).get("coverage"),
        'scene_rate': lambda row: row.get("effective",{}).get("scene_rate"),
    }
    if not isinstance(order, str):
        raise ValidationError('不支持的候选排序方式')
    column, _, direction = _ORDER_ALIASES.get(order, order).rpartition('_')
    if column not in keys or direction not in ('asc', 'desc'):
        raise ValidationError('不支持的候选排序方式')
    value_of = keys[column]
    known, unknown = [], []
    for item in items:
        value = value_of(item)
        if value is None:
            unknown.append(item)
        else:
            known.append((value, item))
    # 仅比较原始值，同值保持来源顺序。未检查与缺失项在两个方向上都排在末尾。
    known.sort(key=lambda pair: pair[0], reverse=direction == 'desc')
    return [item for _, item in known] + unknown


class OnlineSearch:
    def __init__(self,store):
        self.store=store;self.path=store.data_dir/'search.sqlite3';self.lock=threading.Lock()
        self.active = None
        self._legacy_dates = search_index.LegacyDates()
        with self.connection() as db:
            db.execute('CREATE TABLE IF NOT EXISTS searches (id TEXT PRIMARY KEY, task_id TEXT NOT NULL, revision INTEGER NOT NULL, created_at TEXT NOT NULL, document TEXT NOT NULL, selection TEXT NOT NULL)')
            db.execute('CREATE INDEX IF NOT EXISTS searches_task_time ON searches(task_id,created_at DESC)')
            search_index.ensure_schema(db)
            ec.ensure_schema(db)
            db.execute('CREATE INDEX IF NOT EXISTS scene_order ON search_scenes(search_id,position)')

    @contextmanager
    def connection(self):
        db=sqlite3.connect(self.path,timeout=15);db.row_factory=sqlite3.Row
        try:
            with db:yield db
        finally:db.close()

    def progress(self, task_id, cancel_id=None):
        self.store.get_task(task_id)
        active = self.active
        if active is None or active['task_id'] != task_id:
            return {'running':False}
        if cancel_id is not None and cancel_id == active['progress']['request_id']:
            active['stop'].set()
        return {'running':True, **active['progress']}

    def complete(self, task_id, search_id):
        """用原始检索条件新建快照，原选择、下载清单与历史记录不变。"""
        _, old, _ = self._record(task_id, search_id)
        if not (old.get('truncated') or needs_repair(old)):
            raise ValidationError('此检索没有待补查的批次或旧版极区范围')
        payload = {k:v for k,v in old['criteria'].items() if k!='bounds'}
        if payload['use_region']:
            if not old.get('region_snapshot'):
                raise ValidationError('旧检索缺少区域快照，请重新检索')
            payload['region'] = old['region_snapshot']
        return self.search(task_id, payload, previous=old)

    @contextmanager
    def _operation(self, task_id, **initial):
        if not self.lock.acquire(blocking=False):
            raise ValidationError('已有在线检索正在进行，请稍候')
        self.active = {'task_id':task_id, 'stop':threading.Event(),
                       'progress':{**initial, 'request_id':str(uuid.uuid4())}}
        def report(**fields):
            if self.active['stop'].is_set():
                raise ValidationError('已停止本次检索')
            self.active['progress'] = {**self.active['progress'], **fields}
        try:
            yield report
        finally:
            self.active = None
            self.lock.release()

    def verify_footprints(self, task_id, search_id):
        """只补原候选，不重跑全区检索。新快照保留原区域、版本、勾选和截断标记。"""
        with self._operation(task_id, stage="verify_footprints", processed=0, requests=0) as report:
            record, document, _ = self._record(task_id, search_id)
            document.update(id=str(uuid.uuid4()), created_at=now())
            indexed = document.get("storage") == "scenes"
            with closing(sqlite3.connect("")) as staging:
                if indexed:
                    audit = footprint_audit.Audit(self, document, report, search_id)
                    with self.connection() as db:
                        search_index.build(staging, document, search_index.stored_groups(db, search_id),
                                           report, audit=audit, stored=True)
                else:
                    document.setdefault("received", len(document["items"]))
                    _audit_inline(self, document, document["items"], report, search_id)
                report(stage="save")
                with self.connection() as db:
                    db.execute("BEGIN IMMEDIATE")
                    current = db.execute("SELECT document,selection FROM searches WHERE task_id=? AND id=?",
                                         (task_id, search_id)).fetchone()
                    if current is None or current["document"] != record["document"]:
                        raise ConflictError("原检索已更新或移除，请重新打开后再核验")
                    keys = {scene_key(key) for key in json.loads(current["selection"])}
                    after = self._scene_ids(staging, document)
                    selected = sorted(after[k] for k in keys if k in after)
                    document["footprint_audit"]["deselected"] = len(keys)-len(selected)
                    if document.get("completed_from"):
                        # 补查差集仍以最初记录为基准，避免将足迹核验误报成新增影像。
                        baseline = db.execute("SELECT document FROM searches WHERE task_id=? AND id=?",
                                              (task_id, document["completed_from"])).fetchone()
                        if baseline:
                            before = self._scene_ids(db, json.loads(baseline[0]))
                            document.update(added_count=len(after.keys()-before.keys()),
                                            missing_count=len(before.keys()-after.keys()))
                    db.execute("INSERT INTO searches VALUES (?,?,?,?,?,?)",
                               (document["id"],task_id,record["revision"],document["created_at"],
                                json.dumps(document, allow_nan=False),json.dumps(selected)))
                    if indexed:
                        search_index.publish(db, staging, document["id"])
                    report(stage="save")
            return self.page(task_id, document["id"])

    def directory(self,task_id,payload=None):
        self.store.get_task(task_id)
        if payload is not None:
            if not isinstance(payload,dict) or set(payload)!={"source","action"}:
                raise ValidationError("请选择要同步的目录和操作")
            with self._operation(task_id,stage="fetch",directory_job=True) as report:
                image_directory.Directory(self.store,payload["source"]).update(payload["action"],report)
        return [image_directory.Directory(self.store,s).info() for s in image_directory.SOURCES]

    def search(self,task_id,payload,*,previous=None):
        task=self.store.get_task(task_id);effective=task
        if isinstance(payload,dict) and 'region' in payload:
            if payload.get('use_region',True) is not True:raise ValidationError('提交本次区域时必须启用按区域检索')
            effective={**task,'region':validate_region(payload['region'])}
        c=criteria(payload,effective)
        if previous and previous['criteria'].get('bounds'):
            c['bounds'] = previous['criteria']['bounds']
        with self._operation(task_id, stage="fetch", requests=1) as report:
            region=effective.get('region') if c['use_region'] else None
            document={'id':str(uuid.uuid4()),'task_id':task_id,'revision':task['revision'],'created_at':now(),
                      'criteria':c,'region_snapshot':region,
                      'region_source':'request_snapshot' if 'region' in payload else 'saved_task' if region else 'none',
                      'source':'SER Data Portal'}
            if c["source"] in ("lroc_nac","combined"):
                document["nac_metadata"]=c["product_type"] or "EDR"
            plans=image_directory.plan(self.store,c)
            if plans:
                with closing(sqlite3.connect('')) as staging:
                    image_directory.build(self,staging,document,plans,report)
                    return self._save_search(staging,task_id,task,document,previous,report)
            # SER 会将 ±180° 视为同一经线。极区和宽窗口只按时间等条件取目录，
            # 本地按足迹裁选，原研究区仍单独用于计算覆盖率。
            window = search_window.Window(c['bounds']) if search_window.needs_local(c['bounds']) else None
            remote = c | {'bounds':None} if window else c
            wrapped = remote['bounds'] and remote['bounds']['west'] > remote['bounds']['east']
            combined = c['source']=='combined'
            first = remote | {"source":"shadowcam"} if combined else remote
            url = _first_url(first, wrapped, window)
            try:
                initial=fetch(url)
                if window or wrapped or combined:
                    split=True
                else:
                    products,total,received,split=normalize(initial[0],c,defer_truncated=True)
            except search_batches.ResponseTooLarge:
                initial=None
                split=True
            document['query_url']=url
            with closing(sqlite3.connect('')) as staging:
                if split:
                    collect = search_batches.collect_wrapped if wrapped else search_batches.collect
                    options = {'window':window} if window else {}
                    if window:
                        document['spatial_strategy'] = LOCAL_STRATEGY
                    document.update(collect(staging,first,initial,url,fetch,_unpack,report,**options))
                    if combined:
                        other=remote | {"source":"lroc_nac"}
                        second_url=_first_url(other, wrapped, window)
                        with closing(sqlite3.connect('')) as second:
                            def progress_other(**fields):
                                report(**{**fields,"requests":fields.get("requests",0)+document["batch_count"],
                                          "received":fields.get("received",0)+document.get("catalog_received",document["received"]),
                                          "candidates":fields.get("candidates",0)+document["received"],"total":None})
                            progress_other(stage="fetch",requests=1)
                            try:
                                data=fetch(second_url)
                            except search_batches.ResponseTooLarge:
                                data=None
                            extra=collect(second,other,data,second_url,fetch,_unpack,progress_other,**options)
                            document["source_counts"]=dict(shadowcam=document["received"],lroc_nac=extra["received"])
                            if window:
                                for key in ('catalog_total','catalog_received','window_unknown'):
                                    document[key] = (document[key]+extra[key] if document[key] is not None
                                                     and extra[key] is not None else None)
                            for key in ("batch_count","received","deduplicated","query_batches"):
                                document[key]+=extra[key]
                            document["batch_issue"]="；".join(filter(None,(document["batch_issue"],extra["batch_issue"])))
                            document["truncated"]|=extra["truncated"]
                            document["total_reported"]=None if document["truncated"] else document["received"]
                            document["response_sha256"]=hashlib.sha256((document["response_sha256"]+extra["response_sha256"]).encode()).hexdigest()
                            def both():
                                for source,connection in (("shadowcam",staging),("lroc_nac",second)):
                                    for members in search_batches.raw_scenes(connection):
                                        yield source,members
                            report(received=document['received'], total=document['total_reported'])
                            search_index.build(staging,document,both(),report,
                                               audit=footprint_audit.Audit(self, document, report))
                    elif window and document['batch_count']==1 and not document['truncated']:
                        # 小快照继续使用原有的内联存储。
                        split=False
                        total=received=document['received']
                        products=_normalize_rows((json.loads(row[0]) for row in staging.execute(
                            'SELECT data FROM raw ORDER BY rowid')), c)
                    else:
                        report(received=document['received'], total=document['total_reported'])
                        search_index.build(staging,document,search_batches.raw_scenes(staging),report,
                                           audit=footprint_audit.Audit(self, document, report))
                if not split:
                    document.update(response_sha256=initial[1],total_reported=total,
                                    received=received,deduplicated=received-len(products),truncated=False)
                    _audit_inline(self, document, products, report)
                return self._save_search(staging,task_id,task,document,previous,report)

    def _save_search(self,staging,task_id,task,document,previous,report):
        report(stage='save')
        with self.connection() as db:
            selected = []
            if previous:
                db.execute('BEGIN IMMEDIATE')
                selected = self._carry_selection(db, staging, previous, document)
            db.execute('INSERT INTO searches VALUES (?,?,?,?,?,?)',(document['id'],task_id,task['revision'],document['created_at'],json.dumps(document,allow_nan=False),json.dumps(sorted(selected))))
            if document.get("storage")=="scenes":
                search_index.publish(db, staging, document['id'])
            report(stage="save")
        return self.page(task_id,document['id'])

    def _record(self,task_id,search_id):
        self.store.get_task(task_id)
        with self.connection() as db:
            db.execute("BEGIN")
            record=db.execute('SELECT * FROM searches WHERE task_id=? AND id=?',(task_id,search_id)).fetchone()
            if record is None:raise KeyError(search_id)
            document=json.loads(record['document'])
            return record,document,stored_selection(db, document, record['selection'])

    @staticmethod
    def _scene_ids(db, document):
        if document.get('storage')=='scenes':
            return dict(db.execute('SELECT scene,canonical FROM search_scenes WHERE search_id=?',(document['id'],)))
        return {scene_key(row['id']):row['id'] for row in scene_rows(document['items'])}

    def _carry_selection(self, db, staging, previous, document):
        # 在保存时读取最新勾选。补查中途掉线后再试，仍与最初记录比较，
        # 以免把首次已检出的影像误算为新增，或遗失部分批次暂未取回的勾选。
        def read(search_id):
            row = db.execute('SELECT document,selection FROM searches WHERE task_id=? AND id=?',
                             (document['task_id'],search_id)).fetchone()
            if row is None:
                raise ConflictError('原检索已移除，无法补查')
            return json.loads(row[0]), {scene_key(key) for key in json.loads(row[1])}

        baseline = previous['id']
        if previous.get('truncated') and previous.get('completed_from'):
            baseline = previous['completed_from']
        original, chosen = read(baseline)
        if baseline != previous['id']:
            partial, changed = read(previous['id'])
            chosen.difference_update(self._scene_ids(db, partial))
            chosen.update(changed)
            document['retried_from'] = previous['id']
        before = self._scene_ids(db,original)
        after = self._scene_ids(staging,document)
        document.update(completed_from=baseline, previous_count=len(before),
                        added_count=len(after.keys()-before.keys()),
                        missing_count=len(before.keys()-after.keys()),
                        missing_selected=len(chosen-after.keys()))
        return [after[key] for key in chosen if key in after]

    def select_additions(self, task_id, search_id, *, expected_selection_key=None):
        """只切换新快照中的勾选，旧快照及其清单不变。"""
        self.store.get_task(task_id)
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            def read(key):
                row=db.execute('SELECT document FROM searches WHERE task_id=? AND id=?',(task_id,key)).fetchone()
                if row is None:
                    raise ValidationError('找不到补查前后的检索记录')
                return json.loads(row[0])
            current=read(search_id)
            if expected_selection_key is not None:
                try:
                    check_selection(db,task_id,current,expected_selection_key)
                except ConflictError as exc:
                    raise ConflictError('勾选已发生变化，未替换为新增景。请核对后重试。') from exc
            prior=read(current.get('completed_from'))
            old=self._scene_ids(db,prior)
            selected=sorted(v for k,v in self._scene_ids(db,current).items() if k not in old)
            if not selected or len(selected)!=current.get('added_count'):
                raise ConflictError('新增景数已变化，请重新核对')
            db.execute('UPDATE searches SET selection=? WHERE task_id=? AND id=?',
                       (json.dumps(selected),task_id,search_id))
        result=dict(selected_count=len(selected))
        if expected_selection_key is not None:
            result['selection_key']=fingerprint(selected)
        return result

    def require(self,task_id,search_id):
        """清单和本地匹配只需要确认归属，避免反复解析整批足迹。"""
        self.store.get_task(task_id)
        with self.connection() as db:
            row=db.execute('SELECT 1 FROM searches WHERE task_id=? AND id=?',(task_id,search_id)).fetchone()
        if row is None:raise KeyError(search_id)

    def history(self,task_id):
        self.store.get_task(task_id)
        with self.connection() as db:
            applied = db.execute("SELECT search_id FROM smart_plans WHERE task_id=?", (task_id,)).fetchone()
            rows=db.execute("""SELECT id,created_at,revision,
                json_extract(document,'$.criteria.source','$.criteria.bounds','$.spatial_strategy',
                    '$.truncated','$.added_count','$.footprint_audit','$.window_unknown') AS summary
                FROM searches WHERE task_id=? ORDER BY created_at DESC, rowid DESC""",(task_id,))
            history=[]
            for row in rows:
                item=dict(row)
                if applied and item["id"] == applied["search_id"]:
                    item["has_smart_plan"] = True
                source,bounds,strategy,truncated,added,audit,unknown=json.loads(item.pop('summary'))
                if audit is not None:
                    item["footprint_audit"] = audit
                if unknown is not None:
                    item["window_unknown"] = unknown
                item.update(source=source,truncated=bool(truncated),added_count=added,
                            needs_repair=needs_repair(dict(criteria=dict(bounds=bounds),spatial_strategy=strategy)))
                history.append(item)
        return history

    def select_matching(self, task_id, search_id, payload):
        expected = {}
        include_keys = False
        if isinstance(payload, dict):
            payload = payload.copy()
            include_keys = payload.pop("include_keys", False)
            for name in ("expected_selection_key", "expected_matched_key", "expected_matched"):
                if name in payload:
                    expected[name] = payload.pop(name)
            count = expected.get("expected_matched", 0)
            if (type(include_keys) is not bool or (include_keys and payload.get("operation") != "count") or
                    type(count) is not int or count < 0 or
                    not isinstance(expected.get("expected_selection_key", ""), str) or
                    not isinstance(expected.get("expected_matched_key", ""), str)):
                raise ValidationError("请核对批量操作的勾选范围")
        operation, filters = image_filters.request(payload, {
            "q", "relation", "min_coverage", "min_effective", "min_scene_rate", "effective_status", "conditions",
            "threshold_view"})
        # 只在写入时冻结同一检索的勾选与有效区记录。全选不逐页传输足迹或原始元数据。
        with self.connection() as db:
            if operation != "count":
                db.execute("BEGIN IMMEDIATE")
            previous, matches = self.page(task_id, search_id, **filters, _ids_only=True)
            # 预览不逐景传输 ID。即使后台核验后匹配数量相同，也要核对成员。
            keys = {}
            if include_keys or "expected_selection_key" in expected:
                keys["selection_key"] = fingerprint(sorted(previous))
            if "expected_selection_key" in expected and expected["expected_selection_key"] != keys["selection_key"]:
                raise ConflictError("勾选已发生变化，未执行批量操作。请核对后重试。")
            if "expected_matched" in expected and expected["expected_matched"] != len(matches):
                raise ConflictError("匹配数量已发生变化，未执行批量操作。请核对后重试。")
            if include_keys or "expected_matched_key" in expected:
                keys["matched_key"] = fingerprint(sorted(matches))
            if "expected_matched_key" in expected and expected["expected_matched_key"] != keys["matched_key"]:
                raise ConflictError("匹配影像已发生变化，未执行批量操作。请核对后重试。")
            selected = previous
            if operation != "count" and matches:
                selected = (previous | matches if operation == "add" else
                            previous - matches if operation == "remove" else matches)
                db.execute("UPDATE searches SET selection=? WHERE task_id=? AND id=?",
                           (json.dumps(sorted(selected)), task_id, search_id))
        return dict(matched=len(matches), selected_count=len(selected),
                    matched_selected=len(previous & matches), **(keys if include_keys else {}))

    def page(self,task_id,search_id,offset=0,q='',relation='all',min_coverage=None,order='source',
             product_type='',min_effective=None,effective_status="all",conditions=None,min_scene_rate=None,
             *,_ids_only=False,threshold_view="matched"):
        if type(offset) is not int or offset<0 or not isinstance(q,str) or len(q)>200:raise ValidationError('结果分页或筛选参数无效')
        if not isinstance(relation,str) or relation not in search_spatial.FILTERS:raise ValidationError('不支持的足迹关系筛选')
        if min_coverage is not None and (type(min_coverage) not in (int,float) or not 0<=min_coverage<=100):
            raise ValidationError('最低研究区覆盖率应在 0 至 100 之间')
        if product_type not in ('', 'EDR', 'CDR'):
            raise ValidationError('产品类型须为 EDR、CDR 或全部')
        if not isinstance(effective_status,str):raise ValidationError('有效区分析状态无效')
        ec.validate_filter(min_effective,effective_status,min_scene_rate)
        if threshold_view not in ("matched", "unknown"):
            raise ValidationError("不支持的门槛筛选视图")
        if threshold_view == "unknown" and min_coverage is min_effective is min_scene_rate is None:
            raise ValidationError("请先设置至少一项覆盖率或成像率门槛")
        conditions = image_filters.validate(conditions)
        _, document, selected = self._record(task_id, search_id)
        q=result_text(document,q)
        document["threshold_view"] = threshold_view
        document['needs_repair']=needs_repair(document)
        task = self.store.get_task(task_id)
        region_key=ec.active_key(self,task_id,ec.study(document,task))
        estimates=ec.read(self,task_id,region_key)
        document.update(effective_key=region_key, effective_current=ec.cg.key(ec.study(document,task))==ec.cg.key(task.get("region")),
                        area_key=ec.area_key(document, task))
        from .search_ranking import PURPOSES, Ranking
        ranking=None
        if not _ids_only and isinstance(order,str) and order in PURPOSES:
            geometry=bool(document.get("region_snapshot") or (document.get("spatial_review") or {}).get("study_area_m2"))
            ranking=Ranking(order,self.store,task_id,estimates,geometry=geometry,analysis=bool(region_key))
            document["rank_note"]=ranking.note
        if document.get('storage') == 'scenes':
            document['current_revision'] = self.store.get_task(task_id)['revision']
            if not _ids_only:
                document['selection_key'] = fingerprint(sorted(selected))
            with self.connection() as db:
                db.execute("BEGIN")
                return search_index.page(db, document, selected, offset, q, relation, min_coverage, order, product_type,
                                         estimates,min_effective,effective_status,conditions,min_scene_rate,
                                         ids_only=_ids_only,ranking=ranking,threshold_view=threshold_view,
                                         legacy_dates=self._legacy_dates)
        products = document.pop('items')
        items = list(scene_rows(products))
        selected_scenes = {scene_key(key) for key in selected}
        selected = {v['id'] for v in items if scene_key(v['id']) in selected_scenes}
        # 历史快照曾逐产品统计，浏览时按景汇总，不改写磁盘上的原始记录。
        if len(items) != len(products) and document.get('spatial_review', {}).get('counts'):
            counts = dict.fromkeys(document['spatial_review']['counts'], 0)
            for item in items:
                status = (item.get('region_relation') or {}).get('status', 'not_checked')
                counts[status] = counts.get(status, 0) + 1
            document['spatial_review']['counts'] = counts
        matches = []
        excluded = dict(unknown=0, below=0)
        text = q.casefold()
        # 兼容旧客户端指定单一产品类型的请求，界面默认按整景查询。
        allowed = {scene_key(v['id']) for v in products if _result_type(v) == product_type} if product_type else None
        for item in items:
            if allowed is not None and scene_key(item['id']) not in allowed:
                continue
            if text and not any(text in p.casefold() for p in item.get('product_ids', [item['product_id']])):
                continue
            if not search_spatial.matches(item, relation):
                continue
            if conditions and not image_filters.matches(
                    conditions, sensor="shadowcam" if item.get("instrument")=="ShadowCam" else "lroc_nac",
                    observed=item.get("observed_at"), resolution=numeric(item, "resolution_m"),
                    incidence=numeric(item, "incidence_deg"), emission=numeric(item, "emission_deg")):
                continue
            meta=estimates.get(ec.scene_id(item['id']),{})
            if not ec.matches(meta,None,effective_status):
                continue
            reason = ec.threshold_reason(_coverage(item), meta, min_coverage, min_effective, min_scene_rate)
            if reason:
                excluded[reason] += 1
            if reason != ("unknown" if threshold_view == "unknown" else None):
                continue
            if meta:
                item["effective"]=meta
            matches.append(item)
        if _ids_only:
            return selected, {item["id"] for item in matches}
        if relation!="all" or effective_status!="all" or any(v is not None for v in (min_coverage,min_effective,min_scene_rate)):
            document["matched_key"] = fingerprint(sorted(item["id"] for item in matches))
        document.update(excluded_by_threshold=excluded, selection_key=fingerprint(sorted(selected)),
                        outside_selection=sorted(selected.difference(item["id"] for item in matches)))
        if ranking:
            matches.sort(key=ranking.row_key,reverse=True)
        else:
            matches = _ordered_results(matches, order, selected)
        page=matches[offset:offset+50]
        if ranking:
            for row in page:
                ranking.explain(row)
        if len(selected)>search_footprints.INLINE_LIMIT:
            document['footprint_summary']=search_footprints.summary(document,selected,rows=items)
        document["footprint_centers"] = []
        document.update(total_loaded=len(items),matched=len(matches),offset=offset,has_more=offset+50<len(matches),
                        merged_products=len(products)-len(items),
                        selected_count=len(selected),current_revision=self.store.get_task(task_id)['revision'],
                        items=[preview_row(item, selected) for item in page],
                        footprints=[] if 'footprint_summary' in document else selected_outlines((v for v in items if v["id"] in selected), document["footprint_centers"]))
        return document

    def review_region(self,task_id,search_id):
        record,document,_=self._record(task_id,search_id)
        indexed = document.get('storage') == 'scenes'
        with closing(sqlite3.connect('')) as staging:
            if indexed:
                with self.connection() as db:
                    search_index.build(staging, document, search_index.stored_groups(db, search_id),
                                       lambda **kw: None, stored=True)
            else:
                items,spatial=_review_scenes(document['items'],document.get('region_snapshot'))
                document.update(items=items,spatial_review=spatial)
            with self.connection() as db:
                changed=db.execute('UPDATE searches SET document=? WHERE task_id=? AND id=? AND document=?',
                                   (json.dumps(document,allow_nan=False),task_id,search_id,record['document'])).rowcount
                if changed!=1:raise ConflictError('检索记录已被其他窗口更新，请刷新后重试')
                if indexed:
                    search_index.publish(db, staging, search_id)
        return self.page(task_id,search_id)

    def selection(self,task_id,search_id,offset=0,*,subset=None):
        from .stereo_pairs import selection_item
        if type(offset) is not int or offset < 0:
            raise ValidationError('勾选列表分页参数无效')
        _, document, selected = self._record(task_id, search_id)
        limit = 50
        # 即使只查看筛选外的一页，也用全部勾选的景核对原列表。
        full_selection = None
        if subset is not None:
            if (not isinstance(subset,list) or len(subset)>limit or offset
                    or not all(isinstance(k,str) and len(k)<=240 for k in subset)):
                raise ValidationError("每页最多查看 50 景已勾选影像")
            full_selection = canonical_selection(document, selected)
            if any(k not in selected and k not in full_selection for k in subset):
                raise ConflictError("勾选已变化，请刷新检索结果")
            selected=set(subset)
        if document.get('storage') == 'scenes':
            with self.connection() as db:
                ids, rows = search_index.selection_page(db, search_id, selected, offset, limit)
        else:
            chosen = list(self._selected(document, selected))
            ids = [row['id'] for row in chosen]
            rows = chosen[offset:offset+limit]
        return dict(selected_ids=ids, items=[selection_item(row) for row in rows],
                    offset=offset, has_more=offset+limit<len(ids),
                    selection_key=fingerprint(sorted(ids if full_selection is None else full_selection)))

    def select(self,task_id,search_id,payload):
        if not isinstance(payload,dict) or set(payload)!={'ids','selected'} or type(payload['selected']) is not bool or not isinstance(payload['ids'],list) or len(payload['ids'])>MAX_RESULTS or any(not isinstance(v,str) for v in payload['ids']):raise ValidationError('检索结果选择参数无效')
        return self.mark_pair_scenes(task_id,search_id,payload['ids'],payload['selected'])

    def mark_pair_scenes(self,task_id,search_id,scene_ids,checked):
        self.store.get_task(task_id)
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT document,selection FROM searches WHERE task_id=? AND id=?',(task_id,search_id)).fetchone()
            if row is None:raise KeyError(search_id)
            document = json.loads(row['document'])
            ids=set(scene_ids)
            if document.get('storage') == 'scenes':
                targets = search_index.select(db, search_id, ids)
                selected = stored_selection(db, document, row['selection'])
                selected = selected | targets if checked else selected - targets
            else:
                products = document['items']
                known={v['id'] for v in products}
                if not ids<=known:raise ValidationError('所选产品不属于此检索记录')
                selected = {scene_key(key) for key in json.loads(row['selection'])}
                targets = {scene_key(key) for key in ids}
                selected = selected | targets if checked else selected - targets
                selected = {v['id'] for v in scene_rows(products) if scene_key(v['id']) in selected}
            db.execute('UPDATE searches SET selection=? WHERE task_id=? AND id=?',(json.dumps(sorted(selected)),task_id,search_id))
        return {'selected_count':len(selected)}

    def detail(self,task_id,search_id,product_id):
        _,document,_=self._record(task_id,search_id)
        if document.get('storage') == 'scenes':
            with self.connection() as db:
                document['items'] = search_index.members(db, search_id, product_id)
        for item in document['items']:
            if item['id']==product_id:
                key = scene_key(product_id)
                if key != product_id:
                    item['related_products'] = [v for v in document['items']
                                                if v['id'] != product_id and scene_key(v['id']) == key]
                return item
        raise KeyError(product_id)

    def _selected(self,document,selected):
        if document.get('storage') == 'scenes':
            with self.connection() as db:
                yield from search_index.selected_rows(db, document['id'], selected)
        else:
            scenes = {scene_key(key) for key in selected}
            for row in scene_rows(document['items']):
                if scene_key(row['id']) in scenes:
                    yield row

    def export(self,task_id,search_id,*,expected_key=None):
        _,document,selected=self._record(task_id,search_id)
        if expected_key is not None and expected_key!=fingerprint(sorted(canonical_selection(document,selected))):
            raise ConflictError("检索勾选已变化，请刷新结果并核对后重新导出")
        output=io.StringIO();writer=csv.writer(output)
        products = ('product_id','mission','instrument','product_type','observed_at','stop_time','resolution_m',
                    'incidence_deg','emission_deg','source_url','quality_status','footprint_status')
        details = ('source','method','sample_m','valid_cells','total_cells','estimated','reason',
                   'source_m','valid_area_m2','area_m2')
        writer.writerow([*products,'search_id','searched_at','task_revision','query_url','region_relation',
                         'relation_method','region_geometry_sha256','estimated_study_coverage_percent',
                         'estimated_overlap_m2','study_area_m2','relation_detail','scene_id','source_product_ids',
                         'effective_percent','effective_status','effective_source','sample_m','signal_percent',
                         'texture_percent','scene_rate_percent',*('scene_rate_'+key for key in details)])
        estimates=ec.read(self,task_id,ec.active_key(self,task_id,ec.study(document,self.store.get_task(task_id))))
        def cell(value):
            value='' if value is None else str(value)
            return "'"+value if value.lstrip().startswith(('=','+','-','@')) else value
        for v in self._selected(document,selected):
            meta=estimates.get(ec.scene_id(v['id']),{})
            info=meta.get('scene_rate_info') or {}
            relation=v.get('region_relation') or {}
            writer.writerow([*(cell(v.get(k)) for k in products),
                document['id'],document['created_at'],document['revision'],document['query_url'],
                relation.get('status','not_checked'),relation.get('method',''),relation.get('region_geometry_sha256',''),
                relation.get('coverage_percent'),relation.get('overlap_m2'),
                document.get('spatial_review',{}).get('study_area_m2'),cell(relation.get('detail')),
                cell(v.get('scene_id', v['product_id'])), cell('|'.join(v.get('product_ids', [v['product_id']]))),
                meta.get('coverage'),meta.get('status','pending'),cell(meta.get('source')),meta.get('sample_m'),
                meta.get('signal'),meta.get('texture'),meta.get('scene_rate'),
                *(cell(info.get(k)) for k in details)])
        return '\ufeff'+output.getvalue()
