"""独立月球归档下载进程。只读取已保存的计划，不接受命令或任意请求地址。"""

import argparse
import fcntl
import hashlib
import http.client
import os
import stat
import time
import traceback
import urllib.error
from pathlib import Path

from . import archive_alternate as alternate
from . import archive_files as archive
from . import download_manifest as source
from .domain import ValidationError
from .data_inventory import record_use
from .store import now
from .transfers import TransferStore


class Stopped(Exception):
    def __init__(self, request):
        self.status = "paused" if request == "pause" else "cancelled"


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
    if source.transient_error(exc):
        return "连接超时或中断，已保留断点，请稍后重试"
    if isinstance(exc, urllib.error.HTTPError):
        exc.close()
        if exc.code == 429:
            return "来源限制了请求频率（HTTP 429），请稍后重试"
        return f"归档请求失败（HTTP {exc.code}）"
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
        label = archive.validate_header(file["filename"], stream.read(limit))
        sha, md5 = hash_stream(stream, info.st_size, self.poll)
        digest = sha.hexdigest()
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

    def reuse(self, parent, final, file):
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
        checked.update(
            reused=True,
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
        self.save(checked)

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
            archive.free_space(parent, total - offset)
            representation_sha = archive.sha256_header(response.headers.get("Repr-Digest"))
            content_sha = archive.sha256_header(response.headers.get("Content-Digest"))
            if not offset:
                sha = hashlib.sha256()
            if (offset or proof) and state.get("remote_sha256"):
                if representation_sha and representation_sha != state["remote_sha256"]:
                    raise ValidationError("断点之前的来源摘要已变化")
                representation_sha = state["remote_sha256"]
            if os.fstat(stream.fileno()).st_nlink != 1:
                raise ValidationError("断点文件出现其他链接，已停止")
            stream.seek(offset)
            stream.truncate()
            if proof:
                state["alternate"] = proof
            state.update(
                info,
                status="downloading",
                downloaded_bytes=offset,
                prefix_sha256=sha.hexdigest(),
                remote_sha256=representation_sha or (content_sha if not offset else None),
            )
            self.save(state)
            received = hashlib.sha256()
            checkpoint = time.monotonic()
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
                    if time.monotonic() - checkpoint >= 0.8:
                        self.flush(stream, sha, state)
                        archive.free_space(parent, total - stream.tell())
                        checkpoint = time.monotonic()
            finally:
                self.flush(stream, sha, state)
            if stream.tell() != total:
                raise ValidationError("传输提前中断，可重试并恢复已保存的断点")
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
        retried = False
        while True:
            self.poll(True)
            try:
                proof = alternate.inspect(file, state) if switched else None
                return self.fetch(parent, stream, file, state, proof)
            except (OSError, http.client.HTTPException) as exc:
                can_switch = not switched and alternate.unreachable(exc) and alternate.candidate(file)
                if not retried and source.transient_error(exc):
                    retried = True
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
            if final is not None:
                if not local_only and not state.get("publish_id"):
                    return self.reuse(parent, final, file)
                # 包括已完成文件和原子发布刚完成、数据库提交前意外退出的情况。
                if not state.get("sha256") or not state.get("publish_id"):
                    raise FileExistsError(name)
                if archive.identity(final) != state["publish_id"]:
                    raise ValidationError("目标文件已被替换，未覆盖或采用其内容")
                with os.fdopen(os.open(name, archive.READ_FLAGS, dir_fd=parent), "rb") as stream:
                    if self.verify(stream, file, state, state["sha256"]) != state["publish_id"]:
                        raise ValidationError("文件在核验期间已被替换")
                staged = archive.regular_stat(parent, part)
                if not local_only and not state.get("reused") and staged and archive.identity(staged) == state["publish_id"]:
                    os.unlink(part, dir_fd=parent)
                    os.fsync(parent)
            else:
                if local_only:
                    raise ValidationError("下载记录中的文件不存在，未联网补取")
                state["reused"] = False
                self.evidence(file)
                with self.partial(parent, part, state) as stream:
                    # 只有完整读到响应末尾、响应摘要也通过后才保存此标记。
                    # 在回读核对期间暂停时，继续操作只需重新回读，无需下载第二份。
                    if not state.get("ready_sha256"):
                        state["ready_sha256"] = self.fetch_with_retry(parent, stream, file, state)
                    state["status"] = "checking"
                    self.save(state)
                    self.poll(True)
                    try:
                        state["publish_id"] = self.verify(stream, file, state, state["ready_sha256"])
                    except ValidationError:
                        state["ready_sha256"] = None
                        raise
                    self.poll(True)
                    state["status"] = "publishing"
                    self.save(state)
                    staged = archive.regular_stat(parent, part)
                    if not staged or staged.st_nlink != 1 or archive.identity(staged) != state["publish_id"]:
                        raise ValidationError("发布前断点文件身份不一致")
                    archive.publish(parent, part, name)
            published = archive.regular_stat(parent, name)
            if not published or archive.identity(published) != state["publish_id"]:
                raise ValidationError("发布后目标文件身份不一致")
            state.pop("ready_sha256", None)
            state.update(status="completed", file_attrs=archive.attrs(published))
            self.save(state)


def link_stereo(store, job):
    """下载进程独立收尾，不依赖窗口轮询，也不改变用户当前的本地勾选。"""
    from .transfers import stereo_plan, TransferManager
    with store.connection() as db:
        if not stereo_plan(db, job):
            return
        states = store.entries(db, job["id"])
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
        if any(f["status"]=="completed" and f["role"] in ("raw","calibrated") for f in states):
            TransferManager(planner)._import_job(dict(job, files=states), Catalog(tasks, searches))
        saved(service, tid, sid, refresh=True, manifest_id=mid)
    finally:
        planner.close()


def execute(store, job_id):
    try:
        job, files, states = store.frozen(job_id)
        transfer = Transfer(store, job, files)
        failed = []
        for file, state in zip(files, states):
            transfer.poll(True)
            try:
                transfer.process(file, state)
                record_use(store.root, Path(job["target_directory"]) / file["relative_path"], job["task_id"])
            except Stopped as exc:
                state.update(status=exc.status)
                store.checkpoint(job_id, state)
                raise
            except Exception as exc:
                message = error_message(exc)
                transfer.labels.pop(file["id"], None)
                state.update(status="failed", verification="failed", error=message)
                store.checkpoint(job_id, state)
                failed.append(message)
                print(now(), file["filename"], message, flush=True)
                if isinstance(exc, urllib.error.HTTPError) and exc.code in (429, 503):
                    break
        try:
            link_stereo(store, job)
        except Exception:
            # 文件下载及校验状态与方案复核独立，用户仍可手动登记并重试。
            traceback.print_exc()
        store.finish(job_id, "failed" if failed else "completed", failed[0] if failed else None)
        return 1 if failed else 0
    except Stopped as exc:
        store.finish(job_id, exc.status)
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
        return execute(TransferStore(args.data_dir), args.job_id)


if __name__ == "__main__":
    raise SystemExit(main())
