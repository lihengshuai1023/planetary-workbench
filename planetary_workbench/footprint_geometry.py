"""月球短大圆弧足迹校验。仅在有独立中心证据时尝试解开四角交叉。"""

import math
from itertools import pairwise


def _vectors(geometry):
    from .search_spatial import validate_outline
    from .search_window import _point

    validate_outline(geometry, polar=True)
    parts = geometry["coordinates"]
    if geometry["type"] == "Polygon":
        parts = [parts]

    def ring(points):
        vertices = [_point(*p) for p in points[:-1]]
        # ±180° 以及不同经度的极点在球上各是同一点。
        if len(set(vertices)) != len(vertices):
            raise ValueError("足迹环有重复顶点")
        return vertices

    return [[ring(r) for r in part] for part in parts]


def _turns(quad):
    from .search_window import _cross, _dot

    return [_dot(_cross(quad[i-2], quad[i-1]), v) for i, v in enumerate(quad)]


def _complex_valid(parts):
    """在共同的心射平面核对孔洞、非凸环及不同部分之间的拓扑。"""
    from shapely.errors import GEOSException
    from shapely.geometry import MultiPolygon, Polygon
    from .search_window import _cross, _dot

    outer = [v for part in parts for v in part[0]]
    origin = tuple(math.fsum(col) / len(outer) for col in zip(*outer))
    length = math.hypot(*origin)
    if length <= 1e-12:
        return False
    axis = tuple(v / length for v in origin)
    right = _cross(axis, (0, 0, 1) if abs(axis[2]) < .8 else (0, 1, 0))
    up = _cross(axis, right)

    def project(vertices):
        xy = []
        for v in vertices:
            z = _dot(v, axis)
            if z <= 1e-12:
                raise ValueError("足迹无法在同一开半球验证")
            xy.append((_dot(v, right) / z, _dot(v, up) / z))
        # 共大圆的顶点投影后仍可能有浮点舍入形成的微小面积。
        x0, y0 = xy[0]
        area2 = math.fsum((x-x0)*(b-y0) - (y-y0)*(a-x0)
                          for (x, y), (a, b) in pairwise(xy))
        if abs(area2) <= 1e-12 * max(math.dist(p, xy[0]) for p in xy)**2:
            raise ValueError("足迹环退化")
        return xy

    try:
        result = MultiPolygon([Polygon(project(part[0]), [project(h) for h in part[1:]])
                               for part in parts])
        return not result.is_empty and result.is_valid and result.area > 0
    except GEOSException:
        return False


def check(geometry) -> bool:
    """沿用检索轮廓的坐标、闭环和顶点预算。无法可靠判断的轮廓返回 False。"""
    try:
        parts = _vectors(geometry)
        if len(parts) == len(parts[0]) == 1 and len(parts[0][0]) == 4:
            # 与 search_window 相同的球面凸四边形快速判据。
            turns = _turns(parts[0][0])
            if min(turns) > 1e-12 or max(turns) < -1e-12:
                return True
        return _complex_valid(parts)
    except (ImportError, TypeError, ValueError, OverflowError):
        return False


def _number(value, low, high):
    if isinstance(value, bool) or not low <= float(value) <= high:
        raise ValueError("中心或边界坐标无效")
    return float(value)


def _consistent(points, bounds):
    """官方范围只用于否决矛盾估计。容许目录和标签的边界约有 0.03° 球面角差。"""
    west, east = (_number(bounds[k], -180, 360) for k in ("west", "east"))
    south, north = (_number(bounds[k], -90, 90) for k in ("south", "north"))
    span = east - west if east >= west else east - west + 360
    if not 0 < span <= 360 or south >= north:
        return False
    for lon, lat in points:
        if not south - .03 <= lat <= north + .03:
            return False
        offset = (lon - west) % 360
        if min(offset - span, 360 - offset) * math.cos(math.radians(lat)) > .03:
            return False
    return True


def repair(geometry, raw, bounds=None):
    """仅重排自交的四个原顶点，返回估计 Polygon。证据不足或原环无需修复则返回 None。"""
    from .search_window import _point, _dot, _cross

    try:
        parts = _vectors(geometry)
        if geometry["type"] != "Polygon" or len(parts[0]) != 1 or len(parts[0][0]) != 4:
            return None
        quad = parts[0][0]
        lon = _number(raw["center_longitude"], -180, 360)
        lat = _number(raw["center_latitude"], -90, 90)
        center = _point(lon, lat)
        if any(_dot(v, center) <= 1e-12 for v in quad):
            return None
        # 在以中心为切点的心射平面，只有两组非相邻边可能严格相交。
        # 每条边的两个对角须分居该边两侧。仅反转两交叉边之间的顶点。
        cda, dab, abc, bcd = _turns(quad)
        if min(map(abs, (cda, dab, abc, bcd))) <= 1e-12:
            return None
        if abc * dab < 0 and cda * bcd < 0:
            order = (0, 2, 1, 3)
        elif bcd * abc < 0 and dab * cda < 0:
            order = (0, 1, 3, 2)
        else:
            return None

        # 中心必须严格在重排后的四条边内，不能仅落在外接框内。
        vertices = [quad[i] for i in order]
        sides = [_dot(_cross(a, b), center) for a, b in pairwise(vertices + vertices[:1])]
        if not (min(sides) > 1e-12 or max(sides) < -1e-12):
            return None
        corners = [list(geometry["coordinates"][0][i]) for i in order]
        if bounds is not None and not _consistent([*corners, (lon, lat)], bounds):
            return None
        return {"type": "Polygon", "coordinates": [corners + [corners[0].copy()]]}
    except (KeyError, IndexError, TypeError, ValueError, OverflowError):
        return None
