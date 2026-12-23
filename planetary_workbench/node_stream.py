"""Bounded, cancellation-aware stdio for one compute step. No path or shell protocol."""
import hashlib
import json
import os
from pathlib import Path
import re
import select
import time

from .domain import ValidationError

LIMIT = 8 * 1024**2
CHUNK = 1024**2
MAX_TRANSFER = 64 * 1024**3
MAX_FILE = 24 * 1024**3
RESERVE = 512 * 1024**2


def encode(message):
    return json.dumps(message, ensure_ascii=False, sort_keys=True,
                      allow_nan=False, separators=(",", ":")).encode("utf-8")


def stamp(message):
    return hashlib.sha256(encode(message)).hexdigest()


def decode(buf):
    try:
        obj = json.loads(buf.decode("utf-8"))
        if isinstance(obj, dict):
            encode(obj)  # Also reject non-finite floats.
            return obj
    except (ValueError, RecursionError, OverflowError):
        pass
    raise ValidationError("节点响应格式不正确，请核对两端工作台版本")


def require(condition, text="计算节点的文件或参数与批准的操作不一致"):
    if not condition:
        raise ValidationError(text)


def hash_file(path, poll=lambda: None):
    sha = hashlib.sha256()
    with Path(path).open("rb") as f:
        while block := f.read(CHUNK):
            poll()
            sha.update(block)
    return sha.hexdigest()


def describe(path, name, poll=lambda: None):
    require(path.is_file() and not path.is_symlink() and 0 < path.stat().st_size <= MAX_FILE,
            "节点只接受可读取且单件不超过 24 GiB 的普通文件")
    return dict(name=name, size=path.stat().st_size, sha256=hash_file(path, poll))


def check_catalog(items, expected, cap=MAX_TRANSFER):
    require(isinstance(items, list) and 0 < len(items) == len(expected) <= 2048)
    total = 0
    for entry, name in zip(items, expected, strict=True):
        require(isinstance(entry, dict) and set(entry) == {"name","size","sha256"}
                and entry["name"] == name and re.fullmatch(r"[A-Za-z0-9_-]{1,64}\.(?:tif|png|csv|json)", name)
                and type(entry["size"]) is int and 0 < entry["size"] <= MAX_FILE
                and isinstance(entry["sha256"], str) and re.fullmatch("[0-9a-f]{64}",entry["sha256"]))
        total += entry["size"]
    require(total <= min(MAX_TRANSFER, cap), "计算节点传输体积超过预留上限，请缩小范围或改为本地运行")
    return total


class Channel:
    """stdin/out always unbuffered. Back pressure and EOF both interrupt a send."""
    def __init__(self, reader, writer, poll=lambda: None, timeout=120):
        self.reader = reader.fileno()
        self.writer = writer.fileno()
        self.poll = poll
        self.timeout = timeout
        os.set_blocking(self.reader, False)
        os.set_blocking(self.writer, False)

    def wait(self, reading, deadline):
        while True:
            self.poll()
            left = deadline - time.monotonic()
            require(left > 0, "等待计算节点超时，请检查连接，恢复后重试该步骤")
            r, w, _ = select.select([self.reader] if reading else [],
                                    [] if reading else [self.writer], [], min(left, .25))
            if r or w:
                return

    def send(self, buf):
        view = memoryview(buf)
        deadline = time.monotonic() + self.timeout
        while view:
            self.wait(False, deadline)
            try:
                n = os.write(self.writer, view)
            except BlockingIOError:
                continue
            require(n > 0, "节点连接已关闭")
            view = view[n:]
            deadline = time.monotonic() + self.timeout

    def receive(self, n):
        buf = bytearray()
        deadline = time.monotonic() + self.timeout
        while len(buf) < n:
            self.wait(True, deadline)
            try:
                part = os.read(self.reader, min(n-len(buf), CHUNK))
            except BlockingIOError:
                continue
            require(part, "节点提前断开。请检查节点设置、访问权限与网络后重试")
            buf.extend(part)
            deadline = time.monotonic() + self.timeout
        return bytes(buf)

    def put(self, **message):
        data = encode(message)
        require(0 < len(data) <= LIMIT, "节点清单超过 8 MiB，请减少图层或简化范围")
        self.send(len(data).to_bytes(4, "big")+data)

    def get(self):
        size = int.from_bytes(self.receive(4), "big")
        require(0 < size <= LIMIT, "节点协议不一致，请核对程序及登录脚本输出")
        result = decode(self.receive(size))
        if result.get("event") == "error":
            raise ValidationError("计算节点未完成。"+str(result.get("message","请核对运行环境"))[:500])
        return result

    def upload(self, path, entry, progress):
        left = entry["size"]
        sha = hashlib.sha256()
        with path.open("rb") as f:
            while left:
                part = f.read(min(left, CHUNK))
                require(part, "发送期间源文件被截断，请重新检查")
                self.send(part)
                sha.update(part)
                left -= len(part)
                progress(len(part))
            require(not f.read(1) and sha.hexdigest() == entry["sha256"],
                    "传输期间源文件发生变化，已取消执行")

    def download(self, path, entry, progress):
        left = entry["size"]
        sha = hashlib.sha256()
        with path.open("xb") as f:
            while left:
                part = self.receive(min(left, CHUNK))
                f.write(part)
                sha.update(part)
                left -= len(part)
                progress(len(part))
        require(sha.hexdigest() == entry["sha256"], "节点传输校验失败，未采用未通过核验的数据")

