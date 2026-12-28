"""仅按官方产品页的影像链接读取 TIFF 目录和所需数据块。无整文件回退。"""
import http.client
import math
import os
import re
import struct
import urllib.error
from pathlib import Path

from . import download_manifest as archive
from .domain import ValidationError

LIMIT = 8 * 1024**2
HEADER_LIMIT = 2 * 1024**2
BLOCK_LIMIT = 4 * 1024**2
REQUEST_LIMIT = 56
TYPES = {1:1, 2:1, 3:2, 4:4, 5:8, 6:1, 7:1, 8:2, 9:4, 10:8, 11:4, 12:8, 13:4, 16:8, 17:8, 18:8}


class _Budget(ValidationError):
    """当前层无法继续读取，仍可尝试已有目录的较粗概览。"""


class Ranges:
    """同一份对象、有限字节预算。忽略 Range 时发现响应头即关闭。"""
    def __init__(self, product, url, poll=lambda: None, *, limit=LIMIT):
        if not archive.safe_asset(url, product) or not url.lower().endswith(".tif"):
            raise ValidationError("未找到这景的官方 TIFF 预览地址")
        self.url, self.poll, self.limit = url, poll, limit
        self.size = self.etag = None
        self.bytes = self.requests = 0

    def read(self, start, amount):
        if (type(start) is not int or type(amount) is not int or start < 0 or not 0 < amount <= BLOCK_LIMIT
                or self.size is not None and start+amount > self.size):
            raise ValidationError("分段范围或读取量超出预览预算，请缩小研究区")
        end = start+amount-1
        for retry in range(2):
            self.poll()
            if self.bytes+amount > self.limit or self.requests>=REQUEST_LIMIT:
                raise _Budget("此景分段请求或字节数已达预算，请缩小研究区")
            headers = {"Range": f"bytes={start}-{end}", "Accept-Encoding": "identity"}
            if self.etag:
                headers["If-Range"] = self.etag
            self.requests += 1
            try:
                with archive.request(self.url, headers=headers, asset_url=self.url, timeout=18) as resp:
                    if resp.status != 206:
                        raise ValidationError("归档未接受分段请求，已停止，不下载整幅文件")
                    span = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", resp.headers.get("Content-Range",""))
                    if not span:
                        raise ValidationError("归档没有提供可核验的分段范围")
                    lo, hi, size = map(int, span.groups())
                    tag = resp.headers.get("ETag") or resp.headers.get("Last-Modified")
                    if (lo != start or hi != end or hi >= size or size > 64*1024**3
                            or self.size is not None and (size != self.size or tag != self.etag)
                            or resp.headers.get("Content-Length",str(amount)) != str(amount)
                            or resp.headers.get("Content-Encoding","identity") != "identity"):
                        raise ValidationError("归档大小、分段范围或文件版本变化，请重新分析")
                    if not tag or tag.startswith("W/"):
                        raise ValidationError("归档未提供稳定的分段文件标识，已停止预览")
                    self.size, self.etag = size, tag
                    try:
                        data = resp.read(min(amount+1,self.limit-self.bytes))
                    except http.client.IncompleteRead as exc:
                        self.bytes += len(exc.partial)
                        raise
                    except (OSError,http.client.HTTPException):
                        # 超时中断未给出实际读取长度，按请求全长保守扣减重试预算。
                        self.bytes += amount
                        raise
                    self.bytes += len(data)
                    if len(data)>amount:
                        raise ValidationError("归档返回的影像分段超过请求范围")
                    if len(data) != amount:
                        raise http.client.IncompleteRead(data, amount-len(data))
                    self.poll()
                    return data
            except urllib.error.HTTPError as exc:
                exc.close()
                if exc.code in (429, 503):
                    raise archive.SourceBusy("影像归档限流，请稍后继续，已完成的分析会保留") from exc
                raise ValidationError(f"无法读取影像分段（HTTP {exc.code}），未下载完整数据") from exc
            except (OSError, http.client.HTTPException) as exc:
                if retry:
                    raise ValidationError("影像分段传输中断，请稍后重试") from exc


def _groups(blocks, gap=8192):
    """邻近块合并为一个小请求，保留稀疏布局，避免下载无关条带。"""
    merged = []
    for start, end in sorted(blocks):
        if merged and start <= merged[-1][1]+gap and max(end,merged[-1][1])-merged[-1][0] <= BLOCK_LIMIT:
            merged[-1][1] = max(merged[-1][1],end)
        else:
            merged.append([start,end])
    return merged


class SparseTIFF:
    """解析 Classic TIFF/BigTIFF 的顶层 IFD 链。实际压缩像元由 GDAL 解码。"""
    def __init__(self, remote, path):
        self.remote, self.path = remote, Path(path)
        self.pages, self.spans = {}, []
        budget=remote.limit
        try:
            remote.limit=min(budget,HEADER_LIMIT)
            self._open()
        finally:
            remote.limit=budget

    def _open(self):
        remote=self.remote
        # 首次只取 Classic/BigTIFF 文件头。小型压缩预览也不能假定至少有 16 KiB。
        start = remote.read(0,16)
        self.endian = {b"II":"<",b"MM":">"}.get(start[:2])
        if not self.endian:
            raise ValidationError("远程产品不是可识别的 TIFF")
        version = self.number(start[2:4])
        if version not in (42,43) or version == 43 and (self.number(start[4:6]) != 8 or self.number(start[6:8])):
            raise ValidationError("无法识别 TIFF 目录格式")
        self.width = width = 8 if version==43 else 4
        with self.path.open("xb") as stream:
            stream.write(start)
            stream.truncate(remote.size)
        self.spans.append((0,len(start)))
        offset = self.number(start[width:width*2])
        while offset:
            if offset in self.pages or len(self.pages) >= 24:
                raise ValidationError("TIFF 分层结构异常")
            offset = self._directory(offset)
        if not self.pages:
            raise ValidationError("未读取到 TIFF 影像目录")

    def number(self, data):
        return int.from_bytes(data, "little" if self.endian == "<" else "big")

    def _missing(self,start,end):
        """只取未传输的半开区间，目录预读与像元块部分重叠时不重复计费。"""
        for a,b in sorted(self.spans):
            if a>=end:
                break
            if start<a:
                yield start,a
            start=max(start,b)
            if start>=end:
                return
        if start<end:
            yield start,end

    def fetch(self, start, length, pad=False):
        if start < 0 or length < 1 or start+length > self.remote.size:
            raise ValidationError("影像目录或数据块越界")
        need=list(self._missing(start,start+length))
        if (need and pad and length<4096 and self.remote.size>=16384
                and self.remote.bytes+4096<=self.remote.limit):
            need=list(self._missing(start,min(self.remote.size,start+4096)))
        for a,b in need:
            data = self.remote.read(a,b-a)
            with self.path.open("r+b") as stream:
                stream.seek(a)
                stream.write(data)
            self.spans.append((a,b))
            if (a,b)==(start,start+length):
                return data
        with self.path.open("rb") as stream:
            stream.seek(start)
            return stream.read(length)

    def _directory(self, offset):
        width = self.width
        nbytes, row = (8,20) if width==8 else (2,12)
        count = self.number(self.fetch(offset,nbytes,True))
        if not 1 <= count <= 256:
            raise ValidationError("TIFF 目录条目异常")
        data = self.fetch(offset+nbytes,count*row+width,True)
        tags, extra = {}, []
        for i in range(count):
            item = data[i*row:(i+1)*row]
            key, kind = struct.unpack(self.endian+"HH",item[:4])
            n = self.number(item[4:-width])
            value = item[-width:]
            if kind not in TYPES or n > 4_000_000 or key in tags:
                raise ValidationError("不支持该 TIFF 字段或目录大小")
            size = TYPES[kind]*n
            tags[key] = (kind,n,value)
            if size>width and key not in (273,279,324,325):
                pos = self.number(value)
                extra.append((pos,pos+size))
        for begin,end in _groups(extra):
            if end-begin>HEADER_LIMIT:
                raise ValidationError("TIFF 元数据过大")
            self.fetch(begin,end-begin)
        if self.remote.bytes > HEADER_LIMIT:
            raise ValidationError("预览元数据超出预算")
        self.pages[offset]=tags
        return self.number(data[-width:])

    def values(self, tag, indices):
        kind, count, value = tag
        if kind not in (1,3,4,16) or min(indices)<0 or max(indices)>=count:
            raise ValidationError("影像块目录和概览尺寸不一致")
        unit = TYPES[kind]
        if count*unit<=self.width:
            return [self.number(value[i*unit:(i+1)*unit]) for i in indices]
        start = self.number(value)
        groups = _groups([(start+i*unit,start+(i+1)*unit) for i in indices],4096)
        for a,b in groups:
            self.fetch(a,b-a,True)
        with self.path.open("rb") as f:
            out=[]
            for i in indices:
                f.seek(start+i*unit)
                out.append(self.number(f.read(unit)))
        return out

    def preview_directory(self):
        """LROC 的 PTIF 常以独立页面存金字塔，GDAL 不一定把它们计作 overview。"""
        sizes = []
        for offset, tags in self.pages.items():
            if 256 not in tags or 257 not in tags:
                continue
            if 254 in tags and self.values(tags[254],[0])[0]&4:
                continue  # 掩膜目录不能用作原像浏览图。
            width, height = [self.values(tags[i],[0])[0] for i in (256,257)]
            if not 1 <= min(width,height) <= max(width,height) <= 4096:
                continue
            sizes.append((abs(math.log(max(width,height)/1536)),offset))
        return min(sizes)[1] if sizes else None

    def load(self, level, indices):
        tags = self.pages.get(level["ifd"], {})
        index = (324,325) if 324 in tags else (273,279)
        if not all(k in tags for k in index):
            raise ValidationError("无法读取当前概览层的分块目录")
        if not indices:
            return
        if len(indices)>256:
            raise ValidationError("预览区域涉及过多数据块")
        try:
            offsets, sizes = [self.values(tags[key],indices) for key in index]
        except _Budget:
            return False
        chunks=[]
        for start,n in zip(offsets,sizes):
            if not n and not start:
                continue
            if not start or n<=0 or n>BLOCK_LIMIT or start+n>self.remote.size:
                raise ValidationError("影像分块记录不完整")
            # 研究区和整景可能使用同一概览，已在稀疏文件中的块不再占用预算。
            if not any(lo<=start and start+n<=hi for lo,hi in self.spans):
                chunks.append((start,start+n))
        for gap in (24576,0):
            merged = [span for a,b in _groups(chunks,gap) for span in self._missing(a,b)]
            if (self.remote.bytes+sum(b-a for a,b in merged)<=self.remote.limit
                    and len(merged)+self.remote.requests<=REQUEST_LIMIT):
                break
        else:
            return False
        for start,end in merged:
            self.fetch(start,end-start)
        return True
