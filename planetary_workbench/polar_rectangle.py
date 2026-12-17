"""月球极地立体投影矩形。四条米制边是原始定义，经纬度只用于展示和远端初筛。"""

import math

from .domain import MOON_CRS, ValidationError

RADIUS = MOON_CRS["radius_m"]


def ring(extent):
    x0, y0, x1, y1 = extent
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]


def _latitude(radius, pole):
    latitude = 90 - math.degrees(2 * math.atan(radius / (2 * RADIUS)))
    return latitude if pole == "north" else -latitude


def lonlat(x, y, pole):
    """中央经线 0°、极点比例 1。极点本身用经度 0 表示。"""
    lon = math.degrees(math.atan2(x, -y if pole == "north" else y)) if x or y else 0.0
    return [lon, _latitude(math.hypot(x, y), pole)]


def _quadrant(x0, v0, x1, v1, sx, sv):
    # 将每个象限翻到正半轴上。由每条射线与矩形的交段得到同一经度的两条纬界。
    a, b = (x0, x1) if sx > 0 else (-x1, -x0)
    c, d = (v0, v1) if sv > 0 else (-v1, -v0)
    if b <= 0 or d <= 0:
        return []
    a, c = max(0.0, a), max(0.0, c)
    rays = {}
    corners = ring((a, c, b, d))
    for start, end in zip(corners, corners[1:]):
        for i in range(16):
            x, v = (start[j] + (end[j] - start[j]) * i / 16 for j in (0, 1))
            if x or v:
                rays[math.atan2(x, v)] = (x, v)
    # 补足靠近原点、经度变化快的边。角点和坐标轴使用精确原向量，避免极轴舍入。
    for degree in range(1, 90):
        angle = math.radians(degree)
        if math.atan2(a, d) < angle < math.atan2(b, c):
            rays.setdefault(angle, (math.sin(angle), math.cos(angle)))
    samples = []
    for angle, (x, v) in rays.items():
        radius = math.hypot(x, v)
        near = max(a / x if x else 0, c / v if v else 0) * radius
        far = min(b / x if x else math.inf, d / v if v else math.inf) * radius
        if math.isclose(near, far, rel_tol=1e-13):
            near = far
        lon = math.degrees(angle)
        samples.append((sx * (lon if sv > 0 else 180 - lon), near, far))
    return sorted(samples)


def _geographic(extent, pole):
    # v 轴指向 0° 经线。按经度拼接相邻象限，遇到 ±180° 则在图边自然截断。
    x0, y0, x1, y1 = extent
    v0, v1 = (-y1, -y0) if pole == "north" else (y0, y1)
    sections = []
    for sx, sv in [(-1, -1), (-1, 1), (1, 1), (1, -1)]:
        samples = _quadrant(x0, v0, x1, v1, sx, sv)
        if not samples:
            continue
        if sections and sections[-1][-1][0] == samples[0][0]:
            sections[-1].extend(samples[1:])
        else:
            sections.append(samples)

    polygons = []
    for section in sections:
        # 同经度去重，避免在极细矩形或对角线上形成极短的往返边。
        by_lon = {lon: (near, far) for lon, near, far in section}
        inner = [[lon, _latitude(near, pole)] for lon, (near, _) in by_lon.items()]
        outer = [[lon, _latitude(far, pole)] for lon, (_, far) in by_lon.items()]
        points = outer + inner[::-1] if pole == "north" else inner + outer[::-1]
        boundary = [p for i, p in enumerate(points) if not i or points[i - 1] != p]
        if boundary[0] != boundary[-1]:
            boundary.append(boundary[0])
        if len(boundary) < 4:
            raise ValidationError("极区矩形过小，无法区分其边界")
        polygons.append([boundary])
    if len(polygons) == 1:
        return {"type": "Polygon", "coordinates": polygons[0]}
    return {"type": "MultiPolygon", "coordinates": polygons}


def rectangle(pole, extent):
    if pole not in ("north", "south"):
        raise ValidationError("请选择月球南极或北极")
    if (not isinstance(extent, list) or len(extent) != 4
            or any(type(v) not in (float, int) or not -2 * RADIUS < v < 2 * RADIUS for v in extent)):
        raise ValidationError("极区矩形需要四个有效的米制坐标")
    extent = list(map(float, extent))
    x0, y0, x1, y1 = extent
    if x0 >= x1 or y0 >= y1:
        raise ValidationError("矩形左界须小于右界，下界须小于上界")
    far = math.hypot(max(abs(x0), abs(x1)), max(abs(y0), abs(y1)))
    if far >= 2 * RADIUS:
        raise ValidationError("极区矩形必须位于选定的月球半球内")
    near = math.hypot(max(0, x0, -x1), max(0, y0, -y1))
    south, north = sorted((_latitude(near, pole), _latitude(far, pole)))
    geometry = _geographic(extent, pole)
    parts = [geometry["coordinates"]] if geometry["type"] == "Polygon" else geometry["coordinates"]
    longitudes = [lon for part in parts for lon, _ in part[0]]
    bounds = {"west": min(longitudes), "east": max(longitudes), "south": south, "north": north}
    return {"purpose": "study", "kind": "polar_rectangle", "pole": pole, "extent": extent,
            "coordinate_system": dict(MOON_CRS), "bounds": bounds, "geometry": geometry}
