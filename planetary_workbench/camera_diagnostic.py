"""显式只读中心点相机诊断；不 spiceinit，不修改或复制生产 CUB。"""
import io
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

from .dependencies import child_environment
from .domain import ValidationError
from .labels import read_pvl_label,parse_label
from .store import now


def parse_point(raw,samples,lines,expected=None):
    # campt writes a PVL group, often without a document-level End keyword.
    # The label parser still requires every group/collection to be closed.
    entries,_,_=parse_label(io.BytesIO((raw+'\nEnd\n').encode('ascii')))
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
        if unit and (match[2] or '').lower() not in unit:raise ValidationError('相机报告字段单位不符：'+key)
        return value
    point={'sample':number('SAMPLE'),'line':number('LINE'),
           'latitude':number('PLANETOCENTRICLATITUDE',{'degree','degrees'}),
           'longitude':number('POSITIVEEAST180LONGITUDE',{'degree','degrees'}),
           'sample_resolution_m':number('SAMPLERESOLUTION',{'meters/pixel','metres/pixel','m/pixel'}),
           'line_resolution_m':number('LINERESOLUTION',{'meters/pixel','metres/pixel','m/pixel'}),
           'local_radius_m':number('LOCALRADIUS',{'meters','metres','m'})}
    if not (1<=point['sample']<=samples and 1<=point['line']<=lines and -90<=point['latitude']<=90 and -180<=point['longitude']<=180 and
            point['sample_resolution_m']>0 and point['line_resolution_m']>0 and point['local_radius_m']>0):raise ValidationError('相机点数值超出有效范围')
    sample,line=expected if expected is not None else ((samples+1)/2,(lines+1)/2)
    if abs(point['sample']-sample)>1e-5 or abs(point['line']-line)>1e-5:
        raise ValidationError('相机报告与请求的影像坐标不符')
    return point


def prepare_cube(path,prefix):
    path=Path(path)
    if path.suffix.lower()!='.cub' or not path.is_absolute():raise ValidationError('相机诊断仅支持本地 ISIS CUB')
    if any(c in str(path) for c in ('+','\n','\r','\x00')):raise ValidationError('CUB 路径含 ISIS 属性分隔符或控制字符，不能无歧义诊断')
    label=read_pvl_label(path)
    if label['format']!='isis_pvl' or not label['attached']:raise ValidationError('相机诊断当前只支持内嵌标签 ISIS CUB')
    fields=label['fields'];samples=fields.get('samples');lines=fields.get('lines')
    if not all(type(v) is int and 1<=v<2**31 for v in (samples,lines)):
        raise ValidationError('尚未获得有效 CUB 尺寸，不能核对相机')
    if not prefix:raise ValidationError('请先接入 ISIS 处理环境')
    tool=Path(prefix)/'bin/campt'
    if not tool.is_file() or not os.access(tool,os.X_OK):raise ValidationError('处理环境缺少 campt，可通过「基础配置」补充隔离处理环境')
    return path,label,tool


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


def diagnose(path,prefix,data,lock_fd=None):
    path,label,tool=prepare_cube(path,prefix)
    fields=label['fields'];samples=fields['samples'];lines=fields['lines']
    stat=tool.stat()
    report={'id':str(uuid.uuid4()),'checked_at':now(),'status':'failed','scope':'image_center_single_point','tool_path':str(tool),
            'tool_signature':f'{stat.st_size}:{stat.st_mtime_ns}','isisdata':data,'label_sha256':label['sha256'],
            'label_fields':fields,'raw_pvl':None,'point':None,'error':None,
            'notice':'只读计算中心点几何，可能读取该像元；不初始化/写回相机，不验证全景时空覆盖、定标、平差或绝对定位精度。'}
    with tempfile.TemporaryDirectory(prefix='planetary-camera-point-') as scratch,tempfile.TemporaryFile() as log:
        output=Path(scratch)/'point.pvl';env=isolated_environment(prefix,data,scratch,report)
        args=[sys.executable,'-B',str(Path(__file__).with_name('camera_probe.py')),'--prefix',str(prefix),'--input',str(path),'--output',str(output),
              '--sample',str((samples+1)/2),'--line',str((lines+1)/2)]
        try:
            result=subprocess.run(args,cwd=scratch,env=env,stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,timeout=15,pass_fds=() if lock_fd is None else (lock_fd,))
            log.seek(0,2);size=log.tell();log.seek(max(0,size-16384));text=log.read(16384).decode(errors='replace')
            report.update(exit_code=result.returncode,log_tail=text)
            if result.returncode:report['error']=text[-4000:] or 'campt 异常退出，未得到有效报告'
            elif not output.is_file() or output.stat().st_size>262144:report['error']='相机报告缺失或超过 256 KiB'
            else:
                raw=output.read_text(encoding='ascii');report['raw_pvl']=raw
                report['point']=parse_point(raw,samples,lines);report['status']='passed_single_point'
        except (OSError,UnicodeError,ValidationError,subprocess.TimeoutExpired) as exc:report['error']=str(exc)
    report['moon_target_declared']=fields.get('target','').upper()=='MOON'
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
