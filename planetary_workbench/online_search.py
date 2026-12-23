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
from datetime import date, datetime, timezone
from contextlib import closing, contextmanager

from .domain import ValidationError,ConflictError,validate_region
from .store import now
from . import search_spatial, search_batches, search_index, image_filters, __version__, effective_coverage as ec

ENDPOINT='https://data.im-ldi.com/mds/search'
DATASETS={'shadowcam':('luna_shadowcam_pds','KPLO','ShadowCam'),
          'lroc_nac':('luna_lroc_pds_nac_edrcdr','LRO','LROC NAC')}
MAX_BYTES=16*1024**2
MAX_RESULTS=5000
_NAC_PRODUCT = re.compile(re.escape(DATASETS['lroc_nac'][0]) + r':(M[0-9]{9,10}[LR])[EC]')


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
    allowed={'source','text','use_region','start_date','end_date','max_resolution','product_type','region','rim_m'}
    if not isinstance(payload,dict) or set(payload)-allowed:raise ValidationError('检索条件字段无效')
    source=payload.get('source','shadowcam')
    if not isinstance(source,str) or source not in (*DATASETS,'combined'):raise ValidationError('请选择 ShadowCam、LROC NAC 或双源互补')
    text=payload.get('text','')
    if not isinstance(text,str) or len(text)>120 or any(ord(c)<32 for c in text):raise ValidationError('关键词应为最多 120 字符的单行文本')
    use_region=payload.get('use_region',True)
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
            **dates,'max_resolution':resolution,'product_type':product_type,**({'rim_m':rim} if rim else {})}


def query_url(c, interval=None):
    dataset=DATASETS[c['source']][0];query={}
    if c['text']:query['common-tsvector-text_search']=c['text']
    if c['bounds']:query['common-geography-pgg_search']=','.join(str(c['bounds'][k]) for k in ('west','east','south','north'))
    start,end=c['start_date'],c['end_date'];key=dataset+'-timestamptz-start_time'
    if interval:query[key]=f'rng,{interval[0]},{interval[1]}'
    elif start and end:query[key]=f'rng,{start}T00:00:00Z,{end}T23:59:59.999999Z'
    elif start:query[key]=f'rng,{start}T00:00:00Z,9999-12-31T23:59:59.999999Z'
    elif end:query[key]=f'rng,0001-01-01T00:00:00Z,{end}T23:59:59.999999Z'
    if c['max_resolution'] is not None:query[dataset+'-float8-resolution']=f'rng,0,{c["max_resolution"]}'
    if c['product_type']:query[dataset+'-selectval-edr_cdr_indicator']=c['product_type']
    params={'datasets':[dataset],'query':query,'map':{}}
    return ENDPOINT+'?'+urllib.parse.urlencode({'MDS_SEARCH':json.dumps(params,separators=(',',':'))})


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
    except (OSError,urllib.error.URLError,http.client.HTTPException) as exc:raise ValidationError('SER 检索网络失败，请保留条件稍后重试：'+str(exc)) from exc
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
    rows,total=_unpack(response,c)
    if defer_truncated and total>len(rows):
        return [],total,len(rows),True
    return _normalize_rows(rows,c),total,len(rows),total>len(rows)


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
    return sizes


def scene_rows(items):
    """按首次出现的顺序分组，保留真实产品编号、来源页和可查询的原始产品。"""
    groups = {}
    for item in items:
        groups.setdefault(scene_key(item['id']), []).append(item)

    def priority(item):
        # 旧检索可能只复核了其中一个产品，优先保留可用来源页和已检查的足迹。
        return (bool(item.get('source_url')),
                item.get('region_relation', {}).get('status', 'not_checked') != 'not_checked',
                bool(item.get('footprint')), bool(item.get('raw_metadata', {}).get('pgg_search')),
                item['product_id'].endswith('E'))

    for key, group in groups.items():
        estimates = image_size_estimates(group)
        if key == group[0]['id']:
            yield {**group[0], "size_estimates": estimates}
        else:
            primary = max(group, key=priority)
            yield {**primary, 'scene_id': key, 'product_ids': [v['product_id'] for v in group],
                   'size_estimates': estimates}


def _review_scenes(items, region):
    # 一景只计入一次复核预算。数据库仍保存每份原始产品，供来源追溯和旧清单使用。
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
            # 旧数据的另一份产品可能留有上一次复核的相交关系。
            product = {k: v for k, v in item.items() if k != 'region_relation'}
        products.append(product)
    return products, spatial


def _observed_time(item):
    try:
        instant = datetime.fromisoformat(item.get('observed_at'))
    except (TypeError, ValueError):
        return None
    return instant if instant.tzinfo else instant.replace(tzinfo=timezone.utc)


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
        'relation': lambda row: _RELATION_RANK.get(row.get('region_relation', {}).get('status')),
        'coverage': _coverage,
        'effective': lambda row: row.get("effective",{}).get("coverage"),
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
        _, old, selected = self._record(task_id, search_id)
        if not old.get('truncated'):
            raise ValidationError('这次检索未被截断')
        payload = {k:v for k,v in old['criteria'].items() if k!='bounds'}
        if payload['use_region']:
            if not old.get('region_snapshot'):
                raise ValidationError('旧检索缺少区域快照，请重新检索')
            payload['region'] = old['region_snapshot']
        return self.search(task_id, payload, previous=(search_id,selected))

    def search(self,task_id,payload,*,previous=None):
        task=self.store.get_task(task_id);effective=task
        if isinstance(payload,dict) and 'region' in payload:
            if payload.get('use_region',True) is not True:raise ValidationError('提交本次区域时必须启用按区域检索')
            effective={**task,'region':validate_region(payload['region'])}
        c=criteria(payload,effective)
        if not self.lock.acquire(blocking=False):raise ValidationError('已有在线检索正在进行，请稍候')
        self.active = {'task_id':task_id, 'stop':threading.Event(),
                       'progress':{'stage':'fetch','requests':1,'request_id':str(uuid.uuid4())}}
        def report(**fields):
            if self.active['stop'].is_set():
                raise ValidationError('已停止本次检索')
            self.active['progress'] = {**self.active['progress'], **fields}
        try:
            wrapped = c['bounds'] and c['bounds']['west'] > c['bounds']['east']
            combined = c['source']=='combined'
            first = c | {"source":"shadowcam"} if combined else c
            url=query_url(first | {"bounds": c['bounds'] | {"east": 180}} if wrapped else first)
            try:
                initial=fetch(url)
                if wrapped or combined:
                    split=True
                else:
                    products,total,received,split=normalize(initial[0],c,defer_truncated=True)
            except search_batches.ResponseTooLarge:
                initial=None
                split=True
            region=effective.get('region') if c['use_region'] else None
            document={'id':str(uuid.uuid4()),'task_id':task_id,'revision':task['revision'],'created_at':now(),
                      'criteria':c,'region_snapshot':region,
                      'region_source':'request_snapshot' if 'region' in payload else 'saved_task' if region else 'none',
                      'query_url':url,'source':'SER Data Portal'}
            with closing(sqlite3.connect('')) as staging:
                if split:
                    collect = search_batches.collect_wrapped if wrapped else search_batches.collect
                    document.update(collect(staging,first,initial,url,fetch,_unpack,report))
                    if combined:
                        other=c | {"source":"lroc_nac"}
                        second_url=query_url(other | {"bounds": c["bounds"] | {"east":180}} if wrapped else other)
                        with closing(sqlite3.connect('')) as second:
                            def progress_other(**fields):
                                report(**{**fields,"requests":fields.get("requests",0)+document["batch_count"],
                                          "received":fields.get("received",0)+document["received"],"total":None})
                            progress_other(stage="fetch",requests=1)
                            try:
                                data=fetch(second_url)
                            except search_batches.ResponseTooLarge:
                                data=None
                            extra=collect(second,other,data,second_url,fetch,_unpack,progress_other)
                            document["source_counts"]=dict(shadowcam=document["received"],lroc_nac=extra["received"])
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
                            search_index.build(staging,document,both(),report)
                    else:
                        report(received=document['received'], total=document['total_reported'])
                        search_index.build(staging,document,search_batches.raw_scenes(staging),report)
                else:
                    report(stage='review',received=received,total=total)
                    items,spatial=_review_scenes(products,region)
                    document.update(spatial_review=spatial,response_sha256=initial[1],total_reported=total,
                                    received=received,deduplicated=received-len(items),truncated=False,items=items)
                report(stage='save')
                with self.connection() as db:
                    selected = []
                    if previous:
                        document['completed_from'] = previous[0]
                        chosen = {scene_key(key) for key in previous[1]}
                        if split:
                            selected = [v[0] for v in staging.execute(
                                'SELECT canonical FROM search_scenes WHERE scene IN (SELECT value FROM json_each(?))',
                                (json.dumps(list(chosen)),))]
                        else:
                            selected = [v['id'] for v in scene_rows(items) if scene_key(v['id']) in chosen]
                    db.execute('INSERT INTO searches VALUES (?,?,?,?,?,?)',(document['id'],task_id,task['revision'],document['created_at'],json.dumps(document,allow_nan=False),json.dumps(sorted(selected))))
                    if split:
                        search_index.publish(db, staging, document['id'])
            return self.page(task_id,document['id'])
        finally:
            self.active = None
            self.lock.release()

    def _record(self,task_id,search_id):
        self.store.get_task(task_id)
        with self.connection() as db:record=db.execute('SELECT * FROM searches WHERE task_id=? AND id=?',(task_id,search_id)).fetchone()
        if record is None:raise KeyError(search_id)
        return record,json.loads(record['document']),set(json.loads(record['selection']))

    def require(self,task_id,search_id):
        """清单和本地匹配只需要确认归属，避免反复解析整批足迹。"""
        self.store.get_task(task_id)
        with self.connection() as db:
            row=db.execute('SELECT 1 FROM searches WHERE task_id=? AND id=?',(task_id,search_id)).fetchone()
        if row is None:raise KeyError(search_id)

    def history(self,task_id):
        self.store.get_task(task_id)
        with self.connection() as db:
            rows=db.execute('SELECT id,created_at,revision FROM searches WHERE task_id=? ORDER BY created_at DESC, rowid DESC',(task_id,)).fetchall()
        return [dict(row) for row in rows]

    def select_matching(self, task_id, search_id, payload):
        operation, filters = image_filters.request(payload, {
            "q", "relation", "min_coverage", "min_effective", "effective_status", "conditions"})
        # 只在写入时冻结同一检索的勾选与有效区记录。全选不逐页传输足迹或原始元数据。
        with self.connection() as db:
            if operation != "count":
                db.execute("BEGIN IMMEDIATE")
            previous, matches = self.page(task_id, search_id, **filters, _ids_only=True)
            selected = previous
            if operation != "count" and matches:
                selected = (previous | matches if operation == "add" else
                            previous - matches if operation == "remove" else matches)
                db.execute("UPDATE searches SET selection=? WHERE task_id=? AND id=?",
                           (json.dumps(sorted(selected)), task_id, search_id))
        return dict(matched=len(matches), selected_count=len(selected),
                    matched_selected=len(previous & matches))

    def page(self,task_id,search_id,offset=0,q='',relation='all',min_coverage=None,order='source',
             product_type='',min_effective=None,effective_status="all",conditions=None,*,_ids_only=False):
        if type(offset) is not int or offset<0 or not isinstance(q,str) or len(q)>200:raise ValidationError('结果分页或筛选参数无效')
        if not isinstance(relation,str) or relation not in search_spatial.FILTERS:raise ValidationError('不支持的足迹关系筛选')
        if min_coverage is not None and (type(min_coverage) not in (int,float) or not 0<=min_coverage<=100):
            raise ValidationError('最低研究区覆盖率应在 0 至 100 之间')
        if product_type not in ('', 'EDR', 'CDR'):
            raise ValidationError('产品类型须为 EDR、CDR 或全部')
        if not isinstance(effective_status,str):raise ValidationError('有效区分析状态无效')
        ec.validate_filter(min_effective,effective_status)
        conditions = image_filters.validate(conditions)
        _, document, selected = self._record(task_id, search_id)
        task = self.store.get_task(task_id)
        region_key=ec.cg.key(ec.study(document,task))
        estimates=ec.read(self,task_id,region_key)
        document.update(effective_key=region_key, effective_current=region_key==ec.cg.key(task.get("region")))
        if document.get('storage') == 'scenes':
            document['current_revision'] = self.store.get_task(task_id)['revision']
            with self.connection() as db:
                return search_index.page(db, document, selected, offset, q, relation, min_coverage, order, product_type,
                                         estimates,min_effective,effective_status,conditions,ids_only=_ids_only)
        products = document.pop('items')
        items = list(scene_rows(products))
        selected_scenes = {scene_key(key) for key in selected}
        selected = {v['id'] for v in items if scene_key(v['id']) in selected_scenes}
        # 历史快照曾逐产品统计，浏览时按景汇总，不改写磁盘上的原始记录。
        if len(items) != len(products) and document.get('spatial_review', {}).get('counts'):
            counts = dict.fromkeys(document['spatial_review']['counts'], 0)
            for item in items:
                status = item.get('region_relation', {}).get('status', 'not_checked')
                counts[status] = counts.get(status, 0) + 1
            document['spatial_review']['counts'] = counts
        matches = []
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
            if min_coverage is not None:
                coverage = _coverage(item)
                if coverage is None or coverage < min_coverage:
                    continue
            meta=estimates.get(ec.scene_id(item['id']),{})
            if not ec.matches(meta,min_effective,effective_status):
                continue
            if meta:
                item["effective"]=meta
            matches.append(item)
        if _ids_only:
            return selected, {item["id"] for item in matches}
        matches = _ordered_results(matches, order, selected)
        page=matches[offset:offset+50]
        document.update(total_loaded=len(items),matched=len(matches),offset=offset,has_more=offset+50<len(matches),
                        merged_products=len(products)-len(items),
                        selected_count=len(selected),current_revision=self.store.get_task(task_id)['revision'],
                        items=[{**{k:v for k,v in item.items() if k!='raw_metadata'},'selected':item['id'] in selected} for item in page],
                        footprints=[{'selected':True,'metadata':{'footprint':v['footprint']}} for v in items if v['id'] in selected and v['footprint']][:200])
        return document

    def review_region(self,task_id,search_id):
        record,document,_=self._record(task_id,search_id)
        indexed = document.get('storage') == 'scenes'
        with closing(sqlite3.connect('')) as staging:
            if indexed:
                with self.connection() as db:
                    search_index.build(staging, document, search_index.groups(db, search_id,document['criteria']['source']=='combined'), lambda **kw: None)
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

    def selection(self,task_id,search_id,offset=0):
        from .stereo_pairs import selection_item
        if type(offset) is not int or offset < 0:
            raise ValidationError('勾选列表分页参数无效')
        _, document, selected = self._record(task_id, search_id)
        limit = 50
        if document.get('storage') == 'scenes':
            with self.connection() as db:
                ids, rows = search_index.selection_page(db, search_id, selected, offset, limit)
        else:
            chosen = list(self._selected(document, selected))
            ids = [row['id'] for row in chosen]
            rows = chosen[offset:offset+limit]
        return dict(selected_ids=ids, items=[selection_item(row) for row in rows],
                    offset=offset, has_more=offset+limit<len(ids))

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
                selected = set(json.loads(row['selection']))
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

    def export(self,task_id,search_id):
        _,document,selected=self._record(task_id,search_id)
        output=io.StringIO();writer=csv.writer(output)
        writer.writerow(['product_id','mission','instrument','product_type','observed_at','stop_time','resolution_m','incidence_deg','emission_deg','source_url','quality_status','footprint_status','search_id','searched_at','task_revision','query_url','region_relation','relation_method','region_geometry_sha256','estimated_study_coverage_percent','estimated_overlap_m2','study_area_m2','relation_detail','scene_id','source_product_ids','effective_percent','effective_status','effective_source','sample_m','signal_percent','texture_percent'])
        estimates=ec.read(self,task_id,ec.cg.key(ec.study(document,self.store.get_task(task_id))))
        def cell(value):
            value='' if value is None else str(value)
            return "'"+value if value.lstrip().startswith(('=','+','-','@')) else value
        for v in self._selected(document,selected):
            meta=estimates.get(ec.scene_id(v['id']),{})
            relation=v.get('region_relation',{})
            writer.writerow([cell(v.get(k)) for k in ('product_id','mission','instrument','product_type','observed_at','stop_time','resolution_m','incidence_deg','emission_deg','source_url','quality_status','footprint_status')]+[document['id'],document['created_at'],document['revision'],document['query_url'],relation.get('status','not_checked'),relation.get('method',''),relation.get('region_geometry_sha256',''),relation.get('coverage_percent'),relation.get('overlap_m2'),document.get('spatial_review',{}).get('study_area_m2'),cell(relation.get('detail')),
                cell(v.get('scene_id', v['product_id'])), cell('|'.join(v.get('product_ids', [v['product_id']]))),
                meta.get('coverage'),meta.get('status','pending'),cell(meta.get('source')),meta.get('sample_m'),
                meta.get('signal'),meta.get('texture')])
        return '\ufeff'+output.getvalue()
