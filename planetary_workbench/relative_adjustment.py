"""对同一对 ISIS 相机做局部相对平差，并保存与修正文件对应的原始相机裁片。"""

import csv
import math
import re

from .camera_diagnostic import parse_point
from .domain import ValidationError
from .network_adjustment import MATCH_FILE, MIN_MATCHES, write_matches
from .production_inputs import describe_camera
from .stereo_windows import locate

SIDES = ("left", "right")


def pair_windows(ctx, cubes):
    if ctx.opts.get("trial"):
        from .stereo_trial import current_site
        location = current_site(ctx)
        return location["windows"], location["locations"]
    windows = ctx.opts["windows"]
    locations = []
    if ctx.opts.get("auto_margin"):
        crop = getattr(ctx,"location_grid",None)
        locations = [locate(ctx, cube, i, ctx.opts["auto_margin"],grid=crop) for i, cube in enumerate(cubes)]
        windows = [p["window"] for p in locations]
    return windows, locations


def read_report(path):
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size < 32768:
        raise ValidationError("相对平差没有生成完整的 " + path.name + "。请检查影像重叠、纹理和匹配点数量")
    return path.read_text(encoding="ascii").strip()


def parse_residuals(text):
    """仅接收本次固定的左右片及 ASP 的每景像元残差表。"""
    results = {}
    try:
        rows = csv.reader(
            row for row in text.splitlines() if row.strip() and not row.lstrip().startswith("#")
        )
        for row in rows:
            if len(row) != 4 or row[0] not in ("left.cub", "right.cub") or row[0] in results:
                raise ValueError
            mean, median = map(float, row[1:3])
            count = int(row[3])
            if not all(math.isfinite(v) and v >= 0 for v in (mean, median)) or count < MIN_MATCHES:
                raise ValueError
            results[row[0]] = {"mean_px": mean, "median_px": median, "count": count}
        if len(results) != 2 or len({r["count"] for r in results.values()}) != 1:
            raise ValueError
    except (csv.Error, ValueError) as exc:
        raise ValidationError("平差残差报告缺失左右片、同名点不足或统计值异常") from exc
    return results


def parse_correction(text):
    try:
        translation, rotation = ([float(v) for v in line.split()] for line in text.splitlines())
        if (
            len(translation) != 3
            or len(rotation) != 4
            or not all(math.isfinite(v) for v in translation + rotation)
            or abs(math.hypot(*rotation) - 1) > 1e-6
        ):
            raise ValueError
    except ValueError as exc:
        raise ValidationError("相机修正文件中的平移或单位四元数无效") from exc
    return {"translation_m": translation, "rotation_quaternion": rotation}


def center(ctx, cube, key, width, height, sample, line):
    report = ctx.work / (key + ".pvl")
    ctx.command(
        "campt",
        "from=" + cube,
        "to=" + report.name,
        f"sample={sample}",
        f"line={line}",
        "type=image",
        "format=pvl",
        "allowerror=true",
        "append=false",
    )
    return parse_point(read_report(report), width, height, (sample, line))


def camera_chip(ctx, idx, window):
    side = SIDES[idx]
    source = side + "-full.cub"
    chip = side + ".cub"
    image = ctx.plan["images"][idx]
    x, y, w, h = window
    data = describe_camera(ctx.work / source, declared=True)
    ctx.command(
        "crop",
        "from=" + source,
        "to=" + chip,
        f"sample={x + 1}",
        f"line={y + 1}",
        f"nsamples={w}",
        f"nlines={h}",
    )
    output = describe_camera(ctx.work / chip, declared=True)
    if (
        output["product_id"] != image["product_id"]
        or not output["attached_camera"]
        or (output["samples"], output["lines"]) != (w, h)
    ):
        raise ValidationError("相对平差裁片的相机、尺寸或来源不一致")
    # 反算窗口是零基，ISIS 影像坐标从 1 起算。比对同一原像元的地面位置。
    before = center(ctx, source, side + "-original", data["samples"], data["lines"], x + w // 2, y + h // 2)
    after = center(ctx, chip, side + "-chip", w, h, w // 2, h // 2)
    if (
        abs(before["latitude"] - after["latitude"]) > 1e-7
        or abs((before["longitude"] - after["longitude"] + 180) % 360 - 180) > 1e-7
    ):
        raise ValidationError("相机裁片和整景在同一像元定位不一致")


def solve(ctx):
    # 经核验的裁片在求解、交会、正射时共用。只把修正作用于相同的相机和裁片。
    full = tuple(side + "-full.cub" for side in SIDES)
    network = ctx.plan.get("control_network")
    for i, cube in enumerate(full):
        copied = ctx.dependency(i, cube)
        if network and copied != network["images"][i]["sha256"]:
            raise ValidationError("待平差相机影像与控制网原图摘要不一致，不能沿用同名点")
    windows, locations = pair_windows(ctx, full)
    for i, side in enumerate(SIDES):
        if windows:
            camera_chip(ctx, i, windows[i])
            (ctx.work / full[i]).unlink()
        else:
            (ctx.work / full[i]).rename(ctx.work / (side + ".cub"))
    settings = ["--ip-per-tile", "500"]
    if network:
        settings = write_matches(ctx.work, network["matches"])
    elif ctx.plan["images"][0]["sensor"] == "shadowcam":
        settings = [
            "--ip-per-tile",
            "3000",
            "--individually-normalize",
            "--ip-detect-method",
            "1",
            "--epipolar-threshold",
            "25",
            "--enable-tri-ip-filter",
            "--ip-uniqueness-threshold",
            "0.88",
            "--normalize-ip-tiles",
        ]
    log = ctx.command(
        "bundle_adjust",
        "-t",
        "isis",
        "--threads",
        "2",
        "--num-passes",
        "2",
        "--num-iterations",
        "100",
        "--tri-weight",
        "0.1",
        "--min-matches",
        str(MIN_MATCHES),
        *settings,
        "left.cub",
        "right.cub",
        "-o",
        "ba/run",
    )
    termination = re.findall(r"(?m)^Termination:\s*([A-Z_]+)", log)
    if not termination or termination[-1] != "CONVERGENCE":
        raise ValidationError(
            "相对平差没有得到收敛的解。请检查匹配点、范围与阴影，或在未平差状态下另开一次处理"
        )
    before = parse_residuals(read_report(ctx.work / "ba/run-initial_residuals_stats.txt"))
    after = parse_residuals(read_report(ctx.work / "ba/run-final_residuals_stats.txt"))
    if network:
        count = len(network["matches"])
        loaded = re.search(r"Loaded (\d+) matches from all files", log)
        if (loaded and int(loaded[1]) != count) or before["left.cub"]["count"] > count:
            raise ValidationError("ASP 读取的匹配点数与冻结控制网不符")
    images = []
    with (ctx.work / "residuals.csv").open("w", newline="", encoding="ascii") as file:
        writer = csv.writer(file)
        writer.writerow(
            [
                "product_id",
                "initial_matches",
                "final_matches",
                "initial_mean_px",
                "final_mean_px",
                "initial_median_px",
                "final_median_px",
            ]
        )
        for i, side in enumerate(SIDES):
            cube = side + ".cub"
            product = ctx.plan["images"][i]["product_id"]
            start, end = before[cube], after[cube]
            if end["count"] > start["count"]:
                raise ValidationError("平差保留点数与初始匹配点数不一致")
            adjustment = "ba/run-" + side + ".adjust"
            correction = parse_correction(read_report(ctx.work / adjustment))
            images.append({"product_id": product, "initial": start, "final": end, **correction})
            writer.writerow(
                [
                    product,
                    start["count"],
                    end["count"],
                    start["mean_px"],
                    end["mean_px"],
                    start["median_px"],
                    end["median_px"],
                ]
            )
            ctx.deliver(cube, cube, side + "_camera")
            ctx.deliver(adjustment, "ba-" + side + ".adjust", side + "_adjust")
    ctx.deliver("residuals.csv", "residuals.csv")
    result = {"adjustment": images, "windows": windows, "locations": locations, "control_points": False}
    if network:
        ctx.deliver(MATCH_FILE, "control-left__right.match", "control_match")
        result["control_network"] = {key: network[key] for key in ("run_id", "version", "sha256")}
        result["control_network"].update(count=len(network["matches"]), pixel_origin=0)
    return result


def adjusted_camera(ctx, idx):
    side = SIDES[idx]
    cube = side + ".cub"
    ctx.dependency(0, cube, side + "_camera")
    ctx.dependency(0, "ba-" + side + ".adjust", side + "_adjust")
    return cube
