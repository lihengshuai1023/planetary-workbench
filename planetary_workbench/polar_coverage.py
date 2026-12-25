"""筛选极区候选。源边按月球短大圆弧近似，研究区在原绘制坐标系内沿直边加密。"""

import math

from .domain import MOON_CRS
from .polar_rectangle import ring as rectangle_ring

METHOD = "moon_polar_gnomonic_minor_arcs_v1"
RECTANGLE_METHOD = "moon_polar_stereographic_box_gnomonic_minor_arcs_v1"
POLYGON_METHOD = "moon_polar_stereographic_polygon_gnomonic_minor_arcs_v1"
_LIMITS = "覆盖率表示相交面积占研究区的比例，未检查地形遮挡、有效像元或立体适用性。"
NOTICE = "研究区按保存的经纬直线边加密，源轮廓按月球短大圆弧估算。" + _LIMITS
RECTANGLE_NOTICE = "按原始极地立体投影矩形的米制直边加密，源轮廓按月球短大圆弧估算。" + _LIMITS
POLYGON_NOTICE = "按原始极地立体投影多边形的米制直边加密，源轮廓按月球短大圆弧估算。" + _LIMITS
RADIUS = MOON_CRS["radius_m"]
SAMPLE_TOLERANCE_M = 0.25
MAX_STEREO_SEGMENT_M = 5000
MAX_TARGET_POINTS = 16384


def project(point, sign):
    """月球极心球面心射投影。仅在同一半球内使用，短大圆弧投影后为直线段。"""
    lon, lat = point
    if not (0 < sign * lat <= 90):
        raise ValueError("源轮廓超出研究区所在半球")
    radius = RADIUS * math.tan(math.radians(90 - sign * lat))
    angle = math.radians(lon)
    # ±180° 在投影中严格重合。
    return (0.0 if abs(lon) == 180 else radius * math.sin(angle), -sign * radius * math.cos(angle))


def _stereo_to_gnomonic(point):
    # 两种投影同极点、同轴向，半径分别是 2R tan(θ/2)、R tan(θ)。
    # 直接换算避免了经度接缝，也使极点 (0, 0) 无需指定经度。
    x, y = point
    divisor = 1 - (x * x + y * y) / (4 * RADIUS**2)
    if not 0 < divisor <= 1:
        raise ValueError("米制矩形超出极区所在半球")
    return (x / divisor, y / divisor)


def _ring_area(ring):
    """以极点为公共顶点累加有向球面三角形面积，避免用投影面积代替球面面积。

    心射坐标 (x,y) 的球面方向正比于 (x,y,R)，代入三向量立体角的
    2 atan2(三重积, 范数乘积及三项点积之和) 公式，并约去公因子 R。
    """
    points = [(x, y, RADIUS + math.hypot(x, y, RADIUS)) for x, y in ring.coords]
    angles = (
        math.atan2(x * v - y * u, a * b + x * u + y * v) for (x, y, a), (u, v, b) in zip(points, points[1:])
    )
    return abs(math.fsum(angles)) * (2 * RADIUS**2)


def spherical_area(geometry):
    if geometry.is_empty:
        return 0.0
    if geometry.geom_type == "Polygon":
        return _ring_area(geometry.exterior) - math.fsum(_ring_area(r) for r in geometry.interiors)
    if geometry.geom_type in ("MultiPolygon", "GeometryCollection"):
        return math.fsum(spherical_area(g) for g in geometry.geoms)
    return 0.0  # 点、边界线无面积


def _projected(geometry, ring_transform):
    from shapely.geometry import shape

    polygons = geometry["coordinates"]
    if geometry["type"] == "Polygon":
        polygons = [polygons]
    transformed = [[ring_transform(ring) for ring in polygon] for polygon in polygons]
    result = (
        shape({"type": "MultiPolygon", "coordinates": transformed})
        if len(polygons) > 1
        else shape({"type": "Polygon", "coordinates": transformed[0]})
    )
    if result.is_empty or not result.is_valid or not math.isfinite(result.area) or result.area <= 0:
        raise ValueError("月球极区投影中轮廓拓扑无效")
    return result


def source_polygon(geometry, sign):
    """仅在同极心射平面检查源轮廓拓扑，跨经线的经纬环可能看似自交。"""
    return _projected(geometry, lambda ring: [project(p, sign) for p in ring])


class PolarReview:
    @classmethod
    def from_rectangle(cls, region):
        pole = region["pole"]
        x0, y0, x1, y1 = region["extent"]
        if pole not in ("north", "south") or not (x0 < x1 and y0 < y1):
            raise ValueError("极区矩形无效")
        geometry = {"type": "Polygon", "coordinates": [rectangle_ring(region["extent"])]}
        return cls(geometry, 1 if pole == "north" else -1, stereographic=True)

    def __init__(self, geometry, sign, *, stereographic=False):
        from shapely.prepared import prep

        self.sign = sign
        self.pole = "north" if sign > 0 else "south"
        self.stereographic = stereographic
        self.count = 0
        self.region = _projected(geometry, self._study_ring)
        self.area = spherical_area(self.region)
        if not math.isfinite(self.area) or self.area <= 0:
            raise ValueError("研究区球面面积不可用")
        self.prepared = prep(self.region)

    def _study_ring(self, ring):
        transform = _stereo_to_gnomonic if self.stereographic else lambda p: project(p, self.sign)
        max_span = MAX_STEREO_SEGMENT_M if self.stereographic else 1
        points = [transform(ring[0])]
        self.count += 1

        def append_edge(a, b, end, depth=0):
            middle = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
            mid = transform(middle)
            start = points[-1]
            deviation = math.dist(mid, ((start[0] + end[0]) / 2, (start[1] + end[1]) / 2))
            if deviation > SAMPLE_TOLERANCE_M or max(abs(a[0] - b[0]), abs(a[1] - b[1])) > max_span:
                if depth >= 18:
                    raise ValueError("研究区投影采样深度超限")
                append_edge(a, middle, mid, depth + 1)
                append_edge(middle, b, end, depth + 1)
            else:
                self.count += 1
                if self.count > MAX_TARGET_POINTS:
                    raise ValueError("研究区投影采样顶点超限")
                points.append(end)

        for a, b in zip(ring, ring[1:]):
            append_edge(a, b, transform(b))
        return points

    def describe(self):
        return {
            "pole": self.pole,
            "radius_m": RADIUS,
            "study_area_m2": self.area,
            "study_sample_count": self.count,
            "midpoint_tolerance_m": SAMPLE_TOLERANCE_M,
            "source_edges": "minor_great_circle_approximation",
            "study_edges": "polar_stereographic_linear_m" if self.stereographic else "lonlat_linear",
        }

    def compare(self, geometry):
        outline = source_polygon(geometry, self.sign)
        if not self.prepared.intersects(outline):
            return "disjoint", 0.0, 0.0
        if self.prepared.covers(outline):
            common = outline
        elif outline.covers(self.region):
            return "intersects", self.area, 100.0
        else:
            common = self.region.intersection(outline)
        if common.is_empty:
            raise ValueError("轮廓相交与裁剪结果不一致")
        if common.area == 0:
            return "touches", 0.0, 0.0
        area = spherical_area(common)
        if not math.isfinite(area) or area <= 0 or area > self.area * (1 + 1e-8):
            raise ValueError("相交面积超出可靠数值范围")
        return "intersects", min(area, self.area), min(100.0, 100 * area / self.area)
