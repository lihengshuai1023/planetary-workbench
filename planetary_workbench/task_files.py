"""删除任务时按原始写入凭据识别文件。只有引用不能证明所有权。"""

import fcntl
import json
import os
from pathlib import Path
import re

from . import archive_files, data_inventory, kplo_kernels, lro_kernels, production
from .data_cleanup import IDENTITY, _check
from .domain import ValidationError
from .transfers import TransferStore, plan_digest


LABELS = {
    "downloads": "下载的影像及配套文件",
    "spice": "SPICE 核文件",
    "dem": "参考 DEM 及来源记录",
    "results": "处理成果",
    "intermediate": "处理中间文件",
    "local": "本地导入文件（只保留）",
}
TRASH = data_inventory.TRASH
_AUXILIARY = {"辅助目录引用", "辅助数据引用", "本地辅助数据", "手动导入"}
_ERRORS = (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError)


def _signature(item):
    return [item[k] for k in IDENTITY]


class _Scan(data_inventory._Scan):
    def __init__(self, service, task_id):
        super().__init__(service.store, service.dependencies)
        self.restored = {}
        self.fixed_inputs = set()
        with self.store.connection() as db:
            for path, original, restored in db.execute(
                "SELECT path,original,restored FROM task_restore_signatures WHERE task_id=?", (task_id,)
            ):
                old, new = json.loads(original), json.loads(restored)
                if len(old) == len(new) == 5 and old[:4] == new[:4]:
                    self.restored[Path(path)] = (old, new)
            self.dem_paths = {Path(row[0]) for row in db.execute("""
                SELECT p.path FROM products p JOIN task_products t ON p.id=t.product_id
                WHERE t.task_id=? AND json_extract(p.metadata,'$.raster_metadata.workbench_product')
                IN ('dem','reference')""", (task_id,))}
            # 跨任务复用的流程可能把已下载的文件设为固定配套文件，即使从未执行过。
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='command_pipelines'").fetchone():
                for raw, in db.execute("SELECT data FROM command_pipelines"):
                    try:
                        for step in json.loads(raw)["steps"]:
                            for value in step["params"].values():
                                if value.startswith("/"):
                                    self.fixed_inputs.add(Path(value).resolve())
                    except _ERRORS as exc:
                        self.problem("流程模板", exc)

    def signature(self, path, expected):
        # 工作台移动及还原只会更新 ctime。必须同时命中原签名和恢复日志。
        pair = self.restored.get(path)
        return pair[1] if pair and pair[0] == expected else expected

    def _add(self, path, *args, expected=None, **kwargs):
        super()._add(path, *args, expected=self.signature(path, expected), **kwargs)


def register_lola(service, task_id, target, signatures):
    """只由下载方在首次发布后写入。外部目录的 .lola.json 本身不授予删除权。"""
    with service.inventory.lock, data_inventory._connection(service.inventory.path) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS lola_files (
            task_id TEXT NOT NULL, path TEXT PRIMARY KEY, attrs TEXT NOT NULL, record_attrs TEXT NOT NULL)""")
        db.execute("INSERT OR REPLACE INTO lola_files VALUES (?,?,?,?)",
                   (task_id, str(target), json.dumps(signatures[0]), json.dumps(signatures[1])))


def _lola(service, scan, task_id, owned):
    pairs = []
    with data_inventory._connection(service.inventory.path) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='lola_files'").fetchone():
            return pairs
        for owner, name, raw, metadata in db.execute("SELECT task_id,path,attrs,record_attrs FROM lola_files"):
            target = Path(name)
            if not re.fullmatch(r"LDEM_[A-Z0-9_]+\.tif", target.name):
                continue
            record = target.with_suffix(".lola.json")
            for path, attrs in ((target, json.loads(raw)), (record, json.loads(metadata))):
                scan._add(path, owner, "image", "参考地形", "LOLA 发布记录", expected=attrs)
                if owner == task_id:
                    owned[path] = ("dem", attrs)
            if owner == task_id:
                pairs.append((str(target), str(record)))
    return pairs


def _downloads(service, task_id, owned):
    """重建冻结清单及下载目录。复用、仅核对本地同名文件均不取得所有权。"""
    with service.transfers.store.connection() as db:
        db.execute("BEGIN")
        jobs = db.execute("""
            SELECT j.*, m.document FROM download_jobs j
            JOIN download_manifests m ON m.id=j.manifest_id AND m.task_id=j.task_id
                AND m.search_id=j.search_id
            WHERE j.task_id=? AND j.status NOT IN ('queued','running')
            ORDER BY j.created_at, j.rowid""", (task_id,))
        for job in jobs:
            try:
                root = Path(archive_files.target_path(job["target_directory"]))
                doc = json.loads(job["document"])
                states = TransferStore.entries(db, job["id"])
                ids = [s["id"] for s in states]
                if plan_digest(doc, str(root), ids) != job["plan_sha256"]:
                    continue
                files = archive_files.verified_files(doc, ids)
                for state, source in zip(states, files, strict=True):
                    signature = state.get("file_attrs")
                    if (state.get("status") == "completed" and state.get("reused") is False
                            and state.get("verification") in ("size_local_sha256", "http_sha256", "pds4_md5")
                            and re.fullmatch("[0-9a-f]{64}", state.get("sha256") or "")
                            and all(state.get(k) == source[k] for k in ("id", "url", "filename", "relative_path"))
                            and isinstance(signature, list) and len(signature) == 5
                            and state.get("publish_id") == signature[:2]
                            and state.get("total_bytes") == state.get("downloaded_bytes") == signature[2]):
                        owned[root / source["relative_path"]] = ("downloads", signature)
            except _ERRORS:
                # 缺失或损坏的清单只作为引用，不能作为删除凭据。
                continue


def _command(scan, run, task_id, owned):
    plan = scan._read(run / "plan.json")
    # 命令库的固定配套文件可能从未出现在影像目录，亦可能尚未写入使用统计。
    for source in plan.get("sources", []):
        scan._add(Path(source["path"]), run.parent.name, "image", "命令库输入", "命令快照引用",
                  expected=source.get("attrs"))
    if run.parent.name != task_id:
        return
    state = scan._read(run / "state.json")
    if (plan.get("task_id") != task_id or state.get("task_id") != task_id or state.get("id") != run.name
            or state.get("status") != "succeeded" or state.get("argv") != plan.get("argv")):
        return
    for item in state["outputs"]:
        path = run / "results" / item["name"]
        if (path.name == item["name"] and str(path) == item["path"]
                and re.fullmatch("[0-9a-f]{64}", item["sha256"])):
            owned[path] = ("results", item["attrs"])


def _production(run, owned):
    state = production.document(run / "state.json")
    if state.get("status") in production.ACTIVE:
        return
    snapshot = production.snapshot_for(run, state)
    previous = []
    from .production_pairs import match_steps
    for step, report in zip(match_steps(snapshot,state["completed"]),state["completed"]):
        if (not re.fullmatch("[a-zA-Z0-9_.-]+", step["id"]) or step["id"] in (".", "..")
                or any(report[k] != step[k] for k in ("id", "kind", "label"))
                or report["plan_hash"] != state["hash"] or report["inputs"] != production.report_inputs(state["input_hashes"])
                or report["parents"] != production.parent_hashes(step, previous)
                or sum(item["role"] == "product" for item in report["files"]) != 1
                or production.document(run / "results" / step["id"] / "step.json") != report):
            break
        for item in report["files"]:
            if Path(item["name"]).name != item["name"] or not re.fullmatch("[0-9a-f]{64}", item["sha256"]):
                continue
            path = run / "results" / step["id"] / item["name"]
            category = "results" if item["role"] == "product" else "intermediate"
            owned[path] = (category, item["attrs"])
        previous.append(report)


def _scan(service, task_id, owned):
    # 与数据管理共用扫描器，直接查所有任务和归档任务，不依赖上次刷新的缓存。
    scan = _Scan(service, task_id)
    scan.collect()
    runs = set()
    for item in scan.files.values():
        path = Path(item["path"])
        if not path.is_relative_to(scan.root) or TRASH in path.parts:
            continue
        parts = path.relative_to(scan.root).parts
        if (len(parts) >= 4 and parts[0] in ("commands", "production")
                and re.fullmatch("[0-9a-f]{32}", parts[2])):
            runs.add(scan.root.joinpath(*parts[:3]))
    for run in sorted(runs):
        if run.resolve() != run:
            continue
        if run.parents[1].name == "commands":
            try:
                _command(scan, run, task_id, owned)
            except _ERRORS as exc:
                scan.problem(run, exc)
        elif run.parent.name == task_id:
            try:
                _production(run, owned)
            except _ERRORS:
                # 某一步已缺失或来源已变，后续依赖它的成果不再自动认领。
                continue
    return scan


def _finish(service, scan):
    with data_inventory._connection(service.inventory.path) as db:
        db.execute("BEGIN")
        for key, task in db.execute("SELECT id, task_id FROM activity_tasks"):
            if key in scan.files:
                scan.files[key]["task_ids"].add(task)
        locked = {row[0] for row in db.execute("SELECT id FROM activity WHERE locked=1")}
    scan.finish()
    return locked


def _protection(item, locked, scan):
    if scan.problems:
        return "文件索引扫描不完整，无法核对所有任务的引用"
    if len(item["task_ids"]) > 1:
        return "其他任务也在使用"
    if "计算队列引用" in item["reasons"]:
        return "计算队列仍在引用。要一并移除，请先取消或移除对应队列项"
    if item["id"] in locked:
        return "已在数据管理中手动锁定"
    if item["nlink"] > 1:
        return "硬链接共享文件"
    if item["status"] != "present":
        return "文件已变化、缺失或无法访问"
    if _AUXILIARY.intersection(item["reasons"]):
        return "辅助数据配置或视图仍在引用"
    if Path(item["path"]) in scan.fixed_inputs:
        return "已保存的流程正在引用"
    return ""


def _check_file(item):
    path = Path(item["path"])
    with archive_files.directory(path.parent) as fd:
        _check(archive_files.regular_stat(fd, path.name), item)
        with os.fdopen(os.open(path.name, archive_files.READ_FLAGS, dir_fd=fd), "rb") as stream:
            _check(os.fstat(stream.fileno()), item)
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _classify(service, scan, item, owned, reason):
    path = Path(item["path"])
    if path in owned:
        category, expected = owned[path]
        if _signature(item) != scan.signature(path, expected):
            reason = reason or "文件与发布时的签名不符"
    elif item["kind"] == "spice":
        category = "spice"
        if not item["managed"]:
            reason = reason or "本地核文件或无法确认来源"
        if not reason:
            try:
                if path.parent == scan.root / "lro-spice":
                    checksum, _, name = path.name.partition("-")
                    lro_kernels._target(path.parent, dict(name=name, md5=checksum))
                elif path.parent == scan.root / "kplo-spice":
                    kplo_kernels.url(path.name)
                else:
                    raise ValidationError("未登记的 SPICE 缓存目录")
                with service.cleanup._verified([item]):
                    pass
            except _ERRORS:
                reason = "SPICE 来源或内容校验失败，或有下载尚未完成"
    elif item["kind"] == "download" or "下载目标" in item["reasons"]:
        return "downloads", reason or "复用已有文件、下载未完成或缺少核验记录"
    elif item["stage"] == "参考地形" or path in scan.dem_paths or re.fullmatch(r"LDEM_[A-Z0-9_]+\.tif", path.name):
        return "dem", reason or "本地参考 DEM 或无可靠的下载归属记录"
    elif item["kind"] in ("result", "intermediate"):
        return ("results" if item["kind"] == "result" else "intermediate"), reason or "缺少可靠的成果发布凭据"
    elif item["kind"] == "image" or "输入伴随文件" in item["reasons"]:
        return "local", reason or "用户导入的原文件"
    else:
        return None, None
    if not reason:
        try:
            _check_file(item)
        except _ERRORS:
            reason = "文件正被占用、已变化或无法确认路径"
    return category, reason


def collect(service, task_id):
    """只返回本任务的文件。protected 为空才可由执行层再次核对后移动。"""
    result = {key: [] for key in LABELS}
    with service.inventory.lock:
        owned = {}
        scan = _scan(service, task_id, owned)
        _downloads(service, task_id, owned)
        pairs = _lola(service, scan, task_id, owned)
        locked = _finish(service, scan)
        for item in scan.files.values():
            if (task_id not in item["task_ids"] or item["status"] == "missing"
                    or TRASH in Path(item["path"]).parts):
                continue
            category, reason = _classify(service, scan, item, owned, _protection(item, locked, scan))
            if category:
                result[category].append(dict(path=item["path"], attrs=_signature(item),
                                             size=item["size"], protected=reason))
    dem = {row["path"]: row for row in result["dem"]}
    for pair in pairs:
        if not all(name in dem and not dem[name]["protected"] for name in pair):
            for name in pair:
                if name in dem and not dem[name]["protected"]:
                    dem[name]["protected"] = "配套的 DEM 或来源记录缺失、已变化或受保护"
    for rows in result.values():
        rows.sort(key=lambda row: row["path"])
    return result


def check_trash(service, task_id, paths):
    """还原或清空前，拒绝已在回收站中被再次登记、引用或锁定的文件。"""
    with service.inventory.lock:
        scan = _scan(service, task_id, {})
        for name in paths:
            scan._add(Path(name), None, "other", "回收站")
        locked = _finish(service, scan)
        for path in paths:
            item = scan.files[data_inventory._key(path)]
            reason = _protection(item, locked, scan)
            if reason or item["task_ids"]:
                raise ValidationError("暂不能操作回收站文件，" + (reason or "文件已被任务重新引用"))
