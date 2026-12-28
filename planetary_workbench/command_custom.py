"""将自定义程序和本机撞击坑工具接入命令作业，只有预览通过后才启动本机工具。"""
import csv
import io
import os
from pathlib import Path
import re
import stat

from .archive_files import attrs
from .domain import ValidationError
from .production import digest
from . import custom_library, extensions, matchcrater, yolo_crater


_BUILTINS = {"matchcrater": matchcrater, "yolo_crater": yolo_crater}


def recognizes(name):
    return isinstance(name, str) and (name in _BUILTINS or name.startswith("custom_"))


def commands(store, prefix):
    for adapter in _BUILTINS.values():
        entry = extensions.detail(store.data_dir, prefix, adapter)
        yield {k: entry[k] for k in ("engine", "name", "title", "brief", "category", "runnable", "reason")}
    yield from custom_library.commands(store)


def detail(store, prefix, name):
    if name in _BUILTINS:
        return extensions.detail(store.data_dir, prefix, _BUILTINS[name])
    return custom_library.detail(store, name)


def validate(definition, params, partial=False):
    adapter = _BUILTINS.get(definition["name"], custom_library)
    return adapter.validate(definition, params, partial=partial)


def signature(path):
    """记录实际文件和解析后的路径，启动时仍用注册的路径以保留虚拟环境。"""
    try:
        resolved = Path(path).resolve(strict=True)
        info = resolved.stat()
        if stat.S_ISREG(info.st_mode):
            return [str(resolved), *attrs(info)]
    except (ValueError, RuntimeError, OSError):
        pass
    raise ValidationError(f"请检查文件是否存在且可用 · {path}")


def attachment(path, number, *, crater=False):
    if not Path(path).is_absolute():
        raise ValidationError("配套文件需要本机绝对路径")
    resolved, *identity = signature(path)
    suffix = Path(path).suffix.lower()
    if suffix and not re.fullmatch(r"\.[a-z0-9_-]{1,24}", suffix):
        raise ValidationError("配套文件的扩展名无效")
    local = f"input-{number:03d}.csv" if crater else f"input-{number:03d}{suffix}"
    return dict(path=resolved, local=local, attrs=identity)


def compile_plan(definition, params, values, sources, detections=None):
    """多对匹配展开为多次固定程序调用。所有配置、配套文件和工具签名参与预览。"""
    launcher = definition["argv_prefix"]
    tools = [p for p in launcher if Path(p).is_absolute()]
    extra = {}
    if definition["name"] == "yolo_crater":
        tools = definition["tools"]
        argv, extra["yolo"] = yolo_crater.plan(definition, params, sources)
    elif definition["name"] == "matchcrater":
        crater = matchcrater.plan(definition, params, sources, detections)
        if len(crater["csv"]) != len(sources):
            raise ValidationError("每幅影像都需要一份对应的检测 CSV")
        if detections:
            sources.extend(detections)
        else:
            for index, csv_path in enumerate(crater["csv"], 1):
                sources.append(attachment(csv_path, index, crater=True))
        extra["crater"] = crater
        if crater.get("gdalinfo"):
            tools.append(crater["gdalinfo"])
        argv = crater["argvs"][0]
    else:
        argv = [*launcher, *custom_library.compile_args(definition, values)]
    extra["tools"] = {path: signature(path) for path in tools}
    return argv, extra


def verify(tools):
    for path, expected in tools.items():
        if signature(path) != expected:
            raise ValidationError(f"程序或脚本在预览后发生变化，请重新预览 · {path}")


def environment(plan, work):
    """仅带入所需的本地环境信息。无科研前缀的自定义程序亦可运行。"""
    prefix = plan["prefix"]
    bins = [str(Path(plan["argv"][0]).parent), "/usr/local/bin", "/usr/bin", "/bin"]
    env = dict(HOME=str(work), TMPDIR=str(work), XDG_CACHE_HOME=str(work), XDG_CONFIG_HOME=str(work),
               LC_ALL="C.UTF-8", PYTHONDONTWRITEBYTECODE="1", PYTHONNOUSERSITE="1",
               OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", GDAL_PAM_ENABLED="NO", PROJ_NETWORK="OFF")
    if prefix:
        bins.insert(0, str(Path(prefix)/"bin"))
        env.update(CONDA_PREFIX=prefix, ISISROOT=prefix)
        for key, name in (("GDAL_DATA","gdal"), ("PROJ_DATA","proj")):
            folder = Path(prefix)/"share"/name
            if folder.is_dir():
                env[key] = str(folder)
        if plan.get("isisdata"):
            env.update(ISISDATA=plan["isisdata"], SPICEROOT=plan["isisdata"])
    env["PATH"] = os.pathsep.join(dict.fromkeys(bins))
    if "yolo" in plan:
        env.update(MALLOC_ARENA_MAX="2", OMP_NUM_THREADS=plan["params"]["THREADS"])
    if "crater" in plan and prefix:
        # 搬迁后的 MatchCrater 可能保留编译机路径。仅在该作业中补充本机科研库目录。
        library = Path(prefix) / "lib"
        if library.is_dir() and not any(c in str(library) for c in (":", ";")):
            env["LD_LIBRARY_PATH"] = str(library)
    return env


def table(path, output):
    """只读已发布、未变更的 CSV，限制网页一次展示的行列及单元格大小。"""
    if output["size"] > 32*1024**2:
        raise ValidationError("CSV 超过 32 MiB，请从成果目录打开")
    if (path.resolve()!=path or not path.is_file() or str(path)!=output["path"]
            or attrs(path.stat())!=output["attrs"] or digest(path)!=output["sha256"]):
        raise ValidationError("命令成果已变更或缺失")
    try:
        with path.open("rb") as stream:
            buf = stream.read(1024**2+1)
            if attrs(os.fstat(stream.fileno())) != output["attrs"]:
                raise ValidationError("读取时命令成果已变化，请核对原始文件")
        truncated = len(buf)>1024**2
        if truncated:
            buf = buf[:1024**2].rpartition(b"\n")[0]
        reader = csv.reader(io.StringIO(buf.decode("utf-8-sig"), newline=""), strict=True)
        headers = next(reader, [])
        if not headers or len(headers)>100 or any(len(h)>512 for h in headers):
            raise ValidationError("请在成果目录查看原始表格，表头为空或超出预览范围")
        rows = []
        for row in reader:
            if not row:
                continue
            if len(rows)==100 or len(row)>100 or any(len(v)>2048 for v in row):
                truncated = True
                break
            rows.append(row)
        return dict(headers=headers, rows=rows, truncated=truncated)
    except (csv.Error, UnicodeError) as exc:
        raise ValidationError("仅支持预览 UTF-8 编码的 CSV 表格，请在成果目录查看原文件") from exc
