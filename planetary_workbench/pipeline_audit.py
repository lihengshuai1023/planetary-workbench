"""只读审阅 PWF 中的专业命令线索。包内脚本、路径和命令定义均不加载执行。"""

import ast
import io
import re
import shlex
import tokenize
from functools import lru_cache

from . import asp_library, asp_schema, command_library, gdal_library, pipeline_files
from .command_jobs import _output
from .domain import ValidationError


_GDAL = set("""gdal_translate gdalwarp gdalinfo gdalbuildvrt gdaltransform gdaldem gdal_merge.py
    gdal_calc.py gdal_fillnodata.py gdal_polygonize.py gdal_rasterize gdal_grid gdal_contour
    gdaladdo gdal_edit.py gdal_viewshed gdal_footprint gdal_retile.py ogr2ogr ogrinfo""".split())
_PROCESS = {"run", "call", "check_call", "check_output", "Popen"}
_WRAPPERS = {"cmd", "run_cmd", "run_isis", "run_asp", "tool", "invoke"}
_HELP = {"-help", "--help", "--help-general", "-webhelp", "-h", "-version", "--version"}
_DYNAMIC = re.compile(r"[{}$<>]|%[0-9.]*[dsf]|\*")
_UNKNOWN = "<动态>"
_MAX_ITEMS = 256
_MAX_FILES = 256
_MAX_SCRIPT = 128 * 1024
_MAX_TOTAL = 3 * 1024 * 1024


def _identify(value):
    if not isinstance(value, str) or len(value) > 2048:
        return None
    name = value.replace("\\", "/").rsplit("/", 1)[-1]
    if name in _GDAL:
        return name, "GDAL"
    if asp_library.recognizes(name):
        return name, "ASP"
    if name in command_library._TITLES:
        return name, "ISIS"
    return None


def _vectors(data, path, depth=0):
    """仅看 argv 型数组，不从注释、文档或任意文字中猜历史调用。"""
    if depth > 16:
        raise ValueError("参数嵌套超过 16 层")
    if isinstance(data, dict):
        for key, value in data.items():
            if isinstance(value, (dict, list)):
                yield from _vectors(value, path + "." + key[:64], depth + 1)
    elif isinstance(data, list) and data:
        if _identify(data[0]) and (re.search(r"argv|args|cmd|command|calls", path, re.I)
                                   or any(isinstance(v, str) and ("=" in v or v.startswith("-"))
                                          for v in data[1:])):
            yield path, data
        else:
            for i, value in enumerate(data):
                if isinstance(value, (dict, list)):
                    yield from _vectors(value, f"{path}[{i}]", depth + 1)


def _word(node, depth=0):
    """只保留字面量、拼接中的固定部分和程序名。绝不求值表达式。"""
    if depth > 8:
        return _UNKNOWN
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(_word(v, depth + 1) for v in node.values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Div)):
        sep = "/" if isinstance(node.op, ast.Div) else ""
        return _word(node.left, depth + 1) + sep + _word(node.right, depth + 1)
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id in ("str", "Path") and len(node.args) == 1):
        return _word(node.args[0], depth + 1)
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and node.func.attr in ("join", "joinpath") and node.args):
        return _UNKNOWN + "/" + _word(node.args[-1], depth + 1)
    return _UNKNOWN


def _tree(data):
    # 先限制长表达式和嵌套，再构造 AST。只接受 UTF-8，不采用附件声明的编码。
    text = data.decode("utf-8-sig")
    depth = length = 0
    for n, tok in enumerate(tokenize.generate_tokens(io.StringIO(text).readline)):
        if tok.type == tokenize.OP:
            depth += int(tok.string in ("(", "[", "{")) - int(tok.string in (")", "]", "}"))
        length = 0 if tok.type == tokenize.NEWLINE else length + 1
        if n >= 40000 or depth > 72 or length > 1200 or (
                tok.type == tokenize.STRING and len(tok.string) > 2048 and "f" in tok.string[:2].lower()):
            raise ValueError("脚本过长或表达式过深")
    return ast.parse(text)


def _calls(tree):
    modules, direct = {"subprocess"}, set()
    # 仅追溯同一函数顶层的一次列表赋值，不跨作用域拼装参数。
    assignments, calls, top_level = {}, [], set()
    todo = [(tree, tree)]
    while todo:
        scope, node = todo.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            scope = node
        if scope == node and isinstance(node.body, list):
            top_level.update(node.body)
        todo.extend((scope, child) for child in ast.iter_child_nodes(node))
        if isinstance(node, ast.Import):
            modules.update(a.asname or a.name for a in node.names if a.name == "subprocess")
        if isinstance(node, ast.ImportFrom) and node.module == "subprocess" and not node.level:
            direct.update(a.asname or a.name for a in node.names if a.name in _PROCESS)
        if isinstance(node, ast.Call):
            calls.append((scope, node))
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            key = scope, node.targets[0].id
            assignments[key] = node.value if key not in assignments and node in top_level else None
    for scope, node in sorted(calls, key=lambda pair: pair[1].lineno):
        f = node.func
        helper = (isinstance(f, ast.Name) and f.id in _WRAPPERS
                  and f.id not in direct and len(node.args) >= 2)
        if not (helper or isinstance(f, ast.Name) and f.id in direct or (
                isinstance(f, ast.Attribute) and f.attr in _PROCESS
                and isinstance(f.value, ast.Name) and f.value.id in modules)):
            continue
        options = {k.arg: k.value for k in node.keywords}
        args = node.args[int(helper)] if node.args else options.get("args")
        variable = isinstance(args, ast.Name)
        if variable:
            args = assignments.get((scope, args.id))
        # 字符串可能还依赖 shell 展开，只显示供追溯，不据此预填命令表单。
        if not helper and isinstance(args, ast.Constant) and isinstance(args.value, str):
            if len(args.value) <= 8192:
                try:
                    words = shlex.split(args.value)
                except ValueError:
                    continue
                if words and _identify(words[0]):
                    yield node.lineno, words, False, True, variable
            continue
        literal = isinstance(args, (ast.List, ast.Tuple)) and args.lineno <= node.lineno
        if not literal and not helper:
            continue
        parts = ([node.args[0]] if helper else []) + (args.elts[:129] if literal else [])
        if not parts or not _identify(_word(parts[0])):
            continue
        shell = options.get("shell")
        indirect = ("executable" in options or None in options or shell is not None
                    and not (isinstance(shell, ast.Constant) and shell.value is False))
        yield node.lineno, [_word(x) for x in parts], helper, indirect, variable or not literal


def _pairs(name, engine, args, fields, issues):
    if engine == "ISIS":
        for arg in args:
            key, sep, value = arg.partition("=")
            if sep:
                yield key.upper(), value
            else:
                issues.append("请核对非键值参数 " + arg[:80])
        return
    flags = {p["flag"]: k for k, p in fields.items() if p.get("flag") and not p.get("blocked")}
    positional = []
    i, ambiguous = 0, False
    while i < len(args):
        flag, sep, value = args[i].partition("=")
        i += 1
        if not flag.startswith("-"):
            positional.append(args[i - 1])
            continue
        if engine == "GDAL" and flag in ("-co", "-of"):
            if not sep and i < len(args):
                value = args[i]
                i += 1
            if flag == "-of":
                if value.lower() != "gtiff":
                    issues.append("本机只输出 GeoTIFF，请核对文件格式")
                continue
            option, _, value = value.partition("=")
            if option.upper() in ("COMPRESS", "TILED"):
                yield option.upper(), value
            else:
                issues.append("请核对 GDAL 创建选项 " + option[:60])
            continue
        if engine == "ASP" and flag in ("-t", "--session-type") and name in (
                "mapproject", "mapproject_single", "stereo", "parallel_stereo",
                "bundle_adjust", "parallel_bundle_adjust"):
            if not sep and i < len(args):
                value = args[i]
                i += 1
            if value != "isis":
                issues.append("请核对相机类型，本机适配器使用 isis")
            continue
        key = flags.get(flag)
        if not key or key not in fields:
            issues.append("未适配选项 " + flag[:80])
            ambiguous = True
            continue
        if not sep and fields[key]["type"] == "boolean":
            value = "true"
        elif not sep:
            count = fields[key].get("count", 1)
            if i + count > len(args) or any(v.partition("=")[0] in flags for v in args[i:i+count]):
                issues.append(flag + " 缺少参数值")
                ambiguous = True
                continue
            value = " ".join(args[i:i+count])
            i += count
        yield key, value
    layout = {"mapproject": ("DEM", "IMAGE", "OUTPUT"), "mapproject_single": ("DEM", "IMAGE", "OUTPUT"),
              "stereo": ("LEFT", "RIGHT", "OUTPUT"), "parallel_stereo": ("LEFT", "RIGHT", "OUTPUT"),
              "gdal_translate": ("INPUT", "OUTPUT"), "gdalwarp": ("INPUT", "OUTPUT")}.get(name)
    if layout and not ambiguous and len(layout) == len(positional):
        for k, v in zip(layout, positional):
            if k != "DEM" or v != "D_MOON":
                yield k, v
    elif positional:
        issues.append(f"请逐一核对 {len(positional)} 个位置参数与文件顺序")


def _candidate(entry, argv, issues):
    name, engine = entry["name"], entry["engine"]
    fields = {p["name"]: p for p in entry["parameters"]}
    params, seen = {}, set()
    for key, value in _pairs(name, engine, argv[1:], fields, issues):
        if key in seen:
            params.pop(key, None)
            issues.append(key[:64] + " 重复，请确认最终取值")
            continue
        seen.add(key)
        p = fields.get(key)
        if name == "spiceinit" and key in ("WEB", "URL"):
            if key != "WEB" or value.lower() not in ("false", "no", "0"):
                issues.append(key + " 涉及在线服务，请改用已核实的本地核文件")
        elif not p or p.get("blocked") or p.get("disabled"):
            issues.append(key[:64] + " 未适配或已锁定，请核对替代方式")
        elif p["mode"] not in ("value", "output"):
            issues.append(key + " 需手动绑定本机输入或前步产物")
        elif not value or _DYNAMIC.search(value):
            issues.append(key + " 为动态值或空值，请填写")
        else:
            try:
                if p["mode"] == "output":
                    _output(value, p)
                scalar = command_library._value if engine == "ISIS" else asp_schema._scalar
                params[key] = scalar(p, value)
            except ValidationError as exc:
                issues.append(f"{key} 请手动核对 · {exc}")
    for key, p in fields.items():
        if key not in seen and p.get("needs_value", p.get("required")) and not p.get("blocked"):
            issues.append(key + (" 需绑定输入" if p["mode"] in ("input", "file", "run") else " 请补齐必填项"))
    if engine == "GDAL":
        try:
            # 只检查参数组合，临时占位值不传给候选、文件系统或任务。
            gdal_library.validate(entry, {"INPUT": "placeholder", "OUTPUT": "placeholder.tif", **params})
        except ValidationError as exc:
            issues.append(str(exc))
            if params.get("SRS", "").startswith("EPSG:"):
                params.pop("SRS")
    return dict(name=name, params=params, bindings={})


def audit(service, task_id, pack):
    """仅使用本机已审核定义生成编辑候选。不推断任务输入、上游步骤或执行状态。"""
    try:
        info, members = pipeline_files._source(pack.get("source"))
    except (OSError, UnicodeError) as exc:
        raise ValidationError("无法读取原流程包，请核对文件位置、权限和编码后重新选择") from exc
    prefix = service.environment().get("selected_prefix")
    result = dict(items=[], warnings=[], truncated=False, files_scanned=0)
    links = {}
    attempts = 0

    @lru_cache(maxsize=64)
    def definition(name):
        if name in command_library._READ_ONLY:
            return None, command_library._READ_ONLY[name]
        if name in _GDAL and not gdal_library.recognizes(name):
            return None, "尚无通用流程适配器"
        try:
            entry = command_library.detail(prefix, name)
        except (ValidationError, OSError):
            return None, "未找到本机可用的命令定义，请核对基础配置"
        if not entry.get("runnable"):
            return None, entry.get("reason") or "当前命令仅可查阅"
        return entry, ""

    def warn(message):
        result["truncated"] = True
        if len(result["warnings"]) < 12:
            result["warnings"].append(message)

    def record(step_id, path, raw, line=None, helper=False, indirect=False, variable=False):
        nonlocal attempts
        attempts += 1
        name, engine = _identify(raw[0])
        if len(raw) > 128 or sum(len(v) for v in raw if isinstance(v, str)) > 8192:
            warn(f"{path} 的参数过长，已跳过 {name}")
            return
        argv = [v.encode("utf-8", "replace").decode() if isinstance(v, str) else _UNKNOWN for v in raw]
        dynamic = variable or any(_DYNAMIC.search(v) for v in argv)
        evidence = "source" if line else "draft"
        issues, candidate = [], None
        if any(v.lower().partition("=")[0] in _HELP for v in argv[1:]):
            evidence = "help"
            issues.append("帮助或版本查询，不作为处理步骤")
        elif indirect:
            issues.append("字符串命令、shell 或可执行程序替换，无法确认实际调用")
        else:
            if helper:
                issues.append("封装函数的调用线索，请核对其内部修改和执行分支")
            if variable:
                issues.append("参数列表来自变量，仅列出可辨认的初值，请核对实际增删")
            if dynamic:
                issues.append("含动态表达式或占位符，未还原实际取值")
            entry, reason = definition(name)
            if entry is None:
                issues.append(reason)
            else:
                candidate = _candidate(entry, argv, issues)
        result["items"].append(dict(step_id=step_id, name=name, engine=engine, source=path, line=line,
                                    evidence=evidence, argv=argv, dynamic=dynamic, issues=issues,
                                    candidate=candidate))

    for step in (info["draft"] or {}).get("steps", []):
        script = step.get("source")
        if isinstance(script, str):
            links.setdefault(script, {})
        try:
            for field in ("argv", "params"):
                for path, raw in _vectors(step.get(field), field):
                    if attempts >= _MAX_ITEMS:
                        warn("命令线索达到上限，请拆分流程包")
                        return result
                    if isinstance(script, str):
                        links[script].setdefault(_identify(raw[0])[0], set()).add(step["id"])
                    record(step["id"], path, raw)
        except ValueError:
            warn(step["id"] + " 参数嵌套过深，部分命令未识别")

    total = 0
    scripts = (p for p in members if p.startswith("scripts/") and p.lower().endswith(".py"))
    for i, path in enumerate(sorted(scripts, key=lambda p: (p not in links, p))):
        data = members[path]
        if i >= _MAX_FILES or total + len(data) > _MAX_TOTAL:
            warn("脚本扫描达到上限，请拆分流程包")
            break
        if len(data) > _MAX_SCRIPT:
            warn(f"{path} 超过 128 KiB，已跳过")
            continue
        total += len(data)
        try:
            tree = _tree(data)
        except (SyntaxError, tokenize.TokenError, RecursionError, ValueError, OverflowError):
            warn(f"{path} 无法安全解析，请手动核对调用")
            continue
        result["files_scanned"] += 1
        for line, argv, helper, indirect, variable in _calls(tree):
            if attempts >= _MAX_ITEMS:
                warn("命令线索达到上限，请拆分流程包")
                return result
            ids = links.get(path, {}).get(_identify(argv[0])[0], set())
            record(next(iter(ids)) if len(ids) == 1 else "", path, argv, line, helper, indirect, variable)
    return result
