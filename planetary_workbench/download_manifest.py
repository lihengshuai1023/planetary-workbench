"""从官方产品页发现具体文件，保存可离线导出的下载清单。下载执行与清单准备分离。"""
import csv
import hashlib
import http.client
import io
import json
import re
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from html.parser import HTMLParser
from pathlib import PurePosixPath

from .domain import ValidationError,ConflictError
from .auditstate import fingerprint
from .online_search import DATASETS, canonical_selection, image_size_estimates, safe_source_url, scene_key, scene_rows, needs_repair
from .store import now
from . import callisto_catalog, callisto_http, search_index, download_network

PAGE_LIMIT=4*1024**2
BATCH_SIZE = 5
SIZE_TTL = 24 * 3600
SIZE_LIMIT = 20
SIZE_WORKERS = 3
VARIANTS = {
    'raw': r'M(?:[0-9]{9}SE\.cub|[0-9]{9,10}[LR]E\.img)',
    'calibrated': r'M(?:[0-9]{9}SC\.cub|[0-9]{9,10}[LR]C\.img)',
    'map_projected': r'M[0-9]{9}S_map_raw\.tif',
    'browse': r'M(?:[0-9]{9}SC_browse\.png|[0-9]{9,10}[LR]C_pyr\.tif)',
}


class SourceBusy(ValidationError):
    """归档限流时结束批量读取，保留已经保存的选择。"""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def __init__(self,canonical_url=None,asset_url=None):self.canonical_url=canonical_url;self.asset_url=asset_url;self.followed=False
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        page=self.canonical_url and newurl==self.canonical_url and req.get_method()=='GET'
        asset=(req is not None and req.get_method() in ('HEAD','GET') and req.full_url==self.asset_url
               and archive_redirect(self.asset_url,newurl))
        if (page or asset) and not self.followed:
            self.followed=True
            redirected=super().redirect_request(req,fp,code,msg,headers,newurl)
            # urllib's default redirect request may otherwise turn HEAD into GET.
            redirected.method=req.get_method()
            return redirected
        raise ValidationError('官方来源重定向不属于当前观测的明确规范页，未跟随')


def lroc_archive_url(original):
    if not isinstance(original,str):return None
    match=re.fullmatch(r'https://pds\.lroc\.im-ldi\.com/data/(LRO-L-LROC-(?:2-EDR|3-CDR))-V1\.0/(.+)',original)
    if not match:return None
    return 'https://pds.mcp.nasa.gov/data/store/img/lunar_reconnaissance_orbiter/pds4/lroc/'+match[1].lower()+'/'+match[2]


def archive_redirect(original,newurl):
    if original == callisto_catalog.USGS:
        return newurl == callisto_catalog.USGS_OBJECT
    expected=lroc_archive_url(original)
    return expected is not None and newurl==expected


def request(url,method='GET',timeout=15,canonical_url=None,asset_url=None,headers=None):
    headers={'User-Agent':'LunarWorkbench file-planning',**(headers or {})}
    if method=='GET' and asset_url==url:
        response=callisto_http.open_if_available(url,headers,timeout)
        if response is not None:
            return response
    opener=urllib.request.build_opener(NoRedirect(canonical_url,asset_url), *download_network.handlers())
    return opener.open(urllib.request.Request(url,method=method,headers=headers),timeout=timeout)


def safe_asset(url,product):
    """仅允许当前观测的固定官方归档文件；不接受路径逃逸或动态端点。"""
    if not isinstance(url,str) or len(url)>4096 or not re.fullmatch(r'https://[A-Za-z0-9./_-]+',url):return False
    parsed=urllib.parse.urlsplit(url);parts=PurePosixPath(parsed.path).parts
    if not parts or parsed.path!=str(PurePosixPath(parsed.path)) or '//' in parsed.path or '..' in parts or any(len(p)>255 for p in parts) or parsed.query or parsed.fragment:return False
    name=parts[-1];pid=product['product_id']
    if product['instrument']=='ShadowCam':
        match=re.fullmatch(r'(M[0-9]{9}S)[CE]?',pid)
        if not match:return False
        obs=match[1]
        return parsed.netloc=='pds.shadowcam.im-ldi.com' and bool(re.fullmatch(r'/observation/[0-9]{4}/[0-9]{3}/'+obs+'/'+obs+r'[A-Za-z0-9_.-]*\.(?:cub|tif|xml|png|jpg|csv)',parsed.path,re.I))
    if product['instrument']=='LROC NAC':
        match=re.fullmatch(r'(M[0-9]{9,10}[LR])[EC]',pid)
        return bool(match and parsed.netloc=='pds.lroc.im-ldi.com' and parsed.path.startswith('/data/') and
                    re.fullmatch(match[1]+r'[EC](?:_[A-Za-z0-9_-]+)?\.(?:img|tif|lbl|xml|jpg|png)',name,re.I))
    return False


class Links(HTMLParser):
    def __init__(self):super().__init__(convert_charrefs=True);self.links=[];self.anchor=None
    def handle_starttag(self,tag,attrs):
        if tag=='a':self.anchor={'href':dict(attrs).get('href',''),'caption':''}
    def handle_data(self,data):
        if self.anchor is not None:self.anchor['caption']+=data
    def handle_endtag(self,tag):
        if tag=='a' and self.anchor is not None:self.links.append(self.anchor);self.anchor=None


def parse_files(html,page_url,product):
    parser=Links();parser.feed(html);files=[];seen=set()
    for link in parser.links:
        url=urllib.parse.urljoin(page_url,link['href'])
        if not safe_asset(url,product) or url in seen:continue
        seen.add(url);path=PurePosixPath(urllib.parse.urlsplit(url).path);name=path.name;stem=path.stem.lower()
        suffix=path.suffix.lower();display_only=suffix in ('.png','.jpg','.jpeg') or any(v in stem for v in ('browse','stretched','_pyr'))
        role=('label' if suffix in ('.xml','.lbl') else 'browse' if display_only else
              'ancillary' if any(v in stem for v in ('smear','hist')) else
              'map_projected' if '_map_' in stem else
              'calibrated' if re.search(r'SC(?:_|$)',path.stem,re.I) or re.search(r'[LR]C(?:_|$)',path.stem,re.I) else 'raw')
        files.append({'id':hashlib.sha256(url.encode()).hexdigest(),'url':url,'filename':name,
                      'relative_path':('shadowcam' if product['instrument']=='ShadowCam' else 'lroc')+str(path),
                      'role':role,'display_only':display_only,'caption':' '.join(link['caption'].split())[:500],
                      'local_status':'not_checked','remote_status':'listed_on_source_page','bytes':None,
                      'quality_status':'not_evaluated','label_id':None})
        if len(files)>200:raise ValidationError('单个产品页文件超过 200 个，未采用')
    by_url={f['url'].lower():f for f in files}
    for file in files:
        if file['role']=='label':continue
        base=file['url'].rsplit('.',1)[0]
        label=next((by_url[(base+ext).lower()] for ext in ('.xml','.lbl') if (base+ext).lower() in by_url),None)
        if label:file['label_id']=label['id']
    return files


def connection_cause(exc):
    # SSLError.reason 是错误名字符串，仅解开 urllib 的异常包装。
    return exc.reason if isinstance(exc,urllib.error.URLError) and not isinstance(
        exc,urllib.error.HTTPError) else exc


def transient_error(exc):
    return isinstance(connection_cause(exc),(
        TimeoutError,ConnectionResetError,http.client.IncompleteRead,ssl.SSLEOFError))


def read_product_page(url,canonical):
    # 只重试未取得完整页面的临时连接故障。不重试 HTTP 错误或来源校验失败。
    for attempt in range(2):
        try:
            with request(url,canonical_url=canonical) as response:
                resolved=response.geturl()
                if resolved not in (url,canonical):
                    raise ValidationError('产品页解析到了不匹配的来源')
                raw=response.read(PAGE_LIMIT+1)
                if len(raw)>PAGE_LIMIT:
                    raise ValidationError('官方产品页超过 4 MiB')
                return resolved,raw
        except urllib.error.HTTPError as exc:
            exc.close()
            if exc.code in (429,503):
                raise SourceBusy(f'官方来源暂时繁忙（HTTP {exc.code}），请稍后再试') from exc
            raise ValidationError(f'产品页读取失败（HTTP {exc.code}）') from exc
        except (OSError,http.client.HTTPException) as exc:
            if transient_error(exc):
                if attempt==0:
                    continue
                raise SourceBusy('产品页连接超时或传输中断，重试一次仍未完成，请稍后再试') from exc
            raise ValidationError('读取官方产品页失败：'+str(exc)) from exc


def discover(product):
    url=product.get('source_url')
    if not safe_source_url(url):raise ValidationError('该结果没有受支持的官方产品页，不能猜测文件地址')
    canonical=None
    match=re.fullmatch(r'(M[0-9]{9}S)[CE]?',product['product_id'])
    if product['instrument']=='ShadowCam' and match:canonical='https://data.im-ldi.com/mds/shadowcam_published/'+match[1]
    resolved,raw=read_product_page(url,canonical)
    files=parse_files(raw.decode('utf-8',errors='replace'),url,product)
    if not files:raise ValidationError('产品页未发现已适配的当前观测文件，未生成推测地址')
    return {'source_url':url,'resolved_source_url':resolved,'page_sha256':hashlib.sha256(raw).hexdigest(),'files':files,'discovered_at':now()}


def archive_head(url):
    for attempt in range(2):
        try:
            return request(url,method='HEAD',timeout=8,asset_url=url)
        except (OSError,http.client.HTTPException) as exc:
            if attempt or not transient_error(exc):
                raise


def check_file(file):
    result={'checked_at':now(),'remote_status':'check_failed','bytes':None}
    try:
        with archive_head(file['url']) as response:
            length=response.headers.get('Content-Length','');encoding=response.headers.get('Content-Encoding','identity')
            kind=response.headers.get('Content-Type','').lower()
            if 'text/html' in kind:raise ValidationError('归档返回 HTML，未认定为文件')
            size=int(length) if length.isdecimal() and len(length)<=20 and encoding=='identity' else None
            result.update(remote_status='reachable_not_verified',bytes=size if size and 0<size<2**63 else None,
                          etag=response.headers.get('ETag'),last_modified=response.headers.get('Last-Modified'),
                          resolved_url=response.geturl() if hasattr(response,'geturl') else file['url'])
    except (OSError,http.client.HTTPException,ValidationError) as exc:
        if isinstance(exc,urllib.error.HTTPError):
            exc.close()
            if exc.code in (429,503):result['source_busy']=True
        result['error']=str(exc)[:1000]
    return result


def _main_image(file):
    role = file['role']
    return role in ('raw', 'calibrated') and bool(re.fullmatch(VARIANTS[role], file['filename'], re.I))


def _known(check):
    return (check.get("remote_status") == "reachable_not_verified"
            and type(check.get("bytes")) is int and 0 < check["bytes"] < 2**63)


def _fresh(stamp):
    try:
        return 0 <= time.time() - datetime.fromisoformat(stamp).timestamp() < SIZE_TTL
    except (TypeError, ValueError, OSError, OverflowError):
        return False


def _size_key(item):
    # 两类产品都可能有同景的 E/C 记录，但左右相机必须分开。
    return re.sub(r'(?<=\dS)[CE]$', '', scene_key(item))


class DownloadPlanning:
    def __init__(self,searches):
        self.searches=searches
        self.batch_lock=threading.Lock()
        # 多个检索窗口共享上限。同一景的并发请求排队复用首次检查，网络期间不持有数据库事务。
        self.size_stopping = threading.Event()
        self.size_pool = ThreadPoolExecutor(max_workers=SIZE_WORKERS, thread_name_prefix="archive-head")
        self.size_locks = [threading.Lock() for _ in range(32)]
        with searches.connection() as db:
            db.execute('CREATE TABLE IF NOT EXISTS file_catalogs (id TEXT PRIMARY KEY,task_id TEXT NOT NULL,search_id TEXT NOT NULL,document TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS download_carts (task_id TEXT NOT NULL,search_id TEXT NOT NULL,revision INTEGER NOT NULL,document TEXT NOT NULL,PRIMARY KEY(task_id,search_id))')
            db.execute('CREATE TABLE IF NOT EXISTS download_manifests (id TEXT PRIMARY KEY,task_id TEXT NOT NULL,search_id TEXT NOT NULL,created_at TEXT NOT NULL,document TEXT NOT NULL)')
            db.execute('''CREATE TABLE IF NOT EXISTS download_series (
                task_id TEXT, search_id TEXT, spec TEXT, position INTEGER, cart TEXT, receipts TEXT,
                PRIMARY KEY(task_id,search_id,spec))''')
            db.execute('''CREATE TABLE IF NOT EXISTS download_series_parts (
                task_id TEXT, search_id TEXT, spec TEXT, number INTEGER, parts INTEGER,
                manifest_id TEXT UNIQUE, receipt TEXT NOT NULL,
                PRIMARY KEY(task_id,search_id,spec,number))''')
            # Older development snapshots kept an ever-growing JSON list in the
            # checkpoint. Split it once, keeping the original manifest immutable.
            db.execute("""INSERT OR IGNORE INTO download_series_parts
                SELECT s.task_id,s.search_id,s.spec,json_extract(p.value,'$.number'),
                       json_extract(p.value,'$.count'),json_extract(p.value,'$.id'),p.value
                FROM download_series s, json_each(s.receipts) p WHERE s.receipts!='[]'""")
            db.execute("UPDATE download_series SET receipts='[]' WHERE receipts!='[]'")
            db.execute("""CREATE TABLE IF NOT EXISTS archive_sizes (
                task_id TEXT NOT NULL, search_id TEXT NOT NULL, scene TEXT NOT NULL, file_id TEXT NOT NULL,
                filename TEXT NOT NULL, role TEXT NOT NULL, observed REAL NOT NULL, result TEXT NOT NULL,
                PRIMARY KEY(task_id,search_id,file_id))""")
            db.execute('CREATE INDEX IF NOT EXISTS archive_sizes_scene ON archive_sizes(task_id,search_id,scene)')
            db.execute('CREATE INDEX IF NOT EXISTS archive_sizes_time ON archive_sizes(observed)')
            db.execute("""CREATE INDEX IF NOT EXISTS catalog_product
                          ON file_catalogs(task_id,search_id,json_extract(document,'$.product_id'))""")

    def close(self):
        """退出前停止后续批次，让正在运行的文件头查询先释放数据库。"""
        self.size_stopping.set()
        # 已进入临界区的查询可能正等待网络返回，在它们结束前不能关闭线程池。
        for lock in self.size_locks:
            with lock:
                pass
        self.size_pool.shutdown(wait=True)

    @staticmethod
    def _discover(product):
        document=discover(product)
        # 快速选文件、批量加入时可能尚无 HEAD 数据。估算值单独传递，绝不填入核验用的 bytes。
        sizes = product.get("size_estimates")
        if sizes is None:
            sizes = image_size_estimates([product, *product.get("related_products", [])])
        for file in document["files"]:
            if _main_image(file) and file["role"] in sizes:
                file["estimated_bytes"] = sizes[file["role"]]
        document.update(id=str(uuid.uuid4()),product_id=product['id'],search_product_id=product['product_id'],instrument=product['instrument'])
        return document

    def catalog(self,task_id,search_id,product_id):
        product = self.searches.detail(task_id,search_id,product_id)
        document = self._discover(product)
        if product.get('related_products'):
            document['related_ids'] = [v['id'] for v in product['related_products']]
        with self.searches.connection() as db:
            db.execute('INSERT INTO file_catalogs VALUES (?,?,?,?)',(document['id'],task_id,search_id,json.dumps(document)))
            # 仅充实这次响应，来源快照始终保存网页原始状态。
            self._show_sizes(db, task_id, search_id, document['files'])
        return document

    @staticmethod
    def _save_sizes(db, task_id, search_id, rows):
        def record(file, check):
            # 仅在大小缓存里保留来源页选定的配套文件摘要。显式 None 表示当时未列标签。
            if _main_image(file) and "label_id" in file:
                check = dict(check, _companion_id=file["label_id"])
            return json.dumps(check)

        stamp = time.time()
        db.execute('DELETE FROM archive_sizes WHERE observed<?', (stamp - SIZE_TTL,))
        db.executemany("""INSERT OR REPLACE INTO archive_sizes
            (task_id,search_id,scene,file_id,filename,role,observed,result) VALUES (?,?,?,?,?,?,?,?)""",
            ((task_id, search_id, _size_key(item), file["id"], file["filename"], file["role"],
              stamp, record(file, check)) for item, file, check in rows))

    @classmethod
    def _checks(cls, db, task_id, search_id, ids, cart=None):
        """按完整归档 URL 的摘要查找，禁止仅按文件名沿用其他位置的大小。"""
        if not ids:
            return {}
        if cart is None:
            _, cart = cls._cart(db, task_id, search_id)
        # 兼容升级前由用户主动核对过的清单，保留 ETag、时间及最终地址等依据。
        checks = {fid: check for fid, check in cart["checks"].items()
                  if fid in ids and _known(check) and _fresh(check.get("checked_at"))}
        placeholders = ",".join("?" for _ in ids)
        for fid, raw in db.execute(f"""SELECT file_id, result FROM archive_sizes
            WHERE task_id=? AND search_id=? AND file_id IN ({placeholders}) AND observed>=?""",
            (task_id, search_id, *ids, time.time()-SIZE_TTL)):
            check = json.loads(raw)
            # 核验结果可合入其他版本的清单。不得覆盖其原有来源和标签关系。
            check.pop("_companion_id", None)
            checks[fid] = check
        return checks

    def _show_sizes(self, db, task_id, search_id, files):
        checks = self._checks(db, task_id, search_id, {f["id"] for f in files})
        for file in files:
            check = checks.get(file["id"], {})
            if _known(check):
                file.update(check)

    def cached_sizes(self, task_id, search_id, ids, *, include_labels=False):
        """检索分页的本地只读查询。不访问产品页或归档服务器。"""
        self.searches.require(task_id, search_id)
        ids = list(ids)
        if not ids:
            return {}
        scenes = {_size_key(key) for key in ids}
        result = {}

        def add(scene, fid, name, role, check):
            entry = dict(id=fid, filename=name, role=role, bytes=check["bytes"] if _known(check) else None)
            if include_labels:
                if role != "label" and "_companion_id" in check:
                    entry["label_id"] = check["_companion_id"]
                # 升级前的缓存没有配套摘要，保留最终地址供同路径复核。
                if check.get("resolved_url"):
                    entry["resolved_url"] = check["resolved_url"]
            result.setdefault(scene, []).append(entry)

        with self.searches.connection() as db:
            # 每页通常 50 景。分段避免旧版 SQLite 的变量上限。
            keys = sorted(scenes)
            seen = set()
            for offset in range(0, len(keys), 500):
                part = keys[offset:offset+500]
                placeholders = ",".join("?" for _ in part)
                rows = db.execute(f"""SELECT scene,file_id,filename,role,result FROM archive_sizes
                    WHERE task_id=? AND search_id=? AND scene IN ({placeholders})
                    AND (role IN ('raw','calibrated') OR (role='label' AND ?)) AND observed>=?""",
                    (task_id, search_id, *part, include_labels, time.time()-SIZE_TTL))
                for scene, fid, name, role, raw in rows:
                    seen.add(fid)
                    check = json.loads(raw)
                    # 主影像 HEAD 失败时，选片仍能把已查标签和 SER 的主影像估算对应起来。
                    binding = include_labels and role != "label" and "_companion_id" in check
                    if (_known(check) or binding) and (role=="label" or re.fullmatch(VARIANTS[role], name, re.I)):
                        add(scene, fid, name, role, check)
            _, cart = self._cart(db, task_id, search_id)
            active = {_size_key(item): item for item in cart["groups"]} if include_labels else {}
            for item, group in cart["groups"].items():
                scene = _size_key(item)
                if scene not in scenes or (include_labels and active[scene] != item):
                    continue
                legacy = {fid for fid in group["file_ids"] if fid not in seen and fid in cart["checks"]
                          and _known(cart["checks"][fid]) and _fresh(cart["checks"][fid].get("checked_at"))}
                if not legacy and not (include_labels and scene in result):
                    continue
                doc = self._catalog(db, task_id, search_id, group["catalog_id"])
                for f in doc["files"]:
                    if f["id"] in legacy and (_main_image(f) or include_labels and f["role"]=="label"):
                        seen.add(f["id"])
                        add(scene, f["id"], f["filename"], f["role"], cart["checks"][f["id"]])
                if not include_labels:
                    continue
                # 选片保存时会复用普通待选绑定的来源页。旧地址的同名文件不适用于该快照。
                cached = {v["id"]: v for v in result.get(scene, ())}
                result[scene] = selected = []
                for f in doc["files"]:
                    fid = f["id"]
                    if not (_main_image(f) or f["role"]=="label" and fid in cached):
                        continue
                    entry = cached.get(fid) or dict(id=fid, filename=f["filename"], role=f["role"], bytes=None)
                    if f["role"]!="label" and "label_id" in f:
                        entry["label_id"] = f["label_id"]
                    selected.append(entry)
        for files in result.values():
            files.sort(key=lambda f: (f["role"] != "raw", f["filename"]))
        return {key: result[_size_key(key)] for key in ids if _size_key(key) in result}

    def sizes(self, task_id, search_id, payload):
        """按已保存的产品或来源列表核对体积。只写独立缓存，不更新选择版本。"""
        if (not isinstance(payload, dict) or set(payload) not in ({"product_id"}, {"catalog_id"})
                or any(not isinstance(value, str) or not 0 < len(value.strip()) <= 512 for value in payload.values())):
            raise ValidationError("仅接受一个检索结果编号或来源文件列表编号")
        self.searches.require(task_id, search_id)
        item = payload.get("product_id")
        if not item:
            with self.searches.connection() as db:
                doc = self._catalog(db, task_id, search_id, payload["catalog_id"])
            item = doc["product_id"]
        lock = self.size_locks[hash((task_id, search_id, _size_key(item))) % len(self.size_locks)]
        with lock:
            if self.size_stopping.is_set():
                raise ValidationError("工作台正在关闭，已停止大小查询")
            if "product_id" in payload:
                with self.searches.connection() as db:
                    row = db.execute("""SELECT document FROM file_catalogs WHERE task_id=? AND search_id=?
                        AND json_extract(document,'$.product_id')=? ORDER BY rowid DESC LIMIT 1""",
                        (task_id, search_id, item)).fetchone()
                doc = json.loads(row[0]) if row else None
                if not doc or not _fresh(doc.get("discovered_at")):
                    doc = self.size_pool.submit(self.catalog, task_id, search_id, item).result()
                files = [f for f in doc["files"] if _main_image(f)]
            else:
                files = doc["files"]
            product = {"instrument": doc["instrument"], "product_id": doc["search_product_id"]}
            if any(not safe_asset(f["url"], product)
                   or hashlib.sha256(f["url"].encode()).hexdigest() != f["id"] for f in files):
                raise ValidationError("归档文件不属于当前观测的官方来源")
            with self.searches.connection() as db:
                previous = self._checks(db, task_id, search_id, {f["id"] for f in files})
            pending = [f for f in files if not _known(previous.get(f["id"], {}))]
            # 主影像和配套标签优先。失败项排在未查项后，避免大列表一直重查前 20 项。
            labels = {f["label_id"] for f in files if _main_image(f) and f.get("label_id")}
            pending.sort(key=lambda f: (f["id"] in previous, not _main_image(f), f["id"] not in labels,
                                        f["role"] not in ("raw","calibrated","map_projected")))
            fresh = {}
            busy = False
            start = time.monotonic()
            for offset in range(0, min(len(pending), SIZE_LIMIT), SIZE_WORKERS):
                if self.size_stopping.is_set() or time.monotonic() - start >= 30:
                    break
                group = pending[offset:min(offset+SIZE_WORKERS, SIZE_LIMIT)]
                tasks = [(f, self.size_pool.submit(check_file, f)) for f in group]
                for file, future in tasks:
                    check = future.result()
                    fresh[file["id"]] = check
                    busy |= bool(check.get("source_busy"))
                # 先返回的主影像大小可立即被保存选择操作利用，无需等待全部浏览图。
                with self.searches.connection() as db:
                    self._save_sizes(db, task_id, search_id, ((item, f, fresh[f["id"]]) for f in group))
                if busy:
                    break
            previous.update(fresh)
            for file in files:
                file.update(previous.get(file["id"], {}))
            return dict(product_id=item, catalog_id=doc["id"], files=files, source_busy=busy,
                        checked_this_time=len(fresh), remaining=sum(f["id"] not in previous for f in files),
                        known_bytes=sum(f.get("bytes") or 0 for f in files),
                        unknown_size_count=sum(f.get("bytes") is None for f in files))

    def _catalog(self,db,task_id,search_id,catalog_id):
        row=db.execute('SELECT document FROM file_catalogs WHERE id=? AND task_id=? AND search_id=?',(catalog_id,task_id,search_id)).fetchone()
        if row is None:raise KeyError(catalog_id)
        return json.loads(row[0])

    @staticmethod
    def _cart(db,task_id,search_id):
        row=db.execute('SELECT revision,document FROM download_carts WHERE task_id=? AND search_id=?',(task_id,search_id)).fetchone()
        return (row['revision'],json.loads(row['document'])) if row else (0,{'groups':{},'checks':{}})

    @staticmethod
    def _selection(db,task_id,search_id):
        row = db.execute('SELECT selection FROM searches WHERE task_id=? AND id=?',
                         (task_id, search_id)).fetchone()
        if row is None:
            raise KeyError(search_id)
        # 旧记录可能同时勾选了同景两个产品。保留原快照的冲突检测，只访问一次产品页。
        ids = {scene_key(key): key for key in sorted(json.loads(row[0]))}
        return {'selection_sha256':hashlib.sha256(row[0].encode()).hexdigest(),
                'ids':sorted(ids.values()), 'batch_size':BATCH_SIZE}

    def batch_preview(self, task_id, search_id):
        self.searches.store.get_task(task_id)
        with self.searches.connection() as db:
            db.execute('BEGIN')
            selection = self._selection(db, task_id, search_id)
            # 旧 NAC 勾选可能只存了同景的另一产品。预览对照检索页的景号，
            # 保留原始 ids 的顺序及 selection_sha256，避免改变写入校验或拆批断点。
            ids = selection["ids"]
            canonical = set(ids)
            if any(scene_key(key) != key for key in ids):
                row = db.execute("SELECT document FROM searches WHERE task_id=? AND id=?",
                                 (task_id, search_id)).fetchone()
                document = json.loads(row[0])
                if document.get("storage") == "scenes":
                    canonical = search_index.canonical_ids(db, search_id, ids)
                else:
                    canonical = canonical_selection(document, ids)
                if canonical != set(ids):
                    by_scene = {scene_key(key): key for key in canonical}
                    selection["selection_aliases"] = {
                        key: by_scene[scene_key(key)] for key in ids
                        if key not in canonical and scene_key(key) in by_scene}
            selection["selection_key"] = fingerprint(sorted(canonical))
            previous = db.execute("""SELECT spec,position FROM download_series
                WHERE task_id=? AND search_id=? AND json_extract(spec,'$[0]')=?
                ORDER BY rowid DESC""", (task_id,search_id,selection["selection_sha256"]))
            series=[]
            for record in previous:
                _,variant,labels,size,*isolate=json.loads(record["spec"])
                saved=dict(variant=variant,include_labels=labels,size=size,position=record["position"])
                if isolate:
                    saved["isolate"]=True
                series.append(saved)
            if series:
                selection["series"]=series
        selection['scene_ids'] = [scene_key(key).split(':', 1)[-1] for key in selection['ids']]
        selection['shadowcam_only'] = bool(ids) and all(key.startswith(DATASETS['shadowcam'][0]+':') for key in ids)
        return selection

    def batch(self, task_id, search_id, payload):
        """按标识排序的勾选快照分段读取。网络请求期间不持有写事务。"""
        if (not isinstance(payload,dict) or set(payload) != {
                'variant','include_labels','expected_revision','selection_sha256','offset','count'}
                or not isinstance(payload['variant'], str) or payload['variant'] not in VARIANTS
                or type(payload['include_labels']) is not bool
                or type(payload['expected_revision']) is not int
                or type(payload['offset']) is not int or payload['offset'] < 0
                or type(payload['count']) is not int or not 1 <= payload['count'] <= BATCH_SIZE
                or not isinstance(payload['selection_sha256'],str)):
            raise ValidationError('批量选择需要有效的勾选快照、文件类型和处理范围')
        if not self.batch_lock.acquire(blocking=False):
            raise ConflictError('正在读取另一批官方产品页，请稍后重试')
        try:
            return self._batch(task_id,search_id,payload)
        finally:
            self.batch_lock.release()

    def series(self,task_id,search_id,request):
        """独立清单按勾选快照接续。一次只读一小组产品页，不触碰普通待选。"""
        if (not isinstance(request,dict) or set(request)-{"isolate"}!={"selection_sha256","variant","include_labels","size","position"}
            or type(request.get("isolate",False)) is not bool
            or not isinstance(request["variant"],str) or request["variant"] not in VARIANTS
            or type(request["include_labels"]) is not bool or type(request["size"]) is not int
            or not 1<=request["size"]<=1000//(1+request["include_labels"])
            or type(request["position"]) is not int or request["position"] < -1):
            raise ValidationError("请核对拆批设置，每份清单最多 1,000 个文件。")
        settings=[request["selection_sha256"],request["variant"],request["include_labels"],request["size"]]
        if request.get("isolate"):
            settings.append(True)
        spec=json.dumps(settings)
        self.searches.require(task_id,search_id)
        if not self.batch_lock.acquire(blocking=False):
            raise ConflictError("正在准备其他文件清单，请稍后重试")
        try:
            with self.searches.connection() as db:
                db.execute("BEGIN")
                chosen=self._selection(db,task_id,search_id)
                if request["selection_sha256"]!=chosen["selection_sha256"]:
                    raise ConflictError("勾选已变化，请重新打开窗口核对后再拆批。")
                row=self._series_row(db,task_id,search_id,spec)
                total=len(chosen["ids"])
                pos=row["position"]
                if request["position"]==-1:
                    parts=db.execute("""SELECT receipt FROM download_series_parts
                                        WHERE task_id=? AND search_id=? AND spec=? ORDER BY number""",
                                     (task_id,search_id,spec))
                    return dict(position=pos,total=total,receipts=[json.loads(p[0]) for p in parts])
                if request["position"]!=pos or pos>=total:
                    raise ConflictError("分批进度已改变，请重新查看已保存的清单。")
                end=min(total,(pos//request["size"]+1)*request["size"])
            return self._batch(task_id,search_id,dict(request,offset=pos,count=min(BATCH_SIZE,end-pos)),
                               series=(spec,end,total))
        finally:
            self.batch_lock.release()

    @staticmethod
    def _series_row(db,task_id,search_id,spec):
        return db.execute("SELECT * FROM download_series WHERE task_id=? AND search_id=? AND spec=?",
                          (task_id,search_id,spec)).fetchone() or dict(position=0,cart='{"groups":{},"checks":{}}',receipts="[]")

    def _batch(self, task_id, search_id, payload,series=None):
        def snapshot(db):
            selection=self._selection(db, task_id, search_id)
            if series:
                state=self._series_row(db,task_id,search_id,series[0])
                if (state["position"]!=payload["offset"] or selection["selection_sha256"]!=payload["selection_sha256"]):
                    raise ConflictError("当前勾选或拆批进度已变化，请重新打开核对。")
                return selection["ids"],state["position"],json.loads(state["cart"])
            revision,cart=self._cart(db,task_id,search_id)
            if (revision != payload['expected_revision']
                    or selection['selection_sha256'] != payload['selection_sha256']):
                raise ConflictError('勾选或文件选择已被其他窗口修改，请刷新后核对')
            return selection['ids'], revision, cart

        self.searches.store.get_task(task_id)
        with self.searches.connection() as db:
            db.execute('BEGIN')
            ids,revision,cart=snapshot(db)
            first=payload['offset']
            if first+payload['count'] > len(ids):
                raise ValidationError('批量范围超过当前勾选数量')
            selected=ids[first:first+payload['count']]
            # 同一景在旧版清单里可能用另一产品编号登记，沿用原有来源快照。
            groups = {}
            catalogs=self._cart(db,task_id,search_id)[1] if series else cart
            for key, group in catalogs['groups'].items():
                groups.setdefault(scene_key(key), []).append(group)
            existing = {}
            for key in selected:
                for group in groups.get(scene_key(key), []):
                    catalog = self._catalog(db, task_id, search_id, group['catalog_id'])
                    existing.setdefault(key, catalog)
                    if any(f['id'] in group['file_ids'] and f['role'] == payload['variant']
                           and re.fullmatch(VARIANTS[payload['variant']], f['filename'], re.I)
                           for f in catalog['files']):
                        existing[key] = catalog
                        break
            products={}
            if len(existing)<len(selected):
                row=db.execute('SELECT document FROM searches WHERE task_id=? AND id=?',(task_id,search_id)).fetchone()
                pending = {scene_key(key): key for key in selected if key not in existing}
                document = json.loads(row[0])
                if document.get('storage') == 'scenes':
                    sources = (v for key in pending.values() for v in search_index.members(db, search_id, key))
                else:
                    sources = (p for p in document['items'] if scene_key(p['id']) in pending)
                products = {pending[scene_key(p['id'])]: p for p in scene_rows(sources)}
        started=time.monotonic()
        variant=payload['variant']
        outcomes=[]
        new_catalogs=[]
        stopped=None
        changed=False
        original = {fid for group in cart["groups"].values() for fid in group["file_ids"]}
        added_ids = set()
        for key in selected:
            if outcomes and time.monotonic()-started>=12:
                break
            try:
                # 对已手选的产品沿用同一来源快照，避免混入另一版本或删除其他选择。
                catalog=existing.get(key) or self._discover(products[key])
                match=[f for f in catalog['files'] if f['role']==variant
                       and re.fullmatch(VARIANTS[variant],f['filename'],re.I)]
                if len(match)!=1:
                    raise ValidationError('来源页没有唯一匹配此类型的主文件，请逐项核对')
                file=match[0]
                cart_key = catalog['product_id']
                existing_ids=set(cart['groups'].get(cart_key,{}).get('file_ids',[]))
                chosen=existing_ids | {file['id']}
                if payload['include_labels'] and file['label_id']:
                    chosen.add(file['label_id'])
                # 同一归档文件可能在多个来源页出现。保留各页出处，容量与新增均按文件去重。
                new_ids=chosen-original-added_ids
                delta=len(new_ids)
                if len(original)+len(added_ids)+delta>1000:
                    stopped='已达清单容量，请先保存清单，再清空当前选择，分批准备余下产品'
                    break
                if chosen!=existing_ids:
                    changed=True
                    added_ids.update(new_ids)
                    if key not in existing:
                        new_catalogs.append(catalog)
                    cart['groups'][cart_key]={'catalog_id':catalog['id'],'file_ids':sorted(chosen)}
                outcomes.append({'id':key,'filename':file['filename'],'added':delta,'file_id':file['id'],
                                 'label_listed':bool(file['label_id']), 'estimated_bytes':file.get('estimated_bytes')})
            except SourceBusy as exc:
                stopped=str(exc)
                break
            except ValidationError as exc:
                if series and not payload.get("isolate"):
                    stopped=f"第 {first+len(outcomes)+1} 景 {key} · {str(exc)[:300]}。已保留进度，可重试或改用手动范围。"
                    break
                outcomes.append({'id':key,'error':str(exc)[:300],'bytes':None})
        with self.searches.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            snapshot(db)
            wanted = added_ids | {row["file_id"] for row in outcomes if "file_id" in row}
            checks = self._checks(db, task_id, search_id, wanted, cart)
            for row in outcomes:
                if "file_id" in row:
                    fid = row.pop("file_id")
                    row["bytes"] = checks.get(fid, cart["checks"].get(fid, {})).get("bytes")
            if changed:
                # 仅补充这次新加入的文件，不改动旧选择的核对记录。
                cart["checks"].update({fid: checks[fid] for fid in added_ids if _known(checks.get(fid, {}))})
                for doc in new_catalogs:
                    db.execute('INSERT INTO file_catalogs VALUES (?,?,?,?)',
                               (doc['id'],task_id,search_id,json.dumps(doc)))
            if series:
                spec,end,total=series
                pos=first+len(outcomes)
                receipt=None
                issues=cart.setdefault("issues",[])
                issues.extend(dict(index=first+i+1,id=row["id"],error=row["error"])
                              for i,row in enumerate(outcomes) if "error" in row)
                if pos==end:
                    start=first//payload["size"]*payload["size"]
                    search=json.loads(db.execute("SELECT document FROM searches WHERE task_id=? AND id=?",
                                                 (task_id,search_id)).fetchone()[0])
                    files=self._files(db,task_id,search_id,cart)
                    if (len(cart["groups"])+len(issues)!=end-start or
                            bool(files)!=bool(cart["groups"]) or len(files)>1000):
                        raise ValidationError("本组影像和文件来源不一致，请核对产品类型。")
                    part=dict(first=start+1,last=end,total=total,number=start//payload["size"]+1,
                              count=(total+payload["size"]-1)//payload["size"],variant=variant,
                              include_labels=payload["include_labels"],selection_sha256=payload["selection_sha256"])
                    if issues:
                        part["skipped"]=len(issues)
                    mid=None
                    if files:
                        document=self._document(task_id,search_id,search,self._summary(0,cart,files),"")
                        document["series"]=part
                        mid=document["id"]
                        db.execute('INSERT INTO download_manifests VALUES (?,?,?,?,?)',
                                   (mid,task_id,search_id,document["created_at"],json.dumps(document)))
                    receipt=dict(id=mid,files=len(files),**part)
                    if issues:
                        receipt["issues"]=issues
                    db.execute("INSERT INTO download_series_parts VALUES (?,?,?,?,?,?,?)",
                               (task_id,search_id,spec,part["number"],part["count"],mid,json.dumps(receipt)))
                    cart=dict(groups={},checks={})
                if outcomes:
                    db.execute("INSERT OR REPLACE INTO download_series VALUES (?,?,?,?,?,?)",
                               (task_id,search_id,spec,pos,json.dumps(cart),"[]"))
                return dict(position=pos,receipt=receipt,stopped=stopped)
            if changed:
                revision+=1
                db.execute('INSERT OR REPLACE INTO download_carts VALUES (?,?,?,?)',
                           (task_id,search_id,revision,json.dumps(cart)))
        return {'revision':revision, 'results':outcomes, 'stopped':stopped}

    def clear_cart(self,task_id,search_id,payload):
        if not isinstance(payload,dict) or set(payload)!={'expected_revision'} or type(payload['expected_revision']) is not int:
            raise ValidationError('请提供当前文件选择版本')
        self.searches.require(task_id,search_id)
        with self.searches.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            revision,_=self._cart(db,task_id,search_id)
            if revision!=payload['expected_revision']:
                raise ConflictError('文件选择已变化，请刷新后核对')
            db.execute('UPDATE download_carts SET revision=?,document=? WHERE task_id=? AND search_id=?',
                       (revision+1,json.dumps({'groups':{},'checks':{}}),task_id,search_id))
        return self.cart(task_id,search_id)

    def remove_files(self, task_id, search_id, payload):
        """只移除当前勾选的文件。同一文件可能来自多份产品目录。"""
        if (not isinstance(payload, dict) or set(payload) != {'file_ids', 'expected_revision'}
                or type(payload['expected_revision']) is not int
                or not isinstance(payload['file_ids'], list) or not 1 <= len(payload['file_ids']) <= 1000
                or any(not isinstance(fid, str) for fid in payload['file_ids'])):
            raise ValidationError('请提供当前文件选择版本和要移除的文件编号')
        remove = set(payload['file_ids'])
        if len(remove) != len(payload['file_ids']):
            raise ValidationError('要移除的文件编号重复')
        self.searches.require(task_id, search_id)
        with self.searches.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            revision, cart = self._cart(db, task_id, search_id)
            if revision != payload['expected_revision']:
                raise ConflictError('文件选择已变化，请刷新后核对')
            groups = cart['groups']
            if not remove <= {fid for group in groups.values() for fid in group['file_ids']}:
                raise ValidationError('要移除的文件不在当前下载清单中')
            for key, group in list(groups.items()):
                group['file_ids'] = [fid for fid in group['file_ids'] if fid not in remove]
                if not group['file_ids']:
                    del groups[key]
            for fid in remove:
                cart['checks'].pop(fid, None)
            db.execute('UPDATE download_carts SET revision=?,document=? WHERE task_id=? AND search_id=?',
                       (revision + 1, json.dumps(cart), task_id, search_id))
        return self.cart(task_id, search_id)

    def _files(self,db,task_id,search_id,cart):
        files={}
        for group in cart['groups'].values():
            catalog=self._catalog(db,task_id,search_id,group['catalog_id'])
            for file in catalog['files']:
                if file['id'] not in group['file_ids']:continue
                origin={k:catalog[k] for k in ('id','product_id','source_url','page_sha256','discovered_at')}
                origin['resolved_source_url']=catalog.get('resolved_source_url',catalog['source_url'])
                if file['id'] in files:files[file['id']]['origins'].append(origin);continue
                files[file['id']]={**file,**cart['checks'].get(file['id'],{}),'origins':[origin]}
        return list(files.values())

    def cart(self,task_id,search_id):
        self.searches.require(task_id,search_id)
        with self.searches.connection() as db:
            revision,cart=self._cart(db,task_id,search_id);files=self._files(db,task_id,search_id,cart)
        return self._summary(revision,cart,files)

    @staticmethod
    def _summary(revision,cart,files):
        return {'revision':revision,'groups':cart['groups'],'files':files,'file_count':len(files),
                'known_bytes':sum(f['bytes'] or 0 for f in files),'unknown_size_count':sum(f['bytes'] is None for f in files),
                'local_status':'not_checked','notice':'未检查本地数据；没有本地清单或数据目录也可生成。远端可访问不等于内容已验证。'}

    def select(self,task_id,search_id,payload):
        if (not isinstance(payload,dict) or set(payload)!={'catalog_id','file_ids','include_labels','expected_revision'} or type(payload['expected_revision']) is not int or
            not isinstance(payload['catalog_id'],str) or not isinstance(payload['file_ids'],list) or len(payload['file_ids'])>200 or
            any(not isinstance(v,str) for v in payload['file_ids']) or type(payload['include_labels']) is not bool):raise ValidationError('文件选择参数无效')
        self.searches.require(task_id,search_id)
        with self.searches.connection() as db:
            db.execute('BEGIN IMMEDIATE');catalog=self._catalog(db,task_id,search_id,payload['catalog_id'])
            selected=set(payload['file_ids']);known={f['id']:f for f in catalog['files']}
            if not selected<=known.keys():raise ValidationError('文件不属于此官方文件列表')
            if payload['include_labels']:selected.update(known[v]['label_id'] for v in list(selected) if known[v]['label_id'])
            revision,cart=self._cart(db,task_id,search_id)
            if revision!=payload['expected_revision']:raise ConflictError('文件选择已被其他窗口更新，请刷新后核对')
            # 新版单景对话框会展示同景所有旧勾选。只有明确保存时才合并，历史清单保持原样。
            for key in catalog.get('related_ids', []):
                previous = cart['groups'].get(key)
                if previous and not set(previous['file_ids']) <= known.keys():
                    raise ValidationError('同景旧选择中有文件未在本次来源页列出，请先在下载清单中核对')
                cart['groups'].pop(key, None)
            if selected:cart['groups'][catalog['product_id']]={'catalog_id':catalog['id'],'file_ids':sorted(selected)}
            else:cart['groups'].pop(catalog['product_id'],None)
            active={fid for group in cart['groups'].values() for fid in group['file_ids']}
            if len(active)>1000:raise ValidationError('单次清单最多 1000 个文件，请分批准备')
            checks = self._checks(db, task_id, search_id, selected, cart)
            # 明确重选时沿用仍有效的核对结果。已过期、已移除的旧记录不能重新填回待选。
            cart["checks"]={fid:value for fid,value in cart["checks"].items() if fid in active and fid not in selected}
            cart["checks"].update({fid: value for fid, value in checks.items() if _known(value)})
            db.execute('INSERT OR REPLACE INTO download_carts VALUES (?,?,?,?)',(task_id,search_id,revision+1,json.dumps(cart)))
            # 与本次写入同一版本。另一个窗口可能在提交后立即换掉待选。
            return self._summary(revision+1,cart,self._files(db,task_id,search_id,cart))

    def check(self,task_id,search_id):
        before=self.cart(task_id,search_id);checks={};started=time.monotonic()
        pending=sorted(before['files'],key=lambda f:f.get('checked_at') or '')
        for file in pending[:20]:
            if time.monotonic()-started>=30:break
            checks[file['id']]=check_file(file)
            if checks[file['id']].get('source_busy'):break
        with self.searches.connection() as db:
            db.execute('BEGIN IMMEDIATE');revision,cart=self._cart(db,task_id,search_id)
            if revision!=before['revision']:raise ConflictError('检查期间文件选择已变化，未覆盖新清单，请重新检查')
            self._save_sizes(db, task_id, search_id, ((f["origins"][0]["product_id"], f, checks[f["id"]])
                                                     for f in before["files"] if f["id"] in checks))
            cart['checks'].update(checks)
            db.execute('INSERT OR REPLACE INTO download_carts VALUES (?,?,?,?)',(task_id,search_id,revision+1,json.dumps(cart)))
        result=self.cart(task_id,search_id);result['checked_this_time']=len(checks)
        return result

    def create(self,task_id,search_id,payload):
        from .archive_files import target_path
        if (not isinstance(payload,dict) or set(payload)-{'selection_sha256'}!={'target_directory','expected_revision'}
                or type(payload['expected_revision']) is not int):
            raise ValidationError('清单需要已展示的文件选择版本和可选目标目录')
        if 'selection_sha256' in payload and (not isinstance(payload['selection_sha256'],str)
                or not re.fullmatch('[0-9a-f]{64}',payload['selection_sha256'])):
            raise ValidationError('请核对保存清单所用的勾选快照')
        target=payload['target_directory']
        if target!='':
            target_path(target)  # 允许不指定目录，一旦指定就与实际下载使用同一规则。
        _,search,_=self.searches._record(task_id,search_id);cart=self.cart(task_id,search_id)
        if cart['revision']!=payload['expected_revision']:raise ConflictError('文件选择已变化，请刷新并核对后生成清单')
        if not cart['files']:raise ValidationError('请先选择至少一个具体产品文件')
        document=self._document(task_id,search_id,search,cart,target)
        # 耗时的清单组装在写锁外。批量另存还需确认最后一组之后没有换景。
        frozen=json.dumps(document)
        with self.searches.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT revision FROM download_carts WHERE task_id=? AND search_id=?',
                           (task_id,search_id)).fetchone()
            if row is None or row[0]!=cart['revision']:
                raise ConflictError('待选文件已变化，未保存清单，请刷新后核对')
            if 'selection_sha256' in payload and self._selection(db,task_id,search_id)['selection_sha256']!=payload['selection_sha256']:
                raise ConflictError('勾选已变化，未保存清单。已加入的待选文件保留，请重新核对。')
            db.execute('INSERT INTO download_manifests VALUES (?,?,?,?,?)',(document['id'],task_id,search_id,document['created_at'],frozen))
        return document

    @staticmethod
    def _document(task_id,search_id,search,cart,target):
        document={**cart,'id':str(uuid.uuid4()),'created_at':now(),'task_id':task_id,'search_id':search_id,
                  'scene_count':len({_size_key(key) for key in cart['groups']}),
                  'schema_version':1,'purpose':'lunar_download_manifest','target':'Moon',
                  'task_revision':search['revision'],'query_url':search['query_url'],'target_directory':target or None,
                  'search_response_sha256':search['response_sha256'],'criteria':search['criteria'],'region_snapshot':search.get('region_snapshot'),
                  'region_source':search.get('region_source','saved_task'),
                  'execution_status':'not_started','local_status':'not_checked'}
        if 'query_batches' in search:
            document['query_batches'] = search['query_batches']
        document['search_incomplete'] = bool(search.get('truncated') or needs_repair(search))
        for key in ('spatial_strategy','catalog_received','catalog_total','window_unknown','completed_from','added_count'):
            if key in search:
                document[key]=search[key]
        return document

    def history(self,task_id,search_id):
        self.searches.require(task_id,search_id)
        with self.searches.connection() as db:
            rows=db.execute('SELECT id,created_at FROM download_manifests WHERE task_id=? AND search_id=? ORDER BY created_at DESC, rowid DESC',(task_id,search_id)).fetchall()
            parts={v["manifest_id"]:dict(part=v["number"],parts=v["parts"]) for v in db.execute(
                "SELECT manifest_id,number,parts FROM download_series_parts WHERE task_id=? AND search_id=?",
                (task_id,search_id))}
            # 回执跟随不可变的历史版本。只投影关联字段，不修改旧清单或导出文档。
            plans={}
            if rows and db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='selection_history'").fetchone():
                for row in db.execute("""SELECT version, json_extract(document,'$.manifest_id') manifest_id,
                        json_array_length(document,'$.items') scenes, json_array_length(document,'$.groups') pairs,
                        json_extract(document,'$.options.mode') mode,
                        json_extract(document,'$.manifest_ids') manifest_ids
                        FROM selection_history WHERE task_id=? AND search_id=? AND json_valid(document) ORDER BY version""",
                        (task_id,search_id)):
                    info=dict(row)
                    raw=info.pop("manifest_ids")
                    ids=json.loads(raw) if raw else [info["manifest_id"]]
                    for number,mid in enumerate(ids,1):
                        if mid:
                            plans[mid]=dict(info,manifest_id=mid)
                            if len(ids)>1:
                                parts[mid]=dict(part=number,parts=len(ids))
        return [dict(id=r["id"],created_at=r["created_at"],**({"plan":plans[r["id"]]} if r["id"] in plans else {}),
                     **parts.get(r["id"],{})) for r in rows]

    def get(self,task_id,search_id,manifest_id):
        self.searches.require(task_id,search_id)
        with self.searches.connection() as db:row=db.execute('SELECT document FROM download_manifests WHERE task_id=? AND search_id=? AND id=?',(task_id,search_id,manifest_id)).fetchone()
        if row is None:raise KeyError(manifest_id)
        return json.loads(row[0])

    def budget(self,task_id,search_id,manifest_id,*,check=False):
        from .selection_budget import review
        return review(self,task_id,search_id,manifest_id,check=check)

    def export_csv(self,task_id,search_id,manifest_id):
        document=self.get(task_id,search_id,manifest_id);stream=io.StringIO();writer=csv.writer(stream)
        keys=['filename','role','display_only','url','resolved_url','relative_path','bytes','remote_status','checked_at','etag','last_modified','local_status','quality_status']
        writer.writerow(keys+['target_directory','manifest_id','search_id','task_revision','source_page','source_page_sha256'])
        for file in document['files']:
            values=[file.get(k) for k in keys]+[document['target_directory'],document['id'],search_id,document['task_revision'],file['origins'][0]['source_url'],file['origins'][0]['page_sha256']]
            writer.writerow(["'"+v if isinstance(v,str) and v.lstrip().startswith(('=','+','-','@')) else v for v in values])
        return '\ufeff'+stream.getvalue()
