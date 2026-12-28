"""Small checked adapter for ISIS cameras in an isolated workspace.

Only emit filenames created by this worker. All positions are Moon body-fixed
metres, pixel centres are zero based. Do not use a map grid as a camera.
"""
from contextlib import nullcontext
import hashlib
import math
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import time

from .archive_files import attrs
from .camera_diagnostic import _direct_path, isis_scratch, probe_workspace
from .dependencies import child_environment
from .domain import ValidationError
from .labels import parse_label
from .production_inputs import check_source, describe_camera, _value

SOURCE=Path(__file__).with_name("native_camera.cpp")
INCLUDES=("", "isis","cspice","eigen3","tnt","jama","qt6","qt6/QtCore","qt6/QtXml",
          "qt6/QtGui","qt6/QtWidgets","qt6/QtCore5Compat")
TOOLS=("getsn","cnetpvl2bin","cnetcheck","jigsaw","cnetbin2pvl")


def describe_runtime(report,tools=TOOLS):
    prefix=Path(report.get("selected_prefix") or ".")
    data=next((i["path"] for i in report.get("auxiliary",[]) if i["name"]=="ISISDATA"),None)
    if not prefix.is_absolute() or not data or not Path(data).is_dir():
        raise ValidationError("请到基础配置选择 ISIS 和 ISISDATA，先补齐相机模型和基础数据")
    compiler=shutil.which("g++",path=os.defpath)
    if not compiler or not (prefix/"include/isis/Camera.h").is_file():
        raise ValidationError("本机需提供 g++ 和包含 ISIS 相机头文件的处理环境，才能核验推扫相机")
    missing=[name for name in tools if not (prefix/"bin"/name).is_file()]
    if missing:
        raise ValidationError("请在基础配置补齐 ISIS 工具 "+"、".join(missing))
    inspected=[Path(compiler),prefix/"include/isis/Camera.h",prefix/"lib/libisis.so",
               *(prefix/"bin"/name for name in tools)]
    return dict(prefix=str(prefix),data=str(Path(data).resolve()),compiler=compiler,
                bridge_sha256=hashlib.sha256(SOURCE.read_bytes()).hexdigest(),
                files=[dict(path=str(p),attrs=attrs(p.stat())) for p in inspected if p.is_file()])


def camera(image):
    path=check_source(image)
    if path.suffix.lower()!=".cub" or image.get("space")!="unprojected_cube":
        raise ValidationError(f"{image['name']} 需未投影的原幅相机 CUB。请在影像处理完成相机初始化，再用对应原像量测构网")
    meta=describe_camera(path,declared=True,geometry_only=True)
    if (not meta["attached_camera"] or [meta["samples"],meta["lines"]]!=[image["width"],image["height"]]):
        raise ValidationError(f"{path.name} 缺少内嵌相机表或与底片尺寸不一致，请先检查姿轨")
    with path.open("rb") as f:
        entries=parse_label(f)[0]
    shape=_value(entries,"SHAPEMODEL",("ISISCUBE","KERNELS"))
    if not shape:
        raise ValidationError(f"{path.name} 缺少形状模型信息")
    return dict(meta,shape=shape,source_sha256=image["sha256"],image_id=image["id"])


def surface(value, data):
    """ISIS radius DEM, distinct from a map of heights above a sphere."""
    if value.lower() in ("null","ellipsoid"):
        return dict(label="Null",name="相机椭球",kind="ellipsoid",path=None)
    root=Path(data).resolve()
    for var,base in (("$base/",root/"base"),("$ISISDATA/",root)):
        if value.startswith(var):
            value=str(base/value[len(var):])
    p=Path(value)
    if not p.is_absolute() or p.suffix.lower()!=".cub":
        raise ValidationError("仅支持 ISISDATA 下的月球半径 CUB 或相机椭球，请检查形状面")
    p=p.resolve()
    if not p.is_relative_to(root/"base/dems") or not p.is_file():
        raise ValidationError(f"共同地形 {p.name} 不在所选 ISISDATA/base/dems 中，请补齐或改选可用影像的形状面")
    if not re.fullmatch(r"[a-zA-Z0-9_./-]+",str(p)):
        raise ValidationError("ISIS 地形路径需要使用英文、数字、点、连字符或下划线")
    with p.open("rb") as f:
        entries=parse_label(f)[0]
    mapping=("ISISCUBE","MAPPING")
    def get(key):
        return (_value(entries,key,mapping) or "").upper()
    def radius(key):
        raw=get(key)
        return bool(re.fullmatch(r"1737400(?:\.0+)?\s*<M(?:ETERS?)?>",raw))
    if (get("TARGETNAME")!="MOON" or get("LATITUDETYPE")!="PLANETOCENTRIC"
            or get("LONGITUDEDIRECTION")!="POSITIVEEAST" or not all(radius(k) for k in ("EQUATORIALRADIUS","POLARRADIUS"))
            or any(e["key"].startswith("^") for e in entries)):
        raise ValidationError(f"{p.name} 须为自包含、月心纬度、东经为正、参考半径 1737400 米的月球形状面")
    return dict(label=str(p),path=str(p),name=p.name,kind="radius_cube",attrs=attrs(p.stat()),size=p.stat().st_size)


LOLA128 = "ldem_128ppd_Mar2011_clon180_radius_pad.cub"


def local_lola(data):
    """Recognise the local global radius grid, never a user-entered path or a height TIFF."""
    try:
        terrain=surface("$base/dems/"+LOLA128,data)
        path=Path(terrain["path"])
        with path.open("rb") as f:
            entries=parse_label(f)[0]
        def value(key,*groups):
            return _value(entries,key,("ISISCUBE",*groups))
        # This is the padded ISIS global grid. In particular a signed height
        # file in metres is unsafe even if its map projection is identical.
        if (value("PRODUCTID","ARCHIVE")=="LDEM_128" and value("INSTRUMENTID","ARCHIVE")=="LOLA"
                and value("PROJECTIONNAME","MAPPING")=="SimpleCylindrical"
                and value("SAMPLES","CORE","DIMENSIONS")=="46082"
                and value("LINES","CORE","DIMENSIONS")=="23042"
                and value("BANDS","CORE","DIMENSIONS")=="1"
                and value("TYPE","CORE","PIXELS")=="SignedWord"
                and float(value("BASE","CORE","PIXELS"))==1737400.
                and float(value("MULTIPLIER","CORE","PIXELS"))==.5
                and terrain["size"]>=46082*23042*2
                and attrs(path.stat())==terrain["attrs"]):
            return terrain
    except (OSError,ValueError,TypeError,ValidationError):
        pass
    raise ValidationError("本机 LOLA 全球地形缺失或格式不符。请核对 ISISDATA 中的 LDEM_128 半径文件，或改回相机原有形状面")


def private_copy(source, dest, poll):
    """Write a fresh inode. Check the content as it is copied, not after UPDATE."""
    path=check_source(source)
    h=hashlib.sha256()
    with path.open("rb") as src, dest.open("xb") as dst:
        os.fchmod(dst.fileno(),0o600)
        while block:=src.read(4*1024**2):
            poll()
            h.update(block)
            dst.write(block)
        dst.flush()
        os.fsync(dst.fileno())
    check_source(source)
    if h.hexdigest()!=source["sha256"]:
        raise ValidationError(f"{path.name} 与建网时的底片摘要不符，请重新核验并构网")
    require_private(dest)


def require_private(path):
    if (path.resolve()!=path or not path.is_file() or path.stat().st_nlink!=1
            or not re.fullmatch(r"scene-\d+\.cub",path.name)):
        raise ValidationError("相机副本未通过独立性检查，已停止写入")


class Runtime:
    def __init__(self,work,config,poll=lambda:None):
        self.work=work.resolve()
        self.prefix=Path(config["prefix"])
        self.config=config
        self.poll=poll
        self.env=child_environment(self.prefix,config["data"])
        self.env.update(HOME=str(self.work),TMPDIR=str(self.work),XDG_CACHE_HOME=str(self.work),
                        GDAL_PAM_ENABLED="NO",PROJ_NETWORK="OFF",GDAL_NUM_THREADS="1",LC_ALL="C.UTF-8")
        self.bridge=self.work/"native_camera"

    def verify(self):
        if (self.config["bridge_sha256"]!=hashlib.sha256(SOURCE.read_bytes()).hexdigest()
                or any(attrs(Path(f["path"]).stat())!=f["attrs"] for f in self.config["files"])):
            raise ValidationError("科学工具版本已变化，请重新检查运行方案")

    def run(self,args,tag,*,cwd=None,stdin=None,timeout=600,limit=1024**2,pass_fds=()):
        self.poll()
        folder=cwd or self.work
        out,err=folder/(tag+".log"),folder/(tag+".err")
        with out.open("wb") as stdout,err.open("wb") as stderr,isis_scratch(self.env,self.work) as env:
            job=subprocess.Popen(args,cwd=folder,env=env,pass_fds=pass_fds,start_new_session=True,stdout=stdout,stderr=stderr,
                                 stdin=stdin if stdin is not None else subprocess.DEVNULL)
            start=time.monotonic()
            try:
                while job.poll() is None:
                    self.poll()
                    if time.monotonic()-start>timeout:
                        raise ValidationError(f"{tag} 超过 {timeout} 秒，请减少工作范围或检查本机环境")
                    try:
                        job.wait(timeout=.15)
                    except subprocess.TimeoutExpired:
                        pass
            finally:
                if job.poll() is None:
                    try:
                        os.killpg(job.pid,signal.SIGTERM)
                        job.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        os.killpg(job.pid,signal.SIGKILL)
                        job.wait()
                    except ProcessLookupError:
                        job.wait()
        self.poll()
        if job.returncode:
            pieces=[]
            for p in (out,err):
                with p.open("rb") as f:
                    f.seek(max(0,p.stat().st_size-1800))
                    pieces.append(f.read().decode("utf8","replace").strip())
            raise ValidationError(f"{tag} 执行失败 · "+(" ".join(pieces)[-1500:] or f"退出状态 {job.returncode}"))
        if out.stat().st_size>limit:
            raise ValidationError(f"{tag} 返回结果过大，请缩小范围")
        return out.read_text(encoding="utf8",errors="replace")

    def build(self):
        self.verify()
        root=self.prefix
        self.run([self.config["compiler"],"-O2","-std=c++17","-fPIC",
                  *["-I"+str(root/"include"/d) for d in INCLUDES],str(SOURCE),
                  "-L"+str(root/"lib"),"-Wl,-rpath,"+str(root/"lib"),"-lisis","-lcore","-lQt6Core",
                  "-o",str(self.bridge)],"build",timeout=150)

    def tool(self,folder,name,args,tag=None):
        return self.run([str(self.prefix/"bin"/name),*args],tag or name,cwd=folder,timeout=3600,limit=8*1024**2)

    def change_surface(self,path,shape):
        require_private(path)
        self.run([str(self.bridge),path.name,"shape",shape["label"]],"set-"+path.stem,cwd=path.parent)
        require_private(path)

    def serial(self,path):
        sn=self.tool(path.parent,"getsn",["from="+path.name],"serial-"+path.stem).strip()
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_./:+-]{1,190}",sn) or sn.upper()=="UNKNOWN":
            raise ValidationError(f"{path.name} 缺少可核对的 ISIS 序列号")
        return sn

    def query(self,path,points,tag,mode="image",*,read_only=False,translation=None):
        if mode not in ("image","ground","xyz","checked_xyz"):
            raise ValidationError("无效相机坐标类型")
        args=[mode]
        if translation is not None:
            if mode!="image" or len(translation)!=3 or not all(map(math.isfinite,translation)):
                raise ValidationError("改正相机需 3 个有限的月固平移分量")
            args=["translated",*map(str,translation)]
        cwd=self.work if read_only else path.parent
        name=str(path.absolute()) if read_only else path.name
        with (cwd/(tag+".in")).open("w+b") as f:
            for p in points:
                if len(p)!=(3 if mode in ("xyz","checked_xyz") else 2) or not all(map(math.isfinite,p)):
                    raise ValidationError("相机量测缺少必要坐标")
                f.write((" ".join(map(str,p))+(" 0" if len(p)==2 else "")+"\n").encode())
            f.seek(0)
            # ISIS reopens camera tables by name. Pin one short read-only alias
            # per batch when the absolute name cannot be used literally.
            source=(probe_workspace(Path(name),{},None) if read_only and not _direct_path(name)
                    else nullcontext((None,name,())))
            with source as (_,cube,fds):
                out=self.run([str(self.bridge),str(cube),*args],tag,cwd=cwd,stdin=f,limit=64*1024**2,pass_fds=fds)
        rows=[]
        for line in out.splitlines():
            if line=="-":
                rows.append(None)
                continue
            v=list(map(float,line.split()))
            if len(v)!=(2 if mode=="xyz" else 4 if mode=="checked_xyz" else 12) or not all(map(math.isfinite,v)):
                raise ValidationError(f"{path.name} 相机回读坐标不完整或非有限值")
            rows.append(v)
        if len(rows)!=len(points):
            raise ValidationError(f"{path.name} 相机回读未返回所有点的状态")
        return rows

def pointing_hash(path):
    """Read back the actual embedded pointing table, independently of label history."""
    with path.open("rb") as stream:
        entries=parse_label(stream)[0]
        active=False
        fields={}
        for e in entries:
            if e["path"]!=["TABLE"]:
                continue
            if e["key"]=="NAME":
                active=e["value"].strip('"').upper()=="INSTRUMENTPOINTING"
            elif active and e["key"] in ("STARTBYTE","BYTES"):
                fields[e["key"]]=int(e["value"])
        size=fields.get("BYTES",0)
        start=fields.get("STARTBYTE",0)-1
        if not 0<size<=128*1024**2 or start<0 or start+size>path.stat().st_size:
            raise ValidationError(f"{path.name} 指向表位置或大小异常")
        stream.seek(start)
        payload=stream.read(size)
        if len(payload)!=size:
            raise ValidationError(f"{path.name} 相机表不完整")
    return hashlib.sha256(payload).hexdigest()
