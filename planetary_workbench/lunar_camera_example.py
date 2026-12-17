"""固定官方 ShadowCam 裁剪样例的独立只读相机验收；不初始化相机。"""

import argparse
import hashlib
import json
import os
import tempfile
import urllib.request
from pathlib import Path

from .auditstate import atomic_json
from .camera_diagnostic import diagnose
from .diagnostics import diagnostic_slot
from .domain import ValidationError
from .labels import read_pvl_label

COMMIT = '96ff9a2776df9278cf8cc5ba71f1cbd1f080020d'
NAME = 'M013049982SE.2isis.cal.crop.cub'
URL = f'https://raw.githubusercontent.com/DOI-USGS/ISIS3/{COMMIT}/isis/tests/data/shadowcam/{NAME}'
SHA256 = '821ed4c44979dc901396bef82194f9a970511fe1d184182cb427e355e377c0fd'
BYTES = 80559
NOTICE = ('官方测试裁剪样例，仅 3072×1 像元；原标签声明欠曝光和损坏检测标志。'
          '只验证 ShadowCam 月球单点相机调用，不代表完整观测、辐射质量、SPICE 全景覆盖或 DEM/DOM 验收。')


def _directory(path):
    if path.is_symlink():raise ValidationError('样例缓存目录是符号链接，未写入')
    path.mkdir(exist_ok=True)


def _digest(path):
    with path.open('rb') as stream:return hashlib.file_digest(stream,'sha256').hexdigest()


def _source(cache):
    source=cache/NAME
    if source.is_symlink():raise ValidationError('样例文件是符号链接，未使用')
    if not source.exists():
        # Only this pinned public file may be fetched; no mission-wide downloads.
        with urllib.request.urlopen(URL,timeout=30) as response:
            if response.geturl()!=URL:raise ValidationError('样例来源发生重定向，未采用')
            content=response.read(BYTES+1)
        if len(content)!=BYTES or hashlib.sha256(content).hexdigest()!=SHA256:
            raise ValidationError('官方样例体积或固定 SHA-256 不符，未发布缓存')
        with tempfile.TemporaryDirectory(prefix='download-',dir=cache) as scratch:
            staged=Path(scratch)/NAME;staged.write_bytes(content);os.replace(staged,source)
    if not source.is_file() or source.stat().st_size!=BYTES or _digest(source)!=SHA256:
        raise ValidationError('已有样例与固定版本不符，未覆盖或运行')
    return source


def verify_example(prefix,isisdata,state_dir):
    prefix=Path(prefix);isisdata=Path(isisdata);state=Path(state_dir).absolute()
    if not prefix.is_absolute() or not isisdata.is_absolute():
        raise ValidationError('ISIS 环境和数据目录必须使用绝对路径')
    if not (prefix/'bin/campt').is_file() or not isisdata.is_dir():
        raise ValidationError('需先准备已有 ISIS 环境和辅助数据目录')
    _directory(state);_directory(state/'cache')
    cache=state/'cache/lunar-camera-example';_directory(cache)
    with diagnostic_slot(state) as fd:
        source=_source(cache)
        label=read_pvl_label(source);fields=label['fields']
        if (fields.get('target','').upper()!='MOON' or fields.get('instrument','').upper()!='SHADOWCAM'
                or fields.get('samples')!=3072 or fields.get('lines')!=1):
            raise ValidationError('固定样例的月球/仪器/尺寸声明不匹配')
        before=(source.stat().st_mtime_ns,_digest(source))
        result=diagnose(source,prefix,str(isisdata),lock_fd=fd)
        if before!=(source.stat().st_mtime_ns,_digest(source)):
            raise ValidationError('公共月球样例发生变化，不能认定只读验收通过')
        if result['status']=='passed_single_point' and not result.get('moon_target_declared'):
            raise ValidationError('相机报告没有月球目标声明')
        atomic_json(cache/'diagnostic.json',result)
        atomic_json(cache/'manifest.json',{
            'purpose':'independent_public_shadowcam_single_point',
            'source_url':URL,'source_commit':COMMIT,'source_path':str(source),
            'bytes':BYTES,'sha256':SHA256,'label_sha256':label['sha256'],
            'source_quality_flags':{'DQIUnderExposed':True,'DQICorruptionDetected':True},
            'input_unchanged':True,'diagnostic_id':result['id'],
            'diagnostic_status':result['status'],'quality_status':'not_evaluated',
            'notice':NOTICE})
        return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--prefix',required=True,type=Path)
    parser.add_argument('--isisdata',required=True,type=Path)
    parser.add_argument('--data-dir',type=Path,default=Path(__file__).resolve().parents[1]/'.state')
    args=parser.parse_args()
    try:result=verify_example(args.prefix,args.isisdata,args.data_dir)
    except (OSError,ValidationError) as exc:parser.exit(1,str(exc)+'\n')
    print(json.dumps({'status':result['status'],'point':result['point'],
                      'error':result['error'],'notice':NOTICE},ensure_ascii=False))
    return 0 if result['status']=='passed_single_point' else 1


if __name__=='__main__':raise SystemExit(main())
