"""USGS ISIS 官方 KPLO 目录。只列出两类目标文件，核文件经确认后单独获取。"""

import hashlib
import os
import re
import tempfile
import urllib.parse
import xml.etree.ElementTree as ET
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
        with lro._open(ORIGIN + "?" + urllib.parse.urlencode(params)) as response:
            raw = response.read(lro.LIMIT + 1)
        if len(raw) > lro.LIMIT or b"<!" in raw:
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
            except ValueError:
                continue
            if ORIGIN + key == source and 1024 <= size <= lro.MAX_FILE:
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
            return _digest(stream, size, record["etag"], poll)
    except (ValueError, KeyError, TypeError, OSError):
        return False


def obtain(data_dir, item, poll):
    source = url(item["name"])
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
                if _digest(stream, size, etag, poll):
                    atomic_json(target.with_suffix(target.suffix + ".etag.json"), {"size": size, "etag": etag})
                    return target
        raise ValidationError("已有 KPLO 核缓存不符合官方校验，请核对后移走 " + str(target))
    poll()
    reserve_auxiliary(data_dir, size)
    with tempfile.NamedTemporaryFile(dir=folder, suffix=".part") as stream:
        with lro._open(source, {"If-Match": f'"{etag}"'}) as response:
            if (response.status != 200 or response.headers.get("ETag", "").strip('"') != etag
                    or not _digest(response, size, etag, poll, stream)):
                raise ValidationError("USGS 核文件校验不通过，请重新检查")
        stream.flush()
        stream.seek(0)
        magic = b"DAF/CK" if item["name"].endswith(".bc") else b"DAF/SPK"
        if not stream.read(8).startswith(magic):
            raise ValidationError("KPLO 核文件头无效")
        os.fsync(stream.fileno())
        os.link(stream.name, target)
    atomic_json(target.with_suffix(target.suffix + ".etag.json"), {"size": size, "etag": etag})
    return target
