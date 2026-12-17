"""ASP 参数表。只有工作台明确适配的字段可以进入命令行，文档选项仅用于查阅。"""
import math
import re
from .domain import ValidationError


def command(title, brief, parameters, *, description="", examples=(), category="摄影测量", **extra):
    names = [p["name"] for p in parameters]
    if len(names) != len(set(names)):
        raise ValueError(title+" 的参数重名")
    return dict(engine="ASP", title=title, brief=brief, description=description,
                parameters=list(parameters), examples=list(examples), category=category, **extra)


def opt(name, flag, kind, brief, *, group="处理参数", description="", default="", preset="",
        required=False, mode="value", options=(), multiple=False, **extra):
    labels = options if isinstance(options, dict) else {}
    return dict(name=name, flag=flag, type=kind, brief=brief, description=description,
                group=group, mode=mode, required=required, multiple=multiple,
                default=str(default), preset=str(preset), options=list(options),
                option_details=[dict(value=k, brief=v) for k,v in labels.items()], **extra)


def inp(name, brief, *, suffixes=(), multiple=False, required=True, flag="", group="输入与输出", **extra):
    return opt(name, flag, "filename", brief, group=group, mode="input", required=required,
               multiple=multiple, suffixes=list(suffixes), **extra)


def out(name, brief, *, prefix=False, required=True, flag="", group="输入与输出", suffixes=(), **extra):
    return opt(name, flag, "filename", brief, group=group, mode="output", required=required,
               prefix=prefix, suffixes=list(suffixes), **extra)


def flags(definition, values, skip=()):
    """按预定义的选项顺序生成 argv，位置参数由具体命令插入。"""
    args = []
    for p in definition["parameters"]:
        name = p["name"]
        if not p["flag"] or name in skip or name not in values:
            continue
        value = values[name]
        if p["type"] == "boolean":
            if value == "true":
                args.append(p["flag"])
            continue
        args.append(p["flag"])
        if p["type"] in ("integers","doubles"):
            args.extend(value.split())
        elif isinstance(value, list):
            args.extend(value)
        else:
            args.append(value)
    return args


_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
_PROJECTIONS = {"eqc","stere","ortho","sinu","tmerc","laea","aea","merc"}
_SPHERE = {"R","a","b"}


def _projection(value):
    if re.fullmatch(r"EPSG:[1-9][0-9]{2,6}",value,re.I):
        return value.upper()
    fields = {}
    for token in value.split():
        key, sep, arg = token[1:].partition("=")
        if not token.startswith("+") or key in fields:
            raise ValidationError("投影必须是 EPSG 编号或月球 PROJ 参数组，参数不能重复")
        if ((key == "no_defs" and not sep) or (key == "units" and arg == "m")
                or (key == "type" and arg == "crs")):
            fields[key] = arg
        elif key == "proj" and arg in _PROJECTIONS:
            fields[key] = arg
        elif (key in _SPHERE | {"lat_0","lat_ts","lon_0","lat_1","lat_2","x_0","y_0","k","k_0"}
              and _NUMBER.fullmatch(arg) and math.isfinite(float(arg))):
            number = float(arg)
            if (key in _SPHERE and number != 1737400 or key.startswith("lat") and abs(number)>90
                    or key=="lon_0" and abs(number)>360 or key in ("k","k_0") and number<=0):
                raise ValidationError("月球投影半径须为 1737400 米，请检查纬度、经度和比例")
            fields[key] = number
        else:
            raise ValidationError("投影中含有未支持的选项或无效值 "+key)
    if "proj" not in fields or (fields.keys() & _SPHERE) not in ({"R"},{"a","b"}):
        raise ValidationError("月球投影需要 +proj 和 +R=1737400 或等长的 +a、+b")
    return " ".join(value.split())


def _scalar(p, value):
    # 文件引用、数值范围和奇数约束沿用命令库的统一校验。
    from .command_library import _value
    kind, name = p["type"], p["name"]
    if p["mode"] in ("input","output"):
        result = _value(p, value)
        if isinstance(result, list):
            if len(result) < p.get("min_items",1) or len(result) > p.get("max_items",256):
                raise ValidationError(f"{name} 请选取 {p.get('min_items',1)} 至 {p.get('max_items',256)} 个文件")
            if len(set(result)) != len(result):
                raise ValidationError(name+" 不可重复选择同一个文件")
        return result
    if not isinstance(value,str) or len(value)>2048 or not value.isprintable() or not value.strip():
        raise ValidationError(name+" 需要有效的参数值")
    value = value.strip()
    if p["mode"]=="run":
        if not re.fullmatch("[a-f0-9]{32}",value):
            raise ValidationError("请选择当前任务的命令运行记录")
        return value
    if kind in ("integer","double","boolean"):
        return _value(p,value)
    if kind in ("integers","doubles"):
        parts = value.replace(","," ").replace("，"," ").split()
        if len(parts)!=p["count"]:
            raise ValidationError(f"{name} 需要 {p['count']} 个以空格分隔的数值")
        field = {**p,"type":kind[:-1]}
        return " ".join(_value(field,v) for v in parts)
    if kind=="srs":
        return _projection(value)
    if kind=="string":
        for choice in p["options"]:
            if choice.casefold()==value.casefold():
                return choice
    raise ValidationError(name+" 请从给定选项中选择")


def validate(definition, params, *, partial=False):
    fields = {p["name"]:p for p in definition["parameters"] if not p.get("blocked")}
    if not isinstance(params,dict) or set(params)-fields.keys():
        raise ValidationError("包含未知或仅供查阅的 ASP 参数")
    result = {}
    for name, field in fields.items():
        value = params.get(name,"")
        if value=="" or field.get("multiple") and value==[]:
            if partial:
                continue
            value = field.get("preset","")
            if not value:
                if field["required"]:
                    raise ValidationError("缺少必填参数 "+name)
                continue
        result[name] = _scalar(field,value)
    if result.get("LEFT") and result.get("LEFT")==result.get("RIGHT"):
        raise ValidationError("左右影像需要选择不同的文件")
    return result
