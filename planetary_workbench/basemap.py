"""白名单月球浏览底图：按需下载、断点重试、独立进程与离线缓存。"""

import argparse
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
import urllib.error
from pathlib import Path

from .auditstate import atomic_json
from .domain import ValidationError
from .store import now

ASSETS=Path(__file__).parent/"web"/"assets"
SOURCE_PAGE="https://science.nasa.gov/svs/cgi-moon-kit/"
# Use the official originals directly. The old SVS links redirect to different
# hosts and the JPEG preview endpoint can transform the pinned 2K asset.
BASE="https://assets.science.nasa.gov/content/dam/science/cds/svs/a000000/a004700/a004720/"
REGISTRY={
    "2k":{"filename":"lroc_color_2k.jpg","dimensions":[2048,1024],"max_bytes":2_000_000,
          "estimated_bytes":457942,"expected_sha256":"f7130a1822681fa7512d7dcfd40db8c10b9ba4f06777910348698260ed7a2170"},
    "4k":{"filename":"lroc_color_16bit_srgb_4k.tif","dimensions":[4096,2048],"max_bytes":96*1024**2,
          "estimated_bytes":59*1024**2,"expected_sha256":None},
}


def digest_file(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream,"sha256").hexdigest()


def basemap_status():
    try:
        metadata=json.loads((ASSETS/"moon.json").read_text())
        image=ASSETS/"moon-2025-2k.jpg"
        valid=image.is_file() and image.stat().st_size<=2_000_000 and digest_file(image)==metadata["sha256"]
        return metadata|{"available":valid,"url":"/assets/moon-2025-2k.jpg",
                         "error":None if valid else "离线底图缺失或校验失败"}
    except (OSError,ValueError,KeyError,TypeError,RecursionError):
        return {"available":False,"error":"底图与来源记录不可用"}


class BasemapManager:
    def __init__(self,cache_dir):
        self.root=Path(cache_dir).expanduser().resolve()

    def directory(self,key):
        if key not in REGISTRY:raise ValidationError("不支持的底图资源")
        return self.root/key

    def busy(self,key):
        path=self.directory(key)/"prepare.lock"
        if not path.exists():return False
        with path.open("a") as lock:
            try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:return True
            return False

    def status(self,key):
        directory=self.directory(key);spec=REGISTRY[key]
        base={"key":key,"title":f"NASA 月球 {key.upper()} 浏览底图","source_page":SOURCE_PAGE,
              "source_url":BASE+spec["filename"],"estimated_bytes":spec["estimated_bytes"],
              "available":False,"state":"not_prepared","error":None,"metadata":None}
        try:
            metadata_path=directory/"metadata.json"
            if metadata_path.is_file() and metadata_path.stat().st_size<=65536:
                metadata=json.loads(metadata_path.read_text())
                image=directory/"display.jpg"
                valid=image.is_file() and image.stat().st_size<=12*1024**2 and digest_file(image)==metadata["sha256"]
                if valid:
                    return base|{"available":True,"state":"ready","metadata":metadata|{"url":f"/basemap-cache/{key}.jpg"}}
                base.update(error="底图缓存校验失败",state="invalid")
            state=directory/"state.json"
            if state.is_file() and state.stat().st_size<=65536:
                progress=json.loads(state.read_text())
                if not isinstance(progress,dict):raise ValueError("底图进度应为对象")
                base.update({key:value for key,value in progress.items() if key in ("state","error","downloaded_bytes","total_bytes","resumed_bytes","updated_at")})
                if progress.get("state")=="ready":base.update(state="invalid",error="底图缓存缺失或校验失败")
                if progress.get("state") in ("queued","downloading","processing") and not self.busy(key):
                    base.update(state="interrupted",error="下载进程已退出，可重试；不会把部分文件当作底图")
        except (OSError,ValueError,KeyError,TypeError,RecursionError):
            base.update(state="invalid",error="缓存记录不可读或格式错误")
        if key=="2k":
            bundled=basemap_status()
            if bundled["available"]:
                return base|{"available":True,"state":"ready","error":None,"metadata":bundled}
        return base

    def catalog(self):
        return [self.status(key) for key in REGISTRY]

    def preferences(self):
        default={"source":"trek","opacity":1.0,"show_grid":True}
        try:
            path=self.root/"preferences.json"
            if path.stat().st_size>4096:return default
            value=json.loads(path.read_text())
            if not isinstance(value,dict):return default
            schema=value.pop("schema",1)
            validated=self.validate_preferences(value)
            if schema<2 and validated['source'] in ('2k','4k'):validated['source']='trek'
            return validated
        except (OSError,ValueError,TypeError,RecursionError,OverflowError):return default

    @staticmethod
    def validate_preferences(payload):
        import math
        if not isinstance(payload,dict) or set(payload)!={"source","opacity","show_grid"}:
            raise ValidationError("无效的地图显示设置")
        if payload["source"] not in ("none","2k","4k","trek") or type(payload["opacity"]) not in (int,float) or not math.isfinite(payload["opacity"]) or not 0<=payload["opacity"]<=1 or type(payload["show_grid"]) is not bool:
            raise ValidationError("不支持的底图或透明度设置")
        return dict(payload)

    def save_preferences(self,payload):
        value=self.validate_preferences(payload);self.root.mkdir(parents=True,exist_ok=True)
        atomic_json(self.root/"preferences.json",value|{"schema":2})
        return value

    def start(self,key):
        directory=self.directory(key)
        if self.status(key)["available"]:return self.status(key)
        directory.mkdir(parents=True,exist_ok=True)
        lock=(directory/"prepare.lock").open("a")
        try:
            try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:return self.status(key)
            # pass_fds 让下载进程继承同一把锁；界面关闭不会终止下载。
            prior=self._state(directory)
            atomic_json(directory/"state.json",prior|{"state":"queued","error":None,"updated_at":now()})
            with (directory/"download.log").open("ab") as log:
                process=subprocess.Popen([sys.executable,"-m","planetary_workbench.basemap","--cache-dir",str(self.root),
                    "--prepare",key,"--lock-fd",str(lock.fileno())],cwd=Path(__file__).resolve().parents[1],
                    stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,start_new_session=True,
                    close_fds=True,pass_fds=(lock.fileno(),))
            import threading
            threading.Thread(target=process.wait,daemon=True,name="basemap-reaper").start()
        except OSError as exc:
            atomic_json(directory/"state.json",{"state":"failed","error":str(exc),"updated_at":now()})
        finally:lock.close()
        return self.status(key)

    @staticmethod
    def _state(directory):
        try:
            path=directory/"state.json"
            if path.stat().st_size>65536:return {}
            data=json.loads(path.read_text())
            return data if isinstance(data,dict) else {}
        except (OSError,ValueError):return {}

    def prepare(self,key,lock_fd=None):
        directory=self.directory(key);spec=REGISTRY[key]
        directory.mkdir(parents=True,exist_ok=True)
        lock=os.fdopen(lock_fd,"a") if lock_fd is not None else (directory/"prepare.lock").open("a")
        with lock:
            if lock_fd is None:
                try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                except BlockingIOError:raise ValidationError("此底图正在准备中")
            if self.status(key)["available"]:return self.status(key)
            try:
                if shutil.disk_usage(directory).free<spec["max_bytes"]*2+16*1024**2:
                    raise ValidationError("缓存盘空间不足，未开始下载")
                self._download_and_convert(key,directory,spec)
            except Exception as exc:
                state=self._state(directory)
                part=directory/"source.part"
                atomic_json(directory/"state.json",state|{"state":"failed","error":str(exc),"updated_at":now(),
                    "downloaded_bytes":part.stat().st_size if part.is_file() else state.get("downloaded_bytes",0)})
                raise
        return self.status(key)

    def _download_and_convert(self,key,directory,spec):
        from PIL import Image
        url=BASE+spec["filename"];part=directory/"source.part";previous=self._state(directory)
        etag=previous.get("etag")
        resumable=isinstance(etag,str) and re.fullmatch(r'"[^"\r\n]{1,1024}"',etag)
        offset=part.stat().st_size if part.exists() and resumable and previous.get("source_url")==url else 0
        if offset>spec["max_bytes"]:offset=0
        prior_size=previous.get("total_bytes")
        if prior_size is not None and (type(prior_size) is not int or not offset<prior_size<=spec["max_bytes"]):
            offset=0
        headers={"User-Agent":"PlanetaryWorkbench/0.5 (local lunar browse cache)"}
        if offset:headers.update({"Range":f"bytes={offset}-","If-Range":previous["etag"]})
        try:response=urllib.request.urlopen(urllib.request.Request(url,headers=headers),timeout=30)
        except urllib.error.HTTPError as exc:
            if exc.code!=416 or not offset:raise
            offset=0;headers.pop("Range",None);headers.pop("If-Range",None)
            response=urllib.request.urlopen(urllib.request.Request(url,headers=headers),timeout=30)
        with response:
            if response.geturl()!=url:raise ValidationError("下载重定向到非预期位置，已停止")
            resumed=offset>0 and response.status==206
            length=response.headers.get("Content-Length")
            if length is not None and (not re.fullmatch(r"[0-9]{1,19}",length) or int(length)==0):
                raise ValidationError("来源未提供有效的文件大小，请稍后重试")
            if resumed:
                content_range=response.headers.get("Content-Range","")
                match=re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)",content_range)
                if not match or int(match[1])!=offset:raise ValidationError("服务器断点范围不匹配，请重新下载")
                if response.headers.get("ETag")!=previous["etag"]:raise ValidationError("来源版本已变化，不能拼接旧文件")
                total=int(match[3])
                if (int(match[2])!=total-1 or total<=offset or
                        (length is not None and int(length)!=total-offset) or
                        (prior_size is not None and total!=prior_size)):
                    raise ValidationError("续传字节范围与文件大小不一致，未拼接部分文件")
            else:
                if response.status!=200 or response.headers.get("Content-Range") is not None:
                    raise ValidationError("未收到完整的底图响应，原有断点已保留")
                offset=0;total=int(length) if length else None
            if total is not None and total>spec["max_bytes"]:raise ValidationError("下载体积超过本资源上限")
            state={"state":"downloading","source_url":url,"etag":response.headers.get("ETag"),
                   "downloaded_bytes":offset,"total_bytes":total,"resumed_bytes":offset,"error":None,"updated_at":now()}
            atomic_json(directory/"state.json",state);last=time.monotonic();count=offset
            with part.open("ab" if resumed else "wb") as stream:
                while chunk:=response.read(128*1024):
                    count+=len(chunk)
                    if count>spec["max_bytes"]:raise ValidationError("下载超过硬性体积上限")
                    stream.write(chunk)
                    if time.monotonic()-last>=1:
                        atomic_json(directory/"state.json",state|{"downloaded_bytes":count,"updated_at":now()});last=time.monotonic()
                stream.flush();os.fsync(stream.fileno())
            if total is not None and count!=total:raise ValidationError("下载不完整，部分文件保留供重试")
        source_sha=digest_file(part)
        if spec["expected_sha256"] and source_sha!=spec["expected_sha256"]:raise ValidationError("来源文件与固定校验值不一致")
        atomic_json(directory/"state.json",state|{"state":"processing","downloaded_bytes":count,"updated_at":now()})
        with Image.open(part) as image:
            if list(image.size)!=spec["dimensions"]:raise ValidationError("来源栅格尺寸与资源定义不一致")
            source_mode=image.mode;sample_bits=list(image.tag_v2.get(258,[])) if hasattr(image,"tag_v2") else None
            image.load();display=image.convert("RGB")
        display_part=directory/"display.part"
        display.save(display_part,format="JPEG",quality=92,optimize=True);display.close()
        with Image.open(display_part) as check:check.verify()
        part.replace(directory/"source.original");display_part.replace(directory/"display.jpg")
        metadata=json.loads((ASSETS/"moon.json").read_text())
        metadata.update(id=f"nasa-svs-4720-color-2025-{key}",title=f"NASA SVS · 2025 月球 {key.upper()} 浏览底图",
            source_url=url,source_page=SOURCE_PAGE,downloaded_at=now(),bytes=(directory/"display.jpg").stat().st_size,
            width=spec["dimensions"][0],height=spec["dimensions"][1],sha256=digest_file(directory/"display.jpg"),
            source_sha256=source_sha,source_bytes=count,source_mode=source_mode,source_sample_bits=sample_bits,
            publisher_checksum="not_provided" if not spec["expected_sha256"] else "pinned_local_reference",
            display_conversion="Pillow RGB 8-bit JPEG；仅为浏览派生，不用作科学影像",resumed_bytes=offset)
        atomic_json(directory/"metadata.json",metadata)
        atomic_json(directory/"state.json",state|{"state":"ready","downloaded_bytes":count,"updated_at":now()})


def main():
    parser=argparse.ArgumentParser();parser.add_argument("--cache-dir",required=True);parser.add_argument("--prepare",choices=REGISTRY,required=True)
    parser.add_argument("--lock-fd",type=int)
    args=parser.parse_args()
    try:
        status=BasemapManager(args.cache_dir).prepare(args.prepare,args.lock_fd)
        print(json.dumps({"key":args.prepare,"available":status["available"],"state":status["state"]},ensure_ascii=False),flush=True)
        return 0 if status["available"] else 1
    except Exception as exc:
        print("底图准备失败：",str(exc),file=sys.stderr,flush=True);return 1


if __name__=="__main__":raise SystemExit(main())
