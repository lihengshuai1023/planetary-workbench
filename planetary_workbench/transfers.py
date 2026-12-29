"""已保存下载清单的执行记录。独立于选择、科学输入目录和文件审计。"""

import fcntl
import hashlib
import json
import sqlite3
import subprocess
import sys
import threading
import uuid
from contextlib import ExitStack, contextmanager
from pathlib import Path

from .archive_files import attrs, checkpoint_files, strong_etag, target_path, verified_files
from .domain import ConflictError, ValidationError
from .download_tuning import ENGINE as SMART_ENGINE
from .store import now

ACTIVE = ("queued", "running")
RECOVERABLE = ("paused", "cancelled", "failed", "interrupted")


def plan_digest(document, destination, ids):
    content = json.dumps(
        [document, destination, ids], sort_keys=True, separators=(",", ":"), allow_nan=False
    )
    return hashlib.sha256(content.encode()).hexdigest()


def _budget(db, task_id, search_id, manifest_id):
    from .selection_budget import for_manifest
    return for_manifest(db, task_id, search_id, manifest_id)


def _authorize(budget, ids, confirmation):
    if budget:
        return budget.confirm(ids, confirmation)
    if confirmation is not None:
        raise ConflictError("预算确认与当前下载清单不匹配，请重新核对")
    return {}


def _pin_size(file, check):
    """后查到的 HEAD 大小约束本批下载，不能放宽原清单或旧断点的校验条件。"""
    if not check:
        return
    size, tag = check["bytes"], check.get("etag")
    if type(size) is not int or not 0 < size < 2**63 or file.get("bytes") not in (None, size):
        raise ConflictError("核对的远端大小与原清单或断点不符，请重新准备下载")
    file["bytes"] = size
    if strong_etag(tag):
        if strong_etag(file.get("etag")) and file["etag"] != tag:
            raise ConflictError("核对的远端版本与原清单或断点不符，请重新准备下载")
        file["etag"] = tag


class TransferStore:
    def __init__(self, data_dir):
        self.root = Path(data_dir).resolve()
        self.path = self.root / "search.sqlite3"

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def initialize(self):
        with self.connection() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS download_jobs (
                id TEXT PRIMARY KEY, task_id TEXT NOT NULL, search_id TEXT NOT NULL,
                manifest_id TEXT NOT NULL, target_directory TEXT NOT NULL, plan_sha256 TEXT NOT NULL,
                status TEXT NOT NULL, request TEXT, mode TEXT NOT NULL, attempts INTEGER NOT NULL,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL, error TEXT);
            CREATE INDEX IF NOT EXISTS download_task_time ON download_jobs(task_id,created_at DESC);
            CREATE TABLE IF NOT EXISTS download_files (
                job_id TEXT NOT NULL, position INTEGER NOT NULL, file_id TEXT NOT NULL,
                state TEXT NOT NULL, PRIMARY KEY(job_id,file_id), UNIQUE(job_id,position));
            CREATE INDEX IF NOT EXISTS download_file_source ON download_files(file_id);
            CREATE TABLE IF NOT EXISTS download_live (
                job_id TEXT PRIMARY KEY, retry_pending INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS download_profiles (
                route TEXT NOT NULL, slots INTEGER NOT NULL, bps REAL NOT NULL, sampled_at REAL NOT NULL,
                PRIMARY KEY(route,slots));
            """)

    @staticmethod
    def row(db, task_id, job_id):
        row = db.execute(
            "SELECT * FROM download_jobs WHERE id=? AND task_id=?", (job_id, task_id)
        ).fetchone()
        if row is None:
            raise KeyError("下载记录不存在")
        return dict(row)

    @staticmethod
    def entries(db, job_id):
        return [
            json.loads(row[0])
            for row in db.execute(
                "SELECT state FROM download_files WHERE job_id=? ORDER BY position", (job_id,)
            )
        ]

    def previous_file(self, job, file):
        """同一下载目录、同一来源的最近成功记录。其他文件失败不影响该项。"""
        with self.connection() as db:
            row = db.execute(
                """SELECT f.state FROM download_files f JOIN download_jobs j ON j.id=f.job_id
                   WHERE f.file_id=? AND j.target_directory=? AND j.id<>?
                     AND json_extract(f.state,'$.status')='completed'
                   ORDER BY coalesce(json_extract(f.state,'$.checked_at'),j.created_at) DESC,
                            j.created_at DESC,j.rowid DESC LIMIT 1""",
                (file["id"], job["target_directory"], job["id"]),
            ).fetchone()
        if row is None:
            return None
        previous = json.loads(row[0])
        # 文件 ID 是归档 URL 的 SHA-256。名称及路径另行核对，不按同名或相同大小认领。
        if not previous.get("sha256") or any(
            previous.get(key) != file[key] for key in ("id", "url", "relative_path", "filename")
        ):
            raise ValidationError("同名文件与历史来源记录不符，未复用或覆盖")
        return previous

    def checkpoint(self, job_id, state):
        state["updated_at"] = now()
        with self.connection() as db:
            changed = db.execute(
                "UPDATE download_files SET state=? WHERE job_id=? AND file_id=?",
                (json.dumps(state, allow_nan=False), job_id, state["id"]),
            ).rowcount
            if not changed:
                raise RuntimeError("下载文件记录缺失")
            db.execute("UPDATE download_jobs SET updated_at=? WHERE id=?", (state["updated_at"], job_id))

    def take_retries(self, job_id, *, closing=False):
        """Only the current worker may drain the queue. Close it atomically with the last check."""
        with self.connection() as db:
            if not closing and not db.execute(
                "SELECT 1 FROM download_live WHERE job_id=? AND retry_pending=1", (job_id,)
            ).fetchone():
                return []
            db.execute("BEGIN IMMEDIATE")
            if db.execute("UPDATE download_live SET retry_pending=0 WHERE job_id=? AND retry_pending=1",
                          (job_id,)).rowcount:
                return [r[0] for r in db.execute(
                    """SELECT file_id FROM download_files WHERE job_id=?
                       AND json_extract(state,'$.status')='retry_queued' ORDER BY position""", (job_id,))]
            if closing:
                db.execute("DELETE FROM download_live WHERE job_id=?", (job_id,))
            return []

    @staticmethod
    def set_network(db, job_id, network):
        db.execute("""UPDATE download_files SET state=json_remove(
            json_set(state,'$.network',?), '$.network_device') WHERE job_id=?""", (network, job_id))

    @staticmethod
    def live(db, job_id):
        return bool(db.execute("SELECT 1 FROM download_live WHERE job_id=?", (job_id,)).fetchone())

    def finish(self, job_id, status, error=None, *, allow_switch=False):
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT request FROM download_jobs WHERE id=? AND status IN ('queued','running')", (job_id,)
            ).fetchone()
            if not row:
                return
            db.execute("DELETE FROM download_live WHERE job_id=?", (job_id,))
            switch = row[0] in ("switch:system", "switch:direct")
            if row[0] and status != "completed":
                status = "cancelled" if row[0] == "cancel" else "paused"
            if status != "completed":
                db.execute(
                    """UPDATE download_files SET state=json_set(state,'$.status',?,'$.updated_at',?)
                              WHERE job_id=? AND json_extract(state,'$.status') IN
                              ('checking','downloading','publishing','retry_queued','reconnecting')""",
                    (status, now(), job_id),
                )
            # Keep the same worker lock across an explicit route change. A crash or
            # a later pause/cancel must never cause an unattended restart.
            if switch and allow_switch and status == "paused":
                self.set_network(db, job_id, row[0].split(":")[1])
                db.execute("""UPDATE download_jobs SET status='queued',request=NULL,error=NULL,
                              attempts=attempts+1,updated_at=? WHERE id=?""", (now(), job_id))
                return True
            db.execute(
                """UPDATE download_jobs SET status=?, updated_at=?, error=?, request=NULL
                          WHERE id=? AND status IN ('queued','running')""",
                (status, now(), error, job_id),
            )

    def frozen(self, job_id):
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            job = db.execute(
                "SELECT * FROM download_jobs WHERE id=? AND status='queued'", (job_id,)
            ).fetchone()
            if job is None:
                raise ValidationError("下载未处于可执行状态")
            row = db.execute(
                "SELECT document FROM download_manifests WHERE id=? AND task_id=? AND search_id=?",
                (job["manifest_id"], job["task_id"], job["search_id"]),
            ).fetchone()
            if not row:
                raise ValidationError("原下载清单已不存在")
            document = json.loads(row[0])
            states = self.entries(db, job_id)
            ids = [item["id"] for item in states]
            if plan_digest(document, job["target_directory"], ids) != job["plan_sha256"]:
                raise ValidationError("清单、下载位置或文件选择与冻结记录不符")
            files = verified_files(document, ids)
            if ids != [f["id"] for f in files]:
                raise ValidationError("下载顺序与清单不符")
            for file, state in zip(files, states):
                _pin_size(file, state.get("budget_check"))
            if job["mode"] == "download":
                # A resumed batch already visits every file, including old failures.
                for state in states:
                    if state["status"] in ("failed", "retry_queued", "reconnecting", "paused",
                                           "interrupted", "cancelled"):
                        state.update(status="pending", error=None, verification="not_checked")
                        for key in ("retry_now", "reconnect_at", "reconnect_attempt"):
                            state.pop(key, None)
                        db.execute("UPDATE download_files SET state=? WHERE job_id=? AND file_id=?",
                                   (json.dumps(state, allow_nan=False), job_id, state["id"]))
                db.execute("INSERT OR REPLACE INTO download_live(job_id) VALUES(?)", (job_id,))
            db.execute("UPDATE download_jobs SET status='running',updated_at=? WHERE id=?", (now(), job_id))
        return dict(job), files, states


def smart_plan(db, job):
    """仅将当前方案专用的缺项清单交给自动登记，普通清单和旧方案不参与。"""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='smart_plans'").fetchone():
        return None
    row = db.execute("SELECT document FROM smart_plans WHERE task_id=? AND search_id=?",
                     (job["task_id"], job["search_id"])).fetchone()
    if row:
        plan = json.loads(row[0])
        if job["manifest_id"] in plan.get("manifest_ids",[plan.get("manifest_id")]):
            return plan
    return None


def stereo_plan(db,job):
    plan=smart_plan(db,job)
    return plan if plan and plan["options"]["mode"] in ("stereo","precision") else None


def pending_labels(plan,states):
    """Only the current, saved plan may name the local file. No directory search."""
    if not plan:
        return {}
    pending={item["scene"]+"C.XML":item for item in plan["items"]
             if item["local"].get("state")=="label" and not item["local"].get("available")}
    return {f["id"]:pending[f["filename"].upper()] for f in states
            if f["role"]=="label" and f["status"]=="completed" and f["filename"].upper() in pending}


def _matches_file(path, expected):
    try:
        return path.resolve(strict=True) == path and path.is_file() and attrs(path.stat()) == expected
    except (OSError, RuntimeError, ValueError):
        return False


def _registered(tasks, tid, paths, ids, *, companions=None):
    """仅核对本任务的精确路径/引用和元数据，避免按文件名认领其他目录的同名文件。"""
    from .filechecks import inspect_reference
    if not paths and not ids:
        return {}
    with tasks.connection() as db:
        records = db.execute("""
            SELECT p.id,p.path,p.size,p.mtime_ns,p.metadata_signature
            FROM products p JOIN task_products t ON t.product_id=p.id
            WHERE t.task_id=? AND (p.path IN (SELECT value FROM json_each(?))
                                   OR p.id IN (SELECT value FROM json_each(?)))
        """, (tid, json.dumps(list(paths)), json.dumps(list(ids)))).fetchall()
    if companions is not None:
        from .labels import linked_xml
        for row in records:
            label=linked_xml(row["path"],row["metadata_signature"])
            if label:
                companions[row["id"]]=label
    return {r["id"]: r["path"] for r in records
            if inspect_reference(r, include_metadata=True)["status"] == "attributes_match"}


def plan_links(plan, registered):
    main = {s for group in plan["groups"] for s in group["scenes"]}
    reserve = {s for group in plan.get("backups", []) for s in group["scenes"]} - main
    reserve -= {i["scene"] for i in plan["items"] if {"桥接", "锚定"}.intersection(i.get("roles", []))}
    pending = []
    for item in plan["items"]:
        local = item["local"]
        path = registered.get(local.get("id"))
        if not (local.get("available") and path and path == local.get("path")
                and _matches_file(Path(path), local.get("attrs"))):
            pending.append(item["scene"])
    return dict(version=plan["version"], primary=len(plan["groups"]), backups=len(plan.get("backups", [])),
                pending=pending, primary_missing=[s for s in pending if s in main],
                backup_missing=[s for s in pending if s in reserve],
                other_missing=[s for s in pending if s not in main and s not in reserve],
                linked=len(plan["items"])-len(pending), total=len(plan["items"]))


class TransferManager:
    def __init__(self, planner, *, tasks=None):
        self.planner = planner
        self.tasks = tasks if tasks is not None else planner.searches.store
        self.store = TransferStore(self.tasks.data_dir)
        self.store.initialize()

    def _directory(self, job_id):
        return self.store.root / "transfers" / str(uuid.UUID(job_id))

    @contextmanager
    def _lock(self, job_id):
        folder = self._directory(job_id)
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        # 由 worker 继承同一打开文件，桌面退出后锁仍继续有效。
        with (folder / "worker.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ConflictError("该批下载仍在执行，请稍候") from exc
            yield lock

    def reconcile(self):
        with self.store.connection() as db:
            active = db.execute(
                "SELECT id FROM download_jobs WHERE status IN ('queued','running')"
            ).fetchall()
        for row in active:
            try:
                with self._lock(row["id"]):
                    self.store.finish(row["id"], "interrupted", "下载进程已退出，可从已校验的断点恢复")
            except ConflictError:
                continue

    def _spawn(self, job_id, lock):
        try:
            with (self._directory(job_id) / "worker.log").open("ab") as log:
                process = subprocess.Popen(
                    [
                        sys.executable,
                        "-B",
                        "-m",
                        "planetary_workbench.transfer_worker",
                        "--data-dir",
                        str(self.store.root),
                        "--job-id",
                        job_id,
                        "--lock-fd",
                        str(lock.fileno()),
                    ],
                    cwd=Path(__file__).resolve().parents[1],
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                    close_fds=True,
                    pass_fds=(lock.fileno(),),
                )
            threading.Thread(target=process.wait, daemon=True, name="transfer-" + job_id[:8]).start()
        except OSError as exc:
            self.store.finish(job_id, "failed", "无法启动下载进程：" + str(exc))

    @staticmethod
    def _capacity(db, destination, file_ids):
        active = db.execute(
            "SELECT id,target_directory FROM download_jobs WHERE status IN ('queued','running')"
        ).fetchall()
        if len(active) >= 2:
            raise ConflictError("已有两批下载在运行，请先暂停其中一批")
        for row in active:
            if row["target_directory"] == destination:
                other = db.execute("SELECT file_id FROM download_files WHERE job_id=?", (row["id"],))
                if not set(file_ids).isdisjoint(r[0] for r in other):
                    raise ConflictError("同一目录已有相同文件在下载")

    def start(self, task_id, payload):
        if (
            not isinstance(payload, dict)
            or set(payload) - {"manifest_id", "search_id", "target_directory", "file_ids", "engine", "network",
                               "budget_confirmation"}
            or "budget_confirmation" in payload and not isinstance(payload["budget_confirmation"], str)
            or payload.get("network", "system") not in ("system", "direct")
            or payload.get("engine", "builtin") not in ("builtin", "aria2-2", "aria2-4", "aria2-6", SMART_ENGINE)
            or "file_ids" in payload
            and not isinstance(payload["file_ids"], list)
            or any(
                not isinstance(payload.get(k), str) for k in ("manifest_id", "search_id", "target_directory")
            )
        ):
            raise ValidationError("仅接受保存的检索、清单标识、目标目录和清单文件选择")
        document = self.planner.get(task_id, payload["search_id"], payload["manifest_id"])
        destination = target_path(payload["target_directory"] or document.get("target_directory"))
        files = verified_files(document, payload.get("file_ids"))
        ids = [item["id"] for item in files]
        self.reconcile()
        job_id = str(uuid.uuid4())
        with ExitStack() as locks:
            with self.store.connection() as db:
                db.execute("BEGIN IMMEDIATE")
                self._capacity(db, destination, ids)
                budget = (_budget(db, task_id, payload["search_id"], payload["manifest_id"])
                          if document.get("smart_selection") else None)
                checks = _authorize(budget, ids, payload.get("budget_confirmation"))
                lock = locks.enter_context(self._lock(job_id))
                stamp = now()
                db.execute(
                    """INSERT INTO download_jobs
                    (id,task_id,search_id,manifest_id,target_directory,plan_sha256,status,mode,attempts,created_at,updated_at)
                    VALUES (?,?,?,?,?,?,'queued','download',1,?,?)""",
                    (
                        job_id,
                        task_id,
                        payload["search_id"],
                        payload["manifest_id"],
                        destination,
                        plan_digest(document, destination, ids),
                        stamp,
                        stamp,
                    ),
                )
                for position, file in enumerate(files):
                    state = {
                        k: file[k]
                        for k in ("id", "filename", "relative_path", "role", "display_only", "url")
                    }
                    state.update(
                        status="pending",
                        engine=payload.get("engine", "builtin"),
                        network=payload.get("network", "system"),
                        label_id=file.get("label_id"),
                        reused=False,
                        downloaded_bytes=0,
                        total_bytes=checks.get(file["id"], {}).get("bytes", file.get("bytes")),
                        estimated_bytes=file.get("estimated_bytes"),
                        verification="not_checked",
                        quality_status="not_evaluated",
                    )
                    if file["id"] in checks:
                        state["budget_check"] = checks[file["id"]]
                    db.execute(
                        "INSERT INTO download_files VALUES(?,?,?,?)",
                        (job_id, position, file["id"], json.dumps(state)),
                    )
            self._spawn(job_id, lock)
        return self.get(task_id, job_id)

    def action(self, task_id, job_id, action, *, network=None, engine=None, budget_confirmation=None):
        if budget_confirmation is not None and (action not in ("resume", "retry") or
                                                 not isinstance(budget_confirmation, str)):
            raise ValidationError("请在继续下载前核对选片预算")
        if engine is not None and (action not in ("resume", "retry") or engine not in (SMART_ENGINE, "aria2-6")):
            raise ValidationError("仅继续下载时可在智能和固定高速模式间切换")
        if network is not None and (action not in ("resume", "retry", "switch-network") or
                                    network not in ("system", "direct")):
            raise ValidationError("下载线路只能选择直连或跟随系统")
        self.reconcile()
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            job = self.store.row(db, task_id, job_id)
            if action in ("pause", "cancel"):
                if job["status"] == "paused" and action == "cancel":
                    db.execute(
                        "UPDATE download_jobs SET status='cancelled',updated_at=? WHERE id=?",
                        (now(), job_id),
                    )
                elif job["status"] not in ACTIVE:
                    raise ConflictError("下载已经停止，请刷新记录")
                elif job["request"] != "cancel":
                    db.execute(
                        "UPDATE download_jobs SET request=?,updated_at=? WHERE id=?", (action, now(), job_id)
                    )
            elif action in ("retry-failed", "switch-network"):
                if (job["status"] != "running" or job["mode"] != "download" or job["request"]
                        or not self.store.live(db, job_id)):
                    raise ConflictError("当前批次不能接收新操作，请刷新下载进度")
                if action == "retry-failed":
                    # Wake a sleeping reconnect in place. It still owns its slot
                    # and its partial file, so must not also enter the queue.
                    db.execute("""UPDATE download_files SET state=json_set(state,'$.retry_now',1)
                                  WHERE job_id=? AND json_extract(state,'$.status')='reconnecting'""",
                               (job_id,))
                    changed = db.execute("""UPDATE download_files SET state=json_set(
                        state,'$.status','retry_queued','$.updated_at',?) WHERE job_id=?
                        AND json_extract(state,'$.status')='failed'""", (now(), job_id)).rowcount
                    if changed:
                        db.execute("UPDATE download_live SET retry_pending=1 WHERE job_id=?", (job_id,))
                else:
                    current = db.execute("""SELECT json_extract(state,'$.network') FROM download_files
                                            WHERE job_id=? AND position=0""", (job_id,)).fetchone()
                    if not network or network == (current[0] or "system"):
                        raise ValidationError("请选择与当前不同的下载线路")
                    db.execute("UPDATE download_jobs SET request=?,updated_at=? WHERE id=?",
                               ("switch:" + network, now(), job_id))
            elif action not in ("resume", "retry", "verify"):
                raise ValidationError("不支持的下载操作")
        if action in ("pause", "cancel", "retry-failed", "switch-network"):
            return self.get(task_id, job_id)
        with self._lock(job_id) as lock:
            with self.store.connection() as db:
                db.execute("BEGIN IMMEDIATE")
                job = self.store.row(db, task_id, job_id)
                if action == "verify":
                    if job["status"] != "completed" and not (
                        job["status"] in RECOVERABLE and job["mode"] == "verify"
                    ):
                        raise ConflictError("只能复核已完整下载的记录")
                    mode = "verify"
                else:
                    if job["status"] not in RECOVERABLE:
                        raise ConflictError("仅已暂停、已取消、失败或中断的批次可以继续")
                    mode = job["mode"]
                entries = self.store.entries(db, job_id)
                self._capacity(db, job["target_directory"], [f["id"] for f in entries])
                if mode == "download":
                    budget = _budget(db, task_id, job["search_id"], job["manifest_id"])
                    pending = [f["id"] for f in entries if f["status"] != "completed"]
                    checks = _authorize(budget, pending, budget_confirmation)
                    for state in entries:
                        if state["id"] not in checks:
                            continue
                        check = state.setdefault("budget_check", {})
                        _pin_size(check, checks[state["id"]])
                        db.execute("UPDATE download_files SET state=? WHERE job_id=? AND file_id=?",
                                   (json.dumps(state), job_id, state["id"]))
                elif budget_confirmation is not None:
                    raise ValidationError("离线复核不需要预算确认")
                if engine is not None:
                    if mode != "download" or any(f.get("engine") not in (SMART_ENGINE, "aria2-6") for f in entries):
                        raise ValidationError("原下载方式不支持切换智能加速，请沿用原批次方式")
                    db.execute("""UPDATE download_files SET state=json_remove(json_set(state,'$.engine',?),
                                  '$.smart_connections','$.smart_slots') WHERE job_id=?""", (engine, job_id))
                if network is not None:
                    if mode != "download":
                        raise ValidationError("离线复核不使用网络")
                    self.store.set_network(db, job_id, network)
                if action == "verify":
                    db.execute(
                        """UPDATE download_files SET state=json_set(state,'$.status','pending',
                                  '$.verification','not_checked','$.error',NULL) WHERE job_id=?""",
                        (job_id,),
                    )
                db.execute(
                    """UPDATE download_jobs SET status='queued',mode=?,request=NULL,error=NULL,
                    updated_at=?,attempts=attempts+1 WHERE id=?""",
                    (mode, now(), job_id),
                )
            self._spawn(job_id, lock)
        return self.get(task_id, job_id)

    @staticmethod
    def _progress(job, states):
        done = sum(f["status"] == "completed" for f in states)
        job.update(
            network=states[0].get("network", "system") if states else "system",
            file_count=len(states),
            completed_count=done,
            reused_count=sum(f["status"] == "completed" and bool(f.get("reused")) for f in states),
            failed_count=sum(f["status"] == "failed" for f in states),
            downloaded_bytes=sum(f["downloaded_bytes"] for f in states),
            known_bytes=sum(f["total_bytes"] or 0 for f in states),
            unknown_size_count=sum(f["total_bytes"] is None for f in states),
            quality_status="not_evaluated",
        )
        return job

    def get(self, task_id, job_id):
        self.reconcile()
        with self.store.connection() as db:
            db.execute("BEGIN")
            job = self.store.row(db, task_id, job_id)
            states = self.store.entries(db, job_id)
            if job["mode"] == "download" and job["status"] in RECOVERABLE:
                budget = _budget(db, task_id, job["search_id"], job["manifest_id"])
                if budget and budget.summary["budget"] is not None:
                    job["download_budget"] = budget.report()
            if job["status"] == "running" and self.store.live(db, job_id):
                job["live_controls"] = True
            smart = smart_plan(db, job) if job["status"] not in ("queued","running") else None
            plan = smart if smart and smart["options"]["mode"] in ("stereo","precision") else None
        root = Path(job["target_directory"])
        files = {f["id"]: f for f in states}
        for f in states:
            retained = f.pop("retained_checkpoint", None)
            if retained:
                try:
                    pieces = list(checkpoint_files(root / f["relative_path"], job_id, f["id"]))
                except OSError:
                    continue  # 下载盘离线时仍允许查看历史核验结果
                if pieces:
                    f["retained_bytes"] = sum(info.st_size for _, info in pieces)
        paths = {f["id"]: str(root / f["relative_path"]) for f in states
                 if f["status"] == "completed" and not f["display_only"]
                 and f["role"] in ("raw", "calibrated", "map_projected")}
        main_labels={f.get("label_id") for f in states if f["role"]!="label"}
        separate={f["filename"].upper():f for f in states if smart and f["role"]=="label"
                  and f["status"]=="completed" and f["id"] not in main_labels}
        originals={v["scene"]+"C.XML":v["local"] for v in smart["items"]
                   if v["scene"]+"C.XML" in separate and v["local"].get("available")} if separate else {}
        ids=set(plan["input_ids"] if plan else [])
        ids.update(local["id"] for local in originals.values())
        companions={} if originals else None
        registered = _registered(self.tasks, task_id, paths.values(), ids, companions=companions)
        for name,local in originals.items():
            label=separate[name]
            path=root/label["relative_path"]
            key=local["id"]
            if companions.get(key)==path:
                linked=(registered.get(key)==local.get("path") and _matches_file(Path(local["path"]),local.get("attrs"))
                        and _matches_file(path,label.get("file_attrs")))
                label["registration"]="label_linked" if linked else "changed"
        known = set(registered.values())
        for fid, path in paths.items():
            file = files[fid]
            label = files.get(file.get("label_id"))
            if label and label["status"] != "completed":
                file["registration"] = "waiting_label"
            elif (not _matches_file(Path(path), file.get("file_attrs")) or
                  (label and not _matches_file(root / label["relative_path"], label.get("file_attrs")))):
                file["registration"] = "changed"
            else:
                file["registration"] = "linked" if path in known else "ready"
        pending=pending_labels(smart,states)
        if plan or pending:
            from .effective_coverage import active_key
            task = self.tasks.get_task(task_id)
            stale = not task.get("region") or smart["region_key"] != active_key(
                self.planner.searches, task_id, task["region"])
            if plan:
                job["stereo_plan"]=dict(plan_links(plan,registered),stale=stale)
            for fid in pending:
                file=files[fid]
                if stale or smart.get("revision")!=task["revision"]:
                    file["registration"]="label_stale"
                elif not _matches_file(root/file["relative_path"],file.get("file_attrs")):
                    file["registration"]="changed"
                else:
                    file["registration"]="label_ready"
        return self._progress(job, states) | {"files": states}

    def import_images(self, task_id, job_id, catalog):
        job = self.get(task_id, job_id)
        checked={}
        result = self._import_job(job, catalog, digest_cache=checked)
        if result.get("linked_labels") or job.get("stereo_plan") and not job["stereo_plan"]["stale"]:
            from types import SimpleNamespace
            from .selection_apply import saved
            try:
                service = SimpleNamespace(store=self.tasks, searches=self.planner.searches)
                saved(service, task_id, job["search_id"], refresh=True, manifest_id=job["manifest_id"],
                      digest_cache=checked)
            except (ConflictError, ValidationError, OSError) as error:
                result["errors"].append("登记后组片仍需复核 · "+str(error))
        return result

    def _import_job(self, job, catalog, *, labels_only=False,poll=lambda:None,digest_cache=None,
                    preserve_removals=False):
        task_id = job["task_id"]
        # 正在传输或单项失败均允许登记其余已完成的组。标签只在本批明确选择时为必要项。
        document = self.planner.get(task_id, job["search_id"], job["manifest_id"])
        ids = [f["id"] for f in job["files"]]
        destination = target_path(job["target_directory"])
        if plan_digest(document, destination, ids) != job["plan_sha256"]:
            raise ValidationError("清单、下载位置或选择已变化，请核对来源后重新登记")
        files = {f["id"]: f for f in verified_files(document, ids)}
        states = {s["id"]: s for s in job["files"]}

        def checked(fid, *, companion=False):
            state = states[fid]
            file = files[fid]
            path = Path(destination) / file["relative_path"]
            if (state["status"] != "completed" or not state.get("sha256")
                    or state.get("verification") in (None, "not_checked", "failed")
                    or any(state.get(k) != file[k] for k in ("url","relative_path","filename","role","display_only"))):
                raise ValidationError(file["filename"]+" 尚未核验完成")
            # 主影像在目录事务中按冻结属性逐项拦截，保留旧接口的 errors 列表。
            # 配套标签不会作为独立影像登记，在此先核对其身份。
            if not companion:
                return path
            try:
                if path.resolve(strict=True) == path and path.is_file() and attrs(path.stat()) == state.get("file_attrs"):
                    return path
            except (OSError,RuntimeError):
                pass
            raise ValidationError(file["filename"]+" 移动或发生变化，请离线复核")

        references, skipped = {}, []
        linked_labels=label_updates=label_links=0
        if document.get("smart_selection"):
            from .effective_coverage import active_key
            with self.store.connection() as db:
                plan=smart_plan(db,job)
            for fid,item in pending_labels(plan,job["files"]).items():
                try:
                    task=self.tasks.get_task(task_id)
                    if (plan.get("revision")!=task["revision"] or not task.get("region") or
                            plan["region_key"]!=active_key(self.planner.searches,task_id,task["region"])):
                        raise ValidationError("任务或研究区已变化，请重新核对方案")
                    path=checked(fid,companion=True)
                    def guard(db,active):
                        current=smart_plan(db,job)
                        snapshot=db.execute("SELECT state FROM download_files WHERE job_id=? AND file_id=?",
                                            (job["id"],fid)).fetchone()
                        saved_state=json.loads(snapshot[0]) if snapshot else {}
                        if (not current or current["version"]!=plan["version"] or
                                active["revision"]!=plan["revision"] or
                                any(saved_state.get(k)!=states[fid].get(k) for k in
                                    ("id","url","filename","relative_path","role","status","verification","sha256","file_attrs")) or
                                pending_labels(current,[saved_state]).get(fid)!=item or
                                active_key(self.planner.searches,task_id,active.get("region"),db=db)!=plan["region_key"]):
                            raise ValidationError("核验期间任务或组片方案已更新，未关联标签。请先复核当前方案")
                    update,link=catalog.link_downloaded_label(task_id,item["local"],item["scene"],path,states[fid],
                                                             guard=guard,poll=poll,digest_cache=digest_cache,
                                                             preserve_removals=preserve_removals)
                    linked_labels+=1
                    label_updates+=update
                    label_links+=link
                except (ValueError,OSError,RuntimeError) as exc:
                    skipped.append(item["scene"]+" · "+str(exc)[:240])
        for fid,file in files.items():
            if labels_only or file["display_only"] or file["role"] not in ("raw","calibrated","map_projected"):
                continue
            try:
                path = checked(fid)
                if file.get("label_id") in files:
                    checked(file["label_id"], companion=True)
                references[path] = states[fid]["file_attrs"]
            except ValidationError as exc:
                skipped.append(str(exc))
        if not references and skipped and not linked_labels:
            if not any(f["role"] in ("raw","calibrated","map_projected") for f in files.values()):
                raise ValidationError("标签未关联 · "+skipped[0])
            raise ValidationError("暂无完整影像组，"+skipped[0]+"。请等待或重试失败项")
        known = set(_registered(self.tasks, task_id, map(str, references), []).values())
        remaining = {p: a for p, a in references.items() if str(p) not in known or not _matches_file(p, a)}
        if (references or linked_labels) and not remaining:
            result = dict(added=0, updated=0, unchanged=0, linked=0, errors=[], truncated=False, pds4=0, examined=0)
        else:
            result = catalog.import_references(task_id, remaining, preserve_removals=preserve_removals)
        result["already_linked"] = len(references)-len(remaining)
        if linked_labels:
            result["linked_labels"]=linked_labels
            result["updated"]+=label_updates
            result["linked"]+=label_links
            result["pds4"]+=linked_labels
            result["examined"]+=linked_labels
        return dict(result, skipped_groups=len(skipped), skip_reasons=skipped[:10],
                    partial_batch=job["status"] != "completed")

    def list(self, task_id, manifest_id=None, *, overview=False):
        self.tasks.get_task(task_id)
        self.reconcile()
        with self.store.connection() as db:
            db.execute("BEGIN")
            sql = "SELECT * FROM download_jobs WHERE task_id=?"
            values = [task_id]
            if manifest_id:
                sql += " AND manifest_id=?"
                values.append(manifest_id)
            rows = db.execute(
                sql + " ORDER BY status IN ('queued','running') DESC, created_at DESC, rowid DESC",
                values,
            ).fetchall()
            result = []
            for index, row in enumerate(rows):
                # 后台每秒刷新。老批次保留入口，用户选择后再按 ID 打开完整文件和统计。
                if overview and index >= 50 and row["status"] not in ("queued", "running"):
                    result.append({key:row[key] for key in ("id","task_id","search_id","manifest_id","created_at","status","target_directory")})
                    continue
                counts = db.execute(
                    """SELECT count(*) AS file_count,
                    coalesce(max(json_extract(state,'$.network')),'system') AS network,
                    sum(json_extract(state,'$.status')='completed') AS completed_count,
                    sum(json_extract(state,'$.status')='completed'
                        AND coalesce(json_extract(state,'$.reused'),0)) AS reused_count,
                    sum(json_extract(state,'$.status')='failed') AS failed_count,
                    sum(json_extract(state,'$.downloaded_bytes')) AS downloaded_bytes,
                    sum(coalesce(json_extract(state,'$.total_bytes'),0)) AS known_bytes,
                    sum(json_extract(state,'$.total_bytes') IS NULL) AS unknown_size_count
                    FROM download_files WHERE job_id=?""",
                    (row["id"],),
                ).fetchone()
                item = dict(row) | dict(counts) | {"quality_status": "not_evaluated"}
                if row["status"] == "running" and self.store.live(db, row["id"]):
                    item["live_controls"] = True
                result.append(item)
            return result
