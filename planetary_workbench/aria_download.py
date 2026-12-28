"""Optional aria2 transport for ShadowCam products with XML checksums."""
import hashlib
import os
import re
import selectors
import shutil
import signal
import subprocess
from urllib.parse import urlsplit

from . import archive_files as archive
from .domain import ValidationError
from . import download_network, download_tuning


class ConnectionInterrupted(ValidationError):
    """Restart the transport (including the bound relay), keeping its piece map."""


def run_client(worker, exe, directory, url, count, state):
    tuning = getattr(worker, "tuning", None)
    with download_network.aria_options(url, rates=tuning.addresses if tuning else None) as (route, env):
        _run_client(worker, exe, directory, url, count, state, route, env)


def _run_client(worker, exe, directory, url, count, state, route, env):
    monitor = download_tuning.SlowTransfer() if state.get("engine") == download_tuning.ENGINE else None
    args = [exe, "--no-conf", *route, "--check-certificate=true", "--auto-file-renaming=false",
            "--allow-overwrite=false", "--file-allocation=none", "--auto-save-interval=1",
            "--enable-color=false", "--human-readable=false", "--summary-interval=1",
            "--max-tries=4", "--retry-wait=3", "--connect-timeout=12", "--timeout=20",
            f"--stop-with-process={os.getpid()}", "-x", count, "-s", count, "-k", "1M" if monitor or count == "6" else "2M",
            "-o", "image", "--", url]
    with subprocess.Popen(args, env=env, cwd=f"/proc/self/fd/{directory}", pass_fds=(directory,),
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT) as process, selectors.DefaultSelector() as sel:
        sel.register(process.stdout, selectors.EVENT_READ)
        try:
            while process.poll() is None:
                worker.poll()
                if sel.select(.25):
                    data = os.read(process.stdout.fileno(), 8192)
                    for done, total, connections, rate in re.findall(
                        rb"\s(\d+)B?/(\d+)B?\(\d+%\) CN:(\d+) DL:(\d+)B", data
                    ):
                        if int(total) != state["total_bytes"]:
                            raise ValidationError("远端大小与 XML 不一致，请重新核对产品")
                        state.update(downloaded_bytes=int(done), aria_speed=int(rate),
                                     aria_connections=int(connections))
                        worker.save(state)
                        if (monitor and monitor.stalled(int(done)) and int(total) - int(done) > 1024**2
                                and state.get("slow_reconnects", 0) < 2
                                and archive.regular_stat(directory, "image.aria2")):
                            state["slow_reconnects"] = state.get("slow_reconnects", 0) + 1
                            raise ConnectionInterrupted("持续低速，已保留分片，请检查线路后重试")
        finally:
            state.pop("aria_speed", None)
            state.pop("aria_connections", None)
            if process.poll() is None:
                process.send_signal(signal.SIGINT)
                try:
                    process.wait(timeout=6)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
        if process.returncode:
            code = process.returncode
            # Code 1 is generic. Only reconnect when there is a piece map to resume.
            if code in (2, 6, 19) or (code == 1 and archive.regular_stat(directory, "image.aria2")):
                raise ConnectionInterrupted(f"aria2 传输中断（代码 {code}），请检查网络后点击「重试失败文件」")
            if code == 9:
                raise ValidationError("下载盘空间不足，请释放空间后重试")
            raise ValidationError(f"aria2 下载未完成（代码 {code}），请检查网络和目标目录后重试")


def shadowcam_cub(file):
    url = file["url"]
    return (file["role"] in ("raw", "calibrated") and url.startswith("https://")
            and urlsplit(url).netloc == "pds.shadowcam.im-ldi.com"
            and file["filename"].lower().endswith(".cub"))


def accelerated(worker, parent, stream, file, state, part):
    engine = state.get("engine")
    if engine not in ("aria2-2", "aria2-4", "aria2-6", download_tuning.ENGINE) or not shadowcam_cub(file):
        return None
    url = file["url"]
    proof = worker.evidence(file)
    if not proof.get("md5") or not proof.get("bytes"):
        return None
    exe = shutil.which("aria2c")
    if not exe:
        if state.get("aria_dir"):
            raise ValidationError("此批次已有 aria2 断点，请恢复安装 aria2 后重试")
        return None
    total = proof["bytes"]
    if file.get("bytes") not in (None, total):
        raise ValidationError("清单大小与配套 XML 不一致")
    # Separate sparse pieces from the built-in contiguous SHA-256 checkpoint.
    name = part + ".pieces"
    if not state.get("aria_dir"):
        disk = os.fstatvfs(parent)
        if disk.f_bavail * disk.f_frsize < total * 2 + archive.RESERVE:
            return None  # The built-in path needs only one copy.
    try:
        os.mkdir(name, 0o700, dir_fd=parent)
        created = True
    except FileExistsError:
        created = False
    directory = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        info = os.fstat(directory)
        if (info.st_uid != os.geteuid() or info.st_mode & 0o077 or
                not created and archive.identity(info) != state.get("aria_dir")):
            raise ValidationError("aria2 断点目录身份不符，未改写")
        smart = engine == download_tuning.ENGINE
        count = str(state.get("smart_connections", 6)) if smart else engine[-1]
        method = "智能 aria2" if smart else "aria2"
        state.update(aria_dir=archive.identity(info), total_bytes=total, status="downloading",
                     download_method=f"{method} · {count} 连接")
        worker.save(state)
        for item in os.listdir(directory):
            if item not in ("image", "image.aria2"):
                raise ValidationError("aria2 断点目录存在未知文件")
            st = archive.regular_stat(directory, item)
            if st.st_nlink != 1 or st.st_uid != os.geteuid():
                raise ValidationError("aria2 断点文件身份异常")
        cached = archive.regular_stat(directory, "image")
        control = archive.regular_stat(directory, "image.aria2")
        staged = os.fstat(stream.fileno())
        allocated = min(total, staged.st_blocks * 512)
        if cached:
            allocated += min(total, cached.st_blocks * 512)
        archive.free_space(parent, total * 2 - allocated)
        if not cached or control or cached.st_size != total:
            if cached and not control:
                os.unlink("image", dir_fd=directory)
            run_client(worker, exe, directory, url, count, state)
        with os.fdopen(os.open("image", archive.READ_FLAGS, dir_fd=directory), "rb") as src:
            sha = hashlib.sha256()
            md5 = hashlib.md5(usedforsecurity=False)
            stream.seek(0)
            stream.truncate()
            while block := src.read(archive.CHUNK):
                worker.poll()
                if stream.tell() + len(block) > total:
                    raise ValidationError("aria2 文件超过 XML 声明大小")
                stream.write(block)
                sha.update(block)
                md5.update(block)
        if stream.tell() != total or md5.hexdigest() != proof["md5"]:
            os.unlink("image", dir_fd=directory)
            stream.truncate(0)
            state["downloaded_bytes"] = 0
            raise ValidationError("aria2 文件大小或 MD5 与 XML 不符，未发布，请重试")
        worker.flush(stream, sha, state)
        os.unlink("image", dir_fd=directory)
        os.rmdir(name, dir_fd=parent)
        state.pop("aria_dir", None)
        return sha.hexdigest()
    finally:
        os.close(directory)
