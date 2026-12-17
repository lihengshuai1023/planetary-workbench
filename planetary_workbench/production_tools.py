"""固定的 ISIS / ASP 命令适配器。所有工具只接触当前步骤的副本。"""

from pathlib import Path

from .auditstate import atomic_json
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
    if ctx.step["kind"] == "cdr":
        request["cdr"] = {"offset": ctx.image["pixel_offset"], "scale": ctx.image["cdr"]["scale"]}
    if kind == "mosaic":
        from .production_checkpoints import mosaic_folder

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
    if ctx.parents:
        ctx.dependency(0, "source.cub")
    else:
        ctx.input(image, "source.cub")
    method = "attached"
    kernels = {}
    if not image["attached_camera"]:
        args = ["from=camera.cub", "shape=ellipsoid", "web=no", "attach=yes"]
        ctx.copy(ctx.work / "source.cub", "camera.cub")
        method = "spiceinit"
        extras = []
        if image.get("scene_kernels"):
            from .scene_kernels import prepare

            extras = prepare(ctx)
            kernels = image["scene_kernels"]
            method = "explicit_lro" if image["sensor"] == "nac" else "explicit_kplo"
        elif image.get("lro_archive"):
            from .lro_kernels import prepare_nac

            extras = prepare_nac(ctx)
            kernels = image["lro_archive"]
            method = "explicit_lro"
        try:
            ctx.command("spiceinit", *args, *extras)
        except ToolError as exc:
            kernels = image.get("fallback", {})
            if not kernels or "kernel" not in str(exc).lower():
                raise
            for record in kernels.values():
                check_source(record)
            # 失败的 spiceinit 可能已经改了标签，回到干净的工作副本。
            (ctx.work / "camera.cub").unlink()
            ctx.copy(ctx.work / "source.cub", "camera.cub")
            method = "explicit_kplo"
            ctx.command("spiceinit", *args, *[key + "=" + kernels[key]["path"] for key in ("ck", "spk")])
    else:
        (ctx.work / "source.cub").rename(ctx.work / "camera.cub")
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
    sampling = parse_grid(pvl.read_text(), samples, lines)
    if sampling["status"] != "measured":
        raise ValidationError("相机网格检查未通过，" + sampling["error"])
    if any(abs(p["local_radius_m"] - 1737400) > 25000 for p in sampling["points"]):
        raise ValidationError("相机点的局部半径不符合月球范围")
    result = _cube(ctx, "camera.cub", image, camera=True)
    return {**result, "camera_method": method, "kernel_overrides": kernels, "sampling": sampling}


def stereo(ctx):
    from .production_checkpoints import run_stereo

    matching = ctx.opts["matching"]
    args = ["-t", "isis", "--alignment-method", "affineepipolar", "--stereo-algorithm", matching]
    if matching == "asp_mgm":
        # ASP 要求 MGM 由 parallel_stereo 按块调用。合并为独立 TIFF 后再归档。
        tool = "parallel_stereo"
        args.extend(
            [
                "--processes",
                "1",
                "--threads-singleprocess",
                "2",
                "--threads-multiprocess",
                "2",
                "--job-size-w",
                "1024",
                "--job-size-h",
                "1024",
                "--corr-memory-limit-mb",
                "2048",
                "--keep-only",
                "essential",
            ]
        )
    else:
        tool = "stereo"
        args.extend(["--threads", "2"])
    if ctx.opts["bundle"]:
        for i in range(2):
            adjusted_camera(ctx, i)
        args.extend(["--bundle-adjust-prefix", "ba"])
        record = next(item["result"] for item in ctx.state["completed"] if item["id"] == "bundle")
        windows, locations = record["windows"], record["locations"]
    else:
        ctx.dependency(0, "left.cub")
        ctx.dependency(1, "right.cub")
        windows, locations = pair_windows(ctx, ("left.cub", "right.cub"))
        if windows:
            for side, window in zip(("left", "right"), windows):
                args.extend(["--" + side + "-image-crop-win", *map(str, window)])
    reused = run_stereo(ctx, tool, [*args, "left.cub", "right.cub", "pair/run"])
    stats = _validate(
        ctx, "stereo", ["pair/run-PC.tif"], "xyz_m", grid=ctx.plan["grids"].get("dem", ctx.grid)
    )
    ctx.deliver("pair/run-PC.tif", "stereo-PC.tif")
    return {
        "cloud": stats,
        "alignment": "affineepipolar",
        "algorithm": matching,
        "reused_stages": reused,
        "relative_adjustment": ctx.opts["bundle"],
        "windows": windows,
        "locations": locations,
    }


def dem(ctx):
    grid = ctx.plan["grids"].get("dem", ctx.grid)
    cloud = next(step for step in ctx.state["completed"] if step["id"] == "stereo")["result"]["cloud"]
    if not cloud["inside_points"]:
        raise ValidationError(
            "匹配点全部落在研究区外，无法生成该区域的 DEM。请核对双景重叠和阴影，或换用另一种匹配算法"
        )
    ctx.dependency(0, "stereo-PC.tif")
    padded = interpolation_grid(grid) if ctx.opts["mode"] == "stereo_dom" else grid
    ctx.command(
        "point2dem",
        "--threads",
        "2",
        "--errorimage",
        "--datum",
        "D_MOON",
        *target_grid(padded),
        "-o",
        "terrain",
        "stereo-PC.tif",
    )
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
    terrain = None
    surface = "D_MOON"
    if ctx.step["kind"] == "ortho":
        terrain = "terrain.tif"
        ctx.dependency(1, terrain, "interpolation" if ctx.opts["mode"] == "stereo_dom" else "product")
        surface = "stereo_dem" if ctx.opts["mode"] == "stereo_dom" else "reference_dem"
    ctx.command(
        "mapproject_single",
        "-t",
        "isis",
        "--threads",
        "1",
        *adjustments,
        *target_grid(ctx.grid),
        terrain or "D_MOON",
        cube,
        "projected.tif",
    )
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
    return {"raster": stats, "unit": unit, "blend": ctx.opts["blend"], "surface": surface}


STAGES = {
    "calibrate": calibrate,
    "cdr": import_cdr,
    "camera": camera,
    "bundle": solve,
    "stereo": stereo,
    "dem": dem,
    "reference": reference,
    "geometry": project,
    "ortho": project,
    "mosaic": mosaic,
}
