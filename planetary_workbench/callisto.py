"""木卫四数据任务。隔离任务库、清单、断点和引用，复用现有传输进程。"""

import hashlib
import json
import os
import re
import threading
import uuid
from functools import cached_property
from pathlib import Path

from . import archive_files as archive
from . import callisto_catalog as source
from .domain import ConflictError, ValidationError
from .store import TaskStore, now
from .transfers import TransferManager


def _require(payload, *keys):
    if not isinstance(payload, dict) or payload.keys() != set(keys):
        raise ValidationError("木卫四任务参数不完整或含不支持的字段")


def _download_options(payload, *keys, require_network=False):
    if isinstance(payload, dict) and "network" in payload:
        _require(payload, *keys, "network")
        if payload["network"] not in ("direct", "system"):
            raise ValidationError("下载线路只能选择直连或跟随系统")
        return {"network": payload["network"]}
    if require_network:
        raise ValidationError("请选择要切换的下载线路")
    _require(payload, *keys)
    # 旧客户端创建批次时仍按系统设置下载。继续时沿用已保存的线路。
    return {}


def _task_row(task):
    return dict(body_id="Callisto", **{k: task[k] for k in ("id", "name", "goal", "created_at", "updated_at")})


def _inspect_local(path, requested):
    """只读登记单个文件。手动指定类别不等于通过核验或声明高程基准。"""
    suffix = path.suffix.lower()
    allowed = {".img": ("ssi",), ".zip": ("figshare",),
               ".tif": ("mosaic", "dem"), ".tiff": ("mosaic", "dem"), ".cub": ("mosaic", "dem")}
    if suffix not in allowed or requested != "auto" and requested not in allowed[suffix]:
        raise ValidationError("请选择匹配类别的 IMG、GeoTIFF、CUB 或 ZIP 文件")
    kind = requested if requested != "auto" else (allowed[suffix][0] if suffix in (".img", ".zip") else "unknown")
    scene = file_id = None
    note = "仅登记文件，尚未核实天体、配准及高程基准"
    with archive.directory(path.parent) as parent:
        first = archive.regular_stat(parent, path.name)
        if first is None or first.st_size == 0:
            raise ValidationError("本地文件不存在或为空")
        with os.fdopen(os.open(path.name, archive.READ_FLAGS, dir_fd=parent), "rb") as stream:
            if archive.attrs(os.fstat(stream.fileno())) != archive.attrs(first):
                raise ConflictError("登记期间文件已变化，请重新选择")
            if kind == "ssi":
                scene, clock, note = source.inspect_vicar(stream, first.st_size)
                # 文件名跨卷重复，必须用标签时钟定位具体分段。
                if clock:
                    file_id = next(f["id"] for f in source.files_for([scene]) if f["clock"] == clock)
                note += "，已核对标签，未核验原始文件摘要"
            elif kind == "figshare":
                if stream.read(4) != b"PK\x03\x04" or first.st_size < 30:
                    raise ValidationError("文件缺少 ZIP 数据头")
                note = "外部 ZIP 数据包，未解压，内容和高程基准待核验"
            else:
                head = stream.read(65536)
                archive.validate_header("input.cub" if suffix == ".cub" else "input.tif", head)
                if suffix == ".cub":
                    body = re.search(rb"""\bTargetName\s*=\s*["']?([a-z0-9_-]+)""", head, re.I)
                    if body and body[1].upper() != b"CALLISTO":
                        raise ValidationError("CUB 标签声明的目标天体与木卫四不符")
                elif first.st_size == source.USGS_SIZE:
                    stream.seek(0)
                    if hashlib.file_digest(stream, "sha256").hexdigest() == source.USGS_SHA256:
                        if kind == "dem":
                            raise ValidationError("该文件是 USGS 全球影像镶嵌图，不能登记为 DEM")
                        kind, scene = "mosaic", "usgs"
                        file_id = source.files_for(["usgs"])[0]["id"]
                        note = "已核对 USGS 文件摘要。全球影像镶嵌图，未证实地形正射校正"
            attrs = archive.attrs(first)
            last = archive.regular_stat(parent, path.name)
            if not last or archive.attrs(last) != attrs or archive.attrs(os.fstat(stream.fileno())) != attrs:
                raise ConflictError("登记期间文件已变化，请重新选择")
    return dict(id=str(uuid.uuid4()), path=str(path), filename=path.name, kind=kind, scene_id=scene,
                file_id=file_id, size=first.st_size, attrs=attrs, registered_at=now(), note=note,
                status="verified" if scene == "usgs" else "unverified")


def _availability(row):
    expected = row.pop("attrs")
    path = Path(row["path"])
    try:
        if path.resolve(strict=True) != path or archive.attrs(path.stat()) != expected:
            row.update(status="changed", note="文件已变化，请重新核对")
    except (OSError, RuntimeError):
        row.update(status="missing", note="文件不可见，请核对路径或挂载目录")
    return row


class Callisto:
    def __init__(self, data_dir):
        self.root = Path(data_dir) / "callisto"
        self._lock = threading.Lock()

    @cached_property
    def tasks(self):
        return TaskStore(self.root)

    @cached_property
    def transfers(self):
        manager = TransferManager(self, tasks=self.tasks)
        with manager.store.connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS download_manifests (
                    id TEXT PRIMARY KEY, task_id TEXT NOT NULL, search_id TEXT NOT NULL,
                    created_at TEXT NOT NULL, document TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS callisto_inputs (
                    task_id TEXT NOT NULL, path TEXT NOT NULL, document TEXT NOT NULL,
                    PRIMARY KEY(task_id, path));
            """)
        return manager

    def get(self, task_id, search_id, manifest_id):
        """TransferManager 的清单接口。目录版号替代在线检索标识。"""
        if not isinstance(manifest_id, str):
            raise ValidationError("请选择已保存的木卫四清单")
        with self.transfers.store.connection() as db:
            row = db.execute("SELECT document FROM download_manifests WHERE task_id=? AND search_id=? AND id=?",
                             (task_id, search_id, manifest_id)).fetchone()
        if row is None:
            raise KeyError(manifest_id)
        doc = json.loads(row[0])
        if (doc.get("task_id"), doc.get("search_id"), doc.get("id")) != (task_id, search_id, manifest_id):
            raise ValidationError("木卫四清单与任务不符")
        source.verified_files(doc, None)
        return doc

    def _save(self, task_id, ids):
        files = source.files_for(ids)
        uid, stamp = str(uuid.uuid4()), now()
        doc = dict(id=uid, task_id=task_id, search_id=source.VERSION, created_at=stamp, target="Callisto",
                   purpose=source.PURPOSE, schema_version=1, catalog_version=source.VERSION,
                   ids=ids, files=files, file_count=len(files))
        with self.transfers.store.connection() as db:
            db.execute("INSERT INTO download_manifests VALUES (?,?,?,?,?)",
                       (uid, task_id, source.VERSION, stamp, json.dumps(doc)))

    def _remove(self, task_id, manifest_id):
        with self.transfers.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM download_jobs WHERE task_id=? AND manifest_id=?",
                          (task_id, manifest_id)).fetchone():
                raise ConflictError("此清单已创建传输批次，需保留用于恢复和核对")
            if not db.execute("DELETE FROM download_manifests WHERE task_id=? AND id=?",
                              (task_id, manifest_id)).rowcount:
                raise KeyError(manifest_id)

    def _register(self, task_id, payload):
        _require(payload, "path", "kind")
        path = Path(archive.target_path(payload["path"]))
        try:
            row = _inspect_local(path, payload["kind"])
        except OSError as exc:
            raise ValidationError("无法读取本地文件，请检查路径、符号链接和访问权限") from exc
        with self.transfers.store.connection() as db:
            db.execute("INSERT OR REPLACE INTO callisto_inputs VALUES (?,?,?)",
                       (task_id, str(path), json.dumps(row, ensure_ascii=False)))

    def detail(self, task_id):
        task = _task_row(self.tasks.get_task(task_id))
        # 完成文件直接从传输记录投影，不依赖应用窗口是否存活或事后轮询。
        self.transfers.reconcile()
        store = self.transfers.store
        with store.connection() as db:
            db.execute("BEGIN")
            manifests = [json.loads(r[0]) for r in db.execute(
                "SELECT document FROM download_manifests WHERE task_id=? ORDER BY created_at DESC", (task_id,))]
            local = {r[0]: json.loads(r[1]) for r in db.execute(
                "SELECT path,document FROM callisto_inputs WHERE task_id=?", (task_id,))}
            jobs = [dict(r) for r in db.execute(
                "SELECT * FROM download_jobs WHERE task_id=? ORDER BY created_at DESC", (task_id,))]
            for job in jobs:
                job["files"] = store.entries(db, job["id"])
                job["live_controls"] = job["status"] == "running" and store.live(db, job["id"])
        by_file = {f["id"]: f for doc in manifests for f in doc["files"]}
        for job in jobs:
            for state in job["files"]:
                file = by_file.get(state["id"])
                if not file:
                    continue
                state["scene_id"] = file["scene_id"]
                if (state["status"] != "completed" or not state.get("sha256") or not state.get("file_attrs")
                        or state.get("verification") in (None, "failed", "not_checked")):
                    continue
                path = str(Path(job["target_directory"]) / file["relative_path"])
                if path in local and local[path]["registered_at"] >= state["checked_at"]:
                    continue
                local[path] = dict(id=job["id"] + ":" + file["id"], path=path, filename=file["filename"],
                                   file_id=file["id"], scene_id=file["scene_id"], attrs=state["file_attrs"],
                                   size=state["total_bytes"], registered_at=state["checked_at"], status="verified",
                                   kind="mosaic" if file["scene_id"] == "usgs" else
                                        "label" if file["role"] == "label" else file.get("instrument", "ssi"),
                                   note="已核对归档文件和本地摘要，未评估科学质量")
            self.transfers._progress(job, job["files"])
        records = sorted(local.values(), key=lambda r: r["registered_at"], reverse=True)
        default = jobs[0]["target_directory"] if jobs else str(Path.home() / "Downloads")
        return dict(task, manifests=manifests, downloads=jobs, default_directory=default,
                    local=[_availability(r) for r in records])

    def dispatch(self, method, parts, payload=None):
        if method == "GET":
            if parts == ["catalog"]:
                return source.catalog()
            if parts == ["observations"]:
                return source.observations.catalog()
            if parts == ["pairs"]:
                return source.observations.pairs()
            if parts == ["tasks"]:
                return [_task_row(task) for task in self.tasks.list_tasks()]
            if len(parts) == 2 and parts[0] == "tasks":
                return self.detail(parts[1])
            raise KeyError("木卫四接口不存在")
        if method != "POST" or not parts or parts[0] != "tasks":
            raise ValidationError("不支持此木卫四操作")
        if len(parts) == 1:
            _require(payload, "name")
            return self.detail(self.tasks.create_task(payload)["id"])
        task_id, action = parts[1], parts[2:]
        self.tasks.get_task(task_id)
        if action == ["manifests"]:
            _require(payload, "ids")
            self._save(task_id, payload["ids"])
        elif len(action) == 3 and action[0] == "manifests" and action[2] == "remove":
            _require(payload)
            with self._lock:
                self._remove(task_id, action[1])
        elif action == ["downloads"]:
            options = _download_options(payload, "manifest_id", "target_directory", "confirm")
            if payload["confirm"] is not True:
                raise ValidationError("请核对木卫四清单和目标目录后确认下载")
            directory = archive.target_path(payload["target_directory"])
            with self._lock:
                self.transfers.start(task_id, dict(manifest_id=payload["manifest_id"],
                                                  search_id=source.VERSION, target_directory=directory, **options))
        elif (len(action) == 3 and action[0] == "downloads" and
              action[2] in ("pause", "resume", "retry", "cancel", "switch-network")):
            options = {}
            if action[2] in ("resume", "retry", "switch-network"):
                options = _download_options(payload, require_network=action[2] == "switch-network")
            else:
                _require(payload)
            # 先按任务确认批次归属，避免让任意输入进入传输锁目录。
            with self.transfers.store.connection() as db:
                self.transfers.store.row(db, task_id, action[1])
            self.transfers.action(task_id, action[1], action[2], **options)
        elif action == ["local"]:
            self._register(task_id, payload)
        else:
            raise ValidationError("不支持此木卫四操作")
        return self.detail(task_id)
