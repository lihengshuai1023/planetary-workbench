"""原始数据只读引用。目录和批量登记不打开影像。

仅手工选择单个、无独立元数据的 CUB 时尝试读有界的 ISIS 标签头。
对目录中未读的影像，用户仍可单独读取标签。两者均不验证像元或科学质量。
"""

import csv
import io
import json
import os
import stat
import threading
import time
import uuid
from pathlib import Path

from .auditstate import fingerprint
from .domain import ConflictError, ValidationError
from .store import now
from .filechecks import inspect_reference, raster_file_version
from .labels import TRACKED, linked_xml, indexed_xml, metadata_signature, read_label, read_pvl_label, merge_label
from .pds4 import Observation, find_xml
from .diagnostics import serialized_diagnostic
from . import image_filters

EXTENSIONS = {".cub", ".img", ".tif", ".tiff", ".jp2", ".fits", ".fit"}
FIELDS = ("mission", "instrument", "product_id", "level", "observed_at", "resolution_m",
          "source_url", "footprint", "coordinate_system")


# 旧索引未记录 AlphaCube 判定。若原文含该组，读取标签前保守地禁用整景补充。
_WINDOW_SQL = """coalesce(json_extract(p.metadata,'$.label_metadata.alpha_window'),
    CASE WHEN json_extract(p.metadata,'$.label_metadata.format')='isis_pvl'
    THEN instr(upper(json_extract(p.metadata,'$.label_metadata.raw_label')),'ALPHACUBE') END, 0)"""


def _single_cube(path, info):
    """沿用手动 PVL 读取的 256 KiB / 完整 END 限制，失败保留原来的文件名索引。"""
    from .archive_files import attrs
    signature = metadata_signature(path, True)
    try:
        label = read_pvl_label(path, single_cube=True)
    except (OSError, ValueError):
        label = None
    if (attrs(path.lstat()) != attrs(info) or metadata_signature(path, True) != signature
            or metadata_signature(path) != 'none' or find_xml(path)):
        raise ValidationError("读取 CUB 头部时文件或伴随标签已变化，请重新导入")
    return label, signature


def removed_paths(db, task_id):
    """Only paths the user removed here and has not since added back."""
    return {r[0] for r in db.execute("""SELECT p.path FROM catalog_removals r
            JOIN products p ON p.id=r.product_id
            WHERE r.task_id=? AND NOT EXISTS (
                SELECT 1 FROM task_products tp
                WHERE tp.task_id=r.task_id AND tp.product_id=r.product_id)""", (task_id,))}


def _check_relink(db, task_id, product_id):
    """在写入任务引用的同一事务内复核。已由用户重新加入的现有引用不受影响。"""
    if db.execute("SELECT 1 FROM catalog_removals WHERE task_id=? AND product_id=?",
                  (task_id, product_id)).fetchone():
        raise ConflictError("影像已从本任务移除，已停止接续。如需恢复，请在原成果卡片或下载批次手动加入。")


class Catalog:
    def __init__(self, store, searches=None):
        self.store = store
        self.searches = searches
        self.lock = threading.Lock()

    def import_path(self, task_id, location, recursive=False, *, imported_ids=None):
        """可选地收集本次成功登记的影像 ID，含重复导入的已有文件。"""
        self.store.get_task(task_id)
        if not isinstance(location, str) or not location.strip() or "\x00" in location:
            raise ValidationError("请指定本机文件或目录的绝对路径")
        if location.startswith(('"', "'", "“", "‘")):
            raise ValidationError("请去掉路径外层的引号。路径中的空格和中文可直接输入")
        requested = Path(location)
        if not requested.is_absolute():
            raise ValidationError("请填写工作台后台主机上以 / 开头的绝对路径")
        try:
            if requested.suffix.lower()==".xml" and requested.is_symlink():
                raise ValidationError("请选择常规 PDS4 XML 标签，不跟随符号链接")
            root = requested.resolve(strict=True)
            mode = root.stat().st_mode
            if not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)):
                raise ValidationError("路径不是普通文件或目录，请选择影像、目录或 XML 标签")
            if not os.access(root, os.R_OK | (os.X_OK if stat.S_ISDIR(mode) else 0)):
                raise PermissionError
        except (FileNotFoundError, NotADirectoryError) as exc:
            raise ValidationError("路径不存在。请核对后台主机上的挂载目录、大小写和文件名，空格无需转义") from exc
        except PermissionError as exc:
            raise ValidationError("读取权限不足。请核对工作台后台账户对文件的读取权限和对目录的访问权限") from exc
        except (OSError, RuntimeError) as exc:
            raise ValidationError("无法访问该路径，请检查挂载或符号链接。"+str(exc)) from exc
        if type(recursive) is not bool:
            raise ValidationError("recursive 必须为布尔值")
        if not self.lock.acquire(blocking=False):
            raise ValidationError("另一个索引操作正在进行，请稍后重试")
        try:
            return self._import(task_id, root, recursive, imported_ids=imported_ids)
        finally:
            self.lock.release()

    def import_references(self, task_id, references, *, before_commit=None, preserve_removals=False):
        """导入明确关联的影像。只接受后台冻结的路径和属性，新引用默认不勾选。"""
        self.store.get_task(task_id)
        if not references:
            raise ValidationError('没有可登记的科学影像，浏览图、标签及辅助文件不加入输入目录')
        if not self.lock.acquire(blocking=False):
            raise ValidationError('另一个索引操作正在进行，请稍后重试')
        try:
            return self._import(task_id, None, False, references=references, before_commit=before_commit,
                                preserve_removals=preserve_removals)
        finally:
            self.lock.release()

    def link_downloaded_label(self,task_id,local,scene,xml,download,*,guard=None,poll=lambda:None,digest_cache=None,
                              preserve_removals=False):
        """Only called for an exact pending CDR in a saved plan. No file is moved or overwritten."""
        from .archive_files import attrs
        from .production_inputs import check_source,describe_camera
        from .selection_local import matches_digest
        from .stereo_pairs import identity
        path=check_source(local)
        if (local.get("state")!="label" or path.stem.upper()!=scene+"C" or
                path.suffix.lower()!=".cub" or xml.stem.upper()!=scene+"C" or xml.suffix.lower()!=".xml"):
            raise ValidationError("待补标签与选片时的本地 CDR 不对应，请重新核对方案")
        if xml.resolve(strict=True)!=xml or find_xml(path) not in (None,xml):
            raise ValidationError("存在其他相邻标签或文件位置变化，未替换已有引用")
        camera=describe_camera(path,declared=True)
        doc=Observation(xml)
        if doc.identity!=download["file_attrs"] or doc.sha!=download["sha256"]:
            raise ValidationError("补下载的 XML 与已核验记录不一致，请离线复核")
        label=doc.label(path,verified_link=True)
        f=label["fields"]
        if (identity(camera["product_id"])!=scene or camera["sensor"]!="shadowcam" or
                camera["level"]!="calibrated" or identity(str(f.get("product_id","")))!=scene or
                f.get("level")!="CDR" or str(f.get("instrument","")).upper()!="SHADOWCAM" or
                str(f.get("target","")).upper()!="MOON" or
                any(f.get(k) not in (None,camera[k]) for k in ("samples","lines"))):
            raise ValidationError("补下载的 XML 与本地 CUB 观测、天体、级别或尺寸不符")
        signature=metadata_signature(path,True,xml)
        if not matches_digest(local,0,label["pds4"]["md5_checksum"],poll,digest_cache):
            raise ValidationError("未提供原文件校验值，不能自动关联。请人工核实原始产品和标签")
        if guard is None or self.searches is None:
            raise ValidationError("缺少选片方案与下载记录，请从原批次核验标签")
        # A large cube can take a while to check. Lock neither database
        # while reading it. Validate both references at the commit boundary.
        poll()
        with self.searches.connection() as db:
            db.execute("ATTACH DATABASE ? AS workspace",(str(self.store.path),))
            db.execute("BEGIN IMMEDIATE")
            guard(db,self.store._active_task(db,task_id))
            row=db.execute("SELECT * FROM products WHERE id=? AND path=?",(local["id"],str(path))).fetchone()
            if (not row or row["size"]!=local["attrs"][2] or row["mtime_ns"]!=local["attrs"][3] or
                    check_source(local)!=path or attrs(xml.lstat())!=doc.identity or
                    metadata_signature(path,True,xml)!=signature or find_xml(path) not in (None,xml)):
                raise ValidationError("核验过程中影像、标签或索引已变化，请复查")
            prior=linked_xml(path,row["metadata_signature"])
            if prior and prior!=xml and prior.exists():
                raise ValidationError("原影像已关联其他标签，未覆盖现有记录")
            metadata=merge_label(json.loads(row["metadata"]),label,path)
            if metadata.get("label_conflicts"):
                raise ValidationError("补下载的 XML 与已登记元数据矛盾，未更改关联")
            changed=signature!=row["metadata_signature"]
            if changed:
                db.execute("""UPDATE products SET metadata=?,metadata_signature=?,indexed_at=?,
                    availability='not_checked',availability_checked_at=NULL,availability_detail=NULL WHERE id=?""",
                    (json.dumps(metadata,ensure_ascii=False),signature,now(),local["id"]))
            linked=db.execute("INSERT OR IGNORE INTO task_products(task_id,product_id,selected) VALUES (?,?,0)",
                              (task_id,local["id"])).rowcount
            if linked and preserve_removals:
                _check_relink(db, task_id, local["id"])
        return int(changed),linked

    def _import(self, task_id, root, recursive, references=None, *, imported_ids=None, before_commit=None,
                preserve_removals=False):
        stats = {"added":0,"updated":0,"unchanged":0,"linked":0,"errors":[],"truncated":False,"pds4":0}
        started = time.monotonic()
        explicit = root if root and root.is_file() and root.suffix.lower()==".xml" else None
        document = None
        error_count = 0
        def report(path, error):
            nonlocal error_count
            error_count += 1
            if len(stats["errors"]) >= 20:
                return
            # 同名影像可能来自不同子目录。不可解码的文件名也不能让整批回执编码失败。
            name = path.relative_to(root) if recursive and root in path.parents else path.name
            message = f"{name}: {error}"
            stats["errors"].append(message.encode("utf-8", "backslashreplace").decode())
        def paths():
            nonlocal document
            if references is not None:
                yield from references
                return
            if explicit:
                try:
                    document = Observation(explicit)
                    yield from document.images(EXTENSIONS)
                except (OSError,ValueError) as exc:
                    report(root, exc)
                return
            if root.is_file():
                yield root
                return
            pending, inspected = [root], 0
            while pending:
                directory = pending.pop()
                try:
                    with os.scandir(directory) as entries:
                        for entry in entries:
                            inspected += 1
                            if inspected > 20000 or time.monotonic()-started > 5:
                                stats["truncated"] = True
                                return
                            if entry.is_symlink():
                                continue
                            if entry.is_file(follow_symlinks=False) and Path(entry.name).suffix.lower() in EXTENSIONS:
                                yield Path(entry.path)
                            elif recursive and entry.is_dir(follow_symlinks=False) and not entry.name.startswith("."):
                                pending.append(Path(entry.path))
                except OSError as exc:
                    report(directory, exc)
        count = 0
        staged = []
        new_links = []
        with self.store.connection() as db:
            for path in paths():
                if count >= 3000:
                    stats["truncated"] = True
                    break
                count += 1
                if path.suffix.lower() not in EXTENSIONS:
                    report(path, "不支持的影像扩展名")
                    continue
                try:
                    if path.is_symlink() or not path.is_file():
                        raise ValidationError("未找到同目录的常规影像文件")
                    info = path.stat()
                    if references is not None:
                        from .archive_files import attrs
                        if path.resolve()!=path or not path.is_file() or attrs(info)!=references[path]:
                            raise ValidationError("文件位置或属性已变化，请在后台下载中离线复核，或确认原文件位置后重新导入")
                    sidecar = Path(str(path)+".meta.json")
                    sidecar_info = sidecar.stat() if sidecar.is_file() else None
                    existing = db.execute("""SELECT id,size,mtime_ns,metadata_signature,
                        CASE WHEN json_valid(metadata) THEN json_extract(metadata,'$.raster_metadata.file_version')
                        ELSE 'invalid' END AS raster_version
                        FROM products WHERE path=?""",(str(path),)).fetchone()
                    prior = existing['metadata_signature'] if existing else ''
                    prior_xml=linked_xml(path,prior)
                    if prior_xml and prior_xml.parent!=path.parent and not explicit:
                        # Keep the verified reference only for the original two files.
                        xml=(indexed_xml(path,prior) if prior_xml.is_file() and
                             metadata_signature(path,True,prior_xml)==prior else find_xml(path))
                    else:
                        xml=find_xml(path,explicit or prior_xml)
                    if explicit and explicit!=xml:
                        raise ValidationError("PDS4 标签在导入时变化")
                    signature = metadata_signature(path, bool(xml) or prior.startswith(TRACKED), xml)
                    product_id = existing["id"] if existing else str(uuid.uuid4())
                    unchanged = (existing and existing["size"]==info.st_size and existing["mtime_ns"]==info.st_mtime_ns
                            and existing["metadata_signature"]==signature and (existing["raster_version"] is None
                            or existing["raster_version"]==raster_file_version(info)))
                    cube = prior_meta = None
                    if (path == root and imported_ids is None and path.suffix.lower()==".cub"
                            and not xml and not sidecar_info):
                        # 目录导入后再明确点选单个文件，可补充声明。已读取的标签和诊断不重读。
                        if unchanged:
                            prior_meta = db.execute("""SELECT metadata FROM products WHERE id=?
                                AND json_extract(metadata,'$.metadata_status')='filename_only_unverified'""",
                                (product_id,)).fetchone()
                        if not unchanged or prior_meta:
                            cube, cube_signature = _single_cube(path,info)
                    if unchanged and cube:
                        updated = merge_label(json.loads(prior_meta[0]),cube,path)
                        changed = db.execute("""UPDATE products SET metadata=?,metadata_signature=?,indexed_at=?
                            WHERE id=? AND size=? AND mtime_ns=? AND metadata_signature=? AND metadata=?""",
                            (json.dumps(updated,ensure_ascii=False),cube_signature,now(),product_id,
                             info.st_size,info.st_mtime_ns,signature,prior_meta[0]))
                        if not changed.rowcount:
                            raise ValidationError("索引并发变化，未覆盖新记录，请重试")
                        stats["updated"] += 1
                    elif unchanged:
                        stats["unchanged"] += 1
                    else:
                        if cube:
                            signature = cube_signature
                        elif not xml:
                            signature = metadata_signature(path)
                        metadata = {"product_id":path.stem,"metadata_status":"filename_only_unverified",
                                    "checksum_status":"not_computed","checksum":None,
                                    "footprint_status":"not_available"}
                        if sidecar_info:
                            if sidecar_info.st_size > 262144:
                                raise ValidationError("元数据伴随文件超过 256 KiB")
                            def invalid_constant(value):
                                raise ValidationError(f"元数据含非有限 JSON 数值：{value}")
                            raw = json.loads(sidecar.read_bytes(),parse_constant=invalid_constant)
                            if not isinstance(raw,dict):
                                raise ValidationError("元数据伴随文件必须为对象")
                            for key in FIELDS:
                                value = raw.get(key)
                                if key in ("footprint","coordinate_system"):
                                    continue
                                if value is not None:
                                    if key == "resolution_m":
                                        import math
                                        if type(value) not in (int,float) or not math.isfinite(value) or value <= 0:
                                            raise ValidationError("resolution_m 必须为正数")
                                    elif not isinstance(value,str) or len(value)>2048:
                                        raise ValidationError(f"元数据 {key} 必须是短字符串")
                                    metadata[key]=value
                            metadata["metadata_status"]="user_sidecar_unverified"
                            metadata["raw_metadata"]=raw
                            if raw.get("footprint") is not None:
                                from .importers import import_geojson
                                footprint = import_geojson(raw["footprint"],raw.get("coordinate_system"))
                                metadata["footprint"] = footprint["geometry"]
                                metadata["coordinate_system"] = footprint["coordinate_system"]
                                metadata["footprint_status"]="geometry_validated_source_unverified"
                        if xml:
                            label = (document or Observation(xml)).label(path,verified_link=xml.parent!=path.parent)
                            if (metadata_signature(path,True,xml)!=signature
                                    or (path.stat().st_size,path.stat().st_mtime_ns)!=(info.st_size,info.st_mtime_ns)):
                                raise ValidationError("影像或 PDS4 标签在读取时变化，请重新导入")
                            metadata = merge_label(metadata,label,path)
                        elif cube:
                            metadata = merge_label(metadata,cube,path)
                        encoded = json.dumps(metadata, ensure_ascii=False, allow_nan=False)
                        # Python 可读取比 SQLite 更深的 JSON。写入前先确认目录页能读，避免整页被一景阻塞。
                        if sidecar_info and not db.execute("SELECT json_valid(?)", (encoded,)).fetchone()[0]:
                            raise ValidationError("元数据伴随文件嵌套过深，请简化后重试")
                        saved = db.execute("""INSERT INTO products(id,path,size,mtime_ns,metadata_signature,metadata,indexed_at)
                            VALUES (?,?,?,?,?,?,?) ON CONFLICT(path) DO UPDATE SET size=excluded.size,
                            mtime_ns=excluded.mtime_ns,metadata_signature=excluded.metadata_signature,
                            metadata=excluded.metadata,indexed_at=excluded.indexed_at,
                            availability='not_checked',availability_checked_at=NULL,availability_detail=NULL
                            WHERE products.id=excluded.id""",
                            (product_id,str(path),info.st_size,info.st_mtime_ns,signature,encoded,now()))
                        if not saved.rowcount:
                            # 另一进程抢先登记同一路径。不能把临时生成的 ID 当作真实引用。
                            raise ValidationError("另一窗口已更新该文件，请刷新后核对")
                        if xml:
                            stats["pds4"]+=1
                        stats["updated" if existing else "added"] += 1
                    if cube:
                        stats["isis_label"] = True
                    # 新加入的影像等用户勾选；重新索引已有输入时保留任务内原选择。
                    cursor=db.execute("INSERT OR IGNORE INTO task_products(task_id,product_id,selected) VALUES (?,?,0)",
                                      (task_id,product_id))
                    stats["linked"] += cursor.rowcount
                    if cursor.rowcount and preserve_removals:
                        new_links.append(product_id)
                    if imported_ids is not None:
                        imported_ids.append(product_id)
                    if before_commit:
                        staged.append(path)
                except (RecursionError, OverflowError):
                    report(path, "元数据嵌套过深或数值过大，请检查元数据后重试")
                except UnicodeEncodeError:
                    report(path, "文件路径或元数据含无法保存的字符，请检查 UTF-8 编码")
                except (OSError, ValueError) as exc:
                    report(path, exc)
            # 放在逐项容错之外，避免将移除冲突吞成普通文件错误后仍提交引用。
            for product_id in new_links:
                _check_relink(db, task_id, product_id)
            if before_commit:
                before_commit(db, staged, stats)
        if root is not None:
            stats["error_count"] = error_count
        stats["examined"]=count
        stats["elapsed_seconds"]=round(time.monotonic()-started,3)
        stats["note"]="只建立路径和元数据索引，未读取影像像元、未计算大文件校验值。截断时请缩小目录范围后继续导入。"
        return stats

    def list(self, task_id, *, ids=None):
        self.store.get_task(task_id)
        restrict="" if ids is None else " AND p.id IN (SELECT value FROM json_each(?))"
        params=(task_id,) if ids is None else (task_id,json.dumps(list(ids)))
        with self.store.connection() as db:
            rows=db.execute(f"""SELECT p.id,p.path,p.size,p.mtime_ns,p.metadata_signature,
                {_WINDOW_SQL} AS alpha_window,
                json_remove(p.metadata,'$.raw_metadata','$.label_metadata.raw_label','$.label_metadata.pds4','$.embedded_label','$.raster_metadata.wkt','$.camera_diagnostic.raw_pvl','$.camera_diagnostic.log_tail','$.camera_sampling.trace','$.camera_sampling.isis.raw_pvl','$.camera_sampling.isis.log_tail','$.camera_sampling.isis.points','$.camera_sampling.asp.log_tail','$.camera_sampling.asp.points') AS metadata,p.indexed_at,p.availability,
                p.availability_checked_at,p.availability_detail,tp.selected FROM products p JOIN task_products tp
                ON p.id=tp.product_id WHERE tp.task_id=?"""+restrict+" ORDER BY p.path",params).fetchall()
        result=[]
        for row in rows:
            item=dict(row)
            item["metadata"]=json.loads(item["metadata"])
            if item.pop("alpha_window"):
                item["metadata"]["label_metadata"]["alpha_window"]=True
            item["selected"]=bool(item["selected"])
            result.append(item)
        return result

    def select(self, task_id, ids):
        self.store.get_task(task_id)
        if not isinstance(ids,list) or len(ids)>10000 or any(not isinstance(i,str) for i in ids):
            raise ValidationError("无效的产品选择清单")
        with self.store.connection() as db:
            available={r[0] for r in db.execute("SELECT product_id FROM task_products WHERE task_id=?",(task_id,))}
            if not set(ids)<=available:
                raise ValidationError("所选产品不属于此任务")
            db.execute("UPDATE task_products SET selected=0 WHERE task_id=?",(task_id,))
            db.executemany("UPDATE task_products SET selected=1 WHERE task_id=? AND product_id=?",((task_id,i) for i in ids))
        return {"selected":len(set(ids))}

    def select_all(self, task_id, selected):
        if type(selected) is not bool:
            raise ValidationError("全选参数必须为布尔值")
        self.store.get_task(task_id)
        with self.store.connection() as db:
            changed = db.execute("UPDATE task_products SET selected=? WHERE task_id=?", (int(selected),task_id))
            return {"selected":changed.rowcount if selected else 0}

    def references(self,task_id):
        self.store.get_task(task_id)
        with self.store.connection() as db:
            result=[]
            for row in db.execute("""SELECT p.id,p.path,p.size,p.mtime_ns,p.metadata_signature,
                p.availability,p.availability_checked_at,tp.selected,
                json_object('read',coalesce(json_type(p.metadata,'$.label_metadata')='object',0),
                  'conflicts',coalesce(json_array_length(p.metadata,'$.label_conflicts'),0),
                  'target',coalesce(json_extract(p.metadata,'$.label_metadata.fields.target'),'')) AS label_review,
                json_extract(p.metadata,'$.camera_diagnostic.status') AS camera_status,
                json_extract(p.metadata,'$.raster_failure.read_error') AS raster_read_error,
                json_extract(p.metadata,'$.raster_metadata.file_version') AS raster_version,
                json_extract(p.metadata,'$.camera_sampling.status') AS camera_sampling_status
                FROM products p JOIN task_products tp ON p.id=tp.product_id WHERE tp.task_id=? ORDER BY p.path""",(task_id,)):
                item=dict(row);item['label_review']=json.loads(item['label_review'])
                if item['raster_version'] is None:item.pop('raster_version')
                result.append(item)
            return result

    @staticmethod
    def _matching(db, task_id, query, conditions):
        if not isinstance(query, str) or len(query) > 4096:
            raise ValidationError("本地输入搜索文字应在 4096 字以内")
        if "\x00" in query:
            raise ValidationError("本地输入搜索文字含无效的空字符")
        query = query.strip()
        filters = image_filters.validate(conditions, local=True)
        escaped=query.replace("\\","\\\\").replace("%","\\%").replace("_","\\_")
        pattern=f"%{escaped}%"
        base="FROM products p JOIN task_products tp ON p.id=tp.product_id WHERE tp.task_id=?"
        search_fields = ["p.path"] + [f"json_extract(p.metadata,'$.{key}')" for key in
                                      ("product_id", "mission", "instrument", "logical_identifier", "title")]
        condition = " AND (" + " OR ".join(column + " LIKE ? ESCAPE '\\'" for column in search_fields) + ")"
        parameters = [task_id] + [pattern]*len(search_fields)
        if not query:
            condition, parameters = "", [task_id]
        elif query.startswith("/") and db.execute("SELECT 1 "+base+" AND p.path=?", (task_id,query)).fetchone():
            # 从已登记的成果回到本地列表时定位原文件，避免把 .tiff 也作为 .tif 命中。
            # 目录或路径片段仍可模糊搜索。只以当前任务内的记录判断是否为完整路径。
            condition, parameters = " AND p.path=?", [task_id,query]
        if filters:
            db.create_function("image_match", 8, lambda *row: image_filters.local_match(filters, *row),
                               deterministic=True)
            condition += """ AND image_match(p.path,json_extract(p.metadata,'$.product_id'),
                json_extract(p.metadata,'$.instrument'),json_extract(p.metadata,'$.level'),p.size,
                p.availability,json_extract(p.metadata,'$.resolution_m'),json_extract(p.metadata,'$.observed_at'))"""
        return base+condition, parameters

    def select_matching(self, task_id, payload):
        operation, filters = image_filters.request(payload, {"q", "conditions"})
        self.store.get_task(task_id)
        with self.store.connection() as db:
            db.execute("BEGIN" if operation == "count" else "BEGIN IMMEDIATE")
            sql, args = self._matching(db, task_id, filters.get("q", ""), filters.get("conditions"))
            matches = [r[0] for r in db.execute("SELECT p.id "+sql+" ORDER BY p.path", args)]
            if operation == "count":
                # 其他面板仅取 ID，与各自可用的输入取交集，不改变目录勾选。
                return dict(matched=len(matches), ids=matches)
            return self._mark(db, task_id, matches, operation)

    @staticmethod
    def _mark(db, task_id, ids, operation):
        if ids:
            if operation == "replace":
                db.execute("UPDATE task_products SET selected=0 WHERE task_id=?", (task_id,))
            db.execute("""UPDATE task_products SET selected=? WHERE task_id=?
                AND product_id IN (SELECT value FROM json_each(?))""",
                       (int(operation != "remove"), task_id, json.dumps(ids)))
        selected = db.execute("SELECT count(*) FROM task_products WHERE task_id=? AND selected=1",
                              (task_id,)).fetchone()[0]
        return dict(selected=selected, matched=len(ids))

    def mark_ids(self, task_id, ids, selected):
        if (type(selected) is not bool or not isinstance(ids, list) or not 1 <= len(ids) <= 10000
                or not all(isinstance(v, str) for v in ids)):
            raise ValidationError("请选择有效的本地输入")
        self.store.get_task(task_id)
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            targets = set(ids)
            if not targets.issubset(r[0] for r in db.execute(
                    "SELECT product_id FROM task_products WHERE task_id=?", (task_id,))):
                raise ValidationError("所选产品不属于当前任务")
            return self._mark(db, task_id, list(targets), "add" if selected else "remove")

    def page(self,task_id,query="",offset=0,limit=100,conditions=None):
        self.store.get_task(task_id)
        if type(offset) is not int or not 0<=offset<2**63 or type(limit) is not int or not 1<=limit<=100:
            raise ValidationError("无效的目录搜索或分页参数")
        with self.store.connection() as db:
            db.execute("BEGIN")
            base,parameters=self._matching(db, task_id, query, conditions)
            total=db.execute("SELECT count(*) FROM task_products WHERE task_id=?",(task_id,)).fetchone()[0]
            selected_ids=[row[0] for row in db.execute(
                "SELECT product_id FROM task_products WHERE task_id=? AND selected=1 ORDER BY product_id",(task_id,))]
            matched=db.execute("SELECT count(*) "+base,parameters).fetchone()[0]
            rows=db.execute("""SELECT p.id,p.path,p.size,p.mtime_ns,p.indexed_at,
                p.availability,p.availability_checked_at,p.availability_detail,
                json_remove(p.metadata,'$.raw_metadata','$.label_metadata.raw_label','$.label_metadata.pds4','$.embedded_label','$.raster_metadata.wkt','$.camera_diagnostic.raw_pvl','$.camera_diagnostic.log_tail','$.camera_sampling.trace','$.camera_sampling.isis.raw_pvl','$.camera_sampling.isis.log_tail','$.camera_sampling.isis.points','$.camera_sampling.asp.log_tail','$.camera_sampling.asp.points') AS metadata,tp.selected """+base+" ORDER BY p.path LIMIT ? OFFSET ?",parameters+[limit,offset]).fetchall()
        items=[]
        for row in rows:
            item=dict(row);item["metadata"]=json.loads(item["metadata"]);item["selected"]=bool(item["selected"]);items.append(item)
        from .production import identify_products
        identify_products(self.store.data_dir,task_id,items)
        return {"items":items,"total":total,"selected":len(selected_ids),"selection_key":fingerprint(selected_ids),
                "matched":matched,"offset":offset,"limit":limit,
                "has_more":offset+len(items)<matched}

    def unlink(self, task_id, ids, *, require_selected=False):
        if type(require_selected) is not bool:
            raise ValidationError("移除范围无效")
        if (not isinstance(ids, list) or not 1 <= len(ids) <= 20000
                or not all(isinstance(k, str) and 0 < len(k) <= 64 for k in ids) or len(set(ids)) != len(ids)):
            raise ValidationError("请明确选择要从本任务移除的输入，单次最多 20000 项")
        with self.lock, self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            task = self.store._active_task(db, task_id)
            if not task:
                raise KeyError("任务不存在")
            if require_selected:
                selected={row[0] for row in db.execute(
                    "SELECT product_id FROM task_products WHERE task_id=? AND selected=1", (task_id,))}
                if selected != set(ids):
                    raise ValidationError("勾选已变化，请核对后重新移除。本次未移除任何输入")
            if (task.get("reference_dem") or {}).get("product_id") in ids:
                raise ValidationError("包含已绑定的参考 DEM，请先取消勾选该文件或解除绑定并保存任务")
            stamp = now()
            for key in ids:
                db.execute("""INSERT INTO catalog_removals SELECT task_id,product_id,?,selected
                              FROM task_products WHERE task_id=? AND product_id=?""", (stamp,task_id,key))
                if not db.execute("DELETE FROM task_products WHERE task_id=? AND product_id=?", (task_id,key)).rowcount:
                    raise ValidationError("任务输入已变化，请刷新后重新选择。本次未移除任何输入")
        return {"removed":len(ids)}

    def select_one(self,task_id,product_id,selected):
        if not isinstance(product_id,str) or type(selected) is not bool:
            raise ValidationError("无效的产品选择")
        self.store.get_task(task_id)
        with self.store.connection() as db:
            cursor=db.execute("UPDATE task_products SET selected=? WHERE task_id=? AND product_id=?",(int(selected),task_id,product_id))
            if not cursor.rowcount:raise ValidationError("产品不属于当前任务")
        return {"updated":True}

    def detail(self,task_id,product_id):
        self.store.get_task(task_id)
        with self.store.connection() as db:
            row=db.execute("""SELECT p.*,tp.selected FROM products p JOIN task_products tp ON p.id=tp.product_id
                WHERE tp.task_id=? AND p.id=?""",(task_id,product_id)).fetchone()
        if row is None:raise KeyError("产品不属于此任务")
        item=dict(row);item["metadata"]=json.loads(item["metadata"]);item["selected"]=bool(item["selected"])
        from .production import identify_products
        identify_products(self.store.data_dir,task_id,[item])
        item["notice"]="显示索引时保存的元数据及检查记录；当前没有读取影像像元或计算内容校验。"
        return item

    def check(self,task_id,ids):
        self.store.get_task(task_id)
        if not isinstance(ids,list) or len(ids)>100 or any(not isinstance(i,str) for i in ids):
            raise ValidationError("一次最多检查 100 个本任务产品")
        ids=list(dict.fromkeys(ids))
        references=[]
        with self.store.connection() as db:
            for product_id in ids:
                row=db.execute("""SELECT p.id,p.path,p.size,p.mtime_ns,p.metadata_signature,
                    json_extract(p.metadata,'$.raster_metadata.file_version') AS raster_version FROM products p
                    JOIN task_products tp ON p.id=tp.product_id WHERE tp.task_id=? AND p.id=?""",(task_id,product_id)).fetchone()
                if row is None:raise KeyError("产品不属于此任务")
                references.append(dict(row))
        results=[];started=time.monotonic()
        for reference in references:
            if time.monotonic()-started>5:break
            check=inspect_reference(reference,include_metadata=True)
            with self.store.connection() as db:
                cursor=db.execute("""UPDATE products SET availability=?,availability_checked_at=?,availability_detail=?
                    WHERE id=? AND size=? AND mtime_ns=? AND metadata_signature=?
                    AND json_extract(metadata,'$.raster_metadata.file_version') IS ?""",
                    (check["status"],check["checked_at"],check["detail"],reference["id"],reference["size"],reference["mtime_ns"],
                     reference["metadata_signature"],reference["raster_version"]))
            results.append({"id":reference["id"],**check,"recorded":bool(cursor.rowcount)})
        return {"results":results,"checked":len(results),"requested":len(ids),"truncated":len(results)<len(ids),
                "note":"只检查属性及伴随文件签名，不读取影像内容。记录代表检查时状态。"}

    def read_label(self,task_id,product_id):
        product=self.detail(task_id,product_id)
        checked=inspect_reference(product,include_metadata=True)
        if checked['status']!='attributes_match':
            raise ValidationError('输入或伴随文件与索引不一致，请先重新导入，再读取标签：'+checked['detail'])
        xml = indexed_xml(product['path'],product['metadata_signature'])
        before=metadata_signature(product['path'],True,xml)
        try:label=Observation(xml).label(product['path'],verified_link=True) if xml else read_label(product['path'])
        except OSError as exc:raise ValidationError('无法读取标签：'+str(exc)) from exc
        if metadata_signature(product['path'],True,xml)!=before or inspect_reference(product)['status']!='attributes_match':
            raise ValidationError('读取过程中输入或标签发生变化，未更新索引，请重新导入')
        updated=merge_label(product['metadata'],label,product['path'])
        old_json=json.dumps(product['metadata'],ensure_ascii=False)
        with self.store.connection() as db:
            # JSON 等值比较不依赖原始序列化空格；防止并发导入覆盖新索引。
            cursor=db.execute("""UPDATE products SET metadata=?,metadata_signature=?,indexed_at=?,
                availability='not_checked',availability_checked_at=NULL,availability_detail=NULL
                WHERE id=? AND size=? AND mtime_ns=? AND metadata_signature=? AND json(metadata)=json(?)""",
                (json.dumps(updated,ensure_ascii=False),before,now(),product_id,product['size'],product['mtime_ns'],product['metadata_signature'],old_json))
            if not cursor.rowcount:raise ValidationError('产品索引并发变化，未覆盖新记录，请重试')
        return self.detail(task_id,product_id)

    @serialized_diagnostic
    def inspect_raster(self,task_id,product_id,prefix,*,_diagnostic_fd=None):
        from .raster_metadata import RasterReadError,probe_raster,assess_header
        product=self.detail(task_id,product_id)
        if Path(product['path']).suffix.lower() not in ('.tif','.tiff'):raise ValidationError('当前空间信息检查只支持 GeoTIFF')
        check=inspect_reference(product,include_metadata=True)
        if check['status']!='attributes_match':
            self.check(task_id,[product_id])
            raise ValidationError('输入与索引不一致，请重新导入：'+check['detail'])
        path=Path(product["path"])
        try:
            if path.is_symlink():
                raise ValidationError('栅格文件位置已变化，请重新导入')
            version=raster_file_version(path.lstat())
        except OSError as exc:
            raise ValidationError('栅格文件不可访问，请重新导入') from exc
        metadata=product['metadata'].copy()
        error=None
        try:
            header=probe_raster(product['path'],prefix,lock_fd=_diagnostic_fd)
        except ValidationError as exc:
            error=exc
            previous=metadata.get("raster_failure") or {}
            read=isinstance(exc,RasterReadError)
            # 同一文件本次检查工具失效时，不应据此解除此前明确的读取阻塞。
            prior=bool(previous.get("read_error") and "check_incomplete" in previous)
            detail=("上次无法打开该栅格。本次复查未完成。 " if prior and not read else "")+str(exc)
            metadata["raster_failure"]=dict(checked_at=now(),detail=detail[:600],
                                            read_error=read or prior,check_incomplete=not read)
        else:
            metadata["raster_metadata"]=header|assess_header(header)|{
                'workbench_role': header.get('workbench_role', ''),
                'checked_at':now(),'source_python':str(Path(prefix)/'bin/python'),'file_version':version}
            metadata.pop('raster_failure',None)
        # 失败和成功必须同样校验原文件及登记版本，避免旧请求把新文件标成坏片。
        check=inspect_reference(product,include_metadata=True)
        try:
            unchanged=version==raster_file_version(path.lstat())
        except OSError:
            unchanged=False
        if check['status']!='attributes_match' or not unchanged:
            self.check(task_id,[product_id])
            raise ValidationError('检查过程中输入发生变化，未保存结果，请重新导入')
        with self.store.connection() as db:
            cursor=db.execute('''UPDATE products SET metadata=? WHERE id=? AND size=? AND mtime_ns=?
                AND metadata_signature=? AND json(metadata)=json(?)''',
                (json.dumps(metadata,ensure_ascii=False),product_id,product['size'],product['mtime_ns'],
                 product['metadata_signature'],json.dumps(product['metadata'],ensure_ascii=False)))
            if not cursor.rowcount:raise ValidationError('索引并发变化，未覆盖新记录，请重试')
        if product['availability'] not in ('not_checked','attributes_match'):
            self.check(task_id,[product_id])
        if error is not None:raise error
        return self.detail(task_id,product_id)

    def camera_versions(self, task_id, product_id):
        """仅取同一任务中的已检查产品，同一区域不同时间的观测不能混算。"""
        from .camera_trace import compare

        base = self.detail(task_id, product_id)
        sample = base["metadata"].get("camera_sampling", {})
        fields = sample.get("label_fields", {})
        if not sample.get("trace",{}).get("grid_id"):
            raise ValidationError("请为当前影像重新执行「相机多点检查」，取得姿轨表记录")
        def fresh(item, report):
            return (item["size"]==report.get("input_size") and item["mtime_ns"]==report.get("input_mtime_ns")
                    and inspect_reference(item, include_metadata=True)["status"]=="attributes_match")

        if not fresh(base, sample):
            raise ValidationError("此影像或关联标签已变化，请重新导入并检查相机")
        results, stale = [], 0
        with self.store.connection() as db:
            rows = db.execute("""
                SELECT p.* FROM products p JOIN task_products tp ON p.id=tp.product_id
                 WHERE tp.task_id=? AND p.id<>?
                   AND json_extract(p.metadata, '$.camera_sampling.label_fields.observed_at')=?
                   AND json_extract(p.metadata, '$.camera_sampling.label_fields.instrument')=?
                 ORDER BY p.path
                """,(task_id,product_id,fields.get("observed_at"),fields.get("instrument")))
            for row in rows:
                other = dict(row)
                other["metadata"] = json.loads(other["metadata"])
                report = other["metadata"]["camera_sampling"]
                match = compare(sample,report)
                if match is not None:
                    if not fresh(other, report):
                        stale += 1
                    else:
                        results.append(dict(match,path=other["path"],id=other["id"]))
        return {"records":results, "stale":stale, "sample_id":sample["id"]}

    @serialized_diagnostic
    def camera_diagnostic(self,task_id,product_id,environment,*,sampling=False,_diagnostic_fd=None):
        if sampling:
            from .camera_sampling import diagnose
        else:
            from .camera_diagnostic import diagnose
        from .archive_files import attrs
        product=self.detail(task_id,product_id)
        check=inspect_reference(product,include_metadata=True)
        if check['status']!='attributes_match':raise ValidationError('输入与索引不一致，请重新导入：'+check['detail'])
        xml = linked_xml(product['path'],product['metadata_signature'])
        before=metadata_signature(product['path'],True,xml)
        identity=attrs(Path(product['path']).stat())
        data=next(item['path'] for item in environment['auxiliary'] if item['name']=='ISISDATA')
        report=diagnose(product['path'],environment['selected_prefix'],data,lock_fd=_diagnostic_fd)
        if (inspect_reference(product,include_metadata=True)['status']!='attributes_match'
                or metadata_signature(product['path'],True,xml)!=before or attrs(Path(product['path']).stat())!=identity):
            raise ValidationError('诊断过程中输入/标签变化，未保存结果')
        return self._save_camera_report(product,report,environment,before,task_id,sampling=sampling)

    def _save_camera_report(self,product,report,environment,signature,task_id,*,sampling=False):
        report=dict(report);source_label=report.pop('source_label');report['input_size']=product['size'];report['input_mtime_ns']=product['mtime_ns']
        report['packages']=environment['packages']
        report['camera_model_packages']=environment.get('camera_model_packages',[])
        key='camera_sampling' if sampling else 'camera_diagnostic'
        metadata=merge_label(product['metadata'],source_label,product['path'])|{key:report}
        with self.store.connection() as db:
            cursor=db.execute('''UPDATE products SET metadata=?,metadata_signature=? WHERE id=? AND size=? AND mtime_ns=?
                AND metadata_signature=? AND json(metadata)=json(?)''',
                (json.dumps(metadata,ensure_ascii=False),signature,product['id'],product['size'],product['mtime_ns'],product['metadata_signature'],json.dumps(product['metadata'],ensure_ascii=False)))
            if not cursor.rowcount:raise ValidationError('索引并发变化，未覆盖新记录，请重试')
        return self.detail(task_id,product['id'])

    def publish_camera_repair(self,repair,report,environment):
        product=self.detail(repair['task_id'],repair['product_id'])
        current=product['metadata'].get('camera_diagnostic',{})
        if (current.get('id') or current.get('checked_at'))!=repair['diagnostic_id']:
            raise ValidationError('产品已有新的诊断记录，未覆盖；修复验证报告保留在补充日志目录')
        if (product['size'],product['mtime_ns'],product['metadata_signature'])!=(repair['size'],repair['mtime_ns'],repair['metadata_signature']) or inspect_reference(product,True)['status']!='attributes_match':
            raise ValidationError('产品索引或输入已变化，未覆盖；修复验证报告保留在补充日志目录')
        return self._save_camera_report(product,report,environment,product['metadata_signature'],repair['task_id'])

    def footprints(self,task_id,search_id=None):
        """优先显示本地几何。同景检索只作为地图参考，不写回产品或进入生产。"""
        self.store.get_task(task_id)
        if search_id is not None and (not isinstance(search_id,str) or len(search_id)>128):
            raise ValidationError("无效的检索编号")
        from .stereo_pairs import local_scene, supplement_outlines
        results, pending = [], {}
        with self.store.connection() as db:
            rows=db.execute(f"""SELECT p.id,p.path,p.size,p.mtime_ns,p.metadata_signature,
                json_extract(p.metadata,'$.product_id') AS product_id,
                json_extract(p.metadata,'$.footprint') AS footprint,
                json_extract(p.metadata,'$.observed_at') AS observed_at,
                json_extract(p.metadata,'$.instrument') AS instrument,
                json_extract(p.metadata,'$.target') AS target,
                {_WINDOW_SQL} AS alpha_window,
                json_array_length(p.metadata,'$.label_conflicts') AS conflicts FROM products p
                JOIN task_products tp ON p.id=tp.product_id WHERE tp.task_id=? AND tp.selected=1
                ORDER BY p.path""",(task_id,))
            for row in rows:
                if row["footprint"]:
                    results.append(dict(id=row["id"],selected=True,metadata=dict(product_id=row["product_id"],
                        footprint=json.loads(row["footprint"]),footprint_source="local")))
                    if len(results)==200:
                        return results
                elif self.searches and not row["alpha_window"] and (scene:=local_scene(row)):
                    pending.setdefault(scene,[]).append(row)
        if pending:
            results.extend(supplement_outlines(self.searches,task_id,search_id,pending,200-len(results)))
        return results

    def export_csv(self, task_id, *, expected_key=None):
        task=self.store.get_task(task_id)
        stream=io.StringIO(newline="")
        fields=["task","mission","instrument","product_id","level","observed_at","resolution_m",
                "target","samples","lines","bands","coverage","source_url","local_path","checksum_status","metadata_status","label_source","label_sha256","label_conflicts","availability","availability_checked_at",
                "label_format","logical_identifier","version_id","processing_level","stop_time","orbit_number",
                "incidence_deg","emission_deg","phase_deg","solar_azimuth_deg","spacecraft_azimuth_deg",
                "center_latitude","center_longitude",
                "sub_spacecraft_latitude","sub_spacecraft_longitude","sub_solar_latitude","sub_solar_longitude",
                "spacecraft_altitude_m","target_center_distance_m","footprint_geojson"]
        writer=csv.DictWriter(stream,fieldnames=fields)
        writer.writeheader()
        def safe(value):
            # 避免产品名称或外部元数据在电子表格中被解释为公式。
            if type(value) in (int,float):
                return value
            value=str(value) if value is not None else ""
            return "'"+value if value.lstrip().startswith(("=","+","-","@")) else value
        products=[p for p in self.list(task_id) if p["selected"]]
        if expected_key is not None and expected_key!=fingerprint(sorted(p["id"] for p in products)):
            raise ConflictError("本地勾选已变化，请刷新列表并核对后重新导出")
        for product in products:
            m=product["metadata"]
            row={key:m.get(key,"") for key in fields}
            row.update(task=task["name"],local_path=product["path"],coverage="not_computed",
                       label_format=m.get('label_metadata',{}).get('format',''),
                       footprint_geojson=json.dumps(m["footprint"],separators=(',',':')) if m.get("footprint") else '',
                       label_source=m.get('label_metadata',{}).get('source_path',''),label_sha256=m.get('label_metadata',{}).get('sha256',''),label_conflicts=','.join(m.get('label_conflicts',[])),
                       availability=product["availability"],availability_checked_at=product["availability_checked_at"])
            writer.writerow({k:safe(v) for k,v in row.items()})
        return ("\ufeff"+stream.getvalue()).encode("utf-8")
