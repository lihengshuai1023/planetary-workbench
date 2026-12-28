"""固定的 ISIS / ASP 命令适配器。所有工具只接触当前步骤的副本。"""

import math
from pathlib import Path
import re

from .auditstate import atomic_json
from . import production_tiles, stereo_trial, production_cameras
from .camera_sampling import MAX_PVL, grid_points, parse_grid
from .domain import ValidationError
from .production import document
from .production_grid import interpolation_grid
from .production_inputs import check_source, describe_camera
from .relative_adjustment import adjusted_camera, pair_windows, solve


class ToolError(ValidationError):
    pass


def target_grid(grid):
    left, bottom, right, top = grid["extent"]
    return [
        "--t_srs",
        grid["proj"],
        "--tr",
        str(grid["resolution_m"]),
        "--gdal-tap",
        "--t_projwin",
        str(left),
        str(top),
        str(right),
        str(bottom),
    ]


def _validate(ctx, kind, sources, unit, surface="", grid=None, terrain=None, *, keep_preview=True):
    # 多次验证同一步骤（DEM 与交会误差）时，不能接受前一次的结果。
    (ctx.work / "validated.json").unlink(missing_ok=True)
    (ctx.work / "preview.png").unlink(missing_ok=True)
    request = {
        "kind": kind,
        "run_id": ctx.run.name,
        "sources": sources,
        "unit": unit,
        "surface": surface,
        "grid": grid,
        "terrain": terrain,
        "blend": ctx.opts.get("blend") if kind == "mosaic" else None,
    }
    if (kind in ("dem","error","reference","geometry","ortho","mosaic") and
            "raster_alignment" not in ctx.plan and "upstream" not in ctx.plan):
        request["legacy_alignment"] = True
    if kind=="stereo":
        request["diagnostics"] = True
    if kind=="cube" and (ctx.step["kind"]!="camera" or not ctx.parents):
        request["sensor"]=ctx.image["sensor"]
    if kind in ("ortho", "geometry", "sphere"):
        request["source_product"] = ctx.image["product_id"]
    if kind=="cube" and ctx.step["kind"]=="camera" and ctx.image.get("scaled_source"):
        request["cdr"] = ctx.image["scaled_source"]
    if ctx.step["kind"] == "cdr":
        request["cdr"] = {"offset": ctx.image["pixel_offset"], "scale": ctx.image["cdr"]["scale"]}
    if kind == "mosaic":
        from .production_checkpoints import mosaic_folder
        from .production_targets import support_goal
        request.update(support_goal(ctx.plan))

        ctx.mosaic_cache = mosaic_folder(ctx, request)
        request["checkpoint_key"] = ctx.mosaic_cache.name
    atomic_json(ctx.work / "request.json", request)
    ctx.command("python", "-I", "-B", str(Path(__file__).with_name("production_raster.py")))
    stats = document(ctx.work / "validated.json")
    if stats.get("valid_pixels", 0) < 1:
        raise ValidationError("未得到有效的像元检查结果")
    if stats.get("preview") and keep_preview:
        ctx.deliver("preview.png", "preview.png", "preview")
    return stats


def _cube(ctx, filename, image, *, camera):
    data = describe_camera(ctx.work / filename, declared=True)
    expected = 3072 if image["sensor"] == "shadowcam" and image["level"] == "edr" else image["samples"]
    if (
        data["product_id"] != image["product_id"]
        or data["instrument"] != image["instrument"]
        or data["level"] != "calibrated"
        or data["samples"] != expected
        or data["lines"] != image["lines"]
        or data["unit"] != image["unit"]
        or camera
        and not data["attached_camera"]
    ):
        raise ValidationError("输出 CUB 的身份、行列数、定标级别或相机表不符")
    stats = _validate(ctx, "cube", [filename], image["unit"])
    if stats.get("sensor_quality"):
        ctx.deliver("quality.json","sensor-quality.json","sensor_quality")
    if (stats["width"], stats["height"]) != (expected, image["lines"]):
        raise ValidationError("GDAL 与内嵌标签对影像尺寸的识别不一致")
    suffix = "-camera.cub" if camera else "-iof.cub" if image["level"] == "cdr" else "-calibrated.cub"
    ctx.deliver(filename, image["product_id"] + suffix)
    return {"raster": stats, "unit": image["unit"], "label_sha256": data["label_sha256"]}


def calibrate(ctx):
    def custom(name):
        return [key.split(".")[1]+"="+str(value) for key,value in ctx.opts.get("isis",{}).items()
                if key.startswith(name+".")]

    image = ctx.image
    if image["level"] != "edr":
        raise ValidationError("不能对已处理的输入执行重复定标")
    if image["sensor"] == "shadowcam":
        ctx.input(image, "raw.cub")
        ctx.command("shadowcam2isis", "from=raw.cub", "to=imported.cub")
        ctx.command("shadowcamcal", "from=imported.cub", "to=calibrated.cub", "radiancecorrection=true",
                    *custom("shadowcamcal"))
    else:
        ctx.input(image, "raw.IMG")
        ctx.command("lronac2isis", "from=raw.IMG", "to=imported.cub")
        ctx.command("lronaccal", "from=imported.cub", "to=radiance.cub", "radiometrictype=radiance",
                    *custom("lronaccal"))
        ctx.command("lronacecho", "from=radiance.cub", "to=calibrated.cub", *custom("lronacecho"))
    return _cube(ctx, "calibrated.cub", image, camera=False)


def import_cdr(ctx):
    from .nac_cdr import camera_label

    image = ctx.image
    ctx.input(image, "cdr.IMG")
    (ctx.work / "instrument.pvl").write_text(camera_label(image["cdr"]), encoding="ascii")
    ctx.command("pds2isis", "from=cdr.IMG", "to=imported.cub+Real")
    ctx.command("editlab", "from=imported.cub", "options=addtemp", "tempfile=instrument.pvl")
    return _cube(ctx, "imported.cub", image, camera=False)


def camera(ctx):
    image = ctx.image

    def copy_input():
        # 仅整型 CDR 转浮点时需要同时保留原始像元和转换结果以供核验。
        name = "source.cub" if image.get("scaled_source") else "camera.cub"
        if ctx.parents:
            ctx.dependency(0, name)
        else:
            ctx.input(image, name)

    copy_input()
    method = "attached"
    kernels = {}
    if image.get("scaled_source"):
        from .camera_native import pointing_hash
        from .nac_cdr import camera_label
        info={"groups":{"Radiometry":{"RadiometricType":"IOF","CalibrationSource":"LROC_CDR",
                                      "SourceProductId":image["product_id"]}}}
        (ctx.work/"radiometry.pvl").write_text(camera_label(info),encoding="ascii")
        ctx.command("cubeatt","from=source.cub","to=camera.cub+Real")
        ctx.command("editlab","from=camera.cub","options=addtemp","tempfile=radiometry.pvl")
        if pointing_hash(ctx.work/"source.cub")!=pointing_hash(ctx.work/"camera.cub"):
            raise ValidationError("整型转换后相机指向表发生变化，请检查 CDR 与 ISIS 配置")
        method="scaled_cdr"
    elif not image["attached_camera"]:
        web = ctx.opts.get("spice_web") is True
        # WEB=YES 与显式 ATTACH 互斥，保留 ISIS 默认的表附着并由 _cube 复验。
        args = ["from=camera.cub", "shape=ellipsoid"]
        args.extend(["web=yes"] if web else ["web=no", "attach=yes"])
        method = "spice_web" if web else "spiceinit"
        extras = []
        if not web and image.get("scene_kernels"):
            from .scene_kernels import prepare

            extras = prepare(ctx)
            kernels = image["scene_kernels"]
            method = "explicit_lro" if image["sensor"] == "nac" else "explicit_kplo"
        elif not web and image.get("lro_archive"):
            from .lro_kernels import prepare_nac

            extras = prepare_nac(ctx)
            kernels = image["lro_archive"]
            method = "explicit_lro"
        try:
            ctx.command("spiceinit", *args, *extras)
        except ToolError as exc:
            if web:
                raise ToolError("ISIS 在线初始化失败，未改用本地核。请检查服务可用性或按景补齐 SPICE 后重新检查方案。"
                                + str(exc)) from exc
            kernels = image.get("fallback", {})
            if not kernels or "kernel" not in str(exc).lower():
                raise
            from .lro_kernels import kernel_paths
            files = kernel_paths(ctx.work, {key: check_source(record) for key, record in kernels.items()},
                                 fallback=True)
            # 失败的 spiceinit 可能已改写标签。丢弃工作副本，重新按冻结摘要取原件。
            (ctx.work / "camera.cub").unlink(missing_ok=True)
            copy_input()
            method = "explicit_kplo"
            ctx.command("spiceinit", *args, *[key + "=" + str(files[key]) for key in ("ck", "spk")])
    data = describe_camera(ctx.work / "camera.cub", declared=True)
    samples, lines = data["samples"], data["lines"]
    points = grid_points(samples, lines)
    (ctx.work / "points.csv").write_text("".join(f"{x},{y}\n" for x, y in points), encoding="ascii")
    ctx.command(
        "campt",
        "from=camera.cub",
        "to=points.pvl",
        "format=pvl",
        "append=false",
        "allowoutside=false",
        "coordlist=points.csv",
        "coordtype=image",
        "allowerror=true",
    )
    pvl = ctx.work / "points.pvl"
    if not pvl.is_file() or pvl.stat().st_size > MAX_PVL:
        raise ValidationError("相机网格报告缺失或过大")
    text=pvl.read_text()
    sampling = parse_grid(text, samples, lines)
    if sampling["status"] != "measured":
        from .terrain_gaps import verify
        terrain=(ctx.plan.get("camera_solution") or {}).get("surface") or image.get("radius_cube",{})
        scoped=(ctx.opts["mode"] not in ("dem","stereo_dom") or ctx.opts.get("auto_margin") or ctx.opts.get("windows"))
        if (not scoped or not image.get("attached_camera") or terrain.get("kind")!="radius_cube"
                or not verify(ctx,terrain["path"],text,sampling)):
            raise ValidationError("相机网格检查未通过，" + sampling["error"]+"。请核对形状面范围、核文件和相机版本。局部地形请选择研究区匹配窗口")
    if any(abs(p["local_radius_m"] - 1737400) > 25000 for p in sampling["points"] if not p.get("error")):
        raise ValidationError("相机点的局部半径不符合月球范围")
    from .camera_trace import inspect
    sampling["trace"] = inspect(ctx.work / "camera.cub")
    # _cube publishes (moves) the CUB. Verify the live copy before delivery.
    binding={}
    if image.get("camera_sha256"):
        from .camera_native import pointing_hash
        ref=ctx.plan["camera_solution"]["updated"][ctx.step["index"]]
        if pointing_hash(ctx.work/"camera.cub")!=ref["updated_pointing"]:
            raise ValidationError("未实际载入所选版本的指向表")
        binding=dict(camera_solution=ctx.plan["camera_solution"]["binding"],pointing_sha256=ref["updated_pointing"])
        method=ref["correction"]
        if production_cameras.active(ctx):
            binding.update(production_cameras.attach(ctx,ref))
    result = _cube(ctx, "camera.cub", image, camera=True)
    return {**result, **binding, "camera_method": method, "kernel_overrides": kernels, "sampling": sampling}


def stereo(ctx):
    from .stereo_trial import execute
    return execute(ctx, ctx.opts["matching"], False)


def _gridding_limit(output):
    """Record only the single limit explicitly reported by point2dem, in metres."""
    if not isinstance(output, str) or output.count("Triangulation error cutoff is") != 1:
        return None
    match = re.search(r"\bTriangulation error cutoff is ([0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?) meters\b", output)
    if not match:
        return None
    value = float(match.group(1))
    return value if math.isfinite(value) and value > 0 else None


def dem(ctx):
    grid = ctx.plan["grids"].get("dem", ctx.grid)
    parent = getattr(ctx, "parents", ("stereo",))[0]
    cloud = next(step for step in ctx.state["completed"] if step["id"] == parent)["result"]["cloud"]
    if not cloud["inside_points"]:
        raise ValidationError(
            "匹配点全部落在研究区外，无法生成该区域的 DEM。请核对双景重叠和阴影，或换用另一种匹配算法"
        )
    ctx.dependency(0, "stereo-PC.tif")
    padded = interpolation_grid(grid) if ctx.opts["mode"] == "stereo_dom" else grid
    evidence = {}
    def create(tile, stem):
        output = ctx.command("point2dem", "--threads", "2", "--errorimage", "--datum", "D_MOON",
                             *target_grid(tile), "-o", stem, "stereo-PC.tif")
        # Limits may differ across tiles. Never apply one tile's value to a mosaic.
        if "tiling" not in padded and (limit := _gridding_limit(output)) is not None:
            evidence["triangulation_cutoff_m"] = limit

    production_tiles.run(ctx, padded, {"-DEM.tif": "terrain-DEM.tif",
                                       "-IntersectionErr.tif": "terrain-IntersectionErr.tif"}, create)
    stats = _validate(ctx, "dem", ["terrain-DEM.tif"], "m", "sphere_1737400", grid)
    if stats["valid_pixels"] == 1 and stats["area_pixels"] > 1:
        raise ValidationError("研究区内仅有一个有效高程像元，无法形成连续地形。请检查双景重叠和匹配质量")
    ctx.deliver("product.tif", "terrain-DEM.tif")
    if ctx.opts["mode"] == "stereo_dom":
        ctx.deliver("terrain-DEM.tif", "interpolation-DEM.tif", "interpolation")
    error = _validate(
        ctx, "error", ["terrain-IntersectionErr.tif"], "m", "sphere_1737400", grid, keep_preview=False
    )
    ctx.deliver("product.tif", "intersection-error.tif", "error")
    return {
        "raster": stats,
        "intersection_error_m": error,
        **evidence,
        "unit": "m",
        "height_reference": "sphere_1737400",
    }


def reference(ctx):
    ctx.input(ctx.plan["reference"], "source.tif")
    stats = _validate(ctx, "reference", ["source.tif"], "m", "sphere_1737400", interpolation_grid(ctx.grid))
    ctx.deliver("product.tif", "reference.tif")
    return {"raster": stats, "unit": "m", "height_reference": "sphere_1737400"}


def project(ctx):
    adjustments = []
    if ctx.opts.get("bundle"):
        cube = adjusted_camera(ctx, ctx.step["index"])
        adjustments = ["--bundle-adjust-prefix", "ba"]
    else:
        cube = "camera.cub"
        ctx.dependency(0, cube)
        adjustments=production_cameras.apply(ctx,[(0,ctx.step["index"],cube)])
    terrain = None
    surface = "D_MOON"
    if ctx.step["kind"] == "ortho":
        terrain = "terrain.tif"
        if ctx.opts["mode"]=="final_ortho":
            surface = "final_dem" if ctx.opts["surface"]=="product" else "stereo_dem"
        else:
            ctx.dependency(1, terrain, "interpolation" if ctx.opts["mode"] == "stereo_dom" else "product")
            surface = "stereo_dem" if ctx.opts["mode"] == "stereo_dom" else "reference_dem"
    def create(tile, stem):
        ctx.command("mapproject_single", "-t", "isis", "--threads", "1", *adjustments,
                    *target_grid(tile), terrain or "D_MOON", cube, stem+".tif")

    production_tiles.run(ctx, ctx.grid, {".tif": "projected.tif"}, create)
    unit = ctx.image["unit"]
    stats = _validate(ctx, ctx.step["kind"], ["projected.tif"], unit, surface, ctx.grid, terrain)
    ctx.deliver("product.tif", ctx.image["product_id"] + ("-ortho.tif" if terrain else "-sphere.tif"))
    return {"raster": stats, "unit": unit, "surface": surface}


def mosaic(ctx):
    sources = []
    for idx, image in enumerate(ctx.plan["images"]):
        name = f"ortho-{idx:02d}.tif"
        if ctx.parents:
            ctx.dependency(idx, name)
        else:
            ctx.input(image, name)
        sources.append(name)
    unit = ctx.plan["images"][0]["unit"]
    surface = {"stereo_dom": "stereo_dem", "dom": "reference_dem", "mosaic": "declared_ortho"}[
        ctx.opts["mode"]
    ]
    stats = _validate(ctx, "mosaic", sources, unit, surface, ctx.grid)
    ctx.deliver("product.tif", "DOM.tif")
    ctx.deliver("count.tif", "coverage-count.tif", "count")
    ctx.deliver("contributors.tif", "mosaic-contributors.tif", "contributors")
    return {"raster": stats, "unit": unit, "blend": ctx.opts["blend"], "surface": surface}


STAGES = {
    "calibrate": calibrate,
    "cdr": import_cdr,
    "camera": camera,
    "bundle": solve,
    "trial_site": stereo_trial.prepare,
    "trial": stereo_trial.run,
    "stereo": stereo,
    "dem": dem,
    "reference": reference,
    "geometry": project,
    "ortho": project,
    "mosaic": mosaic,
}
