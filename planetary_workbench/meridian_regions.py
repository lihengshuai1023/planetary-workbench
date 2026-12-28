"""跨接缝使用连续经度，环极使用原始立体投影米制边。切缝经纬面只用于交换和展示。"""

import json
import math
from itertools import pairwise

from .complex_regions import checked_shape, clean_parts, geometry_parts, parts_geometry
from .domain import MOON_CRS, ValidationError, rectangle
from .polar_rectangle import RADIUS, lonlat, ring

POLAR_KINDS = ("polar_rectangle", "polar_polygon")


def high_latitude(bounds):
    return bounds["south"] >= 60 or bounds["north"] <= -60


def geographic_rectangle(region):
    if not isinstance(region, dict):
        return False
    if "kind" in region:
        return region["kind"] == "rectangle"
    # 旧版 bounds 接口存储的矩形没有 kind。只能识别完整的原始矩形，
    # 不能将任意带外接范围的多边形改作矩形，也不能改写冻结的任务快照。
    try:
        return region == rectangle(region.get("bounds"))
    except (ValidationError, OverflowError):
        return False


def wide_polar_rectangle(region):
    if not geographic_rectangle(region):
        return False
    b = region["bounds"]
    span = b["east"] - b["west"]
    return high_latitude(b) and (span + 360 if span < 0 else span) > 180


def polar_lonlat_bounds(region):
    """高纬矩形超过半周时保留真实弧长。只有整周才省略两条经线边。

    返回仅供极区投影的边界采样路径。整周纬线的两端在投影后重合，
    不能在经纬平面上闭合或求交。原矩形仍用于存储、摘要及检索。
    """
    if not wide_polar_rectangle(region):
        return None
    bounds = region["bounds"]
    west, east = bounds["west"], bounds["east"]
    if east < west:
        east += 360
    south, north = bounds["south"], bounds["north"]
    if south >= 60:
        pole, outer, inner = "north", south, north
    else:
        pole, outer, inner = "south", north, south
    # 每 30° 起步，二分加密后 60° 附近的双纬圈仍在顶点预算内。
    # 让轴向极值恰好落在顶点上，以免外接网格漏掉圆弧顶端。
    meridians = [west, *(30*i for i in range(math.floor(west/30)+1, math.ceil(east/30))), east]
    if west != -180 or east != 180:
        path = [[lon, south] for lon in meridians]
        path.extend([lon, north] for lon in reversed(meridians))
        return pole, {"type": "Polygon", "coordinates": [path + path[:1]]}
    rings = [[[lon, outer] for lon in meridians]]
    if abs(inner) < 90:
        rings.append([[lon, inner] for lon in reversed(meridians)])
    return pole, {"type": "Polygon", "coordinates": rings}


def projected_geometry(region):
    if region["kind"] == "polar_rectangle":
        return {"type": "Polygon", "coordinates": [ring(region["extent"])]}
    return parts_geometry(region["parts"])


def search_bounds(region):
    """极区只跨接缝且不包极时，按两侧连续经度检索，避免扩大到整周。"""
    bounds = region["bounds"]
    if (region.get("kind") not in POLAR_KINDS or bounds["west"] != -180 or bounds["east"] != 180
            or bounds["south"] == -90 or bounds["north"] == 90):
        return bounds
    xs = [x for part in geometry_parts(region["geometry"]) for x, _ in part["vertices"]]
    west, east = min(x for x in xs if x >= 0), max(x for x in xs if x < 0)
    if west < 180 and east > -180 and east + 360 - west <= 180:
        return bounds | {"west": west, "east": east}
    return bounds


def map_parts(parts, transform):
    def apply(vertices):
        return [transform(*p) for p in vertices]
    return [{"vertices": apply(p["vertices"]), "holes": [apply(h) for h in p["holes"]]} for p in parts]


def polygons(obj):
    if obj.is_empty:
        return
    if obj.geom_type == "Polygon":
        yield obj
    elif obj.geom_type in ("MultiPolygon", "GeometryCollection"):
        for piece in obj.geoms:
            yield from polygons(piece)


def geographic_pieces(pieces):
    from shapely.geometry import mapping
    from shapely.geometry.polygon import orient
    from shapely.ops import unary_union
    pieces = list(pieces)
    if not pieces or any(not p.is_valid for p in pieces):
        raise ValidationError("经纬边界转换发生重叠，请检查顶点距离或分区处理")
    combined = unary_union(pieces)
    if not combined.is_valid or combined.is_empty:
        raise ValidationError("切缝后的区域拓扑无效")
    return json.loads(json.dumps(mapping(combined if combined.geom_type != "Polygon" else orient(combined))))


def _polar_geographic(native, pole):
    """在投影平面沿 0/180 经线剖分，避免原点附近反投影跳到另一侧。"""
    from shapely.geometry import Polygon, box

    count = 0

    def to_ring(coords, side):
        nonlocal count
        points = []

        def convert(p):
            x, y = p
            return lonlat(x or math.copysign(0.0, side), y, pole)

        def sample(a, b, start, end, depth=0):
            nonlocal count
            mid = [(u + v) * .5 for u, v in zip(a, b)]
            center = convert(mid)
            # 近极点的短直边也可能跨越许多经度。按角度和弦段自适应采样。
            if depth < 24 and (abs(start[0] - end[0]) > 2 or math.dist(a, b) > 20000):
                sample(a, mid, start, center, depth+1)
                sample(mid, b, center, end, depth+1)
            else:
                points.append(start)
                count += 1
                if count > 8192:
                    raise ValidationError("极区边界过于密集，请分区绘制")

        for a, b in pairwise(coords):
            start, end = convert(a), convert(b)
            if not any(a):
                start[0] = end[0]
            if not any(b):
                end[0] = start[0]
            if a[0] == b[0] == 0 and a[1]*b[1] < 0:
                # 切开的边可能从极点一侧穿到另一侧。在纬度 ±90° 上沿图框连接。
                points.extend([start, [start[0], lonlat(0, 0, pole)[1]], [end[0], lonlat(0, 0, pole)[1]]])
            else:
                sample(a, b, start, end)
                if not any(b):
                    points.append(end)
        return points

    def pieces():
        r = 2 * RADIUS
        for side in (-1, 1):
            for part in polygons(native.intersection(box(min(0, side*r), -r, max(0, side*r), r))):
                yield Polygon(to_ring(part.exterior.coords, side), [to_ring(h.coords, side) for h in part.interiors])

    return geographic_pieces(pieces())


def polar_polygon(pole, parts):
    if pole not in ("north", "south"):
        raise ValidationError("请选择月球南极或北极")
    parts = clean_parts(parts, plane="polar")
    native = checked_shape(parts)
    from shapely.geometry import Point, shape
    geometry = _polar_geographic(native, pole)
    west, _, east, _ = shape(geometry).bounds
    far = max(math.hypot(*p) for part in parts for p in part["vertices"])
    near = native.distance(Point(0, 0))
    south, north = sorted(lonlat(0, y, pole)[1] for y in (near, far))
    if near == 0:
        west, east = -180, 180
    return {"kind": "polar_polygon", "purpose": "study", "coordinate_system": dict(MOON_CRS),
            "pole": pole, "parts": parts, "extent": list(native.bounds), "geometry": geometry,
            "bounds": dict(west=west, east=east, south=south, north=north)}


def wrapped_rectangle(bounds):
    # 复用普通矩形的坐标检查。未跨缝和无效输入仍由原路径处理。
    if (not isinstance(bounds, dict) or type(bounds.get("west")) not in (int, float)
            or type(bounds.get("east")) not in (int, float) or bounds["west"] <= bounds["east"]):
        return rectangle(bounds) | {"kind": "rectangle"}
    rectangle(bounds | {"west": bounds["east"], "east": bounds["west"]})
    bounds = {key:float(v) for key,v in bounds.items()}
    w, e = bounds["west"], bounds["east"]
    if e + 360 <= w or (e + 360 - w > 180 and not high_latitude(bounds)):
        raise ValidationError("跨缝矩形须有正经度跨度。超出 180° 时，请将范围限定在北纬 60° 以北或南纬 60° 以南")
    if w == 180 or e == -180:
        return rectangle(bounds | ({"west": -180} if w == 180 else {"east": 180})) | {"kind": "rectangle"}
    left = rectangle(bounds | {"east": 180})
    right = rectangle(bounds | {"west": -180})
    s, n = bounds["south"], bounds["north"]
    return left | {"kind": "rectangle", "bounds": dict(bounds), "wraps": True,
                   "geometry": {"type": "MultiPolygon", "coordinates": [part["geometry"]["coordinates"]
                                                                         for part in (left, right)]},
                   "unwrapped": {"type": "Polygon",
                                 "coordinates": [[[w, s], [e+360, s], [e+360, n], [w, n], [w, s]]]}}


def special_polygon(parts):
    parts = clean_parts(parts, plane="input")
    rings = [r for p in parts for r in [p["vertices"], *p["holes"]]]
    turns = [[int(b[0]-a[0] < -180)-int(b[0]-a[0] > 180) for a, b in pairwise(r + r[:1])] for r in rings]
    xs = [x for r in rings for x, _ in r]
    split_parts = len(parts)>1 and max(xs)-min(xs)>180 and max(x%360 for x in xs)-min(x%360 for x in xs)<=180
    if not split_parts and not any(any(t) for t in turns):
        return None
    if any(sum(t) for t in turns):
        # 闭合一圈的经纬顶点在单一半球内可唯一确定使用哪个极点。
        from .production_grid import polar_projection
        lats = [y for r in rings for _, y in r]
        if min(lats) <= 0 <= max(lats):
            raise ValidationError("环极区域须完全位于同一半球，请在极区视图绘制")
        pole = "north" if min(lats) > 0 else "south"
        return polar_polygon(pole, map_parts(parts, polar_projection(pole)[3]))

    continuous = map_parts(parts, lambda x, y: [x + 360 if x < 0 else x, y])
    if split_parts and not any(any(t) for t in turns) and 180 in xs and -180 in xs:
        # 常规经纬文件可能已经按 ±180° 切开。先在原平面验证，之后只拼接恰好重合的缝边。
        checked_shape(parts)
        joined = geographic_pieces(checked_shape([part]) for part in continuous)
        continuous = clean_parts(map_parts(geometry_parts(joined),lambda x,y:[x-180,y]))
        continuous = map_parts(continuous,lambda x,y:[x+180,y])
        parts = map_parts(continuous,lambda x,y:[x-360 if x>180 else x,y])
    native = checked_shape(continuous)
    west, south, east, north = native.bounds
    if east - west > 180:
        raise ValidationError("跨缝多边形的连续经度跨度不能超过 180°，请分区绘制")
    from shapely.geometry import box
    from shapely.affinity import translate
    pieces = list(polygons(native.intersection(box(0, -90, 180, 90))))
    pieces.extend(translate(p, xoff=-360) for p in polygons(native.intersection(box(180, -90, 360, 90))))
    return {"kind": "polygon" if len(parts) == 1 else "multipolygon", "purpose": "study",
            "coordinate_system": dict(MOON_CRS), "wraps": True, "parts": parts,
            "geometry": geographic_pieces(pieces), "unwrapped": parts_geometry(continuous),
            "bounds": dict(west=west if west < 180 else west-360, east=east-360 if east > 180 else east,
                           south=south, north=north)}
