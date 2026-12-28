"""月球球体原生投影反算与边界采样；不进行跨天体/基准转换。"""
import hashlib
import json
import math

from .domain import ValidationError,MOON_CRS

SUPPORTED_METHODS={'Polar Stereographic (variant A)','Polar Stereographic (variant B)',
                   'Equidistant Cylindrical (Spherical)','Equidistant Cylindrical'}
EDGE_TOLERANCE_M=1.0
MAX_SEGMENT_M=10000.0
ROUNDTRIP_TOLERANCE_M=0.001


def _check_geographic(lon,lat):
    if not -180<=lon<=180 or not -90<=lat<=90:
        raise ValidationError("反算坐标超出月球经纬范围")
    if abs(lat)>89.999999999:
        raise ValidationError("普通投影 SHP 边界触及极点，请分区或使用工作台原生极区格式")


def _check_edge(a,b):
    if abs(a[0]-b[0])>180:
        raise ValidationError("普通投影 SHP 反算后跨经度接缝或环绕极点，请分区或使用工作台原生极区格式")


def transformers(crs):
    """同一批文件共享同一套投影定义，不随要素和分环重复创建。"""
    from pyproj import Transformer
    try:
        inverse=Transformer.from_crs(crs,crs.geodetic_crs,always_xy=True,allow_ballpark=False)
        forward=Transformer.from_crs(crs.geodetic_crs,crs,always_xy=True,allow_ballpark=False)
    except Exception as exc:raise ValidationError('无法建立月球原生投影反算：'+str(exc)) from exc
    return inverse,forward


def preview_vertices(rings,inverse):
    """预览只核对原始顶点，选定要素后再做完整边界加密和往返检查。"""
    try:
        geographic=[list(inverse.itransform(r,errcheck=True)) for r in rings]
    except Exception as exc:
        raise ValidationError("顶点超出投影有效范围") from exc
    for ring in geographic:
        for a,b in zip(ring,ring[1:]):
            _check_geographic(*a)
            _check_edge(a,b)


def convert_ring(points,crs,*,transforms=None):
    from pyproj import __version__,proj_version_str
    inverse,forward=transforms or transformers(crs)
    if not all(len(p)==2 and all(math.isfinite(v) for v in p) for p in points):raise ValidationError('投影坐标含非有限值')
    max_roundtrip=0.0;max_edge=0.0;calls=0;cache={};output=[]

    def geographic(point):
        nonlocal max_roundtrip,calls
        key=tuple(point)
        if key in cache:return cache[key]
        calls+=1
        if calls>16384:raise ValidationError('投影边界采样达到计算上限，请缩小区域')
        try:
            lon,lat=inverse.transform(*point,errcheck=True)
            x,y=forward.transform(lon,lat,errcheck=True)
        except Exception as exc:raise ValidationError('顶点超出投影有效范围：'+str(exc)) from exc
        _check_geographic(lon,lat)
        if not all(math.isfinite(v) for v in (x,y)):
            raise ValidationError('回投影坐标不是有限数值')
        error=math.hypot(x-point[0],y-point[1]);max_roundtrip=max(max_roundtrip,error)
        if error>ROUNDTRIP_TOLERANCE_M:raise ValidationError('投影坐标往返误差超过 1 mm，未载入区域')
        cache[key]=[lon,lat];return cache[key]

    def append(point):
        if len(output)>=2048:raise ValidationError('转换后的边界超过 2048 个顶点，请分区；不会自动简化或丢弃边界')
        output.append(point)

    def segment(a,b,ga,gb,depth=0):
        nonlocal max_edge
        _check_edge(ga,gb)
        worst=0.0;middle=None;gm=None
        for t in (.25,.5,.75):
            point=[a[i]+(b[i]-a[i])*t for i in (0,1)];actual=geographic(point)
            if abs(actual[0]-ga[0])>180 or abs(actual[0]-gb[0])>180:raise ValidationError('投影边界穿过经度接缝，当前不支持')
            interpolated=[ga[i]+(gb[i]-ga[i])*t for i in (0,1)]
            try:xy=forward.transform(*interpolated,errcheck=True)
            except Exception as exc:raise ValidationError('边界插值无法回投影') from exc
            error=math.hypot(xy[0]-point[0],xy[1]-point[1])
            if not math.isfinite(error):raise ValidationError('边界插值出现非有限误差')
            worst=max(worst,error)
            if t==.5:middle,gm=point,actual
        if worst>EDGE_TOLERANCE_M or math.dist(a,b)>MAX_SEGMENT_M:
            if depth>=20:raise ValidationError('边界加密未收敛，请缩小或拆分区域')
            segment(a,middle,ga,gm,depth+1);segment(middle,b,gm,gb,depth+1)
        else:max_edge=max(max_edge,worst);append(ga)

    for a,b in zip(points,points[1:]):segment(a,b,geographic(a),geographic(b))
    output.append(output[0])
    record={'method':crs.coordinate_operation.method_name,'library':'pyproj','library_version':__version__,
            'proj_version':proj_version_str,'operation':inverse.definition,'target_coordinate_system':dict(MOON_CRS),
            'roundtrip_tolerance_m':ROUNDTRIP_TOLERANCE_M,'max_roundtrip_error_m':max_roundtrip,
            'edge_tolerance_m':EDGE_TOLERANCE_M,'max_sampled_edge_error_m':max_edge,'max_segment_m':MAX_SEGMENT_M,
            'input_vertices':len(points)-1,'output_vertices':len(output)-1,
            'input_geometry_sha256':hashlib.sha256(json.dumps(points,separators=(',',':'),allow_nan=False).encode()).hexdigest(),
            'edge_model':'source_xy_straight_to_lonlat_piecewise_linear',
            'notice':'误差仅为投影数值往返和边界采样检查，不代表测图或独立定位精度。'}
    return output,record


def validate_conversion_record(value):
    import re
    keys={'method','library','library_version','proj_version','operation','target_coordinate_system',
          'roundtrip_tolerance_m','max_roundtrip_error_m','edge_tolerance_m','max_sampled_edge_error_m','max_segment_m',
          'input_vertices','output_vertices','input_geometry_sha256','edge_model','notice'}
    if not isinstance(value,dict) or set(value)!=keys or not isinstance(value['method'],str) or value['method'] not in SUPPORTED_METHODS or value['target_coordinate_system']!=MOON_CRS:
        raise ValidationError('投影转换来源记录无效')
    for key in ('library','library_version','proj_version','operation','edge_model','notice'):
        if not isinstance(value[key],str) or len(value[key])>2048:raise ValidationError('投影转换说明无效')
    for key in ('input_vertices','output_vertices'):
        if type(value[key]) is not int or not 3<=value[key]<=2048:raise ValidationError('投影转换顶点数无效')
    for key in ('roundtrip_tolerance_m','max_roundtrip_error_m','edge_tolerance_m','max_sampled_edge_error_m','max_segment_m'):
        if type(value[key]) not in (int,float) or not math.isfinite(value[key]) or value[key]<0:raise ValidationError('投影转换误差记录无效')
    if not isinstance(value['input_geometry_sha256'],str) or not re.fullmatch('[0-9a-f]{64}',value['input_geometry_sha256']):raise ValidationError('投影来源几何摘要无效')
