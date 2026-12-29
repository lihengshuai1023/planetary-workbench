"""并发读取已固定版本的 USGS 木卫四镶嵌图，只持久化可续传的连续前缀。"""

from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextvars import copy_context
import hashlib
import http.client
import os
import threading
import time
import urllib.error

from . import archive_files as archive, callisto_catalog as catalog, download_manifest as source
from .domain import ValidationError


CONNECTIONS = 6
FIRST = 64 * 1024
PIECE = 2 * 1024**2


class NoRanges(Exception):
    """来源忽略 Range 或未提供可续传的版本标识，改用普通下载。"""


def _read(url, version, bounds, progress, index, stop):
    start, end = bounds
    headers = {"Accept-Encoding": "identity", "Range": f"bytes={start}-{end-1}"}
    if version:
        headers["If-Match"] = version
    if stop.is_set():
        return
    try:
        response = source.request(url, asset_url=url, headers=headers, timeout=8)
    except urllib.error.HTTPError as exc:
        exc.close()
        if exc.code == 416 or (exc.code == 404 and not version and url == catalog.USGS_OBJECT):
            raise NoRanges from exc
        raise
    with response:
        resolved = response.geturl()
        if resolved != url and not source.archive_redirect(url, resolved):
            raise ValidationError("USGS 分段下载来源不符")
        h = response.headers
        etag = h.get("ETag")
        if version and (version != etag or resolved != url):
            raise ValidationError("USGS 分段下载期间来源或文件版本已变化，未拼接")
        if response.status == 200 or not archive.strong_etag(etag):
            raise NoRanges
        if (response.status != 206 or h.get("Content-Range") != f"bytes {start}-{end-1}/{catalog.USGS_SIZE}"
                or h.get("Content-Length") != str(end-start) or h.get("Transfer-Encoding")
                or h.get("Content-Encoding", "identity").strip().lower() != "identity"
                or "html" in h.get("Content-Type", "").lower()
                or archive.sha256_header(h.get("Repr-Digest")) not in (None, catalog.USGS_SHA256)):
            raise ValidationError("USGS 分段响应的范围、大小或版本不符")
        data = bytearray()
        read = getattr(response, "read1", response.read)
        while not stop.is_set():
            block = read(min(archive.CHUNK, end-start+1-len(data)))
            if not block:
                if len(data) != end-start:
                    raise http.client.IncompleteRead(b"", end-start-len(data))
                expected = archive.sha256_header(h.get("Content-Digest"))
                if expected and hashlib.sha256(data).hexdigest() != expected:
                    raise ValidationError("USGS 分段响应正文 SHA-256 不符")
                return data, resolved, etag, h.get("Last-Modified")
            data.extend(block)
            if len(data) > end-start:
                raise ValidationError("USGS 分段响应超过请求范围")
            progress[index] = len(data)


def accelerated(worker, parent, stream, file, state):
    """使用普通下载的 .part、版本及 SHA-256 断点，分段不可用时可原地切回。"""
    total = catalog.USGS_SIZE
    offset = state["downloaded_bytes"]
    if (file.get("target") != "Callisto" or file.get("scene_id") != "usgs" or
            file["url"] != catalog.USGS or file.get("bytes") != total or total-offset <= PIECE):
        return None
    # 直接使用目录中固定的 USGS 官方分发对象，省去每批首次请求的跳转。
    # 若对象已迁移或不支持分段，普通下载仍从清单中的 USGS 原始地址开始。
    url, etag = catalog.USGS_OBJECT, None
    if offset:
        url, etag = state.get("resolved_url"), state.get("etag")
        if url not in (catalog.USGS, catalog.USGS_OBJECT) or not archive.strong_etag(etag):
            return None
        if state.get("total_bytes") != total or state.get("remote_sha256") not in (None, catalog.USGS_SHA256):
            raise ValidationError("USGS 已有断点与目录版本不符")
    before = archive.attrs(os.fstat(stream.fileno()))
    sha = hashlib.sha256()
    stream.seek(0)
    while stream.tell() < offset:
        worker.poll()
        block = stream.read(min(archive.CHUNK, offset-stream.tell()))
        if not block:
            raise ValidationError("USGS 断点长度不足")
        sha.update(block)
    if sha.hexdigest() != state["prefix_sha256"]:
        raise ValidationError("断点摘要不符，不会拼接或覆盖已有文件")

    # 首段用来确认受信任的最终地址、206 支持和强 ETag。后续请求不重复跳转。
    bounds = [(offset, offset+FIRST)]
    bounds.extend((i, min(i+PIECE, total)) for i in range(offset+FIRST, total, PIECE))
    progress = [0] * len(bounds)
    pending, ready, retried = {}, {}, set()
    next_read = next_write = 0
    started = stamp = time.monotonic()
    stop = threading.Event()

    def submit(index):
        task = pool.submit(copy_context().run, _read, url, etag, bounds[index], progress, index, stop)
        pending[task] = index

    with ThreadPoolExecutor(max_workers=CONNECTIONS, thread_name_prefix="usgs") as pool:
        try:
            while next_write < len(bounds):
                worker.poll()
                # 即使某一段较慢，最多保留两轮分段。只有调度线程能写断点。
                limit = min(len(bounds), next_write + 2*CONNECTIONS) if next_write else 1
                while len(pending) < CONNECTIONS and next_read < limit:
                    submit(next_read)
                    next_read += 1
                for future in wait(pending, timeout=.2, return_when=FIRST_COMPLETED).done:
                    index = pending.pop(future)
                    try:
                        data, resolved, version, modified = future.result()
                    except (OSError, http.client.HTTPException) as exc:
                        if not source.transient_error(exc):
                            raise
                        state["connection_retries"] = state.get("connection_retries", 0)+1
                        if index in retried:
                            return None
                        retried.add(index)
                        progress[index] = 0
                        submit(index)
                        continue
                    if index == 0:
                        staged = os.fstat(stream.fileno())
                        if staged.st_nlink != 1 or archive.attrs(staged) != before:
                            raise ValidationError("等待响应期间断点文件已变化，未拼接")
                        archive.free_space(parent, total-offset)
                        stream.truncate()
                        url, etag = resolved, version
                        state.update(status="downloading", etag=etag, resolved_url=url,
                                     last_modified=modified, resumed_bytes=offset, total_bytes=total,
                                     download_method=f"内置分段 · 最多 {CONNECTIONS} 连接")
                    ready[index] = data
                while next_write in ready:
                    block = ready.pop(next_write)
                    stream.write(block)
                    sha.update(block)
                    next_write += 1
                # S3 通常不单独声明每段的摘要。若整图校验不符，无法定位坏段，
                # 不得为这份内容保留一个看似完整、可以继续拼接的断点。
                if next_write == len(bounds) and sha.hexdigest() != catalog.USGS_SHA256:
                    stream.seek(0)
                    stream.truncate()
                    sha = hashlib.sha256()
                    state.update(etag=None, resolved_url=None, resumed_bytes=0)
                    raise ValidationError("USGS 全球影像 SHA-256 不符，已清空损坏的断点，请重试")
                now = time.monotonic()
                if next_write and (now-stamp >= .8 or state["downloaded_bytes"] == offset):
                    state.update(range_connections=len(pending), stream_speed=sum(progress)/(now-started),
                                 stream_sampled_at=time.time())
                    worker.flush(stream, sha, state)
                    archive.free_space(parent, total-stream.tell())
                    stamp = now
        except NoRanges:
            return None
        finally:
            stop.set()
            for future in pending:
                future.cancel()
            if next_write:
                state.pop("range_connections", None)
                state.update(stream_speed=None, stream_sampled_at=None)
                worker.flush(stream, sha, state)
    return sha.hexdigest()
