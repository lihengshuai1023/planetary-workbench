"""有界的月球平面经纬区域拓扑；不跨接缝或环极，不自动修复/简化。"""
import math

from .domain import ValidationError,MOON_CRS

MAX_VERTICES=2048
MAX_RINGS=32


def geometry_library():
    try:
        from shapely.geometry import Polygon,MultiPolygon
        from shapely.validation import explain_validity
    except ImportError as exc:raise ValidationError('复杂区域需要 Shapely；请运行 scripts/setup_regions.py 准备项目依赖') from exc
    return Polygon,MultiPolygon,explain_validity


def clean_ring(vertices, *, plane="geographic"):
    if not isinstance(vertices,list) or not 3<=len(vertices)<=MAX_VERTICES+1:raise ValidationError('区域环顶点数量无效，整体最多 2048 个顶点')
    ring=[]
    for point in vertices:
        if not isinstance(point,(list,tuple)) or len(point)!=2 or any(type(v) not in (int,float) or not math.isfinite(v) for v in point):raise ValidationError('区域坐标必须是有限的 [经度,纬度]')
        x,y=map(float,point)
        if plane=="polar":
            if math.hypot(x,y)>=2*MOON_CRS["radius_m"]:raise ValidationError('极区顶点必须位于选定的月球半球内')
        elif not -180<=x<=180 or not -90<=y<=90:raise ValidationError('顶点超出月球经纬度范围')
        ring.append([x,y])
    if ring[0]==ring[-1]:ring.pop()
    if len(ring)<3 or len({tuple(p) for p in ring})!=len(ring):raise ValidationError('环至少需要三个不同顶点，不能重复')
    if plane=="geographic" and any(abs(a[0]-b[0])>180 for a,b in zip(ring,ring[1:]+ring[:1])):raise ValidationError('经纬平面不可直接跨接缝，请先展开区域')
    return ring


def clean_parts(parts, *, plane="geographic"):
    if not isinstance(parts,list) or not 1<=len(parts)<=MAX_RINGS:raise ValidationError('区域部分数无效，整体最多 32 个环')
    result=[];total=rings=0
    for part in parts:
        if not isinstance(part,dict) or set(part)-{'vertices','holes'} or not isinstance(part.get('holes',[]),list):raise ValidationError('区域部分需包含外环和可选空洞')
        if rings+1+len(part.get("holes", []))>MAX_RINGS:raise ValidationError("区域超过 32 环限制")
        outer=clean_ring(part.get('vertices'),plane=plane);holes=[clean_ring(h,plane=plane) for h in part.get('holes',[])]
        total+=len(outer)+sum(map(len,holes));rings+=1+len(holes)
        if total>MAX_VERTICES or rings>MAX_RINGS:raise ValidationError('区域超过整体 2048 顶点或 32 环限制；未自动简化')
        result.append({"vertices":outer,"holes":holes})
    return result


def checked_shape(parts):
    Polygon,MultiPolygon,explain=geometry_library();polygons=[]
    for part in parts:
        outer,holes=part['vertices'],part['holes']
        poly=Polygon(outer,holes)
        if not poly.is_valid or poly.is_empty or poly.area<=1e-12:raise ValidationError('多边形拓扑无效：'+explain(poly))
        # 禁止空洞与外环/其他空洞相触，避免在后续编辑中隐式改变区域连通性。
        boundary=Polygon(outer).boundary
        for i,hole in enumerate(holes):
            h=Polygon(hole)
            if boundary.intersects(h.boundary) or any(h.boundary.intersects(Polygon(other).boundary) for other in holes[:i]):raise ValidationError('空洞与边界相触，需修正来源拓扑')
        polygons.append(poly)
    geometry=polygons[0] if len(polygons)==1 else MultiPolygon(polygons)
    if not geometry.is_valid:raise ValidationError('多个部分发生重叠或拓扑冲突：'+explain(geometry))
    return geometry


def parts_geometry(parts):
    normalized=[[r+[r[0]] for r in [part["vertices"],*part["holes"]]] for part in parts]
    return {'type':'Polygon','coordinates':normalized[0]} if len(parts)==1 else {'type':'MultiPolygon','coordinates':normalized}


def complex_region(parts,source='manual_vertices',source_crs=None):
    parts=clean_parts(parts)
    west,south,east,north=checked_shape(parts).bounds
    result={'purpose':'study','kind':'polygon' if len(parts)==1 else 'multipolygon','coordinate_system':dict(MOON_CRS),
            'geometry':parts_geometry(parts),
            'bounds':dict(west=west,east=east,south=south,north=north),'source':source}
    if source_crs is not None:result['source_coordinate_system']=source_crs
    return result


def group_shapefile_rings(rings):
    """按包含关系验证 ESRI 环方向，保留独立部分、空洞及空洞内岛屿。"""
    Polygon,_,explain=geometry_library()
    if not 1<=len(rings)<=MAX_RINGS:raise ValidationError('SHP 环数超过 32')
    objects=[]
    for ring in rings:
        if len(ring)<4 or ring[0]!=ring[-1] or not all(len(p)==2 and all(math.isfinite(v) for v in p) for p in ring):raise ValidationError('SHP 分环未闭合或含无效坐标')
        obj=Polygon(ring)
        if not obj.is_valid or obj.area==0:raise ValidationError('SHP 分环无效：'+explain(obj))
        objects.append(obj)
    parents=[]
    for i,obj in enumerate(objects):
        containers=[j for j,p in enumerate(objects) if i!=j and p.area>obj.area and p.contains(obj)]
        parents.append(min(containers,key=lambda j:objects[j].area) if containers else None)
    depths=[]
    for i in range(len(rings)):
        depth=0;parent=parents[i]
        while parent is not None:depth+=1;parent=parents[parent]
        depths.append(depth)
        if len(rings)>1 and objects[i].exterior.is_ccw!=(depth%2==1):raise ValidationError('SHP 环方向与包含关系不符；未自动重写来源拓扑')
    parts=[]
    for i,depth in enumerate(depths):
        if depth%2==0:parts.append({'vertices':rings[i],'holes':[rings[j] for j,p in enumerate(parents) if p==i]})
    return parts


def geometry_parts(geometry):
    if not isinstance(geometry,dict) or geometry.get('type') not in ('Polygon','MultiPolygon'):raise ValidationError('仅支持 Polygon / MultiPolygon')
    polys=[geometry['coordinates']] if geometry['type']=='Polygon' else geometry['coordinates']
    if not isinstance(polys,list) or not polys:raise ValidationError('区域不能为空')
    parts=[]
    for rings in polys:
        if not isinstance(rings,list) or not rings:raise ValidationError('区域部分不能为空')
        parts.append({'vertices':rings[0],'holes':rings[1:]})
    return parts
