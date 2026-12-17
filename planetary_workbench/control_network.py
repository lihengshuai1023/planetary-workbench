"""任务级同名点控制网。原始匹配与每个筛选版本独立保存。"""
import csv
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import uuid
from pathlib import Path

from . import control_graph as graph
from .auditstate import atomic_json, fingerprint
from .domain import ConflictError, ValidationError
from .filechecks import inspect_reference
from .production import ACTIVE, directory, document, locked
from .production_inputs import check_source, reference
from .store import now

HEX = re.compile(r"[0-9a-f]{32}")
MAX_DATA = 128 * 1024**2
MAX_PREVIEW = 8 * 1024**2
RESERVE = 512 * 1024**2
PUBLIC_INPUT = ("id", "name", "product", "path")


def _id(value):
    if not isinstance(value, str) or not HEX.fullmatch(value):
        raise ValidationError("无效的控制网或版本编号")
    return value


def _run(root, task, ident):
    return directory(directory(directory(Path(root), "control"), task), _id(ident))


def _state(run):
    def load():
        result = document(run / "state.json")
        if result["id"] != run.name or result["task_id"] != run.parent.name:
            raise ValidationError("控制网与所属任务不符")
        return result
    state = load()
    if state["status"] in ACTIVE:
        try:
            with locked(run / "worker.lock"):
                state = load()
                if state["status"] in ACTIVE:
                    state.update(status="interrupted", message="后台匹配中断，请重新构建", finished_at=now())
                    atomic_json(run / "state.json", state)
        except BlockingIOError:
            pass
    return state


def checked_bytes(path, sha=None, limit=MAX_DATA):
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= limit:
        raise ValidationError("控制网文件缺失或大小异常，请检查记录")
    data = path.read_bytes()
    if sha is not None and hashlib.sha256(data).hexdigest() != sha:
        raise ValidationError("控制网文件内容已变化，请重新构建")
    return data


def load_data(path, sha=None):
    try:
        return json.loads(checked_bytes(path, sha))
    except (json.JSONDecodeError, UnicodeError, RecursionError) as exc:
        raise ValidationError("控制网文件格式错误") from exc


def write_data(path, data):
    """大数组以紧凑格式写入。文件所在的临时目录只在全部检查完成后发布。"""
    blob = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    if len(blob) > MAX_DATA:
        raise ValidationError("控制网数据过大，请降低每景特征数或减少输入")
    with path.open("xb") as stream:
        stream.write(blob)
        stream.flush()
        os.fsync(stream.fileno())
    return hashlib.sha256(blob).hexdigest()


def _version(run, state, version):
    _id(version)
    item = next((v for v in state["versions"] if v["id"] == version), None)
    if state["status"] != "succeeded" or not item:
        raise ValidationError("本次控制网没有此筛选版本")
    folder = directory(directory(run, "versions"), version)
    data = load_data(folder / "network.json", item["sha256"])
    if (data.get("task_id"), data.get("run_id"), data.get("version")) != (state["task_id"], run.name, version):
        raise ValidationError("控制网版本归属不符")
    return data, item["sha256"]


def _stale(images):
    try:
        for image in images:
            check_source(image)
            if inspect_reference(image, include_metadata=True)["status"] != "attributes_match":
                return True
    except (ValidationError, OSError):
        return True
    return False


def frozen_pair(root, task_id, binding, image_ids):
    """供双景平差使用。只返回直接匹配且保留下来的边，按指定左右片方向排序。"""
    run = _run(root, task_id, binding["run_id"])
    data, sha = _version(run, _state(run), binding["version"])
    ids = [image["id"] for image in data["images"]]
    if len(image_ids) != 2 or len(set(image_ids)) != 2 or not set(image_ids).issubset(ids):
        raise ValidationError("控制网不含指定的两幅输入影像")
    i, j = (ids.index(key) for key in image_ids)
    images = [data["images"][k] for k in (i, j)]
    if _stale(images):
        raise ValidationError("控制网对应的影像或伴随标签已变化，请重新构建")
    pair = next(p for p in data["pairs"] if (p["left"], p["right"]) == (min(i, j), max(i, j)))
    matches = [m[:4] if i < j else m[2:4]+m[:2] for m in pair["matches"] if m[6] and not m[7]]
    return {**binding, "sha256": sha, "matches": matches, "images": [
        {k: img[k] for k in ("id", "path", "sha256", "width", "height")} for img in images
    ]}


def save_version(run, state, network):
    """由运行控制锁保护，先原子发布内容，再更新历史。"""
    if shutil.disk_usage(run).free < RESERVE + MAX_DATA:
        raise ValidationError("工作台空间不足，无法保存控制网版本")
    versions = directory(run, "versions", True)
    version = uuid.uuid4().hex
    network.update(version=version, created_at=now())
    with tempfile.TemporaryDirectory(dir=versions) as temp:
        sha = write_data(Path(temp) / "network.json", network)
        Path(temp).rename(versions / version)
    item = {k: network[k] for k in ("created_at", "base_version", "summary", "filters")}
    state["versions"].insert(0, dict(item, id=version, sha256=sha))
    atomic_json(run / "state.json", state)


def network_data(state, raw, limits, base=None, excluded=(), poll=lambda: None):
    result = graph.build(raw, limits, base, excluded, poll)
    result.update(schema=1, run_id=state["id"], task_id=state["task_id"], revision=state["revision"],
                  options=state["options"], created_at=now(), version=None, grid_size=graph.GRID)
    return result


def _csv(data):
    def safe(value):
        return "'"+value if value.lstrip().startswith(("=", "@", "+", "-")) else value
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow(["point_id", "image_id", "product_id", "file", "sample_1based", "line_1based",
                     "view_count", "task_id", "run_id", "version"])
    for point in data["points"]:
        for index, x, y in point["measures"]:
            image = data["images"][index]
            writer.writerow([point["id"], image["id"], safe(image["product"]), safe(image["name"]),
                             x+1, y+1, len(point["measures"]), data["task_id"], data["run_id"], data["version"]])
    return stream.getvalue().encode("utf-8-sig")


def _input(task, ref):
    metadata = ref["metadata"]
    path = Path(ref["path"])
    reason = ""
    if ref["id"] == (task.get("reference_dem") or {}).get("product_id"):
        reason = "任务参考地形"
    elif path.suffix.lower() not in (".cub", ".img", ".tif", ".tiff"):
        reason = "仅支持单波段 CUB、IMG 或 TIFF"
    elif metadata.get("label_conflicts"):
        reason = "标签与元数据存在冲突"
    elif str(metadata.get("target") or "").upper() not in ("", "MOON", "LUNA", "月球"):
        reason = "元数据声明的目标非月球"
    return dict(id=ref["id"], path=str(path), name=path.name, product=str(metadata.get("product_id") or path.stem),
                eligible=not reason, reason=reason, size=ref["size"], selected=bool(ref["selected"]))


class ControlNetworks:
    def __init__(self, service):
        self.service = service
        self.store = service.store
        self.root = self.store.data_dir

    def _folder(self, task_id, ident):
        self.store.get_task(task_id)
        return _run(self.root, task_id, ident)

    def overview(self, task_id):
        task = self.store.get_task(task_id)
        return {"inputs": [_input(task, ref) for ref in self.service.catalog.list(task_id)],
                "prefix": self.service.environment().get("selected_prefix"), "runs": self.history(task_id)}

    def history(self, task_id):
        self.store.get_task(task_id)
        if not (self.root / "control" / task_id).exists():
            return []
        folder = directory(directory(self.root, "control"), task_id)
        runs = []
        for run in folder.iterdir():
            if HEX.fullmatch(run.name) and not run.is_symlink() and (run / "state.json").is_file():
                state = _state(run)
                if state["status"] in ACTIVE and (run / "cancel.json").is_file():
                    state["message"] = "正在停止…"
                runs.append(state)
        return sorted(runs, key=lambda s: s["created_at"], reverse=True)

    def _plan(self, task_id, body):
        task = self.store.get_task(task_id)
        if not isinstance(body, dict) or set(body) - {"ids", "options", "filters"}:
            raise ValidationError("无效的控制网构建参数")
        ids = body.get("ids")
        if (not isinstance(ids, list) or not 2 <= len(ids) <= graph.MAX_IMAGES
                or not all(isinstance(key, str) and 0 < len(key) <= 128 for key in ids) or len(set(ids)) != len(ids)):
            raise ValidationError("请选择 2–12 幅不同的本地影像")
        opts = graph.options(body.get("options", {}))
        limits = graph.filters(body.get("filters", {}), len(ids))
        images, seen = [], set()
        for key in ids:
            try:
                ref = self.service.catalog.detail(task_id, key)
            except KeyError as exc:
                raise ValidationError("找不到当前任务的输入，请刷新本地目录") from exc
            info = _input(task, ref)
            if not info["eligible"]:
                raise ValidationError(info["name"] + " · " + info["reason"])
            image = reference(ref)
            inode = tuple(image["attrs"][:2])
            if inode in seen:
                raise ValidationError("多个输入指向同一个文件，请移除重复影像")
            seen.add(inode)
            image.update(product=info["product"], mtime_ns=ref["mtime_ns"], metadata_signature=ref["metadata_signature"])
            images.append(image)
        prefix = self.service.environment().get("selected_prefix")
        if not prefix or not (Path(prefix) / "bin/python").is_file():
            raise ValidationError("请在「基础配置」中选择包含 OpenCV、GDAL 和 NumPy 的科研环境")
        return dict(images=images, revision=task["revision"], task_id=task_id, options=opts, filters=limits,
                    prefix=prefix)

    def start(self, task_id, body):
        plan = self._plan(task_id, body)
        folder = directory(directory(self.root, "control", True), task_id, True)
        try:
            with locked(folder.parent / "slot.lock", grace=.35) as slot:
                if shutil.disk_usage(folder).free < RESERVE + 2 * MAX_DATA:
                    raise ValidationError("工作台磁盘空间不足，请至少预留 768 MiB")
                run = directory(folder, uuid.uuid4().hex, True)
                plan["id"] = run.name
                sha = fingerprint(plan)
                atomic_json(run / "plan.json", plan)
                n = len(plan["images"])
                state = {key: plan[key] for key in ("id", "task_id", "revision", "options", "filters")}
                state.update(created_at=now(), status="queued", completed=0, total=2*n+n*(n-1)//2+1,
                             message="正在准备控制网", versions=[], plan_sha256=sha,
                             inputs=[{k: img[k] for k in PUBLIC_INPUT} for img in plan["images"]])
                with locked(run / "worker.lock") as worker, (run / "worker.log").open("xb") as log:
                    atomic_json(run / "state.json", state)
                    try:
                        proc = subprocess.Popen(
                            [sys.executable, "-B", "-m", "planetary_workbench.control_worker",
                             str(run), sha, str(slot), str(worker)],
                            cwd=Path(__file__).resolve().parent.parent, pass_fds=(slot, worker),
                            start_new_session=True, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
                    except OSError as exc:
                        state.update(status="failed", message="控制网进程启动失败", finished_at=now())
                        atomic_json(run / "state.json", state)
                        raise ValidationError(state["message"]) from exc
                    threading.Thread(target=proc.wait, daemon=True).start()
                return state
        except BlockingIOError as exc:
            raise ConflictError("已有控制网正在构建，请等待完成或停止后再试") from exc

    def cancel(self, task_id, ident):
        run = self._folder(task_id, ident)
        with locked(run / "control.lock", wait=True):
            state = _state(run)
            if state["status"] not in ACTIVE:
                raise ConflictError("该控制网已结束")
            atomic_json(run / "cancel.json", {"at": now()})
            return {**state, "message": "正在停止…"}

    def detail(self, task_id, ident, version):
        run = self._folder(task_id, ident)
        data, _ = _version(run, _state(run), version)
        data["stale"] = _stale(data["images"])
        return data

    def filter(self, task_id, ident, body):
        run = self._folder(task_id, ident)
        if (not isinstance(body, dict) or set(body)-{"base_version", "filters", "save", "excluded"}
                or type(body.get("save")) is not bool):
            raise ValidationError("筛选请求应指定预览或另存版本")
        excluded = body.get("excluded", [])
        if (not isinstance(excluded, list) or len(excluded)>72000 or
                not all(isinstance(p, str) and len(p)<=32 for p in excluded)):
            raise ValidationError("排除列表格式无效")
        state = _state(run)
        if state["status"] != "succeeded":
            raise ValidationError("控制网未完成，暂时无法筛选")
        base = None
        if body.get("base_version") is not None:
            base, _ = _version(run, state, body["base_version"])
        limits = body.get("filters", base["filters"] if base else state["filters"])
        raw = load_data(directory(run, "source") / "matches.json", state["raw_sha256"])
        data = network_data(state, raw, limits, base, excluded)
        if body["save"]:
            with locked(run / "control.lock", wait=True):
                save_version(run, _state(run), data)
        data["stale"] = _stale(data["images"])
        return data

    def image(self, task_id, ident, index):
        run = self._folder(task_id, ident)
        state = _state(run)
        if (state["status"] != "succeeded" or not re.fullmatch(r"[0-9]{1,2}", index)
                or int(index) >= len(state["inputs"])):
            raise ValidationError("无效的控制网预览编号")
        path = directory(run, "source") / f"{int(index)}.png"
        return checked_bytes(path, state["previews"][int(index)], MAX_PREVIEW)

    def export(self, task_id, ident, version, kind):
        data = self.detail(task_id, ident, version)
        if kind == "export.csv":
            return _csv(data), "text/csv; charset=utf-8"
        if kind == "export.json":
            return json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode(), "application/json"
        raise ValidationError("不支持的控制网导出格式")
