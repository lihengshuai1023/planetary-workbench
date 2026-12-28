"""导入显式声明坐标语义的月球 Polygon / MultiPolygon，保留空洞。"""

from .domain import MOON_CRS, ValidationError, validate_region


# 文件的主几何仍是月球经纬度，极区矩形另外保留原始米制边界。
POLAR_PARAMETERS = {"projection": "polar_stereographic", "units": "m",
                    "central_meridian": 0, "scale_factor": 1, "radius_m": MOON_CRS["radius_m"]}


def _import_native(properties, geometry, kind):
    from .complex_regions import geometry_parts
    from .shapefiles import geometry_hash

    definition = properties[kind]
    if properties.get("coordinate_system") != MOON_CRS or not isinstance(definition, dict):
        raise ValidationError("缺少工作台区域定义或坐标系不符")
    if kind in ("wide_rectangle","pwb_rectangle"):
        from .meridian_regions import wide_polar_rectangle
        region=validate_region({"kind":"rectangle","bounds":definition,
                                "source":"import_geojson_explicit_crs","source_coordinate_system":MOON_CRS})
        if region.get("wraps") or wide_polar_rectangle(region)!=(kind=="wide_rectangle") or (
                kind=="pwb_rectangle" and region["bounds"]["east"]-region["bounds"]["west"]>180):
            raise ValidationError("经纬矩形范围与标记不符")
    elif kind=="wrapped_region":
        if (definition.get("kind") not in ("polygon","multipolygon","rectangle")
                or set(definition)!={"kind","bounds" if definition["kind"]=="rectangle" else "parts"}):
            raise ValidationError("跨缝区域缺少原始定义")
        region=validate_region(definition | {"source":"import_geojson_explicit_crs","source_coordinate_system":MOON_CRS})
        if not region.get("wraps"):
            raise ValidationError("跨缝区域原始定义与标记不符")
    else:
        key="extent" if kind=="polar_rectangle" else "parts"
        if (set(definition) != POLAR_PARAMETERS.keys() | {"pole", key}
                or any(definition[k] != value or isinstance(definition[k], bool) for k, value in POLAR_PARAMETERS.items())):
            raise ValidationError("缺少明确的月球极地立体投影参数，或与工作台坐标定义不符")
        region = validate_region({"kind":kind, "pole":definition["pole"], key:definition[key],
                                  "source":"import_geojson_explicit_crs", "source_coordinate_system":MOON_CRS})
    # 浏览器上传可能将 180.0 序列化为 180。按数值逐点比较，用重建的规范几何核验摘要。
    if (geometry != region["geometry"]
            or any(isinstance(v,bool) for part in geometry_parts(geometry) for ring in [part["vertices"],*part["holes"]] for p in ring for v in p)
            or properties.get("geometry_sha256") != geometry_hash(region["geometry"])):
        raise ValidationError("原始区域与文件经纬度边界或摘要不一致，请核对文件")
    return region


def import_geojson(document, coordinate_system):
    if not isinstance(coordinate_system, dict):
        raise ValidationError("请明确指定月球坐标定义；不能默认为地球 WGS84")
    source_crs = dict(coordinate_system)
    expected = dict(MOON_CRS)
    longitude_range = source_crs.get("longitude_range")
    if longitude_range not in ([-180,180],[0,360]):
        raise ValidationError("只支持 −180…180 或 0…360 的东经月球地理坐标")
    expected["longitude_range"] = longitude_range
    if source_crs != expected:
        raise ValidationError("目前仅支持半径 1737400 m 的月球、行星中心纬度、东经、角度坐标")
    if not isinstance(document, dict):
        raise ValidationError("文件必须是 GeoJSON 形状的对象")
    def check_crs(obj):
        if isinstance(obj,dict) and obj.get("crs"):
            name = str(obj["crs"]).lower()
            if any(s in name for s in ("4326","wgs","crs84","3857")):
                raise ValidationError("文件明确声明了地球坐标系，不能作为月球区域导入")
            raise ValidationError("文件含旧式 crs 声明；请先确认并转换为本程序支持的月球地理坐标")
    check_crs(document)
    if document.get("type") == "FeatureCollection":
        features = document.get("features")
        if not isinstance(features,list) or len(features) != 1:
            raise ValidationError("区域文件必须恰含一个多边形要素")
        document = features[0]
    if not isinstance(document,dict):
        raise ValidationError("要素必须为对象")
    check_crs(document)
    if document.get("type") == "Feature":
        properties=document.get("properties") or {}
        if not isinstance(properties,dict):
            raise ValidationError("要素属性必须为对象")
        embedded = properties.get("coordinate_system")
        if embedded is not None and embedded != source_crs:
            raise ValidationError("文件坐标元数据与所选定义不一致")
        document = document.get("geometry")
        models = properties.keys() & {"polar_rectangle","polar_polygon","wrapped_region","wide_rectangle"}
        if "pwb_rectangle" in properties and ("geometry_sha256" in properties or embedded is not None):
            models.add("pwb_rectangle")
        if len(models)>1:
            raise ValidationError("存在冲突的原始区域定义")
        if models:
            check_crs(document)
            return _import_native(properties, document, models.pop())
    check_crs(document)
    from .complex_regions import geometry_parts
    parts=geometry_parts(document)
    normalized=[]
    for part in parts:
        rings=[]
        for vertices in [part['vertices']]+part['holes']:
            if not isinstance(vertices,list):raise ValidationError("环坐标必须为列表")
            if longitude_range == [0,360]:
                import math
                points=[]
                for point in vertices:
                    if not isinstance(point,list) or len(point)!=2:raise ValidationError("每个顶点必须是 [经度, 纬度]")
                    x,y=point
                    if isinstance(x,bool) or not isinstance(x,(int,float)) or not math.isfinite(x) or not 0<=x<=360:raise ValidationError("来源经度应在 0…360°")
                    points.append([x if x<=180 else x-360,y])
                vertices=points
            rings.append(vertices)
        normalized.append({'vertices':rings[0],'holes':rings[1:]})
    return validate_region({"kind":"multipolygon","parts":normalized,"source":"import_geojson_explicit_crs",
                            "source_coordinate_system":source_crs})
