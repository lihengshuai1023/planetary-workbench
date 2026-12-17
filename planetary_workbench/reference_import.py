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
from .dem_coverage import boundary_coverage
from .dependencies import child_environment
from .domain import ValidationError
from .filechecks import inspect_reference
from .raster_metadata import assess_header, probe_raster
from .shapefiles import dependencies, validate_crs


def _prefix(service):
    prefix = service.environment().get("selected_prefix")
    if prefix and (Path(prefix) / "bin/python").is_file():
        return str(prefix)
    if (Path(sys.prefix) / "bin/python").is_file() and importlib.util.find_spec("osgeo"):
        return sys.prefix
    raise ValidationError("请在「基础配置」中接入含 GDAL 的处理环境，再检查参考 DEM。")


def _candidate(task, item, header):
    blockers = [check["detail"] for check in header["checks"] if check["status"] != "passed"]
    state = inspect_reference(item, include_metadata=True)
    if state["status"] != "attributes_match":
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
        "crs_name": header["crs_name"], "geotransform": header["geotransform"],
        "pixel_unit": pixel_unit,
        "width": header["width"], "height": header["height"],
        "band": header["bands"][0] if header["bands"] else {},
        "checked_at": header["checked_at"],
        "bound": (task.get("reference_dem") or {}).get("product_id") == item["id"],
    }


def list_dems(service, task_id):
    """从任务全部已检查的候选中读取，不受本地影像搜索或分页影响。"""
    task = service.store.get_task(task_id)
    bound = (task.get("reference_dem") or {}).get("product_id")
    with service.store.connection() as db:
        rows = db.execute("""
            SELECT p.id, p.path, p.size, p.mtime_ns, p.metadata_signature,
                   json_extract(p.metadata, '$.raster_metadata') AS header
            FROM products p JOIN task_products t ON p.id = t.product_id
            WHERE t.task_id = ? AND json_extract(p.metadata, '$.raster_metadata.candidate') = 1
            ORDER BY p.id = ? DESC, json_extract(p.metadata, '$.raster_metadata.checked_at') DESC, p.path
        """, (task_id, bound)).fetchall()
    return [_candidate(task, row, json.loads(row["header"])) for row in rows]


def import_dem(service, task_id, path):
    """仅接受单个 GeoTIFF。复用任务目录的路径去重、伴随元数据和检查记录。"""
    if not isinstance(path, (str, Path)) or not Path(path).is_absolute() or "\x00" in str(path):
        raise ValidationError("请选择本机参考 DEM 文件的绝对路径。")
    try:
        source = Path(path).resolve(strict=True)
        info = source.stat()
    except (OSError, RuntimeError) as exc:
        raise ValidationError("找不到参考 DEM 或无法访问，请检查路径和磁盘挂载状态。") from exc
    if not stat.S_ISREG(info.st_mode) or source.suffix.lower() not in (".tif", ".tiff"):
        raise ValidationError("请选择一份月球高程 GeoTIFF（.tif 或 .tiff），不要选择目录或相机原片。")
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
    return _candidate(service.store.get_task(task_id), item, item["metadata"]["raster_metadata"])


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
