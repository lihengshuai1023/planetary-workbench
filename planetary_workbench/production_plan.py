"""月球处理的可执行子图。独立于控制网和平差的长期规划。"""

import os
import shutil
from pathlib import Path

from . import PRODUCTION_VERSION
from .archive_files import attrs
from .auditstate import fingerprint
from .domain import ValidationError
from .network_adjustment import check_pair, network_reference
from .production_grid import TILE_SIZES, interpolation_grid, make_grid, pixel_size
from .production_inputs import check_source, describe_camera, reference, shadow_kernels
from .raster_metadata import assess_header, non_ortho, probe_raster, reference_status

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
# 覆盖计数 GeoTIFF 使用 UInt8。每个批次最多 12 景，单次最多 20 个满批。
MAX_BATCH_IMAGES = MAX_SCENES * 20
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


def grid_options(raw):
    """分块预览和实际方案共用相同的格距与参考地形邻域校验。"""
    mode = raw["mode"]
    result = {"resolution_m": pixel_size(raw.get("resolution_m"))}
    if "partition_scope" in raw:
        from .production_scope import validate
        result["partition_scope"]=validate(raw["partition_scope"])
    if "tile_size" in raw:
        if type(raw["tile_size"]) is not int or raw["tile_size"] not in TILE_SIZES:
            raise ValidationError("分块边长须选用 128–8192 之间的二次幂")
        result["tile_size"] = raw["tile_size"]
    if mode in ("ortho","dom"):
        step=result["resolution_m"]
        for key,title in (("trace_m","相机通视"),("sun_m","太阳方向")):
            if key not in raw:
                continue
            distance=raw[key]
            if type(distance) not in (int,float) or (distance!=0 and not step<=distance<=min(20000.,512*step)):
                raise ValidationError(f"{title}检查距离请填 {step:g}–{min(20000.,512*step):g} 米，或填 0 关闭")
            result[key]=distance
    if mode == "stereo_dom":
        result["dem_resolution_m"] = pixel_size(raw.get("dem_resolution_m"))
    return result


def options(raw):
    from . import production_derived
    if isinstance(raw, dict) and "spice_web" in raw:
        if type(raw["spice_web"]) is not bool:
            raise ValidationError("ISIS 在线相机初始化选项须为布尔值")
        # 不为旧方案增加默认字段，保持原有断点、方案摘要和离线行为。
        if not raw["spice_web"]:
            raw = raw.copy()
            raw.pop("spice_web")
    if isinstance(raw,dict) and raw.get("mode") in production_derived.MODES:
        return production_derived.options(raw)
    if not isinstance(raw, dict) or not isinstance(raw.get("mode"), str) or raw["mode"] not in MODES:
        raise ValidationError("请选择处理阶段")
    mode = raw["mode"]
    ids = raw.get("image_ids")
    if (
        not isinstance(ids, list)
        or not 1 <= len(ids) <= MAX_BATCH_IMAGES
        or any(not isinstance(i, str) or not 1 <= len(i) <= 128 for i in ids)
        or len(set(ids)) != len(ids)
    ):
        raise ValidationError(f"请选择 1–{MAX_BATCH_IMAGES} 个不同的本任务输入。更多影像请分次提交")
    if mode in STEREO and len(ids) != 2 and "pairs" not in raw:
        raise ValidationError("立体处理需要两次不同观测的影像，依次为左片、右片")
    result = {"mode": mode, "image_ids": ids}
    if "output_scope" in raw:
        if raw["output_scope"] != "images" or mode in ("calibrate", "camera"):
            raise ValidationError("仅成图步骤支持按影像范围输出")
        if "partition_scope" in raw:
            raise ValidationError("按影像范围出图时不能同时按研究区选块裁切")
        result["output_scope"] = "images"
    if "camera_return" in raw:
        # 仅用于已完成相机的界面交接，不提交或自动启动第二个任务。
        target = raw["camera_return"]
        if (mode != "camera" or "camera_pairs" in raw or "camera_solution" in raw
                or target not in ("dem", "stereo_dom", "dom", "ortho", "geometry")
                or target in STEREO and len(ids) != 2):
            raise ValidationError("相机准备完成后的成图目标与输入不一致")
        result["camera_return"] = target
    if "camera_pairs" in raw:
        from .production_pairs import camera_pairs
        if mode != "camera" or "camera_solution" in raw:
            raise ValidationError("仅原组合的相机初始化可以保留待构网像对")
        result["camera_pairs"] = camera_pairs(raw["camera_pairs"], ids)
    if "pairs" not in raw and (len(ids) > MAX_SCENES or "batch_size" in raw):
        size = raw.get("batch_size", MAX_SCENES)
        if mode in STEREO or type(size) is not int or not 1 <= size <= MAX_SCENES:
            raise ValidationError("仅非立体处理支持按 1–12 景分组")
        result["batch_size"] = size
    if mode != "mosaic" and "isis" in raw:
        result["isis"] = calibration_settings(raw["isis"])
    if mode not in ("calibrate", "camera"):
        result.update(grid_options(raw))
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
    if raw.get("spice_web"):
        if mode in ("calibrate", "mosaic") or "camera_solution" in raw or "control_network" in raw:
            raise ValidationError("当前流程不执行新的相机初始化，请关闭 ISIS 在线初始化")
        if result.get("nac_spice"):
            raise ValidationError("ISIS 在线初始化和 NASA LRO 核文件下载只能选择一种")
        result["spice_web"] = True
    if mode in MOSAIC:
        blend = raw.get("blend", "mean")
        if blend not in ("mean", "first"):
            raise ValidationError("重叠区仅支持均值或按输入顺序取首个有效值")
        result["blend"] = blend
    if mode in STEREO:
        from .stereo_trial import validate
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
        validate(raw, result)
        if "control_network" in raw:
            if not result["bundle"] or windows is not None or margin is not None:
                raise ValidationError("使用控制网时请启用双景相对平差并选择两景全幅")
            result["control_network"] = network_reference(raw["control_network"])
    if "camera_solution" in raw:
        binding=raw["camera_solution"]
        if (mode in ("calibrate","mosaic") or result.get("bundle") or "control_network" in result or
                result.get("nac_spice") or "isis" in result):
            raise ValidationError("已绑定改正相机，不能再定标、初始化姿轨或做双景平差")
        if (not isinstance(binding,dict) or set(binding)!={"run_id","version","id","solution_sha256"} or
                any(not isinstance(v,str) or len(v)!=(64 if k=="solution_sha256" else 32) or
                    set(v)-set("0123456789abcdef") for k,v in binding.items())):
            raise ValidationError("相机版本引用不完整，请从控制网重新选择")
        result["camera_solution"]=binding
    if "pairs" in raw:
        from .production_pairs import settings
        settings(raw,result)
        if "camera_review" in raw:
            from .pair_survey import KEY
            if not isinstance(raw["camera_review"],str) or not KEY.fullmatch(raw["camera_review"]):
                raise ValidationError("请重新选择已保存的相机复核版本")
            result["camera_review"]=raw["camera_review"]
    if "target_version" in raw:
        result["target_version"] = raw["target_version"]
    if "camera_change" in raw:
        from .camera_change import settings
        result["camera_change"]=settings(raw["camera_change"],result)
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
            tools = ["cubeatt","editlab"] if image.get("scaled_source") else [] if image["attached_camera"] else ["spiceinit"]
            cameras.append(add("camera", "相机初始化与网格检查", tools + ["campt", "python"], parents, idx))
    if mode in STEREO:
        tool = "parallel_stereo" if matching in ("asp_mgm","local_mgm","map_mgm") else "stereo"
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
    if "pairs" in opts:
        from .production_pairs import steps as grouped
        return grouped(opts,images)
    steps = build_steps(
        opts["mode"],
        images,
        opts.get("matching"),
        opts.get("bundle", False),
        bool(opts.get("auto_margin") or opts.get("windows")),
    )
    if opts["mode"] in STEREO:
        from .stereo_trial import adapt
        return adapt(steps,opts)
    if opts.get("sun_m"):
        for step in steps:
            if step["kind"]=="ortho":
                step["tools"].append("campt")
    size = opts.get("batch_size", MAX_SCENES)
    if len(images) <= size:
        return steps
    # 保留原来的全局影像序号、依赖及图幅优先级。一次对齐地形、逐批处理、统一镶嵌。
    batches = (len(images) + size - 1) // size
    ordered = [step for step in steps if step["kind"] == "reference"]
    for batch in range(batches):
        for step in steps:
            if step["index"] is not None and step["index"] // size == batch:
                step["batch"] = batch + 1
                step["label"] = f"第 {batch+1}/{batches} 批 · " + step["label"]
                ordered.append(step)
    return ordered + [step for step in steps if step["kind"] == "mosaic"]


def _get_product(catalog, task_id, key):
    try:
        return catalog.detail(task_id, key)
    except KeyError as exc:
        raise ValidationError("找不到当前任务的输入，请刷新本地目录") from exc


def mosaic_overlap(header, grid):
    """Only rule out separated envelopes. Crossing a wrap or unknown CRS is inconclusive."""
    import math
    try:
        from pyproj import Transformer
        x, dx, rx, y, ry, dy = header["geotransform"]
        if rx or ry or dx <= 0 or dy >= 0:
            return None
        transform = Transformer.from_crs(header["wkt"], grid["wkt"], always_xy=True)
        bounds = transform.transform_bounds(x, y + dy * header["height"], x + dx * header["width"], y,
                                            densify_pts=256, errcheck=True)
        a,b,c,d = bounds
        if not all(map(math.isfinite,bounds)) or a >= c or b >= d:
            return None
        left,bottom,right,top = grid["extent"]
        pad = max(grid["resolution_m"], (c-a)/256, (d-b)/256)
        return not (right < a-pad or left > c+pad or top < b-pad or bottom > d+pad)
    except (ImportError, KeyError, RuntimeError, ValueError, TypeError, OverflowError):
        return None


def _images(task, catalog, opts, prefix, camera_solution=None, *, grid=None, mosaic_pixels=None, headers=None):
    images = []
    dem_id = (task.get("reference_dem") or {}).get("product_id")
    for key in opts["image_ids"]:
        if key == dem_id:
            raise ValidationError("参考地形不能同时作为待处理影像")
        product = _get_product(catalog, task["id"], key)
        record = reference(product)
        if camera_solution:
            corrected=camera_solution["updated"][len(images)]
            if key!=corrected["image_id"] or corrected["correction"] not in ("embedded_jigsaw","asp_translation"):
                raise ValidationError("改正相机与所选底片不符")
            record.update(original=record.copy(),path=corrected["path"],attrs=corrected["attrs"],
                          size=corrected["size"],camera_sha256=corrected["sha256"])
        path = Path(record["path"])
        try:
            if opts["mode"] == "mosaic":
                header = probe_raster(path, prefix)
                if headers is not None:
                    headers[key] = header
                if non_ortho(header):
                    raise ValidationError("不能将球体投影、地形、误差或计数图当作正射影像")
                review = assess_header(header, terrain=False)
                if not review["candidate"]:
                    raise ValidationError("请提供单波段米制投影或经纬度的月球正射 GeoTIFF")
                if mosaic_pixels is not None:
                    mosaic_pixels.append(header["width"]*header["height"])
                if grid:
                    record["extent_overlap"] = mosaic_overlap(header, grid)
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
                if camera_solution and (not record["attached_camera"] or record["level"]!="calibrated"
                        or record["product_id"]!=corrected["product_id"]):
                    raise ValidationError("相机解须为带姿轨的同版原幅定标影像")
                if opts["mode"] == "calibrate" and record["level"] not in ("edr", "cdr"):
                    raise ValidationError("该产品不是原始 EDR，无需重复定标")
        except ValidationError as exc:
            label=corrected["product_id"] if camera_solution else path.name
            raise ValidationError(f"{label} · {exc}") from exc
        check_source(record)
        images.append(record)
    if len({tuple(i["attrs"][:2]) for i in images}) != len(images):
        raise ValidationError("所选影像中有指向同一文件的重复引用")
    if opts["mode"] in STEREO and "pairs" not in opts:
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
            if not image.get("lro_archive") and not image.get("scene_kernels") and not image.get("spice_web"):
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


def _environment(report, steps, images, mode, warnings, blockers, *, active=None):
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
    if mode not in ("mosaic", "height_check", "dom_fusion"):
        if not data or not data.is_dir():
            blockers.append("请在「基础配置」中接入 ISISDATA")
        else:
            nac_missing = None
            for image in images if active is None else active:
                mission = "kplo" if image["sensor"] == "shadowcam" else "lro"
                if image["level"] == "edr" and not (data / mission / "calibration").is_dir():
                    blockers.append(f"未发现 {mission} 定标数据")
                if mode == "calibrate" or image["attached_camera"] or image.get("scene_kernels") or image.get("spice_web"):
                    continue
                if mission == "kplo":
                    image["fallback"] = shadow_kernels(data, image)
                if image.get("lro_archive"):
                    continue
                if not image.get("fallback"):
                    if mission == "lro":
                        from .scene_kernels import missing_nac_dirs

                        if nac_missing is None:
                            nac_missing = missing_nac_dirs(data)
                        missing = nac_missing
                    else:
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
    if "pairs" in opts:
        from .production_pairs import estimate as grouped
        return grouped(images,opts,grids)
    pixels = sum(i.get("samples", 0) * i.get("lines", 0) for i in images)
    # 原片隔离、定标/相机成果、重投影和临时瓦片。立体中间文件随纹理和搜索范围变化。
    total = sum(i["size"] for i in images) + pixels * 16
    total += sum(g["width"] * g["height"] for g in grids.values()) * (len(images) + 4) * 8
    if opts["mode"] in MOSAIC and "trial" not in opts:
        grid = grids["output"]
        # 逐景贡献位图和可续算的块副本，按未压缩大小另留余量。
        total += grid["width"] * grid["height"] * ((len(images)+14)//15) * 5
    if opts["mode"] in ("dom","ortho") and (opts.get("sun_m") or opts.get("trace_m")):
        grid=grids["output"]
        terrain=interpolation_grid(grid)
        total+=terrain["width"]*terrain["height"]*28
        layers=1+int(bool(opts.get("trace_m")))+2*int(bool(opts.get("sun_m")))
        total+=(grid["width"]*grid["height"]*layers*5+1024*1024)*len(images)
    if opts["mode"] in STEREO:
        pair_pixels = sum(w[2] * w[3] for w in opts["windows"]) if opts["windows"] else pixels
        if "trial" in opts:
            from .stereo_trial import LIMIT
            # 各方法串行且只保留紧凑诊断；按允许的小窗上限预留，避免把多次试验算成多套全幅。
            pair_pixels = min(pair_pixels, 2*LIMIT**2)
            if "zones" in opts["trial"] and "trial_pairs" not in opts:
                # Retain each site's diagnostic bands and optional adjusted
                # camera crops. The grouped estimator accounts for its own.
                count=len(opts["trial"]["zones"])
                total+=count*(len(opts["trial"]["methods"])*LIMIT**2*8+
                              (pair_pixels*4 if opts["bundle"] else 0))
        if "map_spacing_m" in opts:
            from .stereo_trial import resample
            grid = grids.get("dem",grids["output"])
            mapped = resample(grid,opts["map_spacing_m"],128)
            area = mapped["width"]*mapped["height"]
            if "trial" in opts:
                area = min(area,LIMIT**2)
            elif area>100_000_000 or max(mapped["width"],mapped["height"])>32768:
                raise ValidationError("参考地形预投影超出匹配规模，请缩小研究区或增大预投影米/像元值")
            pair_pixels = max(pair_pixels,area*2)
        total += pair_pixels * (144 if opts.get("custom_match") else 96)
    return total + RESERVE


def make_plan(catalog, report, task_id, raw, *, frozen_network=None, legacy_alignment=False):
    from . import production_derived
    if isinstance(raw,dict) and raw.get("mode") in production_derived.MODES:
        return production_derived.plan(catalog,report,task_id,raw)
    opts = options(raw)
    mode = opts["mode"]
    task = catalog.store.get_task(task_id)
    prefix = report.get("selected_prefix")
    if not prefix:
        raise ValidationError("请先在「基础配置」中定位含 GDAL 的 ISIS / ASP 科研环境")
    grids = {}
    image_scope = opts.get("output_scope") == "images"
    region = task.get("region")
    from .stereo_trial import check_trial_grid, needs_reference
    reference_needed = mode in ("ortho", "dom") or needs_reference(opts)
    config = task.get("reference_dem") if reference_needed else None
    dem = _get_product(catalog, task_id, config["product_id"]) if config else None
    solution = None
    mosaic_pixels = []
    if image_scope:
        from .production_extent import derive
        from .production_footprints import sample_missing
        if opts.get("camera_solution"):
            from .joint_adjustment import frozen
            solution = frozen(catalog.store.data_dir, task_id, opts["camera_solution"], opts["image_ids"])
        headers = {}
        images = _images(task, catalog, opts, prefix, solution, headers=headers, mosaic_pixels=mosaic_pixels)
        reference_header = dem["metadata"].get("raster_metadata") if dem else None
        region, evidence = derive(catalog, task_id, opts, images, headers=headers, reference_header=reference_header,
                                  fallback=lambda missing: sample_missing(report, images, missing))
    if "resolution_m" in opts:
        grids["output"] = make_grid(region, opts["resolution_m"], kind="dem" if mode == "dem" else "image",
                                    tile_size=opts.get("tile_size"),partition_scope=opts.get("partition_scope"))
    if "dem_resolution_m" in opts:
        grids["dem"] = make_grid(region, opts["dem_resolution_m"], kind="dem", tile_size=opts.get("tile_size"),
                                 partition_scope=opts.get("partition_scope"))
    if "tile_size" in opts and mode in ("ortho","dom","stereo_dom"):
        # 地形外扩可能把最后一行、列分到新块。检查方案时就排除超限布局。
        interpolation_grid(grids.get("dem", grids["output"]))
    terrain = None
    # 范围提示不影响生产参数，不把它写进已冻结的算法输入和断点摘要。
    extent_warnings = []
    if "trial" in opts:
        warning = check_trial_grid(grids.get("dem",grids["output"]),opts["trial"])
        if warning:
            extent_warnings.append(warning)
    if reference_needed:
        review = reference_status(dict(task, region=region), dem)
        if not review.get("preparation_ready"):
            if review.get("metadata_ready"):
                if not image_scope and review["coverage"]["status"] == "boundary_samples_outside":
                    raise ValidationError("研究区超出已绑定的参考 DEM。请换用覆盖整个研究区的地形，或改为按影像范围出图。")
                scope = "影像出图范围" if image_scope else "研究区"
                raise ValidationError(f"已绑定的参考 DEM 无法确认覆盖{scope}。请核对地形边界及坐标系。"
                                      + "，".join(review["blockers"]).replace("研究区", scope))
            raise ValidationError("请先在任务中绑定和检查参考 DEM。" + "，".join(review["blockers"]))
        terrain = reference(dem)
        terrain["height_reference"] = config["height_reference"]
    if not image_scope:
        if opts.get("camera_solution"):
            from .joint_adjustment import frozen
            solution=frozen(catalog.store.data_dir,task_id,opts["camera_solution"],opts["image_ids"])
        images = _images(task, catalog, opts, prefix, solution, grid=grids.get("output"),mosaic_pixels=mosaic_pixels)
    if "camera_pairs" in opts:
        from .production_pairs import identify
        recipe = opts["camera_pairs"]
        if recipe["inputs"] != [[i["id"], i["size"], str(i["attrs"][3])] for i in images]:
            raise ValidationError("组对后输入版本已变化，请重新筛选影像")
        identify(dict(pair_mode="local", pairs=recipe["pairs"]), images)
    if mode in ("ortho", "dom") and not opts.get("partition_scope"):
        from .dem_coverage import interpolation_warning
        edge = interpolation_warning(review["coverage"], dem["metadata"]["raster_metadata"])
        if edge:
            extent_warnings.append(edge)
    if mode == "mosaic" and not image_scope:
        overlap = [(i["name"],i.pop("extent_overlap",None)) for i in images]
        outside = [name for name,status in overlap if status is False]
        if len(outside) == len(images):
            raise ValidationError(f"{outside[0]} 等共 {len(outside)} 景均与研究区输出范围不相交。请在「本地输入」核对栅格位置，调整研究区并保存，或改选覆盖此处的影像")
        if outside:
            extent_warnings.append(f"{len(outside)} 景与输出范围不相交 · " + "、".join(outside[:4]))
        unknown = sum(status is None for _,status in overlap)
        if unknown:
            extent_warnings.append(f"{unknown} 景空间范围待核验，请检查影像定位")
        extent_warnings.append("范围初查仅比较投影外框，研究区内仍可能存在空洞或全部为无效像元")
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
    from .production_pairs import active_images
    active=active_images(opts,images)
    tools = {t for step in steps for t in step["tools"]}
    for key in opts.get("isis",{}):
        if key.split(".")[0] not in tools:
            raise ValidationError(f"本次流程不执行 {key.split('.')[0]}，请移除无关的自定义定标参数")
    warnings = [i["name"] + " · " + w for i in images for w in i.get("warnings", [])]
    process_notes = []

    def process_note(text):
        # 仅改变预览层级。原文与顺序保留在冻结快照中，旧方案可照常复核。
        process_notes.append(len(warnings))
        warnings.append(text)

    if "camera_pairs" in opts:
        process_note(f"本次只准备相机，保留 {len(opts['camera_pairs']['pairs'])} 对。完成后可在「运行与成果」按原组合转入控制网。")
    if image_scope:
        basis = "各像对重叠区的并集" if mode in STEREO else "输入影像范围的并集"
        process_note(f"本次按{basis}估算出图范围，不按任务研究区裁切。覆盖与缺口均按本次范围计算。"
                        "实际有值范围取决于有效信号、匹配和地形支撑，缺测处保留 NoData。")
        if "selection_version" in opts or "camera_review" in opts:
            warnings.append("选片和相机复核预估仅对应原研究区，不能与本次影像范围的覆盖率直接比较。")
        if solution:
            warnings.append("范围估算可能使用平差前的影像足迹，生产使用所选改正相机。请核对边缘覆盖。")
        if evidence.get("reference_clipped"):
            warnings.append("参考 DEM 只覆盖部分影像范围，本次保留有参考地形支撑的相交区域。")
    if opts.get("partition_scope"):
        ids=opts["partition_scope"]["tile_ids"]
        warnings.append(f"仅按选定的 {len(ids)} 个核心块与研究区的交集成图。覆盖和缺口只代表所选范围。")
    if solution:
        translated=any(r["correction"]=="asp_translation" for r in solution["updated"])
        label="原相机与配套 ASP 平移文件" if translated else "内嵌相机改正"
        warnings.append(f"使用联合平差版本 {solution['binding']['id'][:8]} 的{label}。跳过重复姿轨初始化和双景平差")
        if translated and opts.get("auto_margin"):
            from .camera_native import describe_runtime
            solution["locator"]=describe_runtime(report,tools=())
    if any(i["level"] == "cdr" for i in active):
        warnings.append("NAC CDR 已定标，按原始标签的缩放系数恢复 I/F，不再进行辐射定标或回波校正")
    blockers = []
    audit=mode in ("ortho","dom") and (opts.get("trace_m") or opts.get("sun_m"))
    if audit:
        from . import final_ortho
        final_ortho.reference_grid(grids["output"],opts,warnings)
    if "trial_pairs" in opts:
        warnings.append(f"仅试匹配第 {'、'.join(str(i+1) for i in opts['trial_pairs'])} 对。备用对按试验选择运行，正式生产仍按主对结果决定是否启用。")
    elif "pairs" in opts:
        warnings.append(f"共 {len(opts['pairs'])} 对、去重后 {len(images)} 景。每景准备一次，按像对单独保存断点与 DEM。共用影像的高度误差可能相关")
        if "backup_limits" in opts:
            warnings.append("备用对还会检查主对的缺口和点云质量。任一所选指标未达标或缺少证据，均会启用对应备用对。")
    if opts.get("pair_mode")=="local":
        adjustment="每对、每个试窗独立平差，正式生产按正式范围重算。" if "trial" in opts else "各对独立平差。"
        warnings.append("本地组片按景复用或准备相机。" + (adjustment if opts["bundle"] else "") +
                        "未绑定联合平差相机，逐对 DEM 不能直接进入地形融合。需要融合时请先在控制网统一平差后重建。")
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
        elif not solution:
            warnings.append("使用已有相机做双景匹配，未做平差。交会误差不能代替高程精度或外部控制点检核")
        from .stereo_trial import methods_for
        if "trial" in opts:
            process_note("本次仅试匹配，逐个比较所选方法并输出落点与交会诊断。不会生成正式 DEM 或 DOM")
            if "zones" in opts["trial"]:
                from .stereo_trial import ZONES
                trial=opts["trial"]
                sites="、".join(ZONES[k] for k in trial["zones"])
                attempts=len(opts.get("trial_pairs",[0]))*len(trial["zones"])*len(trial["methods"])
                warnings.append(f"每对试验{sites}，共 {attempts} 次方法试验。相同范围只计一次，"
                                "须有至少两个不同窗口可作同窗比较才综合推荐。")
        if "map_spacing_m" in opts:
            warnings.append("预投影复用任务参考 DEM 与当前相机，保留 ASP 头及反算来源。请核实地形在研究区外也有有效余量")
        if any(m.endswith("mgm") for m in methods_for(opts)):
            process_note(
                "MGM 按瓦片顺序处理，相关运算内存目标为每瓦片 2048 MiB。纹理、光照和阴影会影响匹配"
            )
        if opts.get("auto_margin"):
            process_note(
                ("按相机反算本次出图范围，" if image_scope else "按相机反算研究区，")
                + f"左右片各向外扩 {opts['auto_margin']} 像元。高差较大时可增大外扩量。"
                + ("预留原片工作副本和每边最多 4096 像元的小窗" if "trial" in opts else "磁盘按全幅估算")
            )
        elif not opts.get("windows") and not pair:
            warnings.append("立体匹配按每对左右全幅读取，按影像重叠范围生成 DEM。请核对磁盘占用。" if image_scope else
                            "立体匹配将读取两景全幅，最后按研究区生成 DEM。大景可先指定左右匹配窗口")
    if mode in MOSAIC and "trial" not in opts:
        process_note("按有效像元镶嵌，不自动进行跨景辐射平衡或人工接缝编辑")
    if opts.get("spice_web"):
        pending = [i for i in active if not i["attached_camera"]]
        if pending:
            for image in pending:
                image["spice_web"] = True
            warnings.append(
                f"运行时将向 ISIS 默认 SPICE 服务发送 {len(pending)} 景未初始化影像的标签。"
                "服务和时段覆盖可能不可用，失败不会自动改用本地核。续跑未完成的初始化步骤仍会联网"
            )
        else:
            warnings.append("全部影像已有相机表，跳过 ISIS 在线初始化，不会发送标签")
    data = next((a["path"] for a in report["auxiliary"] if a["name"] == "ISISDATA"), None)
    if data and mode not in ("calibrate", "mosaic"):
        from .scene_kernels import attach

        if not solution:
            from .camera_native import surface
            from .labels import parse_label
            from .production_inputs import _value
            for image in active:
                if not image["attached_camera"]:
                    continue
                with check_source(image).open("rb") as f:
                    label=_value(parse_label(f)[0],"SHAPEMODEL",("ISISCUBE","KERNELS"))
                if not label or label.lower() in ("null","ellipsoid"):
                    continue
                try:
                    radius=surface(label,data)
                except ValidationError:
                    # Other ISIS models retain the original all-points requirement.
                    continue
                image["radius_cube"]=dict(radius,id="terrain-"+fingerprint(radius))
        if not opts.get("spice_web"):
            attach(report["selected_prefix"], data, active)
    lro = [i for i in active if i.get("sensor") == "nac" and not i["attached_camera"]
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
    elif lro and data and mode not in ("calibrate", "mosaic") and not opts.get("spice_web"):
        from .scene_kernels import attach_cached_nac

        try:
            note = attach_cached_nac(catalog.store.data_dir, report["selected_prefix"], data, lro)
            if note:
                warnings.append(note)
        except (OSError, ValidationError) as exc:
            # 自动尝试不能代用户联网。沿用原来的逐景阻断并给出本地复查原因。
            warnings.append("未能核实本地 NAC 核缓存 · " + str(exc)[:200])
    environment = _environment(report, steps, images, mode, warnings, blockers, active=active)
    minimum = estimate(images, opts, grids) + archive_bytes
    if terrain and mode in STEREO:
        minimum += terrain["size"]
    free = shutil.disk_usage(catalog.store.data_dir).free
    if free < minimum:
        blockers.append("工作台所在磁盘的可用空间不足，请缩小范围、减小立体窗口或分批运行")
    snapshot = {
        "schema": 1,
        "version": PRODUCTION_VERSION,
        "task_id": task_id,
        "task_name": task["name"],
        "revision": task["revision"],
        "region": region,
        **(dict(output_scope="images", task_region=task.get("region"), extent_evidence=evidence) if image_scope else {}),
        "options": opts,
        "title": f"多像对试匹配 · {len(opts['trial_pairs'])} 对" if "trial_pairs" in opts else f"多像对重建 · {len(opts['pairs'])} 对" if "pairs" in opts else "立体试匹配" if "trial" in opts else MODES[mode],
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
    if grids and not legacy_alignment:
        # 仅更改栅格方案的摘要。旧断点继续沿用当时的对齐策略。
        snapshot["raster_alignment"] = "pixel_spacing_v1"
    if opts.get("pair_mode")=="local":
        snapshot["title"]="本地"+snapshot["title"]
    if audit:
        from . import height_native
        snapshot["geometry"]=height_native.describe(report)
        snapshot["algorithm"]=final_ortho.signatures()
    if solution:
        snapshot["camera_solution"]=solution
    if "selection_version" in opts:
        from .production_pairs import verify_selection
        verify_selection(catalog.store.data_dir,task_id,images,opts,task.get("region"))
    if "camera_change" in opts:
        from .camera_change import certify
        change=certify(catalog.store.data_dir,task,opts)
        snapshot["camera_change"]=change
        old=change["previous"]["id"][:8]
        warnings.append(f"由运行 {change['source'][:8]} 更换相机 {old}。该运行的步骤与算法断点全部另算。原成果保留，需按新版重建下游产品并重新检验。")
    if "camera_review" in opts:
        from .pair_survey import certified
        review=certified(catalog,task,opts,solution)
        snapshot["camera_review"]=review
        if not review["satisfied"] and not image_scope:
            warnings.append("平差后抽样预计满足所选条件的区域仅为 %.2f%%，尚未达到覆盖次数、范围或缺口目标。可先补选像对" % review["coverage"])
    if "custom_match" in opts:
        from .stereo_custom import freeze as freeze_matcher
        matcher=freeze_matcher(catalog.store,opts["custom_match"])
        snapshot["matcher"]=matcher
        warnings.append("将运行已登记的自定义程序「"+matcher["title"]+"」，双向交换左右片，最大往返差 "+
                        str(matcher["lr_px"])+" 像元。请核对程序路径与参数，仅运行可信本机程序")
    if "target_version" in opts:
        from .production_targets import freeze, predict
        snapshot["targets"] = freeze(catalog.store, task_id, opts["target_version"])
        predict(snapshot)
    if pair:
        snapshot["control_network"] = pair
    plan = {
        "snapshot": snapshot,
        "hash": fingerprint(snapshot),
        "free_bytes": free,
        "extent_warnings": extent_warnings,
        "blockers": list(dict.fromkeys(blockers)),
        "runnable": not blockers,
    }
    if process_notes:
        plan["process_note_indices"] = process_notes
    if mosaic_pixels and snapshot.get("targets"):
        from .production_targets import input_timing
        plan["input_timing"]=input_timing(mosaic_pixels,snapshot["targets"]["settings"]["seconds_per_mpx"])
    return plan
