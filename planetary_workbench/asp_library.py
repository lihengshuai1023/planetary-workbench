"""ASP 命令的注册、环境匹配和本机参数说明。查阅时不执行程序。"""
from copy import deepcopy
import os
from pathlib import Path

from . import asp_raster, asp_lunar, asp_photogrammetry
from .domain import ValidationError
from .asp_schema import opt
from .asp_help import add_options
from .asp_titles import REFERENCES

_MODULES = (asp_raster, asp_lunar, asp_photogrammetry)
_ADAPTERS = {name:module for module in _MODULES for name in module.COMMANDS}
_ADAPTERS["parallel_bundle_adjust"] = asp_photogrammetry
_BUNDLE = deepcopy(asp_photogrammetry.COMMANDS["bundle_adjust"])
_BUNDLE.update(title="并行区域网平差",brief="在本机分进程计算多景影像统计与同名点，随后联合优化相机。",
               examples=["parallel_bundle_adjust -t isis left.cub right.cub -o ba --processes 2 --threads 2"])
_BUNDLE["parameters"].append(opt("PROCESSES","--processes","integer","本机并行进程数",
                                 preset="2",minimum=1,maximum=64,group="计算与存储"))
_PRIOR_CAMERAS = {"stereo","parallel_stereo","mapproject","mapproject_single","sfs"}
BUNDLES = ("bundle_adjust","parallel_bundle_adjust")

def _spec(name):
    return _BUNDLE if name=="parallel_bundle_adjust" else _ADAPTERS[name].COMMANDS[name]

_PANELS = {name:"production-panel" for name in
           ("bundle_adjust","stereo","parallel_stereo","mapproject_single","mapproject","point2dem")}
_PANELS["cam_test"] = "input-panel"
_STAGES = ("python","stereo_parse","stereo_pprc","stereo_corr","stereo_rfne","stereo_fltr","stereo_tri")
_NEEDS = {
    "parallel_bundle_adjust": ("python","parallel","bundle_adjust"),
    "stereo": _STAGES,
    "parallel_stereo": (*_STAGES, "parallel","stereo_blend","gdal_translate"),
    "mapproject": ("python","mapproject_single","parallel","gdalinfo","gdal_translate","gdalbuildvrt"),
}


def binaries(name):
    return (name, *_NEEDS.get(name,()))


def _available(prefix, name):
    if not prefix:
        return False
    path = Path(prefix)/"bin"/name
    try:
        return path.is_file() and os.access(path,os.X_OK) and path.resolve().is_relative_to(Path(prefix).resolve())
    except (OSError,RuntimeError):
        return False


def _summary(prefix, name, entry):
    missing = [v for v in binaries(name) if not _available(prefix,v)]
    reason = entry.get("reason") or ("请先在「基础配置」中接入 ASP" if not prefix else
              "当前科研环境缺少 " + "、".join(missing) if missing else "")
    return dict(name=name,engine="ASP",title=entry["title"],brief=entry["brief"],category=entry["category"],
                panel=_PANELS.get(name),runnable=not reason,reason=reason)


def commands(prefix):
    items = [_summary(prefix,name,_spec(name)) for name in sorted(_ADAPTERS)]
    items.extend(_reference(name) for name in sorted(REFERENCES) if _available(prefix,name))
    return items


def _reference(name):
    title,brief,reason,_ = REFERENCES[name]
    return dict(name=name, engine="ASP", title=title, brief=brief, category="其他 ASP 工具",
                runnable=False, reason=reason)


def recognizes(name):
    return isinstance(name,str) and (name in _ADAPTERS or name in REFERENCES)


def detail(prefix, name):
    if not recognizes(name):
        raise ValidationError("未知的 ASP 命令")
    if name in REFERENCES:
        usage = REFERENCES[name][3]
        entry = dict(_reference(name), description=usage, parameters=[], examples=[])
        add_options(prefix,entry)
        if not entry["parameters"]:
            entry["parameters"] = [opt("用法","","string",usage,group="程序调用",blocked="本机未提供独立参数表。")]
        return entry
    entry = deepcopy(_spec(name))
    if name in _PRIOR_CAMERAS:
        entry["parameters"].append(opt("ADJUSTMENTS","--bundle-adjust-prefix","string",
            "可选同一任务的平差结果，按所选影像匹配相机修正",mode="run",group="输入与输出",
            description="请选择平差时使用的原始相机 CUB。工作台会核对影像与修正文件，按当前选择顺序自动复制。"))
    entry.update(_summary(prefix,name,entry))
    add_options(prefix,entry)
    return entry


def compile_args(name, values):
    if name not in _ADAPTERS or _spec(name).get("reason"):
        raise ValidationError("该 ASP 命令仅供查询")
    if name=="parallel_bundle_adjust":
        args,outputs=asp_photogrammetry.compile_args("bundle_adjust",values)
        return ["--processes",values["PROCESSES"],*args],outputs
    args,outputs = _ADAPTERS[name].compile_args(name, values)
    if "ADJUSTMENTS" in values:
        if values.get("CORRELATOR_MODE")=="true":
            raise ValidationError("仅计算视差时不能使用相机平差修正")
        args = ["--bundle-adjust-prefix","adjusted",*args]
    return args,outputs
