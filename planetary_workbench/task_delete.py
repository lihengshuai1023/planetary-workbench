"""按任务归档。移动只接受本机刚预览且重新核验过的清单，永久清空单独确认。"""

import ctypes
import fcntl
import json
import os
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
import re
import secrets

from . import archive_files, data_cleanup, data_inventory, task_files
from .auditstate import fingerprint
from .domain import ConflictError, ValidationError
from .store import now


def _summary(key, rows):
    free = [item for item in rows if not item["protected"]]
    kept = [item for item in rows if item["protected"]]
    return dict(id=key, label=task_files.LABELS[key], count=len(free), bytes=sum(r["size"] for r in free),
                protected_count=len(kept), protected_bytes=sum(r["size"] for r in kept),
                examples=[r["path"] for r in (free or kept)[:3]], reasons=sorted({r["protected"] for r in kept}))


_ISOLATED = re.compile(r"\.cleanup-[0-9a-f]{32}")


def _paths(entry, batch):
    path = Path(archive_files.target_path(entry["path"]))
    if (str(path) != entry["path"] or task_files.TRASH in path.parts or path.parent == Path("/")
            or not re.fullmatch("[0-9a-f]{32}", batch)):
        raise ValidationError("任务文件路径或回收站记录无效")
    folder = path.parent / task_files.TRASH / batch
    if "isolated" in entry:
        stage = entry["isolated"]
        if (not isinstance(stage, dict) or not _ISOLATED.fullmatch(str(stage.get("folder")))
                or not isinstance(stage.get("attrs"), list) or len(stage["attrs"]) != 5
                or stage["attrs"][:-1] != entry["trash"][:-1]):
            raise ValidationError("清除中断记录无效，请核对回收站")
        folder /= stage["folder"]
    return path, folder / path.name


def _verify(info, expected, *, renamed=False):
    # 同盘重命名改变 ctime。只在移动完成的当下忽略该字段，立即记录新签名。
    if info is not None and info.st_nlink == 1:
        signature = archive_files.attrs(info)
        if (signature[:-1] == expected[:-1] if renamed else signature == expected):
            return signature
    raise ConflictError("文件已变化、缺失或存在硬链接，请核实后重新预览")


@contextmanager
def _locked_file(parent, name, expected):
    _verify(archive_files.regular_stat(parent, name), expected)
    fd = os.open(name, archive_files.READ_FLAGS, dir_fd=parent)
    try:
        _verify(os.fstat(fd), expected)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield fd
    finally:
        os.close(fd)


def _rename(source, dest, name):
    """在两个已打开的目录间移动，绝不替换同名内容。"""
    rename = getattr(ctypes.CDLL(None, use_errno=True), "renameat2", None)
    if not rename:
        raise ValidationError("当前系统不支持独占移动。请取消所有文件勾选后仅删除任务")
    raw = os.fsencode(name)
    if rename(source, raw, dest, raw, 1):  # RENAME_NOREPLACE
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), name)


@contextmanager
def _trash(parent, batch, *, create=False):
    with ExitStack() as stack:
        fd = parent
        for name in (task_files.TRASH, batch):
            if create:
                try:
                    os.mkdir(name, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            fd = os.open(name, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY, dir_fd=fd)
            stack.callback(os.close, fd)
        yield fd


@contextmanager
def _isolation(folder, name):
    if not _ISOLATED.fullmatch(name):
        raise ValidationError("无效的清除隔离目录")
    fd = os.open(name, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY, dir_fd=folder)
    try:
        yield fd
    finally:
        os.close(fd)


def _interrupted_cleanup(folder, entry):
    """只读核对同批次中断清除的隔离物。发现后只能逐项复核、还原。"""
    name = Path(entry["path"]).name
    candidate = None
    for sub in os.listdir(folder):
        if not _ISOLATED.fullmatch(sub):
            continue
        with _isolation(folder, sub) as fd:
            info = archive_files.regular_stat(fd, name)
            if info is None:
                continue  # 同一批次的另一件
            if candidate or archive_files.regular_stat(folder, name):
                raise ConflictError("回收站中存在同名文件，请先核对 " + name)
            candidate = dict(folder=sub, attrs=_verify(info, entry["trash"], renamed=True))
            if "isolated" in entry and candidate != entry["isolated"]:
                raise ConflictError("待还原的隔离文件已变化，请核对 " + name)
    return candidate


class RollbackFailed(ConflictError):
    """已离开原位置，不能当成一次未发生的移动。保留取回记录。"""
    restored = None


def _move(entry, batch, *, restore=False):
    path, _ = _paths(entry, batch)
    name = path.name
    expected = entry["trash"] if restore else entry["attrs"]
    with (archive_files.directory(path.parent) as parent,
          _trash(parent, batch, create=not restore) as trash, ExitStack() as stack):
        src, dest = (trash, parent) if restore else (parent, trash)
        if "isolated" in entry:
            if not restore or _interrupted_cleanup(trash, entry) != entry["isolated"]:
                raise ConflictError("清除隔离文件已变动，请重新核对回收站")
            src = stack.enter_context(_isolation(trash, entry["isolated"]["folder"]))
            expected = entry["isolated"]["attrs"]
        with _locked_file(src, name, expected) as fd:
            _rename(src, dest, name)
            try:
                after = _verify(archive_files.regular_stat(dest, name), expected, renamed=True)
                _verify(os.fstat(fd), after)
            except (OSError, ValueError) as exc:
                raise RollbackFailed("移动后文件身份不明。请检查磁盘和原路径，在回收站还原。") from exc
            try:
                os.fsync(dest)
                os.fsync(src)
            except OSError:
                # 只撤销仍为本次移动且未被替换的文件。撤销也会改变 ctime。
                try:
                    _verify(archive_files.regular_stat(dest, name), after)
                    _rename(dest, src, name)
                    back = _verify(archive_files.regular_stat(src, name), after, renamed=True)
                    entry["_rollback"] = _verify(os.fstat(fd), back)
                except (OSError, ValueError) as exc:
                    failure = RollbackFailed("文件移动中断，未能确认撤销。请检查磁盘和原路径，在回收站还原。")
                    if restore:
                        try:
                            _verify(archive_files.regular_stat(dest, name), after)
                            failure.restored = _verify(os.fstat(fd), after)
                        except (OSError, ValueError):
                            pass  # 原路径已变动，不能在重试时推断签名
                    raise failure from exc
                raise
            return after


def _record_restore(db, task_id, entry, restored):
    original = json.dumps(entry["attrs"])
    # 只有本次移入前的文件与上次还原结果完全一致时，才串联这两次移动。
    db.execute("""INSERT INTO task_restore_signatures(task_id,path,original,restored) VALUES(?,?,?,?)
        ON CONFLICT(task_id,path) DO UPDATE SET original=CASE
            WHEN restored=excluded.original THEN original ELSE excluded.original END, restored=excluded.restored""",
               (task_id, entry["path"], original, json.dumps(restored)))


def _restore_file(db, task_id, entry, batch):
    try:
        restored = _move(entry, batch, restore=True)
    except RollbackFailed as exc:
        if exc.restored:
            _record_restore(db, task_id, entry, exc.restored)
        raise
    _record_restore(db, task_id, entry, restored)


def _purge_file(entry, batch):
    if "isolated" in entry:
        raise ConflictError("清除中断，隔离中的文件只能还原")
    _, path = _paths(entry, batch)
    info = dict(zip(data_cleanup.IDENTITY, entry["trash"], strict=True), path=str(path), nlink=1)
    with archive_files.directory(path.parent) as parent, _locked_file(parent, path.name, entry["trash"]) as fd:
        try:
            data_cleanup._unlink_checked(parent, info)
        except (OSError, ValueError):
            if "_rollback" in info:
                entry["_rollback"] = _verify(os.fstat(fd), info["_rollback"])
            raise
        try:
            os.fsync(parent)
        except OSError:
            entry["_purged"] = True
            raise


def _archived(row):
    manifest = json.loads(row["manifest"])
    files = manifest["files"]
    return dict(task_id=row["task_id"], name=row["name"], deleted_at=row["deleted_at"],
                state=manifest["state"],
                moved_count=len(files), moved_bytes=sum(item["attrs"][2] for item in files),
                purged_count=manifest.get("purged_count", 0), purged_bytes=manifest.get("purged_bytes", 0),
                can_purge=bool(files) and not manifest.get("restore_only") and manifest["state"] in ("ready", "purging"))


_ARCHIVE = """SELECT d.*, t.name FROM deleted_tasks d JOIN tasks t ON d.task_id=t.id"""


class TaskDelete:
    def __init__(self, service):
        self.service = service
        self.store = service.store
        self.previews = {}

    @contextmanager
    def _guard(self, task_id, *, write=True, kernels=False):
        # 和后台执行、下载、缓存清理共用相同的锁。只在任务及引用均静止时核对。
        svc = self.service
        with svc.inventory.lock, ExitStack() as stack:
            try:
                for lock in (svc.catalog.lock, svc.searches.lock, svc.auxiliary.guard, svc.lola.lock, svc.laser.lock, svc.effective.lock, svc.smart.lock):
                    if not lock.acquire(blocking=False):
                        raise BlockingIOError()
                    stack.callback(lock.release)
                if ((svc.searches.active or {}).get("task_id") == task_id
                        or (svc.smart.active or {}).get("task_id")==task_id
                        or (svc.effective.job.get("task_id")==task_id and svc.effective.job.get("running"))
                        or svc.auxiliary.jobs.get(task_id, {}).get("status") == "running"
                        or any(job.status()["running"] for job in svc.laser.jobs.values())
                        or any(job.status()["running"] for job in svc.lola.jobs.values())):
                    raise BlockingIOError()
                for subdir, lock in (("", "auxiliary.lock"), ("production", "production.lock"),
                                     ("production", "delivery.lock"), ("production","horizontal.lock"),
                                     ("commands", "slot.lock"), ("control", "slot.lock")):
                    root = self.store.data_dir / subdir
                    if not write and not (root / lock).exists():
                        continue
                    parent = stack.enter_context(archive_files.directory(root, create=write))
                    stack.enter_context(data_cleanup._exclusive(parent, lock, create=write))
                db = stack.enter_context(self.store.connection())
                jobs = stack.enter_context(svc.transfers.store.connection())
                if write:
                    db.execute("BEGIN IMMEDIATE")
                    jobs.execute("BEGIN IMMEDIATE")
                    inventory = stack.enter_context(data_inventory._connection(svc.inventory.path))
                    inventory.execute("BEGIN IMMEDIATE")
                from .compute_queue import pending
                if kernels and (any(job.get("status")=="running" for job in svc.auxiliary.jobs.values())
                                or db.execute("SELECT 1 FROM compute_orders WHERE status IN ('ready','starting','running','linking') LIMIT 1").fetchone()):
                    raise ConflictError("请等待辅助文件准备和计算队列结束，或先暂停调度，再操作本地按景核")
                if pending(db,task_id):
                    raise ConflictError("此任务的计算队列仍在调度。请先暂缓等待项、暂停或取消在算项")
                if db.execute("""SELECT 1 FROM workflow_follows WHERE task_id=?
                              AND status IN ('waiting','registering','stopping')""",(task_id,)).fetchone():
                    raise ConflictError("此任务仍在后台接续，请先到「任务总览」停止等待，或等登记完成。")
                if db.execute("""SELECT 1 FROM production_registrations WHERE task_id=?
                              AND status IN ('waiting','registering')""", (task_id,)).fetchone():
                    raise ConflictError("此任务仍在自动登记，请先到「运行与成果」关闭自动登记，或等登记完成。")
                for conn, table in ((db, "runs"), (jobs, "download_jobs")):
                    if conn.execute(f"SELECT 1 FROM {table} WHERE task_id=? AND status IN ('queued','running')",
                                    (task_id,)).fetchone():
                        raise BlockingIOError()
            except BlockingIOError as exc:
                raise ConflictError("工作台有任务正在运行，请等待结束或先停止后再操作") from exc
            except OSError as exc:
                raise ValidationError("无法确认任务的写入锁，请检查工作台目录权限") from exc
            try:
                yield inventory if kernels else db
            except OSError as exc:
                raise ValidationError(f"文件操作未完成，请检查磁盘、目录权限或同名文件。{exc}") from exc

    def preview(self, task_id, body):
        if body != {}:
            raise ValidationError("预览仅接受任务编号")
        with self._guard(task_id, write=False):
            task = self.store.get_task(task_id)
            groups = task_files.collect(self.service, task_id)
            token = secrets.token_hex(32)
            expires = datetime.now(UTC) + timedelta(minutes=10)
            signatures = {k: fingerprint(rows) for k, rows in groups.items() if any(not r["protected"] for r in rows)}
            if len(self.previews) >= 64:
                self.previews.pop(next(iter(self.previews)))
            self.previews[token] = task_id, task["revision"], expires, signatures
            return dict(token=token, task_id=task_id, name=task["name"], revision=task["revision"],
                        updated_at=task["updated_at"], goal=task["goal"],
                        expires_at=expires.isoformat(),
                        categories=[_summary(k, rows) for k, rows in groups.items()
                                    if rows or k in ("downloads", "spice", "dem")])

    def execute(self, task_id, body):
        if (not isinstance(body, dict) or set(body) != {"confirm", "token", "categories"}
                or body["confirm"] is not True or not isinstance(body["token"], str)
                or not isinstance(body["categories"], list)
                or any(not isinstance(k, str) or k not in task_files.LABELS or k == "local" for k in body["categories"])
                or len(set(body["categories"])) != len(body["categories"])):
            raise ValidationError("请核实任务并明确选择要移入回收站的数据类别")
        keys = body["categories"]
        with self._guard(task_id) as db:
            ticket = self.previews.pop(body["token"], None)
            if not ticket or ticket[0] != task_id or ticket[2] <= datetime.now(UTC):
                raise ConflictError("删除预览已过期或不属于本任务，请重新预览")
            task = self.store.get_task(task_id)
            groups = task_files.collect(self.service, task_id) if keys else {}
            if task["revision"] != ticket[1] or any(
                    k not in ticket[3] or fingerprint(groups.get(k)) != ticket[3][k] for k in keys):
                raise ConflictError("任务、文件或共享关系已变化，请重新预览")
            entries = [dict(path=r["path"], attrs=r["attrs"]) for k in keys for r in groups[k] if not r["protected"]]
            if len(set(r["path"] for r in entries)) != len(entries):
                raise ValidationError("清单中存在重复路径，已停止")
            batch = secrets.token_hex(16)
            for entry in entries:
                path, _ = _paths(entry, batch)
                with archive_files.directory(path.parent) as parent:
                    _verify(archive_files.regular_stat(parent, path.name), entry["attrs"])
            manifest = dict(batch=batch, files=entries, state="moving" if entries else "ready")
            db.execute("INSERT INTO deleted_tasks VALUES (?,?,?)", (task_id, now(), json.dumps(manifest)))
            if entries:
                # 先持久化所有原路径和身份。进程异常退出后可以从回收站恢复部分完成的移动。
                version = db.execute("PRAGMA data_version").fetchone()[0]
                db.commit()
                db.execute("BEGIN IMMEDIATE")
                try:
                    if version != db.execute("PRAGMA data_version").fetchone()[0]:
                        raise ConflictError("任务引用发生变化，请重新预览")
                    for entry in entries:
                        entry["trash"] = _move(entry, batch)
                except RollbackFailed:
                    # 隐藏目录里可能还有文件。保留首次落盘的 moving 记录。
                    raise
                except (OSError, ValueError):
                    try:
                        for entry in reversed(entries):
                            if "_rollback" in entry:
                                _record_restore(db, task_id, entry, entry["_rollback"])
                            elif "trash" in entry:
                                _restore_file(db, task_id, entry, batch)
                    except (OSError, ValueError) as exc:
                        db.commit()
                        raise RollbackFailed("任务移动中断，请检查磁盘和同名文件，再到回收站还原。") from exc
                    db.execute("DELETE FROM deleted_tasks WHERE task_id=?", (task_id,))
                    db.commit()
                    raise
                manifest["state"] = "ready"
                db.execute("UPDATE deleted_tasks SET manifest=? WHERE task_id=?", (json.dumps(manifest), task_id))
            self.previews = {k: v for k, v in self.previews.items() if v[0] != task_id}
            return _archived(db.execute(_ARCHIVE + " WHERE d.task_id=?", (task_id,)).fetchone())

    def history(self):
        with self.store.connection() as db:
            return [_archived(row) for row in db.execute(_ARCHIVE + " ORDER BY d.deleted_at DESC")]

    def restore(self, task_id, body):
        if (not isinstance(body, dict) or set(body) not in ({"confirm"}, {"confirm", "deleted_at"})
                or body["confirm"] is not True
                or ("deleted_at" in body and not isinstance(body["deleted_at"], str))):
            raise ValidationError("请确认恢复此任务")
        return self._recover(task_id, stamp=body.get("deleted_at"))

    def purge(self, task_id, body):
        if (not isinstance(body, dict) or set(body) != {"confirm", "deleted_at"}
                or body["confirm"] is not True or not isinstance(body["deleted_at"], str)):
            raise ValidationError("请核对归档时间并确认永久清空已选数据")
        return self._recover(task_id, stamp=body["deleted_at"], purge=True)

    def _recover(self, task_id, *, stamp=None, purge=False):
        with self._guard(task_id) as db:
            row = db.execute(_ARCHIVE + " WHERE d.task_id=?", (task_id,)).fetchone()
            if not row:
                raise KeyError("回收站中没有该任务")
            summary = _archived(row)
            if stamp is not None and stamp != row["deleted_at"]:
                raise ConflictError("此任务已重新移入回收站，请刷新后核对最新批次")
            if purge and not summary["can_purge"]:
                raise ConflictError("回收站记录已更改或没有可清空的文件，请刷新")
            manifest = json.loads(row["manifest"])
            batch, state = manifest["batch"], manifest["state"]
            to_move, trash_paths = [], []
            for entry in manifest["files"]:
                path, target = _paths(entry, batch)
                with archive_files.directory(path.parent) as parent:
                    isolated = None
                    try:
                        with _trash(parent, batch) as trash:
                            info = archive_files.regular_stat(trash, path.name)
                            if (state == "purging" and info is None) or "isolated" in entry:
                                isolated = _interrupted_cleanup(trash, entry)
                    except FileNotFoundError as exc:
                        if state == "purging" or "isolated" in entry:
                            raise ConflictError("清除目录不可用，请检查磁盘后重新核对") from exc
                        info = None
                    if isolated:
                        if purge:
                            db.execute("UPDATE deleted_tasks SET manifest=json_set(manifest,'$.restore_only',1) "
                                       "WHERE task_id=?", (task_id,))
                            db.commit()
                            raise ConflictError("清除中断，隔离中的文件仍在。请先还原任务。")
                        if archive_files.regular_stat(parent, path.name) is not None:
                            raise ConflictError(f"原位置已有文件，请先移开同名文件再恢复。{path}")
                        entry["isolated"] = isolated
                        to_move.append(entry)
                        trash_paths.append(str(_paths(entry, batch)[1]))
                        continue
                    if "isolated" in entry and info is not None:
                        raise ConflictError("回收站中存在同名文件，请先核对 " + path.name)
                    if info is None and state == "purging":
                        # 上次清空在写回状态前中断。转为还原时，不能让重启后的
                        # 恢复流程误以为已清除的文件还在原位置。
                        manifest["purged_count"] = manifest.get("purged_count", 0) + 1
                        manifest["purged_bytes"] = manifest.get("purged_bytes", 0) + entry["attrs"][2]
                        continue
                    if info is None and state in ("moving", "restoring"):
                        _verify(archive_files.regular_stat(parent, path.name), entry["attrs"], renamed=True)
                        continue
                    if not purge and archive_files.regular_stat(parent, path.name) is not None:
                        raise ConflictError(f"原位置已有文件，请先移开同名文件再恢复。{path}")
                    if state == "moving":
                        entry["trash"] = _verify(info, entry["attrs"], renamed=True)
                    _verify(info, entry["trash"])
                    to_move.append(entry)
                    trash_paths.append(str(target))
            if to_move:
                task_files.check_trash(self.service, task_id, trash_paths)
                manifest["state"] = "purging" if purge else "restoring"
                manifest["files"] = to_move
                db.execute("UPDATE deleted_tasks SET manifest=? WHERE task_id=?", (json.dumps(manifest), task_id))
                version = db.execute("PRAGMA data_version").fetchone()[0]
                for index, entry in enumerate(to_move):
                    if not index or not purge:
                        # 先持久化恢复范围和上一个文件已核验的还原签名，防止
                        # 下一次移动被中断后丢失凭据。绝不从原位置推测新签名。
                        db.commit()
                        db.execute("BEGIN IMMEDIATE")
                        if version != db.execute("PRAGMA data_version").fetchone()[0]:
                            raise ConflictError("任务引用发生变化，请刷新回收站后重试")
                    try:
                        if purge:
                            _purge_file(entry, batch)
                        else:
                            _restore_file(db, task_id, entry, batch)
                    except (OSError, ValueError):
                        # 只记本次持锁复核的签名和已完成项，后续操作仍需完整比对。
                        if "_rollback" in entry:
                            if "isolated" in entry:
                                entry["isolated"]["attrs"] = entry.pop("_rollback")
                            else:
                                entry["trash"] = entry.pop("_rollback")
                        if purge:
                            index += int(entry.pop("_purged", False))
                            manifest["purged_count"] = manifest.get("purged_count", 0) + index
                            manifest["purged_bytes"] = manifest.get("purged_bytes", 0) + sum(
                                item["attrs"][2] for item in to_move[:index])
                        manifest["files"] = to_move[index:]
                        if not manifest["files"]:
                            manifest["state"] = "ready"
                        db.execute("UPDATE deleted_tasks SET manifest=? WHERE task_id=?", (json.dumps(manifest), task_id))
                        db.commit()
                        raise
            if purge:
                manifest.update(purged_count=summary["purged_count"] + summary["moved_count"],
                                purged_bytes=summary["purged_bytes"] + summary["moved_bytes"],
                                state="ready", files=[])
                db.execute("UPDATE deleted_tasks SET manifest=? WHERE task_id=?", (json.dumps(manifest), task_id))
                return dict(task_id=task_id, name=row["name"], purged_count=manifest["purged_count"],
                            purged_bytes=manifest["purged_bytes"])
            db.execute("DELETE FROM deleted_tasks WHERE task_id=?", (task_id,))
            return dict(task_id=task_id, name=row["name"], restored_count=len(to_move),
                        purged_count=manifest.get("purged_count", 0))
