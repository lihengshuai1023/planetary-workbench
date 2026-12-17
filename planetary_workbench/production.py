"""本地实算作业的进程锁、运行快照、成果及控制接口。"""

import fcntl
import hashlib
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from .archive_files import attrs
from .auditstate import atomic_json, fingerprint
from .domain import ConflictError, ValidationError
from .environment import small_json
from .production_inputs import check_source
from .production_plan import make_plan
from .store import now

ACTIVE = ("queued", "running")
RETRYABLE = ("paused", "interrupted", "failed", "cancelled")
MAX_DOCUMENT = 16 * 1024**2


def directory(parent, name, create=False):
    if not re.fullmatch(r"[a-zA-Z0-9_.-]+", name) or name in (".", ".."):
        raise ValidationError("无效的运行目录编号")
    folder = parent / name
    if folder.is_symlink():
        raise ValidationError("运行目录不能为符号链接")
    if create:
        folder.mkdir(mode=0o700, exist_ok=True)
    if not folder.is_dir():
        raise KeyError("运行记录不存在")
    return folder


def document(path):
    if path.is_symlink() or not path.is_file():
        raise ValidationError("实算记录缺失或不是普通文件")
    try:
        return small_json(path, MAX_DOCUMENT)
    except (OSError, ValueError) as exc:
        raise ValidationError("实算记录损坏或超过大小限制") from exc


def digest(path, poll=lambda: None):
    sha = hashlib.sha256()
    with path.open("rb") as stream:
        while block := stream.read(4 * 1024**2):
            poll()
            sha.update(block)
    return sha.hexdigest()


def artifact(folder, item, *, full=False, poll=lambda: None):
    name = item["name"]
    path = folder / name
    if (
        not re.fullmatch(r"[A-Za-z0-9_-]+\.(cub|tif|png|adjust|csv|match)", name)
        or path.resolve() != path
        or not path.is_file()
        or attrs(path.stat()) != item["attrs"]
        or full
        and digest(path, poll) != item["sha256"]
    ):
        raise ValidationError(f"成果 {name} 已变化或缺失，依赖它的结果失效，请重新运行")
    return path


@contextmanager
def locked(path, *, wait=False, grace=0):
    fd = os.open(path, os.O_CREAT | os.O_NOFOLLOW | os.O_RDWR, 0o600)
    try:
        # 原子写出终态后，旧 worker 仍需完成目录同步和关闭文件描述符。
        deadline = time.monotonic() + grace
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.02)
        yield fd
    finally:
        # 不能显式 LOCK_UN，启动进程和后台进程共享同一个打开文件描述。
        os.close(fd)


def checkpoint_info(point):
    """旧运行没有此字段。损坏的可选进度不影响核验已正式发布的成果。"""
    if not isinstance(point, dict) or point.get("kind") not in ("stereo", "mosaic"):
        return None
    if not isinstance(point.get("label"), str) or not all(
        type(point.get(k)) is int and point[k] >= 0 for k in ("completed", "total", "reused", "bytes")
    ):
        return None
    if not 0 < point["completed"] <= point["total"] or point["reused"] > point["completed"]:
        return None
    return point


def read_status(run):
    state = document(run / "state.json")
    if state["status"] in ACTIVE:
        try:
            with locked(run / "worker.lock"):
                state = document(run / "state.json")
                if state["status"] in ACTIVE:
                    state.update(
                        status="interrupted",
                        updated_at=now(),
                        error="独立进程已中断，可核对快照后从完整步骤或算法检查点恢复",
                    )
                    atomic_json(run / "state.json", state)
        except BlockingIOError:
            pass
    state["checkpoint"] = checkpoint_info(state.get("checkpoint"))
    return state


def snapshot_for(run, state):
    snapshot = document(run / "snapshot.json")
    if (
        snapshot.get("task_id") != run.parent.name
        or state.get("id") != run.name
        or state.get("task_id") != snapshot.get("task_id")
        or state.get("revision") != snapshot.get("revision")
        or state.get("count") != len(snapshot["steps"])
        or len(state["completed"]) > len(snapshot["steps"])
        or state.get("hash") != fingerprint(snapshot)
    ):
        raise ValidationError("运行快照、所属任务或摘要不一致")
    return snapshot


def parent_hashes(step, completed):
    result = {r["id"]: fingerprint(r) for r in completed if r["id"] in step["dependencies"]}
    if len(result) != len(step["dependencies"]):
        raise ValidationError("当前步骤缺少已核验的前置成果")
    return result


def inspect_report(run, state, step, previous, *, full=False, poll=lambda: None):
    folder = directory(directory(run, "results"), step["id"])
    report = document(folder / "step.json")
    if (
        any(report.get(k) != step[k] for k in ("id", "kind", "label"))
        or report.get("plan_hash") != state["hash"]
        or report.get("inputs") != state["input_hashes"]
        or report.get("parents") != parent_hashes(step, previous)
        or sum(f["role"] == "product" for f in report.get("files", [])) != 1
    ):
        raise ValidationError("历史步骤来源已变化，请重新运行")
    for item in report["files"]:
        artifact(folder, item, full=full, poll=poll)
    return report


def invalid_steps(run, state, snapshot):
    """快速核对步骤记录和文件属性，只沿实际依赖关系传播失效。"""
    invalid = {}
    for i, record in enumerate(state["completed"]):
        step = snapshot["steps"][i]
        key = step["id"]
        if record.get("id") != key:
            raise ValidationError("实算步骤与已冻结的顺序不一致")
        missing = [s for s in step["dependencies"] if s in invalid]
        if missing:
            invalid[key] = "前置成果失效 · " + "、".join(missing)
            continue
        try:
            if not step["dependencies"]:
                if step["kind"] == "reference":
                    check_source(snapshot["reference"])
                elif step["index"] is not None:
                    check_source(snapshot["images"][step["index"]])
                else:
                    for image in snapshot["images"]:
                        check_source(image)
            if inspect_report(run, state, step, state["completed"][:i]) != record:
                raise ValidationError("步骤记录与运行报告不一致")
        except ValidationError as exc:
            invalid[key] = str(exc)
        except (OSError, KeyError, TypeError, ValueError, RuntimeError):
            invalid[key] = "输入、步骤记录或成果缺失，请核对文件"
    return invalid


def request_for(run):
    path = run / "request.json"
    return document(path).get("action") if path.is_file() else None


def summary(state):
    result = {
        key: state.get(key)
        for key in (
            "id",
            "task_id",
            "title",
            "revision",
            "status",
            "quality_status",
            "created_at",
            "updated_at",
            "active_step",
            "checkpoint",
            "activity",
            "error",
            "count",
            "attempt",
            "hash",
        )
    }
    result["finished"] = len(state["completed"])
    return result


class Production:
    def __init__(self, catalog, dependencies):
        self.catalog = catalog
        self.dependencies = dependencies
        self.store = catalog.store

    def _task_folder(self, task_id, create=False):
        self.store.get_task(task_id)
        root = directory(self.store.data_dir, "production", create)
        return directory(root, task_id, create)

    def _run(self, task_id, run_id):
        if not isinstance(run_id, str) or not re.fullmatch("[0-9a-f]{32}", run_id):
            raise KeyError("实算编号无效")
        return directory(self._task_folder(task_id), run_id)

    def plan(self, task_id, options):
        return make_plan(self.catalog, self.dependencies.report(), task_id, options)

    def list(self, task_id):
        task = self.store.get_task(task_id)
        folder = self.store.data_dir / "production" / task_id
        runs = []
        if folder.exists():
            for path in self._task_folder(task_id).iterdir():
                if (
                    not re.fullmatch("[0-9a-f]{32}", path.name)
                    or path.is_symlink()
                    or not (path / "state.json").exists()
                ):
                    continue
                state = read_status(path)
                if state["task_id"] == task_id and state["id"] == path.name:
                    runs.append(summary(state))
        runs.sort(key=lambda i: i["created_at"], reverse=True)
        return {"items": runs, "revision": task["revision"]}

    def detail(self, task_id, run_id):
        run = self._run(task_id, run_id)
        state = read_status(run)
        snapshot = snapshot_for(run, state)
        state["invalid_steps"] = invalid_steps(run, state, snapshot)
        state["snapshot"] = snapshot
        state["directory"] = str(run / "results")
        state["current_revision"] = self.store.get_task(task_id)["revision"]
        state["request"] = request_for(run) if state["status"] in ACTIVE else None
        state["log_tail"] = ""
        log = run / "commands.log"
        if log.is_file() and not log.is_symlink():
            with log.open("rb") as stream:
                stream.seek(max(0, log.stat().st_size - 12288))
                state["log_tail"] = stream.read(12288).decode("utf-8", "replace")
        return state

    @staticmethod
    def _launch(run, state, slot_fd, worker_fd):
        atomic_json(run / "state.json", state)
        try:
            with (run / "worker.log").open("ab") as log:
                proc = subprocess.Popen(
                    [
                        sys.executable,
                        "-B",
                        "-m",
                        "planetary_workbench.production_worker",
                        str(run),
                        str(slot_fd),
                        str(worker_fd),
                        state["hash"],
                    ],
                    cwd=Path(__file__).resolve().parent.parent,
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=log,
                    pass_fds=(slot_fd, worker_fd),
                    start_new_session=True,
                )
        except OSError as exc:
            state.update(status="failed", error=f"无法启动后台进程 {exc}", updated_at=now())
            atomic_json(run / "state.json", state)
            raise ValidationError(state["error"]) from exc
        threading.Thread(target=proc.wait, daemon=True).start()

    def start(self, task_id, payload):
        if not isinstance(payload, dict) or set(payload) != {"options", "hash"}:
            raise ValidationError("请先检查并确认处理方案")
        folder = self._task_folder(task_id, True)
        try:
            with locked(folder.parent / "production.lock", grace=0.35) as slot:
                plan = self.plan(task_id, payload["options"])
                if payload["hash"] != plan["hash"]:
                    raise ConflictError("任务、工具或输入已改变，请重新检查方案")
                if not plan["runnable"]:
                    raise ValidationError("。".join(plan["blockers"]))
                run = folder / uuid.uuid4().hex
                run.mkdir(mode=0o700)
                (run / "results").mkdir(mode=0o700)
                snapshot = plan["snapshot"]
                atomic_json(run / "snapshot.json", snapshot)
                stamp = now()
                state = {
                    "id": run.name,
                    "task_id": task_id,
                    "title": snapshot["title"],
                    "hash": plan["hash"],
                    "revision": snapshot["revision"],
                    "status": "queued",
                    "quality_status": "not_evaluated",
                    "created_at": stamp,
                    "updated_at": stamp,
                    "count": len(snapshot["steps"]),
                    "completed": [],
                    "attempt": 1,
                    "input_hashes": {},
                    "error": None,
                    "activity": "等待后台进程",
                    "active_step": None,
                }
                with locked(run / "worker.lock") as worker:
                    self._launch(run, state, slot, worker)
        except BlockingIOError as exc:
            raise ConflictError("工作台已有实算任务正在运行，请等待或暂停当前任务") from exc
        return summary(state)

    def control(self, task_id, run_id, action):
        run = self._run(task_id, run_id)
        if action in ("cancel", "pause"):
            with locked(run / "control.lock", wait=True):
                state = read_status(run)
                if state["status"] not in ACTIVE:
                    raise ConflictError("本次运行已结束")
                if request_for(run) == "cancel":
                    raise ConflictError("正在取消本次运行")
                atomic_json(run / "request.json", {"action": action, "at": now()})
                return {**summary(state), "request": action}
        if action != "resume":
            raise ValidationError("不支持该实算操作")
        try:
            with (
                locked(run.parent.parent / "production.lock", grace=0.35) as slot,
                locked(run / "worker.lock", grace=0.35) as worker,
            ):
                state = document(run / "state.json")
                if state["status"] not in RETRYABLE and state["status"] not in ACTIVE:
                    raise ConflictError("已完成的运行无需继续")
                snapshot = snapshot_for(run, state)
                plan = make_plan(self.catalog, self.dependencies.report(), task_id, snapshot["options"],
                                 frozen_network=snapshot.get("control_network"))
                if state["hash"] != plan["hash"]:
                    raise ConflictError("原任务、输入或科研环境已变化，请检查新方案，旧成果保留")
                if not plan["runnable"]:
                    raise ValidationError("。".join(plan["blockers"]))
                (run / "request.json").unlink(missing_ok=True)
                state.update(
                    status="queued",
                    updated_at=now(),
                    attempt=state["attempt"] + 1,
                    error=None,
                    activity="重新核对输入与已完成成果",
                    active_step=None,
                )
                self._launch(run, state, slot, worker)
        except BlockingIOError as exc:
            raise ConflictError("后台仍有实算进程运行，请稍后再试") from exc
        return summary(state)

    def preview(self, task_id, run_id, step_id):
        run = self._run(task_id, run_id)
        state = read_status(run)
        invalid = invalid_steps(run, state, snapshot_for(run, state))
        if step_id in invalid:
            raise ValidationError(invalid[step_id])
        matches = [step for step in state["completed"] if step["id"] == step_id]
        if matches:
            for item in matches[0]["files"]:
                if item["role"] == "preview" and item["size"] <= 2 * 1024**2:
                    path = artifact(directory(run / "results", step_id), item, full=True)
                    return path.read_bytes()
        raise KeyError("此步骤尚无可用预览")

    def register(self, task_id, run_id, step_id):
        run = self._run(task_id, run_id)
        state = read_status(run)
        snapshot = snapshot_for(run, state)
        steps = {s["id"]: s for s in state["completed"]}
        if step_id not in steps or steps[step_id]["kind"] not in (
            "camera",
            "calibrate",
            "cdr",
            "dem",
            "geometry",
            "ortho",
            "mosaic",
        ):
            raise ValidationError("该步骤没有可登记的已完成主成果")
        invalid = invalid_steps(run, state, snapshot)
        if step_id in invalid:
            raise ValidationError(invalid[step_id])
        step = steps[step_id]
        folder = directory(run / "results", step_id)
        primary = next(f for f in step["files"] if f["role"] == "product")
        path = artifact(folder, primary, full=True)
        result = self.catalog.import_references(task_id, {path: primary["attrs"]})
        if not result["errors"]:
            result["product_id"] = next(
                p["id"] for p in self.catalog.references(task_id) if p["path"] == str(path)
            )
        return result
