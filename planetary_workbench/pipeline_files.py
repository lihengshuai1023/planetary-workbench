"""标准 PWF、交接草稿和 ZIP 流程包。文件检查只核对格式，不授予执行资格。"""

import json
from pathlib import PurePosixPath
import re

from .domain import ValidationError
from .pipeline_variables import Variables, output_template, recipe_keys, step_keys
from .pipeline_archive import (MAX_DOCUMENT, MAX_ENTRIES, MAX_ZIP, MIB, attachment, check, extract,
                               member_name, pack, read_file, sha, summary, unpack, write_new)

_DRAFT = "workflow.draft.json"
_RECIPE = "workflow.pwf.json"
_MANIFEST = "manifest.json"
_MAX_RECIPE = 48 * 1024


def _pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("存在重复字段")
        result[key] = value
    return result


def _encode(value, pretty=False):
    try:
        return json.dumps(value, ensure_ascii=False, allow_nan=False,
                          indent=2 if pretty else None).encode("utf-8")
    except (ValueError, TypeError, RecursionError, OverflowError) as exc:
        raise ValidationError("流程含非法字符、非有限数值或过深的嵌套") from exc


def _json(data, name):
    check(len(data) <= MAX_DOCUMENT, f"{name} 超过 2 MiB，请拆分文档")
    try:
        value = json.loads(data.decode("utf-8-sig"), object_pairs_hook=_pairs)
    except (ValueError, RecursionError) as exc:
        raise ValidationError(f"请检查 {name} 的 UTF-8 编码、JSON 格式或重复字段 · {str(exc)[:140]}") from exc
    # json.loads 允许 NaN、溢出到 inf 的浮点数及未配对的代理项。界面往返会丢失这类值。
    _encode(value)
    check(isinstance(value, dict), f"{name} 的外层必须是 JSON 对象")
    return value


def _string(value, limit=256):
    return isinstance(value, str) and 0 < len(value.strip()) <= limit and value.isprintable()


def _steps(value, name, maximum):
    steps = value.get("steps")
    check(_string(value.get("title"), 64 if maximum == 32 else 256), f"请核对 {name} 的流程名称 title")
    check(isinstance(steps, list) and 1 <= len(steps) <= maximum and all(isinstance(s, dict) for s in steps),
          f"{name} 需要 1–{maximum} 个步骤")
    return steps


def _recipe(value, name):
    # 保留未知的命令和参数，交给本机编辑器逐步核对。拒收会改变输入关系的结构错误。
    check(recipe_keys(value), f"{name} 只接受 title、steps、variables、cases。含原始记录请用完整流程草稿")
    check(len(_encode(value)) <= _MAX_RECIPE, f"{name} 的标准流程配置超过 48 KiB，请分段保存")
    variables = Variables(value)
    for number, step in enumerate(_steps(value, name, 32)):
        label = f"{name} 第 {number + 1} 步"
        check(step_keys(step) and _string(step["name"], 64)
              and re.fullmatch("[a-z][a-z0-9_]*", step["name"]), label + " 需要命令标识 name、params 和 bindings")
        params, links = step["params"], step["bindings"]
        check(isinstance(params, dict) and isinstance(links, dict) and not set(params).intersection(links)
              and all(_string(k) and k not in {"__proto__", "constructor", "prototype"} for k in (*params, *links))
              and all(isinstance(v, str) for v in params.values()), label + " 参数值请使用字符串，同一参数只能填写一次")
        for key, binding in links.items():
            field = f"{label} · {key}"
            check(isinstance(binding, dict), field + " 请指定来源对象")
            kind = binding.get("kind")
            keys = {"kind"}
            if kind in ("group", "step", "run"):
                keys.add("step")
                i = binding.get("step")
                check(type(i) is int and 0 <= i < number, field + " 只能引用前面步骤，编号从 0 开始")
                if kind != "run":
                    keys.add("output")
                    output = binding.get("output")
                    check(_string(output) and output_template(output),
                          field + " 引用输出请使用文件名")
            if kind == "input" or (kind == "group" and "index" in binding):
                keys.add("index")
                index = binding.get("index")
                check(type(index) is int and 0 <= index < 256, field + " 输入序号应为 0–255")
            check(kind in ("each", "all", "input", "group", "step", "run") and set(binding) == keys,
                  field + " 输入来源类型或字段无效")
        try:
            variables.inspect(step, number)
        except ValidationError as exc:
            raise ValidationError(f"{label} · {exc}") from exc
    return value


def _draft(value, members, warnings):
    check(value.get("format") == "pwf-draft" and type(value.get("version")) is int and value["version"] == 1,
          "仅支持 pwf-draft 第 1 版，请核对 format 和 version")
    for key in ("inputs", "fragments", "issues"):
        check(isinstance(value.get(key), list) and all(isinstance(x, dict) for x in value[key]),
              f"完整草稿的 {key} 必须为对象数组")
    known = set()
    for item in value["inputs"]:
        key = item.get("id")
        check(_string(key) and key not in known, "草稿的原始输入编号缺失或重复")
        known.add(key)
    seen, produced = set(), set()
    for row in _steps(value, _DRAFT, 1024):
        key = row.get("id")
        check(_string(key) and key not in seen, "草稿的步骤编号缺失或重复，请为每步指定独立 id")
        check(all(isinstance(row.get(k), dict) for k in ("inputs", "outputs", "params")),
              f"{key} 的 inputs、outputs 和 params 应为对象")
        check(isinstance(row.get("edited_params", {}), dict), f"{key} 的副本参数必须是对象")
        names = row.get("input_names", {})
        check(isinstance(names, dict) and names.keys() <= row["inputs"].keys()
              and all(_string(v, 64) for v in names.values()), f"{key} 请核对输入参数名称对照")
        if row.get("mapped_name") is not None:
            check(_string(row["mapped_name"], 64) and re.fullmatch("[a-z][a-z0-9_]*", row["mapped_name"]),
                  f"{key} 的本机命令标识无效")
        for field in ("depends_on", "blocked_by"):
            ids = row.get(field, [])
            check(isinstance(ids, list) and all(_string(k) for k in ids), f"{key} 的 {field} 应为步骤编号列表")
            if not seen.issuperset(ids):
                warnings.append(f"{key} 的 {field} 引用了缺失或尚未执行的步骤，请核对依赖顺序")
        for data in row["inputs"].values():
            if not all(_string(v) and v in known for v in (data if isinstance(data, list) else [data])):
                warnings.append(f"{key} 有输入尚未找到上游来源")
                break
        for output in row["outputs"]:
            check(_string(output) and output not in known, f"{key} 的输出编号缺失或重复，请区分修改前后的数据")
            known.add(output)
            produced.add(output)
        for field in ("source", "interface"):
            path = row.get(field)
            if path is not None and (not isinstance(path, str) or path not in members):
                warnings.append(f"{key} 的 {field} 未随包提供，请补充对应附件")
        seen.add(key)
    check(isinstance(value.get("targets"), list), "请填写草稿的成果编号数组 targets")
    if not value["targets"] or not all(_string(t) and t in produced for t in value["targets"]):
        warnings.append("目标成果尚未全部关联到输出步骤")
    for fragment in value["fragments"]:
        path = fragment.get("file")
        ids = fragment.get("step_ids")
        if not (isinstance(path, str) and path.startswith("fragments/") and path in members):
            warnings.append("草稿列出的片段未随包提供，请核对 fragments 目录")
        if not isinstance(ids, list) or not ids or not all(_string(k) and k in seen for k in ids):
            warnings.append("请核对草稿与片段的步骤编号对应关系")
    return value


def _verify(members, manifest, warnings):
    if manifest is None:
        warnings.append("未附 manifest.json，包内文件摘要未经核对")
        return False
    rows = manifest.get("files")
    check(isinstance(rows, list) and len(rows) <= MAX_ENTRIES, "请核对 manifest.json 的 files 列表")
    seen = set()
    complete = True
    for row in rows:
        check(isinstance(row, dict), "文件清单应列出 path、bytes、sha256")
        path = member_name(row.get("path"))
        check(path not in seen and path != _MANIFEST and path in members,
              f"清单中的 {path} 缺失、重复或引用了清单自身")
        seen.add(path)
        data = members[path]
        length, digest = row.get("bytes"), row.get("sha256")
        if length is not None:
            check(type(length) is int and length == len(data), f"清单长度不符 · {path}，请核对原包")
        if digest is not None:
            check(isinstance(digest, str) and digest.lower() == sha(data), f"清单摘要不符 · {path}，请核对原包")
        if length is None or digest is None:
            complete = False
    if not complete:
        warnings.append("清单的部分文件缺少长度或 SHA-256，完整性未核验")
    unlisted = set(members) - seen - {_MANIFEST}
    if unlisted:
        warnings.append(f"{len(unlisted)} 个文件未列入清单，提取前请核对 · {sorted(unlisted)[0]}")
    return complete and not unlisted


def _inspect(members, zipped):
    warnings = []
    manifest = _json(members[_MANIFEST], _MANIFEST) if _MANIFEST in members else None
    verified = zipped and _verify(members, manifest, warnings)
    draft = recipe = None
    interfaces, fragments = [], []
    count = 0
    for path, data in members.items():
        if path in (_DRAFT, _RECIPE) or (path.startswith("fragments/") and path.endswith(".pwf.json")) or (
                path.startswith("commands/") and path.endswith(".interface.json")):
            count += len(data)
            check(count <= 8 * MIB, "草稿、标准流程片段和接口说明合计超过 8 MiB，请拆分")
            obj = _json(data, path)
            if path == _DRAFT:
                draft = _draft(obj, members, warnings)
            elif path == _RECIPE:
                recipe = _recipe(obj, path)
            elif path.startswith("fragments/"):
                fragments.append(dict(file=path, recipe=_recipe(obj, path)))
            else:
                interfaces.append(dict(file=path, data=obj))
    check(recipe or draft, "缺少标准流程或完整草稿")
    return dict(draft=draft, recipe=recipe, fragments=fragments, interfaces=interfaces,
                files=[summary(k, v) for k, v in members.items()] if zipped else [],
                readme=next((p for p in members if p.lower() == "readme.md"), None),
                manifest=manifest, verified=verified, warnings=warnings)


def _read(path, expected=None):
    check(isinstance(path, str) and path.lower().endswith((".json", ".zip")), "请选择流程 JSON 或 ZIP 文件")
    zipped = path.lower().endswith(".zip")
    raw = read_file(path, MAX_ZIP if zipped else MAX_DOCUMENT)
    digest = sha(raw)
    if expected is not None:
        check(expected == digest, "导入后原文件已发生变化，未提取或导出，请重新打开原包")
    if zipped:
        members = unpack(raw)
    else:
        value = _json(raw, PurePosixPath(path).name)
        members = {_DRAFT if "format" in value else _RECIPE: raw}
    info = _inspect(members, zipped)
    info["source"] = dict(path=path, sha256=digest)
    return info, members


def _source(source):
    check(isinstance(source, dict) and isinstance(source.get("sha256"), str)
          and re.fullmatch("[0-9a-f]{64}", source["sha256"]), "请重新选择原始流程包")
    return _read(source.get("path"), source["sha256"])


def _write(body):
    path = body.get("path")
    check(isinstance(path, str) and path.lower().endswith((".json", ".zip")), "请使用 .json 或 .zip 文件名")
    recipe, draft = body.get("recipe"), body.get("draft")
    updating_fragment = path.lower().endswith(".zip") and body.get("source") and body.get("fragments")
    check(recipe is not None or draft is not None or updating_fragment, "请指定需要导出的流程或草稿")
    if path.lower().endswith(".json"):
        check((recipe is None or draft is None) and not body.get("attachments") and not body.get("fragments"),
              "单个 JSON 只能保存一份流程或草稿，如需附件请导出 ZIP")
        root = _RECIPE if recipe is not None else _DRAFT
        data = _encode(recipe if recipe is not None else draft, pretty=True)
        _inspect({root: data}, False)
        return write_new(path, data)
    members = _source(body["source"])[1] if body.get("source") else {}
    if draft is not None:
        members[_DRAFT] = _encode(draft, pretty=True)
    if recipe is not None:
        members[_RECIPE] = _encode(recipe, pretty=True)
    for key in ("fragments", "attachments"):
        items = body.get(key, [])
        check(isinstance(items, list) and len(items) <= MAX_ENTRIES, f"请核对 {key} 列表")
    added = set()
    for item in body.get("fragments", []):
        check(isinstance(item, dict), "流程片段无效")
        name = member_name(item.get("file"))
        check(name.startswith("fragments/") and name.endswith(".pwf.json") and name not in added, "片段文件名无效或重复")
        added.add(name)
        members[name] = _encode(item.get("recipe"), pretty=True)
    total = sum(map(len, members.values()))
    for item in body.get("attachments", []):
        name, data = attachment(item)
        total += len(data)
        check(total <= 32 * MIB, "附件合计超过 32 MiB，请分包")
        check(name not in members, f"附件 {name} 与包内文件重名，请改用新名称")
        members[name] = data
    if not any(p.lower() == "readme.md" for p in members):
        members["README.md"] = ("# 行星摄影测量工作台流程包\n\n"
                                "请先核对步骤、参数、依赖和资料来源。完整草稿仅供整理。\n"
                                "随包脚本未经执行或登记，文件清单用于核对内容一致性。\n").encode("utf-8")
    members[_MANIFEST] = _encode(dict(files=[summary(p, data) for p, data in sorted(members.items()) if p != _MANIFEST]),
                                 pretty=True)
    info = _inspect(members, True)
    result = write_new(path, pack(members))
    return dict(result, warnings=info["warnings"])


def dispatch(service, task, op, body):
    """由任务下的命令库 API 调用。工作流文件操作不会触发生产或更改模板。"""
    check(isinstance(body, dict), "请选择流程文件")
    try:
        if op == "read-file":
            return _read(body.get("path"))[0]
        if op == "write-file":
            return _write(body)
        if op in ("read-member", "extract-member"):
            info, members = _source(body.get("source"))
            check(info["files"], "请选择 ZIP 流程包")
            name = body.get("file")
            if op == "extract-member":
                return extract(members, body.get("directory"), name, info["source"]["sha256"])
            check(member_name(name) in members, "流程包中没有选定的附件")
            data = members[name]
            check(len(data) <= MAX_DOCUMENT and b"\0" not in data, "仅预览 2 MiB 以内的 UTF-8 文本附件")
            return dict(text=data.decode("utf-8-sig"))
    except OSError as exc:
        raise ValidationError("文件读写失败，请确认有权限、目录存在且未使用符号链接") from exc
    except UnicodeError as exc:
        raise ValidationError("请核对文件名和文本的 UTF-8 编码") from exc
    raise ValidationError("未知的流程文件操作")
