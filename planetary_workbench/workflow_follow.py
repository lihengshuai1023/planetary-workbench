"""一次授权只跟随一份已在执行的上游记录，绝不发起下载、处理或构网。"""
import fcntl
import json
import os
from pathlib import Path
import secrets
import sqlite3
import sys
import time
import traceback

from . import production, production_registration
from .compute_worker import wake
from .domain import ConflictError, ValidationError
from .store import now
from .workflow_board import board
from .workflow_path import register

ACTIVE = ("waiting", "registering", "stopping")
PENDING = "SELECT * FROM workflow_follows WHERE status IN ('waiting','registering','stopping')"
CHANGED = "任务版本、勾选、方案或原运行已变化。请刷新总览后重新核对。"


def current(service, tid):
    with service.store.connection() as db:
        row = db.execute("SELECT * FROM workflow_follows WHERE task_id=?", (tid,)).fetchone()
    return dict(row, active=row["status"] in ACTIVE) if row else None


def _change(service, item, expected, state, message):
    with service.store.connection() as db:
        return db.execute("""UPDATE workflow_follows SET status=?,message=?,updated_at=?
            WHERE task_id=? AND receipt=? AND status=?""",
            (state, message[:480], now(), item["task_id"], item["receipt"], expected)).rowcount == 1


def _pending(service):
    with service.store.connection() as db:
        return [dict(r) for r in db.execute(PENDING)]


def ensure(service):
    # Launch and exit use the same start lock. No process for a passive visit.
    items = _pending(service)
    registrations = production_registration.pending(service)
    if items or registrations:
        try:
            wake(service.store.data_dir, service.tool_bins, follow=True)
        except (OSError, ValidationError):
            # The launcher alone cannot tell whether a previous registration
            # is still in progress. Only recover claims under its worker lock.
            try:
                with production.locked(service.store.data_dir/"workflow-follow.lock"):
                    recover(service)
            except BlockingIOError:
                return
            except OSError:
                pass
            for item in items:
                _change(service, item, "waiting", "blocked", "无法启动后台登记，请检查任务库权限后重试。")
            for item in registrations:
                production_registration.blocked(service, item, "无法启动自动登记，请检查任务库权限后重试。")


def request(service, tid, body):
    service.store.get_task(tid)
    if not isinstance(body, dict):
        raise ValidationError("请从任务总览确认后台接续。")
    op = body.get("action")
    if op == "status" and set(body) == {"action"}:
        result = current(service, tid)
        if result and result["active"]:
            ensure(service)
            return current(service, tid)
        return result
    if op in ("cancel", "dismiss") and set(body) == {"action","receipt"}:
        with service.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM workflow_follows WHERE task_id=?", (tid,)).fetchone()
            if not row or row["receipt"] != body["receipt"]:
                raise ConflictError("接续记录已变化，请刷新。")
            if op == "dismiss":
                if row["status"] in ACTIVE:
                    raise ConflictError("后台仍在接续，请先停止。")
                db.execute("DELETE FROM workflow_follows WHERE task_id=?", (tid,))
                return None
            if row["status"] in ACTIVE:
                stopping = row["status"] != "waiting"
                state = "stopping" if stopping else "cancelled"
                msg = "本次文件登记结束后停止，已登记的影像保留。" if stopping else "已取消接续，原任务不受影响。"
                db.execute("UPDATE workflow_follows SET status=?,message=?,updated_at=? WHERE task_id=?",
                           (state, msg, now(), tid))
        ensure(service)
        return current(service, tid)
    if (op != "start" or set(body) != {"action","confirm","key","focus","prior"}
            or body["confirm"] is not True or not isinstance(body["focus"], str)):
        raise ValidationError("请核对运行编号和范围后，明确允许完成后在后台登记一次。")
    data = board(service, tid, dict(focus=body["focus"]))
    hand = data["path"]["handoff"]
    if not hand or hand["key"] != body["key"]:
        raise ConflictError(CHANGED)
    if hand["kind"] == "camera" and not hand["pending"]:
        camera = data["lineage"][0]["camera_inputs"]
        if camera["registered"] == camera["total"]:
            raise ConflictError("本次相机已登记，请刷新后复核成果。")
    with service.store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        if service.store._active_task(db,tid)["revision"] != data["revision"]:
            raise ConflictError(CHANGED)
        old = db.execute("SELECT * FROM workflow_follows WHERE task_id=?", (tid,)).fetchone()
        if (old and old["status"] in ACTIVE) or (old and old["receipt"]) != body["prior"]:
            raise ConflictError("另一个窗口已更新接续记录。请刷新任务总览。")
        db.execute("""INSERT OR REPLACE INTO workflow_follows
            (task_id,receipt,revision,source_id,kind,signature,focus,count,status,message,updated_at)
            VALUES (?,?,?,?,?,?,?,?,'waiting',?,?)""",
            (tid, secrets.token_hex(16), data["revision"], hand["id"], hand["kind"], hand["key"],
             body["focus"], hand["count"], "已授权一次登记，退出工作台后仍会等待。", now()))
    ensure(service)
    return current(service, tid)


def _finished(service, item):
    """Poll only the pinned source. The full board is expensive on large projects."""
    tid, key = item["task_id"], item["source_id"]
    if service.store.get_task(tid)["revision"] != item["revision"]:
        raise ConflictError(CHANGED)
    if item["kind"] == "camera":
        state = production.read_status(service.production._run(tid, key))
        success = "succeeded"
    elif item["kind"] == "batch":
        transfer = service.transfers
        with transfer.store.connection() as db:
            state = transfer.store.row(db, tid, key)
        if state["status"] in production.ACTIVE:
            # Detect orphaned downloads without inspecting other tasks.
            try:
                with transfer._lock(key):
                    transfer.store.finish(key, "interrupted", "下载进程已退出，请在传输批次中复核断点。")
            except ConflictError:
                return False
            with transfer.store.connection() as db:
                state = transfer.store.row(db, tid, key)
        success = "completed"
    else:
        raise ValidationError("未知接续来源，请重新核对。")
    if state["status"] in production.ACTIVE:
        return False
    if state["status"] != success:
        raise ConflictError("上游已暂停、中断或未完全成功。请打开原记录处理，再重新授权接续。")
    return True


def _cameras(service, item):
    tid, rid = item["task_id"], item["source_id"]
    data = board(service, tid, dict(focus=item["focus"]))
    hand = data["path"]["handoff"]
    if data["lineage"] and data["lineage"][0].get("id") == rid and data["lineage"][0].get("removed_cameras"):
        raise ConflictError("有相机影像已从本地输入移除。请在原运行中定位已移除项，按需恢复。")
    if (not hand or hand["pending"] or hand["key"] != item["signature"]
            or hand["kind"] != "camera" or hand["id"] != rid):
        raise ConflictError(CHANGED)
    expected = data["lineage"][0]
    state = service.production.detail(tid, rid)
    steps = [s["id"] for s in state["completed"] if s["kind"] == "camera"]
    if (state["hash"] != expected["hash"] or state["status"] != "succeeded" or state["invalid_steps"]
            or state.get("attempt") != expected["attempt"] or len(steps) != item["count"]
            or len(set(steps)) != len(steps)):
        raise ConflictError(CHANGED)
    if set(steps).intersection(state.get("removed_steps", ())):
        raise ConflictError("有相机影像已从本地输入移除。请在原运行中定位已移除项，按需恢复。")
    ids = set()
    for i, step in enumerate(steps):
        if not _change(service, item, "registering", "registering",
                       f"核验并登记相机影像 {i + 1}/{len(steps)} 景。"):
            raise ConflictError("已停止后台登记。")
        if service.store.get_task(tid)["revision"] != item["revision"]:
            raise ConflictError(CHANGED)
        result = service.production.register(tid, rid, step, preserve_removals=True)
        if result["errors"] or not result.get("product_id"):
            raise ValidationError("登记相机影像失败，请检查原成果。")
        ids.add(result["product_id"])
    if len(ids) != len(steps):
        raise ValidationError("相机影像存在重复，请核对输入。")
    latest = board(service, tid, dict(focus=item["focus"]))["path"]["handoff"]
    if not latest or latest["key"] != item["signature"]:
        raise ConflictError(CHANGED)
    return f"已核验并登记 {len(ids)} 景相机影像。请复核后带入控制网。"


def advance(service, item):
    """Claim before the first side effect. Never replay an unknown outcome."""
    expected = "waiting"
    try:
        live = current(service, item["task_id"])
        if not live or live["receipt"] != item["receipt"] or live["status"] != expected:
            return
        if not _finished(service, item):
            return
        if not _change(service, item, "waiting", "registering", "正在核对原始记录和文件。"):
            return
        expected = "registering"
        if item["kind"] == "camera":
            message = _cameras(service, item)
        else:
            result = register(service, item["task_id"], dict(key=item["signature"]), receipt=item["receipt"])
            message = f"已关联 {result['linked']} 景，仍需核对 {result['remaining']} 景。请复核方案。"
        state = "done"
    except (ValidationError, ConflictError) as exc:
        state, message = "blocked", str(exc)
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, RuntimeError, IndexError, AttributeError):
        traceback.print_exc()
        state, message = "blocked", "无法核实原记录或文件，请检查原批次、运行状态和任务库权限。"
    if not _change(service, item, expected, state, message):
        _change(service, item, "stopping", "cancelled", "接续已停止。已登记的影像保留，请核对本地输入。")


def recover(service):
    # Only the exclusive worker may recover an interrupted claim. A completed
    # catalogue import can have committed before the final receipt was saved.
    for item in _pending(service):
        if item["status"] != "waiting":
            _change(service, item, item["status"], "blocked",
                    "上次登记中断，已保留完成项。请核对本地输入与原记录，再决定是否重新登记。")


def main():
    from .service import WorkbenchService
    root, slot = Path(sys.argv[1]), int(sys.argv[2])
    if root.resolve()!=root or not os.path.samestat(os.fstat(slot), (root/"workflow-follow.lock").stat()):
        raise ValidationError("未继承本次任务库的登记锁")
    fcntl.flock(slot, fcntl.LOCK_EX | fcntl.LOCK_NB)
    os.umask(0o077)
    service = WorkbenchService(root, tuple(json.loads(sys.argv[3])))
    recover(service)
    while True:
        items = _pending(service)
        registrations = production_registration.pending(service)
        if not items and not registrations:
            with production.locked(root/"workflow-follow-start.lock", wait=True):
                if not _pending(service) and not production_registration.pending(service):
                    os.close(slot)
                    return
        for item in items:
            if item["status"] == "waiting":
                advance(service, item)
        more = False
        for item in registrations:
            more = production_registration.advance(service, item) or more
        if more:
            continue
        if production_registration.pending(service):
            time.sleep(2)
        elif _pending(service):
            time.sleep(5)


if __name__ == "__main__":
    main()
