"""独立归档下载进程。只读取已保存的计划，不接受命令或任意请求地址。"""

import argparse
from collections import deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextvars import copy_context
from copy import copy
import errno
import fcntl
import hashlib
import http.client
import os
import shutil
import socket
import ssl
import stat
import time
import traceback
import urllib.error
from pathlib import Path

from . import archive_alternate as alternate
from . import archive_files as archive
from . import aria_download
from . import download_manifest as source
from . import download_network, download_tuning
from .domain import ValidationError
from .data_inventory import record_use
from .store import now
from .transfers import TransferStore


class ShortRead(http.client.IncompleteRead):
    """服务端提前结束正文，已落盘的部分由断点摘要保护。"""


class Stopped(Exception):
    def __init__(self, request):
        self.status = "paused" if request in ("pause", "switch:direct", "switch:system") else "cancelled"


# 复用成品只替换已完成记录。原批次的断点、来源版本和摘要必须成组保留，
# 不能用另一个批次的 ETag、已完成字节数或备用来源拼接本批次的前缀。
CHECKPOINT_KEYS = ("partial_id", "prefix_sha256", "downloaded_bytes", "total_bytes",
                   "etag", "resolved_url", "last_modified", "remote_sha256", "alternate",
                   "ready_sha256", "aria_dir", "download_method")


def hash_stream(stream, size, poll):
    sha = hashlib.sha256()
    md5 = hashlib.md5(usedforsecurity=False)
    stream.seek(0)
    left = size
    while left:
        poll()
        block = stream.read(min(archive.CHUNK, left))
        if not block:
            raise ValidationError("文件读取提前结束，不能通过摘要核对")
        sha.update(block)
        md5.update(block)
        left -= len(block)
    return sha, md5


def error_message(exc):
    cause = source.connection_cause(exc)
    if isinstance(cause, ssl.SSLCertVerificationError):
        return "无法验证归档站点的安全证书，已停止下载。请核对系统日期、代理和受信任证书，再重试失败文件。"
    if isinstance(exc,OSError) and exc.errno in (errno.ENOSPC,errno.EDQUOT):
        return "下载盘可用空间或配额不足。请先释放空间或增加配额，再重试失败文件。保留 .part 文件可供断点核对。"
    if isinstance(cause, (http.client.IncompleteRead, ssl.SSLEOFError)):
        reason = "加密连接提前断开" if isinstance(cause, ssl.SSLEOFError) else "文件未传完整，来源提前结束响应"
        return reason + "。自动重试后仍中断，已保留进度。请在「传输批次」点击「重试失败文件」，程序会先核对断点。"
    if isinstance(exc, urllib.error.HTTPError):
        exc.close()
        if exc.code == 429:
            return "来源限制了请求频率（HTTP 429），请稍后重试"
        return f"归档请求失败（HTTP {exc.code}）"
    if source.transient_error(exc) or _network_unreachable(cause):
        return "连接超时或中断，已保留断点，请稍后重试"
    if isinstance(exc, FileExistsError):
        return "目标文件已存在，未覆盖。请先匹配本地文件或更换目录"
    if isinstance(exc, NotADirectoryError):
        return "下载目录包含符号链接或非目录项，请使用磁盘上的实际目录"
    return str(exc)[:700] or type(exc).__name__


class Transfer:
    def __init__(self, store, job, files):
        self.store = store
        self.job = job
        self.ids = {f["id"] for f in files}
        self.labels = {}
        self.last_poll = 0

    def poll(self, force=False):
        if not force and time.monotonic() - self.last_poll < 0.2:
            return
        self.last_poll = time.monotonic()
        with self.store.connection() as db:
            row = db.execute("SELECT request FROM download_jobs WHERE id=?", (self.job["id"],)).fetchone()
        if not row or row[0]:
            raise Stopped(row[0] if row else "cancel")

    def save(self, state):
        self.store.checkpoint(self.job["id"], state)

    def evidence(self, file):
        label_id = file.get("label_id")
        if not label_id or label_id not in self.ids:
            return {}
        if label_id not in self.labels:
            raise ValidationError("所选配套标签尚未通过核对，请先重试标签下载")
        records = self.labels[label_id]
        if records is None:  # 独立 PDS3 LBL 尚无可用的文件摘要
            return {}
        matches = [r for r in records if r["filename"] == file["filename"]]
        if len(matches) != 1:
            raise ValidationError("所选 XML 没有唯一对应当前文件的 File 记录")
        return matches[0]

    def verify(self, stream, file, state, expected_sha):
        """从磁盘回读全文件。只有响应、落盘内容、已选明确配套声明一致才发布。"""
        evidence = self.evidence(file)
        if expected_sha is None and not (state.get("reused") and evidence.get("md5")):
            raise ValidationError("目标文件已存在，缺少可信下载摘要或配套 XML 校验值，未复用或覆盖")
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size != state["total_bytes"]:
            raise ValidationError("文件大小不符，未通过内容检查")
        if evidence.get("bytes") is not None and evidence["bytes"] != info.st_size:
            raise ValidationError("文件大小与配套 XML 的声明不符")
        stream.seek(0)
        limit = archive.MAX_LABEL if file["filename"].lower().endswith(".xml") else 4096
        callisto = file.get("target") == "Callisto"
        label = None if callisto else archive.validate_header(file["filename"], stream.read(limit))
        sha, md5 = hash_stream(stream, info.st_size, self.poll)
        digest = sha.hexdigest()
        if callisto:
            from .callisto_catalog import verify_download
            verify_download(file, stream, info.st_size, digest, md5.hexdigest())
        if state.get("alternate"):
            proof = state["alternate"]
            alternate.verify(stream, file, proof, md5.hexdigest(), info.st_size)
            if evidence.get("md5") not in (None, proof["md5"]):
                raise ValidationError("备用归档与所选 XML 声明的整文件 MD5 不一致")
            evidence = proof
        changed = archive.attrs(os.fstat(stream.fileno())) != archive.attrs(info)
        if changed or (expected_sha is not None and digest != expected_sha):
            raise ValidationError("回读 SHA-256 不一致或核对期间文件已经变化")
        if evidence.get("md5") and evidence["md5"] != md5.hexdigest():
            raise ValidationError("文件与配套 XML 的 MD5 不符，未通过校验")
        if state.get("remote_sha256") and state["remote_sha256"] != digest:
            raise ValidationError("文件与响应声明的 SHA-256 不符")
        if file["role"] == "label":
            self.labels[file["id"]] = label
        verification = "history_sha256" if state.get("reused") else "size_local_sha256"
        if evidence.get("md5"):
            verification = "pds4_md5"
        elif state.get("remote_sha256"):
            verification = "http_sha256"
        state.update(
            sha256=digest,
            downloaded_bytes=info.st_size,
            checked_at=now(),
            verification=verification,
            label_md5=evidence.get("md5"),
            label_bytes=evidence.get("bytes"),
        )
        return archive.identity(info)

    def reuse(self, parent, final, file, state):
        """只读核对其他批次的落盘文件。完整通过后才替换本批次的进度。"""
        previous = self.store.previous_file(self.job, file)
        if file.get("bytes") not in (None, final.st_size):
            raise ValidationError("目标文件大小与当前清单不符，未复用或覆盖")
        if previous:
            if previous.get("total_bytes") != final.st_size:
                raise ValidationError("目标文件大小与历史记录不符，未复用或覆盖")
            if archive.strong_etag(file.get("etag")) and file["etag"] != previous.get("etag"):
                raise ValidationError("目标文件版本与当前清单不符，未复用或覆盖")
        # 没有历史记录时，只有已选且通过核对的官方 XML 文件摘要可用作依据。
        expected = previous["sha256"] if previous else None
        checked = {
            key: file[key] for key in ("id", "filename", "relative_path", "role", "display_only", "url")
        }
        if "budget_check" in state:
            checked["budget_check"] = state["budget_check"]
        checked.update(
            reused=True,
            engine=state.get("engine", "builtin"),
            network=state.get("network", "system"),
            label_id=file.get("label_id"),
            total_bytes=final.st_size,
            quality_status="not_evaluated",
            resumed_bytes=0,
            error=None,
        )
        if previous:
            for key in ("etag", "last_modified", "remote_sha256", "resolved_url", "alternate"):
                if key in previous:
                    checked[key] = previous[key]
        with os.fdopen(os.open(file["filename"], archive.READ_FLAGS, dir_fd=parent), "rb") as stream:
            if archive.attrs(os.fstat(stream.fileno())) != archive.attrs(final):
                raise ValidationError("目标文件在复用前已被替换")
            checked["publish_id"] = self.verify(stream, file, checked, expected)
        current = archive.regular_stat(parent, file["filename"])
        if not current or archive.attrs(current) != archive.attrs(final):
            raise ValidationError("目标文件在复用核对期间发生变化")
        checked.update(status="completed", file_attrs=archive.attrs(current))
        if state.get("partial_id"):
            checked["retained_checkpoint"] = {k: state[k] for k in CHECKPOINT_KEYS if k in state}
        self.save(checked)
        # 并发调度仍持有原进度对象，磁盘复用不应被计为网络恢复成功。
        state.update(status="completed", reused=True)

    def partial(self, parent, name, state):
        existing = archive.regular_stat(parent, name)
        flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
        if existing is None:
            flags |= os.O_CREAT | os.O_EXCL
        fd = os.open(name, flags, 0o600, dir_fd=parent)
        try:
            info = os.fstat(fd)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_uid != os.geteuid()
                or existing
                and archive.identity(info) != state.get("partial_id")
            ):
                raise ValidationError("断点文件身份不符，不会改写此文件")
            if existing is None:
                state.update(
                    partial_id=archive.identity(info),
                    downloaded_bytes=0,
                    prefix_sha256=hashlib.sha256().hexdigest(),
                    etag=None,
                    ready_sha256=None,
                )
                self.save(state)
            return os.fdopen(fd, "r+b")
        except BaseException:
            os.close(fd)
            raise

    def remote(self, file, state, offset):
        headers = {"Accept-Encoding": "identity"}
        if offset:
            headers.update({"Range": f"bytes={offset}-", "If-Range": state["etag"]})
        try:
            return source.request(file["url"], asset_url=file["url"], headers=headers, timeout=12)
        except urllib.error.HTTPError as error:
            if error.code != 416 or not offset:
                raise
            error.close()
            self.poll(True)
            return source.request(
                file["url"], asset_url=file["url"], headers={"Accept-Encoding": "identity"}, timeout=12
            )

    def fetch(self, parent, stream, file, state, proof=None):
        # 崩溃时磁盘尾部可能超出上次提交的进度，只重用有摘要证据的前缀。
        offset = state["downloaded_bytes"]
        before = archive.attrs(os.fstat(stream.fileno()))
        sha, _ = hash_stream(stream, offset, self.poll)
        if sha.hexdigest() != state.get("prefix_sha256"):
            raise ValidationError("断点摘要不符，未拼接或覆盖已有文件")
        if not archive.strong_etag(state.get("etag")) or offset >= (state.get("total_bytes") or 0):
            offset = 0
        self.poll(True)
        target = file
        if proof:
            target = dict(file, url=proof["url"])
            if state.get("resolved_url") != target["url"] or not state.get("alternate"):
                offset = 0
        with self.remote(target, state, offset) as response:
            evidence = self.evidence(file)
            offset, info = archive.response_info(response, target, offset, state,
                                                 proof["bytes"] if proof else evidence.get("bytes"))
            total = info["total_bytes"]
            if proof:
                if (total != proof["bytes"] or evidence.get("md5") not in (None, proof["md5"])):
                    raise ValidationError("NASA PDS 与已选文件证据不符，未拼接或覆盖断点")
                if (archive.strong_etag(state.get("etag")) and state["etag"] != info["etag"]
                        and not state.get("remote_sha256")):
                    raise ValidationError("来源已更换且断点文件版本不同，请核实来源后新建下载")
            if evidence.get("bytes") not in (None, total):
                raise ValidationError("远端体积与所选 XML 声明不符")
            representation_sha = archive.sha256_header(response.headers.get("Repr-Digest"))
            content_sha = archive.sha256_header(response.headers.get("Content-Digest"))
            if not offset:
                sha = hashlib.sha256()
            if (offset or proof) and state.get("remote_sha256"):
                if representation_sha and representation_sha != state["remote_sha256"]:
                    raise ValidationError("断点之前的来源摘要已变化")
                representation_sha = state["remote_sha256"]
            staged = os.fstat(stream.fileno())
            if staged.st_nlink != 1:
                raise ValidationError("断点文件出现其他链接，已停止")
            if archive.attrs(staged) != before:
                raise ValidationError("等待响应期间断点文件已变化，未拼接或覆盖")
            # 弱 ETag 或来源忽略 Range 时要原地重写，不能为同一段已占用空间预留两次。
            # 仅抵扣核过摘要且实际分配的前缀，余量不够时仍原样保留断点。
            occupied = offset or min(total, state["downloaded_bytes"], staged.st_size, staged.st_blocks * 512)
            archive.free_space(parent, total - occupied)
            stream.seek(offset)
            stream.truncate()
            if proof:
                state["alternate"] = proof
            state.update(
                info,
                status="downloading",
                stream_speed=None,stream_sampled_at=None,
                downloaded_bytes=offset,
                prefix_sha256=sha.hexdigest(),
                remote_sha256=representation_sha or (content_sha if not offset else None),
            )
            self.save(state)
            received = hashlib.sha256()
            checkpoint = started = time.monotonic()
            try:
                read = getattr(response, "read1", response.read)
                while True:
                    self.poll()
                    block = read(archive.CHUNK)
                    if not block:
                        break
                    if stream.tell() + len(block) > total:
                        raise ValidationError("收到的数据多于声明大小")
                    stream.write(block)
                    sha.update(block)
                    received.update(block)
                    stamp=time.monotonic()
                    if stamp - checkpoint >= 0.8:
                        # Averages belong to this response. A verified prefix,
                        # skipped file or local checksum is never network traffic.
                        state.update(stream_speed=(stream.tell()-offset)/(stamp-started),
                                     stream_sampled_at=time.time())
                        self.flush(stream, sha, state)
                        archive.free_space(parent, total - stream.tell())
                        checkpoint = time.monotonic()
            finally:
                state.update(stream_speed=None,stream_sampled_at=None)
                self.flush(stream, sha, state)
            if stream.tell() < total:
                raise ShortRead(b"", total - stream.tell())
            if content_sha and content_sha != received.hexdigest():
                raise ValidationError("HTTP 响应正文 SHA-256 不符")
        return sha.hexdigest()

    def flush(self, stream, sha, state):
        stream.flush()
        os.fsync(stream.fileno())
        state.update(downloaded_bytes=stream.tell(), prefix_sha256=sha.hexdigest())
        self.save(state)

    def fetch_with_retry(self, parent, stream, file, state):
        switched = bool(state.get("alternate"))
        retries = 0
        while True:
            self.poll(True)
            try:
                proof = alternate.inspect(file, state) if switched else None
                return self.fetch(parent, stream, file, state, proof)
            except (OSError, http.client.HTTPException) as exc:
                can_switch = not switched and alternate.unreachable(exc) and alternate.candidate(file)
                eof = isinstance(source.connection_cause(exc), (http.client.IncompleteRead, ssl.SSLEOFError))
                if source.transient_error(exc) and retries < (2 if eof else 1):
                    retries += 1
                    self.poll(True)
                    for _ in range(5 * 2**(retries-1)):
                        time.sleep(0.05)
                        self.poll()
                elif can_switch:
                    switched = True
                    state["alternate_attempt"] = "NASA PDS"
                else:
                    raise
                if isinstance(exc, urllib.error.HTTPError):
                    exc.close()
            # fetch 的 finally 已落盘并记录前缀。完整重走身份、摘要及范围检查。
            self.poll(True)
            state["connection_retries"] = state.get("connection_retries", 0) + 1
            self.save(state)

    def process(self, file, state):
        path = Path(self.job["target_directory"]) / file["relative_path"]
        name = path.name
        part = f".lunar-{self.job['id']}-{file['id'][:16]}.part"
        local_only = self.job["mode"] == "verify"
        state.update(error=None, status="checking", verification="not_checked")
        self.save(state)
        with archive.directory(path.parent, create=not local_only) as parent:
            final = archive.regular_stat(parent, name)
            relinked = False
            if final is not None:
                if not local_only and not state.get("publish_id"):
                    return self.reuse(parent, final, file, state)
                # 包括已完成文件和原子发布刚完成、数据库提交前意外退出的情况。
                if not state.get("sha256") or not state.get("publish_id"):
                    raise FileExistsError(name)
                if archive.identity(final) != state["publish_id"]:
                    raise ValidationError("目标文件已被替换，未覆盖或采用其内容")
                verified = archive.attrs(final)
                with os.fdopen(os.open(name, archive.READ_FLAGS, dir_fd=parent), "rb") as stream:
                    if self.verify(stream, file, state, state["sha256"]) != state["publish_id"]:
                        raise ValidationError("文件在核验期间已被替换")
                staged = archive.regular_stat(parent, part)
                if not local_only and not state.get("reused") and staged and archive.identity(staged) == state["publish_id"]:
                    os.unlink(part, dir_fd=parent)
                    os.fsync(parent)
                    relinked = True
            else:
                if local_only:
                    raise ValidationError("下载记录中的文件不存在，未联网补取")
                if state.get("reused"):
                    # 同批其他文件失败后再继续，期间复用的成品可能已移走。
                    # 先还原原批次断点，再由 partial / fetch 重新核对身份和前缀。
                    saved = state.pop("retained_checkpoint", {})
                    for key in (*CHECKPOINT_KEYS, "publish_id", "file_attrs", "sha256", "checked_at",
                                "label_md5", "label_bytes"):
                        state.pop(key, None)
                    state.update(downloaded_bytes=0, total_bytes=file.get("bytes"), resumed_bytes=0)
                    state.update({k: saved[k] for k in CHECKPOINT_KEYS if k in saved})
                state["reused"] = False
                self.evidence(file)
                with self.partial(parent, part, state) as stream:
                    # 只有完整读到响应末尾、响应摘要也通过后才保存此标记。
                    # 在回读核对期间暂停时，继续操作只需重新回读，无需下载第二份。
                    if not state.get("ready_sha256"):
                        if file.get("target") == "Callisto" and file["scene_id"] == "usgs":
                            from . import callisto_ranges
                            digest = callisto_ranges.accelerated(self, parent, stream, file, state)
                        else:
                            digest = aria_download.accelerated(self, parent, stream, file, state, part)
                        if digest is None:
                            state["download_method"] = "内置下载"
                            digest = self.fetch_with_retry(parent, stream, file, state)
                        state["ready_sha256"] = digest
                    state["status"] = "checking"
                    self.save(state)
                    self.poll(True)
                    verified = archive.attrs(os.fstat(stream.fileno()))
                    try:
                        state["publish_id"] = self.verify(stream, file, state, state["ready_sha256"])
                    except ValidationError:
                        state["ready_sha256"] = None
                        raise
                    self.poll(True)
                    state["status"] = "publishing"
                    self.save(state)
                    staged = archive.regular_stat(parent, part)
                    if not staged or staged.st_nlink != 1 or archive.attrs(staged) != verified:
                        raise ValidationError("发布前断点文件已变化，未发布")
                    archive.publish(parent, part, name)
                    relinked = True
            published = archive.regular_stat(parent, name)
            # 发布或清理同一文件的断点硬链接会改变 ctime，大小与 mtime 仍须和回读时一致。
            current = archive.attrs(published) if published else None
            if not current or current[:-1] != verified[:-1] or (not relinked and current != verified):
                raise ValidationError("回读后目标文件已变化，未通过核验")
            state.pop("ready_sha256", None)
            state.update(status="completed", file_attrs=current)
            self.save(state)


def link_stereo(store, job, poll=lambda:None):
    """下载进程独立收尾，不依赖窗口轮询，也不改变用户当前的本地勾选。"""
    from .transfers import smart_plan, pending_labels, TransferManager
    with store.connection() as db:
        current=smart_plan(db,job)
        if not current:
            return
        states = store.entries(db, job["id"])
        stereo=current["options"]["mode"] in ("stereo","precision")
        labels=pending_labels(current,states)
        if not stereo and not labels:
            return
    from types import SimpleNamespace
    from .catalog import Catalog
    from .online_search import OnlineSearch
    from .store import TaskStore
    from .selection_apply import saved

    tasks = TaskStore(store.root)
    searches = OnlineSearch(tasks)
    service = SimpleNamespace(store=tasks, searches=searches)
    tid, sid, mid = job["task_id"], job["search_id"], job["manifest_id"]
    plan = saved(service, tid, sid, manifest_id=mid)
    if not plan or plan["stale"]:
        return
    planner = source.DownloadPlanning(searches)
    try:
        if not planner.get(tid, sid, mid).get("smart_selection"):
            return
        checked={}
        if labels or any(f["status"]=="completed" and f["role"] in ("raw","calibrated") for f in states):
            TransferManager(planner)._import_job(dict(job, files=states), Catalog(tasks, searches),
                                                 labels_only=not stereo,poll=poll,digest_cache=checked)
        poll()
        saved(service, tid, sid, refresh=True, manifest_id=mid,poll=poll,digest_cache=checked)
    finally:
        planner.close()


RECONNECT_DELAYS = (3, 8, 15)


def _network_unreachable(cause):
    return isinstance(cause, OSError) and cause.errno in (
        errno.ENETUNREACH, errno.EHOSTUNREACH, errno.ENETDOWN, errno.ENETRESET, socket.EAI_AGAIN)


def _reconnectable(exc, state):
    return (isinstance(exc, aria_download.ConnectionInterrupted)
            or (isinstance(exc, download_network.DirectUnavailable) and bool(state.get("downloaded_bytes")))
            or _network_unreachable(source.connection_cause(exc)))


def _wait_for_reconnect(worker, state, delay):
    with worker.store.connection() as db:
        for _ in range(4 * delay):
            row = db.execute("""SELECT j.request, json_extract(f.state,'$.retry_now')
                                FROM download_jobs j JOIN download_files f ON j.id=f.job_id
                                WHERE j.id=? AND f.file_id=?""", (worker.job["id"], state["id"])).fetchone()
            if not row or row[0]:
                raise Stopped(row[0] if row else "cancel")
            if row[1]:
                return
            time.sleep(.25)


def _process_with_reconnect(worker, file, state):
    # Recreate the transport after a network change. Keep the user's route and
    # let process() revalidate the same partial, label and destination.
    for attempt in range(len(RECONNECT_DELAYS) + 1):
        if attempt:
            worker.poll(True)
        try:
            with download_network.connection_mode(state):
                return worker.process(file, state)
        except (ValidationError, OSError) as exc:
            if (worker.job["mode"] != "download" or attempt == len(RECONNECT_DELAYS)
                    or not _reconnectable(exc, state)):
                raise
            delay = RECONNECT_DELAYS[attempt]
            state.update(status="reconnecting", reconnect_attempt=attempt+1,
                         reconnect_at=time.time()+delay, connection_retries=state.get("connection_retries", 0)+1)
            worker.save(state)
            try:
                _wait_for_reconnect(worker, state, delay)
            finally:
                state.pop("reconnect_at", None)
                state.pop("reconnect_attempt", None)


def _run_file(worker, file, state):
    # A stop before any work must not mark a previously completed file paused.
    worker.poll(True)
    try:
        _process_with_reconnect(worker, file, state)
    except Stopped as exc:
        state.update(status=exc.status)
        worker.save(state)
        raise
    except Exception as exc:
        message = error_message(exc)
        if file["role"] == "label":
            worker.labels.pop(file["id"], None)
        state.update(status="failed", verification="failed", error=message)
        worker.save(state)
        print(now(), file["filename"], message, flush=True)
        halt = (isinstance(exc, download_network.DirectUnavailable) or
                isinstance(exc, urllib.error.HTTPError) and exc.code in (429, 503))
        return message, halt
    return None, False


SSI_SLOTS = 6


def _ssi(file):
    # Only the built-in Galileo index can supply these frozen files.
    return file.get("target") == "Callisto" and file["role"] == "raw" and not file.get("instrument")


def _parallel_size(worker, file, state):
    if worker.job["mode"] == "download" and _ssi(file):
        # No HEAD round-trip just to schedule an 800 × 800 SSI segment.
        # Reserve conservatively. fetch() checks the real length before writing.
        return state.get("total_bytes") or 2 * 1024**2
    if (worker.job["mode"] != "download" or state.get("engine") not in ("aria2-6", download_tuning.ENGINE)
            or not aria_download.shadowcam_cub(file) or not file.get("label_id")
            or not shutil.which("aria2c")):
        return 0
    try:
        proof = worker.evidence(file)
    except ValidationError:
        return 0  # Let the normal per-file path report missing/invalid labels.
    return (proof.get("bytes") or 0) if proof.get("md5") else 0


def _run_files(worker, files, states):
    # verified_files puts labels first. Finish them serially before sharing the
    # read-only evidence. Each in-flight CUB has its own poll clock and context.
    failed, pending = {}, {}
    remaining = deque(range(len(files)))
    positions = {file["id"]: i for i, file in enumerate(files)}
    live = worker.job["mode"] == "download"
    ssi = live and any(_ssi(file) for file in files)
    tuning = None
    if live and states[0].get("engine") == download_tuning.ENGINE:
        tuning = worker.tuning = download_tuning.Tuning(worker.store, states[0]["network"])
    capacity = SSI_SLOTS if ssi else max(download_tuning.PROFILES) if tuning else 2
    halt = False

    def collect(file, result):
        nonlocal halt
        message, stop = result
        if message:
            failed[file["id"]] = message
            halt |= stop
        else:
            failed.pop(file["id"], None)
            record_use(worker.store.root, Path(worker.job["target_directory"]) / file["relative_path"],
                       worker.job["task_id"])

    def drain(timeout=None):
        if tuning:
            tuning.observe([states[i] for i, _ in pending.values()])
            timeout = 1 if timeout is None else timeout
        for future in wait(pending, timeout=timeout, return_when=FIRST_COMPLETED).done:
            index, _ = pending.pop(future)
            result = future.result()
            if tuning and not states[index].get("reused"):
                tuning.result(not result[0])
            collect(files[index], result)

    with ThreadPoolExecutor(max_workers=capacity, thread_name_prefix="ssi" if ssi else "shadowcam") as pool:
        while not halt:
            if len(pending) == capacity or any(f.done() for f in pending):
                drain()
                continue
            closing = not remaining and not pending
            if live and (failed or closing):
                requested = worker.store.take_retries(worker.job["id"], closing=closing)
                if requested:
                    # Frozen order puts retrying labels before their dependent images.
                    priority = [positions[fid] for fid in requested]
                    already = set(priority)
                    remaining = deque(priority + [i for i in remaining if i not in already])
            if not remaining:
                if not pending:
                    break
                # A retry can fill the idle slot even while the last CUB is active.
                drain(.5 if live and failed else None)
                continue
            index = remaining[0]
            file, state = files[index], states[index]
            size = _parallel_size(worker, file, state)
            # Every live CUB needs space for its sparse download and verified copy.
            if pending:
                if any(i == index for i, _ in pending.values()):
                    # A second click may have seen this retry just before its
                    # first checkpoint. Never dispatch an already successful file.
                    drain()
                    if not any(i == index for i, _ in pending.values()) and file["id"] not in failed:
                        remaining.popleft()
                    continue
                if not size:
                    drain()
                    continue
                if ssi:
                    # No preceding XML labels here. The first thread may still
                    # be opening the new destination when the next is scheduled.
                    with archive.directory(worker.job["target_directory"], create=True) as folder:
                        disk = os.fstatvfs(folder)
                else:
                    disk = os.statvfs(worker.job["target_directory"])
                needed = 2 * (size + sum(n for _, n in pending.values())) + archive.RESERVE
                if disk.f_bavail * disk.f_frsize < needed:
                    drain()
                    continue
            if tuning and size:
                active = [states[i]["smart_connections"] for i, _ in pending.values()]
                slots, count = tuning.allocation(len(pending) + len(remaining), active)
                if not count:
                    drain()
                    continue
                state.update(smart_connections=count, smart_slots=slots)
            remaining.popleft()
            if size:
                pending[pool.submit(copy_context().run, _run_file, copy(worker), file, state)] = (index, size)
            else:
                collect(file, _run_file(worker, file, state))
        while pending:
            drain()
    return failed


def execute(store, job_id):
    while True:
        result = _execute_attempt(store, job_id)
        if result is not None:
            return result


def _execute_attempt(store, job_id):
    try:
        job, files, states = store.frozen(job_id)
        transfer = Transfer(store, job, files)
        if files[0].get("target") == "Callisto" and job["mode"] == "download":
            from . import callisto_http
            with callisto_http.batch(files):
                failed = _run_files(transfer, files, states)
        else:
            failed = _run_files(transfer, files, states)
        try:
            link_stereo(store, job, transfer.poll)
        except Stopped:
            raise
        except Exception:
            # 文件下载及校验状态与方案复核独立，用户仍可手动登记并重试。
            traceback.print_exc()
        if store.finish(job_id, "failed" if failed else "completed", next(iter(failed.values()), None),
                        allow_switch=True):
            return None
        return 1 if failed else 0
    except Stopped as exc:
        if store.finish(job_id, exc.status, allow_switch=True):
            return None
        return 0
    except Exception as exc:
        traceback.print_exc()
        store.finish(job_id, "failed", error_message(exc))
        return 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", required=True, type=Path)
    parser.add_argument("--job-id", required=True)
    parser.add_argument("--lock-fd", required=True, type=int)
    args = parser.parse_args()
    with os.fdopen(args.lock_fd, "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        os.nice(5)
        store = TransferStore(args.data_dir)
        store.initialize()  # An older desktop may launch the updated worker before it restarts.
        return execute(store, args.job_id)


if __name__ == "__main__":
    raise SystemExit(main())
