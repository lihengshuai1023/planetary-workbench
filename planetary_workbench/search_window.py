"""在本地复核 SER 足迹与经纬度检索窗口。只可剔除明确不相交的产品。

源边采用与 polar_coverage 相同的短大圆弧，窗口边为经线与纬线。
这里不求覆盖面积，也不将外接窗口相交当作与研究区本身相交。
"""

import math
import struct
from itertools import pairwise

from . import search_spatial

_EPS = 1e-12  # 单位球上的浮点容差，允许相切


def _width(bounds):
    span = bounds["east"] - bounds["west"]
    return span + 360 if span < 0 else span


def needs_local(bounds) -> bool:
    """窄幅低纬跨缝查询仍沿用原有的两段 SER 请求。"""
    return bool(bounds and (bounds["south"] >= 60 or bounds["north"] <= -60
                            or bounds["south"] == -90 or bounds["north"] == 90
                            or _width(bounds) >= 180))


def _parts(raw):
    value = raw.get("pgg_search")
    if not isinstance(value, str) or not value or len(value) > 262144:
        raise ValueError("无可用足迹")
    # SER 常用小端二维四角单环，避免每个产品都构造 GEOS 和 GeoJSON 对象。
    if len(value) in (186, 194):
        data = bytes.fromhex(value)
        if ((len(data) == 93 and data[:5] == b"\x01\x03\0\0\0")
                or (len(data) == 97 and data[:5] == b"\x01\x03\0\0\x20")):
            if data[-88:-80] == struct.pack("<II", 1, 5):
                ring = list(struct.iter_unpack("<dd", data[-80:]))
                if ring[0] != ring[-1] or any(not (-180 <= x <= 180 and -90 <= y <= 90) for x, y in ring):
                    raise ValueError("无效四角足迹")
                return [[ring]]
    geometry = search_spatial.raw_outline(raw)
    search_spatial.validate_outline(geometry, polar=True)
    coords = geometry["coordinates"]
    return [coords] if geometry["type"] == "Polygon" else coords


def _point(lon, lat):
    if abs(lat) == 90:
        return (0., 0., math.copysign(1., lat))
    a, b = math.radians(lon), math.radians(lat)
    r = math.cos(b)
    return (r * math.cos(a), 0. if abs(lon) == 180 else r * math.sin(a), math.sin(b))


def _dot(a, b):
    return a[0]*b[0] + a[1]*b[1] + a[2]*b[2]


def _cross(a, b):
    x, y, z = a
    u, v, w = b
    return (y*w-z*v, z*u-x*w, x*v-y*u)


def _contains(rings, center):
    """先检查球面拓扑，再判断整个窗口被足迹包围、边界不相交的情况。"""
    ring = rings[0]
    if len(rings) == 1 and len(ring) == 5:
        normals = [_cross(a, b) for a, b in pairwise(ring)]
        turns = [_dot(n, ring[(i+2) % 4]) for i, n in enumerate(normals)]
        # 四个循环三重积严格同号时，四边形凸且位于同一开半球。
        if min(turns) > _EPS:
            return all(_dot(n, center) >= -_EPS for n in normals)
        if max(turns) < -_EPS:
            return all(_dot(n, center) <= _EPS for n in normals)

    # 非凸、多环或退化来源在局部心射平面核验。不能在原始经纬网判自交。
    from shapely.geometry import Point, Polygon

    axis = tuple(sum(v) / (len(ring)-1) for v in zip(*ring[:-1]))
    right = _cross(axis, (0, 0, 1) if abs(axis[2]) < .8 else (0, 1, 0))
    up = _cross(axis, right)

    def project(p):
        z = _dot(p, axis)
        if z <= _EPS:
            raise ValueError("足迹无法在局部开半球内核验")
        return _dot(p, right) / z, _dot(p, up) / z

    outline, *holes = [[project(v) for v in r] for r in rings]
    shape = Polygon(outline, holes)
    if not shape.is_valid or shape.is_empty or not shape.area:
        raise ValueError("无效球面轮廓")
    return _dot(center, axis) > _EPS and bool(shape.covers(Point(project(center))))


def _meridian(degrees, sign):
    a = math.radians(degrees)
    return (-sign * math.sin(a), sign * math.cos(a), 0.)


class Window:
    def __init__(self, bounds):
        west, span = bounds["west"], _width(bounds)
        south, north = bounds["south"], bounds["north"]
        self.center = _point(west + span/2, (south+north)/2)
        self.low = math.radians(south) - _EPS
        self.high = math.radians(north) + _EPS
        # 经度范围至多分为两个凸扇区。全经度圆环没有经线裁切边。
        if span == 360:
            self.sectors = ((),)
        else:
            left, right = _meridian(west, 1), _meridian(west+span, -1)
            self.sectors = ((left, right),) if span <= 180 else ((left,), (right,))
        self.cap = None
        if south > 0 or north < 0:
            latitude = math.radians(south if south > 0 else north)
            self.cap = math.sin(abs(latitude)), math.copysign(math.cos(latitude), latitude)

    def _edge(self, a, b, planes):
        # 单位球上 A→B 的短弧是弦 A+t(B−A) 的径向归一化。先裁经线半平面。
        lo, hi = 0., 1.
        for plane in planes:
            start, end = _dot(a, plane) + _EPS, _dot(b, plane) + _EPS
            if start < 0 and end < 0:
                return False
            if start < 0:
                lo = max(lo, start / (start-end))
            elif end < 0:
                hi = min(hi, start / (start-end))
        if lo > hi:
            return False
        x, y, z = a
        dx, dy, dz = b[0]-x, b[1]-y, b[2]-z

        def latitude(t):
            return math.atan2(z+t*dz, math.hypot(x+t*dx, y+t*dy))

        p, q = latitude(lo), latitude(hi)
        if min(p, q) <= self.high and max(p, q) >= self.low:
            return True
        # 同纬度的两端也可能越过极区。精确求归一化后 z 的弦内驻点。
        g = (dx*dx + dy*dy + dz*dz) * .5
        divisor = g * (z + b[2])
        if divisor:
            t = (dz + g*z) / divisor
            if lo < t < hi:
                peak = latitude(t)
                return min(p, peak) <= self.high and max(p, peak) >= self.low
        return False

    def _part(self, polygon):
        rings = [[_point(*v) for v in ring] for ring in polygon]
        if _contains(rings, self.center):
            return True
        if self.cap:
            # 用包含极冠的切平面剔除低纬轮廓。线性半空间在沿球心投影后仍保序，
            # 即使源边的最北/南点并非顶点，也不会被顶点纬度范围误删。
            sine, cosine = self.cap
            x, y, _ = rings[0][0]
            scale = math.hypot(x, y) * cosine
            if all(scale*w + _EPS < sine*(x*u+y*v) for u, v, w in rings[0]):
                return False
        return any(self._edge(a, b, planes) for ring in rings for a, b in pairwise(ring)
                   for planes in self.sectors)

    def overlaps(self, outline):
        """已核验的球面轮廓与原始检索窗口相交。数值不确定时保留候选。"""
        parts = outline["coordinates"]
        try:
            return any(self._part(p) for p in ([parts] if outline["type"] == "Polygon" else parts))
        except (ValueError, RuntimeError, ImportError):
            return True

    def intersects(self, raw) -> bool | None:
        """True 含边界接触。来源缺损、坐标或拓扑可疑时返回 None，调用方须保留。"""
        try:
            return any(self._part(poly) for poly in _parts(raw))
        except (ImportError, TypeError, AttributeError, ValueError, RuntimeError, OverflowError):
            return None
        except Exception as exc:
            from shapely.errors import GEOSException
            if isinstance(exc, GEOSException):
                return None
            raise
