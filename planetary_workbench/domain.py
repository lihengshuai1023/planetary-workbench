"""可供桌面端和未来远程端共用的领域约束。"""

import math

MOON_CRS = {"body": "Moon", "radius_m": 1737400,
            "latitude_type": "planetocentric", "longitude_direction": "east",
            "longitude_range": [-180, 180], "projection": "equirectangular", "units": "degree"}
MOON_PROJECTED_INPUT = {"body":"Moon","radius_m":1737400,"projection":"from_prj",
                        "units":"m","xy_convention":"easting_northing"}

GOALS = {
    "catalog": "数据筛选与清单",
    "reference_ortho": "参考地形正射",
    "stereo_dem": "立体 DEM",
    "dom": "基于指定 DEM 的 DOM",
}


class ValidationError(ValueError):
    pass


class ConflictError(ValueError):
    pass


class ProductionBusyError(ConflictError):
    """The production slot was occupied before any run was created."""


def validate_task(payload):
    if not isinstance(payload, dict):
        raise ValidationError("任务必须是对象")
    if set(payload) - {"name", "goal", "notes", "reference_dem"}:
        raise ValidationError("包含不支持的任务字段")
    name = payload.get("name", "")
    notes = payload.get("notes", "")
    goal = payload.get("goal", "catalog")
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 100:
        raise ValidationError("任务名称应为 1–100 个字符")
    if not isinstance(notes, str) or len(notes) > 4000:
        raise ValidationError("备注应不超过 4000 个字符")
    if not isinstance(goal, str) or goal not in GOALS:
        raise ValidationError("不支持的生产目标")
    reference=payload.get('reference_dem')
    if reference is not None:
        if not isinstance(reference,dict) or set(reference)!={'product_id','height_units','height_reference'} or not isinstance(reference['product_id'],str) or not 1<=len(reference['product_id'])<=128:
            raise ValidationError('参考地形配置无效')
        if (reference['height_units'],reference['height_reference']) not in (('unknown','unknown'),('m','sphere_1737400')):
            raise ValidationError('需明确参考地形为米制、相对 1737400 m 月球球体的高程，或标为未知')
    return {"name": name.strip(), "goal": goal, "notes": notes,"reference_dem":reference}


def rectangle(payload):
    """首版仅接收明确坐标约定的矩形，不推测外部文件 CRS。"""
    if not isinstance(payload, dict) or set(payload) != {"west", "east", "south", "north"}:
        raise ValidationError("需要 west、east、south、north 四项坐标")
    coords = {}
    for key, value in payload.items():
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValidationError("坐标必须为有限数字")
        coords[key] = float(value)
    w, e, s, n = (coords[k] for k in ("west", "east", "south", "north"))
    if not (-180 <= w <= 180 and -180 <= e <= 180 and -90 <= s <= 90 and -90 <= n <= 90):
        raise ValidationError("经度范围为 −180…180°，纬度范围为 −90…90°")
    if w >= e:
        raise ValidationError("西界必须小于东界；本版尚不支持跨经度接缝的区域")
    if s >= n:
        raise ValidationError("南界必须小于北界")
    return {
        "purpose": "study",
        "bounds": coords,
        "coordinate_system": dict(MOON_CRS),
        # 这是应用内部的月球几何，不声明为 RFC 7946 / WGS84 GeoJSON。
        "geometry": {"type": "Polygon", "coordinates": [[[w, s], [e, s], [e, n], [w, n], [w, s]]]},
        "source": "manual_coordinates",
    }


def polygon(vertices, source="manual_vertices", source_crs=None):
    """验证单环多边形；明确拒绝当前尚不支持的接缝与环极拓扑。"""
    if isinstance(vertices,list) and len(vertices)>513:
        from .complex_regions import complex_region
        return complex_region([{'vertices':vertices}],source,source_crs)
    if not isinstance(vertices, list) or not 3 <= len(vertices) <= 513:
        raise ValidationError("多边形需要 3–512 个顶点")
    points = []
    for point in vertices:
        if not isinstance(point, (list, tuple)) or len(point) != 2:
            raise ValidationError("每个顶点必须是 [经度, 纬度]")
        if any(isinstance(v, bool) or not isinstance(v, (float, int)) or not math.isfinite(v) for v in point):
            raise ValidationError("顶点坐标必须为有限数字")
        x, y = map(float, point)
        if not -180 <= x <= 180 or not -90 <= y <= 90:
            raise ValidationError("顶点超出月球经纬度范围")
        points.append([x, y])
    if points[0] == points[-1]:
        points.pop()
    if len(points)>512:
        from .complex_regions import complex_region
        return complex_region([{'vertices':points}],source,source_crs)
    if not 3 <= len(points) <= 512 or len(set(map(tuple, points))) != len(points):
        raise ValidationError("至少需要三个不同顶点，不能含重复顶点")
    edges = list(zip(points, points[1:] + points[:1]))
    if any(abs(a[0] - b[0]) > 180 for a, b in edges):
        raise ValidationError("当前多边形不支持跨 ±180° 接缝或环绕极点；请分区处理")
    def cross(a, b, c):
        return (b[0]-a[0])*(c[1]-a[1])-(b[1]-a[1])*(c[0]-a[0])
    def intersects(a, b, c, d):
        p, q, r, s = cross(a,b,c), cross(a,b,d), cross(c,d,a), cross(c,d,b)
        if p*q < 0 and r*s < 0:
            return True
        def on(a,b,c):
            return abs(cross(a,b,c)) < 1e-12 and min(a[0],b[0]) <= c[0] <= max(a[0],b[0]) and min(a[1],b[1]) <= c[1] <= max(a[1],b[1])
        return on(a,b,c) or on(a,b,d) or on(c,d,a) or on(c,d,b)
    for i, (a,b) in enumerate(edges):
        for j in range(i+1,len(edges)):
            if j == i+1 or (i == 0 and j == len(edges)-1):
                continue
            if intersects(a,b,*edges[j]):
                raise ValidationError("多边形存在自相交或非相邻边接触")
    if abs(sum(a[0]*b[1]-b[0]*a[1] for a,b in edges)) < 1e-12:
        raise ValidationError("多边形面积为零")
    xs, ys = zip(*points)
    result = {"purpose":"study", "kind":"polygon", "coordinate_system":dict(MOON_CRS),
              "geometry":{"type":"Polygon", "coordinates":[points+[points[0]]]},
              "bounds":{"west":min(xs),"east":max(xs),"south":min(ys),"north":max(ys)},
              "source":source}
    if source_crs is not None:
        result["source_coordinate_system"] = source_crs
    return result


def validate_region(payload):
    if payload is None:
        return None
    if not isinstance(payload, dict):
        raise ValidationError("无效的区域配置")
    from .meridian_regions import POLAR_KINDS, polar_polygon, special_polygon, wrapped_rectangle
    if payload.get("kind") in ("rectangle","polygon","multipolygon",*POLAR_KINDS):
        source_crs=payload.get("source_coordinate_system")
        if source_crs is not None and source_crs not in (MOON_CRS, MOON_CRS | {"longitude_range":[0,360]},MOON_PROJECTED_INPUT):
            raise ValidationError("不支持的来源坐标约定")
        polar = payload["kind"] in POLAR_KINDS
        box=payload["kind"]=="rectangle"
        source=payload.get("source","map_edit" if polar else "manual_coordinates" if box else "manual_vertices")
        if source not in ("manual_vertices","map_edit","import_geojson_explicit_crs","import_shapefile_explicit_crs","edited_import") and not (box and source=="manual_coordinates"):
            raise ValidationError("不支持的区域来源")
        if box:
            region=wrapped_rectangle(payload.get("bounds"))
        elif payload["kind"]=="polar_rectangle":
            from .polar_rectangle import rectangle as polar_rectangle
            region = polar_rectangle(payload.get("pole"), payload.get("extent"))
        elif polar:
            region = polar_polygon(payload.get("pole"), payload.get("parts"))
        else:
            from .complex_regions import complex_region, geometry_parts
            if "vertices" in payload:
                parts=[{"vertices":payload["vertices"],"holes":payload.get("holes",[])}]
            elif "parts" in payload:
                parts=payload["parts"]
            else:
                parts=geometry_parts(payload.get("geometry"))
            region=special_polygon(parts)
            if region is None:
                region=(polygon(parts[0]["vertices"]) if len(parts)==1 and not parts[0].get("holes")
                        else complex_region(parts))
        region["source"] = source
        if source_crs is not None:
            region["source_coordinate_system"] = source_crs
        if payload.get('import_provenance') is not None:
            region['import_provenance']=validate_import_provenance(payload['import_provenance'],region['geometry'])
        if source_crs==MOON_PROJECTED_INPUT and 'conversion' not in region.get('import_provenance',{}):
            raise ValidationError('投影来源缺少转换记录')
        return region
    raise ValidationError("不支持的区域类型")


def validate_import_provenance(value,geometry):
    import json
    import re
    from .shapefiles import geometry_hash
    expected={'format','prj_wkt','crs_name','feature_index','attributes','components','geometry_sha256','reader_version','xy_convention','geometry_edited'}
    if not isinstance(value,dict) or set(value)-{'conversion','normalization'}!=expected or value['format']!='shapefile' or value['xy_convention'] not in ('longitude_latitude','easting_northing'):
        raise ValidationError('无效的区域导入来源记录')
    for key,limit in [('prj_wkt',8192),('crs_name',1024),('reader_version',32)]:
        if not isinstance(value[key],str) or len(value[key])>limit:raise ValidationError('区域来源文本超限')
    if type(value['feature_index']) is not int or not 0<=value['feature_index']<100:raise ValidationError('无效的来源要素编号')
    if not isinstance(value['geometry_sha256'],str) or not re.fullmatch('[0-9a-f]{64}',value['geometry_sha256']):raise ValidationError('无效的导入几何摘要')
    attrs=value['attributes']
    if not isinstance(attrs,dict) or len(attrs)>8 or any(not isinstance(k,str) or len(k)>64 or not isinstance(v,str) or len(v)>128 for k,v in attrs.items()):raise ValidationError('区域属性摘要超限')
    components=value['components']
    if not isinstance(components,list) or not 4<=len(components)<=5:raise ValidationError('无效的区域组件记录')
    for item in components:
        if not isinstance(item,dict) or set(item)!={'name','bytes','sha256'} or not isinstance(item['name'],str) or len(item['name'])>240 or type(item['bytes']) is not int or not 0<=item['bytes']<=2*1024**2 or not isinstance(item['sha256'],str) or not re.fullmatch('[0-9a-f]{64}',item['sha256']):
            raise ValidationError('区域组件来源记录无效')
    if value['xy_convention']=='easting_northing' and 'conversion' not in value:raise ValidationError('缺少投影转换记录')
    if 'conversion' in value:
        from .projected_regions import validate_conversion_record
        validate_conversion_record(value['conversion'])
    if 'normalization' in value:
        record=value['normalization']
        if not isinstance(record,dict) or set(record)!={'removed_zero_length_vertices'} or type(record['removed_zero_length_vertices']) is not int or not 0<=record['removed_zero_length_vertices']<=4096:raise ValidationError('区域坐标规范化记录无效')
    if len(json.dumps(value,ensure_ascii=False))>16384:raise ValidationError('区域来源记录超过 16 KiB')
    return value|{'geometry_edited':value['geometry_sha256']!=geometry_hash(geometry)}
