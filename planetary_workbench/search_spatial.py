"""使用已冻结的月球研究区筛选源轮廓。失败、缺项和超预算均保留未检查。"""

import hashlib
import json
import math
import time

from . import polar_coverage
from .meridian_regions import geographic_rectangle, polar_lonlat_bounds, projected_geometry, polygons
from .store import now

METHOD = 'stored_moon_lonlat_linear_rings_v1'
NOTICE = '按保存的经纬直边求交，按月球球面积估算几何覆盖。未检查地形、有效像元或立体适用性。'
FILTERS = ('all', 'intersects', 'touches', 'disjoint', 'not_checked', 'footprint_pending', 'footprint_estimated')


def validate_outline(geometry, *, polar=False):
    if not isinstance(geometry, dict) or geometry.get('type') not in ('Polygon', 'MultiPolygon'):
        raise ValueError('缺少受支持的源轮廓')
    polys = [geometry.get('coordinates')] if geometry['type'] == 'Polygon' else geometry.get('coordinates')
    if not isinstance(polys, (list, tuple)) or not polys:
        raise ValueError('空轮廓')
    count = rings = 0
    for polygon in polys:
        if not isinstance(polygon, (list, tuple)) or not polygon:
            raise ValueError('无效部分')
        for ring in polygon:
            rings += 1
            if rings > 128 or not isinstance(ring, (list, tuple)) or len(ring) < 4:
                raise ValueError('无效环或超过 128 环预算')
            count += len(ring)
            if count > 4096 or ring[0] != ring[-1]:
                raise ValueError('轮廓未闭合或超过 4096 顶点预算')
            previous = None
            for point in ring:
                if (not isinstance(point, (list, tuple)) or len(point) != 2 or
                        any(type(v) not in (int, float) or not math.isfinite(v) for v in point)):
                    raise ValueError('轮廓坐标无效')
                lon, lat = point
                if not -180 <= lon <= 180 or not -90 <= lat <= 90:
                    raise ValueError('轮廓坐标超出范围')
                if not polar and (abs(lat) == 90 or previous is not None and abs(previous-lon) > 180):
                    raise ValueError('经纬平面无法比较跨接缝或触极的轮廓')
                previous = lon
    return count


def bounded_shape(geometry, shape):
    count = validate_outline(geometry)
    result = shape(geometry)
    if result.is_empty or not result.is_valid or result.area <= 0:
        raise ValueError('轮廓拓扑无效')
    return result, count


def raw_outline(raw):
    """只解码，不在可能跨接缝的经纬网平面上预先判定拓扑。"""
    from shapely import from_wkb, get_num_coordinates
    from shapely.geometry import mapping
    value = raw.get('pgg_search')
    if not isinstance(value, str) or not value or len(value) > 262144:
        raise ValueError('未提供可用源轮廓或编码过长')
    geometry = from_wkb(bytes.fromhex(value))
    if (geometry.geom_type not in ('Polygon', 'MultiPolygon') or geometry.is_empty
            or get_num_coordinates(geometry) > 4096):
        raise ValueError('源轮廓类型、顶点数量不支持')
    # SRID 是 SER 传输标记，数据集坐标语义为月球经纬度。
    return mapping(geometry)


def preview_outline(item, *, estimates=True):
    """在显示时恢复旧记录或未复核的极区足迹，不推断相交关系或修改检索快照。"""
    status = (item.get("footprint_audit") or {}).get("status")
    if status == "pending" or (status == "estimated" and not estimates):
        return None
    if item.get("footprint"):
        return item["footprint"]
    raw = item.get("raw_metadata") or {}
    if not raw.get("pgg_search"):
        return None
    try:
        from shapely.errors import GEOSException
    except ImportError:
        return None
    try:
        outline = raw_outline(raw)
        validate_outline(outline, polar=True)
        parts = outline["coordinates"]
        if outline["type"] == "Polygon":
            parts = [parts]
        sign = 1 if parts[0][0][0][1] > 0 else -1
        if any(sign * lat < 60 for part in parts for ring in part for _, lat in ring):
            return None
        polar_coverage.source_polygon(outline, sign)
        return {**outline, "pole": "north" if sign == 1 else "south"}
    except (ImportError, ValueError, TypeError, RuntimeError, GEOSException):
        return None


def _continuous_source(geometry):
    """源轮廓按每一部分的首点展开。0° 附近不能错误地横贯 180°。"""
    parts = geometry['coordinates']
    if geometry['type'] == 'Polygon':
        parts = [parts]
    result = []
    for part in parts:
        ref = part[0][0][0] % 360
        rings = []
        for ring in part:
            points = [[ref + ((x-ref+180) % 360-180), y] for x,y in ring]
            if any(abs(a[0]-b[0]) > 180 or abs(a[1]) == 90 for a,b in zip(points,points[1:])):
                raise ValueError('源轮廓无法在连续经度平面展开')
            rings.append(points)
        result.append(rings)
    return {'type':'MultiPolygon','coordinates':result}


def _linear_area(geometry):
    """经纬度直边球面积。逐边积分 sin(纬度) d经度，扣除空洞。"""
    def ring_area(ring):
        coords = list(ring.coords)
        start = math.sin(math.radians(coords[0][1]))
        def contribution(a,b):
            half = math.radians(b[1]-a[1]) / 2
            average = math.sin(math.radians((a[1]+b[1])/2)) * (math.sin(half)/half if half else 1)
            return math.radians(b[0]-a[0]) * (average-start)
        return abs(math.fsum(contribution(a,b) for a,b in zip(coords,coords[1:])))
    return polar_coverage.RADIUS**2 * math.fsum(
        ring_area(p.exterior)-sum(map(ring_area,p.interiors)) for p in polygons(geometry))


def review(items, region, *, max_vertices=100000, max_seconds=3, clock=time.monotonic):
    started = clock()
    geometry = (region or {}).get('geometry')
    polar_box = (region or {}).get('kind') == 'polar_rectangle'
    polar_poly = (region or {}).get('kind') == 'polar_polygon'
    wrapped = (region or {}).get('wraps')
    if wrapped:
        geometry = region['unwrapped']
    digest = target = polar = reason = None
    linear_area = None
    versions = {}
    method, notice = METHOD, NOTICE
    try:
        # 极区框的经纬度几何仅供浏览。复核和摘要都使用原投影中的矩形定义。
        if polar_box:
            method, notice = polar_coverage.RECTANGLE_METHOD, polar_coverage.RECTANGLE_NOTICE
        if polar_poly:
            method, notice = polar_coverage.POLYGON_METHOD, polar_coverage.POLYGON_NOTICE
        if polar_box or geometry:
            definition = {k: region[k] for k in ('kind', 'pole', 'extent')} if polar_box else geometry
            if polar_poly:
                definition = {k: region[k] for k in ('kind','pole','parts')}
            canonical = json.dumps(definition, sort_keys=True, separators=(',', ':'), allow_nan=False)
            digest = hashlib.sha256(canonical.encode()).hexdigest()
        import shapely
        from shapely.geometry import shape
        from shapely.prepared import prep
        versions = {'shapely': shapely.__version__, 'geos': shapely.geos_version_string}
        if polar_box:
            polar = polar_coverage.PolarReview.from_rectangle(region)
            target = polar.region
        elif polar_poly:
            polar = polar_coverage.PolarReview(projected_geometry(region),1 if region["pole"]=="north" else -1,stereographic=True)
            target = polar.region
        elif band := polar_lonlat_bounds(region):
            pole, paths = band
            method, notice = polar_coverage.METHOD, polar_coverage.NOTICE
            polar = polar_coverage.PolarReview(paths, 1 if pole == "north" else -1)
            target = polar.region
        elif geometry:
            # 经纬矩形可能止于极点，或明确指定大于半周的经度跨度。
            # 不能先用不允许触极、跨缝的平面源轮廓规则否决它。
            polar_sector = (geographic_rectangle(region)
                            and (region["bounds"]["south"] >= 60 or region["bounds"]["north"] <= -60))
            target = shape(geometry) if wrapped or polar_sector else bounded_shape(geometry, shape)[0]
            if target.bounds[1] >= 60 or target.bounds[3] <= -60:
                method, notice = polar_coverage.METHOD, polar_coverage.NOTICE
                polar = polar_coverage.PolarReview(geometry, 1 if target.bounds[1] >= 60 else -1)
            else:
                prepared = prep(target)
                if wrapped:
                    method = "moon_unwrapped_lonlat_linear_spherical_area_v1"
                    notice = "按连续东经平面直边求交并估算月球球面积，未检查地形与有效像元。"
                # 普通与跨缝区域采用相同的经纬直边积分。相交判定仍沿用各自的经度表示。
                linear_area = _linear_area(target)
                if not 0 < linear_area < math.inf:
                    linear_area = None
                    raise ValueError("研究区面积不可用")
        else:
            reason = '检索记录没有保存研究区，未使用当前任务区域代替'
    except ImportError:
        reason = '缺少可选 Shapely，未比较源轮廓'
    except (ValueError, TypeError) as exc:
        reason = '研究区不适用于本检查：' + str(exc)
    except Exception:
        reason = '研究区几何运算不可用，未比较源轮廓'
    counts = dict.fromkeys(('intersects', 'touches', 'disjoint', 'not_checked'), 0)
    result = []
    used = 0
    for item in items:
        output = dict(item)
        relation = {'status': 'not_checked', 'method': method, 'region_geometry_sha256': digest,
                    'detail': reason}
        audit = item.get("footprint_audit") or {}
        if audit.get("status") == "pending":
            relation["detail"] = audit.get("reason") or "足迹待核验"
        elif target is not None and reason is None:
            try:
                if clock() - started > max_seconds:
                    raise ValueError('本次检查超过时间预算')
                outline = item.get('footprint')
                # 旧版本可能把跨接缝或极区的四角形拒于经纬平面解析阶段。
                # 明确复核时从冻结的原始 WKB 重新取得顶点，绝不修改原始字段。
                raw = item.get('raw_metadata') or {}
                if outline is None and raw.get('pgg_search'):
                    outline = raw_outline(raw)
                count = validate_outline(outline, polar=polar is not None or wrapped)
                if used + count > max_vertices:
                    raise ValueError('本次检查超过总顶点预算')
                used += count
                if polar:
                    status, area, percent = polar.compare(outline)
                    relation.update(status=status, overlap_m2=area, coverage_percent=percent)
                    output.update(footprint={**outline, 'pole': polar.pole},
                                  footprint_status='polar_source_outline_unverified')
                else:
                    source = shape(_continuous_source(outline) if wrapped else outline)
                    if source.is_empty or not source.is_valid or source.area <= 0:
                        raise ValueError('轮廓拓扑无效')
                    status = ('disjoint' if not prepared.intersects(source) else
                              'touches' if target.touches(source) else 'intersects')
                    area = 0.
                    if status=='intersects':
                        area = linear_area if source.covers(target) else _linear_area(target.intersection(source))
                        if not 0 < area <= linear_area*(1+1e-8):
                            raise ValueError("相交面积超出可靠数值范围")
                    relation.update(status=status,overlap_m2=min(area,linear_area),
                                    coverage_percent=100. if area>=linear_area else 100*area/linear_area)
                    output.update(footprint=outline, footprint_status='source_outline_unverified')
            except (ValueError, TypeError) as exc:
                relation['detail'] = str(exc)[:250]
            except Exception:
                relation['detail'] = '几何运算失败，未认定相交或不相交'
        if audit.get("status") == "estimated":
            output["footprint_status"] = "estimated"
            relation.update(estimated=True, detail=relation.get("detail") or audit["reason"])
        elif audit.get("status") == "recovered":
            output["footprint_status"] = "recovered"
        counts[relation['status']] += 1
        output['region_relation'] = relation
        result.append(output)
    return result, {'checked_at': now(), 'method': method, 'region_geometry_sha256': digest,
                    'counts': counts, 'vertices_checked': used, 'max_vertices': max_vertices,
                    'max_seconds': max_seconds, 'versions': versions,
                    'notice': notice,
                    **(polar.describe() if polar else {'study_area_m2':linear_area} if linear_area else {})}


def matches(item, kind):
    if kind.startswith("footprint_"):
        if kind == "footprint_pending":
            return not preview_outline(item)
        audit = item.get("footprint_audit") or {}
        return audit.get("status") == "estimated" and bool(preview_outline(item))
    status = (item.get('region_relation') or {}).get('status', 'not_checked')
    return kind == 'all' or (kind == 'intersects' and status in ('intersects', 'touches')) or kind == status
