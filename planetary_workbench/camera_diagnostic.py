"""显式只读中心点相机诊断；不 spiceinit，不修改或复制生产 CUB。"""
import io
import math
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import uuid
from contextlib import contextmanager
from pathlib import Path

from .dependencies import child_environment
from .domain import ValidationError
from .labels import read_pvl_label,parse_label
from .store import now


def parse_point(raw,samples,lines,expected=None,*,source=None,moon=False):
    # campt writes a PVL group, often without a document-level End keyword.
    # The label parser still requires every group/collection to be closed.
    # 中文路径可能出现在 Filename 中。只对报告做可逆转义，保留原始 PVL，
    # 不放宽 ISIS 文件标签对 ASCII 数字和字段名的要求。
    def escaped(value):
        return value.replace("\\","\\\\").encode("ascii","backslashreplace").decode("ascii")
    stream=io.BytesIO((escaped(raw)+'\nEnd\n').encode('ascii'))
    entries,_,_=parse_label(stream)
    if stream.read().strip() not in (b"",b"End") or len(re.findall(r"(?im)^[ \t]*End_Group\b",raw))!=1:
        raise ValidationError("相机报告包含多组结果或多余内容")
    names=[e["value"] for e in entries if e["path"]==["GROUNDPOINT"] and e["key"]=="FILENAME"]
    if len(names)>1:
        raise ValidationError("相机报告中的影像路径不唯一")
    if source is not None and names:
        # 不访问报告指定的文件。兼容未写路径、仅文件名、绝对路径及软链接的真实路径。
        given=names[0]
        if given[:1] in ("'",'"') and given[0]==given[-1]:
            given=re.sub(r"-\r?\n[ \t]*","",given[1:-1])
        path=Path(source)
        if (Path(given) not in {Path(escaped(str(path))),Path(escaped(path.name))}
                and Path(given)!=Path(escaped(str(path.resolve())))):
            raise ValidationError("相机报告中的影像路径与所选 CUB 不一致")
    errors=[e['value'] for e in entries if e['path']==['GROUNDPOINT'] and e['key']=='ERROR']
    if len(errors)>1 or expected is not None and len(errors)!=1:
        raise ValidationError('相机采样报告缺少唯一的点状态')
    if errors and errors[0].strip('"').upper()!='NULL':
        raise ValidationError('该采样点计算失败 '+errors[0][:350])
    def number(key,unit=None):
        items=[e['value'] for e in entries if e['path']==['GROUNDPOINT'] and e['key']==key]
        if len(items)!=1:raise ValidationError('相机报告缺少唯一字段 '+key)
        match=re.fullmatch(r'([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?)\s*(?:<([^>]+)>)?',items[0])
        if not match:raise ValidationError('相机报告字段不是有限数值：'+key)
        value=float(match[1])
        if not math.isfinite(value):raise ValidationError('相机报告含非有限数值')
        if unit and (match[2] or '').strip().lower() not in unit:raise ValidationError('相机报告字段单位不符：'+key)
        return value
    pixels={'','pixel','pixels','px'}
    degrees={'degree','degrees','deg'}
    resolution={'meters/pixel','metres/pixel','m/pixel','meters/pix','metres/pix','m/pix','m/px'}
    point={'sample':number('SAMPLE',pixels),'line':number('LINE',pixels),
           'latitude':number('PLANETOCENTRICLATITUDE',degrees),
           'longitude':number('POSITIVEEAST180LONGITUDE',degrees),
           'sample_resolution_m':number('SAMPLERESOLUTION',resolution),
           'line_resolution_m':number('LINERESOLUTION',resolution),
           'local_radius_m':number('LOCALRADIUS',{'meters','metres','m'})}
    if not (1<=point['sample']<=samples and 1<=point['line']<=lines and -90<=point['latitude']<=90 and -180<=point['longitude']<=180 and
            point['sample_resolution_m']>0 and point['line_resolution_m']>0 and point['local_radius_m']>0):raise ValidationError('相机点数值超出有效范围')
    if moon and abs(point["local_radius_m"]-1737400)>25000:
        # 与生产相机步骤对月球标签的现有核验一致，通用中心点仍支持其它天体。
        raise ValidationError("相机点的局部半径不符合月球范围")
    sample,line=expected if expected is not None else ((samples+1)/2,(lines+1)/2)
    if abs(point['sample']-sample)>1e-5 or abs(point['line']-line)>1e-5:
        raise ValidationError('相机报告与请求的影像坐标不符')
    return point


def prepare_cube(path,prefix):
    path=Path(path)
    if path.suffix.lower()!='.cub' or not path.is_absolute():raise ValidationError('相机诊断仅支持本地 ISIS CUB')
    if '+' in path.name or any(c in str(path) for c in ('\n','\r','\x00')):raise ValidationError('CUB 路径含 ISIS 属性分隔符或控制字符，不能无歧义诊断')
    label=read_pvl_label(path)
    if label['format']!='isis_pvl' or not label['attached']:raise ValidationError('相机诊断当前只支持内嵌标签 ISIS CUB')
    fields=label['fields'];samples=fields.get('samples');lines=fields.get('lines')
    if not all(type(v) is int and 1<=v<2**31 for v in (samples,lines)):
        raise ValidationError('尚未获得有效 CUB 尺寸，不能核对相机')
    if not prefix:raise ValidationError('请先接入 ISIS 处理环境')
    tool=Path(prefix)/'bin/campt'
    if not tool.is_file() or not os.access(tool,os.X_OK):raise ValidationError('处理环境缺少 campt，可通过「基础配置」补充隔离处理环境')
    return path,label,tool


def _direct_path(path):
    return re.fullmatch(r"[A-Za-z0-9_./-]+", str(path))


@contextmanager
def isis_scratch(env, work):
    """为本次调用映射工作区或已配置的数据目录，原盘、权限和工作区租约不变。"""
    data = env.get("ISISDATA")
    if _direct_path(work) and (not data or _direct_path(data)):
        yield env
        return
    # shadowcamcal 会在 TMPDIR 中重开中间 CUB。即使 from/to 为相对名，
    # 部分 ISIS 版本仍会丢失中文或把加号解释成 CUB 属性。目录别名
    # 不包含任何影像，即使子程序切换工作目录也始终指向同一处。
    work = Path(work)
    root = None if _direct_path(tempfile.gettempdir()) else "/tmp"
    with tempfile.TemporaryDirectory(prefix="planetary-isis-", dir=root) as temp:
        alias = Path(temp) / "job"
        try:
            info = work.lstat()
            if not work.is_absolute() or not stat.S_ISDIR(info.st_mode):
                raise ValidationError("ISIS 临时工作区无效，请重新检查任务")
            alias.symlink_to(work, target_is_directory=True)
            if not os.path.samestat(info, alias.stat()):
                raise ValidationError("ISIS 临时工作区已变化，请重新检查任务")
        except OSError as exc:
            raise ValidationError("无法为 ISIS 建立临时路径，请检查临时目录的权限和可用空间") from exc
        scoped = env.copy()
        for key in ("HOME", "TMPDIR", "XDG_CACHE_HOME", "XDG_CONFIG_HOME",
                    "SPICEQL_CACHE_DIR", "ISISDATA", "SPICEROOT"):
            if env.get(key):
                path = Path(env[key])
                if path.is_relative_to(work) and ".." not in path.parts:
                    scoped[key] = str(alias / path.relative_to(work))
        # 外部 ISISDATA 可能也在中文目录中。内部的按景覆盖目录已随工作区映射。
        if data and not _direct_path(scoped["ISISDATA"]) and Path(data).is_absolute():
            external = Path(temp) / "data"
            try:
                source = Path(data)
                info = source.stat()
                external.symlink_to(source, target_is_directory=True)
                if not stat.S_ISDIR(info.st_mode) or not os.path.samestat(info, external.stat()):
                    raise ValidationError("ISISDATA 目录已变化，请重新检查配置")
            except OSError as exc:
                raise ValidationError("无法访问配置的 ISISDATA 目录，请检查基础配置") from exc
            scoped["ISISDATA"] = str(external)
            if env.get("SPICEROOT") == data:
                scoped["SPICEROOT"] = str(external)
        yield scoped


@contextmanager
def probe_workspace(cube,report,lock_fd):
    """为只读检查提供短路径。部分 ISIS 版本重开相机表时会丢失中文。"""
    fds=() if lock_fd is None else (lock_fd,)
    root=None if _direct_path(tempfile.gettempdir()) else "/tmp"
    with tempfile.TemporaryDirectory(prefix="planetary-camera-",dir=root) as scratch:
        if _direct_path(cube):
            yield scratch,cube,fds
            return
        # 仅在本次私有目录内建别名。固定已经检查过的普通文件，两个工具
        # 继承同一个只读描述符，不复制大型 CUB，也不接受用户提供的链接。
        alias=Path(scratch)/"image.cub"
        fd=os.open(cube,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        try:
            info=os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or not os.path.samestat(info,cube.lstat()):
                raise ValidationError("相机输入已变化，请重新检查所选 CUB")
            alias.symlink_to(f"/proc/self/fd/{fd}")
            if not alias.is_file() or not os.path.samestat(info,alias.stat()):
                raise ValidationError("无法建立临时只读路径，请检查 /proc 或改用英文目录与文件名")
            report["probe_input"]={"path":str(alias),"scope":"本次检查的临时只读别名，原始路径见 input_path"}
            yield scratch,alias,(*fds,fd)
        finally:
            os.close(fd)


def isolated_environment(prefix,data,scratch,report):
    env=child_environment(prefix,data)
    env.update(HOME=scratch,TMPDIR=scratch,PYTHONDONTWRITEBYTECODE='1',GDAL_PAM_ENABLED='NO',PROJ_NETWORK='OFF')
    cache=Path(scratch)/'spiceql-cache';cache.mkdir()
    env['SPICEQL_CACHE_DIR']=str(cache)
    if data:
        env['SPICEROOT']=str(data)
        seed=next((p for p in (Path(data)/'base/spiceqldb.hdf',Path(data)/'spiceqldb.hdf') if p.is_file()),None)
        if seed:
            if seed.stat().st_size>16*1024**2:raise ValidationError('SpiceQL 索引超过隔离复制限制，未运行诊断')
            shutil.copyfile(seed,cache/'spiceqldb.hdf')
            report['spiceql_cache_seed']={'source':str(seed),'bytes':seed.stat().st_size,'scope':'临时独立副本，未写入原缓存'}
    return env


def check_tool(tool,before):
    after=tool.stat()
    if any(getattr(before,k)!=getattr(after,k) for k in ("st_dev","st_ino","st_size","st_mtime_ns")):
        raise ValidationError("相机工具在检查期间发生变化，请重新检查")


def diagnose(path,prefix,data,lock_fd=None):
    path,label,tool=prepare_cube(path,prefix)
    fields=label['fields'];samples=fields['samples'];lines=fields['lines']
    stat=tool.stat()
    moon=str(fields.get('target') or '').upper()=='MOON'
    report={'id':str(uuid.uuid4()),'checked_at':now(),'status':'failed','scope':'image_center_single_point','tool_path':str(tool),
            'tool_signature':f'{stat.st_size}:{stat.st_mtime_ns}','isisdata':data,'label_sha256':label['sha256'],
            'label_fields':fields,'raw_pvl':None,'point':None,'error':None,
            'notice':'只读计算中心点几何，可能读取该像元；不初始化/写回相机，不验证全景时空覆盖、定标、平差或绝对定位精度。'}
    report["input_path"]=str(path)
    with (probe_workspace(path,report,lock_fd) as (scratch,source,fds), tempfile.TemporaryFile() as log,
          isis_scratch(isolated_environment(prefix,data,scratch,report),scratch) as env):
        output=Path(scratch)/'point.pvl'
        args=[sys.executable,'-B',str(Path(__file__).with_name('camera_probe.py')),'--prefix',str(prefix),'--input',str(source),'--output',str(output),
              '--sample',str((samples+1)/2),'--line',str((lines+1)/2)]
        try:
            result=subprocess.run(args,cwd=scratch,env=env,stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,timeout=15,pass_fds=fds)
            log.seek(0,2);size=log.tell();log.seek(max(0,size-16384));text=log.read(16384).decode(errors='replace')
            if data and env["ISISDATA"] != str(data):
                text = text.replace(env["ISISDATA"] + "/", str(data).rstrip("/") + "/")
            report.update(exit_code=result.returncode,log_tail=text)
            if result.returncode:report['error']=text[-4000:] or 'campt 异常退出，未得到有效报告'
            elif not output.is_file() or output.stat().st_size>262144:report['error']='相机报告缺失或超过 256 KiB'
            else:
                raw=output.read_text(encoding='utf-8');report['raw_pvl']=raw
                check_tool(tool,stat)
                report['point']=parse_point(raw,samples,lines,source=source,moon=moon)
                report['status']='passed_single_point'
        except (OSError,UnicodeError,ValidationError,subprocess.TimeoutExpired) as exc:report['error']=str(exc)
    report['moon_target_declared']=moon
    if report['error']:report['missing_kernel']=missing_kernel_hint(report['error'],data)
    report['source_label']=label
    return report


def missing_kernel_hint(error,data):
    match=re.search(r'Spice file does not exist \[([^\]\r\n]+)\]',error)
    if not match:return None
    path=Path(match[1])
    if not data or not path.is_absolute() or '..' in path.parts:return {'supported':False,'detail':'未得到可验证的 ISISDATA 内缺项路径'}
    try:relative=path.resolve().relative_to(Path(data).resolve())
    except (ValueError,OSError):return {'supported':False,'detail':'缺项不在当前 ISISDATA 中，不能自动选择下载位置'}
    parts=relative.parts
    supported=len(parts)>=4 and parts[0] in ('base','kplo') and parts[1]=='kernels' and all(re.fullmatch(r'[A-Za-z0-9_.-]+',p) for p in parts) and path.suffix.lower() in ('.bsp','.bc','.tls','.tsc','.ti','.tf','.tpc','.bpc')
    return {'supported':supported,'group':parts[0] if parts else None,'relative_path':str(relative),
            'detail':'可在隔离目录重建此辅助数据组并重做中心点验证' if supported else '当前只支持 base/kplo 内明确 SPICE 缺项的自动补充；其他任务需单独适配，不应重装 ISIS'}
