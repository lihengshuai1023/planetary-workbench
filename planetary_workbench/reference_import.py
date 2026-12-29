"""参考 DEM 专用入口。登记与检查不修改任务版本、影像勾选或高程声明。"""

import importlib.util
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import time

from .archive_files import attrs, publish
from .auditstate import fingerprint
from .dem_coverage import boundary_coverage, interpolation_warning
from .dependencies import child_environment
from .domain import ValidationError
from .filechecks import inspect_reference
from .raster_metadata import assess_header, height_conflict, needs_role_check, probe_raster
from .shapefiles import dependencies, validate_crs


def _prefix(service):
    prefix = service.environment().get("selected_prefix")
    if prefix and (Path(prefix) / "bin/python").is_file():
        return str(prefix)
    if (Path(sys.prefix) / "bin/python").is_file() and importlib.util.find_spec("osgeo"):
        return sys.prefix
    raise ValidationError("请在「基础配置」中接入含 GDAL 的处理环境，再检查参考 DEM。")


def _candidate(task, item, header, *, failed=False):
    blockers = [check["detail"] for check in header["checks"] if check["status"] != "passed"]
    if conflict := height_conflict(header):
        blockers.append(conflict)
    if failed:
        # 目录保留上次成功的头部供追溯，但新一次失败后不能继续据此绑定。
        blockers.append("上次栅格检查未通过，请重新检查参考 DEM。")
    state = inspect_reference(item, include_metadata=True)
    file_version = None
    if state["status"] == "attributes_match":
        try:
            info = Path(item["path"]).lstat()
            if stat.S_ISREG(info.st_mode):
                file_version = fingerprint(attrs(info))
        except OSError:
            pass
    if not file_version or ("file_version" in header and header["file_version"] != file_version):
        blockers.append("参考 DEM 或伴随文件已变化或无法访问，请重新导入。")
    candidate = header["candidate"] and not blockers
    coverage = boundary_coverage(task.get("region"), header) if candidate else {
        "status": "not_checked", "detail": "请先解决栅格检查问题，再核对研究区覆盖。"
    }
    pixel_unit = None
    if candidate:
        # 高程单位和像元间距单位是两回事。全球 LDEM 是经纬网，像元间距以度计。
        try:
            _, CRS = dependencies()
            _, crs = validate_crs(header["wkt"].encode(), CRS)
            pixel_unit = "degree" if crs.is_geographic else "m"
        except ValidationError as exc:
            blockers.append(str(exc))
            candidate = False
    return {
        "id": item["id"], "path": item["path"], "size": item["size"],
        "candidate": candidate, "blockers": blockers, "coverage": coverage,
        "edge_warning": interpolation_warning(coverage, header),
        "recheck_role": needs_role_check(header),
        "crs_name": header["crs_name"], "geotransform": header["geotransform"],
        "pixel_unit": pixel_unit,
        "width": header["width"], "height": header["height"],
        "band": header["bands"][0] if header["bands"] else {},
        "height_reference": header.get("height_reference"), "pixel_values": header.get("workbench_unit"),
        "checked_at": header["checked_at"], "file_version": file_version,
        "bound": (task.get("reference_dem") or {}).get("product_id") == item["id"],
    }


def _with_buffer(service, task, result):
    """只为本库有效的同一次立体成图提供另一个候选。不可由相邻文件名推断。"""
    if not result.get("candidate") or not result.get("edge_warning"):
        return result
    source = Path(result["path"])
    if source.parts[-3:] != ("results", "dem", "terrain-DEM.tif"):
        return result
    from . import production
    try:
        run = source.parents[2]
        if (run.parent.parent != service.store.data_dir / "production" or
                service.production._run(run.parent.name, run.name) != run):
            return result
        state = production.document(run / "state.json")
        snap = production.snapshot_for(run, state)
        if (state["status"] != "succeeded" or snap["options"]["mode"] != "stereo_dom" or
                "dem" in production.invalid_steps(run, state, snap)):
            return result
        step, = [r for r in state["completed"] if r["id"] == "dem" and r["kind"] == "dem"]
        main, = [item for item in step["files"] if item["role"] == "product"]
        extra, = [item for item in step["files"] if item["role"] == "interpolation"]
        if (production.artifact(source.parent, main) != source or
                fingerprint(main["attrs"]) != result["file_version"] or extra["name"] != "interpolation-DEM.tif"):
            return result
        path = production.artifact(source.parent, extra)
        token = fingerprint([task["id"], task["revision"], result["id"], result["checked_at"],
                             str(source), state["hash"], main, extra])
        result["buffer"] = dict(path=str(path), token=token, version=fingerprint(extra["attrs"]))
    except (KeyError, IndexError, TypeError, OSError, ValueError, RuntimeError):
        # 旧版、被移动或失效的附件不阻止单独检查用户指定的地形。
        pass
    return result


def list_dems(service, task_id):
    """从任务全部已检查的候选中读取，不受本地影像搜索或分页影响。"""
    task = service.store.get_task(task_id)
    bound = (task.get("reference_dem") or {}).get("product_id")
    with service.store.connection() as db:
        rows = db.execute("""
            SELECT p.id, p.path, p.size, p.mtime_ns, p.metadata_signature,
                   json_extract(p.metadata, '$.raster_metadata') AS header,
                   json_extract(p.metadata, '$.raster_failure') AS failed
            FROM products p JOIN task_products t ON p.id = t.product_id
            WHERE t.task_id = ? AND json_extract(p.metadata, '$.raster_metadata.candidate') = 1
            ORDER BY p.id = ? DESC, json_extract(p.metadata, '$.raster_metadata.checked_at') DESC, p.path
        """, (task_id, bound)).fetchall()
    return [_with_buffer(service, task, _candidate(task, row, json.loads(row["header"]), failed=row["failed"]))
            for row in rows]


def import_dem(service, task_id, path, *, buffer_token=None):
    """仅接受单个 GeoTIFF。复用任务目录的路径去重、伴随元数据和检查记录。"""
    if not isinstance(path, (str, Path)) or not Path(path).is_absolute() or "\x00" in str(path):
        raise ValidationError("请选择本机参考 DEM 文件的绝对路径。")
    expected = None
    if buffer_token is not None:
        # 提示和点击之间原任务、参考检查、同批附件都可能发生变化。
        entry = next((r for r in list_dems(service, task_id) if r["path"] == str(path)), None)
        expected = (entry or {}).get("buffer")
        if not expected or expected["token"] != buffer_token:
            raise ValidationError("原地形或同批缓冲文件已变化，请重新检查参考 DEM。")
        path = expected["path"]
    try:
        source = Path(path).resolve(strict=True)
        info = source.stat()
        if not os.access(source, os.R_OK):
            raise PermissionError
    except PermissionError as exc:
        raise ValidationError("读取参考 DEM 的权限不足，请检查后台账户的文件和目录权限。") from exc
    except (OSError, RuntimeError) as exc:
        if str(path) != str(path).rstrip():
            raise ValidationError("参考 DEM 路径末尾含空白，无法访问该文件，请核对路径。") from exc
        raise ValidationError("找不到参考 DEM 或无法访问，请检查路径和磁盘挂载状态。") from exc
    if not stat.S_ISREG(info.st_mode) or source.suffix.lower() not in (".tif", ".tiff"):
        if source.name != source.name.rstrip():
            raise ValidationError("参考 DEM 文件名末尾含空白，请选择以 .tif 或 .tiff 结尾的文件。")
        raise ValidationError("请选择一份月球高程 GeoTIFF（.tif 或 .tiff），不要选择目录或相机原片。")
    if not info.st_size:
        raise ValidationError("参考 DEM 是空文件，请检查复制或下载是否完成。")
    if expected and (str(source) != path or fingerprint(attrs(info)) != expected["version"]):
        raise ValidationError("带缓冲的 DEM 已变化，请重新检查原地形。")
    prefix = _prefix(service)
    result = service.catalog.import_references(task_id, {source: attrs(info)})
    if result["errors"]:
        raise ValidationError("登记参考 DEM 失败，" + result["errors"][0])
    with service.store.connection() as db:
        row = db.execute("""
            SELECT p.id FROM products p JOIN task_products t ON p.id = t.product_id
            WHERE t.task_id = ? AND p.path = ?
        """, (task_id, str(source))).fetchone()
    if not row:
        raise ValidationError("未找到本任务的参考 DEM 记录，请重新导入。")
    item = service.catalog.inspect_raster(task_id, row[0], prefix)
    task = service.store.get_task(task_id)
    candidate = _candidate(task, item, item["metadata"]["raster_metadata"],
                           failed=item["metadata"].get("raster_failure"))
    if candidate["file_version"] != fingerprint(attrs(info)):
        raise ValidationError("参考 DEM 在登记期间发生变化，请重新导入并检查。")
    return _with_buffer(service, task, candidate)


def _run(prefix, work, request=None, stopped=None):
    env = child_environment(prefix)
    env.update(HOME=str(work), TMPDIR=str(work), GDAL_PAM_ENABLED="NO", PROJ_NETWORK="OFF",
               GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR", GDAL_NUM_THREADS="1")
    cmd = [str(Path(prefix) / "bin/python"), "-I", "-B", str(Path(__file__).with_name("lola_raster.py"))]
    deadline = time.monotonic() + (15 if request is None else 3600)
    with tempfile.TemporaryFile() as data, tempfile.TemporaryFile() as log:
        data.write(json.dumps(request, allow_nan=False).encode())
        data.seek(0)
        process = subprocess.Popen(cmd, cwd=work, env=env, stdin=data, stdout=log, stderr=subprocess.STDOUT)
        try:
            while process.poll() is None:
                if stopped and stopped():
                    raise ValidationError("已取消 LOLA DEM 转换")
                if time.monotonic() > deadline:
                    raise ValidationError("LOLA DEM 转换或环境检查超时，请检查磁盘和 GDAL 环境。")
                try:
                    process.wait(timeout=0.25)
                except subprocess.TimeoutExpired:
                    continue
            if process.returncode:
                log.seek(max(0, log.tell() - 1000))
                lines = log.read().decode(errors="replace").strip().splitlines()
                hint = ("请在「基础配置」中接入含 GDAL 和 NumPy 的处理环境，再下载 LOLA DEM。"
                        if request is None else "LOLA DEM 转换未完成，请核对磁盘空间和来源文件。")
                raise ValidationError(hint + (lines[-1] if lines else ""))
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()


def check_lola_environment(service):
    """在发起大型下载前确认工作台能解析月球 CRS，处理环境能输出 GeoTIFF。"""
    dependencies()
    prefix = _prefix(service)
    try:
        with tempfile.TemporaryDirectory(prefix="lola-check-") as scratch:
            _run(prefix, Path(scratch))
    except OSError as exc:
        raise ValidationError("无法启动 LOLA DEM 转换器，请在「基础配置」中检查 GDAL 环境。") from exc
    return prefix


def convert_lola(service, product, src, dst, stopped):
    """用已校验的 LDEM 描述恢复相对高程，在临时目录完成后独占发布。"""
    prefix = _prefix(service)
    src, dst = Path(src), Path(dst)
    if not src.is_absolute() or not dst.is_absolute():
        raise ValidationError("LOLA DEM 转换须使用本机绝对路径。")
    if stopped():
        raise ValidationError("已取消 LOLA DEM 转换")
    spec = {k: product[k] for k in ("id", "width", "height", "geotransform", "wkt",
                                    "kind", "scale", "offset", "nodata", "dtype")}
    spec.update({k: product[k] for k in ("minimum", "maximum") if k in product})
    _, CRS = dependencies()
    _, crs = validate_crs(spec["wkt"].encode(), CRS)
    if (spec["kind"] not in ("global", "polar") or (spec["kind"] == "global") != crs.is_geographic
            or spec["dtype"] != "<i2" or spec["scale"] != 0.5 or spec["offset"] != 0):
        raise ValidationError("LOLA DEM 的网格或高程编码与已支持的 LDEM 标签不符。")
    try:
        if dst.exists() or dst.is_symlink():
            raise ValidationError("目标 GeoTIFF 已存在，未覆盖。")
        info = src.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size != product["bytes"] or (
                info.st_size != spec["width"] * spec["height"] * 2):
            raise ValidationError("LOLA IMG 与标签声明的文件大小不符，请重新下载。")
        with tempfile.TemporaryDirectory(prefix=".lola-", dir=dst.parent) as scratch:
            work = Path(scratch)
            _run(prefix, work, {**spec, "src": str(src)}, stopped)
            if stopped():
                raise ValidationError("已取消 LOLA DEM 转换")
            target = work / "terrain.tif"
            header = probe_raster(target, prefix)
            review = assess_header(header)
            if conflict := height_conflict(header):
                raise ValidationError(conflict)
            if not review["candidate"] or (header["width"], header["height"]) != (spec["width"], spec["height"]):
                raise ValidationError("LOLA DEM 转换后的空间参考或尺寸检查未通过，未写入目标文件。")
            if attrs(src.lstat()) != attrs(info):
                raise ValidationError("LOLA IMG 在转换期间发生变化，请重新下载。")
            if stopped():
                raise ValidationError("已取消 LOLA DEM 转换")
            directory = os.open(dst.parent, os.O_DIRECTORY | os.O_RDONLY)
            try:
                publish(directory, str(target.relative_to(dst.parent)), dst.name)
            finally:
                os.close(directory)
    except FileExistsError as exc:
        raise ValidationError("目标 GeoTIFF 已存在，未覆盖。") from exc
    except OSError as exc:
        raise ValidationError("LOLA DEM 转换失败，请检查磁盘空间和文件权限。" + str(exc)) from exc
