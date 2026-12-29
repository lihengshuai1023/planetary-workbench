"""逐项登记已发布主成果。与任务总览共用登记进程，授权和回执按运行独立保存。"""
import json
import secrets
import sqlite3
import time
import traceback

from . import production
from .domain import ConflictError, ValidationError

ACTIVE = ("waiting", "registering")
LIVE = "task_id=? AND run_id=? AND receipt=? AND status IN ('waiting','registering')"
COUNTS = "json_array_length(handled) AS processed, json_array_length(errors) AS failed"
CHANGED = "运行或自动登记设置已变化，请刷新后核对。"
WAITING = "等待新的已保存成果"


def _info(row, detail=True):
    result = {k: row[k] for k in ("receipt", "status", "message", "added")}
    result.update(active=row["status"] in ACTIVE, processed=row["processed"], failed=row["failed"])
    if detail:
        result["errors"] = json.loads(row["errors"])
    return result


def current(db, tid, state):
    row = db.execute(f"""SELECT *, {COUNTS} FROM production_registrations
                       WHERE task_id=? AND run_id=? AND hash=? AND attempt=?""",
                     (tid, state["id"], state["hash"], state.get("attempt"))).fetchone()
    return _info(row) if row else None


def attach(store, tid, runs):
    """历史列表只取本次执行的计数，不反复读取每条失败详情或影像。"""
    # 旧运行没有执行轮次，不能套用任一轮的自动加入回执。
    index = {r["id"]: r for r in runs if type(r.get("attempt")) is int and r["attempt"] > 0 and r.get("hash")}
    if not index:
        return
    with store.connection() as db:
        for row in db.execute(f"""SELECT run_id, hash, attempt, receipt, status, message, added, {COUNTS}
                                  FROM production_registrations WHERE task_id=?""", (tid,)):
            item = index.get(row["run_id"])
            if item and (item["hash"], item["attempt"]) == (row["hash"], row["attempt"]):
                item["auto_register"] = _info(row, detail=False)


def supported(snapshot):
    options = snapshot["options"]
    return ("trial" not in options and "trial_pairs" not in options
            and any(s["kind"] in production.REGISTER_KINDS for s in snapshot["steps"]))


def _begin(db, tid, state, token):
    db.execute("""INSERT OR REPLACE INTO production_registrations
                  (task_id,run_id,hash,attempt,receipt,status,message) VALUES (?,?,?,?,?,'waiting',?)""",
               (tid, state["id"], state["hash"], state["attempt"], token, WAITING))


def register_started(service, run, state):
    """仅在实算启动后登记本次授权。历史浏览不触发，已停止的运行续跑仍尊重用户选择。"""
    from .workflow_follow import ensure
    try:
        if not supported(production.snapshot_for(run, state)):
            return
        tid, rid = state["task_id"], state["id"]
        with service.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            service.store._active_task(db, tid)
            previous = db.execute("""SELECT hash,attempt,status FROM production_registrations
                                   WHERE task_id=? AND run_id=?""", (tid, rid)).fetchone()
            if previous and (previous["hash"] != state["hash"] or previous["attempt"] >= state["attempt"]
                             or previous["status"] == "cancelled"):
                return
            _check_state(run, dict(task_id=tid, run_id=rid, hash=state["hash"], attempt=state["attempt"]))
            _begin(db, tid, state, secrets.token_hex(16))
        ensure(service)
    except Exception:
        # 计算进程已接管运行。目录异常时仍可从成果页手动补入，绝不把启动报告成失败。
        traceback.print_exc()


def request(service, tid, rid, body):
    from .workflow_follow import ensure
    if (not isinstance(body, dict) or set(body) != {"enabled", "hash", "attempt", "prior"}
            or type(body["enabled"]) is not bool or type(body["attempt"]) is not int
            or not isinstance(body["hash"], str)
            or body["prior"] is not None and not isinstance(body["prior"], str)):
        raise ValidationError("请从运行详情设置本次自动登记。")
    run = service.production._run(tid, rid)
    expected = dict(task_id=tid, run_id=rid, hash=body["hash"], attempt=body["attempt"])
    state = _check_state(run, expected)
    if body["enabled"]:
        snapshot = production.snapshot_for(run, state)
        if not supported(snapshot):
            raise ValidationError("本次运行没有可自动登记的主成果。")
    with service.store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        service.store._active_task(db, tid)
        _check_state(run, expected)
        prior = current(db, tid, state)
        if (prior and prior["receipt"]) != body["prior"] or bool(prior and prior["active"]) == body["enabled"]:
            raise ConflictError(CHANGED)
        token = secrets.token_hex(16)
        if body["enabled"]:
            _begin(db, tid, state, token)
        else:
            db.execute("""UPDATE production_registrations SET status='cancelled',receipt=?,message=?
                          WHERE task_id=? AND run_id=?""",
                       (token, "已关闭自动登记，已登记项保留。", tid, rid))
    if body["enabled"]:
        ensure(service)
    with service.store.connection() as db:
        result = current(db, tid, state)
        if not result or result["receipt"] != token:
            raise ConflictError(CHANGED)
        return result


def pending(service):
    with service.store.connection() as db:
        return [dict(r) for r in db.execute("""SELECT * FROM production_registrations
                                             WHERE status IN ('waiting','registering')""")]


class _Stopped(Exception):
    """授权已撤回。若在登记事务内触发，整个单件事务回滚。"""


def _key(item):
    return item["task_id"], item["run_id"], item["receipt"]


def _update(service, item, status, message):
    with service.store.connection() as db:
        return db.execute(f"UPDATE production_registrations SET status=?,message=? WHERE {LIVE}",
                          (status, message[:480], *_key(item))).rowcount


def blocked(service, item, message):
    _update(service, item, "blocked", message)


def _record(db, item, step_id, *, linked=0, error=None):
    # 与产品、来源及任务关联同一次提交。进程中断后只需检查尚未提交的步骤。
    issue = json.dumps(dict(step=step_id, error=error[:480]), ensure_ascii=False) if error else None
    changed = db.execute(f"""UPDATE production_registrations SET
        handled=json_insert(handled,'$[#]',?), added=added+?,
        errors=CASE WHEN ? IS NULL THEN errors ELSE json_insert(errors,'$[#]',json(?)) END
        WHERE {LIVE} AND NOT EXISTS (SELECT 1 FROM json_each(handled) WHERE value=?)""",
                         (step_id, linked, issue, issue, *_key(item), step_id))
    if not changed.rowcount:
        raise _Stopped()


def _check_state(run, item):
    state = production.document(run / "state.json")
    if any(state.get(k) != item[v] for k, v in (
            ("id", "run_id"), ("task_id", "task_id"), ("hash", "hash"), ("attempt", "attempt"))):
        raise ConflictError("运行版本或重试次数已变化，请刷新后核对本次自动登记。")
    return state


def _one(service, item, run, snapshot, step, invalid):
    key, tid = step["id"], item["task_id"]
    if key in invalid:
        raise ValidationError(invalid[key])
    result = step["result"]
    if result.get("candidate"):
        raise ValidationError("局部匹配候选暂不登记，请核对重新融合的 DEM。")
    if (result.get("camera_method") == "asp_translation" or
            any(f["role"] == "camera_adjustment" for f in step["files"])):
        raise ValidationError("相机改正保存在独立文件中，未自动登记未改正的底片。")
    if result.get("fusion") and (result.get("raster", {}).get("valid_pixels") or 0) <= 0:
        raise ValidationError("融合成果没有可确认的有效像元。")
    primary = next(f for f in step["files"] if f["role"] == "product")
    path = str(run / "results" / key / primary["name"])
    with service.store.connection() as db:
        row = db.execute("""SELECT p.size,p.mtime_ns FROM products p JOIN task_products tp
                            ON tp.product_id=p.id WHERE tp.task_id=? AND p.path=?""", (tid, path)).fetchone()
        if row:
            if list(row) != primary["attrs"][2:4]:
                raise ValidationError("同路径的本地输入版本有差异，请手动核对。")
            _record(db, item, key)
            return
        if db.execute("""SELECT 1 FROM products p JOIN catalog_removals r ON r.product_id=p.id
                         WHERE r.task_id=? AND p.path=?""", (tid, path)).fetchone():
            raise ValidationError("已从本地输入移除，如需恢复请手动登记。")

    deadline = time.monotonic() + 0.5

    def poll():
        nonlocal deadline
        if time.monotonic() >= deadline:
            with service.store.connection() as db:
                if not db.execute(f"SELECT 1 FROM production_registrations WHERE {LIVE}", _key(item)).fetchone():
                    raise _Stopped()
            deadline = time.monotonic() + 0.5

    def commit(db, stats):
        latest = _check_state(run, item)
        if step not in latest["completed"]:
            raise ValidationError("本次成果记录已变化，请核对后手动登记。")
        if stats["linked"] and db.execute("SELECT 1 FROM catalog_removals WHERE task_id=? AND product_id=?",
                                          (tid, stats["product_id"])).fetchone():
            raise ValidationError("已从本地输入移除，如需恢复请手动登记。")
        _record(db, item, key, linked=stats["linked"])

    stats = service.production._register_product(run, snapshot, step, poll=poll, on_commit=commit)
    if stats["errors"]:
        raise ValidationError(stats["errors"][0])


def _advance(service, item):
    with service.store.connection() as db:
        row = db.execute(f"SELECT handled FROM production_registrations WHERE {LIVE}", _key(item)).fetchone()
        if not row:
            return False
        handled = set(json.loads(row["handled"]))
    run = service.production._run(item["task_id"], item["run_id"])
    state = _check_state(run, item)
    active = state["status"] in production.ACTIVE
    # 重试的已完成列表在输入核对和检查点恢复后才可使用。
    restoring = active and state["attempt"] > 1 and not state.get("active_step")
    work = [] if restoring else [s for s in state["completed"]
                                 if s["kind"] in production.REGISTER_KINDS and s["id"] not in handled]
    if work:
        snapshot = production.snapshot_for(run, state)
        invalid = production.invalid_steps(run, state, snapshot)
        # 不让大批历史成果长期占用共享的登记进程。
        deadline = time.monotonic() + 2
        for i, step in enumerate(work):
            if i and time.monotonic() >= deadline:
                return True
            if not _update(service, item, "registering", "核验并登记 · " + step["label"]):
                return False
            try:
                _one(service, item, run, snapshot, step, invalid)
            except (OSError, ValidationError, KeyError, TypeError, StopIteration) as exc:
                with service.store.connection() as db:
                    _record(db, item, step["id"], error=str(exc) or "无法核验主成果，请手动检查。")
    if active:
        if not work:
            # 只探测锁，不调用会写入 interrupted 的 read_status，也不接管计算。
            try:
                with production.locked(run / "worker.lock", shared=True):
                    pass
            except BlockingIOError:
                pass
            else:
                if _check_state(run, item)["status"] in production.ACTIVE:
                    raise ConflictError("计算进程已退出，已保留登记记录。请核对本次运行。")
                return True
        if work or item["status"] != "waiting" or item["message"] != WAITING:
            _update(service, item, "waiting", WAITING)
    else:
        text = "本次自动登记已结束" if state["status"] == "succeeded" else "已处理本次保存项，续跑时会继续自动加入。"
        _update(service, item, "done", text)
    return False


def advance(service, item):
    """由唯一的后台登记进程调用。登记异常不发运行控制请求。"""
    try:
        return _advance(service, item)
    except _Stopped:
        return False
    except (ConflictError, ValidationError) as exc:
        blocked(service, item, str(exc))
    except (OSError, sqlite3.Error, RuntimeError, ValueError, KeyError, TypeError, IndexError, AttributeError):
        traceback.print_exc()
        blocked(service, item, "自动登记中断，请核对原运行或目录权限。此前登记的成果已保留。")
    return False
