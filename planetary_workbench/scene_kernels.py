"""按景核对 NAC / ShadowCam 整段姿态、轨道，固化到隔离 ISISDATA。"""

import json
import os
import re
import subprocess
import sys
import tempfile
from collections import defaultdict
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path

from . import kplo_kernels as kplo
from . import lro_kernels as lro
from .archive_files import attrs
from .auditstate import atomic_json
from .domain import ValidationError
from .environment import small_json

MAP = ".workbench-scene-kernels.json"
MAP_LIMIT = 64 * 1024**2
MISSIONS = {"nac": ("lro", lro.KINDS), "shadowcam": ("kplo", kplo.KINDS)}
BODIES = {"lrosc": -85000, "lrorg": -85, "kplo_sc": -155000, "kplo_d": -155}
CLOCKS = {
    "lro": r"lro_clkcor_\d{7}_v\d{2}\.tsc",
    "kplo": r"kplo_sclkscet_v\d{3,4}\.tsc",
}
LRO_SUPPORT = {"orientation": "moon_pa_de421_1900-2050.bpc", "planetary": "de421.bsp"}


def _scene(image):
    try:
        start, stop = [lro._utc(image[key]) for key in ("start", "stop")]
        sensor, product = image["sensor"], image["product_id"]
        if sensor not in MISSIONS or not isinstance(product, str) or not product or not start < stop:
            raise ValueError()
        if sensor == "nac" and not re.search(r"[LR][EC]$", product):
            raise ValidationError("NAC 产品编号需明确左、右相机")
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise ValidationError("按景核对需要明确的产品编号、传感器和观测起止时间") from exc
    return {"sensor": sensor, "product_id": product, "start": start.isoformat(), "stop": stop.isoformat()}


def _body(scene, kind):
    if kind == "lrolc":
        return -85600 if scene["product_id"][-2] == "L" else -85610
    return BODIES[kind]


def _relative(kind, name):
    if kind in lro.KINDS and name.startswith(kind + "_"):
        lro._url(name)
        return f"lro/kernels/{lro.KINDS[kind][0]}/{name}"
    if kind in kplo.KINDS and name.startswith(kind + "_"):
        kplo.url(name)
        return f"kplo/kernels/{kplo.KINDS[kind][0]}/{name}"
    raise ValidationError("未知的核文件类型")


def _record(root, relative):
    path = (root / relative).resolve()
    if not path.is_file() or not path.stat().st_size:
        raise ValidationError("缺少核文件 " + relative)
    return {"relative_path": relative, "path": str(path), "attrs": attrs(path.stat())}


def _time_sources(roots, mission):
    result = {}
    for key, folder, pattern in (
        ("lsk", "base/kernels/lsk", r"naif\d{4}\.tls"),
        ("sclk", mission + "/kernels/sclk", CLOCKS[mission]),
    ):
        files = []
        for root in roots:
            directory = root / folder
            if not directory.is_dir():
                continue
            files.extend((root, p.name) for p in directory.iterdir()
                         if re.fullmatch(pattern, p.name) and p.is_file() and p.stat().st_size)
        if files:
            root, name = max(files, key=lambda pair: tuple(map(int, re.findall(r"\d+", pair[1]))))
            result[key] = _record(root, folder + "/" + name)
    return result


def _coverage(prefix, support, requests):
    """按文件及对象合并核查，一次遍历一个核，识别覆盖区间内部的空洞。"""
    lib = Path(prefix) / "lib"
    library = next((p for p in [lib / "libcspice.so", *lib.glob("libcspice.so.*"),
                                 *lib.glob("python*/site-packages/spiceypy/utils/libcspice.so")] if p.is_file()), None)
    if not library:
        raise ValidationError("处理环境缺少 libcspice，不能核验 CK/SPK 连续覆盖")
    entries = [(path, body, intervals) for (path, body), intervals in requests.items()]
    payload = {"support": [support[key]["path"] for key in ("lsk", "sclk")], "requests": entries}
    try:
        with tempfile.TemporaryDirectory() as work:
            proc = subprocess.run(
                [sys.executable, "-I", "-B", "-S", str(Path(__file__).with_name("scene_coverage.py")),
                 str(library.resolve())],
                input=json.dumps(payload), capture_output=True, text=True, timeout=180,
                cwd=work, env={"HOME": work, "LC_ALL": "C"},
            )
        if proc.returncode:
            raise ValidationError("CSPICE 核验失败 " + proc.stderr.strip()[:256])
        output = json.loads(proc.stdout)
        if len(output) != len(entries):
            raise ValidationError("CSPICE 核验记录数不一致")
        return output
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError) as exc:
        raise ValidationError("无法完成 CK/SPK 时间核验 " + str(exc)[:256]) from exc


def _check_candidates(prefix, support, candidates):
    requests, keys = defaultdict(list), defaultdict(list)
    for scene, kind, item in candidates:
        key = item["path"], _body(scene, kind)
        requests[key].append((scene["start"], scene["stop"]))
        keys[key].append((scene["product_id"], kind, item["path"]))
    status, errors = {}, []
    if requests:
        for key, result in zip(requests, _coverage(prefix, support, requests), strict=True):
            if isinstance(result, str):
                errors.append(Path(key[0]).name + " " + result[:128])
            else:
                status.update(zip(keys[key], result, strict=True))
    return status, errors


@lru_cache(maxsize=16384)
def _dates(kind, name):
    fmt = "%Y%j" if kind in lro.KINDS else "%Y%m%d"
    first, last, version = name[len(kind) + 1:].split("_")
    return datetime.strptime(first, fmt), datetime.strptime(last, fmt), int(version[1:3])


def _rank(scene, kind, item):
    first, last, version = _dates(kind, item["name"])
    start, stop = lro._utc(scene["start"]), lro._utc(scene["stop"])
    # 仅缩小候选范围，最终必须由 CSPICE 逐景计算真实覆盖。
    pad = timedelta(days=int(kind in lro.KINDS))
    if first - start > pad or stop - last >= pad + timedelta(days=1):
        return None
    return (first <= start and stop < last, -item["size"], version, min(start - first, last - stop))


@lru_cache(maxsize=4)
def _archive_names(folder, version):
    """目录版本只用于复用文件名清单。候选文件的身份按次另查。"""
    names = defaultdict(list)
    for path in folder.iterdir():
        digest, _, name = path.name.partition("-")
        kind = name.partition("_")[0]
        if kind in lro.KINDS and path.suffix in (".bc", ".bsp") and re.fullmatch("[0-9a-f]{32}", digest):
            names[kind].append((path, name))
    return names


@lru_cache(maxsize=4)
def _archive_hashes(folder, version):
    hashes = defaultdict(set)
    for row in lro._cached_index(folder):
        hashes[row["name"]].add(row["md5"])
    return hashes


@lru_cache(maxsize=512)
def _archive_valid(path, version):
    # 只复用同一路径、设备、inode、大小、mtime 与 ctime 均未变的文件校验。
    return lro._matches(path, {"md5": path.name.split("-", 1)[0], "size": version[2]}, lambda: None)


def _local(data_dir, roots, kind, window=None):
    mission, types = MISSIONS["nac" if kind in lro.KINDS else "shadowcam"]
    folder, ext = types[kind]
    cache = Path(data_dir) / (mission + "-spice")
    paths = [(p / mission / "kernels" / folder, "local") for p in roots]
    if not cache.is_symlink():
        paths.append((cache, "cache"))
    found = {}
    for directory, source in paths:
        if not directory.is_dir():
            continue
        if source == "cache" and mission == "lro":
            entries = _archive_names(directory, tuple(attrs(directory.stat()))).get(kind, ())
        else:
            entries = ((p, p.name) for p in directory.glob(kind + "_*." + ext))
        for path, name in entries:
            try:
                relative = _relative(kind, name)
                first, last, _ = _dates(kind, name)
                if window and (first - window[1] > timedelta(days=1) or window[0] - last >= timedelta(days=2)):
                    continue
            except (ValueError, OverflowError):
                continue
            if (source == "cache" and path.is_symlink()) or not path.is_file():
                continue
            resolved = path.resolve()
            actual = "cache" if resolved.parent == cache else source
            if mission == "lro" and actual == "cache":
                if resolved.parent != cache or not re.fullmatch(r"[0-9a-f]{32}-" + re.escape(name), resolved.name):
                    continue
            stat = resolved.stat()
            if not 1024 <= stat.st_size <= lro.MAX_FILE:
                continue
            key = (name, resolved) if mission == "lro" else name
            if key in found and (found[key]["source"] == "local" or actual == "cache"):
                continue
            found[key] = {
                "name": name, "kind": kind, "source": actual, "relative_path": relative,
                "path": str(resolved), "attrs": attrs(stat), "size": stat.st_size,
            }
    return list(found.values())


def _cache_valid(item):
    if item["source"] != "cache":
        return True
    path = Path(item["path"])
    if item["kind"] in lro.KINDS:
        return _archive_valid(path, tuple(item["attrs"]))
    return kplo.matches(path)


def _nac_conflicts(folder, local, warnings):
    """同名先看本地索引；未保存索引的旧缓存只接受唯一校验有效的内容。"""
    grouped = defaultdict(list)
    for items in local.values():
        for item in items:
            if item["source"] == "cache":
                grouped[item["name"]].append(item)
    excluded = set()
    index = folder / "index.json"
    hashes = (_archive_hashes(folder, tuple(attrs(index.stat())))
              if grouped and not index.is_symlink() and index.is_file() else {})
    for name, copies in grouped.items():
        expected = hashes.get(name)
        if expected:
            for item in copies:
                if expected != {Path(item["path"]).name.split("-", 1)[0]}:
                    excluded.add(item["path"])
            if all(i["path"] in excluded for i in copies):
                warnings.append("核缓存与本机索引摘要不一致 " + name)
        elif len(copies) > 1 and sum(_cache_valid(i) for i in copies) > 1:
            excluded.update(i["path"] for i in copies)
            warnings.append("同名核缓存有多个有效摘要，请核对归档索引 " + name)
    return excluded


def _partial_copies(candidates, checked):
    """同一映射路径只可登记一个副本。存在全覆盖副本时，不分景争用局部覆盖的同名文件。"""
    covered = defaultdict(lambda: defaultdict(set))
    for scene, kind, item in candidates:
        product = scene["product_id"]
        if checked.get((product, kind, item["path"])) is True:
            covered[item["relative_path"]][item["path"]].add(product)
    partial = set()
    for relative, copies in covered.items():
        if len(copies) > 1:
            needed = set().union(*copies.values())
            if needed in copies.values():
                partial.update((relative, path) for path, products in copies.items() if products != needed)
    return partial


def _once(cache, key, fetch):
    """一次计划中只查询每张表和每个文件头一次，断网时也不反复等待。"""
    if key not in cache:
        try:
            cache[key] = fetch()
        except (OSError, KeyError, TypeError, ValueError) as exc:
            cache[key] = ValidationError(str(exc)[:240])
    if isinstance(cache[key], ValidationError):
        raise ValidationError(str(cache[key]))
    return cache[key]


def _online(data_dir, scene, kind, tables, probes):
    if kind in lro.KINDS:
        table = _once(tables, "naif", lambda: lro._index(lro.folder_for(data_dir)))
        row = lro.choose(table, scene, kinds=(kind,))[kind]
        info = _once(probes, row["name"], lambda: lro.archive_item(lro.folder_for(data_dir), row))
        item = {**info, "source": "naif"}
    else:
        table = _once(tables, kind, lambda: kplo.index(kind))
        matches = [(rank, row) for row in table if (rank := _rank(scene, kind, row)) is not None]
        if not matches:
            raise ValidationError(f"USGS 未找到 {kind} 候选")
        item = {**max(matches, key=lambda pair: pair[0])[1], "source": "isis"}
    return {**item, "path": None, "kind": kind, "relative_path": _relative(kind, item["name"])}


def plan(data_dir, prefix, roots, images, online=False, *, poll=lambda:None, _lro_support=None):
    """只读核对。仅明确允许联网时可取官方索引或范围头，不下载整份核。"""
    if type(online) is not bool:
        raise ValidationError("联网选项无效")
    roots = [Path(root).resolve() for root in roots if root]
    files, scenes, tables, probes = {}, {}, {}, {}
    warnings, blockers = [], []
    for image in images:
        if image.get("attached_camera"):
            continue
        scene = _scene(image)
        product = scene["product_id"]
        if scenes.setdefault(product, scene) != scene:
            raise ValidationError("同一产品对应了不同的观测时间或传感器 " + product)
    for sensor, (mission, kinds) in MISSIONS.items():
        group = [s for s in scenes.values() if s["sensor"] == sensor]
        if not group:
            continue
        support = _lro_support if mission == "lro" and _lro_support else _time_sources(roots, mission)
        window = None
        if mission == "lro":
            window = min(lro._utc(s["start"]) for s in group), max(lro._utc(s["stop"]) for s in group)
        local = {kind: _local(data_dir, roots, kind, window) for kind in kinds}
        excluded = _nac_conflicts(Path(data_dir) / "lro-spice", local, warnings) if window else set()
        candidates, available, validated = [], defaultdict(list), {}
        for scene in group:
            poll()
            for kind in kinds:
                for item in local[kind]:
                    rank = _rank(scene, kind, item)
                    if rank is None or item["path"] in excluded:
                        continue
                    if item["path"] not in validated:
                        validated[item["path"]] = _cache_valid(item)
                    if not validated[item["path"]]:
                        warnings.append("核缓存校验失败 " + item["name"])
                        continue
                    candidates.append((scene, kind, item))
                    available[scene["product_id"], kind].append((rank, item))
        checked, partial = {}, set()
        if len(support) == 2:
            checked, errors = _check_candidates(prefix, support, candidates)
            warnings.extend(errors)
            if mission == "lro" and len(group) > 1:
                partial = _partial_copies(candidates, checked)
        else:
            warnings.append(mission + " 等待补齐闰秒或航天器时钟核，当前仅按文件日期筛选候选")
        for scene in group:
            poll()
            product = scene["product_id"]
            pending, missing = False, []
            scene["files"] = {}
            for kind in kinds:
                items = [
                    (rank, item) for rank, item in available[product, kind]
                    if (item["relative_path"], item["path"]) not in partial and (
                        len(support) < 2 or checked.get((product, kind, item["path"])) is True)
                ]
                if items:
                    _, chosen = max(items, key=lambda pair: (pair[1]["source"] == "local", pair[0]))
                    pending |= len(support) < 2
                elif online:
                    poll()
                    try:
                        chosen = _online(data_dir, scene, kind, tables, probes)
                        pending = True
                    except (OSError, KeyError, TypeError, ValueError) as exc:
                        missing.append(kind)
                        blockers.append(f"{product} 无法匹配 {kind} 公开归档，{str(exc)[:240]}")
                        continue
                else:
                    missing.append(kind)
                    continue
                relative = chosen["relative_path"]
                scene["files"][kind] = relative
                if relative not in files:
                    files[relative] = {**chosen, "products": []}
                elif files[relative]["path"] != chosen["path"]:
                    missing.append(kind)
                    blockers.append(f"{product} 同名核来源冲突，请检查本地副本 {relative}")
                    continue
                files[relative]["products"].append(product)
            if missing:
                titles={"lrolc":"NAC 相机姿态","lrosc":"LRO 航天器姿态","lrorg":"LRO 轨道",
                        "kplo_sc":"KPLO 姿态","kplo_d":"KPLO 轨道"}
                detail = "缺少能覆盖整景的核 " + "、".join(f"{titles[k]}（{k}）" for k in missing)
                detail += "。"+("请核对观测起止时间或登记本地核目录。" if online else "请点击「联网补齐缺项」。")
                scene["missing_kinds"]=missing
                blockers.append(product + " " + detail)
                scene.update(status="missing", detail=detail)
            elif pending:
                scene.update(status="pending", detail="候选待下载或补齐基础核后核验整景覆盖")
            else:
                scene.update(status="verified", detail="CSPICE 已核实 CK/SPK 连续覆盖整景")
    return {"files": list(files.values()), "scenes": list(scenes.values()),
            "warnings": list(dict.fromkeys(warnings)), "blockers": list(dict.fromkeys(blockers))}


def partial_bytes(data_dir,item):
    if item.get("path"):
        return 0
    if item.get("source")=="naif" and item.get("kind") in lro.KINDS:
        target=lro._target(lro.folder_for(data_dir),item)
        path=target.with_suffix(target.suffix+".part")
    elif item.get("source")=="isis" and item.get("kind") in kplo.KINDS:
        path=kplo.partial(Path(data_dir)/"kplo-spice",item)
    else:
        return 0
    try:
        stat=path.stat()
        if (path.resolve()==path and path.is_file() and stat.st_nlink==1 and stat.st_size<=item["size"]):
            return stat.st_size
    except OSError:
        pass
    return 0


def obtain(data_dir, prefix, item, poll=lambda: None, progress=lambda *_: None):
    """仅允许由两个固定来源生成的确切文件路径。"""
    if item["relative_path"] != _relative(item["kind"], item["name"]):
        raise ValidationError("核文件相对路径不一致")
    if item["source"] == "naif" and item["kind"] in lro.KINDS:
        return lro.obtain(lro.folder_for(data_dir), item, poll, progress)
    if item["source"] == "isis" and item["kind"] in kplo.KINDS:
        return kplo.obtain(data_dir, item, poll, progress)
    raise ValidationError("无效的核下载来源")


def _profile(scene, root, support):
    mission, kinds = MISSIONS[scene["sensor"]]
    if len(support) < 2:
        raise ValidationError(f"{mission} 缺少闰秒或航天器时钟核，无法核验整景覆盖")
    records = support.copy()
    if mission == "lro":
        for key, name in LRO_SUPPORT.items():
            records[key] = _record(root, "lro/kernels/tspk/" + name)
    if set(scene["files"]) != set(kinds):
        raise ValidationError("场景核清单不完整 " + scene["product_id"])
    for kind, relative in scene["files"].items():
        if relative != _relative(kind, Path(relative).name):
            raise ValidationError("场景核类型和相对路径不符 " + relative)
        records[kind] = _record(root, relative)
    if any(any(c in Path(record["path"]).name for c in "(),+$\r\n") for record in records.values()):
        raise ValidationError("核文件路径包含 ISIS 参数分隔符")
    return records


def _recheck(prefix, scenes):
    groups = defaultdict(list)
    for scene in scenes:
        files = scene["files"]
        groups[scene["sensor"], files["lsk"]["path"], files["sclk"]["path"]].append(scene)
    for (sensor, _, _), group in groups.items():
        kinds = MISSIONS[sensor][1]
        probes = [(s, kind, s["files"][kind]) for s in group for kind in kinds]
        checked, errors = _check_candidates(prefix, group[0]["files"], probes)
        for scene, kind, item in probes:
            if checked.get((scene["product_id"], kind, item["path"])) is not True:
                cause = " · " + errors[0] if errors else ""
                raise ValidationError(
                    f"{scene['product_id']} 的 {kind} 未连续覆盖整景，请检查 {item['relative_path']}" + cause
                )


def _read(root):
    path = Path(root) / MAP
    if not path.is_file() or path.is_symlink():
        return []
    try:
        data = small_json(path, MAP_LIMIT)
        if data["version"] != 1 or not isinstance(data["scenes"], list):
            raise ValueError()
        for scene in data["scenes"]:
            _scene(scene)
            if not isinstance(scene["files"], dict):
                raise ValueError()
        return data["scenes"]
    except (ValueError, KeyError, TypeError, OSError) as exc:
        raise ValidationError("按景核映射格式有误，请检查 ISISDATA") from exc


def _identity(scene):
    product = scene["product_id"]
    # NAC 同次拍摄的原始和定标产品可复用，相机左右片仍需独立核验。
    if scene["sensor"] == "nac" and re.fullmatch(r"M\d{9,10}[LR][EC]", product):
        product = product[:-1]
    if scene["sensor"] == "shadowcam" and re.fullmatch(r"M\d{9}S[EC]", product):
        product = product[:-1]
    return scene["sensor"], product


def _restore(root, scene):
    """保留当初用于校验的同一时钟。其他任务补充新版时钟不使旧记录失效。"""
    original = scene["files"]
    scene = _scene(scene)
    mission, kinds = MISSIONS[scene["sensor"]]
    support = {}
    for key, pattern in (("lsk", r"base/kernels/lsk/naif\d{4}\.tls"),
                         ("sclk", mission + "/kernels/sclk/" + CLOCKS[mission])):
        relative = original[key]["relative_path"]
        if not re.fullmatch(pattern, relative):
            raise ValidationError("时钟或闰秒核路径无效")
        support[key] = _record(root, relative)
    files = {k: original[k]["relative_path"] for k in kinds}
    records = _profile({**scene, "files": files}, root, support)
    if records != original:
        raise ValidationError(scene["product_id"] + " 的核引用发生变化，请重新按景检查")
    return {**scene, "files": records}


def _publish(root, scenes):
    # 在替换目标前按实际 UTF-8 落盘字节检查，避免发布后超过读取上限。
    with tempfile.TemporaryDirectory(dir=root) as stage:
        path = Path(stage) / MAP
        atomic_json(path, {"version": 1, "scenes": scenes})
        if path.stat().st_size > MAP_LIMIT:
            raise ValidationError("合并后的按景核映射超过 64 MiB，请缩小本次范围")
        path.replace(root / MAP)
    directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def verify(prefix, root, plan, previous_root=None):
    """在即将切换的隔离目录内重新核验。任一覆盖失败，不写入新映射。"""
    if plan["blockers"]:
        raise ValidationError("存在未补齐的场景核")
    root = Path(root)
    support = {s: _time_sources([root], m) for s, (m, _) in MISSIONS.items()}
    merged, current = {}, []
    if previous_root:
        for old in _read(previous_root):
            try:
                scene = _restore(root, old)
                merged[_identity(scene)] = scene
            except (ValidationError, KeyError, TypeError, OSError):
                # 新目录不再含相同的已验证文件时，不能继续沿用旧结论。
                continue
    for scene in plan["scenes"]:
        records = _profile(scene, root, support[scene["sensor"]])
        profile = {**_scene(scene), "files": records}
        current.append(profile)
        key = _identity(profile)
        previous = merged.get(key)
        if not previous or any(previous[k] != profile[k] for k in ("start", "stop", "files")):
            merged[key] = profile
    _recheck(prefix, current)
    for scene in current:
        _restore(root, scene)
    _publish(root, list(merged.values()))
    for scene in plan["scenes"]:
        scene.update(status="verified", detail="CSPICE 已核实 CK/SPK 连续覆盖整景")
    return current


def attach(prefix, root, images):
    """将当前隔离目录内的具体核固定到实算快照，未登记场景保留原有路径。"""
    root = Path(root)
    saved = {_identity(scene): scene for scene in _read(root)}
    if not saved:
        return
    check = []
    for image in images:
        if image["attached_camera"] or _identity(image) not in saved:
            continue
        scene = _scene(image)
        try:
            profile = _restore(root, saved[_identity(scene)])
        except (KeyError, TypeError) as exc:
            raise ValidationError("按景核记录不完整，请重新检查") from exc
        if (profile["start"], profile["stop"]) != (scene["start"], scene["stop"]):
            # 搜索元数据可能只到整秒，以内嵌标签的精确时间重新验证。
            check.append({**scene, "files": profile["files"]})
        image["scene_kernels"] = profile["files"]
    _recheck(prefix, check)


def missing_nac_dirs(root):
    """保留本机 ISIS 的默认选核通路；空目录无法提供索引或核文件。"""
    missing = []
    for kind in ("ck", "spk"):
        folder = root / "lro/kernels" / kind
        if folder.is_dir():
            try:
                with os.scandir(folder) as entries:
                    if any(not e.name.startswith(".") and e.is_file() and e.stat().st_size for e in entries):
                        continue
            except OSError as exc:
                raise ValidationError(f"无法核对 lro/kernels/{kind}，请检查目录权限和完整性") from exc
        missing.append(kind)
    return missing


def attach_cached_nac(data_dir, prefix, root, images):
    """本地 ISIS 缺索引目录时，逐景尝试已下载的核。只读，不登记或补下载。"""
    root = Path(root).resolve()
    cache = Path(data_dir) / "lro-spice"
    if cache.is_symlink() or not cache.is_dir() or cache.resolve() != cache:
        return
    candidates = [image for image in images if image.get("sensor") == "nac"
                  and not any(image.get(k) for k in ("attached_camera", "scene_kernels", "lro_archive"))]
    if not candidates or not missing_nac_dirs(root):
        return
    clocks = _time_sources([root], "lro")
    if len(clocks) < 2:
        return "本地 NAC 缓存缺少配套闰秒或航天器时钟核，无法核验整景覆盖"
    support = clocks.copy()
    for key, name in LRO_SUPPORT.items():
        support[key] = _record(root, "lro/kernels/tspk/" + name)
    # 与辅助数据准备共用 MD5、左右相机及 CSPICE 整段覆盖检查，不凭核文件名放行。
    report = plan(data_dir, prefix, [root], candidates, online=False, _lro_support=clocks)
    for item in (*support.values(), *report["files"]):
        if attrs(Path(item["path"]).lstat()) != item["attrs"]:
            raise ValidationError("本地核在检查时发生变化，请重新检查方案")
    files = {item["relative_path"]: item for item in report["files"]}
    profiles = {}
    for scene in report["scenes"]:
        if scene["status"] != "verified" or set(scene["files"]) != set(lro.KINDS):
            continue
        records = support.copy()
        for kind, relative in scene["files"].items():
            item = files[relative]
            record = {k: item[k] for k in ("path", "relative_path", "attrs", "name", "size", "source")}
            if item["source"] == "cache":
                record["md5"] = Path(item["path"]).name.split("-", 1)[0]
            records[kind] = record
        profiles[scene["product_id"]] = records
    for image in candidates:
        if image["product_id"] in profiles:
            image["scene_kernels"] = profiles[image["product_id"]]
    if len(profiles) < len(report["scenes"]):
        reason = report["warnings"][0] if report["warnings"] else "未找到连续覆盖整景的姿态和轨道核"
        return "本地 NAC 核缓存未能补齐所选影像 · " + reason[:200]


def prepare(ctx):
    from .production_inputs import check_source

    records = ctx.image["scene_kernels"]
    files = lro.kernel_paths(ctx.work, {kind: check_source(item) for kind, item in records.items()})
    mission = MISSIONS[ctx.image["sensor"]][0]
    clock = Path(records["sclk"]["relative_path"]).name
    root = lro.overlay(ctx.work, Path(ctx.env["isisdata"]), clock, mission=mission)
    ctx.child_env.update(ISISDATA=str(root), SPICEROOT=str(root))
    args = [f"ls={files['lsk']}", f"sclk={files['sclk']}"]
    if mission == "lro":
        return args + [
            f"ck=({files['lrolc']},{files['lrosc']})", f"spk={files['lrorg']}",
            f"tspk=({files['orientation']},{files['planetary']})",
        ]
    return args + [f"ck={files['kplo_sc']}", f"spk={files['kplo_d']}"]
