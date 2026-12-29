"""Shared software payload. The signature covers every path, byte range and content hash."""
import base64
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile
import zlib

from .domain import ValidationError

FORMAT = "pwb-linux-x86_64-v1"
INDEX = "planetary-workbench-update.json"
PACK = "planetary-workbench-update.bin"
KEY = "update-ed25519.pub"
MAX_INDEX = 2 << 20
MAX_PACK = 64 << 20
MAX_FILE = 16 << 20
MAX_TOTAL = 128 << 20
OPENSSL = "/usr/bin/openssl"


def version(value):
    if not isinstance(value, str) or not re.fullmatch(r"(?:0|[1-9]\d{0,5})(?:\.(?:0|[1-9]\d{0,5})){2}", value, re.ASCII):
        raise ValidationError("只接受正式版本号")
    return tuple(map(int, value.split(".")))


def sha(data):
    return hashlib.sha256(data).hexdigest()


def entries(folder):
    package = folder / "planetary_workbench"
    return {p.relative_to(folder).as_posix(): p for p in package.rglob("*")
            if p.is_file() and "__pycache__" not in p.parts and p.suffix not in (".pyc", ".pyo")}


def validate(doc, release):
    version(release)
    if (not isinstance(doc, dict) or doc.get("version") != release or doc.get("format") != FORMAT
            or not isinstance(doc.get("files"), list) or not 1 <= len(doc["files"]) <= 4096):
        raise ValidationError("更新格式或版本不兼容，请使用新版安装包")
    seen, total, offset = set(), 0, 0
    for item in doc["files"]:
        if not isinstance(item, dict):
            raise ValidationError("更新记录无效")
        name = item.get("path")
        if (not isinstance(name, str) or len(name) > 256 or name in seen or
                not re.fullmatch(r"planetary_workbench/(?:[A-Za-z_0-9-][A-Za-z_0-9.-]*/)*[A-Za-z_0-9-][A-Za-z_0-9.-]*", name)
                or "__pycache__" in name or name.endswith((".pyc", ".pyo"))):
            raise ValidationError("更新文件路径无效")
        seen.add(name)
        if (any(type(item.get(k)) is not int for k in ("offset", "size", "length")) or
                item["offset"] != offset or not 0 <= item["size"] <= MAX_FILE or
                not 0 < item["length"] <= MAX_PACK or not isinstance(item.get("sha256"), str)
                or not re.fullmatch("[a-f0-9]{64}", item["sha256"])):
            raise ValidationError("更新文件大小或摘要无效")
        total += item["size"]
        offset += item["length"]
    if total > MAX_TOTAL or offset > MAX_PACK or not {
        "planetary_workbench/__init__.py", "planetary_workbench/__main__.py",
        "planetary_workbench/web/index.html", "planetary_workbench/web/app.js",
        "planetary_workbench/updates.py"
    } <= seen:
        raise ValidationError("更新文件不完整或超出主程序容量限制")
    return offset


def openssl(*args):
    try:
        return subprocess.run([OPENSSL, *args], check=True, capture_output=True,
                              stdin=subprocess.DEVNULL, timeout=12,
                              env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"}).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValidationError("签名操作失败，请检查 OpenSSL 3、签名和密钥") from exc


def verified(raw, public, release):
    if len(raw) > MAX_INDEX:
        raise ValidationError("更新清单过大")
    try:
        envelope = json.loads(raw)
        data = base64.b64decode(envelope["payload"], validate=True)
        signature = base64.b64decode(envelope["signature"], validate=True)
        if len(signature) != 64:
            raise ValueError
        with tempfile.TemporaryDirectory(prefix="pwb-check-") as d:
            body, sig = Path(d)/"manifest", Path(d)/"sig"
            body.write_bytes(data)
            sig.write_bytes(signature)
            openssl("pkeyutl", "-verify", "-rawin", "-pubin", "-inkey", public,
                    "-in", body, "-sigfile", sig)
        doc = json.loads(data)
    except (TypeError, ValueError, KeyError, RecursionError, ValidationError) as exc:
        raise ValidationError("无法验证发布签名，未安装更新。请核对网络、安装来源及 OpenSSL 3") from exc
    validate(doc, release)
    return doc


def unpack(item, packed):
    try:
        obj = zlib.decompressobj()
        data = obj.decompress(packed, item["size"] + 1)
        if (obj.eof and not obj.unused_data and len(data) == item["size"]
                and sha(data) == item["sha256"]):
            return data
    except zlib.error:
        pass
    raise ValidationError("更新内容校验失败，请重新下载")


def matches(path, item):
    return (not path.is_symlink() and path.is_file() and path.stat().st_size == item["size"]
            and sha(path.read_bytes()) == item["sha256"])


def check_tree(folder, doc):
    found = entries(folder)
    if (len(found) != len(doc["files"]) or any(item["path"] not in found or
            not matches(found[item["path"]], item) for item in doc["files"])):
        raise ValidationError("新版程序文件不完整，保留原版本")
    text = (folder / "planetary_workbench/__init__.py").read_text(encoding="utf-8")
    if not re.search(r"""^__version__\s*=\s*["']""" + re.escape(doc["version"]) + r"""["']\s*$""", text, re.M):
        raise ValidationError("更新包中的程序版本与发布版本不一致")
