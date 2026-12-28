"""工作台基础配置。检测仅查看本地文件，用户确认后才联网或执行工具。"""
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
import hashlib
import http.client
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import tempfile
import urllib.request
import uuid

from .auditstate import atomic_json, fingerprint
from .domain import ValidationError
from .environment import probe, small_json
from .store import now

COMPONENTS = Path(__file__).resolve().parents[1] / "components"
MOON_INDEX = Path(__file__).with_name("resources") / "moon.json"
GiB = 1024**3
SOFTWARE_BYTES = 1764855936
ISIS = ("spiceinit", "jigsaw", "campt", "lronac2isis", "lronaccal", "lronacecho",
        "shadowcam2isis", "shadowcamcal", "pds2isis", "editlab", "crop")
ASP = ("bundle_adjust", "stereo", "point2dem", "mapproject", "mapproject_single",
       "parallel_stereo", "parallel", "stereo_blend", "stereo_parse", "stereo_pprc",
       "stereo_corr", "stereo_rfne", "stereo_fltr", "stereo_tri")
SCIENCE = ("python", "gdalinfo", "gdal_translate", "downloadIsisData", "rclone")


@lru_cache(maxsize=1)
def moon_files():
    from .auxiliary_files import check_relative
    files = small_json(MOON_INDEX)
    for rel in files:
        check_relative(rel)
        if "/ck/" in rel or "/nac_darks/" in rel or ("/spk/" in rel and not rel.startswith("base/")):
            raise ValidationError("基础资源中不能包含按景获取的文件")
    return files


def _present(path, size):
    try:
        return path.is_file() and path.stat().st_size == size
    except OSError:
        return False


def _valid(path, item):
    if not _present(path, item["bytes"]):
        return False
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == item["sha256"]


def _data(report):
    return next(item["path"] for item in report["auxiliary"] if item["name"] == "ISISDATA")


@lru_cache(maxsize=512)
def _local_digest(path, identity):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _matches(data, name, meta):
    if not data:
        return False
    path = Path(data)/name
    try:
        st = path.stat()
        return (st.st_size == meta["bytes"] and path.is_file() and
                _local_digest(path,(st.st_dev,st.st_ino,st.st_mtime_ns,st.st_ctime_ns)) == meta["sha256"])
    except OSError:
        return False


def _missing(data):
    return {name: meta for name, meta in moon_files().items()
            if not _matches(data,name,meta)}


def software(report):
    """仅识别同一前缀中的工具，避免混用多个不兼容的 Conda 环境。"""
    prefix = Path(report["selected_prefix"]) if report["selected_prefix"] else None
    validation = report.get("validation") or {}
    versions = {p["name"]: p.get("version") for p in report["packages"]}
    checks = {tool["name"]: tool["runtime_status"] for tool in report["tools"]}
    for key, label, names, version in (
            ("isis", "ISIS", ISIS, versions.get("isis")),
            ("asp", "Ames Stereo Pipeline", ASP, versions.get("stereo-pipeline")),
            ("science", "科研 Python 与配套工具", SCIENCE, None)):
        missing = [n for n in names if not prefix or not (prefix/"bin"/n).is_file()
                   or not os.access(prefix/"bin"/n, os.X_OK)]
        tested = [checks[name] for name in names if name in checks]
        if key == "science":
            for mod in ("numpy", "cv2", "osgeo"):
                if not prefix or not any((prefix/"lib").glob("python*/site-packages/" + mod + "/__init__.py")):
                    missing.append({"cv2":"OpenCV", "osgeo":"GDAL", "numpy":"NumPy"}[mod])
            if not report["data_configuration"]["present"]:
                missing.append("ISIS 数据源")
            if not prefix or not (any((prefix/"lib").glob("libcspice.so*")) or
                                  any((prefix/"lib").glob("python*/site-packages/spiceypy/utils/libcspice.so"))):
                missing.append("CSPICE")
            tested = [validation.get("science_status", "not_verified")]
        status = ("missing" if missing else "failed" if "failed" in tested else
                  "ready" if tested and all(s == "passed" for s in tested) else "found")
        detail = {"missing":"缺少 " + "、".join(missing[:4]) + (f" 等 {len(missing)} 项" if len(missing)>4 else ""),
                  "failed":"启动检查失败，建议修复", "ready":"启动验证通过", "found":"已识别，待验证"}[status]
        if key == "science" and not missing:
            detail = "GDAL、NumPy、OpenCV、CSPICE · " + detail
        yield dict(id=key, label=label, status=status, detail=detail, version=version, missing=missing)


def _needs_install(report):
    return any(c["status"] in ("missing", "failed") for c in software(report))


def _choose(report):
    """已指定环境即使暂时掉线也保留，计划中明确列出可复用的替代路径。"""
    if not _needs_install(report):
        return report
    try:
        failure=small_json(Path(report["storage"]["path"])/"dependencies/failed-candidate.json")
    except (ValueError,OSError):
        failure={}
    for choice in report["candidates"]:
        if choice["prefix"] == report["selected_prefix"] or choice["tools_found"] != len(report["tools"]):
            continue
        candidate = probe(report["storage"]["path"], profile={"prefix":choice["prefix"],"isisdata":_data(report)})
        if candidate["fingerprint"] == failure.get("fingerprint"):
            continue
        if not _needs_install(candidate):
            return candidate
    return report


def _remaining_space(data_bytes):
    return GiB//2 + data_bytes if data_bytes else 32*1024**2


def describe(report):
    selected = _choose(report)
    parts = list(software(selected))
    install = _needs_install(selected)
    missing = _missing(_data(selected))
    total = len(moon_files())
    data_size = sum(f["bytes"] for f in missing.values())
    remote_size = sum(f["bytes"] for rel,f in missing.items() if not (COMPONENTS/"moon"/rel).is_file())
    parts.append(dict(id="moon", label="月球基础数据", version=None,
                      status="missing" if missing else "ready", missing=list(missing),
                      detail=f"基础核与 NAC、ShadowCam 定标文件 · 已找到 {total-len(missing)}/{total}"))
    parts.append(dict(id="scene", label="按景辅助数据", status="on_demand", version=None,
                      detail="轨道、姿态和分时暗场按观测时间获取，地形数据另选"))
    offline = (COMPONENTS/"full").is_file()
    source = ("随包提供的离线资源" if offline else "NASA Ames、USGS、conda-forge 及 ISIS 公共数据源")
    steps = []
    if install:
        steps.append(("从离线包安装" if offline else "下载并安装") + "独立的 ISIS 10.0 / ASP 3.7、GDAL 与 OpenCV 运行环境")
    elif selected is not report or not report["profile_registered"]:
        steps.append("接入已有科研环境 " + selected["selected_prefix"])
    if missing:
        verb = "从离线包补齐" if offline else "补齐缺少的"
        steps.append(f"{verb} {len(missing)} 份月球基础文件（{data_size/1e6:.1f} MB）")
    if steps or any(c["status"] == "found" for c in parts):
        steps.append("验证工具启动和科研 Python，全部通过后启用配置")
    if not install and not remote_size:
        source = "本机与随包资源，无需联网" if missing else "已有本机配置，无需联网"
    return dict(components=parts, needs_setup=bool(steps), offline=offline,
                estimated_bytes=0 if offline else remote_size + (SOFTWARE_BYTES if install else 0),
                minimum_free_bytes=((20 if offline else 22)*GiB + data_size if install else _remaining_space(data_size)),
                source=source, steps=steps, install=install, data_bytes=data_size,
                reuse_prefix=selected["selected_prefix"], reuse_data=_data(selected),
                summary=("需要补齐摄影测量组件" if install or missing else
                         "已发现本机组件，可直接接入并验证" if steps else "基础配置已就绪"))


def _source(detail):
    """Bind the installer and package revision independently of the display text."""
    from .offline_runtime import BUNDLE_SHA256
    if not detail["install"]:
        mode = "existing"
    elif detail["offline"]:
        mode = "offline"
    else:
        mode = "seed" if (COMPONENTS/"seed").is_dir() else "solver"
    release = BUNDLE_SHA256 if mode in ("offline", "seed") else None
    return mode, fingerprint([mode, release, moon_files() if detail["data_bytes"] else None])


def matching_source(report, detail, plan):
    mode, source_key = _source(detail)
    if (report["fingerprint"] != plan["fingerprint"] or
            fingerprint(detail) != plan["setup_key"] or plan.get("source_key", source_key) != source_key or
            plan["install"] is not detail["install"] or plan["offline"] is not detail["offline"] or
            plan["prefix"] != detail["reuse_prefix"] or plan["previous_data"] != detail["reuse_data"]):
        raise ValidationError("检测结果或安装来源发生变化，请重新生成补齐计划")
    return mode


def retry_plan(report, detail, directory=None, previous=None):
    """仅复用同一失败计划已完整解压的固定版本。保留原计划供执行前复核。"""
    if not detail["install"]:
        return None
    from .offline_runtime import BUNDLE_SHA256, inspect_destination
    inspecting_job = directory is not None
    try:
        if directory is None:
            # 配置诊断只读，不能在此把正在运行的任务标作已中断。
            root = Path(report["storage"]["path"])/"dependencies"
            job_id = small_json(root/"active.json")["id"]
            if not isinstance(job_id,str) or str(uuid.UUID(job_id)) != job_id:
                return None
            directory = root/"jobs"/job_id
            if small_json(directory/"state.json").get("status") not in ("failed","interrupted"):
                return None
            # 已解压但启动验证失败时，主入口仍可另建计划。原任务允许用户主动复验。
            if (directory/"failed-validation.json").is_file():
                return None
            previous = small_json(directory/"plan.json")
        if (previous.get("kind") != "setup" or not previous.get("source_key") or
                previous["id"] != directory.name or previous["destination"] != str(directory) or
                directory.resolve() != directory or matching_source(report,detail,previous) not in ("seed","offline")):
            return None
        _, installed = inspect_destination(directory/"environment", BUNDLE_SHA256)
        if not installed:
            return None
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        if inspecting_job:
            if isinstance(exc, ValidationError):
                raise
            raise ValidationError("原补齐目录无法核对，请重新生成补齐计划。") from exc
        return None
    remaining = 0 if detail["offline"] else detail["estimated_bytes"] - SOFTWARE_BYTES
    return dict(previous, reuse_environment=True, estimated_bytes=remaining, minimum_free_bytes=_remaining_space(detail["data_bytes"]),
                steps=["复核本次已解压的科研环境，保留已有文件", *detail["steps"][1:]],
                size_note="科研环境已解压，无需重新安装。仅预留剩余基础文件和验证空间。")


def current_setup(report):
    """Give the setup screen the same plan identity as the installer."""
    detail = describe(report)
    shown = dict(detail, setup_key=fingerprint(detail), source_key=_source(detail)[1],
                 fingerprint=report["fingerprint"])
    retry = retry_plan(report, detail)
    if retry:
        shown.update({k:retry[k] for k in ("estimated_bytes","minimum_free_bytes","steps")})
        shown["summary"] = "科研环境已解压，可继续补齐和验证"
    return shown


def plan(manager, report):
    detail = describe(report)
    if not detail["needs_setup"]:
        raise ValidationError("当前基础配置已就绪，无需重复安装")
    if platform.system() != "Linux" or platform.machine() not in ("x86_64","amd64"):
        raise ValidationError("自动安装目前支持 Linux x86_64，可手动接入已有环境")
    retry = retry_plan(report, detail)
    if retry:
        return retry
    job_id = str(uuid.uuid4())
    target = manager._directory(job_id)
    if detail["install"] or detail["data_bytes"]:
        if not str(target).isascii() or any(c in str(target) for c in " \t\n(),+$"):
            raise ValidationError("ISIS 和 ASP 需要纯英文、无空格的工作目录，请用 --data-dir 指定后重试")
    if detail["offline"] and detail["install"]:
        from .offline_runtime import inspect_bundle
        if not inspect_bundle(COMPONENTS/"science"):
            raise ValidationError("完整版缺少科研安装包，请重新解压")
    payload = {k: detail[k] for k in ("steps","offline","source","minimum_free_bytes","estimated_bytes","install")}
    payload.update(id=job_id, kind="setup", title="一键补齐基础配置", created_at=now(),
                   fingerprint=report["fingerprint"], setup_key=fingerprint(detail), source_key=_source(detail)[1],
                   tool_bins=list(map(str,manager.tool_bins)),
                   prefix=detail["reuse_prefix"], previous_data=detail["reuse_data"],
                   destination=str(target), versions={"isis":"10.0.0","stereo-pipeline":"3.7.0"} if detail["install"] else {},
                   size_note="下载量按固定版本估算，空间预留含安装缓存。" if not detail["offline"] else "离线安装，不下载组件。空间预留含解压缓存。",
                   notice="仅切换工作台配置，保留原环境和数据。扩展、观测时段核、月度暗场与 DEM 另行准备。")
    target.mkdir(parents=True)
    atomic_json(target/"plan.json", payload)
    return payload


def prepare_first_run(service):
    """仅全新完整版会自动展开随包资源。不执行自动发现的第三方程序。"""
    if not (COMPONENTS/"full").is_file():
        return
    manager = service.dependencies
    if manager.profile() or manager.active():
        return
    if any(path.exists() or path.is_symlink() for path in (manager.root/"profile.json",manager.root/"active.json")):
        service.setup_error = "检测到无法读取的已有配置或补齐记录。已保留原文件，请核对本机路径后手动接入。"
        return
    if (manager.root/"jobs").is_dir():
        # 用户可能只查看过方案，也可能因空间不足未启动。重开不代替用户确认。
        return
    report = manager.report()
    if report["selected_prefix"]:
        return
    service.setup_started = True
    try:
        job = manager.plan("setup")
        if not job["offline"] or not job["install"]:
            raise ValidationError("请核对本机配置后手动启用")
        manager.start(job["id"])
    except (OSError, ValidationError) as exc:
        service.setup_error = str(exc)


def _fetch(url, target, meta):
    """按公开包清单校验，断开后重试时跳过已完成的包。"""
    if _valid(target, meta):
        return
    target.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        part = Path(tmp)/"new"
        with urllib.request.urlopen(url, timeout=90) as response, part.open("xb") as f:
            written = 0
            while block := response.read(1024**2):
                written += len(block)
                if written > meta["bytes"]:
                    raise ValidationError("安装包大小超过清单 " + target.name)
                f.write(block)
        if not _valid(part, meta):
            raise ValidationError("下载未完成或校验不符 " + target.name)
        part.replace(target)


def _cache_file(path):
    if path.parent.resolve() != path.parent or path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValidationError("补齐缓存位置包含链接或异常文件，请核对后重试 " + str(path))
    return path


def _seed_copy(source, target, meta):
    if _valid(target, meta):
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        staged = Path(tmp)/"file"
        shutil.copyfile(source, staged)
        if not _valid(staged, meta):
            raise ValidationError("随包科研组件校验失败，请重新解压 " + source.name)
        staged.replace(target)


def _online_bundle(root, progress):
    from .offline_runtime import BUNDLE_SHA256, load_manifest
    seed = COMPONENTS/"seed"
    files = load_manifest(seed)["files"]
    cache = root/"downloads"/BUNDLE_SHA256
    manifest = seed/"manifest.json"
    _seed_copy(manifest, _cache_file(cache/"manifest.json"),
               {"bytes":manifest.stat().st_size, "sha256":BUNDLE_SHA256})
    packages = []
    for name, item in files.items():
        target = _cache_file(cache/name)
        if "channel" not in item:
            _seed_copy(seed/name, target, item)
        else:
            packages.append((name, item))

    def download(pair):
        name, item = pair
        try:
            _fetch("https://conda.anaconda.org/" + item["channel"] + "/" + name, cache/name, item)
        except (OSError, http.client.HTTPException) as exc:
            raise ValidationError(f"科研组件下载或写入中断 {name}。请检查网络与磁盘后重试，"
                                  f"已完成的包可复用。{str(exc)[:200]}") from exc

    with ThreadPoolExecutor(max_workers=4) as pool:
        try:
            for n, _ in enumerate(pool.map(download, packages), 1):
                if n % 10 == 0 or n == len(packages):
                    progress(f"校验科研组件 {n}/{len(packages)}")
        except Exception:
            pool.shutdown(cancel_futures=True)
            raise
    return cache


def _release_downloads(root):
    """仅释放当前清单的下载副本，保留未知内容和其他版本。"""
    from .offline_runtime import BUNDLE_SHA256, load_manifest
    cache = root/"downloads"/BUNDLE_SHA256
    if cache.resolve() != cache or not cache.is_dir():
        return
    for name in load_manifest(cache)["files"]:
        path = cache/name
        if path.parent.resolve() == path.parent:
            path.unlink(missing_ok=True)
    (cache/"manifest.json").unlink(missing_ok=True)


def _moon(prefix, old, directory, offline, progress):
    from .auxiliary import _overlay
    from .dependencies import child_environment
    from .isis_download import rclone_base
    from .scene_kernels import verify as verify_scenes
    missing = _missing(old)
    if not missing:
        return old
    cache = directory/"files"
    targets = {rel:_cache_file(cache/rel) for rel in missing}
    cache.mkdir(exist_ok=True)
    for group in ("base","lro","kplo"):
        files = [rel for rel, item in missing.items() if rel.startswith(group+"/") and not _valid(targets[rel], item)]
        if not files:
            continue
        progress(f"准备 {group.upper()} 基础文件 · {len(files)} 项")
        with tempfile.TemporaryDirectory(dir=directory) as scratch:
            tmp = Path(scratch)
            remote = [f for f in files if not (COMPONENTS/"moon"/f).is_file()]
            failure = None
            if not offline and remote:
                names = tmp/"files.txt"
                names.write_text("".join(rel.split("/",1)[1]+"\n" for rel in remote))
                command = rclone_base(prefix, group) + ["copy", group+":", str(tmp/group),
                            "--files-from-raw", str(names), "--no-traverse", "--max-transfer=512M"]
                try:
                    subprocess.run(command, env=child_environment(prefix), cwd=tmp, check=True, timeout=3600)
                except (OSError, subprocess.SubprocessError) as exc:
                    # rclone may already have finished individual files. Keep
                    # only verified copies before removing its temporary tree.
                    failure = exc
            bad = []
            for rel in files:
                bundled = offline or rel not in remote
                src = (COMPONENTS/"moon" if bundled else tmp) / rel
                if not _valid(src, missing[rel]):
                    bad.append(rel)
                    continue
                target = targets[rel]
                target.parent.mkdir(parents=True,exist_ok=True)
                if bundled:
                    staged = tmp/"file"
                    shutil.copyfile(src, staged)
                    staged.replace(target)
                else:
                    src.replace(target)
            if failure:
                reason = "超时" if isinstance(failure, subprocess.TimeoutExpired) else "中断"
                raise ValidationError(f"{group.upper()} 基础文件下载{reason}，已保留本批校验通过的 "
                                      f"{len(files)-len(bad)} 项。请检查网络与磁盘后重试。") from failure
            if bad:
                if offline:
                    raise ValidationError("离线包的月球基础文件缺失或校验失败，请重新解压完整安装包后重试 " + bad[0])
                raise ValidationError("基础文件缺失或校验失败，请检查安装包或数据源后重试 " + bad[0])
    previous = Path(old) if old and Path(old).is_dir() else None
    new = Path(tempfile.mkdtemp(prefix="isisdata-", dir=directory))
    _overlay(previous, new, targets)
    if _missing(new):
        raise ValidationError("合并后的月球基础数据不完整，未启用")
    if previous and (previous/".workbench-scene-kernels.json").is_file():
        verify_scenes(prefix, new, {"scenes":[], "blockers":[]}, previous)
    return str(new)


def verify_science(prefix, data):
    from .dependencies import child_environment
    env = child_environment(prefix, data)
    with tempfile.TemporaryDirectory(prefix="pwb-python-") as cwd:
        env.update(HOME=cwd, OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1")
        check = ("import cv2, numpy; from osgeo import gdal, ogr, osr; "
                 "assert callable(cv2.SIFT_create) and gdal.GetDriverByName('GTiff') is not None; print('ok')")
        try:
            result = subprocess.run([str(Path(prefix)/"bin/python"),"-I","-B","-c",check],
                                    cwd=cwd,env=env,capture_output=True,timeout=40)
            return result.returncode == 0 and result.stdout.strip().endswith(b"ok")
        except (OSError,subprocess.SubprocessError):
            return False


def save_validation(manager, validation):
    """环境切换已经成功，无法写入验证回执时只需提示复验。"""
    try:
        atomic_json(manager.root/"validation.json", validation)
    except OSError as exc:
        warning = "配置已切换，验证记录未能保存。请在「基础配置」中重新验证。"
        print(warning, exc, flush=True)
        return warning


def execute(manager, directory, plan):
    from .production import locked

    def progress(message):
        print(now(),message,flush=True)
        atomic_json(directory/"state.json", {"status":"running", "stage":message, "updated_at":now()})

    def check():
        report = manager.report()
        return matching_source(report, describe(report), plan)
    mode = check()
    prefix = plan["prefix"]
    if plan["install"]:
        target = directory/"environment"
        if mode in ("offline", "seed"):
            from .offline_runtime import install_bundle, BUNDLE_SHA256
            source = COMPONENTS/"science" if plan["offline"] else manager.root/"downloads"/BUNDLE_SHA256
            existing = target.exists() or target.is_symlink()
            # 用户确认的复核计划不允许悄悄变成一次完整下载或解压。
            if plan.get("reuse_environment"):
                from .offline_runtime import inspect_destination
                _, installed = inspect_destination(target, BUNDLE_SHA256)
                if not installed:
                    raise ValidationError("原科研环境目录已丢失，请重新生成补齐计划。")
                progress("复核已有科研环境目录")
            else:
                if mode == "seed" and not existing:
                    source = _online_bundle(manager.root, progress)
                progress("复核已有科研环境目录" if existing else "核验并安装独立科研环境")
                install_bundle(source, target, BUNDLE_SHA256)
        else:
            progress("准备独立科研环境")
            manager.install_software(directory, target)
        prefix = str(target)
    else:
        progress("复用已检测的科研环境")
    with locked(manager.data_dir/"auxiliary.lock"):
        data = _moon(prefix, plan["previous_data"], directory, plan["offline"], progress)
        progress("验证工具和科研 Python")
        profile = {"prefix":prefix, "isisdata":data}
        verified = manager.verify(profile, persist=False)
        if any(c["status"] != "ready" for c in software(verified)):
            if plan["install"]:
                atomic_json(directory/"failed-validation.json", verified["validation"] or {})
            else:
                # 保存同一路径、同一签名的启动失败，避免下个计划重复选择故障环境。
                original = manager.report()
                if original["fingerprint"] == verified["fingerprint"]:
                    atomic_json(manager.root/"validation.json", verified["validation"])
                elif original["selected_prefix"] != prefix:
                    candidate = probe(manager.data_dir,profile={"prefix":prefix,"isisdata":plan["previous_data"]})
                    atomic_json(manager.root/"failed-candidate.json",{"fingerprint":candidate["fingerprint"]})
            raise ValidationError("科研环境未通过启动或依赖验证，未切换当前配置。请检查基础配置中的工具明细。")
        check()
        if _missing(data):
            raise ValidationError("验证期间月球基础文件已变化，未切换配置，请重试补齐。")
        manager.configure(profile,expected_fingerprint=plan["fingerprint"])
        warning = save_validation(manager, verified["validation"])
    if mode == "seed":
        try:
            _release_downloads(manager.root)
        except (OSError, ValueError) as exc:
            print("未完全释放下载缓存", exc, flush=True)
    atomic_json(directory/"state.json", {"status":"completed","updated_at":now(),"warning":warning,
        "notice":"" if warning else "基础配置已就绪。按景准备轨道、姿态、暗场等辅助文件后再开展影像处理。"})
    return 0
