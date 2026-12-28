"""Single-order retry staging for interrupted uploads, under the node lock."""
from contextlib import contextmanager
import hashlib
import os
import re
import shutil
import stat
import time

from . import node_stream as stream, node_contract as contract
from .node_stream import require

TTL=24*3600
PREFIX=".pwb-retry-v3"
SLOT=re.compile(r"([0-9a-f]{64})\.([0-9a-f]{64})\.([1-9][0-9]{0,10})\.input")
PART=re.compile(r"([0-9a-f]{64})\.([0-9a-f]{64})\.([1-9][0-9]{0,10})\.([0-9a-f]{64})\.part")


def proof(blocks,size):
    return hashlib.sha256(blocks[:size//stream.CHUNK*32]).hexdigest()


def scan_prefix(path,total,poll):
    """A prefix consists of whole accepted segments, never a partial write."""
    size=path.stat().st_size
    if not 0<size<total<=stream.MAX_FILE or size%stream.CHUNK:
        return None
    sha=hashlib.sha256()
    signature=hashlib.sha256()
    with stream._source(path) as f:
        for pos in range(0,size,stream.CHUNK):
            poll()
            data=f.read(stream.CHUNK)
            if len(data)!=stream.CHUNK or (not pos and data[:4] not in contract.TIFF):
                return None
            sha.update(data)
            signature.update(hashlib.sha256(data).digest())
        if f.read(1):
            return None
    return size,sha,signature.hexdigest()


def capacity():
    value=os.environ.get("PLANETARY_NODE_REUSE_MIB","0")
    require(re.fullmatch("[0-9]{1,5}",value) and int(value)<=65536,
            "节点续传空间应为 0 至 65536 MiB")
    return int(value)*1024**2


def directory(scratch):
    folder=scratch/PREFIX
    folder.mkdir(mode=0o700,exist_ok=True)
    info=folder.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid==os.getuid() and not info.st_mode&0o077,
            "节点续传目录须由专用账户独占，不能使用链接")
    return folder


def _regular(path):
    info=path.lstat()
    return (stat.S_ISREG(info.st_mode) and info.st_uid==os.getuid() and
            not info.st_mode&0o077 and info.st_nlink==1)


def clean(folder,*,all_files=False):
    """Only remove our own expired ordinary files. Never recurse."""
    cutoff=time.time()-TTL
    used=0
    for path in folder.iterdir():
        if (SLOT.fullmatch(path.name) or PART.fullmatch(path.name)
                or re.fullmatch(r"[0-9a-f]{64}\.input",path.name)) and _regular(path):
            if all_files or path.lstat().st_mtime<=cutoff:
                path.unlink()
            else:
                used+=path.lstat().st_size
    return used


def inventory(work,catalogue,limit,poll,partials=None):
    """Under the node lock, reclaim expired files first and hash-check candidates."""
    matches={}
    if not limit or not (work.parent/PREFIX).exists():
        return matches,0
    folder=directory(work.parent)
    used=clean(folder)
    if not catalogue:
        return matches,used
    require(isinstance(catalogue,str) and re.fullmatch("[0-9a-f]{64}",catalogue))
    for path in folder.iterdir():
        part=PART.fullmatch(path.name) if partials is not None else None
        m=part or SLOT.fullmatch(path.name)
        if not m or m[1]!=catalogue or not _regular(path):
            continue
        size=int(m[3])
        if part:
            prefix=scan_prefix(path,size,poll)
            if prefix and prefix[2]==m[4]:
                partials[(m[2],size)]=(path,*prefix)
            else:
                used-=path.stat().st_size
                path.unlink()
            continue
        if not 0<size<=stream.MAX_FILE or path.stat().st_size!=size or stream.hash_file(path,poll)!=m[2]:
            used-=path.stat().st_size
            path.unlink()
            continue
        matches[(m[2],size)]=path
    if partials is not None:
        for key in matches:
            partials.pop(key,None)
    return matches,used


@contextmanager
def staging(work,scope,entries,limit,poll,*,required=0,blocks=None,prefixes=None):
    """Move validated inputs. Retention ends at the run barrier."""
    verified=set()
    if scope:
        require(limit and isinstance(scope,str) and re.fullmatch("[0-9a-f]{64}",scope),
                "节点未允许此次输入复用，请重新检查计算位置")
    catalogue=stream.stamp([scope,entries])
    partials={} if blocks is not None else None
    checked,used=inventory(work,catalogue if scope else None,limit,poll,partials)
    origins=set(stream.origins(entries))
    hits={i:checked[(e["sha256"],e["size"])] for i,e in enumerate(entries)
          if i in origins and (e["sha256"],e["size"]) in checked}
    credit=sum(entries[i]["size"] for i in hits)
    if partials:
        for i in origins:
            item=entries[i]
            cached=partials.get((item["sha256"],item["size"]))
            if cached and cached[3]==proof(blocks[i],cached[1]):
                hits[i]=cached[0]
                prefixes[i]=cached[1:3]
                credit+=cached[1]
    require(credit<=limit and shutil.disk_usage(work).free>=required-credit,
            "计算节点空间不足，已扣除核验通过的续传输入，请减小处理区或改用其他节点")
    if not scope:
        yield verified
        return
    folder=directory(work.parent)
    slots={i:folder/f"{catalogue}.{entries[i]['sha256']}.{entries[i]['size']}.input" for i in origins}
    try:
        for i,source in hits.items():
            entry=entries[i]
            target=work/entry["name"]
            used-=source.stat().st_size
            require(_regular(source) and not target.exists() and not target.is_symlink())
            source.rename(target)
            if not prefixes or i not in prefixes:
                verified.add(i)
        yield verified
    except (stream.Disconnected,OSError) as exc:
        if blocks is not None and isinstance(exc,(stream.Disconnected,ConnectionError)):
            for i in origins-verified:
                entry=entries[i]
                path=work/entry["name"]
                if not path.exists() or not _regular(path):
                    continue
                size=path.stat().st_size
                if not 0<size<entry["size"] or size%stream.CHUNK or used+size>limit:
                    continue
                # download() verifies each complete block before writing it.
                # Inventory independently re-reads every byte before adoption.
                signature=proof(blocks[i],size)
                dest=slots[i].with_suffix("."+signature+".part")
                if not dest.exists() and not dest.is_symlink():
                    path.touch()
                    path.rename(dest)
                    used+=size
        for i in sorted(verified):
            entry=entries[i]
            path=work/entry["name"]
            dest=slots[i]
            if (used+entry["size"]<=limit and not dest.exists() and not dest.is_symlink()
                    and _regular(path) and path.stat().st_size==entry["size"]):
                path.touch()
                path.rename(dest)
                used+=entry["size"]
        raise
