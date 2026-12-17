"""月球处理的可执行子图。独立于控制网和平差的长期规划。"""

import os
import shutil
from pathlib import Path

from . import __version__
from .archive_files import attrs
from .auditstate import fingerprint
from .domain import ValidationError
from .network_adjustment import check_pair, network_reference
from .production_grid import make_grid, pixel_size
from .production_inputs import check_source, describe_camera, reference, shadow_kernels
from .raster_metadata import assess_header, probe_raster, reference_status

MODES = {
    "calibrate": "辐射定标与 CDR 转换",
    "camera": "相机初始化与检查",
    "geometry": "球体几何校正",
    "ortho": "参考 DEM 正射投影",
    "dem": "立体 DEM",
    "dom": "参考 DEM 正射与 DOM",
    "stereo_dom": "立体 DEM、正射与 DOM",
    "mosaic": "已有正射影像镶嵌 DOM",
}
STEREO = ("dem", "stereo_dom")
MOSAIC = ("dom", "stereo_dom", "mosaic")
MAX_SCENES = 12
RESERVE = 512 * 1024**2


def calibration_settings(values):
    """仅允许不改变流程输出单位与相机尺寸的参数，单命令的更多选项在命令库提供。"""
    keys = {"lronaccal.darkfiletype", "lronacecho.delta", "lronacecho.smoothingrows",
            "shadowcamcal.biasavgtype"}
    if not isinstance(values,dict) or not values or set(values)-keys:
        raise ValidationError("请检查自定义定标参数")
    if values.get("lronaccal.darkfiletype","PAIR") not in ("PAIR","NEAREST"):
        raise ValidationError("NAC 暗场文件只支持 PAIR 或 NEAREST")
    if values.get("shadowcamcal.biasavgtype","MEAN") not in ("MEAN","MEDIAN"):
        raise ValidationError("ShadowCam 偏置统计只支持 MEAN 或 MEDIAN")
    delta = values.get("lronacecho.delta",0.326)
    rows = values.get("lronacecho.smoothingrows",20)
    if type(delta) not in (float,int) or not 0 <= delta <= 1 or type(rows) is not int or not 2 <= rows <= 4096:
        raise ValidationError("回波系数须在 0–1 之间，平滑行数须为 2–4096 的整数")
    return {key:values[key] for key in sorted(values)}


def options(raw):
    if not isinstance(raw, dict) or not isinstance(raw.get("mode"), str) or raw["mode"] not in MODES:
        raise ValidationError("请选择处理阶段")
    mode = raw["mode"]
    ids = raw.get("image_ids")
    if (
        not isinstance(ids, list)
        or not 1 <= len(ids) <= MAX_SCENES
        or any(not isinstance(i, str) or not 1 <= len(i) <= 128 for i in ids)
        or len(set(ids)) != len(ids)
    ):
        raise ValidationError(f"请按顺序选择 1–{MAX_SCENES} 个不同的本任务输入")
    if mode in STEREO and len(ids) != 2:
        raise ValidationError("立体处理需要两次不同观测的影像，依次为左片、右片")
    result = {"mode": mode, "image_ids": ids}
    if mode != "mosaic" and "isis" in raw:
        result["isis"] = calibration_settings(raw["isis"])
    if mode not in ("calibrate", "camera"):
        result["resolution_m"] = pixel_size(raw.get("resolution_m"))
    if mode == "stereo_dom":
        result["dem_resolution_m"] = pixel_size(raw.get("dem_resolution_m"))
    if mode == "mosaic":
        if raw.get("confirm_ortho") is not True:
            raise ValidationError("请确认影像均为同一物理量、可共同镶嵌的月球正射 GeoTIFF")
        result["confirm_ortho"] = True
    elif mode != "calibrate":
        if type(raw.get("confirm_calibrated", False)) is not bool:
            raise ValidationError("定标确认须为布尔值")
        result["confirm_calibrated"] = raw.get("confirm_calibrated", False)
        if type(raw.get("nac_spice", False)) is not bool:
            raise ValidationError("LRO 归档查询选项须为布尔值")
        result["nac_spice"] = raw.get("nac_spice", False)
    if mode in MOSAIC:
        blend = raw.get("blend", "mean")
        if blend not in ("mean", "first"):
            raise ValidationError("重叠区仅支持均值或按输入顺序取首个有效值")
        result["blend"] = blend
    if mode in STEREO:
        matching = raw.get("matching", "asp_bm")
        if matching not in ("asp_bm", "asp_mgm"):
            raise ValidationError("立体匹配只支持 ASP BM 或 ASP MGM")
        result["matching"] = matching
        if type(raw.get("bundle", False)) is not bool:
            raise ValidationError("双景相对平差选项须为布尔值")
        result["bundle"] = raw.get("bundle", False)
        windows = raw.get("windows")
        if windows is not None and (
            not isinstance(windows, list)
            or len(windows) != 2
            or any(
                not isinstance(win, list)
                or len(win) != 4
                or any(type(v) is not int or v < 0 for v in win)
                or min(win[2:]) < 128
                for win in windows
            )
        ):
            raise ValidationError("立体窗口填写从零开始的 x、y、宽、高，宽高至少 128 像元")
        result["windows"] = windows
        margin = raw.get("auto_margin")
        if margin is not None:
            if windows is not None:
                raise ValidationError("请在自动定位和手动匹配窗口中选择一种方式")
            if type(margin) is not int or not 64 <= margin <= 8192:
                raise ValidationError("自动匹配窗口外扩量须为 64–8192 之间的整数像元")
            result["auto_margin"] = margin
        if "control_network" in raw:
            if not result["bundle"] or windows is not None or margin is not None:
                raise ValidationError("使用控制网时请启用双景相对平差并选择两景全幅")
            result["control_network"] = network_reference(raw["control_network"])
    if set(raw) - set(result):
        raise ValidationError("当前处理阶段包含不支持的参数")
    return result


def build_steps(mode, images, matching="asp_bm", bundle=False, crop=False):
    steps = []

    def add(kind, label, tools, parents=(), idx=None):
        key = kind if idx is None else f"{kind}-{idx + 1:02d}"
        if idx is not None:
            label = f"{idx + 1} · {label} · " + images[idx]["product_id"]
        steps.append(
            {
                "id": key,
                "kind": kind,
                "label": label,
                "tools": tools,
                "dependencies": list(parents),
                "index": idx,
            }
        )
        return key

    if mode == "mosaic":
        add("mosaic", "正射镶嵌与重叠统计", ["python"])
        return steps
    terrain = None
    if mode in ("dom", "ortho"):
        terrain = add("reference", "参考 DEM 对齐与有效值检查", ["python"])
    cameras = []
    for idx, image in enumerate(images):
        parents = []
        if image["level"] == "edr":
            names = (
                ["shadowcam2isis", "shadowcamcal"]
                if image["sensor"] == "shadowcam"
                else ["lronac2isis", "lronaccal", "lronacecho"]
            )
            parents = [add("calibrate", "辐射定标", names + ["python"], idx=idx)]
        elif image["level"] == "cdr":
            parents = [add("cdr", "CDR 转换与 I/F 核对", ["pds2isis", "editlab", "python"], idx=idx)]
        if mode != "calibrate":
            tools = [] if image["attached_camera"] else ["spiceinit"]
            cameras.append(add("camera", "相机初始化与网格检查", tools + ["campt", "python"], parents, idx))
    if mode in STEREO:
        tool = "parallel_stereo" if matching == "asp_mgm" else "stereo"
        if bundle:
            tools = ["crop", "campt", "bundle_adjust"] if crop else ["bundle_adjust"]
            adjusted = add("bundle", "双景相对平差与残差检查", tools, cameras)
            cameras = [adjusted, adjusted]
            cloud = add("stereo", "立体匹配与三角交会", [tool, "python"], [adjusted])
        else:
            cloud = add("stereo", "立体匹配与三角交会", ["campt", tool, "python"], cameras)
        terrain = add("dem", "DEM 与交会误差栅格", ["point2dem", "python"], [cloud])
    orthos = []
    if mode in ("geometry", "ortho", "dom", "stereo_dom"):
        for idx, camera in enumerate(cameras):
            orthos.append(
                add(
                    "ortho" if terrain else "geometry",
                    "地形正射投影" if terrain else "球体几何校正",
                    ["mapproject_single", "python"],
                    [camera, terrain] if terrain else [camera],
                    idx,
                )
            )
    if mode in MOSAIC:
        add("mosaic", "正射镶嵌与重叠统计", ["python"], orthos)
    return steps


def processing_steps(opts, images):
    return build_steps(
        opts["mode"],
        images,
        opts.get("matching"),
        opts.get("bundle", False),
        bool(opts.get("auto_margin") or opts.get("windows")),
    )


def _get_product(catalog, task_id, key):
    try:
        return catalog.detail(task_id, key)
    except KeyError as exc:
        raise ValidationError("找不到当前任务的输入，请刷新本地目录") from exc


def _images(task, catalog, opts, prefix):
    images = []
    dem_id = (task.get("reference_dem") or {}).get("product_id")
    for key in opts["image_ids"]:
        if key == dem_id:
            raise ValidationError("参考地形不能同时作为待处理影像")
        product = _get_product(catalog, task["id"], key)
        record = reference(product)
        path = Path(record["path"])
        try:
            if opts["mode"] == "mosaic":
                header = probe_raster(path, prefix)
                if header.get("workbench_product") not in ("", None, "ortho", "mosaic"):
                    raise ValidationError("不能将球体投影、地形、误差或计数图当作正射影像")
                review = assess_header({**header, "workbench_product": ""})
                if not review["candidate"]:
                    raise ValidationError("请提供单波段米制投影或经纬度的月球正射 GeoTIFF")
                record.update(
                    level="ortho",
                    unit=header.get("workbench_unit") or "declared_ortho",
                    header_sha256=fingerprint(header),
                )
            else:
                if product["metadata"].get("label_conflicts"):
                    raise ValidationError("伴随元数据和已读取的标签冲突，请核对来源")
                record.update(describe_camera(path, declared=opts.get("confirm_calibrated", False),
                                              for_calibration=opts["mode"] == "calibrate"))
                if opts["mode"] == "calibrate" and record["level"] not in ("edr", "cdr"):
                    raise ValidationError("该产品不是原始 EDR，无需重复定标")
        except ValidationError as exc:
            raise ValidationError(f"{path.name} · {exc}") from exc
        check_source(record)
        images.append(record)
    if len({tuple(i["attrs"][:2]) for i in images}) != len(images):
        raise ValidationError("所选影像中有指向同一文件的重复引用")
    if opts["mode"] in STEREO:
        a, b = images
        if a["sensor"] != b["sensor"] or a["observation"] == b["observation"] or a["start"] == b["start"]:
            raise ValidationError("立体对须来自同一仪器系列的两次不同观测，不能使用同次观测的 NAC 左右片")
        if opts["windows"]:
            for (x, y, w, h), image in zip(opts["windows"], images):
                width = (
                    3072 if image["sensor"] == "shadowcam" and image["level"] == "edr" else image["samples"]
                )
                if x + w > width or y + h > image["lines"]:
                    raise ValidationError(f"{image['name']} 的立体窗口超出定标后影像尺寸")
    if opts["mode"] in MOSAIC and len({(i.get("sensor"), i["unit"]) for i in images}) != 1:
        raise ValidationError("DOM 输入必须来自相同仪器系列，且辐射单位一致")
    return images


def auxiliary_signatures(data, images, mode):
    """按处理阶段核对 ISISDATA 固定子目录。不遍历底图、DEM 或用户影像。"""
    if mode == "mosaic" or not data:
        return {}
    folders = set()
    for image in images:
        mission = "kplo" if image["sensor"] == "shadowcam" else "lro"
        if image["level"] == "edr":
            folders.add(mission + "/calibration")
            if mission == "lro":
                folders.add("lro/calibration/nac_darks")
        if mode != "calibrate" and not image["attached_camera"]:
            folders.update("base/kernels/" + key for key in ("fk", "lsk", "pck", "spk"))
            folders.update(f"{mission}/kernels/{key}" for key in ("fk", "iak", "ik", "pck", "sclk", "tspk"))
            if not image.get("lro_archive") and not image.get("scene_kernels"):
                folders.update(f"{mission}/kernels/{key}" for key in ("spk", "ck"))
    signatures = {}
    for name in sorted(folders):
        path = Path(data) / name
        if path.is_dir():
            try:
                with os.scandir(path) as files:
                    records = {
                        f.name: attrs(f.stat()) for f in files if not f.name.startswith(".") and f.is_file()
                    }
            except OSError as exc:
                raise ValidationError(f"无法核对科研辅助文件 {name}，请检查目录权限和完整性") from exc
            signatures[name] = {"count": len(records), "attributes_sha256": fingerprint(records)}
    return signatures


def _environment(report, steps, images, mode, warnings, blockers):
    prefix = Path(report["selected_prefix"])
    raw = next((a["path"] for a in report["auxiliary"] if a["name"] == "ISISDATA"), None)
    data = Path(raw).resolve() if raw else None
    required = {name for step in steps for name in step["tools"]}
    if "parallel_stereo" in required:
        required.update(("parallel", "stereo_blend", "gdal_translate"))
    if {"stereo", "parallel_stereo"} & required:
        required.update(
            ("stereo_parse", "stereo_pprc", "stereo_corr", "stereo_rfne", "stereo_fltr", "stereo_tri")
        )
    tools = {}
    for name in sorted(required):
        path = prefix / "bin" / name
        if path.is_file() and os.access(path, os.X_OK):
            tools[name] = attrs(path.stat())
        else:
            blockers.append("所选科研环境未找到 " + name)
    if mode != "mosaic":
        if not data or not data.is_dir():
            blockers.append("请在「基础配置」中接入 ISISDATA")
        else:
            for image in images:
                mission = "kplo" if image["sensor"] == "shadowcam" else "lro"
                if image["level"] == "edr" and not (data / mission / "calibration").is_dir():
                    blockers.append(f"未发现 {mission} 定标数据")
                if mode == "calibrate" or image["attached_camera"] or image.get("scene_kernels"):
                    continue
                if mission == "kplo":
                    image["fallback"] = shadow_kernels(data, image)
                if image.get("lro_archive"):
                    continue
                if not image.get("fallback"):
                    missing = [d for d in ("ck", "spk") if not (data / mission / "kernels" / d).is_dir()]
                    if missing:
                        blockers.append(
                            f"{image['name']} 缺少 {mission}/kernels 下的 {'、'.join(missing)}。"
                            "可先单独定标，再接入含观测时段核文件的 ISISDATA 或使用已初始化的定标 CUB"
                        )
                else:
                    warnings.append(
                        f"{image['name']} 如本地索引找不到核文件，将用已列出的日期匹配 CK/SPK 再试，并核对相机采样"
                    )
    return {
        "prefix": str(prefix),
        "isisdata": str(data) if data else None,
        "tools": tools,
        "auxiliary": auxiliary_signatures(data, images, mode),
        "versions": {p["name"]: p.get("version") for p in report.get("packages", [])},
    }


def estimate(images, opts, grids):
    pixels = sum(i.get("samples", 0) * i.get("lines", 0) for i in images)
    # 原片隔离、定标/相机成果、重投影和临时瓦片。立体中间文件随纹理和搜索范围变化。
    total = sum(i["size"] for i in images) + pixels * 16
    total += sum(g["width"] * g["height"] for g in grids.values()) * (len(images) + 4) * 8
    if opts["mode"] in STEREO:
        pair_pixels = sum(w[2] * w[3] for w in opts["windows"]) if opts["windows"] else pixels
        total += pair_pixels * 96
    return total + RESERVE


def make_plan(catalog, report, task_id, raw, *, frozen_network=None):
    opts = options(raw)
    mode = opts["mode"]
    task = catalog.store.get_task(task_id)
    prefix = report.get("selected_prefix")
    if not prefix:
        raise ValidationError("请先在「基础配置」中定位含 GDAL 的 ISIS / ASP 科研环境")
    grids = {}
    if "resolution_m" in opts:
        grids["output"] = make_grid(task["region"], opts["resolution_m"], kind="dem" if mode == "dem" else "image")
    if "dem_resolution_m" in opts:
        grids["dem"] = make_grid(task["region"], opts["dem_resolution_m"], kind="dem")
    terrain = None
    if mode in ("ortho", "dom"):
        config = task.get("reference_dem")
        dem = _get_product(catalog, task_id, config["product_id"]) if config else None
        review = reference_status(task, dem)
        if not review.get("preparation_ready"):
            raise ValidationError("请先在任务中绑定和检查参考 DEM。" + "，".join(review["blockers"]))
        terrain = reference(dem)
        terrain["height_reference"] = config["height_reference"]
    images = _images(task, catalog, opts, prefix)
    pair = None
    if "control_network" in opts:
        if frozen_network is None:
            from .control_network import frozen_pair
            pair = frozen_pair(catalog.store.data_dir, task_id, opts["control_network"], opts["image_ids"])
        else:
            # 仅恢复旧运行时使用已核对摘要的生产快照，不依赖后续控制网目录。
            pair = frozen_network
        check_pair(pair, opts, images)
    steps = processing_steps(opts, images)
    tools = {t for step in steps for t in step["tools"]}
    for key in opts.get("isis",{}):
        if key.split(".")[0] not in tools:
            raise ValidationError(f"本次流程不执行 {key.split('.')[0]}，请移除无关的自定义定标参数")
    warnings = [i["name"] + " · " + w for i in images for w in i.get("warnings", [])]
    if any(i["level"] == "cdr" for i in images):
        warnings.append("NAC CDR 已定标，按原始标签的缩放系数恢复 I/F，不再进行辐射定标或回波校正")
    blockers = []
    if mode == "geometry":
        warnings.append("只按半径 1737400 m 的月球球体校正，不消除地形起伏造成的位移")
    if mode in STEREO:
        if pair:
            warnings.append(
                f"平差使用已冻结控制网的 {len(pair['matches'])} 对同名点，跳过平差自动匹配。"
                "后续立体匹配仍会计算稠密视差。未引入地面控制点，不能据此判定绝对精度"
            )
        elif opts["bundle"]:
            warnings.append(
                "使用窗口内同名点做双景相对平差。未接入地面控制点，重投影残差和交会误差不能代替绝对精度"
            )
        else:
            warnings.append("使用已有相机做双景匹配，未做平差。交会误差不能代替高程精度或外部控制点检核")
        if opts["matching"] == "asp_mgm":
            warnings.append(
                "MGM 按瓦片顺序处理，相关运算内存目标为每瓦片 2048 MiB。纹理、光照和阴影会影响匹配"
            )
        if opts.get("auto_margin"):
            warnings.append(
                f"按相机反算研究区，左右片各向外扩 {opts['auto_margin']} 像元。高差较大时可增大外扩量。磁盘按全幅估算"
            )
        elif not opts.get("windows") and not pair:
            warnings.append("立体匹配将读取两景全幅，最后按研究区生成 DEM。大景可先指定左右匹配窗口")
    if mode in MOSAIC:
        warnings.append("按有效像元镶嵌，不自动进行跨景辐射平衡或人工接缝编辑")
    data = next((a["path"] for a in report["auxiliary"] if a["name"] == "ISISDATA"), None)
    if data and mode not in ("calibrate", "mosaic"):
        from .scene_kernels import attach

        attach(report["selected_prefix"], data, images)
    lro = [i for i in images if i.get("sensor") == "nac" and not i["attached_camera"]
           and not i.get("scene_kernels")]
    archive_bytes = 0
    if opts.get("nac_spice") and lro:
        from .lro_kernels import plan_archive

        if not data:
            raise ValidationError("请先接入 ISISDATA 中的基础数据")
        archive_bytes = plan_archive(catalog.store.data_dir, lro, data)
        warnings.append(
            "按观测时段使用 NASA NAIF 的 LRO 姿态和轨道文件。启动后下载缺项到工作台缓存，复用前核对官方 MD5"
        )
    environment = _environment(report, steps, images, mode, warnings, blockers)
    minimum = estimate(images, opts, grids) + archive_bytes
    free = shutil.disk_usage(catalog.store.data_dir).free
    if free < minimum:
        blockers.append("工作台所在磁盘的可用空间不足，请缩小范围、减小立体窗口或分批运行")
    snapshot = {
        "schema": 1,
        "version": __version__,
        "task_id": task_id,
        "task_name": task["name"],
        "revision": task["revision"],
        "region": task.get("region"),
        "options": opts,
        "title": MODES[mode],
        "images": images,
        "reference": terrain,
        "grids": grids,
        "steps": steps,
        "environment": environment,
        "warnings": warnings,
        "budget": {
            "estimated_bytes": minimum,
            "lro_bytes": archive_bytes,
            "threads": 2,
            "reserve_bytes": RESERVE,
        },
    }
    if pair:
        snapshot["control_network"] = pair
    return {
        "snapshot": snapshot,
        "hash": fingerprint(snapshot),
        "free_bytes": free,
        "blockers": list(dict.fromkeys(blockers)),
        "runnable": not blockers,
    }
