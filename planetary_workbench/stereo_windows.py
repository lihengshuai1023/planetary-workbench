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
    samples = [
        (lon, lat)
        for lat in axis(bounds["south"], bounds["north"])
        for lon in axis(bounds["west"], bounds["east"] + (360 if bounds["west"]>bounds["east"] else 0))
        if abs(lat) < 90
    ]
    geometry = region.get("unwrapped", region["geometry"])
    if region.get("kind") in ("polygon","multipolygon"):
        # Test in the same continuous longitude frame as the drawing. Points
        # in a hole or the empty corners of a bounding box are not evidence.
        try:
            from shapely.geometry import Point, shape
        except ImportError:
            samples = []  # The exterior vertices below are still usable.
        else:
            polygon=shape(geometry)
            samples=[p for p in samples if polygon.covers(Point(p))]
    result=[(lat,lon%360) for lon,lat in samples]
    parts = geometry["coordinates"]
    if geometry["type"] == "Polygon":
        parts = [parts]
    vertices = [(lat, lon % 360) for part in parts for lon, lat in part[0][:-1] if abs(lat) < 90]
    result.extend(vertices[:: max(1, math.ceil(len(vertices) / 24))])
    return list(dict.fromkeys(result))


def parse_window(text, requested, width, height, margin, *, corrected=None):
    parts = re.split(r"(?im)^[ \t]*End_Group[ \t]*\r?$", text)
    if len(parts) != len(requested) + 1 or parts[-1].strip().upper() not in ("", "END"):
        raise ValidationError("地面反算的点数不符，无法确定匹配窗口")
    points = []
    ground=[]
    for raw, (lat, lon) in zip(parts, requested):
        pvl = (raw.strip() + "\nEnd_Group\nEnd\n").encode("ascii")
        entries, _, _ = parse_label(io.BytesIO(pvl))
        values = {}
        for e in entries:
            if e["path"] == ["GROUNDPOINT"] and e["key"] in (
                "ERROR",
                "LOCALRADIUS",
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
        if corrected:
            try:
                r,unit=values["LOCALRADIUS"].split()
                r=float(r)
                if not abs(r-1737400)<25000 or unit.lower() not in ("<meters>","<m>"):
                    raise ValueError()
            except (KeyError,ValueError) as exc:
                raise ValidationError("相机缺少有效月面半径，无法检查改正后窗口") from exc
            theta,phi=math.radians(a),math.radians(b)
            ground.append([r*math.cos(theta)*math.cos(phi),r*math.cos(theta)*math.sin(phi),r*math.sin(theta)])
    evidence={}
    if corrected and points:
        points,evidence=corrected(ground,points)
    if len(points) < 3:
        raise ValidationError("可反算的研究区采样点不足。请核对两景重叠或手动指定匹配窗口")
    # Test the unpadded span, not the number of hits. A narrow image can
    # cross the projected area between two samples outside opposite edges.
    for axis,limit in zip(zip(*points),(width,height)):
        if max(axis)<-.5 or min(axis)>=limit-.5:
            raise ValidationError("研究区反算范围在影像外，外扩不能代替重叠。请核对影像或手动指定匹配窗口")
    # Padding expands a crop but cannot be an observed projection.
    xs, ys = zip(*points,*evidence.pop('bounds_padding',()))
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
        "inside": sum(-.5 <= x < width-.5 and -.5 <= y < height-.5 for x, y in points),
        "margin_px": margin,
        **evidence,
    }


def grid_points(grid):
    """已冻结月球投影的小窗，按裁切后的内点及边界采样。"""
    from pyproj import Proj
    from shapely.geometry import Point, box, shape

    region = shape(grid["mask"]).intersection(box(*grid["extent"]))
    if region.is_empty or region.area<=0:
        raise ValidationError("试验区与研究区没有共同面积，请重新定位")
    west,south,east,north=region.bounds
    points = [(west+(east-west)*i/6,south+(north-south)*j/6) for i in range(7) for j in range(7)]
    points = [p for p in points if region.covers(Point(p))]
    for part in getattr(region,"geoms",[region]):
        if part.geom_type!="Polygon":
            continue
        ring=part.exterior
        points.extend(ring.interpolate(i/16,normalized=True).coords[0] for i in range(16))
        points.append(part.representative_point().coords[0])
    inverse = Proj(grid["proj"])
    coords=[inverse(*p,inverse=True) for p in points]
    valid=list(dict.fromkeys((lat,lon%360) for lon,lat in coords if abs(lat)<90 and math.isfinite(lon)))
    return valid[::max(1,math.ceil(len(valid)/80))]


def location_points(plan,grid=None):
    """试匹配或返工小窗优先。常规生产的自动裁窗只采样已冻结选区。"""
    if grid is None:
        grids=plan.get("grids",{})
        candidate=grids.get("dem") or grids.get("output")
        if candidate and candidate.get("partition_scope"):
            grid=candidate
    return grid_points(grid) if grid else ground_points(plan["region"])


def locate(ctx, cube, index, margin, *, grid=None):
    from .production_inputs import describe_camera

    data = describe_camera(ctx.work / cube, declared=True)
    points = location_points(ctx.plan,grid)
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
    from .production_cameras import active,project_window
    callback=None
    if active(ctx):
        def callback(xyz,nominal):
            return project_window(ctx,cube,index,xyz,nominal)
    return parse_window(report.read_text(), points, data["samples"], data["lines"], margin,corrected=callback)
