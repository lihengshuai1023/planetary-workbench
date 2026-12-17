"""使用已安装 ISIS 的固定来源配置；size 只传远端，精确修复只 copyto 一个文件。"""
import ast
import json
import os
import subprocess
from pathlib import Path

from .domain import ValidationError


def data_config(prefix):
    prefix=Path(prefix)
    for path in (prefix/'config/rclone.conf',prefix/'etc/isis/rclone.conf'):
        if path.is_file():return path
    return None


def rclone_base(prefix,group):
    if group not in ('base','kplo','lro'):raise ValidationError('不支持的辅助数据组')
    prefix=Path(prefix);config=data_config(prefix);tool=prefix/'bin/rclone'
    if config is None or not tool.is_file() or not os.access(tool,os.X_OK):raise ValidationError('处理环境缺少固定 rclone 工具或 ISIS 来源配置')
    return [str(tool),'--config',str(config),'--checkers=2','--transfers=2','--contimeout=10s','--timeout=30s','--retries=1','--low-level-retries=1']


def default_filters(prefix):
    source=Path(prefix)/'bin/downloadIsisData'
    if source.stat().st_size>131072:raise ValidationError('ISIS 下载脚本超过解析限制')
    try:
        tree=ast.parse(source.read_text())
        assignments=[n.value for n in tree.body if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='filter_list' for t in n.targets)]
        value=ast.literal_eval(assignments[0]) if len(assignments)==1 else None
    except (ValueError,SyntaxError,UnicodeError) as exc:raise ValidationError('无法安全读取 ISIS 默认下载过滤表') from exc
    if not isinstance(value,list) or len(value)>256 or any(not isinstance(v,str) or len(v)>1024 or not v.startswith(('+ ','- ')) or '\n' in v or '\x00' in v for v in value):
        raise ValidationError('ISIS 默认下载过滤表格式不支持，未猜测下载范围')
    return ['--filter='+rule for rule in value]


def remote_size(prefix,group,cwd,env,relative_file=None):
    source=group+(':'+relative_file if relative_file else ':')
    filters=[] if relative_file else default_filters(prefix)
    # rclone size 接受一个源路径，没有 copy 的目标目录参数。
    args=rclone_base(prefix,group)+['size',source,'--json']+filters
    try:result=subprocess.run(args,cwd=cwd,env=env,check=True,capture_output=True,text=True,timeout=120)
    except subprocess.CalledProcessError as exc:raise ValidationError('远端查询失败，未开始下载：'+str(exc.stderr or exc.stdout or exc)[-2000:]) from exc
    except subprocess.TimeoutExpired as exc:raise ValidationError('远端查询超时，未开始下载；可稍后重试') from exc
    if len(result.stdout)>65536:raise ValidationError('远端体积响应超过限制')
    try:
        value=json.loads(result.stdout);size=value['bytes'];count=value.get('count')
        if type(size) is not int or size<0 or (relative_file and (count!=1 or size<=0)):raise ValueError('远端不是唯一非空文件')
    except (ValueError,KeyError,TypeError):raise ValidationError('无法确认远端体积或具体缺项文件，未开始下载；不自动替换其他版本')
    return size


def download(prefix,group,destination,cwd,env,relative_file=None):
    root=Path(destination);target=root/group
    if relative_file:
        target=target/relative_file
        if not target.resolve().is_relative_to(root.resolve()):raise ValidationError('隔离下载目标越界')
        target.parent.mkdir(parents=True,exist_ok=True)
        args=rclone_base(prefix,group)+['copyto',group+':'+relative_file,str(target),'--progress']
    else:
        if not target.resolve().is_relative_to(root.resolve()):raise ValidationError('隔离数据组指向外部目录，未下载')
        args=rclone_base(prefix,group)+['copy',group+':',str(target),'--progress','--track-renames']+default_filters(prefix)
    subprocess.run(args,cwd=cwd,env=env,check=True)


def prepare_overlay(old,destination,relative):
    """仅缺项路径分支为新目录；其余源条目只读链接，不复制大数据。"""
    old=Path(old);destination=Path(destination);relative=Path(relative)
    if relative.is_absolute() or '..' in relative.parts:raise ValidationError('隔离缺项路径无效')
    current_old=old;current_new=destination
    for component in relative.parts:
        current_new.mkdir(parents=True,exist_ok=True)
        if not current_new.resolve().is_relative_to(destination.resolve()):raise ValidationError('隔离路径指向外部位置')
        if current_old.is_dir():
            entries=list(current_old.iterdir())
            if len(entries)>4096:raise ValidationError('辅助数据目录条目过多，未自动建立隔离链接')
            for entry in entries:
                target=current_new/entry.name
                if entry.name!=component and not target.exists() and not target.is_symlink():target.symlink_to(entry.resolve(),target_is_directory=entry.is_dir())
        current_old=current_old/component;current_new=current_new/component
