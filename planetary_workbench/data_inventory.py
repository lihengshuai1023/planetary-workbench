"""跨任务本地索引。只读取登记记录、工作台清单与文件属性，不打开原始影像。"""

import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import threading
from collections import defaultdict
from contextlib import closing, contextmanager
from pathlib import Path

from .domain import ValidationError
from .labels import candidates, linked_xml
from .store import now


DEFAULTS = {"cache_limit_bytes": 0, "min_free_bytes": 10 * 1024**3, "idle_days": 30}
TRASH = ".planetary-workbench-trash"
SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
    id TEXT PRIMARY KEY, path TEXT NOT NULL, kind TEXT, stage TEXT, instrument TEXT,
    category TEXT, status TEXT, search TEXT, document TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS file_order ON files(kind, path);
CREATE TABLE IF NOT EXISTS file_tasks (
    task_id TEXT, id TEXT, PRIMARY KEY(task_id,id));
CREATE TABLE IF NOT EXISTS inventory_meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS activity (
    id TEXT PRIMARY KEY, last_used TEXT, use_count INTEGER DEFAULT 0, locked INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS activity_tasks (
    id TEXT, task_id TEXT, PRIMARY KEY(id,task_id));
"""
SELECT = """SELECT f.document, a.last_used, coalesce(a.use_count,0), coalesce(a.locked,0)
            FROM files f LEFT JOIN activity a ON a.id=f.id"""
ORDER = """ ORDER BY CASE f.kind WHEN 'image' THEN 1 WHEN 'download' THEN 2 WHEN 'result' THEN 3
            WHEN 'intermediate' THEN 4 WHEN 'spice' THEN 5 WHEN 'auxiliary' THEN 6
            WHEN 'other' THEN 7 ELSE 8 END, f.path LIMIT ? OFFSET ?"""
STAGES = {"calibrate": "辐射定标", "cdr": "CDR 转换", "camera": "相机初始化", "reference": "参考地形",
          "bundle": "相对平差", "stereo": "立体匹配", "dem": "DEM 生成", "ortho": "地形正射",
          "geometry": "几何校正", "mosaic": "正射镶嵌"}
SPICE = {".bc": "CK", ".bsp": "SPK", ".tf": "FK", ".ti": "IK", ".tsc": "SCLK",
         ".tls": "LSK", ".bpc": "PCK", ".tpc": "PCK", ".tm": "MK"}
SENSORS = {"lro": "LROC NAC", "nac": "LROC NAC", "kplo": "ShadowCam", "shadowcam": "ShadowCam"}


def _key(path):
    return hashlib.sha256(os.fsencode(path)).hexdigest()


@contextmanager
def _connection(path, timeout=10):
    try:
        info = path.lstat()
    except FileNotFoundError:
        pass
    else:
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise OSError("索引数据库必须为独立的普通文件")
    with closing(sqlite3.connect(path, timeout=timeout)) as db:
        # 手动锁与清理日志需要提交后落盘。只有高频使用统计单独放宽同步级别。
        db.execute("PRAGMA synchronous=FULL")
        with db:
            yield db


def _initialize(path):
    with _connection(path) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript(SCHEMA)


def record_use(data_dir, paths, task_id=None):
    """从后台进程记一次实际使用，同批重复路径只计一次。统计错误不能中断科学处理。"""
    try:
        if isinstance(paths, (str, os.PathLike)):
            paths = [paths]
        ids = {_key(os.path.abspath(path)) for path in paths if path}
        if not ids:
            return True
        target = Path(data_dir) / "inventory.sqlite3"
        if not target.exists():
            _initialize(target)
        with _connection(target, timeout=3) as db:
            db.execute("PRAGMA synchronous=NORMAL")
            timestamp = now()
            db.executemany("""INSERT INTO activity(id,last_used,use_count) VALUES(?,?,1)
                ON CONFLICT(id) DO UPDATE SET last_used=max(coalesce(last_used,''),excluded.last_used),
                use_count=use_count+1""", ((key, timestamp) for key in ids))
            if task_id:
                db.executemany("INSERT OR IGNORE INTO activity_tasks VALUES(?,?)",
                               ((key, task_id) for key in ids))
        return True
    except (OSError, sqlite3.Error, ValueError):
        return False


def _scene(path, meta=None):
    meta = meta or {}
    label = (meta.get("label_metadata") or {}).get("fields") or {}
    product = str(label.get("product_id") or meta.get("product_id") or path.stem)
    match = re.match(r"^(M\d{9,10}[LRS])([EC])?(?:[._-]|$)", product.upper())
    sensor = str(label.get("instrument") or meta.get("instrument") or meta.get("sensor") or "")
    sensor = SENSORS.get(sensor.lower(), sensor)
    level = str(meta.get("level") or label.get("level") or "").upper()
    if match:
        sensor = "ShadowCam" if match[1].endswith("S") else "LROC NAC"
        # 部分 PDS 标签把处理级别写成数字；归档 IMG 的标准末位明确区分原始/定标产品。
        if not level or path.suffix.lower() == ".img":
            level = {"C": "CDR", "E": "EDR"}.get(match[2], level)
    return dict(observation=match[1] if match else product, instrument=sensor, products=[product],
                category=level or path.suffix[1:].upper() or "其他")


def _auxiliary(path, mission=""):
    category = SPICE.get(path.suffix.lower())
    if not mission:
        mission = next((part for part in reversed(path.parts) if part in SENSORS), "")
    return dict(kind="spice" if category else "auxiliary", instrument=SENSORS.get(mission, ""),
                stage="相机初始化" if category else "辐射定标" if "calibration" in path.parts else "辅助数据",
                category=category or path.suffix[1:].upper() or "其他")


def _entry(row):
    doc, last, count, locked = row
    item = json.loads(doc)
    if locked:
        item["reasons"].append("手动锁定")
    item.update(last_used=last, use_count=count, locked=bool(locked), protected=bool(item["reasons"]))
    return item


def _meta(db, key, fallback=None):
    row = db.execute("SELECT value FROM inventory_meta WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else fallback


def _save(db, key, value):
    db.execute("INSERT OR REPLACE INTO inventory_meta VALUES (?,?)", (key, json.dumps(value, ensure_ascii=False)))


def reserve_cache(data_dir, additional_bytes):
    """落盘前串行核对增量。失败的写入保守占用配额，下一次扫描按实物校正。"""
    path = Path(data_dir) / "inventory.sqlite3"
    if not path.exists():
        return True
    try:
        with _connection(path, timeout=3) as db:
            db.execute("BEGIN IMMEDIATE")
            limit = _meta(db, "settings", DEFAULTS)["cache_limit_bytes"]
            if not limit:
                return True
            size = _meta(db, "cache_usage", 0) + max(0, additional_bytes)
            if size > limit:
                return False
            _save(db, "cache_usage", size)
            return True
    except (OSError, sqlite3.Error, ValueError):
        return False


def reserve_auxiliary(data_dir, size):
    if not reserve_cache(data_dir, size):
        raise ValidationError("无法为辅助文件预留缓存空间，请更新索引、检查容量上限或清理缓存")


def _summary(db, directory):
    summary = _meta(db, "summary", dict(total=0, total_bytes=0, allocated_bytes=0, cache_bytes=0,
                                        missing=0, by_kind=[], by_task=[], warnings=[], complete=False,
                                        scanned_at=None))
    free = shutil.disk_usage(directory)
    settings = _meta(db, "settings", DEFAULTS.copy())
    summary.update(settings=settings, free_bytes=free.free, disk_bytes=free.total)
    if free.free < settings["min_free_bytes"]:
        summary["warnings"].append("工作台所在磁盘的剩余空间低于预警值")
    if settings["cache_limit_bytes"] and summary["cache_bytes"] >= settings["cache_limit_bytes"]:
        summary["warnings"].append("缓存已达到或超过容量上限，可预览清理建议")
    return summary


class DataInventory:
    def __init__(self, store, dependencies=None):
        self.store = store
        self.dependencies = dependencies
        self.data_dir = store.data_dir
        self.path = self.data_dir / "inventory.sqlite3"
        self.lock = threading.RLock()
        _initialize(self.path)

    def record_use(self, paths, task_id=None):
        return record_use(self.data_dir, paths, task_id)

    def settings(self):
        with _connection(self.path) as db:
            return _meta(db, "settings", DEFAULTS.copy())

    def configure(self, payload):
        if not isinstance(payload, dict) or not payload or not payload.keys() <= DEFAULTS.keys():
            raise ValidationError("请设置缓存容量、剩余空间预警值或闲置天数")
        for key, value in payload.items():
            if type(value) is not int or not 0 <= value <= (36500 if key == "idle_days" else 2**53 - 1):
                raise ValidationError("空间设置应为非负整数，闲置天数不超过 36500")
        with self.lock:
            with _connection(self.path) as db:
                db.execute("BEGIN IMMEDIATE")
                settings = _meta(db, "settings", DEFAULTS.copy())
                settings.update(payload)
                _save(db, "settings", settings)
                if payload.get("cache_limit_bytes"):
                    # 扫描既有缓存期间暂停新增写入。
                    _save(db, "cache_usage", settings["cache_limit_bytes"])
            if payload.get("cache_limit_bytes"):
                self.refresh()
            return settings

    def set_locked(self, payload):
        if (not isinstance(payload, dict) or set(payload) != {"ids", "locked"}
                or type(payload["locked"]) is not bool or not isinstance(payload["ids"], list)
                or not 1 <= len(payload["ids"]) <= 1000
                or any(not isinstance(k, str) or not re.fullmatch("[a-f0-9]{64}", k) for k in payload["ids"])):
            raise ValidationError("请明确选择 1 至 1000 个文件和锁定状态")
        ids = set(payload["ids"])
        with self.lock, _connection(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            if any(not db.execute("SELECT 1 FROM files WHERE id=?", (key,)).fetchone() for key in ids):
                raise ValidationError("文件已不在索引中，请刷新后重试")
            db.executemany("""INSERT INTO activity(id,locked) VALUES(?,?)
                ON CONFLICT(id) DO UPDATE SET locked=excluded.locked""", ((k, payload["locked"]) for k in ids))
        return {"count": len(ids), "locked": payload["locked"]}

    def entries(self, ids=None):
        with _connection(self.path) as db:
            db.execute("BEGIN")
            if ids is None:
                return [_entry(r) for r in db.execute(SELECT)]
            ids = list(dict.fromkeys(ids))
            result = []
            for i in range(0, len(ids), 500):
                batch = ids[i:i + 500]
                sql = SELECT + " WHERE f.id IN (" + ",".join("?" for _ in batch) + ")"
                result.extend(_entry(r) for r in db.execute(sql, batch))
            return result

    def page(self, q="", task_id="", kind="", stage="", instrument="", category="", status="",
             offset=0, limit=50):
        filters = dict(kind=kind, stage=stage, instrument=instrument, category=category, status=status)
        if (type(limit) is not int or not 1 <= limit <= 500 or type(offset) is not int
                or not 0 <= offset < 2**63 or any(not isinstance(s, str) or len(s) > 2048
                                                for s in [q, task_id, *filters.values()])):
            raise ValidationError("索引筛选条件或分页参数无效，每页最多 500 项")
        clauses, args = [], []
        if task_id:
            clauses.append("f.id IN (SELECT id FROM file_tasks WHERE task_id=?)")
            args.append(task_id)
        if q.strip():
            clauses.append("instr(f.search,?)>0")
            args.append(q.strip().casefold())
        for field, value in filters.items():
            if value:
                clauses.append(f"f.{field}=?")
                args.append(value)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with _connection(self.path) as db:
            db.execute("BEGIN")
            summary = _summary(db, self.data_dir)
            matched = db.execute("SELECT count(*) FROM files f" + where, args).fetchone()[0]
            rows = db.execute(SELECT + where + ORDER, args + [limit, offset])
            return dict(items=[_entry(r) for r in rows], matched=matched, total=summary["total"], offset=offset,
                        limit=limit, summary=summary, facets=_meta(db, "facets", dict(
                            tasks=[], kinds=[], stages=[], instruments=[], categories=[])))

    def refresh(self):
        with self.lock:
            with _connection(self.path) as db:
                initial_usage = _meta(db, "cache_usage", 0)
            scan = _Scan(self.store, self.dependencies)
            scan.collect()
            with _connection(self.path) as db:
                db.execute("BEGIN IMMEDIATE")
                for key, task in db.execute("SELECT id,task_id FROM activity_tasks"):
                    if key in scan.files:
                        scan.files[key]["task_ids"].add(task)
                summary, facets = scan.finish()
                # 只有整个扫描结果就绪才替换；使用频率、手动锁和清理历史独立保存。
                db.execute("DELETE FROM files")
                db.execute("DELETE FROM file_tasks")
                db.executemany("INSERT INTO files VALUES(?,?,?,?,?,?,?,?,?)", scan.rows())
                db.executemany("INSERT INTO file_tasks VALUES(?,?)",
                               ((t, f["id"]) for f in scan.files.values() for t in f["task_ids"]))
                _save(db, "summary", summary)
                _save(db, "facets", facets)
                latest = _meta(db, "cache_usage", 0)
                # 有并发写入时保留较大值，扫描漏项时不放宽配额。
                if latest == initial_usage and summary["complete"]:
                    latest = 0
                _save(db, "cache_usage", max(latest, summary["cache_bytes"]))
                return _summary(db, self.data_dir)


class _Scan:
    """每次建立新的引用集合。扫描失败会显式禁用基于本次结果的回收。"""

    def __init__(self, store, dependencies):
        self.store = store
        self.dependencies = dependencies
        self.root = store.data_dir
        self.files = {}
        self.tasks = {}
        self.isis_roots = set()
        self.protected_dirs = defaultdict(set)
        self.problems = []

    def problem(self, path, error):
        if len(self.problems) < 10:
            self.problems.append(f"扫描不完整 · {path} · {error}"[:500])

    def collect(self):
        for scan in (self._catalog, self._downloads, self._production, self._terrain, self._commands,
                     self._control, self._sources, self._cache):
            try:
                scan()
            except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError, sqlite3.Error) as exc:
                self.problem(self.root, exc)

    def _read(self, path, *, optional=False):
        try:
            limit = (64 if path.name == ".workbench-scene-kernels.json" else 16) * 1024**2
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as stream:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise ValueError("清单不是普通文件")
                raw = stream.read(limit + 1)
            if len(raw) > limit:
                raise ValueError("清单过大")
            doc = json.loads(raw)
            if not isinstance(doc, dict):
                raise ValueError("清单格式无效")
            return doc
        except (OSError, ValueError, RecursionError) as exc:
            if not optional or not isinstance(exc, FileNotFoundError):
                self.problem(path, exc)
            return {}

    def _walk(self, directory):
        if TRASH in directory.parts:
            return
        if directory.is_symlink():
            self._link(directory)
            return
        for base, folders, files in os.walk(directory, onerror=lambda e: self.problem(directory, e)):
            # 只排除自动遍历。用户显式引用的文件仍要保留在索引中，阻止误清空。
            folders[:] = [name for name in folders if name != TRASH]
            parent = Path(base)
            for name in folders:
                if (parent / name).is_symlink():
                    self._link(parent / name)
            for name in files:
                path = parent / name
                if path.is_symlink():
                    self._link(path)
                elif not name.endswith(".lock"):
                    yield path

    def _add(self, path, task, kind, stage, reason="", *, instrument="", observation="", category="",
             cache=False, managed=False, expected=None, products=()):
        if not path.is_absolute() or ".." in path.parts:
            raise ValueError("索引路径必须是绝对路径")
        try:
            str(path).encode()
        except UnicodeError:
            self.problem(self.root, "遇到不能表示为 UTF-8 的文件名")
            return
        if reason:
            # 登记路径、快照或视图可能通过目录链接间接指向可管理缓存。
            path = path.resolve()
        key = _key(path)
        if key not in self.files:
            item = dict(id=key, path=str(path), name=path.name, kind=kind, stage=stage,
                        instrument=instrument, observation=observation, category=category,
                        cache=False, managed=False, reasons=set(), task_ids=set(),
                        size=0, mtime_ns=0, ctime_ns=0, dev=None, ino=None, nlink=0, allocated_bytes=0)
            try:
                info = path.lstat()
                if not stat.S_ISREG(info.st_mode):
                    raise ValueError("需要普通文件")
                item.update(size=info.st_size, dev=info.st_dev, ino=info.st_ino, nlink=info.st_nlink,
                            mtime_ns=info.st_mtime_ns, ctime_ns=info.st_ctime_ns,
                            allocated_bytes=info.st_blocks * 512, status="present")
                if info.st_nlink > 1:
                    item["reasons"].add("硬链接共享文件")
            except FileNotFoundError:
                item["status"] = "missing"
                item["reasons"].add("文件缺失")
            except (OSError, ValueError):
                item["status"] = "unavailable"
                item["reasons"].add("无法核对文件属性")
            self.files[key] = item
        item = self.files[key]
        if expected and item["status"] == "present":
            attrs = [item[k] for k in ("dev", "ino", "size", "mtime_ns", "ctime_ns")]
            if list(expected) != (attrs[2:4] if len(expected) == 2 else attrs):
                item["status"] = "changed"
                item["reasons"].add("文件属性已变化")
        if kind == "result" or (kind == "spice" and item["kind"] == "auxiliary"):
            item.update(kind=kind, stage=stage, category=category)
        if instrument and not item["instrument"]:
            item["instrument"] = instrument
        if observation and observation not in item["observation"].split("、"):
            item["observation"] = "、".join(filter(None, [item["observation"], observation]))
        if products:
            item.setdefault("product_ids", set()).update(products)
        if reason:
            item["reasons"].add(reason)
        if task:
            item["task_ids"].add(task)
        item["cache"] |= cache
        item["managed"] |= managed

    def _catalog(self):
        with self.store.connection() as db:
            db.execute("BEGIN")
            terrain = set()
            for task, name, dem in db.execute("SELECT id,name,reference_dem FROM tasks"):
                self.tasks[task] = name
                if dem:
                    terrain.add(json.loads(dem)["product_id"])
            rows = db.execute("""SELECT p.id,p.path,p.size,p.mtime_ns,
                json_remove(p.metadata,'$.label_metadata.raw_label','$.label_metadata.pds4','$.embedded_label'),
                t.task_id,p.metadata_signature FROM products p
                LEFT JOIN task_products t ON p.id=t.product_id""")
            for key, name, size, mtime, raw, task, signature in rows:
                path = Path(name)
                info = _scene(path, json.loads(raw))
                self._add(path, task, "image", "参考地形" if key in terrain else "本地输入",
                          "已登记输入", expected=[size, mtime], **info)
                companions = [*candidates(path), Path(name + ".meta.json")]
                xml = linked_xml(path, signature)
                if xml and xml not in companions:
                    companions.append(xml)
                for companion in companions:
                    if companion.is_file():
                        self._add(companion, task, "auxiliary", "本地输入", "输入伴随文件",
                                  **(info | {"category": "标签"}))
            for task, raw in db.execute("SELECT task_id,snapshot FROM runs"):
                for source in json.loads(raw).get("inputs", []):
                    path = Path(source["path"])
                    self._add(path, task, "image", "本地输入", "审计快照引用", **_scene(path))

    def _downloads(self):
        path = self.root / "search.sqlite3"
        if not path.exists():
            return
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("BEGIN")
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "archive_bindings" in tables:
                for task, raw in db.execute("SELECT task_id,document FROM archive_bindings"):
                    doc = json.loads(raw)
                    bound = Path(doc["path"])
                    self._add(bound, task, "image", "本地关联", "本地关联文件",
                              expected=doc.get("attrs"), **_scene(bound))
            if "download_files" not in tables:
                return
            rows = db.execute("""SELECT j.task_id,j.id,j.target_directory,f.file_id,f.state
                FROM download_jobs j JOIN download_files f ON f.job_id=j.id ORDER BY j.created_at DESC""")
            for task, job, root, fid, raw in rows:
                doc = json.loads(raw)
                target = Path(root) / doc["relative_path"]
                if target.is_file() or doc.get("status") == "completed":
                    info = _scene(target)
                    role = {"raw": "EDR", "calibrated": "CDR", "label": "标签", "browse": "浏览图",
                            "map_projected": "投影产品", "ancillary": "辅助文件"}.get(doc.get("role"))
                    if role:
                        info["category"] = role
                    self._add(target, task, "download", "归档下载", "下载目标", **info,
                              expected=doc.get("file_attrs") if _key(target) not in self.files else None)
                part = target.with_name(f".lunar-{job}-{fid[:16]}.part")
                if part.is_file():
                    self._add(part, task, "download", "下载中", "断点续传", **_scene(target))

    def _image_kernels(self, image, task, info):
        scene = {"observation": info["observation"], "products": info["products"]}
        for key in ("lro_support", "fallback", "scene_kernels"):
            for item in (image.get(key) or {}).values():
                path = Path(item["path"])
                self._add(path, task, reason="相机核引用", **scene,
                          expected=item.get("attrs"), **_auxiliary(path, image.get("sensor", "")))
        for item in (image.get("lro_archive") or {}).values():
            path = self.root / "lro-spice" / (item["md5"] + "-" + item["name"])
            self._add(path, task, reason="生产快照引用", **scene, **_auxiliary(path, "lro"))

    def _control(self):
        root = self.root / "control"
        if not root.exists():
            return
        for path in self._walk(root):
            parts = path.relative_to(root).parts
            if len(parts) < 3 or not re.fullmatch("[0-9a-f]{32}", parts[1]):
                continue
            if parts[2]=="versions" and path.name=="network.json":
                self._add(path, parts[0], "result", "控制网筛选", "控制网成果", category="控制网")
            elif parts[2]=="source":
                self._add(path, parts[0], "intermediate", "控制网构建", "控制网筛选依赖",
                          category="原始匹配" if path.suffix==".json" else "匹配预览")
            else:
                self._add(path, parts[0], "other", "控制网构建", "控制网作业记录", category="运行记录")

    def _commands(self):
        root = self.root / "commands"
        if not root.exists():
            return
        for path in self._walk(root):
            parts = path.relative_to(root).parts
            if len(parts) >= 3 and re.fullmatch("[a-f0-9]{32}", parts[1]):
                result = parts[2] == "results"
                self._add(path, parts[0], "result" if result else "other", "命令库",
                          "命令成果" if result else "命令作业与记录", category=path.suffix[1:].upper() or "其他")

    def _terrain(self):
        root = self.root / "terrain"
        if not root.exists():
            return
        for path in self._walk(root):
            parts = path.relative_to(root).parts
            if len(parts) == 3 and re.fullmatch("[a-f0-9]{32}", parts[1]):
                self._add(path, parts[0], "result" if path.name == "visibility.tif" else "other",
                          "地形遮挡", "分析成果", category="通视分类" if path.name == "visibility.tif" else "分析记录")

    def _production(self):
        root = self.root / "production"
        if not root.exists():
            return
        for folder in root.iterdir():
            if folder.name == TRASH or not folder.is_dir() or folder.is_symlink():
                continue
            for run in folder.iterdir():
                if run.name == TRASH or not run.is_dir() or run.is_symlink():
                    continue
                try:
                    self._run(run, folder.name)
                except (OSError, ValueError, TypeError, AttributeError, KeyError) as exc:
                    self.problem(run, exc)

    def _run(self, run, task):
        plan = self._read(run / "snapshot.json")
        state = self._read(run / "state.json")
        scenes = []
        for image in plan.get("images", []):
            path = Path(image["path"])
            info = _scene(path, image)
            scenes.append(info)
            self._add(path, task, "image", "本地输入", "生产快照引用", expected=image.get("attrs"), **info)
            self._image_kernels(image, task, info)
        if plan.get("reference"):
            ref = plan["reference"]
            self._add(Path(ref["path"]), task, "image", "参考地形", "生产快照引用",
                      category="DEM", expected=ref.get("attrs"))
        environment = plan.get("environment", {})
        if environment.get("isisdata"):
            root = Path(environment["isisdata"])
            self.isis_roots.add(root)
            for name in environment.get("auxiliary", {}):
                self._link(root / name, task)
        steps = {s["id"]: s for s in plan.get("steps", [])}
        reports = {r["id"]: r for r in state.get("completed", [])}
        for key, report in reports.items():
            step = steps.get(key, report)
            stage = STAGES.get(step.get("kind"), "影像处理")
            idx = step.get("index")
            inputs = scenes if idx is None else scenes[idx:idx + 1]
            observations = "、".join(dict.fromkeys(i["observation"] for i in inputs))
            sensors = "、".join(dict.fromkeys(i["instrument"] for i in inputs if i["instrument"]))
            for item in report.get("files", []):
                if Path(item["name"]).name != item["name"] or Path(key).name != key:
                    raise ValueError("处理成果路径无效")
                path = run / "results" / key / item["name"]
                product = item.get("role") == "product"
                self._add(path, task, "result" if product else "intermediate", stage,
                          "步骤成果" if product else "续算依赖", observation=observations,
                          products=[p for scene in inputs for p in scene["products"]],
                          instrument=sensors, category=path.suffix[1:].upper(), expected=item.get("attrs"))
        for path in self._walk(run):
            if _key(path) in self.files:
                continue
            record = path.suffix in (".log", ".json")
            self._add(path, task, "other" if record else "intermediate",
                      "处理记录" if record else "处理中间文件", "运行与续算记录",
                      category=path.suffix[1:].upper() or "其他")

    def _link(self, path, task=None, products=()):
        """记录文件链接与整个目录别名，目录引用在生成索引时按祖先路径匹配。"""
        if not path.is_absolute():
            raise ValueError("辅助数据路径必须为绝对路径")
        target = path.resolve()
        if target.is_dir():
            self.protected_dirs[target].add(task)
        else:
            self._add(target, task, reason="辅助数据引用", products=products, **_auxiliary(target))

    def _sources(self):
        folder = self.root / "auxiliary"
        config = self._read(folder / "sources.json", optional=True)
        roots = self.isis_roots.union(map(Path, config.get("roots", ())))
        profile = self._read(self.root / "dependencies" / "profile.json", optional=True)
        data = profile.get("isisdata") or os.environ.get("ISISDATA")
        if not data and self.dependencies:
            report = self.dependencies.report()
            data = next((v["path"] for v in report["auxiliary"] if v["name"] == "ISISDATA"), None)
        if data:
            roots.add(Path(data))
        views = folder / "views"
        manifests = {}
        if views.is_dir() and not views.is_symlink():
            for view in views.iterdir():
                if view.name != TRASH and view.is_dir() and not view.is_symlink():
                    files = self._read(view / ".workbench-files.json", optional=True)
                    manifests[view] = files
                    if files.get("previous"):
                        previous = Path(files["previous"])
                        if previous.parent != views:
                            roots.add(previous)
        scanned = set()
        for root in roots:
            if not root.is_absolute():
                raise ValueError("辅助数据来源必须为绝对目录")
            self.protected_dirs[root.resolve()].add(None)
            for mission in ("base", "kplo", "lro"):
                # 仅检查 ISIS 固定子目录，不递归整个用户盘或软件环境。
                for sub in ("kernels", "calibration"):
                    directory = (root / mission / sub).resolve()
                    if directory.is_dir() and directory not in scanned:
                        scanned.add(directory)
                        for path in self._walk(directory):
                            self._add(path, None, reason="本地辅助数据", **_auxiliary(path, mission))
        for part in ("imports", "cache"):
            directory = folder / part
            if directory.is_dir():
                for path in self._walk(directory):
                    self._add(path, None, reason="手动导入" if part == "imports" else "辅助数据缓存",
                              cache=part == "cache", **_auxiliary(path))
        if not views.is_dir() or views.is_symlink():
            return
        for view in views.iterdir():
            if view.name == TRASH:
                continue
            if view.is_symlink():
                self._link(view)
                continue
            if not view.is_dir():
                continue
            files = manifests.get(view, {})
            task = files.get("task_id")
            # 继承的文件继续受保护，但不计入新任务的独占用量。
            inherited_task = None if "previous" in files else task
            products = list(files.get("products", {}).values())
            for i, value in enumerate(files.get("paths", [])):
                self._link(Path(value), task, products[i] if i < len(products) else ())
            kernels = self._read(view / ".workbench-scene-kernels.json", optional=True)
            for scene in kernels.get("scenes", []):
                info = _scene(view, scene)
                self._image_kernels({"scene_kernels": scene["files"], "sensor": scene.get("sensor")}, inherited_task, info)
            # 视图可能尚未生成清单，独立核查目录及文件链接。
            for base, dirs, names in os.walk(view, onerror=lambda e: self.problem(view, e)):
                dirs[:] = [name for name in dirs if name != TRASH]
                for name in dirs + names:
                    path = Path(base) / name
                    if path.is_symlink():
                        self._link(path, inherited_task)

    def _cache(self):
        for mission in ("lro", "kplo"):
            directory = self.root / (mission + "-spice")
            if not directory.is_dir():
                continue
            for path in self._walk(directory):
                managed = bool(mission == "lro" and path.parent == directory
                               and re.fullmatch(r"[a-f0-9]{32}-.+\.(bc|bsp)", path.name))
                if mission == "kplo" and path.parent == directory and path.suffix in (".bc", ".bsp"):
                    from .kplo_kernels import url
                    try:
                        url(path.name)
                        managed = True
                    except ValidationError:
                        pass
                self._add(path, None, reason="" if managed else "辅助数据缓存", cache=True,
                          managed=managed, **_auxiliary(path, mission))
        directory = self.root / "cache"
        if not directory.is_dir():
            return
        for path in self._walk(directory):
            relative = path.relative_to(directory).parts
            tile = relative[0] == "lunar-tiles"
            managed = (tile and len(relative) == 5 and path.suffix in (".png", ".json")
                       and all(s.isdecimal() for s in (relative[2], relative[3], path.stem)))
            self._add(path, None, "cache", "地图瓦片" if tile else "本地缓存",
                      "" if managed else "受保护缓存", category=path.suffix[1:].upper() or "其他",
                      cache=True, managed=managed)

    def finish(self):
        groups = {}
        facets = {name: set() for name in ("kind", "instrument", "stage", "category")}
        missing = 0
        for item in self.files.values():
            tasks = item["task_ids"]
            if self.protected_dirs:
                for parent in Path(item["path"]).parents:
                    if parent in self.protected_dirs:
                        item["reasons"].add("辅助目录引用")
                        tasks.update(t for t in self.protected_dirs[parent] if t)
            if len(tasks) > 1:
                item["reasons"].add("多任务共享")
            elif tasks and not item["reasons"]:
                item["reasons"].add("任务引用")
            item["task_ids"] = sorted(tasks)
            item["task_names"] = [self.tasks.get(t, t) for t in item["task_ids"]]
            item["reasons"] = sorted(item["reasons"])
            if "product_ids" in item:
                item["product_ids"] = sorted(item["product_ids"])
                if not item["observation"]:
                    item["observation"] = "、".join(item["product_ids"])
            if item["status"] == "missing":
                missing += 1
            for field, values in facets.items():
                if item[field]:
                    values.add(item[field])
            # 两个绝对路径可能是同一硬链接文件。文件按路径列出，空间按物理文件分组。
            identity = (item["dev"], item["ino"]) if item["ino"] else item["id"]
            if identity not in groups:
                groups[identity] = [item, set(), False]
            group = groups[identity]
            group[1].update(tasks)
            group[2] |= item["cache"]
        by_task, by_kind = {}, {}
        allocated = total = cache = 0
        for item, tasks, cached in groups.values():
            tag = "shared" if len(tasks) > 1 else next(iter(tasks), "unassigned")
            name = self.tasks.get(tag, {"shared": "多任务共享", "unassigned": "未关联任务"}.get(tag, tag))
            task = by_task.setdefault(tag, dict(task_id=tag, name=name, count=0, bytes=0))
            kind = by_kind.setdefault(item["kind"], dict(kind=item["kind"], count=0, bytes=0))
            for bucket in (task, kind):
                bucket["count"] += 1
                bucket["bytes"] += item["size"]
            total += item["size"]
            allocated += item["allocated_bytes"]
            if cached:
                cache += item["size"]
        summary = dict(scanned_at=now(), complete=not self.problems, warnings=self.problems,
                       total=len(self.files), missing=missing, total_bytes=total, allocated_bytes=allocated,
                       cache_bytes=cache, by_task=sorted(by_task.values(), key=lambda r: -r["bytes"]),
                       by_kind=sorted(by_kind.values(), key=lambda r: -r["bytes"]))
        return summary, dict(tasks=[dict(id=k, name=v) for k, v in self.tasks.items()],
                             kinds=sorted(facets["kind"]), instruments=sorted(facets["instrument"]),
                             stages=sorted(facets["stage"]), categories=sorted(facets["category"]))

    def rows(self):
        for f in self.files.values():
            text = "\n".join([f["path"], f["observation"], f["instrument"], f["category"],
                              f["stage"], *f["task_names"], *f.get("product_ids", [])]).casefold()
            yield (f["id"], f["path"], f["kind"], f["stage"], f["instrument"], f["category"],
                   f["status"], text, json.dumps(f, ensure_ascii=False, separators=(",", ":")))
