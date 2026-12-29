"""独立命令作业。按服务端参数表复核输入，所有产物先在隔离目录生成。"""

import ctypes
import hashlib
import os
import platform
import re
import resource
import shutil
import signal
import struct
import subprocess
import sys
import threading
import time
import uuid
from contextlib import ExitStack
from pathlib import Path

from . import asp_library, command_custom, yolo_crater
from .archive_files import attrs, directory as checked_directory, regular_stat
from .auditstate import atomic_json, fingerprint
from .camera_diagnostic import isis_scratch, isolated_environment
from .catalog import EXTENSIONS
from .command_library import split_output
from .domain import ConflictError, ValidationError
from .filechecks import inspect_reference
from .production import ACTIVE, digest, directory, document, locked, worker_locks
from .production_plan import RESERVE
from .run_scratch import storage_hint, workspace
from .store import now

RUN_ID = re.compile(r"[0-9a-f]{32}")
BASENAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
MAX_FILES = 1000
LOG_BYTES = 64 * 1024**2


def _landlock_version():
    # Linux x86-64 和 arm64 的 landlock_create_ruleset 系统调用号相同。
    if sys.platform == "linux" and platform.machine() in ("x86_64", "aarch64"):
        return ctypes.CDLL(None).syscall(444, 0, 0, 1)
    return 0


def _restrict_writes(work):
    """只在单线程后台进程的工具子进程使用。允许读取本机科研环境，写入限工作区。"""
    # linux/landlock.h：WRITE_FILE、REMOVE_*、MAKE_*、REFER 和 TRUNCATE。
    # https://docs.kernel.org/userspace-api/landlock.html
    libc = ctypes.CDLL(None, use_errno=True)
    access = ctypes.c_uint64((1 << 1) | sum(1 << i for i in range(4, 15)))

    def check(code):
        if code < 0:
            raise OSError(ctypes.get_errno(), "不能启用命令写入隔离")
        return code

    rules = check(libc.syscall(444, ctypes.byref(access), ctypes.sizeof(access), 0))
    try:
        for path, rights in ((work, access.value), ("/dev/null", (1 << 1) | (1 << 14))):
            fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
            try:
                entry = struct.pack("=Qi", rights, fd)
                check(libc.syscall(445, rules, 1, entry, 0))
            finally:
                os.close(fd)
        check(libc.prctl(38, 1, 0, 0, 0))  # PR_SET_NO_NEW_PRIVS
        check(libc.syscall(446, rules, 0))
        check(libc.prctl(1, signal.SIGKILL, 0, 0, 0))  # worker 消失时停止当前工具
    finally:
        os.close(rules)


def _binary(prefix, name):
    binary = Path(prefix) / "bin" / name
    if not binary.is_file() or not os.access(binary, os.X_OK) or not binary.resolve().is_relative_to(prefix):
        raise ValidationError("所选科研环境中缺少可运行的 " + name)
    return str(binary), attrs(binary.stat())


def _input(ref, number, field):
    if ref is None:
        raise ValidationError("请从当前任务的本地输入中选择影像")
    path = Path(ref["path"])
    if path.resolve() != path or path.suffix.lower() not in EXTENSIONS:
        raise ValidationError("影像引用已变化，请重新导入")
    check = inspect_reference(ref, include_metadata=True)
    if check["status"] != "attributes_match":
        raise ValidationError(path.name + " · " + check["detail"])
    suffix = path.suffix.lower()
    if field.get("suffixes") and suffix not in field["suffixes"]:
        raise ValidationError(field["name"]+" 需要 "+ "、".join(field["suffixes"])+" 格式的文件")
    if field["type"] == "cube" and suffix != ".cub":
        raise ValidationError(field["name"] + " 需要 ISIS CUB，请先完成格式转换")
    return {
        "id": ref["id"], "path": str(path), "attrs": attrs(path.stat()), "metadata": ref["metadata_signature"],
        "local": f"input-{number:03d}{suffix}",
    }


def _output(name, field):
    name, _ = split_output(name, field)
    if not isinstance(name, str) or not BASENAME.fullmatch(name) or ".." in name or name.endswith("."):
        raise ValidationError("输出仅允许简单英文文件名，无需输入目录")
    if field.get("prefix") and (len(name)>64 or Path(name).suffix):
        raise ValidationError(field["name"]+" 请使用不带扩展名的输出前缀，最多 64 个字符")
    if field.get("suffixes"):
        if not Path(name).suffix:
            name += field["suffixes"][0]
        elif Path(name).suffix.lower() not in field["suffixes"]:
            raise ValidationError(field["name"]+" 输出应使用 "+ "、".join(field["suffixes"])+" 扩展名")
    if field["type"] == "cube":
        if not Path(name).suffix:
            name += ".cub"
        elif not name.lower().endswith(".cub"):
            raise ValidationError(field["name"] + " 的输出应使用 .cub 扩展名")
    if not BASENAME.fullmatch(name) or name.lower().startswith(("input-", "filelist-", "print.prt")):
        raise ValidationError("输出名称太长或使用了预留文件名")
    return name


def _native_input(field, source):
    """spiceinit 把路径写入标签，内核及半径模型必须是持久的只读引用。"""
    if not field.get("persistent"):
        return source["local"]
    key = field["name"]
    if "from_step" in source:
        raise ValidationError(f"{key} 需要长期可用的文件。请先保存上游成果，半径模型请登记到本地输入")
    path = source["path"]
    if not re.fullmatch(r"[\w/ .-]+", path) or not source["attrs"][2]:
        raise ValidationError(f"{key} 请使用非空的本机文件，路径中勿含变量、通配符或 ISIS 属性")
    source["reference"] = key
    return path


def _verify_references(plan):
    for source in plan["sources"]:
        if "reference" not in source:
            continue
        path = Path(source["path"])
        try:
            if path.resolve() == path and path.is_file() and attrs(path.stat()) == source["attrs"]:
                continue
        except (OSError, RuntimeError):
            pass
        raise ValidationError(f"{source['reference']} 引用文件已变化，请重新检查后再运行")


def _custom_tiff(stream, header, poll):
    """只读首个影像目录和条带/瓦片索引，检查容器越界，不解码像元。"""
    if len(header) < 16 or header[:2] not in (b"II", b"MM"):
        return False
    endian = "<" if header[:2] == b"II" else ">"
    version = struct.unpack_from(endian+"H", header, 2)[0]
    if version == 42:
        width, count_type, offset_type = 4, "H", "I"
    elif version == 43 and struct.unpack_from(endian+"HH", header, 4) == (8, 0):
        width, count_type, offset_type = 8, "Q", "Q"
    else:
        return False
    fd = stream.fileno()
    size = os.fstat(fd).st_size
    count_size = struct.calcsize(endian+count_type)
    offset = struct.unpack_from(endian+offset_type, header, width)[0]
    if not 2*width <= offset <= size-count_size:
        return False
    count = struct.unpack(endian+count_type, os.pread(fd, count_size, offset))[0]
    start, row_size = offset+count_size, 4+2*width
    if not 1 <= count <= 65536 or start+count*row_size+width > size:
        return False
    tags = {}
    records = os.pread(fd, count*row_size, start)
    for pos in range(0, len(records), row_size):
        tag, kind, n, value = struct.unpack_from(endian+"HH"+2*offset_type, records, pos)
        if tag not in (256, 257, 273, 279, 324, 325):
            continue
        if not n or kind not in (3, 4, 16) or tag in tags:
            return False
        dtype = struct.Struct(endian+{3:"H", 4:"I", 16:"Q"}[kind])
        location = start+pos+row_size-width if n*dtype.size <= width else value
        if location+n*dtype.size > size:
            return False
        tags[tag] = (n, dtype, location)

    def values(tag):
        n, dtype, location = tags[tag]
        for i in range(0, n, 4096):
            poll()
            buf = os.pread(fd, min(n-i,4096)*dtype.size, location+i*dtype.size)
            for value, in dtype.iter_unpack(buf):
                yield value

    for tag in (256, 257):
        if tag not in tags or tags[tag][0] != 1 or not next(values(tag)):
            return False
    offsets, counts = (324, 325) if 324 in tags else (273, 279)
    if offsets not in tags or counts not in tags or tags[offsets][0] != tags[counts][0]:
        return False
    # 稀疏 GeoTIFF 可以把未写入块的偏移和长度都设为零。
    return all((not at and not length) or (at >= 2*width and length and at+length <= size)
               for at, length in zip(values(offsets), values(counts), strict=True))


def _importable(path, *, custom=False, poll=lambda: None):
    # 报表参数也允许用户指定文件名，不能仅凭 ".cub" 就将文本当作影像。
    suffix = path.suffix.lower()
    if suffix not in EXTENSIONS:
        return False
    with path.open("rb") as stream:
        header = stream.read(4096)
        if custom and suffix in (".tif", ".tiff"):
            return _custom_tiff(stream, header, poll)
    if suffix == ".cub":
        return b"isiscube" in header.lower()
    if suffix in (".tif", ".tiff"):
        return header[:4] in (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+")
    if suffix in (".fit", ".fits"):
        return header.startswith(b"SIMPLE  =")
    if suffix == ".jp2":
        return header.startswith(b"\x00\x00\x00\x0cjP  ")
    return suffix == ".img"


def _state(run):
    result = document(run / "state.json")
    if result.get("id") != run.name or result.get("task_id") != run.parent.name:
        raise ValidationError("命令记录与所属任务不一致")
    if result["status"] in ACTIVE or result.get("auto_register", {}).get("active"):
        try:
            with locked(run / "worker.lock"):
                result = document(run / "state.json")
                if result["status"] in ACTIVE:
                    message = ("后台进程中断，可核验断点后续跑" if result.get("plan_hash")
                               else "后台进程中断，请重新预览后运行")
                    result.update(status="interrupted", message=message, finished_at=now())
                    atomic_json(run / "state.json", result)
                elif result.get("auto_register", {}).get("active"):
                    # 终态已发布，登记进程中断也不重新执行命令或重新加入被移除的文件。
                    result["auto_register"].update(active=False, message="自动登记中断，请核对下方本地输入状态")
        except BlockingIOError:
            pass
    return result


def _view(run, state):
    log = run / "commands.log"
    tail = ""
    if log.is_file() and not log.is_symlink():
        with log.open("rb") as stream:
            stream.seek(max(0, os.fstat(stream.fileno()).st_size - 8192))
            tail = stream.read(8192).decode("utf8", "replace")
    return {
        **state, "log": tail, "log_path": str(log),
        "cancelling": state["status"] in ACTIVE and (run / "request.json").exists(),
    }


def _review_outputs(run, state):
    """历史页只核对本次运行目录中的文件属性。登记、复用时仍须校验摘要。"""
    files = state.get("outputs")
    if state["status"] != "succeeded" or not isinstance(files, list) or not files:
        return
    folder = run / "results"
    try:
        with checked_directory(folder) as fd:
            for item in files:
                if not isinstance(item, dict):
                    continue
                name = item.get("name")
                if (not isinstance(name, str) or not BASENAME.fullmatch(name)
                        or item.get("path") != str(folder / name)):
                    item["issue"] = "成果路径不符"
                    continue
                try:
                    info = regular_stat(fd, name)
                    if info is None:
                        item["issue"] = "文件缺失"
                    elif attrs(info) != item.get("attrs"):
                        item["issue"] = "文件已变化"
                except (OSError, ValidationError):
                    item["issue"] = "无法核对文件"
    except (OSError, ValidationError):
        state["directory_issue"] = "成果目录缺失或不可访问，请核对原位置"


def _require_isis_outputs(names, outputs):
    # 每项请求应有独立成果。先保留精确命中，再按最长前缀核对自动后缀与分片。
    actual = {item["name"].lower() for item in outputs}
    available = actual.difference(name.lower() for name in names)
    for name in sorted(names, key=lambda n: len(Path(n).stem), reverse=True):
        if name.lower() in actual:
            continue
        stem = Path(name).stem.lower()
        match = next((n for n in available if n.startswith((stem + ".", stem + "_", stem + "-"))), None)
        if match is None:
            raise ValidationError("命令没有生成请求的输出 " + name)
        available.remove(match)


class CommandJobs:
    def __init__(self, service):
        self.service = service
        self.store = service.store
        self.catalog = service.catalog

    @staticmethod
    def disabled_reason():
        if _landlock_version() < 3:
            return "当前系统缺少 Linux Landlock ABI 3 写入隔离，仅支持浏览命令说明"
        return ""

    def _folder(self, task_id, create=False):
        self.store.get_task(task_id)
        return directory(directory(self.store.data_dir, "commands", create), task_id, create)

    def _run(self, task_id, run_id):
        if not isinstance(run_id, str) or not RUN_ID.fullmatch(run_id):
            raise ValidationError("命令作业编号无效")
        return directory(self._folder(task_id), run_id)

    def _detections(self, task_id, selected, sources):
        """将已选原图绑定到同任务检测成果，绝不按文件名或当前顺序猜测。"""
        required = {s["id"]:s for s in sources}
        found = {}
        for rid in selected:
            run = self._run(task_id, rid)
            state = _state(run)
            if state["name"]!="yolo_crater" or state["status"]!="succeeded":
                raise ValidationError("请选择已完成的 YOLO 撞击坑检测记录")
            plan = document(run/"plan.json")
            records = state.get("detections", [])
            ids = state["params"]["IMAGES"]
            if (plan["task_id"]!=task_id or plan["name"]!=state["name"] or
                    plan["params"]!=state["params"] or plan["argv"]!=state["argv"] or
                    [s["id"] for s in plan["sources"]]!=ids or [d["id"] for d in records]!=ids):
                raise ValidationError("检测记录不一致，请重新检测")
            outputs = {o["name"]:o for o in state["outputs"]}
            for i, original in enumerate(plan["sources"], 1):
                key = original["id"]
                if key not in required:
                    continue
                current = required[key]
                label = Path(current["path"]).name
                if key in found:
                    raise ValidationError(label+" 对应多份检测结果，请只选其中一批")
                if any(original[k]!=current[k] for k in ("path","attrs","metadata")):
                    raise ValidationError(label+" 与检测时的输入不一致，请重新检测")
                name = f"{state['params']['OUTPUT']}-{i:03d}.csv"
                record = records[i-1]
                if (record["csv"]!=name or record["local"]!=original["local"]
                        or not re.fullmatch(r"[0-9a-f]{64}", str(record.get("image_sha256", "")))):
                    raise ValidationError(label+" 与检测表的对应关系已变化，请重新检测")
                # 在工作进程复制原图时复算哈希，无需在预览时读取整幅大图。
                current["sha256"] = record["image_sha256"]
                output = outputs.get(name)
                path = run/"results"/name
                if (not output or str(path)!=output["path"] or path.resolve()!=path or not path.is_file()
                        or attrs(path.stat())!=output["attrs"] or digest(path)!=output["sha256"]):
                    raise ValidationError(label+" 检测表缺失或已变化，请重新检测")
                found[key] = dict(id=rid, path=str(path), attrs=output["attrs"], sha256=output["sha256"],
                                  local=Path(current["local"]).stem+".csv")
        missing = [Path(s["path"]).name for s in sources if s["id"] not in found]
        if missing:
            raise ValidationError("所选检测记录未覆盖这些影像 · " + "、".join(missing))
        return [found[s["id"]] for s in sources]

    def _prior_files(self, task_id, params, sources):
        """按输入记录匹配前次成果，不允许手写路径、错用其他任务或将左右相机颠倒。"""
        adjust = "ADJUSTMENTS" in params
        rid = params["ADJUSTMENTS" if adjust else "FEATURES"]
        run = self._run(task_id, rid)
        state = _state(run)
        accepted = asp_library.BUNDLES if adjust else ("ipfind",)
        if state["status"]!="succeeded" or state["name"] not in accepted:
            raise ValidationError("所选命令结果类型不匹配或尚未成功")
        plan = document(run/"plan.json")
        if (plan["task_id"]!=task_id or plan["name"]!=state["name"]
                or plan["params"]!=state["params"] or plan["argv"]!=state["argv"]):
            raise ValidationError("上次命令记录已变化，请重新运行")
        images = {v["id"]: v for v in plan["sources"] if v["id"] in plan["params"]["IMAGES"]}
        outputs = {o["name"]:o for o in state["outputs"]}
        prior = []
        for source in sources:
            if adjust and not source["local"].endswith(".cub"):
                continue
            original = images.get(source["id"])
            if original is None or any(original[k]!=source[k] for k in ("path","attrs","metadata")):
                raise ValidationError(Path(source["path"]).name+" 与所选运行的输入不一致，请核对或重新运行")
            old = Path(original["local"]).stem
            new = Path(source["local"]).stem
            name = plan["params"]["OUTPUT"]+"-"+old+".adjust" if adjust else old+".vwip"
            local = "adjusted-"+new+".adjust" if adjust else new+".vwip"
            info = outputs.get(name)
            path = run/"results"/name
            if (not info or str(path)!=info["path"] or path.resolve()!=path or not path.is_file()
                    or attrs(path.stat())!=info["attrs"] or digest(path)!=info["sha256"]):
                raise ValidationError("所选命令成果已变更或缺失，请重新运行 "+state["name"])
            prior.append(dict(id=rid,path=str(path),local=local,attrs=info["attrs"],sha256=info["sha256"]))
        if not prior:
            raise ValidationError("未找到可匹配的输入影像")
        extra = [] if adjust else ["--distance-metric","Hamming" if plan["params"]["METHOD"]=="ORB" else "L2"]
        return prior,extra

    def _plan(self, task_id, body, *, flow=None):
        from . import command_library

        task = flow.task if flow else self.store.get_task(task_id)
        if (not isinstance(body, dict) or set(body)-{"expected_revision"} != {"name", "params"}
                or not isinstance(body["params"], dict)):
            raise ValidationError("请指定命令和参数")
        name = body["name"]
        if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", name):
            raise ValidationError("无效的命令名称")
        reason = self.disabled_reason()
        if reason:
            raise ValidationError(reason)
        env = flow.env if flow else self.service.environment()
        custom = command_custom.recognizes(name)
        if "expected_revision" in body and (flow or not name.startswith("custom_")):
            raise ValidationError("仅自定义程序支持核对定义版本")
        prefix = env.get("selected_prefix")
        if custom:
            definition = flow.definitions[name] if flow else command_custom.detail(self.store, prefix, name)
            if "expected_revision" in body and body["expected_revision"] != fingerprint(definition["spec"]):
                raise ConflictError("自定义程序已更新，请刷新命令库后核对参数再预览")
            prefix = definition["prefix"]
        else:
            if not prefix:
                raise ValidationError("请先在「基础配置」中选择科研环境")
            prefix = str(Path(prefix).resolve())
            definition = flow.definitions[name] if flow else command_library.detail(prefix, name)
        if not definition.get("runnable") or definition["name"] != name:
            raise ValidationError(definition.get("reason") or "该命令只支持查询")
        binary, signature = (None, None) if custom else _binary(prefix, name)
        validator = command_custom.validate if custom else command_library.validate
        params = validator(definition if flow else command_library.single_command(definition), body["params"])
        if name == "spiceinit" and params.get("MODEL") and params.get("FROM") == params["MODEL"]:
            raise ValidationError("MODEL 半径模型不能与 FROM 相机影像相同，请核对输入顺序")
        refs = flow.refs if flow else {r["id"]: r for r in self.catalog.references(task_id)}
        engine = definition.get("engine","ISIS")
        sources, outputs, lists, argv = [], [], {}, [binary]
        values = {}
        for field in definition["parameters"]:
            key = field["name"]
            if key not in params:
                continue
            value = params[key]
            if field["mode"] == "input":
                multi = field.get("multiple", False)
                ids = value if multi else [value]
                if (not isinstance(ids, list) or not ids or len(sources) + len(ids) > MAX_FILES
                        or not all(isinstance(i, str) for i in ids)):
                    raise ValidationError(f"请正确选择 {key}，每次最多使用 {MAX_FILES} 个文件")
                locals_ = []
                for product_id in ids:
                    if flow and key in flow.links:
                        source = flow.linked_file(field, len(sources) + 1, product_id)
                    else:
                        source = _input(refs.get(product_id), len(sources) + 1, field)
                    sources.append(source)
                    locals_.append(_native_input(field, source) if engine == "ISIS" else source["local"])
                if multi and engine in ("ASP", "custom") and not field.get("filelist"):
                    value = locals_
                elif multi:
                    value = f"filelist-{len(lists) + 1}.lis"
                    lists[value] = locals_
                else:
                    value = locals_[0]
            elif (custom or engine == "ISIS") and field["mode"] == "file":
                if len(sources) >= MAX_FILES:
                    raise ValidationError(f"单次运行最多使用 {MAX_FILES} 个文件")
                source = (flow.linked_file(field, len(sources) + 1) if flow and key in flow.links
                          else command_custom.attachment(value, len(sources) + 1))
                if engine == "ISIS" and "from_step" not in source and source["path"] != value:
                    raise ValidationError(key + " 请直接选择本机普通文件，不能经由符号链接")
                sources.append(source)
                value = _native_input(field, source) if engine == "ISIS" else source["local"]
            elif field["mode"] == "output":
                _, options = split_output(value, field)
                value = _output(value, field)
                if value.lower() in (other.lower() for other in outputs):
                    raise ValidationError("输出文件名不能重复")
                outputs.append(value)
                value += options
            elif custom and field["mode"] == "directory" and name == "matchcrater":
                continue  # 目录只用于定位配套文件，不传给程序。
            elif name=="matchcrater" and key=="DETECTIONS":
                continue  # 只允许下方通过本任务的检测记录准备输入表。
            elif field["mode"] not in ("value","run") or not isinstance(value, str):
                raise ValidationError("无效的命令参数 " + key)
            values[key] = value
        helpers, extension = {}, {}
        if custom:
            detections = None
            if name=="matchcrater" and params.get("DETECTIONS"):
                detections = (flow.prior("DETECTIONS", sources)[0] if flow else
                              self._detections(task_id, params["DETECTIONS"], sources))
            argv, extension = command_custom.compile_plan(definition, params, values, sources, detections)
            if "crater" in extension:
                outputs = extension["crater"]["outputs"]
            if "yolo" in extension:
                outputs = extension["yolo"]["outputs"]
            if len(sources) > MAX_FILES:
                raise ValidationError(f"单次运行最多使用 {MAX_FILES} 个文件")
        elif engine == "GDAL":
            from . import gdal_library
            argv.extend(gdal_library.compile_args(definition, values))
        elif engine == "ASP":
            args, outputs = asp_library.compile_args(name,values)
            if "ADJUSTMENTS" in values or "FEATURES" in values:
                prior, extra = (flow.prior("ADJUSTMENTS" if "ADJUSTMENTS" in values else "FEATURES", sources)
                                if flow else self._prior_files(task_id, values, sources))
                sources.extend(prior)
                argv.extend(extra)
            argv.extend(args)
            helpers = {tool:_binary(prefix,tool)[1] for tool in asp_library.binaries(name)[1:]}
        else:
            argv.extend(f"{key}={value}" for key,value in values.items())
        data = next((i.get("path") for i in env.get("auxiliary",[]) if i["name"] == "ISISDATA"), None)
        return {
            "task_id": task_id, "revision": task["revision"], "name": name, "params": params,
            "engine": engine, "helpers": helpers, "prefix": prefix, "isisdata": data, "executable": signature, "schema": fingerprint(definition),
            "argv": argv, "sources": sources, "outputs": outputs, "lists": lists, **extension,
        }

    def preview(self, task_id, body):
        plan = self._plan(task_id, body)
        sources = plan["sources"]
        copies = [s for s in sources if "reference" not in s]
        size = sum(s["attrs"][2] for s in copies)
        amount = str(size)+" B"
        for unit, scale in (("kB",1000),("MB",10**6),("GB",10**9)):
            if size>=scale:
                amount = f"{size/scale:.2f} {unit}"
        summary = f"使用 {len(copies)} 个输入副本（{amount}），在独立目录运行，保留原文件。"
        if plan["name"] == "spiceinit" and plan["params"].get("WEB") == "true":
            summary += " 运行时将联网向 ISIS SPICE 服务提交影像标签，返回的几何数据将写入副本。"
        if len(copies) < len(sources):
            summary += f"另有 {len(sources)-len(copies)} 个只读核文件或半径模型，请保留其原始路径。"
        if "crater" in plan:
            job = plan["crater"]
            summary += " " + "、".join(
                stem + " ← " + name + " / " + str(table)
                for (stem, name), table in zip(job["labels"].items(), job["csv"], strict=True)
            )
        elif sources:
            summary += " " + "、".join(s.get("reference", s["local"]) + " ← " + Path(s["path"]).name for s in sources[:8])
            if len(sources) > 8:
                summary += f" 等 {len(sources)} 项"
        if "yolo" in plan:
            summary += f"。检测表 {len(sources)} 份，可直接用于 MatchCrater。汇总 {plan['outputs'][0]}"
        elif plan["engine"] in ("ASP","GDAL","custom"):
            summary += "。主要成果 " + ("、".join(plan["outputs"]) or "见命令日志")
        if plan["engine"]=="custom":
            summary += "。仅运行信任的本机程序，写入限本次作业目录。"
            if plan.get("prefix"):
                summary += "环境 " + plan["prefix"]
        else:
            from .command_products import expects_image
            if expects_image(plan):
                summary += "。最终影像核对通过后自动加入本地输入，不改变勾选。"
        if "crater" in plan:
            argvs = plan["crater"]["argvs"]
            settings = "  ".join(k+"="+v for k,v in plan["params"].items() if k not in ("IMAGES","CSV_DIR","OUTPUT","DETECTIONS"))
            summary += f" · {len(argvs)} 对 · {settings}"
            return {"argv": plan["argv"], "argvs": argvs, "token": fingerprint(plan), "summary": summary}
        return {"argv": plan["argv"], "token": fingerprint(plan), "summary": summary}

    def start(self, task_id, body):
        if not isinstance(body, dict) or set(body) != {"name", "params", "token"}:
            raise ValidationError("请先预览命令")
        plan = self._plan(task_id, {"name": body["name"], "params": body["params"]})
        token = fingerprint(plan)
        if token != body["token"]:
            raise ConflictError("命令、输入、任务或科研环境已变化，请重新预览")
        return self._launch(task_id, plan, token)

    def resume(self, task_id, run_id, *, allocation=None):
        """只重启服务端按原始参数重新编译且与原运行一致的流程。"""
        from .pipelines import Flow

        run = self._run(task_id, run_id)
        state = _state(run)
        if state.get("engine") != "pipeline" or not state.get("plan_hash"):
            raise ValidationError("此记录没有流程断点，请复用参数重新预览")
        if state["status"] not in ("failed", "interrupted", "cancelled", "paused"):
            raise ConflictError("只能续跑已停止、失败或中断的流程")
        previous = document(run / "plan.json")
        if fingerprint(previous) != state["plan_hash"]:
            raise ConflictError("已保存的流程方案发生变化，请点「复用流程」重新检查")
        flow = Flow(self.service, task_id, state["recipe"], steps=previous.get("requested_steps"))
        plan = flow.compile(state["input_ids"], resume_plan=previous)
        token = fingerprint(plan)
        if token != state["plan_hash"]:
            raise ConflictError("任务、输入、命令、科研环境或复用成果已变化，不能续跑。请点「复用流程」重新检查")
        return self._launch(task_id, plan, token, resume=run,allocation=allocation)

    def _launch(self, task_id, plan, token, *, resume=None, allocation=None):
        """已在服务端重新编译并核对预览的单条命令或整条流程，占用同一个计算槽。"""
        folder = self._folder(task_id, True)
        try:
            with locked(folder.parent / "slot.lock", grace=0.35, shared=bool(allocation)) as slot:
                if resume is not None:
                    with locked(resume / "control.lock", wait=True):
                        previous = document(resume / "state.json")
                        if (previous["status"] not in ("failed", "interrupted", "cancelled", "paused")
                                or previous.get("plan_hash") != token):
                            raise ConflictError("运行状态已改变，请刷新运行记录")
                        state = dict(previous, status="queued", message="正在核验已完成步骤",
                                     attempts=previous.get("attempts", 1) + 1, reused_steps=0)
                        for key in ("finished_at", "returncode", "detections", "pair_returncodes"):
                            state.pop(key, None)
                        (resume / "request.json").unlink(missing_ok=True)
                        state.pop("compute",None)
                        if allocation:
                            state["compute"]=allocation
                        return self._spawn(resume, state, token, slot, append=True)
                if shutil.disk_usage(folder).free < sum(s["attrs"][2] for s in plan["sources"] if "reference" not in s) + RESERVE:
                    raise ValidationError("没有足够空间保存独立输入副本及 512 MiB 安全余量")
                run = folder / (allocation["run"] if allocation else uuid.uuid4().hex)
                run.mkdir(mode=0o700)
                atomic_json(run / "plan.json", plan)
                state = {
                    "id": run.name, "task_id": task_id, "created_at": now(), "name": plan["name"], "engine": plan["engine"],
                    "params": plan["params"], "argv": plan["argv"], "status": "queued", "outputs": [],
                    "message": "等待命令启动",
                }
                if "crater" in plan:
                    state["argvs"] = plan["crater"]["argvs"]
                if plan["engine"] == "custom" and plan["name"].startswith("custom_"):
                    state["command_schema"] = plan["schema"]
                if plan["engine"] == "pipeline":
                    from .pipeline_worker import initial_state
                    state.update(initial_state(plan), plan_hash=token, attempts=1, completed_steps=0)
                if allocation:
                    state["compute"]=allocation
                return self._spawn(run, state, token, slot)
        except BlockingIOError as exc:
            raise ConflictError("已有命令或流程运行中，请等待结束或先取消") from exc

    @staticmethod
    def _spawn(run, state, token, slot, *, append=False):
        if (run / "commands.log").is_symlink():
            raise ValidationError("命令日志路径已变化，请重新检查流程")
        with locked(run / "worker.lock") as worker, (run / "commands.log").open("ab" if append else "xb") as log:
            if append:
                log.write(f"\n--- 第 {state['attempts']} 次执行 · {now()} ---\n".encode())
                log.flush()
            atomic_json(run / "state.json", state)
            try:
                proc = subprocess.Popen(
                    [sys.executable, "-B", "-m", "planetary_workbench.command_jobs", str(run),
                     str(slot), str(worker), token],
                    cwd=Path(__file__).resolve().parent.parent, stdin=subprocess.DEVNULL,
                    stdout=log, stderr=subprocess.STDOUT, pass_fds=(slot, worker), start_new_session=True,
                )
            except OSError as exc:
                state.update(status="failed", message="启动后台进程失败", finished_at=now())
                atomic_json(run / "state.json", state)
                raise ValidationError("命令进程未能启动") from exc
            threading.Thread(target=proc.wait, daemon=True).start()
        return _view(run, state)

    def history(self, task_id, *, include_logs=True, issues=None):
        self.store.get_task(task_id)
        if not (self.store.data_dir / "commands" / task_id).exists():
            return []
        result = []
        skipped = 0
        for run in self._folder(task_id).iterdir():
            if RUN_ID.fullmatch(run.name) and not run.is_symlink() and (run / "state.json").is_file():
                try:
                    state = _state(run)
                    if issues is not None and not all(isinstance(state[key], str) and state[key]
                                                      for key in ("created_at", "name", "status")):
                        raise ValidationError("命令记录不完整")
                    if include_logs:
                        _review_outputs(run, state)
                    result.append(_view(run, state) if include_logs else state)
                except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
                    if issues is None:  # 仅界面列表允许跳过，业务调用仍需完整记录。
                        raise
                    skipped += 1
        if skipped:
            issues.append(f"有 {skipped} 条命令与流程记录无法读取，已跳过")
        if include_logs:
            from .command_registration import annotate
            annotate(self.store, task_id, result)
        return sorted(result, key=lambda x: x["created_at"], reverse=True)

    def cancel(self, task_id, run_id, *, pause=False):
        run = self._run(task_id, run_id)
        with locked(run / "control.lock", wait=True):
            state = _state(run)
            if state["status"] not in ACTIVE:
                raise ConflictError("该命令已结束")
            if pause and state.get("engine")!="pipeline":
                raise ValidationError("单条命令没有可暂停的步骤，可选择取消后重新运行")
            atomic_json(run / "request.json", {"action": "pause" if pause else "cancel", "at": now()})
            return _view(run, state)

    def results_directory(self, task_id, run_id):
        run = self._run(task_id, run_id)
        if _state(run)["status"] != "succeeded":
            raise ValidationError("本次命令没有已发布的结果")
        try:
            return directory(run, "results")
        except KeyError as exc:
            raise ValidationError("成果目录缺失，请核对原位置") from exc

    def table(self, task_id, run_id, name):
        if not BASENAME.fullmatch(name) or not name.lower().endswith(".csv"):
            raise ValidationError("请选择 CSV 文件")
        run = self._run(task_id, run_id)
        state = _state(run)
        output = next((o for o in state["outputs"] if o["name"] == name), None)
        if not output or state["status"] != "succeeded" or state.get("engine") not in ("custom", "pipeline"):
            raise ValidationError("仅支持查看自定义程序成功发布的 CSV")
        return command_custom.table(directory(run, "results") / name, output)

    def image(self, task_id, run_id, name):
        run = self._run(task_id, run_id)
        state = _state(run)
        if (state["status"]!="succeeded" or state["name"]!="yolo_crater" or not BASENAME.fullmatch(name)
                or name not in {r["png"] for r in state.get("detections", [])}):
            raise ValidationError("请选择成功检测的预览图")
        output = next((o for o in state["outputs"] if o["name"]==name), None)
        path = directory(run,"results")/name
        yolo_crater.check_png(path)
        if not output or output["path"]!=str(path) or output["attrs"]!=attrs(path.stat()):
            raise ValidationError("预览图已变更或缺失")
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest()!=output["sha256"]:
            raise ValidationError("预览图校验失败")
        return data

    def register(self, task_id, run_id, body):
        if not isinstance(body, dict) or set(body) != {"name"}:
            raise ValidationError("请选择一项命令结果")
        run = self._run(task_id, run_id)
        state = _state(run)
        output = next((o for o in state["outputs"] if o["name"] == body["name"]), None)
        if state["status"] != "succeeded" or not output or not output["importable"] or not BASENAME.fullmatch(output["name"]):
            raise ValidationError("仅支持登记成功命令生成的影像")
        from .command_registration import register_image
        stats = register_image(self.catalog, run, output, custom=state.get("engine") == "custom")
        if not stats["linked"] and not stats["updated"]:
            return {"message": "已在当前任务的本地输入中，保留原勾选 · " + output["name"]}
        return {"message": "已登记到当前任务的本地输入 · " + output["name"]}


class Cancelled(Exception):
    pass


class Worker:
    def __init__(self, run, token):
        self.run = run
        self.state = document(run / "state.json")
        self.token = token
        self.stop = False
        self.last_poll = 0.0
        self.step_label = ""
        self._scratch = ExitStack()

    def save(self, **changes):
        if self.step_label and "message" in changes and changes.get("status") != "succeeded":
            changes["message"] = self.step_label + " · " + changes["message"]
        self.state.update(changes, updated_at=now())
        atomic_json(self.run / "state.json", self.state)

    def poll(self, force=False):
        tick = time.monotonic()
        if self.stop:
            raise Cancelled
        if force or tick - self.last_poll > 0.2:
            self.last_poll = tick
            if (self.run / "request.json").exists():
                raise Cancelled
            if shutil.disk_usage(self.run).free < RESERVE:
                raise ValidationError("剩余空间低于 512 MiB，已停止本次命令")
            if (self.run / "commands.log").stat().st_size > LOG_BYTES:
                raise ValidationError("命令日志超过 64 MiB，已停止")

    def copy(self, source):
        path = Path(source["path"])
        expected = source["attrs"]
        target = self.files / source["local"]
        if path.resolve() != path or not path.is_file() or attrs(path.stat()) != expected:
            raise ValidationError(path.name + " 已变化，请重新导入并预览")
        sha = hashlib.sha256()
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as original, target.open("xb") as out:
            if attrs(os.fstat(fd)) != expected:
                raise ValidationError("制作副本之前输入已变化")
            while block := original.read(4 * 1024**2):
                self.poll()
                out.write(block)
                sha.update(block)
            if attrs(os.fstat(fd)) != expected or attrs(path.stat()) != expected:
                raise ValidationError("制作副本时输入已变化")
        if source.get("sha256") and source["sha256"]!=sha.hexdigest():
            raise ValidationError("复制时前次命令成果已变化")
        return attrs(target.stat()), sha.hexdigest()

    def execute(self, plan):
        self.started = time.monotonic()
        if plan.get("engine") == "custom":
            command_custom.verify(plan["tools"])
            env = command_custom.environment(plan, self.work)
            if "crater" in plan:
                self.run_crater(plan, env)
            elif "yolo" in plan:
                self.save(message="正在加载本机 YOLO 模型")
                self.invoke(plan["argv"], env, progress=self.files/".progress.json")
                command_custom.verify(plan["tools"])
                self.save(message="正在校验检测表及对应影像")
                records = yolo_crater.finish(self.files, plan["yolo"], self.poll)
                self.state["detections"] = records
                total = sum(r["count"] for r in records)
                empty = sum(r["count"]==0 for r in records)
                self.outcome = f"{len(records)} 景 · 检测到 {total} 个候选坑 · {records[0]['device']}"
                if empty:
                    self.outcome += f" · {empty} 景无候选"
            else:
                self.save(message="正在执行 " + plan["name"])
                self.invoke(plan["argv"], env)
            return
        env = isolated_environment(plan["prefix"], plan["isisdata"], str(self.work), {})
        if plan.get("engine") == "GDAL":
            env.update(PROJ_NETWORK="OFF", GDAL_PAM_ENABLED="NO", GDAL_VRT_ENABLE_PYTHON="NO",
                       GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR", GDAL_SKIP="VRT WMS WCS WMTS")
        env.update(XDG_CACHE_HOME=str(self.work), XDG_CONFIG_HOME=str(self.work), LC_ALL="C.UTF-8")
        if not plan["isisdata"]:
            env.pop("ISISDATA", None)
        if _binary(plan["prefix"], plan["name"]) != (plan["argv"][0], plan["executable"]):
            raise ValidationError("命令文件在预览后发生变化")
        self.poll(True)
        for tool, signature in plan.get("helpers",{}).items():
            if _binary(plan["prefix"],tool)[1]!=signature:
                raise ValidationError(tool+" 在预览后发生变化")
        self.save(message="正在执行 " + plan["name"])
        if plan.get("engine") == "ISIS":
            with isis_scratch(env, self.work) as safe_env:
                self.invoke(plan["argv"], safe_env)
        else:
            self.invoke(plan["argv"], env)

    def run_crater(self, plan, env):
        from . import matchcrater

        job = plan["crater"]
        self.save(message="正在检查正射影像网格和撞击坑检测表")
        for image in job["images"]:
            with (self.files / ("." + Path(image).stem + ".json")).open("xb") as header:
                self.invoke([job["gdalinfo"], "-json", "-nomd", image], env, output=header)
        matchcrater.prepare(self.files, job)
        self.state["pair_returncodes"] = []
        for i, argv in enumerate(job["argvs"], 1):
            left, right = job["pairs"][i-1]
            progress = f"撞击坑匹配 {i}/{len(job['pairs'])} · {job['labels'][left]} ↔ {job['labels'][right]}"
            self.save(message=progress)
            print(progress, flush=True)
            command_custom.verify(plan["tools"])
            self.invoke(argv, env, allow_empty_pair=True)
            self.state["pair_returncodes"].append(self.state["returncode"])
        self.outcome = matchcrater.finish(self.files, job)
        self.state["returncode"] = 0
        print(self.outcome, flush=True)

    def invoke(self, argv, env, *, output=None, allow_empty_pair=False, progress=None):
        from .production_worker import stop_group

        self.poll(True)
        from .compute_resources import command_environment
        proc = subprocess.Popen(
            argv, cwd=self.files, env=command_environment(self.state,env), start_new_session=True,
            stdin=subprocess.DEVNULL, stdout=output or sys.stdout, stderr=sys.stdout,
            pass_fds=getattr(self, "scratch_lease", ()), preexec_fn=lambda: _restrict_writes(self.work),
        )
        try:
            while proc.poll() is None:
                self.poll()
                if progress is not None and progress.is_file() and not progress.is_symlink() and progress.stat().st_size<4096:
                    message = document(progress).get("message")
                    if isinstance(message, str) and not self.state["message"].endswith(message[:256]):
                        self.save(message=message[:256])
                if time.monotonic() - self.started > 8 * 3600:
                    raise ValidationError("单条命令超过 8 小时时限")
                if output is not None and os.fstat(output.fileno()).st_size > 4*1024**2:
                    raise ValidationError("影像头部过大，无法检查正射网格")
                try:
                    proc.wait(timeout=0.2)
                except subprocess.TimeoutExpired:
                    pass
        except BaseException:
            stop_group(proc)
            raise
        self.state["returncode"] = proc.returncode
        self.poll(True)
        if proc.returncode == 255 and allow_empty_pair:
            from . import matchcrater
            if matchcrater.no_candidates(self.files, argv):
                print("当前像对无有效候选，已记入像对汇总", flush=True)
                return
        if proc.returncode:
            raise ValidationError(f"{Path(argv[0]).name} 返回 {proc.returncode}，请查看命令日志")

    def collect(self, plan, originals):
        """核验并暂存常规输出及确实被编辑的副本，排除未变更输入、工作列表和例行日志。"""
        publish = self.work / "publish"
        publish.mkdir()
        results = self.run / "results"
        outputs = []
        asp = plan.get("engine")=="ASP"
        custom = plan.get("engine")=="custom"
        expected = set(plan["outputs"])
        for path in sorted(self.files.iterdir(), key=lambda p:((asp or custom) and p.name not in expected, p.name)):
            if path.name in plan["lists"] or path.name.lower() == "print.prt" or path.name.startswith("."):
                continue
            self.poll()
            if (custom or asp) and not path.is_symlink() and path.name not in expected:
                # 工作副本和中间目录不发布。ASP 还会生成依赖临时路径的 VRT 和额外工具日志。
                if path.name in originals or path.is_dir() or (path.is_file() and path.stat().st_size==0):
                    continue
                if asp and (path.suffix.lower()==".vrt" or "-log-" in path.name):
                    continue
            if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
                raise ValidationError("工具生成了非独立常规文件，未发布")
            old = originals.get(path.name)
            if old and old[0] == attrs(path.stat()):
                continue
            checksum = digest(path, self.poll)
            if old and old[1] == checksum:
                continue
            if not BASENAME.fullmatch(path.name) or ".." in path.name or len(outputs) >= MAX_FILES:
                raise ValidationError("工具输出文件名称不符合要求或数量过多")
            target = publish / path.name
            path.rename(target)
            info = target.stat()
            if info.st_size == 0:
                raise ValidationError("命令生成空文件 " + path.name)
            with target.open("rb") as stream:
                os.fsync(stream.fileno())
            outputs.append({
                "name": target.name, "path": str(results / target.name), "attrs": attrs(info),
                "size": info.st_size, "sha256": checksum, "importable": _importable(target, custom=custom, poll=self.poll),
            })
        if asp or custom or plan.get("engine") == "GDAL":
            for name in plan["outputs"]:
                output = next((o for o in outputs if o["name"]==name),None)
                if not output and plan["name"]=="ipmatch":
                    raise ValidationError("未生成匹配文件 " + name + "，请检查影像重叠、特征点数量及匹配阈值")
                if custom and output and not output["importable"] and Path(name).suffix.lower() in (".tif", ".tiff"):
                    raise ValidationError("自定义程序生成的 TIFF 目录或数据块不完整，请检查输出 · " + name)
                if not output or (Path(name).suffix.lower() in EXTENSIONS and not output["importable"]):
                    label = "自定义程序" if custom else plan["engine"]
                    raise ValidationError(f"未生成有效的 {label} 成果 " + name)
        else:
            _require_isis_outputs(plan["outputs"], outputs)
        if "yolo" in plan:
            for record in self.state["detections"]:
                record["image_sha256"] = originals[record["local"]][1]
        return publish, outputs

    def stage(self, plan, work):
        """执行一个隔离步骤。流程和单命令共用副本、工具、日志和成果检查。"""
        from .data_inventory import record_use

        self.work = work
        self.files = directory(self.work, "files", True)
        originals = {s["local"]: self.copy(s) for s in plan["sources"] if "reference" not in s}
        for name, names in plan["lists"].items():
            (self.files / name).write_text("\n".join(names) + "\n")
        paths = [s["path"] for s in plan["sources"] if "from_step" not in s]
        record_use(self.run.parents[2], paths, plan["task_id"])
        _verify_references(plan)
        self.execute(plan)
        _verify_references(plan)
        self.save(message="正在核验并保存结果")
        return self.collect(plan, originals)

    def publish(self, publish, outputs, message):
        results = self.run / "results"
        with locked(self.run / "control.lock", wait=True):
            self.poll(True)
            if results.exists() or results.is_symlink():
                raise ValidationError("同名结果目录已存在，未覆盖")
            publish.rename(results)
            self.complete(outputs, message)

    def complete(self, outputs, message):
        # The result directory is committed. Release the input copies and
        # workspace lease before exposing success to the history/queue.
        try:
            self._scratch.close()
        except OSError:
            # Cleanup cannot undo the rename. Do not advertise a failed
            # command that could then be run again over committed results.
            message += " · 成果已保存，临时文件未能全部清理，请检查作业目录"
        # 成功发布是唯一自动入口。先落盘计算终态，登记故障不能让队列重跑命令。
        images = []
        if any(item.get("importable") for item in outputs):
            try:
                from .command_products import final_images
                images = final_images(self.plan, outputs)
            except Exception:
                self.state["auto_register"] = dict(active=False, added=0, failed=0,
                    message="无法确认最终影像，请核对后手动登记")
        if images:
            self.state["auto_register"] = dict(active=True, added=0, failed=0, message="正在核对最终影像并加入本地输入")
        self.save(status="succeeded", outputs=outputs, message=message, finished_at=now())
        if images:
            try:
                from .command_registration import published
                receipt = published(self.run, self.plan, self.token, images)
            except Exception:
                receipt = dict(active=False, added=0, failed=len(images),
                               message="无法自动加入本地输入，请核对任务目录后手动登记")
            try:
                self.save(auto_register=receipt)
            except Exception:
                # 保留已发布的成功状态。锁释放后历史页按目录实际关联提示核对。
                pass

    def run_command(self):
        try:
            if self.state.get("compute"):
                from .compute_resources import bind
                bind(self.state)
            plan = document(self.run / "plan.json")
            if (fingerprint(plan) != self.token or plan["task_id"] != self.run.parent.name
                    or self.state["id"] != self.run.name or self.state["argv"] != plan["argv"]):
                raise ValidationError("预览和实际命令记录不一致")
            self.plan = plan
            self.poll(True)
            self.save(status="running", started_at=now(), message="正在准备输入副本")
            with self._scratch:
                work, self.scratch_lease = self._scratch.enter_context(workspace(self.run))
                if plan["engine"] == "pipeline":
                    from .pipeline_worker import run_pipeline
                    run_pipeline(self, plan, Path(work))
                else:
                    publish, outputs = self.stage(plan, Path(work))
                    message = f"完成 · {len(outputs)} 个文件" if outputs else "命令完成，结果见日志"
                    if "crater" in plan or "yolo" in plan:
                        message = self.outcome
                    self.publish(publish, outputs, message)
        except Cancelled:
            pause=(self.state.get("engine")=="pipeline" and (self.run/"request.json").is_file()
                   and document(self.run/"request.json").get("action")=="pause")
            self.save(status="paused" if pause else "cancelled",
                      message="已暂停，继续时核对已完成步骤" if pause else "命令已取消，未发布结果", finished_at=now())
        except Exception as exc:
            message = storage_hint(exc) or str(exc)[:1500] or type(exc).__name__
            self.save(status="failed", message=message, finished_at=now())
            try:
                print(message, flush=True)
            except OSError:
                pass  # 日志不可写时保留已登记的失败状态。


def main():
    run = Path(sys.argv[1])
    if run.resolve() != run or not RUN_ID.fullmatch(run.name):
        raise ValidationError("命令作业目录无效")
    shared=document(run/"state.json").get("compute",{}).get("shared")
    with worker_locks(run, run.parents[1] / "slot.lock", sys.argv[2:4], shared=shared):
        _run_locked(run, sys.argv[4])


def _run_locked(run, token):
    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    for kind, limit in ((resource.RLIMIT_AS, 12 * 1024**3), (resource.RLIMIT_FSIZE, 24 * 1024**3)):
        soft, hard = resource.getrlimit(kind)
        if soft == resource.RLIM_INFINITY or soft > limit:
            resource.setrlimit(kind, (limit, hard))
    os.nice(5)
    worker = Worker(run, token)

    def shutdown(*_):
        worker.stop = True

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    worker.run_command()


if __name__ == "__main__":
    main()
