"""本地实算作业的进程锁、运行快照、成果及控制接口。"""

import fcntl
import json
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
RETRYABLE = ("paused", "interrupted", "failed", "cancelled", "partial")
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
        not re.fullmatch(r"(?:[A-Za-z0-9_-]+\.(?:cub|tif|png|adjust|csv|match)|(?:sensor-quality|trial-site|trial)\.json|stereo-align-[LR]\.txt)", name)
        or path.resolve() != path
        or not path.is_file()
        or attrs(path.stat()) != item["attrs"]
        or full
        and digest(path, poll) != item["sha256"]
    ):
        raise ValidationError(f"成果 {name} 已变化或缺失，依赖它的结果失效，请重新运行")
    return path


@contextmanager
def locked(path, *, wait=False, grace=0, shared=False):
    fd = os.open(path, os.O_CREAT | os.O_NOFOLLOW | os.O_RDWR, 0o600)
    try:
        # 原子写出终态后，旧 worker 仍需完成目录同步和关闭文件描述符。
        deadline = time.monotonic() + grace
        while True:
            try:
                fcntl.flock(fd, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | (0 if wait else fcntl.LOCK_NB))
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
    if not isinstance(point, dict) or point.get("kind") not in ("stereo", "mosaic", "dem", "ortho", "geometry"):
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


def product_source(run_id, snapshot, step, spec):
    """登记原始依据。来源和栅格尺寸不代表独立精度或完整覆盖。"""
    inputs = snapshot.get("images", [])
    index = spec.get("index")
    if index is not None and step["kind"] not in ("mosaic","dem"):
        inputs = [inputs[index]]
    raster = step.get("result", {}).get("raster") or {}
    source = dict(run_id=run_id, revision=snapshot["revision"], step=step["id"],
                  role=step["kind"], title=spec.get("label") or step["kind"],
                  inputs=[i["id"] for i in inputs if "id" in i])
    if raster.get("width") and raster.get("height"):
        source.update(width=raster["width"], height=raster["height"])
    return source


def identify_products(data_dir, task_id, items):
    """只读兼容未记录来源的旧登记项。匹配原运行及原文件，不修改登记元数据。"""
    root = data_dir / "production" / task_id
    groups = {}
    for item in items:
        if item["metadata"].get("production_source"):
            continue
        path = Path(item["path"])
        if not path.is_relative_to(root):
            continue
        parts = path.relative_to(root).parts
        if len(parts)==4 and parts[1]=="results" and re.fullmatch("[0-9a-f]{32}",parts[0]):
            groups.setdefault(parts[0],[]).append((item,parts[2],parts[3]))
    for run_id, group in groups.items():
        try:
            run=directory(directory(directory(data_dir,"production"),task_id),run_id)
            state=document(run/"state.json")
            snapshot=snapshot_for(run,state)
            specs={s["id"]:s for s in snapshot["steps"]}
            steps={s["id"]:s for s in state["completed"]}
            results=directory(run,"results")
            for item,key,name in group:
                step=steps.get(key)
                if not step or key not in specs or specs[key]["kind"]!=step["kind"]:
                    continue
                file=next((f for f in step["files"] if f["role"]=="product" and f["name"]==name),None)
                if not file or (item["size"],item["mtime_ns"])!=tuple(file["attrs"][2:4]):
                    continue
                output=directory(results,key)/name
                if not output.is_symlink() and tuple(attrs(output.stat()))==tuple(file["attrs"]):
                    item["inferred_source"]=product_source(run_id,snapshot,step,specs[key])
        except (KeyError, IndexError, TypeError, AttributeError, OSError, ValueError, ValidationError):
            # 旧运行缺失或损坏时不推断，不影响正常目录浏览。
            continue


def parent_hashes(step, completed):
    result = {r["id"]: fingerprint(r) for r in completed if r["id"] in step["dependencies"]}
    if len(result) != len(step["dependencies"]):
        raise ValidationError("当前步骤缺少已核验的前置成果")
    return result


def report_inputs(hashes):
    # 大批次只保存整组摘要，避免每一个步骤都写入几百项重复清单。
    from .production_plan import MAX_SCENES
    return hashes if len(hashes) <= MAX_SCENES + 1 else {"group_sha256": fingerprint(hashes)}


def inspect_report(run, state, step, previous, *, full=False, poll=lambda: None):
    folder = directory(directory(run, "results"), step["id"])
    report = document(folder / "step.json")
    if (
        any(report.get(k) != step[k] for k in ("id", "kind", "label"))
        or report.get("plan_hash") != state["hash"]
        or report.get("inputs") != report_inputs(state["input_hashes"])
        or report.get("parents") != parent_hashes(step, previous)
        or sum(f["role"] == "product" for f in report.get("files", [])) != 1
    ):
        raise ValidationError("历史步骤来源已变化，请重新运行")
    for item in report["files"]:
        artifact(folder, item, full=full, poll=poll)
    return report


def invalid_steps(run, state, snapshot):
    """快速核对步骤记录和文件属性，只沿实际依赖关系传播失效。"""
    from .production_pairs import match_steps
    from .production_recheck import verified
    snapshot = verified(snapshot, state)
    invalid = {}
    sequence=match_steps(snapshot,state["completed"])
    if "upstream" in snapshot:
        from .production_derived import verify_parent
        try:
            verify_parent(run,snapshot)
            for image in snapshot["images"]:
                check_source(image)
                check_source(image["original"])
        except (ValidationError,OSError,KeyError,TypeError,ValueError) as exc:
            return {s["id"]:"上游版本或依赖失效 · "+str(exc) for s in sequence}
    for i, record in enumerate(state["completed"]):
        step = sequence[i]
        key = step["id"]
        if record.get("id") != key:
            raise ValidationError("实算步骤与已冻结的顺序不一致")
        missing = [s for s in step["dependencies"] if s in invalid]
        if missing:
            invalid[key] = "前置成果失效 · " + "、".join(missing)
            continue
        try:
            if step["kind"]=="camera":
                image=snapshot["images"][step["index"]]
                surface=(snapshot.get("camera_solution") or {}).get("surface") or image.get("radius_cube",{})
                if snapshot.get("camera_solution"):
                    ref=snapshot["camera_solution"]["updated"][step["index"]]
                    if ref.get("correction")=="asp_translation":
                        from .height_solution import verify_adjustment
                        verify_adjustment(Path(ref["adjust_path"]),ref)
                        side=[r for r in record["files"] if r["role"]=="camera_adjustment"]
                        if len(side)!=1 or side[0]["sha256"]!=ref["adjustment"]["sha256"]:
                            raise ValidationError("相机步骤缺少已核验的平移文件")
                if surface.get("kind")=="radius_cube":
                    check_source(surface)
            if step["kind"] in ("trial","trial_site","stereo") and snapshot.get("reference"):
                check_source(snapshot["reference"])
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
        from .production_parallel import candidate
        plan = make_plan(self.catalog, self.dependencies.report(), task_id, options)
        if plan["runnable"] and candidate(plan["snapshot"]):
            plan["parallel_projections"] = 2
        return plan

    def list(self, task_id):
        task = self.store.get_task(task_id)
        folder = self.store.data_dir / "production" / task_id
        runs, issues = [], []
        if folder.exists():
            for path in self._task_folder(task_id).iterdir():
                if (
                    not re.fullmatch("[0-9a-f]{32}", path.name)
                    or path.is_symlink()
                    or not (path / "state.json").exists()
                ):
                    continue
                try:
                    state = read_status(path)
                    if (state["task_id"] != task_id or state["id"] != path.name
                            or not isinstance(state["created_at"], str) or not isinstance(state["completed"], list)):
                        raise ValidationError("运行记录与目录不符")
                    item = summary(state)
                    if state["status"] in ACTIVE:
                        item["request"] = request_for(path)
                    runs.append(item)
                except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
                    issues.append(f"运行 {path.name[:8]} 的状态记录无法读取，请检查任务目录")
        runs.sort(key=lambda i: (i["created_at"], i["id"]), reverse=True)
        result = {"items": runs, "revision": task["revision"]}
        if issues:
            result["issues"] = issues
        return result

    def detail(self, task_id, run_id):
        run = self._run(task_id, run_id)
        state = read_status(run)
        snapshot = snapshot_for(run, state)
        state["invalid_steps"] = invalid_steps(run, state, snapshot)
        if state["invalid_steps"] and state["status"] not in ACTIVE:
            from .production_recheck import changed
            state["recheck_count"] = changed(snapshot, state)
        state["snapshot"] = snapshot
        if "pairs" in snapshot["options"]:
            from .production_pairs import status
            state["pair_results"]=status(snapshot,state,state["invalid_steps"])
        if snapshot.get("camera_review") or snapshot.get("selection_forecast"):
            from .pair_evidence import report
            state["selection_evidence"]=report(snapshot,state,state["invalid_steps"],state.get("pair_results"))
        if "trial" in snapshot["options"]:
            from .stereo_trial import compare
            state["trial_comparison"] = compare(state["completed"], state["invalid_steps"])
        elif snapshot.get("targets"):
            from .production_targets import check
            state["target_report"] = check(snapshot, state["completed"], state["invalid_steps"])
        with self.store.connection() as db:
            registered = {r[0]:(r[1],r[2]) for r in db.execute(
                "SELECT path,size,mtime_ns FROM products JOIN task_products ON products.id=product_id WHERE task_id=?", (task_id,))}
        state["registered_steps"] = []
        for step in state["completed"]:
            for file in step["files"]:
                if file["role"] == "product" and step["id"] not in state["invalid_steps"]:
                    path = run / "results" / step["id"] / file["name"]
                    if registered.get(str(path)) == tuple((file.get("attrs") or [])[2:4]):
                        state["registered_steps"].append(step["id"])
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

    def start(self, task_id, payload, *, allocation=None):
        if not isinstance(payload, dict) or set(payload) != {"options", "hash"}:
            raise ValidationError("请先检查并确认处理方案")
        folder = self._task_folder(task_id, True)
        try:
            with locked(folder.parent / "production.lock", grace=0.35,
                        shared=bool(allocation and allocation["shared"])) as slot:
                plan = self.plan(task_id, payload["options"])
                if payload["hash"] != plan["hash"]:
                    raise ConflictError("任务、工具或输入已改变，请重新检查方案")
                if not plan["runnable"]:
                    raise ValidationError("。".join(plan["blockers"]))
                run = folder / (allocation["run"] if allocation else uuid.uuid4().hex)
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
                if allocation:
                    state["compute"]=allocation
                with locked(run / "worker.lock") as worker:
                    self._launch(run, state, slot, worker)
        except BlockingIOError as exc:
            raise ConflictError("工作台已有实算任务正在运行，请等待或暂停当前任务") from exc
        return summary(state)

    def control(self, task_id, run_id, action, *, allocation=None):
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
        retry=re.fullmatch("retry-([0-9a-f]{16})",action) if isinstance(action,str) else None
        if action != "resume" and not retry:
            raise ValidationError("不支持该实算操作")
        try:
            with (
                locked(run.parent.parent / "production.lock", grace=0.35, shared=bool(allocation and allocation["shared"])) as slot,
                locked(run / "worker.lock", grace=0.35) as worker,
            ):
                state = document(run / "state.json")
                snapshot = snapshot_for(run, state)
                batch="pairs" in snapshot["options"]
                invalid=invalid_steps(run,state,snapshot) if batch else {}
                if state["status"] not in RETRYABLE and state["status"] not in ACTIVE and not invalid:
                    from .production_recheck import changed
                    if (state["status"] != "succeeded" or batch or len(state["completed"]) != state["count"]
                            or not changed(snapshot, state) or not invalid_steps(run, state, snapshot)):
                        raise ConflictError("已完成的运行无需继续")
                if retry:
                    from .production_pairs import status
                    if not batch or not any(p["id"]==retry[1] and p["status"] in ("failed","invalid")
                                            for p in status(snapshot,state,invalid)):
                        raise ValidationError("请选择当前运行中已失败或失效的像对")
                if batch:
                    state.update(retry_pair=retry[1] if retry else None,
                                 pending_errors={**state.get("pending_errors",{}),**state.get("branch_errors",{}),**invalid})
                plan = make_plan(self.catalog, self.dependencies.report(), task_id, snapshot["options"],
                                 frozen_network=snapshot.get("control_network"))
                state.pop("recheck_pending", None)
                if state["hash"] != plan["hash"]:
                    from .production_recheck import proposal
                    times = proposal(snapshot, state, plan["snapshot"])
                    state["recheck_pending"] = dict(times=times, plan=plan["hash"], attempt=state["attempt"] + 1)
                if not plan["runnable"]:
                    raise ValidationError("。".join(plan["blockers"]))
                (run / "request.json").unlink(missing_ok=True)
                state.update(
                    status="queued",
                    updated_at=now(),
                    attempt=state["attempt"] + 1,
                    error=None,
                    activity=("文件状态时间变化，正在复核 SHA-256 和已完成成果"
                              if state.get("recheck_pending") else "重新核对输入与已完成成果"),
                    active_step=None,
                )
                state.pop("projection_steps", None)
                state.pop("compute",None)
                if allocation:
                    state["compute"]=allocation
                self._launch(run, state, slot, worker)
        except BlockingIOError as exc:
            raise ConflictError("后台仍有实算进程运行，请稍后再试") from exc
        return summary(state)

    def quality(self, task_id, run_id, step_id):
        run = self._run(task_id,run_id)
        state = read_status(run)
        invalid = invalid_steps(run,state,snapshot_for(run,state))
        if step_id in invalid:
            raise ValidationError(invalid[step_id])
        for step in state["completed"]:
            if step["id"]==step_id:
                for item in step["files"]:
                    if item["role"]=="sensor_quality":
                        return document(artifact(directory(run/"results",step_id),item,full=True))
        raise KeyError("该步骤没有原像质量图。请查看同一次运行的定标或相机步骤")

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
        if step.get("result",{}).get("candidate"):
            raise ValidationError("局部匹配候选含外扩，未按选择范围合并。请登记本次重新融合后的 DEM")
        if step.get("result",{}).get("raster",{}).get("valid_pixels")==0:
            raise ValidationError("这份成果没有有效像元。请检查覆盖范围、冲突或质量门槛后再登记")
        folder = directory(run / "results", step_id)
        primary = next(f for f in step["files"] if f["role"] == "product")
        path = artifact(folder, primary, full=True)
        result = self.catalog.import_references(task_id, {path: primary["attrs"]})
        if not result["errors"]:
            result["product_id"] = next(
                p["id"] for p in self.catalog.references(task_id) if p["path"] == str(path)
            )
            spec = next(s for s in snapshot["steps"] if s["id"] == step_id)
            source = product_source(run_id,snapshot,step,spec)
            with self.store.connection() as db:
                db.execute("""UPDATE products SET metadata=json_set(metadata,'$.production_source',json(?))
                              WHERE id=? AND size=? AND mtime_ns=?""",
                           (json.dumps(source,ensure_ascii=False),result["product_id"],*primary["attrs"][2:4]))
        return result
