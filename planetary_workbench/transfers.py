"""已保存下载清单的执行记录。独立于选择、科学输入目录和文件审计。"""

import fcntl
import hashlib
import json
import sqlite3
import subprocess
import sys
import threading
import uuid
from contextlib import contextmanager
from pathlib import Path

from .archive_files import attrs, target_path, verified_files
from .domain import ConflictError, ValidationError
from .store import now

ACTIVE = ("queued", "running")
RECOVERABLE = ("paused", "cancelled", "failed", "interrupted")


def plan_digest(document, destination, ids):
    content = json.dumps(
        [document, destination, ids], sort_keys=True, separators=(",", ":"), allow_nan=False
    )
    return hashlib.sha256(content.encode()).hexdigest()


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
                   ORDER BY j.created_at DESC,j.rowid DESC LIMIT 1""",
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

    def finish(self, job_id, status, error=None):
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT request FROM download_jobs WHERE id=? AND status IN ('queued','running')", (job_id,)
            ).fetchone()
            if not row:
                return
            if row[0] and status != "completed":
                status = "paused" if row[0] == "pause" else "cancelled"
            if status != "completed":
                db.execute(
                    """UPDATE download_files SET state=json_set(state,'$.status',?,'$.updated_at',?)
                              WHERE job_id=? AND json_extract(state,'$.status') IN ('checking','downloading','publishing')""",
                    (status, now(), job_id),
                )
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
            db.execute("UPDATE download_jobs SET status='running',updated_at=? WHERE id=?", (now(), job_id))
        return dict(job), files, states


def stereo_plan(db, job):
    """仅将当前方案专用的缺项清单交给自动登记，普通清单和旧方案不参与。"""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='smart_plans'").fetchone():
        return None
    row = db.execute("SELECT document FROM smart_plans WHERE task_id=? AND search_id=?",
                     (job["task_id"], job["search_id"])).fetchone()
    if row:
        plan = json.loads(row[0])
        if plan.get("manifest_id")==job["manifest_id"] and plan["options"]["mode"] in ("stereo","precision"):
            return plan
    return None


class TransferManager:
    def __init__(self, planner):
        self.planner = planner
        self.tasks = planner.searches.store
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
            or set(payload) - {"manifest_id", "search_id", "target_directory", "file_ids"}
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
        with self._lock(job_id) as lock:
            with self.store.connection() as db:
                db.execute("BEGIN IMMEDIATE")
                self._capacity(db, destination, ids)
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
                        label_id=file.get("label_id"),
                        reused=False,
                        downloaded_bytes=0,
                        total_bytes=file.get("bytes"),
                        estimated_bytes=file.get("estimated_bytes"),
                        verification="not_checked",
                        quality_status="not_evaluated",
                    )
                    db.execute(
                        "INSERT INTO download_files VALUES(?,?,?,?)",
                        (job_id, position, file["id"], json.dumps(state)),
                    )
            self._spawn(job_id, lock)
        return self.get(task_id, job_id)

    def action(self, task_id, job_id, action):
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
            elif action not in ("resume", "retry", "verify"):
                raise ValidationError("不支持的下载操作")
        if action in ("pause", "cancel"):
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
            if job["status"] in ("completed","failed"):
                plan = stereo_plan(db, job)
                if plan:
                    job["stereo_plan"] = dict(version=plan["version"], primary=len(plan["groups"]),
                                              backups=len(plan.get("backups", [])), pending=plan["pending"],
                                              linked=len(plan["input_ids"]))
        return self._progress(job, states) | {"files": states}

    def import_images(self, task_id, job_id, catalog):
        return self._import_job(self.get(task_id, job_id), catalog)

    def _import_job(self, job, catalog):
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
        for fid,file in files.items():
            if file["display_only"] or file["role"] not in ("raw","calibrated","map_projected"):
                continue
            try:
                path = checked(fid)
                if file.get("label_id") in files:
                    checked(file["label_id"], companion=True)
                references[path] = states[fid]["file_attrs"]
            except ValidationError as exc:
                skipped.append(str(exc))
        if not references and skipped:
            raise ValidationError("暂无完整影像组，"+skipped[0]+"。请等待或重试失败项")
        result = catalog.import_references(task_id, references)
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
                    result.append({key:row[key] for key in ("id","created_at","status","target_directory")})
                    continue
                counts = db.execute(
                    """SELECT count(*) AS file_count,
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
                result.append(dict(row) | dict(counts) | {"quality_status": "not_evaluated"})
            return result
