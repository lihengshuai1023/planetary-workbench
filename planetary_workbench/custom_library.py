"""自定义程序的本机注册表与参数定义。查阅、导入和保存都不会启动程序。"""
import json
import os
from pathlib import Path
import re
import sys

from .asp_schema import opt
from .auditstate import fingerprint
from .catalog import EXTENSIONS
from .command_library import _LOCKED, _value
from .domain import ConflictError, ValidationError


_SPEC = {"id", "title", "brief", "program", "python", "prefix", "parameters", "stereo"}
_PARAM = {"name", "type", "brief", "flag", "required", "multiple", "preset", "minimum",
          "maximum", "options", "suffixes"}
_FILES = ("input", "file", "output")
_NUMERIC = ("integer", "double")
_PYTHON = re.compile(r"(?:python|pypy)(?:[0-9]+(?:\.[0-9]+)?)?[tdm]*")
_SHELLS = {"bash", "sh", "dash", "ash", "zsh", "fish", "ksh", "csh", "tcsh", "env"}


def _text(value, title, limit, *, optional=False, multiline=False):
    if (not isinstance(value, str) or len(value) > limit or (not optional and not value.strip())
            or not (value.replace("\n", " ").replace("\r", " ") if multiline else value).isprintable()):
        raise ValidationError(f"{title}需要有效文本，最多 {limit} 字")
    return value


def _path(value, title):
    _text(value, title, 4096)
    if not Path(value).is_absolute():
        raise ValidationError(title + "需填写本机绝对路径")
    return Path(value)


def _availability(program, python, prefix):
    # 保留用户选定的 venv/bin/python，解析后的系统解释器可能脱离虚拟环境。
    try:
        if prefix and not prefix.is_dir():
            return "找不到所选环境目录，请重新指定"
        if not program.is_file():
            return "找不到程序文件，请重新指定"
        if python:
            if program.suffix.lower() != ".py" or not os.access(program, os.R_OK):
                return "请选择可读的 Python 脚本（.py）"
            if (not python.is_file() or not os.access(python, os.X_OK)
                    or not _PYTHON.fullmatch(python.resolve().name)):
                return "请选择可执行的 Python 解释器"
        else:
            name = program.resolve().name
            if name in _SHELLS or _PYTHON.fullmatch(name):
                return "请直接指定应用程序，Python 脚本请另选解释器"
            if not os.access(program, os.X_OK):
                return "程序没有执行权限，Python 脚本请另选解释器"
    except (OSError, RuntimeError):
        return "程序、解释器或环境路径不可访问"
    return ""


def _string(value, name):
    value = _text(value, name, 2048).strip()
    if value.startswith(("-", "@")) or ".." in value or re.search(r'[/\\|;&$<>`]', value):
        raise ValidationError(name + " 请填写普通文本，文件请用输入参数选择")
    return value


def _scalar(field, value):
    name = field["name"]
    if field["mode"] == "file":
        path = _path(value, name)
        if field["suffixes"] and path.suffix.lower() not in field["suffixes"]:
            raise ValidationError(name + " 需要 " + "、".join(field["suffixes"]) + " 格式的文件")
        return value
    if field["type"] == "string":
        text = _string(value, name)
        if field["options"] and text not in field["options"]:
            raise ValidationError(name + " 请从给定选项中选择")
        return text
    result = _value(field, value)
    if isinstance(result, list) and len(result) != len(set(result)):
        raise ValidationError(name + " 不可重复选择同一文件")
    return result


def _field(raw):
    if not isinstance(raw, dict) or set(raw) - _PARAM:
        raise ValidationError("参数定义格式无效或含未支持的字段")
    name = _text(raw.get("name"), "参数名", 64)
    if not re.fullmatch(r"[A-Z][A-Z0-9_]*", name) or name in _LOCKED:
        raise ValidationError(f"{name} 请使用大写字母开头、由大写字母数字及下划线组成的非保留参数名")
    kind = raw.get("type")
    if kind not in (*_NUMERIC, *_FILES, "boolean", "string"):
        raise ValidationError(name + " 参数类型无效")
    flag = _text(raw.get("flag", ""), name + " 选项", 128, optional=True)
    if flag and not re.fullmatch(r"-{1,2}[a-zA-Z0-9][a-zA-Z0-9_-]*", flag):
        raise ValidationError(name + " 请填写单个选项，如 --threshold，位置参数留空")
    required = raw.get("required", False)
    multiple = raw.get("multiple", False)
    if not isinstance(required, bool) or not isinstance(multiple, bool):
        raise ValidationError(name + " 必填与多选应使用布尔值")
    if kind == "boolean" and (not flag or required):
        raise ValidationError(name + " 开关需要选项名，且不能设为必填")
    if multiple and kind != "input":
        raise ValidationError(name + " 仅任务影像输入支持多选")
    suffixes = raw.get("suffixes", [])
    if (not isinstance(suffixes, list) or (suffixes and kind not in _FILES)
            or not all(isinstance(s, str) and re.fullmatch(r"\.[a-zA-Z0-9_-]{1,24}", s) for s in suffixes)):
        raise ValidationError(name + " 文件扩展名请使用 .tif 等格式")
    suffixes = list(dict.fromkeys(s.lower() for s in suffixes))
    if kind == "input" and set(suffixes) - EXTENSIONS:
        raise ValidationError(name + " 超出任务影像支持的格式，其他类型请选配套文件")
    options = raw.get("options", [])
    if (not isinstance(options, list) or (options and kind != "string") or len(options) > 128):
        raise ValidationError(name + " 文本参数最多设置 128 个枚举值")
    options = [_string(_text(v, name + " 枚举值", 128), name) for v in options]
    if len(set(options)) != len(options):
        raise ValidationError(name + " 枚举值不可重复")
    bounds = {}
    for key in ("minimum", "maximum"):
        v = raw.get(key)
        if v is None:
            continue
        if (kind not in _NUMERIC or type(v) not in (int, float)
                or not -sys.float_info.max <= v <= sys.float_info.max
                or (kind == "integer" and (int(v) != v or not -(2**31) <= v < 2**31))):
            raise ValidationError(name + " 请核对数值范围及参数类型")
        bounds[key] = v
    if len(bounds) == 2 and bounds["minimum"] > bounds["maximum"]:
        raise ValidationError(name + " 最小值应不大于最大值")
    brief = _text(raw.get("brief", ""), name + " 说明", 512, optional=True, multiline=True)
    field = opt(name, flag, "filename" if kind in _FILES else kind, brief, group="命令参数",
                mode=kind if kind in _FILES else "value", multiple=multiple, required=required,
                suffixes=suffixes, options=options, **bounds)
    preset = raw.get("preset", "")
    if preset != "":
        if kind in _FILES or not isinstance(preset, str):
            raise ValidationError(name + " 仅普通参数可设置默认值，请用文本填写")
        field["preset"] = _scalar(field, preset)
    return field


def _definition(spec):
    if not isinstance(spec, dict) or set(spec) - _SPEC:
        raise ValidationError("自定义程序定义格式无效或含未支持的字段")
    code = _text(spec.get("id"), "程序标识", 40)
    if not re.fullmatch(r"[a-z][a-z0-9_]*", code) or code == "matchcrater":
        raise ValidationError("程序标识须以小写字母开头，可含小写字母、数字和下划线。matchcrater 已保留")
    title = _text(spec.get("title"), "程序名称", 80)
    brief = _text(spec.get("brief", ""), "程序简介", 1024, optional=True, multiline=True)
    program = _path(spec.get("program"), "程序")
    python = _path(spec["python"], "解释器") if spec.get("python", "") != "" else None
    prefix = _path(spec["prefix"], "环境目录") if spec.get("prefix", "") != "" else None
    raw = spec.get("parameters", [])
    if not isinstance(raw, list) or len(raw) > 64:
        raise ValidationError("请提供参数列表，最多 64 项")
    parameters = [_field(item) for item in raw]
    if len({p["name"] for p in parameters}) != len(parameters):
        raise ValidationError("参数名不可重复")
    flags = [p["flag"] for p in parameters if p["flag"]]
    if len(set(flags)) != len(flags):
        raise ValidationError("命令行选项不可重复")
    if type(spec.get("stereo",False)) is not bool:
        raise ValidationError("密集匹配用途请使用开关")
    if spec.get("stereo"):
        from .stereo_custom import contract
        contract(parameters)
    reason = _availability(program, python, prefix)
    argv = [str(python), "-B", str(program)] if python else [str(program)]
    return dict(name="custom_" + code, title=title, brief=brief, category="自定义程序",
                engine="custom", spec=spec, argv_prefix=argv, prefix=str(prefix) if prefix else "",
                parameters=parameters, examples=[], runnable=not reason, reason=reason)


def _init(db):
    db.execute("CREATE TABLE IF NOT EXISTS custom_commands (name TEXT PRIMARY KEY, spec TEXT NOT NULL)")


def _load(name, data):
    try:
        entry = _definition(json.loads(data))
    except (TypeError, ValueError, RecursionError, OverflowError) as exc:
        raise ValidationError("自定义程序定义损坏或不兼容，原记录已保留。请核对备份并使用新标识重新导入") from exc
    if entry["name"] != name:
        raise ValidationError("自定义程序记录与名称不一致")
    return entry


def commands(store):
    with store.connection() as db:
        _init(db)
        rows = db.execute("SELECT name,spec FROM custom_commands ORDER BY name").fetchall()
    keys = ("name", "title", "brief", "category", "engine", "runnable", "reason")
    result = []
    for name, data in rows:
        try:
            entry = _load(name, data)
        except ValidationError as error:
            # 单条旧定义异常不能阻止其余命令和匹配器加载，也不自动删除用户的定义和预设。
            if isinstance(name, str) and name.startswith("custom_"):
                result.append(dict(name=name, title="程序定义不可用", brief="", category="自定义程序",
                                   engine="custom", runnable=False, reason=str(error)))
            continue
        summary = {key: entry[key] for key in keys}
        if entry["spec"].get("stereo"):
            summary["stereo"] = True
        result.append(summary)
    return result


def detail(store, name):
    if not isinstance(name, str):
        raise ValidationError("自定义程序名称无效")
    with store.connection() as db:
        _init(db)
        row = db.execute("SELECT name,spec FROM custom_commands WHERE name=?", (name,)).fetchone()
    if row is None:
        raise ValidationError("找不到已登记的自定义程序，请刷新命令库")
    return _load(*row)


def _check_revision(db, name, body):
    if "expected_revision" not in body:  # 兼容未发送版本的旧调用方。
        return
    row = db.execute("SELECT spec FROM custom_commands WHERE name=?", (name,)).fetchone()
    if not row or fingerprint(json.loads(row[0])) != body["expected_revision"]:
        raise ConflictError("此程序定义已更新或移除，请刷新命令库后重新核对")


def save(store, body):
    if (not isinstance(body, dict) or set(body) - {"expected_revision"} != {"spec", "replace"}
            or not isinstance(body["replace"], bool)):
        raise ValidationError("请指定自定义程序定义和是否覆盖")
    entry = _definition(body["spec"])
    if entry["reason"]:
        raise ValidationError(entry["reason"])
    name = entry["name"]
    data = json.dumps(entry["spec"], ensure_ascii=False, allow_nan=False)
    with store.connection() as db:
        _init(db)
        db.execute("BEGIN IMMEDIATE")
        _check_revision(db, name, body)
        if not body["replace"] and db.execute("SELECT 1 FROM custom_commands WHERE name=?", (name,)).fetchone():
            raise ConflictError("已有同名自定义程序，请更改标识或明确选择覆盖")
        db.execute("INSERT OR REPLACE INTO custom_commands VALUES (?,?)", (name, data))
    return entry


def remove(store, body):
    if not isinstance(body, dict) or set(body) - {"expected_revision"} != {"name"} or not isinstance(body["name"], str):
        raise ValidationError("请指定已登记的自定义程序")
    with store.connection() as db:
        _init(db)
        db.execute("BEGIN IMMEDIATE")
        _check_revision(db, body["name"], body)
        args = (body["name"],)
        if not db.execute("DELETE FROM custom_commands WHERE name=?", args).rowcount:
            raise ValidationError("找不到此自定义程序")
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='command_presets'").fetchone():
            db.execute("DELETE FROM command_presets WHERE name=?", args)
    return {}


def validate(definition, params, partial=False):
    """按保存的表单校验，预设仅接受非文件值且不注入未提供的默认值。"""
    fields = {p["name"]: p for p in definition["parameters"]}
    if not isinstance(params, dict) or set(params) - fields.keys():
        raise ValidationError("包含未知自定义参数")
    values = {}
    for name, p in fields.items():
        if partial and name in params and p["mode"] != "value":
            raise ValidationError(name + " 预设不允许包含文件")
        value = params.get(name, "")
        if value == "" or p["multiple"] and value == []:
            if partial:
                continue
            value = p["preset"]
            if not value:
                if p["required"]:
                    raise ValidationError("缺少必填参数 " + name)
                continue
        values[name] = _scalar(p, value)
    return values


def compile_args(definition, values):
    """按定义顺序生成 argv。输入已由作业层替换为工作副本名。"""
    args = []
    omitted = None
    for p in definition["parameters"]:
        name, flag = p["name"], p["flag"]
        if name not in values:
            if not flag:
                omitted = name
            continue
        value = values[name]
        if p["type"] == "boolean":
            if value == "true":
                args.append(flag)
            continue
        if flag:
            args.append(flag)
        elif omitted:
            raise ValidationError(f"填写位置参数 {name} 前请先填写 {omitted}，避免参数错位")
        if isinstance(value, list):
            args.extend(value)
        else:
            args.append(value)
    return args
