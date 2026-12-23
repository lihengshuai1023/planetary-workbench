"""Local, dated CK/SPK files have a separate, reversible path out of an ISIS tree."""

import secrets
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from . import archive_files, data_cleanup as cleanup, data_inventory, task_delete, task_files
from .domain import ConflictError, ValidationError
from .store import now


def _check(entry):
    if not entry or entry.get("cleanup") != "kernel" or not entry.get("external_kernel"):
        raise ValidationError((entry or {}).get("cleanup_hint") or "当前不能独立回收此文件")
    path = Path(entry["path"])
    if (entry["id"] != data_inventory._key(path) or len(path.parents) < 4
            or path.parents[1].name != "kernels" or not data_inventory._scene_kernel(path, path.parents[2].name)
            or entry["status"] != "present" or entry["nlink"] != 1 or entry.get("locked")):
        raise ValidationError("请重新核对按景核文件的类型、路径及锁定状态")
    magic = b"DAF/CK" if path.suffix == ".bc" else b"DAF/SPK"
    with archive_files.directory(path.parent) as parent, cleanup._read_checked(parent, entry, magic):
        return task_files._signature(entry)


def _reason(error):
    if isinstance(error, (ConflictError, ValidationError)):
        return str(error)
    if isinstance(error, FileExistsError):
        return "目标已有同名文件，未覆盖。请先核对原目录。"
    if isinstance(error, PermissionError):
        return "没有目录写权限。请核对 ISIS 数据目录权限。"
    return "请核对文件是否已移动、被占用或受到权限限制"


def _confirm(payload, key):
    if (not isinstance(payload, dict) or set(payload) != {key, "confirm"}
            or not isinstance(payload[key], str) or payload["confirm"] is not True):
        raise ValidationError("请核对本地按景核的操作范围并明确确认")
    return payload[key]


def _save(db, report):
    rows = report["items"]
    for field, state in (("trashed_count", "trashed"), ("removed_count", "removed"),
                         ("skipped_count", "skipped"), ("restored_count", "restored")):
        report[field] = sum(i["status"] == state for i in rows)
    report["released_bytes"] = sum(i["released_bytes"] for i in rows)
    report["status"] = "completed"
    cleanup._record(db, report)


class KernelTrash:
    def __init__(self, service):
        self.service = service
        self.inventory = service.inventory
        self.previews = {}

    def preview(self, payload):
        ids = cleanup._selection(payload)
        with self.inventory.lock:
            old = {item["id"]: item for item in self.inventory.entries(ids)}
            if len(old) != len(ids) or not self.inventory.refresh()["complete"]:
                raise ValidationError("请更新索引并处理扫描提示，再回收本地按景核")
            rows = {item["id"]: item for item in self.inventory.entries(ids)}
            items = []
            for key in ids:
                original = old[key]
                row = dict(id=key, path=original["path"], task_ids=original["task_ids"],
                           size=original["size"], eligible=False, estimated_bytes=0)
                try:
                    entry = rows.get(key)
                    if original.get("cleanup") != "kernel":
                        raise ValidationError(original.get("cleanup_hint") or "请先更新索引")
                    signature = _check(entry)
                    if cleanup._version([original]) != cleanup._version([entry]):
                        raise ValidationError("索引更新后文件有变化，请重新预览")
                    row.update(eligible=True, attrs=signature, estimated_bytes=entry["allocated_bytes"],
                               reason="从本机 ISIS 目录移至同盘回收站。其他软件也将无法从原位置读取该核。")
                except (ValueError, OSError) as exc:
                    row["reason"] = _reason(exc)
                items.append(row)
            token = secrets.token_urlsafe(32)
            current = time.monotonic()
            self.previews = {k: v for k, v in self.previews.items() if v[0] > current}
            if len(self.previews) >= 16:
                self.previews.pop(next(iter(self.previews)))
            self.previews[token] = (current + cleanup.PREVIEW_SECONDS, items, rows)
            count = sum(i["eligible"] for i in items)
            return dict(operation="kernel", token=token, items=[dict(i) for i in items],
                        expires_at=(datetime.now(UTC) + timedelta(seconds=cleanup.PREVIEW_SECONDS)).isoformat(),
                        eligible_count=count, protected_count=len(items) - count,
                        estimated_bytes=sum(i["estimated_bytes"] for i in items))

    def move(self, payload):
        token = _confirm(payload, "token")
        with self.inventory.lock:
            plan = self.previews.pop(token, None)
            if not plan or plan[0] <= time.monotonic():
                raise ConflictError("按景核预览已失效，请重新预览")
            _, items, previous = plan
            if not any(i["eligible"] for i in items):
                raise ValidationError("没有符合条件的本地按景核")
            batch = secrets.token_hex(16)
            report = dict(id=batch, operation="kernel", created_at=now(), status="running",
                          removed_count=0, released_bytes=0, skipped_count=0, trashed_count=0, restored_count=0,
                          items=[dict(i, status="pending" if i["eligible"] else "skipped",
                                      released_bytes=0) for i in items])
            with self.service.task_delete._guard("", kernels=True) as db:
                # Persist the original signatures first, to recover even a partially moved batch.
                cleanup._record(db, report)
                db.execute("BEGIN IMMEDIATE")
                scan = task_files._scan(self.service, "", {})
                locked = task_files._finish(self.service, scan)
                latest = {i["id"]: i for i in self.inventory.entries(previous)}
                for item in report["items"]:
                    if not item["eligible"]:
                        continue
                    key = item["id"]
                    try:
                        if scan.problems or key in locked or key not in latest:
                            raise ValidationError("文件已锁定、扫描不完整或索引发生变化，请重新核对")
                        if cleanup._version([previous[key]]) != cleanup._version([latest[key]]):
                            raise ValidationError("预览后文件或使用记录发生变化")
                        if _check(scan.files.get(key)) != item["attrs"]:
                            raise ValidationError("预览后本地核文件发生变化")
                        item["trash"] = task_delete._move(item, batch)
                        item.update(status="trashed", reason="已移入同盘回收站，可还原或永久清除")
                    except (OSError, ValueError) as exc:
                        item.update(status="skipped", reason=_reason(exc))
                _save(db, report)
            self.inventory.refresh()
            return report

    def restore(self, payload):
        return self._finish(payload, restore=True)

    def purge(self, payload):
        return self._finish(payload, restore=False)

    def _finish(self, payload, *, restore):
        batch = _confirm(payload, "id")
        with self.inventory.lock, self.service.task_delete._guard("", kernels=True) as db:
            report = self.service.cleanup.history(batch)
            if report.get("operation") != "kernel" or not (report["trashed_count"] or report["status"] == "running"):
                raise ConflictError("这次记录中没有待处理的按景核")
            scan = task_files._scan(self.service, "", {})
            pending = []
            for item in report["items"]:
                if item["status"] not in ("trashed", "pending"):
                    continue
                path, trash = task_delete._paths(item, batch)
                key = data_inventory._key(trash)
                if (data_inventory._key(path) != item["id"] or len(path.parents) < 4
                        or path.parents[1].name != "kernels" or not data_inventory._scene_kernel(path, path.parents[2].name)):
                    raise ValidationError("按景核回收记录与原路径不符")
                if item["status"] == "pending":
                    # An interrupted move may have committed the rename before the final report.
                    if not restore:
                        raise ValidationError("上次回收中断，请先还原并核对原文件")
                    with archive_files.directory(path.parent) as parent:
                        info = archive_files.regular_stat(parent, path.name)
                        if info is not None:
                            task_delete._verify(info, item["attrs"])
                            item.update(status="skipped", reason="原文件未移走")
                            continue
                        with task_delete._trash(parent, batch) as folder:
                            item["trash"] = task_delete._verify(archive_files.regular_stat(folder, path.name),
                                                               item["attrs"], renamed=True)
                    item["status"] = "trashed"
                if key in scan.files or db.execute("SELECT 1 FROM activity_tasks WHERE id=?", (key,)).fetchone():
                    item["reason"] = "回收站文件已被重新引用，请先检查任务"
                    continue
                if not restore:
                    # The path may have been added to a job or command while the file was away.
                    if (item["id"] in scan.files
                            or db.execute("SELECT 1 FROM activity_tasks WHERE id=?", (item["id"],)).fetchone()):
                        item["reason"] = "原路径已有文件或任务引用。请先核对原目录和任务。"
                        continue
                    scan._add(path, None, "other", "原核路径")
                    scan.files[item["id"]]["scene_kernel"] = True
                scan._add(trash, None, "other", "回收站")
                scan.files[key]["scene_kernel"] = True  # include in saved command input checks
                pending.append((item, path, key))
            locked = task_files._finish(self.service, scan)
            for item, path, key in pending:
                record = scan.files[key]
                try:
                    # A completed run can own the enclosing directory without referring to this file.
                    if (scan.problems or key in locked or item["id"] in locked or len(record["task_ids"]) > 1
                            or set(record["reasons"]) - {"辅助目录引用"} or record.get("resume_runs")
                            or any(parent in scan.linked_dirs for parent in path.parents)):
                        raise ValidationError("文件或目录受保护，请先核对任务、目录引用和锁定状态")
                    if not restore:
                        original = scan.files[item["id"]]
                        if (original["status"] != "missing"
                                or set(original["reasons"]) - {"辅助目录引用", "文件缺失"}):
                            raise ValidationError("原路径已变化或被重新引用，请核对后再操作")
                    if restore:
                        task_delete._move(item, batch, restore=True)
                        item.update(status="restored", reason="已还原到原目录")
                    else:
                        task_delete._purge_file(item, batch)
                        item.update(status="removed", reason="已永久清除", released_bytes=item["estimated_bytes"])
                except (ValueError, OSError) as exc:
                    item["reason"] = _reason(exc)
            _save(db, report)
        self.inventory.refresh()
        return report
