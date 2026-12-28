"""按任务下载经核对的 PDS LOLA LDEM，独占发布米制 GeoTIFF 和来源记录。"""

import errno
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import threading
import urllib.error
import uuid

from . import archive_files, lola_catalog, reference_import
from .domain import ConflictError, ValidationError
from .download_manifest import request
from .environment import small_json
from .production import digest, locked
from .store import now


def _check_space(parent, size):
    # IMG 为 Int16，完整 Float32 高程网格需要两倍空间，另留 TIFF 头和块索引余量。
    need = size * 3 + 128 * 1024**2
    usage = os.fstatvfs(parent)
    if usage.f_bavail * usage.f_frsize < need:
        raise ValidationError(f"目标磁盘空间不足，下载和转换共需约 {need/1e9:.2f} GB，请更换目录")


def _fetch(product, path, job):
    url, size = product["url"], product["bytes"]
    received, sha = 0, hashlib.sha256()
    # request 默认拒绝重定向。只接受与官方目录、PDS 标签一致的整幅栅格。
    with request(url, headers={"Accept-Encoding": "identity"}) as response:
        archive_files.response_info(response, dict(product, filename=path.name), 0, {})
        with path.open("xb") as stream:
            while block := response.read1(archive_files.CHUNK):
                job.check()
                received += len(block)
                if received > size:
                    raise ValidationError("LOLA 数据超过标签声明的大小，已停止下载")
                stream.write(block)
                sha.update(block)
                job.update(received=received)
    if received != size:
        raise ValidationError(f"LOLA 数据不完整，仅收到 {received} / {size} 字节，请重新下载")
    return sha.hexdigest()


def _reuse(parent, target, record, product, job):
    image = archive_files.regular_stat(parent, target.name)
    manifest = archive_files.regular_stat(parent, record.name)
    if image is None and manifest is None:
        return None
    job.update(stage="正在核验已有 DEM 的来源和 SHA-256")
    if image and manifest:
        try:
            saved = small_json(record)
        except (OSError, ValueError, RecursionError):
            saved = {}
        if (saved.get("format") == "workbench_lola_v1" and saved.get("product") == product
                and saved.get("height_units") == "m" and saved.get("height_reference") == "sphere_1737400"
                and re.fullmatch(r"[0-9a-f]{64}", str(saved.get("source_sha256", "")))
                and saved.get("tiff_bytes") == image.st_size
                and saved.get("tiff_sha256") == digest(target, job.check)
                and archive_files.attrs(image) == archive_files.attrs(target.lstat())
                and archive_files.attrs(manifest) == archive_files.attrs(record.lstat())):
            return [archive_files.attrs(image), archive_files.attrs(manifest)]
    raise ValidationError("已有同名文件，来源或内容无法核实。请更换目录，原文件已保留")


def _verify_pair(target, signatures):
    """登记前后核对同一组已校验文件，防止把目录里刚替换的文件当作官方转换成果。"""
    try:
        for path, expected in zip((target, target.with_suffix(".lola.json")), signatures, strict=True):
            if path.resolve() != path or archive_files.attrs(path.lstat()) != expected:
                raise ValidationError("LOLA DEM 或来源记录在登记期间发生变化，请重新核对")
    except (OSError, RuntimeError) as exc:
        raise ValidationError("LOLA DEM 或来源记录已无法读取，请重新核对") from exc


def _problem(exc):
    if isinstance(exc, OSError) and exc.errno in (errno.ENOSPC, errno.EDQUOT):
        return "目标磁盘空间或配额不足，请腾出空间后重试，或更换下载目录"
    if isinstance(exc, BlockingIOError):
        return "同一 DEM 正在准备，请稍后重试"
    if isinstance(exc, (urllib.error.URLError, http.client.HTTPException, ConnectionError, TimeoutError)):
        return "读取 PDS 高程数据失败，请检查网络并重新下载。" + str(exc)
    if isinstance(exc, FileExistsError):
        return "目标位置已存在同名文件，请更换目录，原文件已保留"
    if isinstance(exc, (PermissionError, NotADirectoryError)):
        return "请指定有写入权限的实际目录，不能使用文件或符号链接。" + str(exc)
    return str(exc) or "请检查磁盘空间和网络连接，再次下载"


class _Job:
    def __init__(self, revision, product, target):
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.info = dict(id=uuid.uuid4().hex, revision=revision, product_id=product["id"],
                         path=str(target), running=True, stage="检查 GDAL 和官方产品标签",
                         received=0, total=product["bytes"])

    def update(self, **changes):
        with self.lock:
            self.info.update(changes)

    def status(self):
        with self.lock:
            return dict(self.info)

    def check(self):
        if self.stop.is_set():
            raise InterruptedError("已停止下载")


class LolaDownloads:
    def __init__(self, service):
        self.service = service
        self.root = service.store.data_dir
        self.jobs = {}
        self.lock = threading.Lock()
        self.closed = False

    def status(self, task_id):
        with self.lock:
            job = self.jobs.get(task_id)
            if job:
                return job.status()
        self.service.store.get_task(task_id)
        return {"running": False}

    def start(self, task_id, payload):
        if (not isinstance(payload, dict) or set(payload) != {"revision", "product_id", "directory"}
                or type(payload["revision"]) is not int or not isinstance(payload["directory"], str)
                or not isinstance(payload["product_id"], str)
                or not re.fullmatch(r"LDEM_[A-Z0-9_]{1,40}", payload["product_id"])):
            raise ValidationError("请在研究区检索结果中选择一项 LOLA DEM")
        task = self.service.store.get_task(task_id)
        if task["revision"] != payload["revision"]:
            raise ConflictError("任务已修改，请重新检索当前研究区的 LOLA DEM")
        if not task["region"]:
            raise ValidationError("请先保存研究区，再检索和下载 LOLA DEM")
        row = lola_catalog.candidate(task["region"], payload["product_id"])
        root = payload["directory"] or str(self.root / "reference-dem" / "LOLA")
        target = Path(archive_files.target_path(root)) / (row["id"] + ".tif")
        job = _Job(task["revision"], row, target)
        with self.lock:
            if self.closed or task_id in self.jobs and self.jobs[task_id].status()["running"]:
                raise ConflictError("当前任务已有 LOLA DEM 正在准备，请等待完成或先停止")
            job.thread = threading.Thread(target=self._run, args=(job, task, row, target),
                                          name="lola-dem", daemon=False)
            try:
                job.thread.start()
            except (RuntimeError, OSError) as exc:
                raise ValidationError("无法启动 LOLA DEM 下载，请稍后重试。") from exc
            self.jobs[task_id] = job
        return job.status()

    def stop(self, task_id, payload):
        with self.lock:
            job = self.jobs.get(task_id)
            if not job or payload != {"id": job.status()["id"]}:
                raise ConflictError("LOLA 下载记录已变化，请刷新后重试")
            with job.lock:
                if job.info["running"] and not job.info.get("finishing"):
                    job.stop.set()
                    job.info["stopping"] = True
                return dict(job.info)

    def close(self):
        with self.lock:
            self.closed = True
            jobs = list(self.jobs.values())
        for job in jobs:
            job.stop.set()
        for job in jobs:
            job.thread.join()

    def _run(self, job, task, row, target):
        try:
            with locked(self.root / (row["id"] + ".lock")):
                reference_import.check_lola_environment(self.service)
                job.check()
                product = lola_catalog.product(task["region"], row["id"])
                if any(product[key] != row[key] for key in ("id", "url", "bytes", "width", "height")):
                    raise ValidationError("官方标签与检索结果不一致，请重新检索")
                job.check()
                if self.service.store.get_task(task["id"])["revision"] != task["revision"]:
                    raise ConflictError("任务已更改，请重新检索当前研究区的 LOLA DEM")
                with archive_files.directory(target.parent, create=True) as parent:
                    reused, signatures = self._prepare(task["id"], job, product, target, parent)
                self.service.inventory.record_use(target, task["id"])
                if self.service.store.get_task(task["id"])["revision"] != task["revision"]:
                    raise ConflictError("任务已更改。DEM 已保留，请在新研究区重新检查本地文件")
                job.update(stage="检查 DEM 头部和研究区范围", reused=reused)
                _verify_pair(target, signatures)
                candidate = reference_import.import_dem(self.service, task["id"], str(target))
                _verify_pair(target, signatures)
                if self.service.store.get_task(task["id"])["revision"] != task["revision"]:
                    raise ConflictError("任务已更改。DEM 已保留，请在新研究区重新检查本地文件")
                job.update(candidate=candidate, stage="已复用本地 DEM" if reused else "已下载并转换为 GeoTIFF")
        except Exception as exc:
            if job.stop.is_set():
                job.update(stage="已停止", cancelled=True)
            else:
                job.update(stage="LOLA DEM 准备失败", error=_problem(exc)[:1000])
        finally:
            job.update(running=False, stopping=False, finishing=False)

    def _prepare(self, task_id, job, product, target, parent):
        record = target.with_suffix(".lola.json")
        signatures = _reuse(parent, target, record, product, job)
        if signatures:
            with job.lock:
                job.check()
                job.info.update(finishing=True, received=product["bytes"])
            return True, signatures
        _check_space(parent, product["bytes"])
        with tempfile.TemporaryDirectory(prefix=".lola-", dir=target.parent) as folder:
            temp = Path(folder)
            raw, output, metadata = temp / "source.img", temp / target.name, temp / record.name
            job.update(stage="下载原始 LOLA 高程网格")
            source_hash = _fetch(product, raw, job)
            job.check()
            job.update(stage="转换为米制 GeoTIFF")
            reference_import.convert_lola(self.service, product, raw, output, job.stop.is_set)
            job.check()
            job.update(stage="核验 GeoTIFF 并记录来源")
            if output.is_symlink() or not output.is_file() or not output.stat().st_size:
                raise ValidationError("未生成有效的 GeoTIFF，请检查 GDAL 环境和磁盘空间")
            document = dict(format="workbench_lola_v1", product=product, source_sha256=source_hash,
                            tiff_sha256=digest(output, job.check), tiff_bytes=output.stat().st_size,
                            created_at=now(), height_units="m", height_reference="sphere_1737400")
            content = json.dumps(document, ensure_ascii=False, indent=2).encode("utf-8")
            metadata.write_bytes(content)
            with job.lock:
                job.check()
                job.info["finishing"] = True

            def publish(file):
                original = archive_files.attrs(file.stat())
                archive_files.publish(parent, str(file.relative_to(target.parent)), file.name)
                info = archive_files.regular_stat(parent, file.name)
                if not info or info.st_nlink != 1 or archive_files.attrs(info)[:4] != original[:4]:
                    raise ValidationError("LOLA DEM 或来源记录在发布期间发生变化，请重新检查文件")
                return archive_files.attrs(info)

            # 先发布小型来源记录，避免写入失败时遗留无法复用的同名大文件。
            with metadata.open("rb") as source:
                manifest = None
                try:
                    manifest = publish(metadata)
                    signatures = [publish(output), manifest]
                except (OSError, ValidationError):
                    # 记录可能已创建但同步未完成。只撤回本次仍打开、未被改动的孤立记录。
                    try:
                        info = archive_files.regular_stat(parent, record.name)
                        if (info and archive_files.regular_stat(parent, target.name) is None
                                and (not manifest or archive_files.attrs(info) == manifest)
                                and source.read(len(content) + 1) == content
                                and archive_files.attrs(info) == archive_files.attrs(os.fstat(source.fileno()))
                                and archive_files.attrs(info) == archive_files.attrs(os.stat(record.name, dir_fd=parent, follow_symlinks=False))):
                            os.unlink(record.name, dir_fd=parent)
                            os.fsync(parent)
                    except (OSError, ValidationError):
                        pass
                    raise
            from .task_files import register_lola
            try:
                register_lola(self.service, task_id, target, signatures)
            except (OSError, sqlite3.Error):
                # 可继续导入已验证的 DEM。无登记凭据时删除任务将保留文件。
                job.update(cleanup_warning="未能登记下载归属，删除任务时将保留该 DEM")
        return False, signatures
