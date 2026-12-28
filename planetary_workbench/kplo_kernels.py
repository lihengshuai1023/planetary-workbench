"""USGS ISIS 官方 KPLO 目录。只列出两类目标文件，核文件经确认后单独获取。"""

import hashlib
import os
import re
import http.client
import urllib.error
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

from . import lro_kernels as lro
from .auditstate import atomic_json
from .data_inventory import reserve_auxiliary
from .domain import ValidationError
from .environment import small_json

ORIGIN = "https://asc-isisdata.s3.us-west-2.amazonaws.com/"
PREFIX = "usgs_data/kplo/kernels/"
KINDS = {"kplo_sc": ("ck", "bc"), "kplo_d": ("spk", "bsp")}
ETAG = re.compile(r"[0-9a-f]{32}(?:-[1-9][0-9]{0,3})?")
NS = "{http://s3.amazonaws.com/doc/2006-03-01/}"


def url(name):
    for kind, (folder, ext) in KINDS.items():
        if re.fullmatch(rf"{kind}_\d{{8}}_\d{{8}}_v\d{{2}}\.{ext}", name):
            return f"{ORIGIN}{PREFIX}{folder}/{name}"
    raise ValidationError("KPLO 核文件名无效")


def index(kind):
    prefix = PREFIX + KINDS[kind][0] + "/" + kind + "_"
    params = {"list-type": "2", "prefix": prefix}
    results = {}
    for _ in range(20):
        raw = lro._listing(ORIGIN + "?" + urllib.parse.urlencode(params), "USGS 核目录")
        if b"<!" in raw:
            raise ValidationError("USGS 核目录响应异常")
        try:
            root = ET.fromstring(raw)
        except ET.ParseError as exc:
            raise ValidationError("USGS 核目录解析失败") from exc
        if root.findtext(NS + "Prefix") != prefix:
            raise ValidationError("USGS 核目录与指定来源不匹配")
        for row in root.findall(NS + "Contents"):
            key = row.findtext(NS + "Key", "")
            name = key.rsplit("/", 1)[-1]
            etag = row.findtext(NS + "ETag", "").strip('"')
            if not key.startswith(prefix) or not ETAG.fullmatch(etag):
                continue
            try:
                size = int(row.findtext(NS + "Size", ""))
                source = url(name)
                first, last = (datetime.strptime(v, "%Y%m%d") for v in name.split("_")[-3:-1])
            except ValueError:
                continue
            if ORIGIN + key == source and first <= last and 1024 <= size <= lro.MAX_FILE:
                results[name] = {"name": name, "url": source, "size": size, "etag": etag}
        if root.findtext(NS + "IsTruncated") == "false":
            return list(results.values())
        token = root.findtext(NS + "NextContinuationToken", "")
        if not token or len(token) > 4096:
            raise ValidationError("USGS 核目录缺少分页信息")
        params["continuation-token"] = token
    raise ValidationError("USGS 核目录超过查询上限")


def _digest(stream, size, etag, poll, output=None):
    # 单段 ETag 为 MD5，多段 ETag 是各段二进制 MD5 再合成的摘要。
    # 当前 USGS 卷采用 8 MiB 分段，若来源改变则拒绝发布未能校验的结果。
    multipart = "-" in etag
    block = 8 * 1024**2 if multipart else size
    digest = hashlib.md5(usedforsecurity=False)
    count = 0
    while size:
        part = hashlib.md5(usedforsecurity=False)
        remaining = min(size, block)
        while remaining:
            poll()
            data = stream.read(min(remaining, 256 * 1024))
            if not data:
                return False
            if output is not None:
                output.write(data)
            part.update(data)
            remaining -= len(data)
            size -= len(data)
        digest.update(part.digest())
        count += 1
    computed = f"{digest.hexdigest()}-{count}" if multipart else part.hexdigest()
    return computed == etag and not stream.read(1)


def _verified(stream, name, size, etag, poll):
    magic = b"DAF/CK" if name.endswith(".bc") else b"DAF/SPK"
    stream.seek(0)
    recognized = stream.read(8).startswith(magic)
    stream.seek(0)
    return recognized and _digest(stream, size, etag, poll)


def matches(path, poll=lambda: None):
    meta = path.with_suffix(path.suffix + ".etag.json")
    if path.is_symlink() or meta.is_symlink() or not meta.is_file():
        return False
    try:
        record = small_json(meta, 1024)
        size = path.stat().st_size
        if not 1024 <= size <= lro.MAX_FILE or size != record.get("size") or not ETAG.fullmatch(record["etag"]):
            return False
        with path.open("rb") as stream:
            return _verified(stream, path.name, size, record["etag"], poll)
    except (ValueError, KeyError, TypeError, OSError):
        return False


def partial(folder, item):
    # ETag 连同名称标识一个具体的归档版本，不能续接到另外一份同名核。
    url(item["name"])
    if not ETAG.fullmatch(item["etag"]):
        raise ValidationError("KPLO 核文件 ETag 无效")
    return folder / (item["etag"]+"-"+item["name"]+".part")


def _resume(stream, item, poll, progress):
    etag, size = item["etag"], item["size"]
    for attempt in range(3):
        poll()
        start = stream.tell()
        if start == size:
            return
        headers = {"If-Match": f'"{etag}"'}
        if start:
            headers["Range"] = f"bytes={start}-{size-1}"
        try:
            with lro._open(url(item["name"]), headers) as response:
                expected = f"bytes {start}-{size-1}/{size}"
                if (response.headers.get("ETag","").strip('"') != etag or
                        (start and (response.status != 206 or response.headers.get("Content-Range") != expected))
                        or (not start and response.status != 200)):
                    raise ValidationError("USGS 核文件版本或续传范围变化，未拼接，请重新检查")
                while stream.tell()<size:
                    poll()
                    progress(item["name"],stream.tell(),size)
                    remaining = size - stream.tell()
                    piece = response.read(min(256 * 1024, remaining))
                    if not piece:
                        raise http.client.IncompleteRead(b"", remaining)
                    # Never leave a complete-looking part after rejecting an oversized response.
                    extra = len(piece) == remaining and response.read(1)
                    try:
                        if extra:
                            stream.seek(start)
                            stream.truncate()
                            raise ValidationError("USGS 核文件超过归档长度，已撤销本次接收的内容")
                        stream.write(piece)
                    except OSError as exc:
                        raise ValidationError("无法写入 KPLO 暂存文件，请检查磁盘空间和权限。"+str(exc)[:200]) from exc
                return
        except urllib.error.HTTPError as exc:
            if exc.code in (412, 416):
                raise ValidationError(f"USGS 核文件版本或续传范围变化（HTTP {exc.code}），未拼接，请重新检查") from exc
            if exc.code not in (408,429) and exc.code<500 or attempt==2:
                raise ValidationError(f"USGS 归档响应 HTTP {exc.code}，重新检查后可续传") from exc
        except (http.client.HTTPException,OSError) as exc:
            if attempt==2:
                raise ValidationError(f"USGS 下载中断，已保留 {stream.tell()} 字节，可重试续传") from exc


def obtain(data_dir, item, poll, progress=lambda *_:None):
    url(item["name"])
    size, etag = item["size"], item["etag"]
    if type(size) is not int or not 1024 <= size <= lro.MAX_FILE or not ETAG.fullmatch(etag):
        raise ValidationError("KPLO 核文件体积或 ETag 无效")
    folder = Path(data_dir) / "kplo-spice"
    if folder.is_symlink() or folder.resolve() != folder:
        raise ValidationError("KPLO 核缓存目录不能为符号链接")
    folder.mkdir(mode=0o700, exist_ok=True)
    target = folder / item["name"]
    if target.exists() or target.is_symlink():
        if not target.is_symlink() and target.is_file() and target.stat().st_size == size:
            with target.open("rb") as stream:
                if _verified(stream, item["name"], size, etag, poll):
                    atomic_json(target.with_suffix(target.suffix + ".etag.json"), {"size": size, "etag": etag})
                    return target
        raise ValidationError("已有 KPLO 核缓存不符合官方校验，请核对后移走 " + str(target))
    poll()
    part = partial(folder, item)
    if part.is_symlink() or (part.exists() and (not part.is_file() or part.stat().st_nlink!=1)):
        raise ValidationError("KPLO 核文件暂存路径无效")
    with part.open("a+b") as stream:
        if stream.tell()>size:
            raise ValidationError("KPLO 暂存文件超出预计长度，请核对后移走 " + str(part))
        reserve_auxiliary(data_dir, size-stream.tell())
        _resume(stream,item,poll,progress)
        stream.flush()
        os.fsync(stream.fileno())
        if not _verified(stream, item["name"], size, etag, poll):
            part.unlink()
            raise ValidationError("USGS 核文件校验不通过，已丢弃未通过的暂存副本，请重新检查")
        poll()
        os.link(part, target)
    part.unlink()
    atomic_json(target.with_suffix(target.suffix + ".etag.json"), {"size": size, "etag": etag})
    return target
