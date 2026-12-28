"""继承独占锁的月球后台执行器。逐步验收并原子发布，始终保留原片。"""

import hashlib
import os
import re
import resource
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import traceback
from contextlib import suppress
from pathlib import Path

from .archive_files import attrs
from .auditstate import atomic_json
from .camera_diagnostic import isis_scratch, isolated_environment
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
    worker_locks,
)
from .production_inputs import check_source
from . import production_recheck
from . import production_checkpoints as checkpoints, production_derived
from .production_plan import RESERVE, auxiliary_signatures, options, processing_steps
from .production_tools import STAGES, ToolError
from .store import now
from .run_scratch import storage_hint, workspace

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


def progress_activity(label, detail):
    """把检查点阶段和工具进度合成一条提示，仅省略完全重复的阶段名。"""
    stage, sep, counts = detail.partition(" · ")
    if label.endswith(" · " + stage):
        return label + sep + counts
    return label + " · " + detail


def _large_projection(command):
    """按本次 ASP 实际投影窗口判断，不把整幅像元数套到单个分块上。"""
    try:
        res = float(command[command.index("--tr") + 1])
        start = command.index("--t_projwin") + 1
        left, top, right, bottom = map(float, command[start:start + 4])
        return (res > 0 and right > left and top > bottom and
                round((right - left) / res) * round((top - bottom) / res) >= 32_000_000)
    except (ValueError, TypeError, IndexError, OverflowError):
        return False


class _ProjectionProgress:
    """仅跟踪本次投影的写出进度。最终是否成功仍由退出码和栅格验收决定。"""
    ceiling = 6 * 3600
    grace = 20 * 60

    def __init__(self, command, folder, timeout):
        self.target = Path(folder) / command[-1]
        self.large = _large_projection(command)
        self.initial = self.limit = timeout
        self.percent = None
        self.size = 0
        self.last_growth = 0

    def sample(self, tail, elapsed):
        # ASP 从 0% 起以回车覆盖进度条，最后一行可能只有星号，不能据此推断已完成。
        bars = re.findall(r"(?:^|[\r\n])\[[*.]{8,160}\][ \t]+([0-9]{1,2}|100)%[ \t]*(?=[\r\n]|$)", tail)
        percent = int(bars[-1]) if bars else None
        advanced = False
        if percent is not None and (self.percent is None or percent > self.percent):
            advanced = percent > 0
            self.percent = percent
        try:
            info = self.target.lstat()
            if stat.S_ISREG(info.st_mode) and info.st_size >= self.size + 65536:
                self.size = info.st_size
                advanced = True
        except OSError:
            pass  # 尚未创建输出或当前无法读取，计时继续。
        if advanced:
            self.last_growth = elapsed
            if self.large:
                self.limit = max(self.initial, min(self.ceiling, elapsed + self.grace))
        detail = []
        if self.percent is not None:
            detail.append(f"投影 {self.percent}%")
        elif self.size:
            detail.append(f"临时文件 {self.size / 1024**2:.1f} MiB")
        if elapsed - self.last_growth >= 300:
            detail.append(f"{int((elapsed - self.last_growth) // 60)} 分未见增长")
        if elapsed >= self.initial and self.limit > self.initial:
            detail.append("已延时，最长 6 小时")
        return " · ".join(detail)

    def timeout_error(self, label):
        reason = ("已达 6 小时上限" if self.limit == self.ceiling else
                  "近 20 分钟未见进度或文件增长" if self.large else f"超过 {self.initial} 秒时限")
        return ToolError(f"{label} 投影超时（{reason}）。已保存的步骤保留，未保存的投影需要重算。"
                         "可先核验并重试，若仍超时，请缩小范围或改用较小的分块另建方案。")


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
        self.plan = production_recheck.pending(snapshot_for(run, self.state), self.state)
        if self.state["hash"] != expected:
            raise ValidationError("进程与冻结方案不一致")
        self.opts = options(self.plan["options"])
        self.network_hashes = {}
        self.derived=self.opts["mode"] in production_derived.MODES
        if self.derived!=("upstream" in self.plan):
            raise ValidationError("衍生成果与上游版本未对应")
        if self.opts["mode"] in (production_derived.TERRAIN,production_derived.ORTHO) or "camera_solution" in self.opts:
            solution=self.plan.get("camera_solution")
            ids=[im["id"] for im in self.plan["images"]] if self.derived else self.opts["image_ids"]
            if (not solution or (not self.derived and solution["binding"]!=self.opts["camera_solution"]) or
                    [i["image_id"] for i in solution["updated"]]!=ids or
                    any(im["path"]!=c["path"] or im["camera_sha256"]!=c["sha256"] or not im["attached_camera"]
                        for im,c in zip(self.plan["images"],solution["updated"]))):
                raise ValidationError("生产影像与绑定的相机解不一致，请重新检查方案")
        if "control_network" in self.opts:
            from .network_adjustment import check_pair
            pair = self.plan.get("control_network")
            check_pair(pair, self.opts, self.plan["images"])
            self.network_hashes = {i["id"]: i["sha256"] for i in pair["images"]}
        frozen_steps=(production_derived.steps(self.plan) if self.derived else processing_steps(self.opts,self.plan["images"]))
        if frozen_steps != self.plan["steps"]:
            raise ValidationError("实算依赖图与冻结方案不一致")
        self.grid = self.plan["grids"].get("output")
        self.env = self.plan["environment"]
        self.sources = self.plan["images"] + ([self.plan["reference"]] if self.plan["reference"] else [])
        self.sources.extend({i["radius_cube"]["id"]:i["radius_cube"] for i in self.plan["images"]
                             if i.get("radius_cube")}.values())
        self.last_check = 0
        self.stop = False
        self.mosaic_cache = None
        self.phase = None

    def save(self, **changes):
        if getattr(self,"branch",None) and "checkpoint" in changes:
            points=self.state.setdefault("branch_checkpoints",{})
            if changes["checkpoint"] is None:
                points.pop(self.branch,None)
            else:
                changes["checkpoint"]=points[self.branch]=dict(changes["checkpoint"],step_id=self.branch)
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
        route = self.state.get("compute", {}).get("remote")
        if route and self.step["id"] == route["step"]:
            from .node_execution import perform
            return perform(self, route, tool, arguments)
        with isis_scratch(self.child_env, self.work) as env:
            return self.invoke(tool, [str(binary), *arguments], self.work, env)

    def invoke(self, tool, command, folder, env, *, restricted=False):
        preexec = None
        if restricted:
            from .command_jobs import _restrict_writes
            def preexec():
                _restrict_writes(folder)
        self.poll()
        timeout = TIMEOUTS.get(tool, 1800)
        projection = None
        if (tool == "mapproject_single" and not restricted and self.step.get("kind") in ("geometry", "ortho")
                and re.fullmatch(r"(?:projected|tile-[0-9]+)\.tif", command[-1])):
            projection = _ProjectionProgress(command, folder, timeout)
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
                cwd=folder,
                env=env,
                preexec_fn=preexec,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                pass_fds=getattr(self, "scratch_lease", ()) if restricted else self.fds,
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
                        activity = progress_activity(label, phase) if phase else label
                        if phase and self.state["activity"] != activity:
                            self.save(activity=activity, command_started_at=started)
                        next_update = time.monotonic() + 3
                    elapsed = time.monotonic() - stamp
                    if projection and (elapsed + stamp >= next_update or elapsed > timeout):
                        detail = projection.sample(_read_tail(log, 16384), elapsed)
                        timeout = projection.limit
                        activity = progress_activity(label, detail) if detail else label
                        if self.state["activity"] != activity:
                            self.save(activity=activity, command_started_at=started)
                        next_update = stamp + elapsed + 15
                    if elapsed > timeout:
                        if projection:
                            raise projection.timeout_error(label)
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
                f"{tool} 退出码 {proc.returncode}，" +
                (storage_hint(tool_log=tail) or tail.strip()[-1400:] or "请查看工具日志")
            )
        return tail

    def inputs(self):
        self.save(status="running", activity="检查源文件与输入摘要", active_step=None)
        if self.derived:
            production_derived.prepare(self)
        if "camera_solution" in self.plan:
            from .joint_adjustment import frozen, verify_terrain
            if "components" in self.plan["camera_solution"]:
                from .terrain_groups import verify
                proof=self.plan["camera_solution"]
                verify(self.run.parents[2],self.plan["task_id"],self.plan["images"],proof,verify_control=True,poll=self.poll)
            else:
                proof=frozen(self.run.parents[2],self.plan["task_id"],self.plan["camera_solution"]["binding"],
                             [i["id"] for i in self.plan["images"]],verify_control=True,poll=self.poll)
            if "locator" in self.plan["camera_solution"]:
                proof["locator"]=self.plan["camera_solution"]["locator"]
            if proof!=self.plan["camera_solution"]:
                raise ValidationError("相机版本已变化，请重新检查生产方案")
            verify_terrain(proof["surface"],full=True,poll=self.poll)
        for index, record in enumerate(self.sources, 1):
            self.poll(True)
            if self.state.get("recheck_pending"):
                self.save(activity=f"复核输入 SHA-256 · {index}/{len(self.sources)} · {Path(record['path']).name}")
            source = check_source(record)
            previous = self.state["input_hashes"].get(record["id"])
            checksum = digest(source, self.poll)
            if record.get("reference_sha256") and checksum!=record["reference_sha256"]:
                raise ValidationError("参考地形与下载核验记录的摘要不一致，请重新核对")
            if record.get("camera_sha256") and checksum!=record["camera_sha256"]:
                raise ValidationError("改正相机副本与已发布版本摘要不一致")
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
        if self.state.get("recheck_pending"):
            check = production_recheck.receipt(self.plan, self.state, now())
            self.state["rechecked_inputs"] = check
            self.state.pop("recheck_pending")
            message = f"{len(check['times'])} 景文件状态时间变化，原始 SHA-256 复核一致"
            self.save(activity=message)
            self.log(message)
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
        if "camera_solution" in self.plan:
            from .joint_adjustment import verify_terrain
            verify_terrain(self.plan["camera_solution"]["surface"])
            for image in self.plan["images"]:
                check_source(image["original"])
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
        if point and any(record["kind"] == point["kind"] and record["id"] == point.get("step_id", point["kind"])
                         for record in verified):
            # 步骤已发布而状态文件尚未更新时进程中断。
            checkpoints.clear(self, point["kind"])
            point = None
        pending = self.plan["steps"][len(verified):]
        if point and (not pending or point["kind"] != pending[0]["kind"]):
            point = None
        self.save(completed=verified, checkpoint=point)

    def execute(self, step):
        with workspace(self.run) as space:
            report = self.prepare(step, space)
            self.publish(step, report, self.out)

    def prepare(self, step, space):
        # Workspaces, environment and all command arguments are scoped to one step.
        # Parallel image projections use independent contexts and return unpublished.
        wd, self.scratch_lease = space
        from .production import report_inputs
        self.step = step
        self.mosaic_cache = None
        self.phase = None
        self.parents = step["dependencies"]
        self.image = self.plan["images"][step["index"]] if step["index"] is not None else None
        self.commands = []
        self.node_report = None
        self.files = []
        started = now()
        dependencies = parent_hashes(step, self.state["completed"])
        self.save(active_step=step["id"], activity=step["label"])
        self.log("开始 " + step["label"])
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
        from .production_pairs import view
        with view(self,step):
            if getattr(self,"derived",False):
                result=production_derived.execute(self)
            else:
                result=STAGES[step["kind"]](self)
                if (step["kind"]=="ortho" and self.opts["mode"] in ("ortho","dom") and
                        (self.opts.get("trace_m") or self.opts.get("sun_m"))):
                    from .final_ortho import reference_audit
                    result=reference_audit(self,result)
        if sum(item["role"] == "product" for item in self.files) != 1:
            raise ValidationError("缺少唯一步骤主成果")
        report = {
            "id": step["id"],
            "kind": step["kind"],
            "label": step["label"],
            "started_at": started,
            "finished_at": now(),
            "plan_hash": self.state["hash"],
            "inputs": report_inputs(self.state["input_hashes"]),
            "parents": dependencies,
            "commands": self.commands,
            "files": self.files,
            "result": result,
            "quality_status": "not_evaluated",
        }
        if self.node_report:
            report["node"] = self.node_report
        return report

    def check_publication(self):
        self.poll()
        self.verify_environment()
        for source in self.sources:
            check_source(source)

    def publish(self, step, report, out):
        self.check_publication()
        atomic_json(out / "step.json", report)
        destination = self.run / "results" / step["id"]
        if destination.exists() or destination.is_symlink():
            raise ValidationError("同名成果已经存在，未覆盖")
        out.rename(destination)
        self.state["completed"].append(report)
        if getattr(self,"branch",None):
            self.state["completed"].sort(key=lambda rec:self.branch_order[rec["id"]])
        self.save(active_step=None, activity="完成 " + step["label"], checkpoint=None)
        checkpoints.clear(self, step["kind"])
        self.log("完成 " + step["label"])

    def run_pipeline(self):
        try:
            if self.state.get("compute"):
                from .compute_resources import bind
                bind(self.state)
            self.log(f"开始第 {self.state['attempt']} 次执行，方案 {self.state['hash']}")
            self.inputs()
            outcome=None
            from .production_pairs import branched
            if branched(self.opts):
                from .production_pairs import run
                outcome=run(self)
            else:
                self.inspect_previous()
                from .production_parallel import run_ordered
                run_ordered(self, self.plan["steps"][len(self.state["completed"]):])
            with locked(self.run / "control.lock", wait=True):
                self.poll(True)
                activity = "全部步骤已完成，科学精度待评估"
                if "trial" in self.opts and outcome is None:
                    outcomes = [s["result"]["trial"]["success"] for s in self.state["completed"] if s["kind"]=="trial"]
                    activity = f"试匹配 · {sum(outcomes)}/{len(outcomes)} 种方法取得区内落点，未生产 DEM"
                    if not any(outcomes):
                        outcome = dict(status="failed",activity=activity,
                                       error="试验窗内没有可用落点。请查看各方法记录，更换窗口或方法后再试。")
                self.save(**(outcome or dict(status="succeeded",activity=activity)),active_step=None)
        except Stop as exc:
            self.save(
                status=exc.status,
                activity="已暂停" if exc.status == "paused" else "已取消",
                active_step=None,
            )
        except Exception as exc:  # noqa: BLE001 — 进程边界需要持久化意外错误
            detail = storage_hint(exc) or str(exc)[:2000] or type(exc).__name__
            # 日志也可能受配额限制。先尝试写入可恢复的终态，再附加诊断。
            self.save(status="failed", activity="处理失败", error=detail)
            with suppress(OSError):
                traceback.print_exc()
            with suppress(OSError):
                self.log("处理失败 " + detail)


def main():
    run = Path(sys.argv[1])
    os.umask(0o077)
    if not run.is_absolute() or run.resolve() != run:
        raise ValidationError("无效的工作目录")
    shared=document(run/"state.json").get("compute",{}).get("shared")
    with worker_locks(run, run.parents[1] / "production.lock", sys.argv[2:4], shared=shared) as fds:
        _run_locked(run, fds, sys.argv[4])


def _run_locked(run, fds, token):
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    # 子进程承接软限制，另以计时及剩余空间限制外部工具。
    for kind, limit in ((resource.RLIMIT_AS, 12 * 1024**3), (resource.RLIMIT_FSIZE, 24 * 1024**3)):
        soft, hard = resource.getrlimit(kind)
        if soft == resource.RLIM_INFINITY or soft > limit:
            resource.setrlimit(kind, (limit, hard))
    os.nice(5)
    worker = Worker(run, fds, token)

    def shutdown(*_):
        worker.stop = True

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    worker.run_pipeline()


if __name__ == "__main__":
    main()
