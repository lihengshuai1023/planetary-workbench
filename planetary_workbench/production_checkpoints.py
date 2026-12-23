"""按运行保存算法内部进度。未完成的算法文件不进入 results 或下游步骤。"""

import hashlib
import os
import re
import shutil
import tempfile
import uuid
from pathlib import Path

from .archive_files import attrs
from .auditstate import atomic_json, fingerprint
from .domain import ValidationError
from .production import MAX_DOCUMENT, checkpoint_info, digest, directory, document, parent_hashes

# ASP 3.7 的 stop-point 是开区间。BM 不运行第 2 阶段，MGM 的融合有时直接
# 生成精化瓦片，故两者都将 2、3 合并为一个边界。最后一次调用保留 MGM 的合并清理。
STAGES = (
    (0, 1, "预处理与配准", ("L", "R")),
    (1, 2, "密集匹配", ("D",)),
    (2, 4, "融合与亚像元细化", ("RD",)),
    (4, 5, "视差过滤", ("F",)),
    (5, None, "三角交会", ("PC",)),
)


def binding(ctx, parameters):
    """不以路径或时间戳单独识别续算输入。父步骤已由 worker 完整回读。"""
    return fingerprint({
        "schema": 1,
        "run": ctx.run.name,
        "plan": ctx.state["hash"],
        "inputs": ctx.state["input_hashes"],
        "step": ctx.step,
        "parents": parent_hashes(ctx.step, ctx.state["completed"]),
        "parameters": parameters,
    })


def _root(ctx, kind):
    return directory(directory(ctx.run, "checkpoints", True), getattr(ctx,"branch",None) or kind, True)


def clear(ctx, kind):
    """仅在步骤已原子发布后清除本工作台的内部副本，旧运行没有检查点。"""
    if kind not in ("stereo", "mosaic", "dem", "ortho", "geometry"):
        return
    base = ctx.run / "checkpoints"
    folder = base / (getattr(ctx,"branch",None) or kind)
    if folder.is_dir() and folder.resolve() == folder:
        shutil.rmtree(folder, ignore_errors=True)


def _path(base, name):
    path = Path(name)
    if path.is_absolute() or not path.parts or ".." in path.parts or path.as_posix() != name:
        raise ValidationError("立体中间文件路径无效")
    return base / path


def _copy(src, target, poll, expected=None):
    sha = hashlib.sha256()
    with src.open("rb") as source, target.open("xb") as dest:
        while block := source.read(4 * 1024**2):
            poll()
            sha.update(block)
            dest.write(block)
        if expected is None:
            dest.flush()
            os.fsync(dest.fileno())
    value = sha.hexdigest()
    if expected is not None and value != expected:
        raise ValidationError("立体中间文件摘要不符 " + target.name)
    return value


def _check_stage(pair, stage):
    for suffix in STAGES[stage][3]:
        output = pair / ("run-" + suffix + ".tif")
        if not output.is_file() or not output.resolve().is_relative_to(pair):
            raise ValidationError("立体子阶段缺少 " + output.name)
        with output.open("rb") as stream:
            magic = stream.read(16)
        # parallel_stereo 在最终合并前对瓦片使用扩展名为 .tif 的 VRT。
        tiff = len(magic) >= 8 and magic[:4] in (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+")
        if not tiff and not (suffix in ("D", "RD") and magic.startswith(b"<VRTDataset")):
            raise ValidationError("立体子阶段输出格式不符 " + output.name)


def _save(ctx, key, stage, previous, reused):
    """新快照完备后才切换指针。只在两个只读快照之间共享未变化的文件。"""
    root = _root(ctx, "stereo")
    folder = directory(root, uuid.uuid4().hex, True)
    pair = ctx.work / "pair"
    files, links = {}, {}
    size = 0
    try:
        if pair.resolve() != pair:
            raise ValidationError("立体步骤工作目录无效")
        for src in sorted(pair.rglob("*")):
            name = src.relative_to(pair).as_posix()
            if src.is_symlink():
                # 只记录相对位置，恢复到新工作区后再重建，避免写入快照。
                real = src.resolve(strict=True)
                if not real.is_relative_to(pair) or not real.is_file():
                    raise ValidationError("立体瓦片链接指向工作目录之外")
                links[name] = real.relative_to(pair).as_posix()
                continue
            if src.is_dir():
                continue
            if not src.is_file():
                raise ValidationError("立体中间文件不是普通文件")
            ctx.poll()
            info = src.stat()
            record = {"index": len(files), "attrs": attrs(info)}
            target = folder / str(record["index"])
            old = previous["files"].get(name) if previous else None
            if old and old["attrs"] == record["attrs"]:
                stored = previous["folder"] / str(old["index"])
                if stored.is_symlink() or not stored.is_file():
                    raise ValidationError("上个立体检查点已发生变化")
                try:
                    os.link(stored, target, follow_symlinks=False)
                    record["sha256"] = old["sha256"]
                except OSError:
                    # 工作台可能位于不支持硬链接的外置磁盘。
                    record["sha256"] = _copy(src, target, ctx.poll)
            else:
                record["sha256"] = _copy(src, target, ctx.poll)
            if attrs(src.stat()) != record["attrs"]:
                raise ValidationError("保存立体检查点期间文件已变化")
            files[name] = record
            size += info.st_size
        manifest = {
            "key": key,
            "stage": stage,
            "files": files,
            "links": links,
            "commands": [
                c for c in ctx.commands if c.get("matcher_stage") or Path(c["argv"][0]).name in ("stereo", "parallel_stereo")
            ],
        }
        path = folder / "index.json"
        atomic_json(path, manifest)
        if path.stat().st_size > MAX_DOCUMENT:
            raise ValidationError("立体检查点文件数量过多，请缩小窗口")
        checkpoint = dict(kind="stereo", id=folder.name, sha256=digest(path), bytes=size,
                          completed=stage + 1, total=len(STAGES), label=STAGES[stage][2], reused=reused)
        ctx.save(checkpoint=checkpoint)
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    if previous:
        shutil.rmtree(previous["folder"], ignore_errors=True)
    return {"files": files, "folder": folder}


def _restore(ctx, key):
    point = checkpoint_info(ctx.state.get("checkpoint"))
    if not point or point.get("kind") != "stereo":
        return 0, None
    try:
        if not re.fullmatch("[0-9a-f]{32}", point["id"]):
            raise ValidationError("检查点编号无效")
        folder = directory(_root(ctx, "stereo"), point["id"])
        path = folder / "index.json"
        manifest = document(path)
        if digest(path) != point["sha256"] or manifest["key"] != key:
            raise ValidationError("检查点与冻结方案或本次窗口不一致")
        stage = manifest["stage"]
        if point["total"] != len(STAGES) or not 0 <= stage < len(STAGES) - 1 or stage + 1 != point["completed"]:
            raise ValidationError("检查点阶段不符")
        commands = manifest["commands"]
        if len(commands) != stage + 1 or any(c.get("returncode", 0) for c in commands):
            raise ValidationError("检查点工具记录不完整")
        # 先完整校验到隔离副本；任何一项不通过，整个算法使用干净的新目录重算。
        with tempfile.TemporaryDirectory(dir=ctx.work) as temp:
            base = Path(temp) / "pair"
            base.mkdir()
            files = manifest["files"]
            for name, record in files.items():
                target = _path(base, name)
                index = record["index"]
                if type(index) is not int or not 0 <= index < len(files):
                    raise ValidationError("立体文件索引无效")
                source = folder / str(index)
                if source.is_symlink() or not source.is_file() or source.stat().st_size != record["attrs"][2]:
                    raise ValidationError("立体文件长度不符或文件缺失")
                target.parent.mkdir(parents=True, exist_ok=True)
                _copy(source, target, ctx.poll, record["sha256"])
                record["attrs"] = attrs(target.stat())
            for name, relative in manifest["links"].items():
                if relative not in files:
                    raise ValidationError("立体瓦片引用没有对应文件")
                link = _path(base, name)
                link.parent.mkdir(parents=True, exist_ok=True)
                link.symlink_to(os.path.relpath(_path(base, relative), link.parent))
            _check_stage(base, stage)
            base.rename(ctx.work / "pair")
    except (KeyError, IndexError, AttributeError, OSError, TypeError, ValueError) as exc:
        ctx.log("立体检查点校验失败，从预处理重算 · " + str(exc))
        ctx.save(checkpoint=None)
        return 0, None
    count = stage + 1
    ctx.commands.extend(commands)
    ctx.save(checkpoint={**point, "reused": count})
    ctx.log(f"已核验并复用立体前 {count} 个子阶段，从{STAGES[count][2]}继续")
    return count, {"folder": folder, "files": files}


def run_stereo(ctx, tool, args):
    key = binding(ctx, {"tool": tool, "args": args, "stages": STAGES})
    start, previous = _restore(ctx, key)
    for stage in range(start, len(STAGES)):
        first, stop, label, _ = STAGES[stage]
        ctx.poll(True)
        ctx.phase = f"{stage + 1}/{len(STAGES)} · {label}"
        stop = stop or (7 if tool == "parallel_stereo" else 6)
        ctx.command(tool, "--entry-point", str(first), "--stop-point", str(stop), *args)
        _check_stage(ctx.work / "pair", stage)
        if stage < len(STAGES) - 1:
            ctx.save(activity="正在保存立体检查点 · " + label)
            previous = _save(ctx, key, stage, previous, start)
            ctx.poll(True)
    ctx.phase = None
    return start


def mosaic_folder(ctx, request):
    code = Path(__file__).with_name("production_raster.py")
    key = binding(ctx, {"request": request, "renderer": digest(code)})
    return directory(_root(ctx, "mosaic"), key, True)


def progress(ctx):
    """外部 GDAL 子进程是唯一的瓦片写入者，进度仅用于显示，不作为复用依据。"""
    folder = getattr(ctx, "mosaic_cache", None)
    if folder is None:
        return None
    try:
        data = document(folder / "progress.json")
        values = {k: data[k] for k in ("completed", "total", "bytes", "reused")}
        return checkpoint_info({"kind": "mosaic", "label": "镶嵌分块", **values})
    except (KeyError, OSError, ValueError):
        pass
    return None
