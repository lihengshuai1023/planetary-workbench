"""用户在桌面显式选择 SHP 后，有界发现同目录同名配套文件。"""
from pathlib import Path

from .domain import ValidationError


def expand_region_files(paths):
    paths=[Path(p) for p in paths]
    shapes=[p for p in paths if p.suffix.lower()=='.shp']
    if not shapes:return [str(p) for p in paths]
    if len(shapes)!=1:raise ValidationError('一次只能导入一个 SHP 数据集；请选择一份 .shp 或单套 ZIP')
    source=shapes[0];allowed={'.shp','.shx','.dbf','.prj','.cpg'}
    for p in paths:
        if p.parent!=source.parent or p.stem.casefold()!=source.stem.casefold() or p.suffix.lower() not in allowed|{'.sbn','.sbx'}:
            raise ValidationError('请选择同一目录中的一套 SHP 文件，不要混入其他数据集或格式')
    found={}
    for i,p in enumerate(source.parent.iterdir()):
        if i>=4096:raise ValidationError('该目录条目超过 4096，请将所需 SHP 配套文件放入较小目录或打包单套 ZIP')
        suffix=p.suffix.lower()
        if p.stem.casefold()!=source.stem.casefold() or suffix not in allowed:continue
        if suffix in found:raise ValidationError('同名配套文件存在大小写重复，无法确认来源：'+suffix)
        if not p.is_file():raise ValidationError('配套路径不是普通文件：'+p.name)
        found[suffix]=p
    missing={'.shp','.shx','.dbf','.prj'}-found.keys()
    if missing:raise ValidationError('缺少同名配套文件：'+', '.join(sorted(missing))+'；请选择包含完整配套的目录或 ZIP')
    sizes=[p.stat().st_size for p in found.values()]
    if sum(sizes)>4*1024**2 or max(sizes)>2*1024**2:raise ValidationError('该数据集超过研究区导入上限（总计 4 MiB、单件 2 MiB）；完整观测足迹目录需先选出研究区要素')
    return [str(found[suffix]) for suffix in ('.shp','.shx','.dbf','.prj','.cpg') if suffix in found]
