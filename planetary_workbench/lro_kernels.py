"""按观测时间从 NASA NAIF 的 LRO PDS 卷选取重建核。仅在显式勾选后联网。"""

import csv
from collections import deque
from concurrent.futures import CancelledError, ThreadPoolExecutor, wait
import hashlib
import http.client
import io
import os
import re
import threading
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

from .archive_files import attrs
from .auditstate import atomic_json
from .data_inventory import reserve_auxiliary
from .domain import ValidationError
from .environment import small_json

VOLUME = "https://naif.jpl.nasa.gov/pub/naif/pds/data/lro-l-spice-6-v1.0/lrosp_1000/"
KINDS = {"lrolc": ("ck", "bc"), "lrosc": ("ck", "bc"), "lrorg": ("spk", "bsp")}
LIMIT = 2 * 1024**2
MAX_FILE = 1024**3
BLOCK = 4 * 1024**2
PREFETCH = 4


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise ValidationError("核文件归档发生重定向，未跟随")


def _url(name):
    kind = name.split("_", 1)[0]
    if kind not in KINDS:
        raise ValidationError("不支持的 LRO 归档文件")
    folder, ext = KINDS[kind]
    if not re.fullmatch(rf"{kind}_\d{{7}}_\d{{7}}_v\d{{2}}\.{ext}", name):
        raise ValidationError("LRO 核文件名无效")
    return f"{VOLUME}data/{folder}/{name}"


def _open(url, headers=None):
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "LunarWorkbench/LRO-SPICE", "Accept-Encoding": "identity", **(headers or {})},
    )
    response = urllib.request.build_opener(NoRedirect()).open(req, timeout=30)
    if response.geturl() != url or response.headers.get("Content-Encoding", "identity") != "identity":
        response.close()
        raise ValidationError("核文件归档地址或编码发生变化")
    return response


def _listing(url, label):
    try:
        with _open(url) as response:
            data = response.read(LIMIT + 1)
            length = response.headers.get("Content-Length")
            if (response.status != 200 or not data or len(data) > LIMIT
                    or (length is not None and length != str(len(data)))):
                raise ValidationError(label + "响应状态或长度异常，请重新检查")
    except (http.client.HTTPException, TimeoutError) as exc:
        raise ValidationError(label + "读取中断，请稍后重新检查") from exc
    return data


def _read_index(filename):
    return _listing(VOLUME + "index/" + filename, "LRO 索引表")


def _utc(value):
    dt = datetime.fromisoformat(value.strip())
    return dt.astimezone(UTC).replace(tzinfo=None) if dt.tzinfo else dt


def parse_index(index, checksums):
    hashes = {}
    for line in checksums.decode("ascii").splitlines():
        pair = line.split()
        if len(pair) == 2 and re.fullmatch("[a-f0-9]{32}", pair[0]):
            if pair[1] in hashes:
                raise ValidationError("LRO 摘要表含重复路径")
            hashes[pair[1]] = pair[0]
    if hashlib.md5(index, usedforsecurity=False).hexdigest() != hashes.get("index/index.tab"):
        raise ValidationError("LRO 索引和官方校验表不一致，请稍后重新查询")
    result = []
    for fields in csv.reader(io.StringIO(index.decode("ascii"))):
        if (
            len(fields) != 10
            or fields[3].strip() != "LRO-L-SPICE-6-V1.0"
            or fields[9].strip() != "lrosp_1000"
        ):
            continue
        name = fields[8].strip()
        if name.split("_", 1)[0] not in KINDS:
            continue
        try:
            key = _url(name)[len(VOLUME) :]
            start, stop = (_utc(value) for value in fields[:2])
        except ValueError:
            continue
        if stop < start:
            continue
        if fields[2].strip() != key.rsplit(".", 1)[0] + ".lbl" or key not in hashes:
            continue
        result.append(
            {"name": name, "start": start.isoformat(), "stop": stop.isoformat(), "md5": hashes[key]}
        )
    if not result:
        raise ValidationError("未能从 LRO 归档提取有校验值的姿态与轨道索引")
    return result


def choose(index, image, kinds=KINDS):
    start, stop = _utc(image["start"]), _utc(image["stop"])
    if stop < start:
        raise ValidationError("影像观测结束时间早于开始时间，请核对影像标签")
    selected = {}
    for key in kinds:
        matches = [
            item
            for item in index
            if item["name"].startswith(key + "_")
            and _utc(item["start"]) <= start
            and stop <= _utc(item["stop"])
        ]
        if not matches:
            raise ValidationError(
                f"{image['product_id']} 没有覆盖整景时间的 {key} 归档核。请接入完整本地索引或已初始化 CUB"
            )

        def balance(item):
            margin = min(start - _utc(item["start"]), _utc(item["stop"]) - stop)
            return margin, int(item["name"].split("_v")[1][:2])

        selected[key] = max(matches, key=balance)
    return selected


def folder_for(data_dir):
    folder = Path(data_dir) / "lro-spice"
    if folder.is_symlink() or folder.resolve() != folder:
        raise ValidationError("LRO 核缓存目录不能为符号链接")
    folder.mkdir(mode=0o700, exist_ok=True)
    return folder


def _probe(item):
    with _open(_url(item["name"]), {"Range": "bytes=0-1023"}) as r:
        span = re.fullmatch(r"bytes 0-1023/(\d+)", r.headers.get("Content-Range", ""))
        magic = b"DAF/CK" if item["name"].endswith(".bc") else b"DAF/SPK"
        head = r.read(1024) if r.status == 206 and span else b""
        if len(head) != 1024 or not head.startswith(magic) or r.read(1):
            raise ValidationError("LRO 核文件的范围或文件头无效")
        return int(span[1])


def _target(folder, item):
    _url(item["name"])
    if not re.fullmatch("[a-f0-9]{32}", item["md5"]):
        raise ValidationError("LRO 文件摘要声明无效")
    return folder / (item["md5"] + "-" + item["name"])


def _cached_index(folder, *, fresh=False):
    """只读本机已有索引。离线核对历史同名副本时不要求索引是当天的。"""
    path = folder / "index.json"
    if not path.is_symlink() and path.is_file() and (
            not fresh or 0 <= time.time() - path.stat().st_mtime < 24 * 3600):
        try:
            rows = small_json(path, LIMIT).get("entries")
            if isinstance(rows, list) and rows:
                for item in rows:
                    _target(folder, item)
                    if _utc(item["start"]) > _utc(item["stop"]):
                        break
                else:
                    return rows
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError, OverflowError):
            pass
    return []


def _index(folder):
    rows = _cached_index(folder, fresh=True)
    if rows:
        return rows
    path = folder / "index.json"
    try:
        table = parse_index(_read_index("index.tab"), _read_index("checksum.tab"))
    except csv.Error as exc:
        raise ValidationError("LRO 索引表格式异常，请稍后重新检查") from exc
    atomic_json(path, {"entries": table})
    return table


def archive_item(folder, item):
    """同一官方摘要复用文件头检查，新旧准备入口共享结果。"""
    target = _target(folder, item)
    meta = target.with_suffix(".size.json")
    if meta.is_file() and not meta.is_symlink():
        try:
            size = small_json(meta, 1024).get("size")
            if type(size) is int and 1024 <= size <= MAX_FILE:
                return {**item, "size": size, "url": _url(item["name"])}
        except (ValueError, RecursionError):
            pass
    # Legacy caches may have a verified kernel but no separate size record.
    size = target.stat().st_size if target.is_file() and not target.is_symlink() else 0
    if not 1024 <= size <= MAX_FILE or not _matches(target, {**item, "size": size}, lambda: None):
        for attempt in range(2):
            try:
                size = _probe(item)
                break
            except (TimeoutError, urllib.error.URLError, http.client.HTTPException) as exc:
                if not isinstance(getattr(exc, "reason", exc), (TimeoutError, http.client.HTTPException)):
                    raise
                if attempt:
                    raise ValidationError("LRO 核文件头读取中断，请稍后重新检查") from exc
    if type(size) is not int or not 1024 <= size <= MAX_FILE:
        raise ValidationError("LRO 核文件体积无效或超出单文件 1 GiB 限制")
    if not meta.is_symlink():
        atomic_json(meta, {"size": size})
    return {**item, "size": size, "url": _url(item["name"])}


def plan_archive(data_dir, images, isisdata):
    """只下载核索引与 1 KiB 范围头，二进制核在用户启动运行后才写入缓存。"""
    folder = folder_for(data_dir)
    base = Path(isisdata) / "lro" / "kernels"
    clocks = sorted(
        p
        for p in (base / "sclk").glob("lro_clkcor_*.tsc")
        if re.fullmatch(r"lro_clkcor_\d{7}_v\d{2}\.tsc", p.name)
    )
    if not clocks:
        raise ValidationError("需先接入本地 LRO 航天器时钟核（sclk）")
    support = {}
    for key, path in (
        ("sclk", clocks[-1]),
        ("orientation", base / "tspk" / "moon_pa_de421_1900-2050.bpc"),
        ("planetary", base / "tspk" / "de421.bsp"),
    ):
        if not path.is_file() or not path.stat().st_size:
            raise ValidationError("本地 LRO 基础核缺失 " + path.name)
        support[key] = {"path": str(path.resolve()), "attrs": attrs(path.stat())}
    try:
        table = _index(folder)
        files = {}
        for image in images:
            chosen = choose(table, image)
            for item in chosen.values():
                key = item["name"]
                if key not in files:
                    files[key] = archive_item(folder, item)
            image["lro_archive"] = {k: files[v["name"]] for k, v in chosen.items()}
            image["lro_support"] = support
        return sum(f["size"] for f in files.values())
    except (OSError, KeyError, TypeError, ValueError) as exc:
        if isinstance(exc, ValidationError):
            raise
        raise ValidationError("无法核对 LRO 公开归档，请稍后重试。" + str(exc)[:300]) from exc


def _block(item, start, end, poll):
    expected = f"bytes {start}-{end}/{item['size']}"
    for attempt in range(3):
        poll()
        try:
            with _open(_url(item["name"]), {"Range": f"bytes={start}-{end}"}) as response:
                if response.status != 206 or response.headers.get("Content-Range") != expected:
                    raise ValidationError("LRO 归档文件范围与已检查方案不一致")
                buf = bytearray()
                while len(buf) <= end - start:
                    poll()
                    part = response.read(min(256 * 1024, end - start + 1 - len(buf)))
                    if not part:
                        raise OSError("LRO 归档数据提前结束")
                    buf.extend(part)
                if response.read(1):
                    raise ValidationError("LRO 归档返回数据超过请求范围，未写入该数据块")
                return buf
        except urllib.error.HTTPError as exc:
            if exc.code < 500 or attempt == 2:
                raise ValidationError(f"LRO 归档响应 HTTP {exc.code}，已保留完整数据块") from exc
        except (OSError, http.client.HTTPException) as exc:
            if attempt == 2:
                raise ValidationError("LRO 归档下载中断，可复核后重试。" + str(exc)[:300]) from exc


def _matches(path, item, poll):
    if path.is_symlink() or not path.is_file() or path.stat().st_size != item["size"]:
        return False
    md5 = hashlib.md5(usedforsecurity=False)
    with path.open("rb") as stream:
        while block := stream.read(BLOCK):
            poll()
            md5.update(block)
    return md5.hexdigest() == item["md5"]


def _download(stream, item, poll, progress):
    """按顺序写入已完整读取的块。至多预读四块，暂停后从最后一个完整块接续。"""
    size, offset = item["size"], stream.tell()
    if offset == size:
        return
    pending = deque()
    stopped = threading.Event()

    def check_stop():
        if stopped.is_set():
            raise CancelledError

    with ThreadPoolExecutor(max_workers=PREFETCH) as pool:
        try:
            while stream.tell() < size:
                poll()
                progress(item["name"], stream.tell(), size)
                while offset < size and len(pending) < PREFETCH:
                    end = min(offset + BLOCK, size)
                    pending.append(pool.submit(_block, item, offset, end - 1, check_stop))
                    offset = end
                first = pending.popleft()
                while not first.done():
                    wait([first], timeout=.25)
                    poll()
                stream.write(first.result())
                stream.flush()
        finally:
            stopped.set()
            for future in pending:
                future.cancel()


def obtain(folder, item, poll, progress):
    """工作台实算锁下按块接续，未经整文件校验的 .part 不会传给 ISIS。"""
    target = _target(folder, item)
    if type(item["size"]) is not int or not 1024 <= item["size"] <= MAX_FILE:
        raise ValidationError("核文件体积无效")
    if target.exists() or target.is_symlink():
        if not _matches(target, item, poll):
            raise ValidationError("已有核缓存损坏，请核对后移走 " + str(target))
        return target
    part = target.with_suffix(target.suffix + ".part")
    if part.is_symlink() or (part.exists() and (not part.is_file() or part.stat().st_nlink != 1)):
        raise ValidationError("核文件暂存路径无效")
    offset = part.stat().st_size if part.exists() else 0
    if offset > item["size"]:
        raise ValidationError("核文件暂存内容超出预期长度，请核对后移走 " + str(part))
    reserve_auxiliary(folder.parent, item["size"] - offset)
    with part.open("ab") as stream:
        if offset != stream.tell():
            raise ValidationError("核文件续传位置已变化，请重新检查")
        _download(stream, item, poll, progress)
    if not _matches(part, item, poll):
        part.unlink()
        raise ValidationError("LRO 核文件与 NASA 归档 MD5 不符，已放弃该暂存副本")
    os.link(part, target)
    part.unlink()
    return target


def overlay(work, data, clock, mission="lro"):
    """spiceinit 在显式传核时仍会查索引。只给该次调用提供临时目录结构和显式索引。"""
    root = work / "isisdata"
    root.mkdir()
    (root / "base").symlink_to(data / "base", target_is_directory=True)
    base = root / mission / "kernels"
    base.mkdir(parents=True)
    for name in ("fk", "ik", "iak", "pck", "sclk", "tspk"):
        original = data / mission / "kernels" / name
        target = base / name
        if name == "sclk" or name == "tspk" and mission == "lro":
            target.mkdir()
            for item in original.iterdir():
                if item.is_file() and item.suffix in (".tsc", ".bpc", ".bsp"):
                    (target / item.name).symlink_to(item.resolve())
        else:
            target.symlink_to(original, target_is_directory=True)
    for name, text in (("ck", "SpacecraftPointing"), ("spk", "SpacecraftPosition")):
        (base / name).mkdir()
        (base / name / "kernels.0001.db").write_text(f"Object = {text}\nEnd_Object\nEnd\n")
    for name, group, names in (
        ("sclk", "SpacecraftClock", [clock]),
        ("tspk", "TargetPosition", ["moon_pa_de421_1900-2050.bpc", "de421.bsp"]),
    ):
        if name == "tspk" and mission != "lro":
            continue
        files = "\n".join(f'    File = ("{mission}", "kernels/{name}/{file}")' for file in names)
        (base / name / "kernels.0001.db").write_text(
            f"Object = {group}\n  Group = Selection\n{files}\n  End_Group\nEnd_Object\nEnd\n"
        )
    return root


def kernel_paths(work, files, *, fallback=False):
    """spiceinit 限用已核实的原文件。仅为含特殊字符的原路径建本步骤的只读用途别名。"""
    result = {}
    folder = work / ("fallback-spice" if fallback else "scene-spice")
    created = False
    for key, source in files.items():
        path = Path(source)
        if re.fullmatch(r"[A-Za-z0-9_./-]+", str(path)):
            result[key] = path
            continue
        # ISIS 将 CK/SPK 的括号和逗号解释为参数，部分版本还会把中文转成 ?。
        # 让日志和内嵌相机表仍可辨识原始核文件名，正式记录保留原路径与校验结果。
        if not path.is_absolute() or not re.fullmatch(r"[A-Za-z0-9_-]+[A-Za-z0-9_.-]*", path.name):
            raise ValidationError("核文件名含 ISIS 无法识别的字符，请检查核文件")
        alias = folder / path.name
        try:
            if not created:
                folder.mkdir(mode=0o700)
                created = True
            info = path.stat()
            if not path.is_file() or path.is_symlink():
                raise ValidationError("核文件已变化，请重新检查相机方案")
            alias.symlink_to(path)
            if not os.path.samestat(info, alias.stat()):
                raise ValidationError("核文件已变化，请重新检查相机方案")
        except OSError as exc:
            raise ValidationError("核文件临时路径不可用，请检查工作目录与文件名") from exc
        result[key] = alias.relative_to(work)
    return result


def prepare_nac(ctx):
    from .data_inventory import record_use

    folder = folder_for(ctx.run.parents[2])

    def progress(name, offset, size):
        ctx.poll(boundary=True)
        ctx.save(activity=f"下载 LRO 核文件 {name} · {offset / size:.0%}")

    files = {}
    for key, item in ctx.image["lro_archive"].items():
        files[key] = obtain(folder, item, ctx.poll, progress)
    for key, item in ctx.image["lro_support"].items():
        source = Path(item["path"])
        if not source.is_file() or attrs(source.stat()) != item["attrs"]:
            raise ValidationError("本地 LRO 核文件发生变化，请重新检查方案")
        files[key] = source
    record_use(ctx.run.parents[2], [p.resolve() for p in files.values()], ctx.state["task_id"])
    files = kernel_paths(ctx.work, files)
    root = overlay(ctx.work, Path(ctx.env["isisdata"]), files["sclk"].name)
    ctx.child_env.update(ISISDATA=str(root), SPICEROOT=str(root))
    return [
        f"ck=({files['lrolc']},{files['lrosc']})",
        f"spk={files['lrorg']}",
        f"sclk={files['sclk']}",
        f"tspk=({files['orientation']},{files['planetary']})",
    ]
