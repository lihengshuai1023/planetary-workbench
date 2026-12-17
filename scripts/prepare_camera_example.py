"""准备固定 ISIS 公共 MGS 小样例的独立内核缓存；不修改工作台/生产数据配置。"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from planetary_workbench.camera_diagnostic import diagnose
from planetary_workbench.dependencies import DependencyManager,child_environment
from planetary_workbench.isis_download import data_config
from planetary_workbench.auditstate import atomic_json

EXAMPLE_SHA='44a146adbc52ed7deeaa57703bdfb5f6fc6c63ef2e29932b8852b0f22c2d45df'
FILES=('kernels/ik/moc20.ti','kernels/sclk/MGS_SCLKSCET.00061.tsc','kernels/iak/mocAddendum004.ti','kernels/ck/mgs_sc_ab1.bc','kernels/spk/mgs_ab1.bsp')
MAX_BYTES=256*1024**2


def digest(path):
    with path.open('rb') as stream:return hashlib.file_digest(stream,'sha256').hexdigest()


def main():
    state=ROOT/'.state';report=DependencyManager(state).report();prefix=Path(report['selected_prefix'] or '')
    data=next(v['path'] for v in report['auxiliary'] if v['name']=='ISISDATA')
    if not data or not prefix.is_absolute():raise RuntimeError('需先接入 ISIS 环境及基础数据')
    original=Path(data)/'base/examples/ab102401.cub'
    if not original.is_file() or digest(original)!=EXAMPLE_SHA:raise RuntimeError('公共示例与固定版本摘要不符，未使用任意生产影像代替')
    cache=state/'cache/camera-example'
    if cache.is_symlink():raise RuntimeError('测试缓存根是符号链接，未写入')
    cache.mkdir(parents=True,exist_ok=True)
    isolated=cache/'isisdata'
    if isolated.is_symlink():raise RuntimeError('测试数据根是符号链接，未写入')
    isolated.mkdir(exist_ok=True)
    base=isolated/'base'
    if base.is_symlink():
        if base.resolve()!=(Path(data)/'base').resolve():raise RuntimeError('测试缓存已有不同基础目录，不覆盖')
    elif base.exists():raise RuntimeError('测试缓存 base 已存在，不覆盖')
    else:base.symlink_to((Path(data)/'base').resolve(),target_is_directory=True)
    config=data_config(prefix)
    if config is None:raise RuntimeError('ISIS 官方来源配置缺失')
    command=[str(prefix/'bin/rclone'),'--config',str(config),'--transfers=1','--checkers=1','--buffer-size=4M','--multi-thread-streams=1','--contimeout=10s','--timeout=30s','--retries=1','--low-level-retries=1']
    env=child_environment(prefix,isolated)
    sizes={}
    for name in FILES:
        result=subprocess.run(command+['size','mgs:'+name,'--json'],cwd=cache,env=env,capture_output=True,text=True,check=True,timeout=120)
        value=json.loads(result.stdout)
        if value.get('count')!=1 or type(value.get('bytes')) is not int or value['bytes']<=0:raise RuntimeError('远端不是固定的唯一非空文件：'+name)
        sizes[name]=value['bytes']
    total=sum(sizes.values())
    if total>MAX_BYTES or shutil.disk_usage(cache).free<total*1.1+128*1024**2:raise RuntimeError('独立样例超过 256 MiB 上限或磁盘预留不足')
    print('仅准备固定公共样例的 5 个内核，共',total,'字节；不切换任务环境',flush=True)
    records=[]
    for name,size in sizes.items():
        target=isolated/'mgs'/name
        if target.is_symlink() or not target.resolve().is_relative_to(cache.resolve()):raise RuntimeError('测试缓存目标指向外部，未下载')
        target.parent.mkdir(parents=True,exist_ok=True)
        subprocess.run(command+['copyto','mgs:'+name,str(target)],cwd=cache,env=env,check=True,timeout=300)
        if not target.is_file() or target.stat().st_size!=size:raise RuntimeError('公共样例内核体积不符：'+name)
        records.append({'remote':'mgs:'+name,'bytes':size,'sha256':digest(target)})
        print('已准备',name,size,flush=True)
    cube=cache/'example.cub'
    if cube.is_symlink() or (cube.exists() and (not cube.is_file() or digest(cube)!=EXAMPLE_SHA)):raise RuntimeError('测试缓存已有不同样例内容，不覆盖')
    if not cube.is_file():shutil.copyfile(original,cube)
    before=(cube.stat().st_mtime_ns,digest(cube))
    result=diagnose(cube,prefix,str(isolated))
    if (cube.stat().st_mtime_ns,digest(cube))!=before:raise RuntimeError('公共样例副本发生意外变化')
    atomic_json(cache/'manifest.json',{'purpose':'independent_public_isis_mgs_camera_example','source_example':str(original),'source_sha256':EXAMPLE_SHA,'files':records,'total_kernel_bytes':total,'isisdata':str(isolated),'notice':'只用于公共示例验证，不代表 ShadowCam 或全景科学质量。'})
    atomic_json(cache/'diagnostic.json',result)
    print('公共样例相机诊断',result['status'],result.get('point'),result.get('error'),flush=True)
    return 0 if result['status']=='passed_single_point' else 1


if __name__=='__main__':raise SystemExit(main())
