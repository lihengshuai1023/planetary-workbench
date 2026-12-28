"""Bounded, cancellation-aware stdio for one compute step. No path or shell protocol."""
import hashlib
import json
import os
from pathlib import Path
import re
import select
import stat
import time

from .domain import ValidationError

LIMIT = 8 * 1024**2
CHUNK = 1024**2
MAX_TRANSFER = 64 * 1024**3
MAX_FILE = 24 * 1024**3
RESERVE = 512 * 1024**2


class Disconnected(ValidationError):
    """EOF before a complete frame. Never retry a submitted operation."""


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


def _source(path):
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    try:
        require(stat.S_ISREG(os.fstat(fd).st_mode),"传输源须为普通文件")
        return os.fdopen(fd,"rb",buffering=0)
    except BaseException:
        os.close(fd)
        raise


def freeze(path,name,poll=lambda:None,limit=MAX_FILE,magic=None):
    """Bind each outbound immutable byte block to the same pass as the approved hash.

    No second raster copy. At the 64 GiB catalogue bound the digests take
    2 MiB plus at most one trailing digest per file. Only explicitly opted-in
    v4 input retries include the block proof in the transaction.
    """
    full=hashlib.sha256()
    blocks=bytearray()
    with _source(path) as f:
        left=size=os.fstat(f.fileno()).st_size
        require(0<size<=min(MAX_FILE,limit),"传输源为空、过大或超出已批准的总量")
        while left:
            poll()
            n=min(left,CHUNK)
            data=f.read(n)
            require(len(data)==n,"冻结传输清单时文件被截断")
            if left==size and magic:
                require(data[:4] in magic,"节点仅接受有效的 TIFF 栅格")
            full.update(data)
            blocks.extend(hashlib.sha256(data).digest())
            left-=n
        require(not f.read(1),"冻结传输清单时文件发生变化")
    return dict(name=name,size=size,sha256=full.hexdigest()),bytes(blocks)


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


def origins(items):
    """A transaction-local transfer plan. Every logical entry keeps its name."""
    first = {}
    # Keep distinct formats separate so no PNG or JSON header check can be
    # bypassed by declaring a raster with the same content digest.
    return [first.setdefault((v["sha256"],v["size"],Path(v.get("name","input.tif")).suffix),i)
            for i,v in enumerate(items)]


def wire_size(items):
    unique=set(origins(items))
    return len(unique),sum(items[i]["size"] for i in unique)


def restore(folder, items, poll):
    """Expand duplicates as verified private copies, never as shared inodes.

    Both sides validate the full logical catalogue against the approved
    operation first. No filenames or reuse decisions come from another job.
    """
    check_catalog(items,[i["name"] for i in items])
    for i,source in enumerate(origins(items)):
        if i==source:
            continue
        entry=items[i]
        original=folder/items[source]["name"]
        target=folder/entry["name"]
        require(original.is_file() and not original.is_symlink() and original.stat().st_size==entry["size"],
                "节点重复文件的原件已变化，未采用该次结果")
        sha=hashlib.sha256()
        with original.open("rb") as src,target.open("xb") as dst:
            left=entry["size"]
            while left:
                poll()
                data=src.read(min(CHUNK,left))
                require(data,"节点恢复重复文件时原件提前结束")
                dst.write(data)
                sha.update(data)
                left-=len(data)
            require(not src.read(1) and sha.hexdigest()==entry["sha256"],
                    "节点恢复重复文件时摘要校验失败，请核查原件和磁盘")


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
            if left<=0:
                raise Disconnected("等待计算节点超时，请检查连接，恢复后重试该步骤")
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
            if not part:
                raise Disconnected("节点提前断开。请检查节点设置、访问权限与网络后重试")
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

    def upload(self, path, entry, progress, blocks=None, *, start=0):
        if blocks is None:
            current,blocks=freeze(path,entry["name"],self.poll)
            require(current==entry,"传输源已变化，未发送数据")
        left = entry["size"]
        require(len(blocks)==32*((left+CHUNK-1)//CHUNK),"分段核验清单不完整")
        require(type(start) is int and 0<=start<left and start%CHUNK==0)
        offset=start//CHUNK*32
        sha = hashlib.sha256()
        with _source(path) as f:
            require(os.fstat(f.fileno()).st_size==left,"传输源大小发生变化，未发送数据")
            if start:
                # Prefix digests were just matched by both endpoints. The client
                # re-reads the full file before accepting the node's results.
                f.seek(start)
                left-=start
            while left:
                part = f.read(min(left, CHUNK))
                require(len(part)==min(left,CHUNK) and
                        hashlib.sha256(part).digest()==blocks[offset:offset+32],
                        "传输期间源文件发生变化，未发送有差异的分段")
                offset+=32
                self.send(part)
                sha.update(part)
                left -= len(part)
                progress(len(part))
            require(not f.read(1) and (start or sha.hexdigest() == entry["sha256"]),
                    "传输期间源文件发生变化，已取消执行")

    def download(self, path, entry, progress, *, blocks=None, prefix=None):
        left = entry["size"]
        sha = hashlib.sha256()
        if prefix:
            size,sha=prefix
            require(blocks and 0<size<left and size%CHUNK==0)
            fd=os.open(path,os.O_WRONLY|os.O_NOFOLLOW|os.O_APPEND|os.O_NONBLOCK)
            out=os.fdopen(fd,"ab")
        else:
            out=path.open("xb")
        with out as f:
            if prefix:
                info=os.fstat(f.fileno())
                require(stat.S_ISREG(info.st_mode) and info.st_nlink==1 and info.st_size==size)
                left-=size
            while left:
                part = self.receive(min(left, CHUNK))
                if blocks is not None:
                    i=(entry["size"]-left)//CHUNK*32
                    require(hashlib.sha256(part).digest()==blocks[i:i+32],
                            "收到的栅格分段未通过校验，请重新检查传输源")
                f.write(part)
                sha.update(part)
                left -= len(part)
                progress(len(part))
        require(sha.hexdigest() == entry["sha256"], "节点传输校验失败，未采用未通过核验的数据")

