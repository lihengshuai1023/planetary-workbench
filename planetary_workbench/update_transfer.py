"""Fetch only signed application files. No task or machine data is sent to GitHub."""
import http.client
import json
import os
from pathlib import Path
import shutil
import tempfile
import time
from urllib.parse import urlsplit
import urllib.request

from .domain import ValidationError
from .update_bundle import (INDEX, KEY, MAX_INDEX, PACK, check_tree, matches, sha, unpack,
                            validate, verified, version)
from .update_launcher import LINKS, resolve, slot

REPO = "lihengshuai1023/planetary-workbench"
SITE = "https://github.com/" + REPO + "/releases"
LATEST = "https://api.github.com/repos/" + REPO + "/releases/latest"
HOSTS = {"github.com", "api.github.com", "release-assets.githubusercontent.com",
         "objects.githubusercontent.com", "github-releases.githubusercontent.com"}


class Redirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urlsplit(newurl)
        if parsed.scheme != "https" or parsed.netloc not in HOSTS:
            raise ValidationError("更新地址不属于 GitHub，已停止")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def request(url, interval=None):
    headers = {"User-Agent": "Planetary-Workbench-Updater", "Accept-Encoding": "identity"}
    if interval:
        headers["Range"] = "bytes=%s-%s" % interval
    req = urllib.request.Request(url, headers=headers)
    return urllib.request.build_opener(Redirect()).open(req, timeout=20)


def fetch(url, limit):
    with request(url) as response:
        data = response.read(limit + 1)
        if response.status != 200 or len(data) > limit:
            raise ValidationError("更新服务返回了无效内容")
        return data


def latest():
    info = json.loads(fetch(LATEST, 512 * 1024))
    tag = info["tag_name"]
    if info.get("draft") or info.get("prerelease") or not tag.startswith("v"):
        raise ValidationError("没有可用的正式版本")
    release = tag[1:]
    version(release)
    assets = {a["name"] for a in info["assets"] if a.get("state") == "uploaded"}
    return release, str(info.get("body") or "")[:2400], {INDEX, PACK} <= assets


def url(release, name):
    version(release)
    return f"{SITE}/download/v{release}/{name}"


def changes(folder, doc):
    return [item for item in doc["files"] if not matches(folder/item["path"], item)]


def intervals(items):
    """Coalesce adjacent changed files. Offsets are in the signed manifest."""
    start = end = None
    for item in items:
        if item["offset"] != end:
            if start is not None:
                yield start, end
            start = item["offset"]
        end = item["offset"] + item["length"]
    if start is not None:
        yield start, end


def read_span(source, start, end, total, path, progress):
    # Partial data belongs to this exact signed manifest, not just the version string.
    if path.is_symlink():
        raise ValidationError("更新缓存路径异常")
    pos = path.stat().st_size if path.exists() else 0
    if pos > end - start:
        path.unlink()
        pos = 0
    progress(pos)
    if pos == end - start:
        return path.read_bytes(), False
    with request(source, (start + pos, end - 1)) as response:
        full = response.status == 200
        if full:
            # A mirror without Range support can only return the small application stream.
            data = response.read(total + 1)
            if len(data) != total:
                raise ValidationError("更新数据长度不符，请重试")
            return data, True
        if (response.status != 206 or response.headers.get("Content-Range")
                != f"bytes {start+pos}-{end-1}/{total}"):
            raise ValidationError("更新服务器返回的续传位置不符，请重试")
        with path.open("ab") as fp:
            while pos < end - start:
                chunk = response.read(min(65536, end-start-pos))
                if not chunk:
                    raise OSError("short download")
                fp.write(chunk)
                pos += len(chunk)
                progress(pos)
    return path.read_bytes(), False


def stage(install, folder, home, raw, release, progress):
    doc = verified(raw, install/"components"/KEY, release)
    name = release + "-" + sha(raw)
    final = slot(home, name)
    if final.is_symlink():
        raise ValidationError("目标更新目录异常")
    if final.exists():
        try:
            resolve(install, home, name)
            return name
        except (ValueError, OSError):
            # Preserve an unrecognised or damaged directory, including any user files.
            if not final.is_dir() or not (final/INDEX).is_file() or (final/INDEX).read_bytes() != raw:
                raise ValidationError("目标更新目录已有其他内容")
            final.rename(home/f"damaged-{time.time_ns()}")
    total = validate(doc, release)
    missing = changes(folder, doc)
    needed = sum(i["length"] for i in missing)
    if shutil.disk_usage(home).free < sum(i["size"] for i in doc["files"]) + total + (16 << 20):
        raise ValidationError("更新空间不足，请释放磁盘空间后重试")
    cache = home/"partial"
    if cache.is_symlink():
        raise ValidationError("更新缓存路径异常")
    cache.mkdir(exist_ok=True)
    spans = list(intervals(missing))
    files = {i["path"] for i in missing}
    done = 0
    with tempfile.TemporaryDirectory(prefix="prepare-", dir=home) as tmp:
        tmp = Path(tmp)
        target = tmp/"app"
        target.mkdir()
        for item in doc["files"]:
            dest = target/item["path"]
            dest.parent.mkdir(parents=True, exist_ok=True)
            if item["path"] not in files:
                shutil.copyfile(folder/item["path"], dest)
        for start, end in spans:
            path = cache/f"{sha(raw)}-{start}-{end}.part"
            for attempt in range(3):
                try:
                    bits, full = read_span(url(release, PACK), start, end, total, path,
                                           lambda count: progress(done+count, needed))
                    break
                except (OSError, http.client.HTTPException):
                    if attempt == 2:
                        raise
                    time.sleep(attempt+1)
            if full:
                start, end = 0, total
                progress(total, total)
            for item in missing:
                off = item["offset"]
                if start <= off < end:
                    try:
                        data = unpack(item, bits[off-start:off-start+item["length"]])
                    except ValidationError:
                        path.unlink(missing_ok=True)
                        raise
                    (target/item["path"]).write_bytes(data)
            if full:
                break
            done += end-start
        check_tree(target, doc)
        for link in LINKS:
            (target/link).symlink_to(install/link, target_is_directory=True)
        (target/INDEX).write_bytes(raw)
        os.replace(target, final)
        for start, end in spans:
            (cache/f"{sha(raw)}-{start}-{end}.part").unlink(missing_ok=True)
    return name
