"""区分丢失工作进程后的临时副本、正式成果与可恢复断点。

正常退出仍由 TemporaryDirectory 回收。清理界面只能处理有记录的新作业，
不按目录名推测旧文件归属，也不递归删除工作目录。
"""
import errno
import fcntl
import json
import os
import re
import stat
import tempfile
from contextlib import contextmanager
from pathlib import Path

from .archive_files import READ_FLAGS, attrs, directory, identity, regular_stat
from .domain import ValidationError

PLANS = {"commands": "plan.json", "production": "snapshot.json"}
FINAL = {"interrupted", "paused", "failed", "cancelled", "partial", "succeeded"}
STAGE = "中断遗留临时文件"


def storage_hint(exc=None, *, tool_log=""):
    """区分用户配额和文件系统空间。外部工具只根据明确的系统诊断提供提示。"""
    code = exc.errno if isinstance(exc, OSError) else None
    if code == errno.EDQUOT or "Disk quota exceeded" in tool_log:
        return "写入达到磁盘配额上限。磁盘有剩余空间时也可能发生。请检查任务库和临时目录的配额，释放空间或增加配额后再试。"
    if code == errno.ENOSPC or "No space left on device" in tool_log:
        return "磁盘空间或可用文件数不足。请检查任务库和临时目录，腾出空间后再试。"
    return ""


def _regular(info):
    if (info is None or not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1 or info.st_uid != os.geteuid()):
        raise ValidationError("临时文件归属无法核实")
    return info


def _record(run, work):
    area = run.parent.parent.name
    folder = work.lstat()
    if (not stat.S_ISDIR(folder.st_mode) or folder.st_uid != os.geteuid() or folder.st_mode & 0o077
            or area not in PLANS or folder.st_dev != run.lstat().st_dev):
        raise ValidationError("工作目录归属不符")
    return {"schema": 1, "area": area, "task": run.parent.name, "run": run.name,
            "directory": work.name, "identity": identity(folder),
            "worker": identity(_regular((run / "worker.lock").lstat())),
            "plan": attrs(_regular((run / PLANS[area]).lstat()))}


def _marker(work):
    return work.with_name("." + work.name + ".owner.json")


@contextmanager
def workspace(run):
    """租约只读。外部命令可继承租约，不授予写入作业或锁文件的权限。"""
    with tempfile.TemporaryDirectory(dir=run, prefix="working-") as folder:
        work = Path(folder)
        # 独立算子和临时复算目录没有任务锁或清单，沿用原来的退出回收行为。
        # 绝不让无归属工作区进入管理中心的清理范围。
        if run.parent.parent.name not in PLANS:
            yield folder, ()
            return
        marker = _marker(work)
        record = _record(run, work)
        with os.fdopen(os.open(marker, os.O_EXCL | os.O_CREAT | os.O_WRONLY, 0o600), "wb") as out:
            out.write(json.dumps(record, sort_keys=True).encode())
            out.flush()
            own = os.fstat(out.fileno())
        try:
            with os.fdopen(os.open(marker, READ_FLAGS), "rb") as stream:
                lease = stream.fileno()
                fcntl.flock(lease, fcntl.LOCK_SH)
                if not os.path.samestat(os.fstat(lease), own):
                    raise ValidationError("作业临时目录记录已变化")
                yield folder, (lease,)
        finally:
            if marker.exists() and os.path.samestat(marker.lstat(), own):
                marker.unlink()


def workspace_for(root, path):
    if not path.is_relative_to(root):
        return None
    parts = path.relative_to(root).parts
    if (len(parts) < 5 or parts[0] not in PLANS or not re.fullmatch("[a-f0-9-]{32,36}", parts[1])
            or not re.fullmatch("[a-f0-9]{32}", parts[2])
            or not re.fullmatch("working-[a-z0-9_]{8}", parts[3])
            or ".." in parts or any(part.startswith(".") or part.endswith(".lock") for part in parts[4:])):
        return None
    return root.joinpath(*parts[:4])


@contextmanager
def _locked(parent, name, limit=0):
    with os.fdopen(os.open(name, READ_FLAGS, dir_fd=parent), "rb") as stream:
        info = _regular(os.fstat(stream.fileno()))
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if not os.path.samestat(info, _regular(regular_stat(parent, name))):
            raise ValidationError("临时作业记录已替换")
        yield stream.read(limit), info


@contextmanager
def inactive(work):
    """启动或续算也要取得同一 worker.lock。租约额外保护尚未退出的子进程。"""
    run = work.parent
    with (directory(run) as folder, directory(work) as child,
          _locked(folder, "worker.lock") as (_, lock),
          _locked(folder, _marker(work).name, 2049) as (data, lease)):
        if len(data) > 2048 or lease.st_mode & 0o077:
            raise ValidationError("临时作业归属记录无效")
        meta = _record(run, work)
        if (json.loads(data) != meta or meta["identity"] != identity(os.fstat(child))
                or meta["worker"] != identity(lock)):
            raise ValidationError("临时作业归属或原始方案已变化")
        with os.fdopen(os.open("state.json", READ_FLAGS, dir_fd=folder), "rb") as stream:
            info = _regular(os.fstat(stream.fileno()))
            if info.st_size > 16 * 1024**2:
                raise ValidationError("作业状态过大")
            state = json.loads(stream.read(info.st_size + 1))
            if (not isinstance(state, dict) or state.get("id") != run.name or state.get("task_id") != run.parent.name
                    or state.get("status") not in FINAL or attrs(info) != attrs(_regular(regular_stat(folder, "state.json")))):
                raise ValidationError("作业尚未结束，请先在运行记录核对中断状态")
        yield (lease.st_ctime_ns, info.st_ctime_ns, info.st_dev)


def eligible(info, window):
    return (window and info is not None and info.st_dev == window[2] and info.st_nlink == 1
            and info.st_uid == os.geteuid() and stat.S_ISREG(info.st_mode)
            and window[0] <= info.st_ctime_ns <= window[1])

