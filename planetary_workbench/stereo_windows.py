"""用附带相机把月球研究区反算为 ASP 的零基裁切窗口。"""

import io
import math
import re

from .domain import ValidationError
from .labels import parse_label
from .meridian_regions import POLAR_KINDS, projected_geometry


def ground_points(region):
    def axis(start, end):
        return [start + (end - start) * i / 4 for i in range(5)]

    if region.get("kind") in POLAR_KINDS:
        from .polar_rectangle import lonlat

        # 跨缝或包极时经纬外接矩形可跨度达 360°，只反算原框内的米制网格。
        x0, y0, x1, y1 = region["extent"]
        samples = [(x, y) for y in axis(y0, y1) for x in axis(x0, x1)]
        if region["kind"]=="polar_polygon":
            from shapely.geometry import Point, shape
            native = shape(projected_geometry(region))
            samples = [p for p in samples if native.covers(Point(p))]
            vertices = [tuple(p) for part in region["parts"] for p in part["vertices"]]
            samples.extend(vertices[::max(1,math.ceil(len(vertices)/24))])
        points = (lonlat(x, y, region["pole"]) for x,y in dict.fromkeys(samples))
        return [(lat, lon % 360) for lon, lat in points if abs(lat) < 90]

    # campt 使用纬度、正东经 0–360。取边界、内部及少量实际外环顶点。
    bounds = region["bounds"]
    result = [
        (lat, lon % 360)
        for lat in axis(bounds["south"], bounds["north"])
        for lon in axis(bounds["west"], bounds["east"] + (360 if bounds["west"]>bounds["east"] else 0))
        if abs(lat) < 90
    ]
    geometry = region.get("unwrapped", region["geometry"])
    parts = geometry["coordinates"]
    if geometry["type"] == "Polygon":
        parts = [parts]
    vertices = [(lat, lon % 360) for part in parts for lon, lat in part[0][:-1] if abs(lat) < 90]
    result.extend(vertices[:: max(1, math.ceil(len(vertices) / 24))])
    return list(dict.fromkeys(result))


def parse_window(text, requested, width, height, margin):
    parts = re.split(r"(?im)^[ \t]*End_Group[ \t]*\r?$", text)
    if len(parts) != len(requested) + 1 or parts[-1].strip().upper() not in ("", "END"):
        raise ValidationError("地面反算的点数不符，无法确定匹配窗口")
    points = []
    for raw, (lat, lon) in zip(parts, requested):
        pvl = (raw.strip() + "\nEnd_Group\nEnd\n").encode("ascii")
        entries, _, _ = parse_label(io.BytesIO(pvl))
        values = {}
        for e in entries:
            if e["path"] == ["GROUNDPOINT"] and e["key"] in (
                "ERROR",
                "SAMPLE",
                "LINE",
                "PLANETOCENTRICLATITUDE",
                "POSITIVEEAST180LONGITUDE",
            ):
                if e["key"] in values:
                    raise ValidationError("地面反算的字段重复")
                values[e["key"]] = e["value"]
        if values.get("ERROR", "").strip('"').upper() != "NULL":
            continue
        try:
            x, y = (float(values[key]) for key in ("SAMPLE", "LINE"))
            a, b = (
                float(values[key].split()[0])
                for key in ("PLANETOCENTRICLATITUDE", "POSITIVEEAST180LONGITUDE")
            )
        except (KeyError, ValueError, IndexError) as exc:
            raise ValidationError("地面反算返回无效坐标") from exc
        if (
            not all(math.isfinite(v) for v in (a, b, x, y))
            or abs(a - lat) > 1e-5
            or abs((b - lon + 180) % 360 - 180) > 1e-5
        ):
            raise ValidationError("反算地面坐标与输入不一致，请手动指定匹配窗口")
        points.append((x - 1, y - 1))
    if len(points) < 3:
        raise ValidationError("可反算的研究区采样点不足。请核对两景重叠或手动指定匹配窗口")
    xs, ys = zip(*points)
    x0 = max(0, math.floor(min(xs)) - margin)
    y0 = max(0, math.floor(min(ys)) - margin)
    x1 = min(width, math.ceil(max(xs)) + 1 + margin)
    y1 = min(height, math.ceil(max(ys)) + 1 + margin)
    if min(x1 - x0, y1 - y0) < 128:
        raise ValidationError("研究区与该景没有足够的匹配范围。请检查重叠，或手动指定窗口")
    return {
        "window": [x0, y0, x1 - x0, y1 - y0],
        "requested": len(requested),
        "projected": len(points),
        "inside": sum(0 <= x < width and 0 <= y < height for x, y in points),
        "margin_px": margin,
    }


def locate(ctx, cube, index, margin):
    from .production_inputs import describe_camera

    data = describe_camera(ctx.work / cube, declared=True)
    points = ground_points(ctx.plan["region"])
    (ctx.work / "ground.csv").write_text("".join(f"{lat},{lon}\n" for lat, lon in points), encoding="ascii")
    report = ctx.work / f"positions{index}.pvl"
    ctx.command(
        "campt",
        "from=" + cube,
        "to=" + report.name,
        "coordlist=ground.csv",
        "coordtype=ground",
        "allowoutside=true",
        "allowerror=true",
        "append=false",
        "format=pvl",
    )
    if not report.is_file() or report.stat().st_size > 512 * 1024:
        raise ValidationError("地面反算报告缺失或过大")
    return parse_window(report.read_text(), points, data["samples"], data["lines"], margin)
