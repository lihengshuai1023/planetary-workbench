"""继承独占锁的月球后台执行器。逐步验收并原子发布，始终保留原片。"""

import fcntl
import hashlib
import os
import re
import resource
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

from .archive_files import attrs
from .auditstate import atomic_json
from .camera_diagnostic import isolated_environment
from .domain import ValidationError
from .production import (
    artifact,
    checkpoint_info,
    digest,
    directory,
    document,
    inspect_report,
    locked,
    parent_hashes,
    request_for,
    snapshot_for,
)
from .production_inputs import check_source
from . import production_checkpoints as checkpoints
from .production_plan import RESERVE, auxiliary_signatures, options, processing_steps
from .production_tools import STAGES, ToolError
from .store import now

TIMEOUTS = {
    "stereo": 8 * 3600,
    "parallel_stereo": 8 * 3600,
    "bundle_adjust": 2 * 3600,
    "point2dem": 2 * 3600,
    "mapproject_single": 2 * 3600,
    "python": 3600,
    "campt": 180,
    "spiceinit": 300,
}
LOG_LIMIT = 4 * 1024**2
STEREO_STATUS = {
    "PREPROCESSING": "预处理与配准",
    "LOW-RESOLUTION CORRELATION": "低分辨率匹配",
    "CORRELATION": "密集匹配",
    "REFINEMENT": "亚像元细化",
    "FILTERING": "视差过滤",
    "TRIANGULATION": "三角交会",
}


def progress_label(tool, tail, work=None):
    if tool == "parallel_stereo" and work:
        path = work / "pair" / "run-stereo-status.txt"
        names = {
            "stereo_corr": "密集匹配",
            "stereo_blend": "瓦片融合",
            "stereo_rfne": "亚像元细化",
            "stereo_fltr": "视差过滤",
            "stereo_tri": "三角交会",
        }
        try:
            if path.is_file() and not path.is_symlink():
                with path.open("rb") as status:
                    line = status.read(2048).decode("ascii", "ignore").strip().splitlines()
                fields = line[-1].split() if line else []
                if len(fields) == 3 and fields[0] in names and fields[1].isdigit() and fields[2].isdigit():
                    done, total = map(int, fields[1:])
                    if 0 <= done < total:
                        return f"{names[fields[0]]} · 已完成 {done}/{total} 块"
        except OSError:
            pass  # 工具可能正在切换阶段
    if tool in ("stereo", "parallel_stereo"):
        stages = re.findall(r"Stage \d+ --> ([A-Z -]+)", tail)
        if stages:
            return STEREO_STATUS.get(stages[-1].strip(), "")
    return ""


class Stop(Exception):
    def __init__(self, action):
        self.status = "paused" if action == "pause" else "cancelled"


def signal_session(leader, sig):
    # parallel_stereo 的瓦片作业有独立进程组，保留了本次 Popen 创建的独立会话。
    # 先筛选会话，再用 pidfd 二次确认成员，避免向复用 PID 的其他作业发信号。
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        try:
            if os.getsid(pid) != leader or os.getpgid(pid) == leader:
                continue
            if hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal"):
                fd = os.pidfd_open(pid)
                try:
                    if os.getsid(pid) == leader:
                        signal.pidfd_send_signal(fd, sig)
                finally:
                    os.close(fd)
            elif os.getsid(pid) == leader:
                os.kill(pid, sig)
        except (ProcessLookupError, PermissionError):
            continue
    try:
        os.killpg(leader, sig)
    except ProcessLookupError:
        pass


def stop_group(proc):
    signal_session(proc.pid, signal.SIGTERM)
    try:
        proc.wait(timeout=3)
    except subprocess.TimeoutExpired:
        pass
    signal_session(proc.pid, signal.SIGKILL)
    proc.wait()


def _read_tail(stream, size):
    stream.flush()
    end = os.fstat(stream.fileno()).st_size
    return os.pread(stream.fileno(), min(size, end), max(0, end - size)).decode("utf8", "replace")


class Worker:
    def __init__(self, run, fds, expected):
        self.run = run
        self.fds = fds
        self.state = document(run / "state.json")
        self.plan = snapshot_for(run, self.state)
        if self.state["hash"] != expected:
            raise ValidationError("进程与冻结方案不一致")
        self.opts = options(self.plan["options"])
        self.network_hashes = {}
        if "control_network" in self.opts:
            from .network_adjustment import check_pair
            pair = self.plan.get("control_network")
            check_pair(pair, self.opts, self.plan["images"])
            self.network_hashes = {i["id"]: i["sha256"] for i in pair["images"]}
        if processing_steps(self.opts, self.plan["images"]) != self.plan["steps"]:
            raise ValidationError("实算依赖图与冻结方案不一致")
        self.grid = self.plan["grids"].get("output")
        self.env = self.plan["environment"]
        self.sources = self.plan["images"] + ([self.plan["reference"]] if self.plan["reference"] else [])
        self.last_check = 0
        self.stop = False
        self.mosaic_cache = None
        self.phase = None

    def save(self, **changes):
        if "activity" in changes:
            changes.setdefault("command_started_at", None)
        self.state.update(changes, updated_at=now())
        atomic_json(self.run / "state.json", self.state)

    def log(self, text):
        path = self.run / "commands.log"
        if path.exists() and path.stat().st_size > LOG_LIMIT:
            path.replace(self.run / "commands.previous.log")
        with path.open("a", encoding="utf8") as stream:
            stream.write(f"\n[{now()}] {text}\n")

    def poll(self, boundary=False):
        if self.stop:
            raise Stop("cancel")
        stamp = time.monotonic()
        if boundary or stamp - self.last_check > 0.25:
            self.last_check = stamp
            request = request_for(self.run)
            if request == "cancel" or (request == "pause" and boundary):
                raise Stop(request)
            if shutil.disk_usage(self.run).free < RESERVE:
                raise ValidationError("可用磁盘低于安全余量 512 MiB，已停止当前步骤")

    def copy(self, source, name, expected=None):
        target = self.work / name
        sha = hashlib.sha256()
        with source.open("rb") as src, target.open("xb") as dst:
            while block := src.read(4 * 1024**2):
                self.poll()
                dst.write(block)
                sha.update(block)
        if expected is not None and sha.hexdigest() != expected:
            raise ValidationError("制作工作副本时发现源文件与冻结摘要不一致")

    def input(self, record, name):
        source = check_source(record)
        self.copy(source, name, self.state["input_hashes"][record["id"]])
        check_source(record)

    def dependency(self, index, name, role="product"):
        from .data_inventory import record_use
        parent = self.parents[index]
        result = next(item for item in self.state["completed"] if item["id"] == parent)
        primary = next(f for f in result["files"] if f["role"] == role)
        source = artifact(directory(self.run / "results", parent), primary)
        self.copy(source, name, primary["sha256"])
        record_use(self.run.parents[2], source, self.state["task_id"])
        return primary["sha256"]

    def deliver(self, filename, name, role="product"):
        source = self.work / filename
        target = self.out / name
        if (
            not source.is_file()
            or source.resolve() != source
            or not source.stat().st_size
            or target.exists()
            or target.parent != self.out
        ):
            raise ValidationError(f"步骤未生成完整的 {filename}")
        source.rename(target)
        with target.open("rb") as stream:
            os.fsync(stream.fileno())
        info = target.stat()
        self.files.append(
            {
                "name": name,
                "size": info.st_size,
                "attrs": attrs(info),
                "role": role,
                "sha256": digest(target, self.poll),
            }
        )

    def command(self, tool, *arguments):
        if tool not in self.step["tools"]:
            raise ValidationError("命令不属于当前步骤")
        binary = Path(self.env["prefix"]) / "bin" / tool
        if attrs(binary.stat()) != self.env["tools"][tool]:
            raise ValidationError(f"{tool} 已发生变化，请重新检查工具环境")
        self.poll()
        command = [str(binary), *arguments]
        timeout = TIMEOUTS.get(tool, 1800)
        stamp = time.monotonic()
        self.log(shlex.join(command))
        started = now()
        label = f"{self.step['label']} · {tool}"
        if self.phase:
            label += " · " + self.phase
        self.save(activity=label, command_started_at=started)
        next_update = stamp + 3
        with tempfile.TemporaryFile(dir=self.work) as log:
            proc = subprocess.Popen(
                command,
                cwd=self.work,
                env=self.child_env,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                pass_fds=self.fds,
                start_new_session=True,
            )
            try:
                while proc.poll() is None:
                    self.poll()
                    if self.mosaic_cache and time.monotonic() >= next_update:
                        update = checkpoints.progress(self)
                        if update and update != self.state.get("checkpoint"):
                            self.save(checkpoint=update)
                        next_update = time.monotonic() + 1
                    if tool in ("stereo", "parallel_stereo") and time.monotonic() >= next_update:
                        phase = progress_label(tool, _read_tail(log, 16384), self.work)
                        if phase and self.state["activity"] != label + " · " + phase:
                            self.save(activity=label + " · " + phase, command_started_at=started)
                        next_update = time.monotonic() + 3
                    if time.monotonic() - stamp > timeout:
                        raise ToolError(f"{tool} 超过 {timeout} 秒时限，已终止")
                    if os.fstat(log.fileno()).st_size > 64 * 1024**2:
                        raise ToolError(f"{tool} 日志超出限制")
                    try:
                        proc.wait(timeout=0.25)
                    except subprocess.TimeoutExpired:
                        pass
            except BaseException:
                stop_group(proc)
                raise
            finally:
                tail = _read_tail(log, 12000).replace("\r", "\n")
                if tool == "bundle_adjust" and self.network_hashes and os.fstat(log.fileno()).st_size > 12000:
                    # 匹配文件的读入记录在开头，后面有时会被逐点进度挤出日志尾部。
                    head = os.pread(log.fileno(), 8192, 0).decode("utf8", "replace")
                    tail = head.split("Triangulating:", 1)[0] + "\n…\n" + tail
                elapsed = round(time.monotonic() - stamp, 3)
                self.log(f"{tool} · 退出码 {proc.returncode} · {elapsed} s\n" + tail)
                self.commands.append({"argv": command, "returncode": proc.returncode, "seconds": elapsed})
                if self.mosaic_cache:
                    update = checkpoints.progress(self)
                    if update:
                        self.save(checkpoint=update)
        if proc.returncode == 77 and self.mosaic_cache:
            self.poll(True)
        if proc.returncode:
            raise ToolError(
                f"{tool} 退出码 {proc.returncode}，" + (tail.strip()[-1400:] or "请查看工具日志")
            )
        return tail

    def inputs(self):
        self.save(status="running", activity="检查源文件与输入摘要", active_step=None)
        for record in self.sources:
            self.poll(True)
            source = check_source(record)
            previous = self.state["input_hashes"].get(record["id"])
            checksum = digest(source, self.poll)
            if record["id"] in self.network_hashes and self.network_hashes[record["id"]] != checksum:
                raise ValidationError(f"{source.name} 与构建控制网时的 SHA-256 不一致，请重新建网")
            if previous and previous != checksum:
                raise ValidationError(f"{source.name} 的内容与原运行不一致")
            if record.get("pixel_md5"):
                md5 = hashlib.md5(usedforsecurity=False)
                with source.open("rb") as stream:
                    stream.seek(record["pixel_offset"])
                    while block := stream.read(4 * 1024**2):
                        self.poll()
                        md5.update(block)
                if md5.hexdigest() != record["pixel_md5"]:
                    raise ValidationError("NAC 原始像元 MD5 与归档标签不一致")
            check_source(record)
            self.state["input_hashes"][record["id"]] = checksum
            self.save()
        for image in self.plan["images"]:
            for key in ("fallback", "scene_kernels"):
                for f in image.get(key, {}).values():
                    check_source(f)
        self.verify_environment()
        self.track_inputs()

    def track_inputs(self):
        from .data_inventory import record_use
        from .auxiliary_files import FilePlan, nac_settings

        paths = [s["path"] for s in self.sources]
        for image in self.plan["images"]:
            for key in ("fallback", "scene_kernels"):
                paths.extend(f["path"] for f in image.get(key, {}).values())
        root = self.env.get("isisdata")
        if root and self.opts["mode"] != "mosaic":
            # 也记录直接从原 ISISDATA 使用的依赖，统计故障不改变生产结果。
            used = FilePlan(Path(self.env["prefix"]), [Path(root)], online=False)
            try:
                for image in self.plan["images"]:
                    if image["sensor"] == "nac" and image["level"] == "edr":
                        image = {**image, **nac_settings(Path(image["path"]))}
                    used.add_image(image, self.opts["mode"])
                paths.extend(Path(f["path"]).resolve() for f in used.files.values())
            except (KeyError, TypeError, ValueError, OSError, RuntimeError):
                pass
        record_use(self.run.parents[2], paths, self.state["task_id"])

    def verify_environment(self):
        current = auxiliary_signatures(self.env["isisdata"], self.plan["images"], self.opts["mode"])
        if current != self.env["auxiliary"]:
            raise ValidationError("定标数据或核文件在运行期间发生变化，请重新检查方案")
        for tool, signature in self.env["tools"].items():
            if attrs((Path(self.env["prefix"]) / "bin" / tool).stat()) != signature:
                raise ValidationError(f"{tool} 与预览版本不一致")

    def inspect_previous(self):
        self.save(activity="核对已完成步骤")
        verified = []
        for step in self.plan["steps"]:
            folder = self.run / "results" / step["id"]
            if not folder.exists():
                break
            verified.append(inspect_report(self.run, self.state, step, verified, full=True, poll=self.poll))
        old = self.state["completed"]
        if verified[: len(old)] != old:
            raise ValidationError("已完成步骤丢失或被改写，后续依赖失效，请重新运行")
        point = checkpoint_info(self.state.get("checkpoint"))
        if point and any(record["kind"] == point["kind"] for record in verified):
            # 步骤已发布而状态文件尚未更新时进程中断。
            checkpoints.clear(self, point["kind"])
            point = None
        pending = self.plan["steps"][len(verified):]
        if point and (not pending or point["kind"] != pending[0]["kind"]):
            point = None
        self.save(completed=verified, checkpoint=point)

    def execute(self, step):
        self.step = step
        self.mosaic_cache = None
        self.phase = None
        self.parents = step["dependencies"]
        self.image = self.plan["images"][step["index"]] if step["index"] is not None else None
        self.commands = []
        self.files = []
        started = now()
        dependencies = parent_hashes(step, self.state["completed"])
        self.save(active_step=step["id"], activity=step["label"])
        self.log("开始 " + step["label"])
        with tempfile.TemporaryDirectory(dir=self.run, prefix="working-") as wd:
            self.work = Path(wd)
            self.out = self.work / "publish"
            self.out.mkdir()
            self.child_env = isolated_environment(self.env["prefix"], self.env["isisdata"], wd, {})
            self.child_env.update(
                GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR",
                GDAL_NUM_THREADS="1",
                GDAL_CACHEMAX="128",
                MKL_NUM_THREADS="1",
                NUMEXPR_NUM_THREADS="1",
                XDG_CACHE_HOME=wd,
                XDG_CONFIG_HOME=wd,
                LC_ALL="C.UTF-8",
            )
            result = STAGES[step["kind"]](self)
            self.poll()
            self.verify_environment()
            for source in self.sources:
                check_source(source)
            if sum(item["role"] == "product" for item in self.files) != 1:
                raise ValidationError("缺少唯一步骤主成果")
            report = {
                "id": step["id"],
                "kind": step["kind"],
                "label": step["label"],
                "started_at": started,
                "finished_at": now(),
                "plan_hash": self.state["hash"],
                "inputs": self.state["input_hashes"],
                "parents": dependencies,
                "commands": self.commands,
                "files": self.files,
                "result": result,
                "quality_status": "not_evaluated",
            }
            atomic_json(self.out / "step.json", report)
            destination = self.run / "results" / step["id"]
            if destination.exists() or destination.is_symlink():
                raise ValidationError("同名成果已经存在，未覆盖")
            self.out.rename(destination)
            self.state["completed"].append(report)
            self.save(active_step=None, activity="完成 " + step["label"], checkpoint=None)
            checkpoints.clear(self, step["kind"])
            self.log("完成 " + step["label"])

    def run_pipeline(self):
        try:
            self.log(f"开始第 {self.state['attempt']} 次执行，方案 {self.state['hash']}")
            self.inputs()
            self.inspect_previous()
            for step in self.plan["steps"][len(self.state["completed"]) :]:
                self.poll(True)
                self.execute(step)
            with locked(self.run / "control.lock", wait=True):
                self.poll(True)
                self.save(status="succeeded", activity="全部步骤已完成，科学精度待评估", active_step=None)
        except Stop as exc:
            self.save(
                status=exc.status,
                activity="已暂停" if exc.status == "paused" else "已取消",
                active_step=None,
            )
        except Exception as exc:  # noqa: BLE001 — 进程边界需要持久化意外错误
            traceback.print_exc()
            detail = str(exc)[:2000] or type(exc).__name__
            self.log("处理失败 " + detail)
            self.save(status="failed", activity="处理失败", error=detail)


def main():
    run = Path(sys.argv[1])
    fds = tuple(map(int, sys.argv[2:4]))
    os.umask(0o077)
    if not run.is_absolute() or run.resolve() != run:
        raise ValidationError("无效的工作目录")
    for fd, target in zip(fds, (run.parent.parent / "production.lock", run / "worker.lock")):
        if not os.path.samestat(os.fstat(fd), target.stat()):
            raise ValidationError("未继承本次实算锁")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    # 子进程承接软限制，另以计时及剩余空间限制外部工具。
    for kind, limit in ((resource.RLIMIT_AS, 12 * 1024**3), (resource.RLIMIT_FSIZE, 24 * 1024**3)):
        soft, hard = resource.getrlimit(kind)
        if soft == resource.RLIM_INFINITY or soft > limit:
            resource.setrlimit(kind, (limit, hard))
    os.nice(5)
    worker = Worker(run, fds, sys.argv[4])

    def shutdown(*_):
        worker.stop = True

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    try:
        worker.run_pipeline()
    finally:
        for fd in reversed(fds):
            os.close(fd)


if __name__ == "__main__":
    main()
