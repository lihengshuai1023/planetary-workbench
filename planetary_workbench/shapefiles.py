"""小型月球经纬 Shapefile 导入；只处理上传字节，不解压到磁盘。"""
import base64
import binascii
import hashlib
import io
import json
import math
import re
import struct
import zipfile
from pathlib import PurePosixPath

from .domain import ValidationError, MOON_CRS,MOON_PROJECTED_INPUT,validate_region
from .importers import import_geojson
from .projected_regions import SUPPORTED_METHODS,ROUNDTRIP_TOLERANCE_M,convert_ring,preview_vertices,transformers
from .complex_regions import checked_shape,group_shapefile_rings,MAX_VERTICES,MAX_RINGS

MAX_TOTAL=4*1024**2
MAX_FILE=2*1024**2
EXTENSIONS={'.shp','.shx','.dbf','.prj','.cpg'}
POLAR_SHAPE_KIND='polar_rectangle_v1'
POLAR_POLYGON_KIND='polar_polygon_v1'
WRAPPED_RECT='wrapped_rectangle_v1'
WRAPPED_POLY='wrapped_polygon_v1'
WIDE_RECT='wide_rectangle_v1'
GEOGRAPHIC_RECT='geographic_rectangle_v1'
GEOGRAPHIC_POLY='geographic_polygon_v1'
NATIVE_KINDS=(POLAR_SHAPE_KIND,POLAR_POLYGON_KIND,WRAPPED_RECT,WRAPPED_POLY,WIDE_RECT,GEOGRAPHIC_RECT,GEOGRAPHIC_POLY)


def dependencies():
    try:
        import shapefile
        from pyproj import CRS
    except ImportError as exc:
        raise ValidationError('SHP 依赖尚未准备；请运行 /usr/bin/python3 scripts/setup_regions.py，再用启动器重开工作台') from exc
    return shapefile,CRS


def unpack_files(files):
    if not isinstance(files,list) or not 1<=len(files)<=5:raise ValidationError('请选择一个 ZIP，或同名 SHP/SHX/DBF/PRJ 和可选 CPG')
    raw=[];total=0
    for item in files:
        if not isinstance(item,dict) or set(item)!={'name','data'} or not isinstance(item['name'],str) or not isinstance(item['data'],str):raise ValidationError('无效的区域文件上传')
        if len(item['data'])>MAX_TOTAL*4//3+4:raise ValidationError('区域上传超过 4 MiB')
        try:data=base64.b64decode(item['data'],validate=True)
        except (ValueError,binascii.Error):raise ValidationError('区域文件编码无效')
        total+=len(data)
        if total>MAX_TOTAL:raise ValidationError('区域上传超过 4 MiB')
        raw.append((item['name'],data))
    if len(raw)==1 and raw[0][0].lower().endswith('.zip'):
        try:
            with zipfile.ZipFile(io.BytesIO(raw[0][1])) as archive:
                entries=[entry for entry in archive.infolist() if not entry.is_dir()]
                if not 1<=len(entries)<=5:raise ValidationError('ZIP 必须仅含一套 SHP 配套文件，最多 5 个文件')
                if any(entry.flag_bits&1 or entry.file_size>MAX_FILE for entry in entries) or sum(e.file_size for e in entries)>MAX_TOTAL:
                    raise ValidationError('ZIP 加密或解压体积超过限制')
                raw=[(entry.filename,archive.read(entry)) for entry in entries]
        except (zipfile.BadZipFile,RuntimeError,NotImplementedError,OSError) as exc:raise ValidationError('ZIP 无效或不支持：'+str(exc)) from exc
    result={};stem=None
    for name,data in raw:
        path=PurePosixPath(name)
        if len(name)>240 or path.is_absolute() or '..' in path.parts or '\\' in name or '\x00' in name:raise ValidationError('区域文件名含无效路径')
        ext=path.suffix.lower()
        if ext not in EXTENSIONS or ext in result:raise ValidationError('仅允许一套不重复的 SHP/SHX/DBF/PRJ/CPG 文件')
        key=(path.parent,path.stem.casefold())
        if stem is not None and key!=stem:raise ValidationError('所有配套文件必须同目录、同名')
        stem=key
        if len(data)>MAX_FILE:raise ValidationError('单个区域组件超过 2 MiB')
        result[ext]=(name,data)
    missing={'.shp','.shx','.dbf','.prj'}-result.keys()
    if missing:raise ValidationError('缺少 SHP 配套文件：'+', '.join(sorted(missing)))
    return result


def validate_crs(prj,CRS):
    if len(prj)>8192:raise ValidationError('PRJ 超过 8 KiB')
    try:wkt=prj.decode('utf-8-sig');crs=CRS.from_wkt(wkt)
    except Exception as exc:raise ValidationError('PRJ 不是可识别的 UTF-8 WKT 坐标定义') from exc
    if not (crs.is_geographic or crs.is_projected) or crs.is_bound or crs.is_compound:
        raise ValidationError('仅支持二维月球地理或原生投影坐标，不支持绑定和复合坐标')
    if not all(math.isclose(r,1737400,abs_tol=1e-6,rel_tol=0) for r in (crs.ellipsoid.semi_major_metre,crs.ellipsoid.semi_minor_metre)):
        raise ValidationError('PRJ 不是半径 1737400 m 的月球球体，不能套用地球或其他椭球')
    base=crs.geodetic_crs
    names=' '.join(str(v) for v in (base.name,getattr(base.datum,'name',''),base.ellipsoid.name))
    if not re.search(r'(^|[^a-z])moon([^a-z]|$)',names,re.I):raise ValidationError('PRJ 未明确标识 Moon，不能仅凭坐标数值猜测天体')
    if len(base.axis_info)!=2 or {axis.direction.lower() for axis in base.axis_info}!={'east','north'} or any(not math.isclose(axis.unit_conversion_factor,math.pi/180,abs_tol=1e-12,rel_tol=0) for axis in base.axis_info):
        raise ValidationError('底层地理坐标必须为二维东经/北纬角度单位')
    if not math.isclose(crs.prime_meridian.longitude,0,abs_tol=1e-12):raise ValidationError('当前不支持非零本初子午线')
    if crs.is_projected:
        if len(crs.axis_info)!=2 or any(not math.isclose(axis.unit_conversion_factor,1,abs_tol=1e-12,rel_tol=0) for axis in crs.axis_info):raise ValidationError('投影坐标目前只支持米单位的二维 X/Y')
        if crs.coordinate_operation.method_name not in SUPPORTED_METHODS:raise ValidationError('当前仅支持月球极地立体投影 A/B 和球体等距圆柱投影')
        if crs.coordinate_operation.method_name=='Polar Stereographic (variant A)':
            params=crs.coordinate_operation.to_json_dict()['parameters']
            origins=[p['value'] for p in params if p.get('id',{}).get('code')==8801]
            if len(origins)!=1 or not math.isclose(abs(origins[0]),90,abs_tol=1e-10):raise ValidationError('极地立体投影 A 的纬度原点必须为南极或北极')
    return wkt,crs


def validate_binary(shp,shx,dbf):
    for data in (shp,shx):
        if len(data)<100 or struct.unpack_from('>i',data)[0]!=9994 or struct.unpack_from('>i',data,24)[0]*2!=len(data) or struct.unpack_from('<ii',data,28)!=(1000,5):
            raise ValidationError('SHP/SHX 头部无效，当前仅支持二维 Polygon（类型 5）')
    records=[];position=100
    while position<len(shp):
        if len(records)>=100 or position+12>len(shp):raise ValidationError('最多支持 100 个区域要素，或记录被截断')
        number,words=struct.unpack_from('>ii',shp,position);size=words*2;start=position+8
        if number!=len(records)+1 or size<4 or start+size>len(shp):raise ValidationError('SHP 记录编号、长度或边界无效')
        kind=struct.unpack_from('<i',shp,start)[0];parts=points=0
        if kind==5:
            if size<44:raise ValidationError('Polygon 记录被截断')
            parts,points=struct.unpack_from('<ii',shp,start+36)
            if not 1<=parts<=512 or points<4 or 44+parts*4+points*16!=size:raise ValidationError('Polygon 点数/分环数与记录长度不符或分环超过限制')
            offsets=struct.unpack_from('<'+'i'*parts,shp,start+44)
            if offsets[0]!=0 or any(a>=b for a,b in zip(offsets,offsets[1:])) or offsets[-1]>=points:raise ValidationError('Polygon 分环索引无效')
        elif kind!=0 or size!=4:raise ValidationError('当前仅支持 Polygon 或空要素')
        records.append({'offset':position//2,'words':words,'parts':parts,'points':points,'null':kind==0})
        position=start+size
    if not records or len(shx)!=100+8*len(records):raise ValidationError('SHX 要素数量与 SHP 不一致')
    for i,record in enumerate(records):
        if struct.unpack_from('>ii',shx,100+i*8)!=(record['offset'],record['words']):raise ValidationError('SHX 偏移/长度与 SHP 不一致')
    if len(dbf)<33:raise ValidationError('DBF 头部不完整')
    count=struct.unpack_from('<I',dbf,4)[0];header,length=struct.unpack_from('<HH',dbf,8)
    if count!=len(records) or not 33<=header<=2081 or (header-33)%32 or length<1 or header+length*count>len(dbf):raise ValidationError('DBF 字段、记录数或长度与 SHP 不一致')
    if dbf[header-1]!=13 or 1+sum(dbf[48:header-1:32])!=length:
        raise ValidationError('DBF 字段宽度与记录长度不一致，请核对属性文件')
    return records


def open_upload(files):
    shapefile,CRS=dependencies();components=unpack_files(files)
    wkt,crs=validate_crs(components['.prj'][1],CRS)
    records=validate_binary(*(components[ext][1] for ext in ('.shp','.shx','.dbf')))
    encoding='utf-8'
    if '.cpg' in components:
        if len(components['.cpg'][1])>64:raise ValidationError('CPG 编码声明超过 64 字节')
        try:code=components['.cpg'][1].decode('utf-8-sig').strip().lower().replace('_','-')
        except UnicodeError:raise ValidationError('CPG 编码声明无效')
        encoding={'utf-8':'utf-8','utf8':'utf-8','65001':'utf-8','cp65001':'utf-8',
                  'gbk':'gbk','936':'gbk','cp936':'gbk','windows-936':'gbk','gb18030':'gb18030',
                  '1252':'cp1252','cp1252':'cp1252','windows-1252':'cp1252','ascii':'ascii'}.get(code)
        if not encoding:raise ValidationError('暂不支持此 CPG，请转换为 UTF-8 或 GB18030')
    try:
        reader=shapefile.Reader(**{ext[1:]:io.BytesIO(components[ext][1]) for ext in ('.shp','.shx','.dbf')},encoding=encoding)
        return reader,components,records,wkt,crs.name,shapefile.__version__,crs
    except Exception as exc:raise ValidationError('无法读取 Shapefile：'+str(exc)) from exc


def attributes(reader,index):
    try:record=reader.record(index)
    except Exception as exc:raise ValidationError(f'要素 {index+1} 的 DBF 属性读取失败，请核对 CPG 编码和字段') from exc
    if record is None:return None
    fields=record.as_dict()
    # GIS 可能在导出字段前插入属性。保留预览上限，但不能截掉工作台的边界定义。
    names=list(fields)
    if fields.get("PW_KIND") in NATIVE_KINDS and len(names)>8:
        names.sort(key=lambda k:k not in ("PW_KIND","GEOM_SHA","PW_POLE"))
    return {str(key)[:64]:str(fields[key])[:128] for key in names[:8]}


def _topology_rings(rings):
    """在实际连边的平面判断包含关系，原始经纬值和顶点顺序仍用于导入。"""
    lo=min(x for r in rings for x,y in r)
    hi=max(x for r in rings for x,y in r)
    if lo < -180 or hi > 360 or lo<0 and hi>180 or any(abs(y)>90 for r in rings for x,y in r):
        raise ValidationError("经纬坐标超出同一套 −180…180° 或 0…360° 东经、−90…90° 纬度范围")
    if hi-lo<=180:
        return rings
    turns=[[int(b[0]-a[0]<-180)-int(b[0]-a[0]>180) for a,b in zip(r,r[1:])] for r in rings]
    if not any(any(t) for t in turns):
        return rings
    if any(sum(t) for t in turns):
        from .production_grid import polar_projection
        ys=[y for r in rings for x,y in r]
        if min(ys)<=0<=max(ys):
            raise ValidationError("环极区域须完全位于同一半球")
        project=polar_projection("north" if min(ys)>0 else "south")[3]
        return [[project(x-360 if x>180 else x,y) for x,y in r] for r in rings]
    # 有符号经度跨 ±180° 时展开到正经度，0…360° 跨零时则反向展开。
    if lo<0:
        return [[[x+360 if x<0 else x,y] for x,y in r] for r in rings]
    return [[[x-360 if x>180 else x,y] for x,y in r] for r in rings]


def _shape_parts(raw_rings,crs,*,preview=False):
    rings=[];removed=0
    for original in raw_rings:
        ring=[]
        for point in original:
            if not all(math.isfinite(v) for v in point):
                raise ValidationError("区域坐标必须为有限数字")
            if not ring or point!=ring[-1]:ring.append(point)
            else:removed+=1
        if len(ring)<4 or ring[0]!=ring[-1]:
            raise ValidationError("SHP 多边形环需要三个不同顶点并闭合")
        rings.append(ring)
    if len(rings)==1 and not preview:
        return [{"vertices":rings[0],"holes":[]}],removed
    plane=rings if crs.is_projected else _topology_rings(rings)
    if len(plane)==1:
        # 普通单环仍可以在没有可选复杂拓扑库的环境中导入。
        try:
            from shapely.geometry import Polygon
        except ImportError:
            return [{"vertices":rings[0],"holes":[]}],removed
        obj=Polygon(plane[0])
        if not obj.is_valid or obj.area==0:
            raise ValidationError("多边形存在自相交或面积为零")
        return [{"vertices":rings[0],"holes":[]}],removed
    parts=group_shapefile_rings(plane)
    if preview:
        checked_shape(parts)
    if plane is not rings:
        source={id(r):original for r,original in zip(plane,rings)}
        parts=[{"vertices":source[id(p["vertices"])],"holes":[source[id(h)] for h in p["holes"]]} for p in parts]
    return parts,removed


def _polar_rectangle(rings, attrs, crs):
    """只识别本软件按原始米制四角导出的矩形，不猜测普通投影 SHP 的边界语义。"""
    from pyproj import CRS
    from .production_grid import polar_projection

    pole = attrs.get('PW_POLE')
    if pole not in ('north', 'south') or not crs.equals(CRS.from_wkt(polar_projection(pole)[2])):
        raise ValidationError('极区矩形的 PRJ 与标记的月球极地立体投影不一致')
    if len(rings) != 1 or len(rings[0]) != 5 or rings[0][0] != rings[0][-1]:
        raise ValidationError('工作台极区矩形必须恰含四个角点并闭合')
    ring = rings[0]
    if (not all(math.isfinite(v) for point in ring for v in point)
            or len(set(map(tuple, ring))) != 4
            or any(a[0] != b[0] and a[1] != b[1] for a, b in zip(ring, ring[1:]))):
        raise ValidationError('极区矩形需要四个不同的角点，且边界必须与投影坐标轴平行')
    xs, ys = zip(*ring)
    region = validate_region({'kind': 'polar_rectangle', 'pole': pole,
                              'extent': [min(xs), min(ys), max(xs), max(ys)]})
    if attrs.get('GEOM_SHA') != geometry_hash(region['geometry']):
        raise ValidationError('极区矩形与导出时的边界摘要不一致，请核对 SHP 配套文件')
    return region


def _geographic_rectangle(rings,kind):
    """按标记还原经纬矩形，避免把长弧误读为跨缝的短弧。"""
    from .meridian_regions import wide_polar_rectangle
    def bounds(ring):
        if (len(ring)!=5 or ring[0]!=ring[-1] or len(set(map(tuple,ring)))!=4
                or any(a[0]!=b[0] and a[1]!=b[1] for a,b in zip(ring,ring[1:]))):
            raise ValidationError("经纬矩形须有四个不同的角点并沿经纬线闭合")
        xs,ys=zip(*ring)
        return min(xs),max(xs),min(ys),max(ys)

    source=dict(MOON_CRS)
    if kind==WRAPPED_RECT:
        # 旧版将东界加 360° 后直接写入同一个环，宽扇区可超出 0…360°。
        if len(rings)!=1:
            raise ValidationError("跨缝矩形应只有一个展开的环")
        west,east,south,north=bounds(rings[0])
        if not west<180<east or east-west>=360:
            raise ValidationError("跨缝矩形边界不符合声明")
        if west>=0 and east<=360:
            source["longitude_range"]=[0,360]
        east-=360
    elif len(rings)==1:
        west,east,south,north=bounds(rings[0])
        if kind==GEOGRAPHIC_RECT and east-west>180:
            raise ValidationError("普通经纬矩形的跨度与标记不符")
    elif kind==GEOGRAPHIC_RECT:
        raise ValidationError("普通经纬矩形应只有一个环")
    elif len(rings)==2:
        left,right=sorted(map(bounds,rings))
        if left[0]!=-180 or right[1]!=180 or left[2:]!=right[2:] or left[1]>=right[0]:
            raise ValidationError("高纬矩形的两部分须在 ±180° 接缝相连，南北界相同")
        west,east,south,north=right[0],left[1],left[2],left[3]
    else:
        raise ValidationError("高纬矩形最多可有两个跨缝部分")
    region=validate_region({"kind":"rectangle","bounds":dict(west=west,east=east,south=south,north=north)})
    if kind==WIDE_RECT and not wide_polar_rectangle(region):
        raise ValidationError("高纬矩形范围与标记不符")
    return region|{"source_coordinate_system":source}


def _native_region(rings, attrs, crs):
    from pyproj import CRS
    from .production_grid import polar_projection

    kind=attrs.get('PW_KIND')
    if kind==POLAR_SHAPE_KIND:
        return _polar_rectangle(rings,attrs,crs)
    if not all(math.isfinite(v) for ring in rings for point in ring for v in point):
        raise ValidationError("区域坐标必须为有限数字")
    plain=kind in (GEOGRAPHIC_RECT,GEOGRAPHIC_POLY)
    if attrs.get("GEOM_SHA")!=geometry_hash({"kind":kind,"rings":rings} if plain else rings):
        raise ValidationError("区域与导出时的边界摘要不符，请核对 SHP 配套文件")
    if plain and crs.is_projected:
        raise ValidationError("经纬区域须使用月球经纬度")
    if kind==GEOGRAPHIC_RECT:
        return _geographic_rectangle(rings,kind)
    parts=group_shapefile_rings(rings) if len(rings)>1 else [{"vertices":rings[0],"holes":[]}]
    if kind==POLAR_POLYGON_KIND:
        pole=attrs.get("PW_POLE")
        if pole not in ("north","south") or not crs.equals(CRS.from_wkt(polar_projection(pole)[2])):
            raise ValidationError("极区多边形与月球极地立体投影声明不符")
        return validate_region({"kind":"polar_polygon","pole":pole,"parts":parts})
    if crs.is_projected:
        raise ValidationError("跨缝区域须使用月球经纬度")
    if kind in (WRAPPED_RECT,WIDE_RECT):
        return _geographic_rectangle(rings,kind)
    coordinates=[[p["vertices"],*p["holes"]] for p in parts]
    if kind==GEOGRAPHIC_POLY:
        return import_geojson({"type":"MultiPolygon","coordinates":coordinates},MOON_CRS)
    region=import_geojson({"type":"MultiPolygon","coordinates":coordinates},MOON_CRS|{"longitude_range":[0,360]})
    if not region.get("wraps"):
        raise ValidationError("跨缝区域与标记不符")
    return region


def _polar_conversion(rings, crs, polygon=False):
    from pyproj import Transformer, __version__, proj_version_str

    # 只反算角点并核验往返，不将环极边界改成经纬度直线。
    try:
        inverse = Transformer.from_crs(crs, crs.geodetic_crs, always_xy=True, allow_ballpark=False)
        forward = Transformer.from_crs(crs.geodetic_crs, crs, always_xy=True, allow_ballpark=False)
        errors = [math.dist(p, forward.transform(*inverse.transform(*p, errcheck=True), errcheck=True))
                  for ring in rings for p in ring[:-1]]
    except Exception as exc:
        raise ValidationError('无法核对极区矩形角点的投影往返') from exc
    if any(not math.isfinite(e) or e > ROUNDTRIP_TOLERANCE_M for e in errors):
        raise ValidationError('极区矩形角点投影往返误差超过 1 mm')
    return {'method': crs.coordinate_operation.method_name, 'library': 'pyproj',
            'library_version': __version__, 'proj_version': proj_version_str, 'operation': inverse.definition,
            'target_coordinate_system': dict(MOON_CRS), 'input_vertices': len(errors), 'output_vertices': len(errors),
            'input_geometry_sha256': geometry_hash(rings), 'edge_model': 'native_polar_polygon' if polygon else 'native_polar_rectangle',
            'roundtrip_tolerance_m': ROUNDTRIP_TOLERANCE_M, 'max_roundtrip_error_m': max(errors),
            'edge_tolerance_m': 0, 'max_sampled_edge_error_m': 0,
            'max_segment_m': max(math.dist(a,b) for ring in rings for a,b in zip(ring,ring[1:])),
            'notice': '原样保留米制直边。往返检查针对原始顶点，经纬度轮廓仅供显示。'}


def inspect(files):
    reader,components,records,wkt,name,version,crs=open_upload(files)
    with reader:
        features=[];projection=None
        for i,record in enumerate(records):
            attrs=None
            reason=None
            longitude=None
            try:
                attrs=attributes(reader,i)
                if record['null'] or attrs is None:
                    reason="空要素或已删除的属性记录"
                elif record['parts']>MAX_RINGS or not 4<=record['points']<=MAX_VERTICES+record['parts']:
                    reason="该要素超过 2048 顶点或 32 环限制"
                else:
                    rings=shape_rings(reader.shape(i))
                    if attrs.get('PW_KIND') in NATIVE_KINDS:
                        _native_region(rings,attrs,crs)
                    else:
                        if crs.is_projected:
                            projection=projection or transformers(crs)
                            preview_vertices(rings,projection[0])
                        _shape_parts(rings,crs,preview=True)
                    if not crs.is_projected:
                        # Only supply a default when the file distinguishes the conventions.
                        kind=attrs.get("PW_KIND")
                        if kind in (WRAPPED_RECT,WRAPPED_POLY):
                            longitude=360
                        elif kind in (GEOGRAPHIC_RECT,GEOGRAPHIC_POLY,WIDE_RECT):
                            longitude=180
                        elif any(x>180 for ring in rings for x,y in ring):
                            longitude=360
                        elif any(x<0 for ring in rings for x,y in ring):
                            longitude=180
            except ValidationError as exc:
                reason=str(exc)
            features.append({'index':i,'attributes':attrs,'parts':record['parts'],'points':record['points'],
                             'eligible':reason is None,'reason':reason,'longitude_range_end':longitude})
    notice='选择一个完整要素，保留各部分与空洞。每个要素限 2048 顶点、32 环。'
    if any((f['attributes'] or {}).get('PW_KIND') in (POLAR_SHAPE_KIND,POLAR_POLYGON_KIND) for f in features):
        notice+=' 工作台极区图形保留米制直边，可跨接缝或包含极点。'
    if any((f['attributes'] or {}).get('PW_KIND') in (WRAPPED_RECT,WRAPPED_POLY) for f in features):
        notice+=' 工作台跨缝要素使用连续东经，将自动还原原始边界。'
    if any((f['attributes'] or {}).get('PW_KIND')==WIDE_RECT for f in features):
        notice+=' 高纬矩形保留大于 180° 的经度范围，跨缝的两部分将一并还原。'
    if any((f['attributes'] or {}).get('PW_KIND') in (GEOGRAPHIC_RECT,GEOGRAPHIC_POLY) for f in features):
        notice+=' 工作台普通经纬区域请选择 −180…180° 东经。'
    return {'crs_name':name,'prj_wkt':wkt,'input_kind':'projected' if crs.is_projected else 'geographic',
            'input_coordinate_system':dict(MOON_PROJECTED_INPUT if crs.is_projected else MOON_CRS),
            'features':features,'components':[{'name':name,'bytes':len(data),'sha256':hashlib.sha256(data).hexdigest()} for name,data in components.values()],
            'notice':notice+(' 确认 X/Y 为 PRJ 声明的米制投影坐标。' if crs.is_projected else ' 必须确认 X/Y 为月球经度/纬度。')}


def import_shape(files,feature_index,coordinate_system):
    if type(feature_index) is not int:raise ValidationError('请选择区域要素')
    reader,components,records,wkt,name,version,crs=open_upload(files)
    allowed=(MOON_PROJECTED_INPUT,) if crs.is_projected else (MOON_CRS,MOON_CRS|{'longitude_range':[0,360]})
    if coordinate_system not in allowed:
        reader.close();raise ValidationError('请明确确认与 PRJ 一致的月球米制投影坐标或经纬坐标定义')
    with reader:
        if not 0<=feature_index<len(records):raise ValidationError('区域要素编号越界')
        record=records[feature_index];attrs=attributes(reader,feature_index)
        if record['null'] or record['parts']>MAX_RINGS or not 4<=record['points']<=MAX_VERTICES+record['parts'] or attrs is None:
            raise ValidationError('请选择未删除的 Polygon 要素，整体最多 2048 顶点/32 环；不自动丢弃空洞或其他部分')
        try:raw_rings=shape_rings(reader.shape(feature_index))
        except Exception as exc:raise ValidationError('读取多边形失败：'+str(exc)) from exc
    removed=0
    conversion=region=None
    if attrs.get('PW_KIND') in NATIVE_KINDS:
        if attrs["PW_KIND"] in (GEOGRAPHIC_RECT,GEOGRAPHIC_POLY) and coordinate_system!=MOON_CRS:
            raise ValidationError("该工作台导出使用 −180…180° 东经，请核对经度范围")
        region=_native_region(raw_rings,attrs,crs)
        if crs.is_projected:
            conversion=_polar_conversion(raw_rings,crs,region["kind"]=="polar_polygon")
    else:
        parts,removed=_shape_parts(raw_rings,crs)
    if region is None and crs.is_projected:
        converted=[];records=[];total=0
        projection=transformers(crs)
        for part in parts:
            output=[]
            for ring in [part['vertices']]+part['holes']:
                points,info=convert_ring(ring,crs,transforms=projection);total+=len(points)-1
                if total>MAX_VERTICES:raise ValidationError('转换后整体超过 2048 顶点，未简化；请分区')
                output.append(points);records.append(info)
            converted.append({'vertices':output[0],'holes':output[1:]})
        parts=converted;conversion=records[0]|{'input_vertices':sum(r['input_vertices'] for r in records),'output_vertices':total,
            'max_roundtrip_error_m':max(r['max_roundtrip_error_m'] for r in records),'max_sampled_edge_error_m':max(r['max_sampled_edge_error_m'] for r in records),
            'input_geometry_sha256':hashlib.sha256(json.dumps(raw_rings,separators=(',',':'),allow_nan=False).encode()).hexdigest()}
    if region is None:
        coordinates=[[p['vertices']]+p['holes'] for p in parts]
        document={'type':'Polygon','coordinates':coordinates[0]} if len(parts)==1 else {'type':'MultiPolygon','coordinates':coordinates}
        region=import_geojson(document,MOON_CRS if crs.is_projected else coordinate_system)
    if crs.is_projected:region['source_coordinate_system']=dict(MOON_PROJECTED_INPUT)
    region['source']='import_shapefile_explicit_crs'
    region['import_provenance']={'format':'shapefile','prj_wkt':wkt,'crs_name':name,'feature_index':feature_index,'attributes':attrs,
        'components':[{'name':n,'bytes':len(data),'sha256':hashlib.sha256(data).hexdigest()} for n,data in components.values()],
        'geometry_sha256':geometry_hash(region['geometry']),'reader_version':version,'xy_convention':'easting_northing' if crs.is_projected else 'longitude_latitude','geometry_edited':False}
    if conversion:region['import_provenance']['conversion']=conversion
    if removed:region['import_provenance']['normalization']={'removed_zero_length_vertices':removed}
    return region


def shape_rings(shape):
    starts=list(shape.parts)+[len(shape.points)]
    return [[list(point) for point in shape.points[a:b]] for a,b in zip(starts,starts[1:])]


def geometry_hash(geometry):
    return hashlib.sha256(json.dumps(geometry,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()
