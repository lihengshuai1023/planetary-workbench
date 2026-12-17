"""导出已保存研究区；所有输出明确声明月球坐标，不写源数据。"""
import io
import json
import zipfile

from .domain import ValidationError,MOON_CRS,polygon,validate_region
from .importers import POLAR_PARAMETERS
from .store import now
from .shapefiles import dependencies,geometry_hash,POLAR_SHAPE_KIND,POLAR_POLYGON_KIND,WRAPPED_RECT,WRAPPED_POLY
from .meridian_regions import POLAR_KINDS,projected_geometry
from .complex_regions import geometry_parts,complex_region

MOON_WKT='GEOGCS["GCS_Moon_2000",DATUM["D_Moon_2000",SPHEROID["Moon_2000",1737400,0]],PRIMEM["Reference_Meridian",0],UNIT["Degree",0.0174532925199433]]'


def export_region(task,kind):
    if kind not in ('json','shp'):raise ValidationError('不支持的区域导出格式')
    region=task.get('region')
    if not region:raise ValidationError('任务尚未保存研究区域')
    # 导出必须能按当前区域模型重新导入，不能把大经度跨幅矩形冒充可用单环。
    polar=region.get('kind') in POLAR_KINDS
    wrapped=region.get('wraps')
    if polar or wrapped:
        validated=validate_region(region)
        if validated['geometry']!=region['geometry']:
            raise ValidationError('保存的原始区域和经纬度边界不一致，请重新检查任务')
    else:
        parts=geometry_parts(region['geometry'])
        validated=polygon(parts[0]['vertices']) if len(parts)==1 and not parts[0]['holes'] else complex_region(parts)
    geometry=validated['geometry']
    if kind=='json':
        feature={'type':'Feature','geometry':geometry,'properties':{'name':task['name'],'task_id':task['id'],
            'revision':task['revision'],'purpose':region.get('purpose','study'),'coordinate_system':dict(MOON_CRS),
            'region_source':region.get('source'),'source_coordinate_system':region.get('source_coordinate_system'),
            'import_provenance':region.get('import_provenance'),'geometry_sha256':geometry_hash(geometry),'exported_at':now()},
            'notice':'月球 GeoJSON 形状数据，坐标为行星中心纬度、东经、角度、R=1737400 m；不是默认 WGS84 的 RFC7946 地球 GeoJSON。'}
        if wrapped:
            key="bounds" if region["kind"]=="rectangle" else "parts"
            feature["properties"]["wrapped_region"]={"kind":region["kind"],key:validated[key]}
            feature["notice"]+=" 原始跨缝顶点见 wrapped_region，主几何在 ±180° 处分割。"
        elif region.get("kind")=="polar_polygon":
            feature["properties"]["polar_polygon"]=POLAR_PARAMETERS | {"pole":validated["pole"],"parts":validated["parts"]}
            feature["notice"]+=" 原始投影直边见 polar_polygon，主几何仅供显示。"
        elif polar:
            feature['properties']['polar_rectangle']=POLAR_PARAMETERS | {
                'pole':validated['pole'],'extent':validated['extent']}
            feature['notice']+=' 极区矩形以 polar_rectangle 中的米制范围 [最小 X, 最小 Y, 最大 X, 最大 Y] 为准，经纬度边界仅供显示。'
        return json.dumps(feature,ensure_ascii=False,allow_nan=False,indent=None if polar or wrapped else 2).encode('utf-8')
    shapefile,CRS=dependencies()
    wkt=MOON_WKT
    if polar:
        from .production_grid import polar_projection
        wkt=CRS.from_wkt(polar_projection(validated['pole'])[2]).to_wkt('WKT1_ESRI')
        geometry=projected_geometry(validated)
    elif wrapped:
        geometry=validated['unwrapped']
    polygons=[geometry['coordinates']] if geometry['type']=='Polygon' else geometry['coordinates']
    rings=[]
    for poly in polygons:
        for index,ring in enumerate(poly):
            signed=sum(a[0]*b[1]-b[0]*a[1] for a,b in zip(ring,ring[1:]))
            if (signed>0)==(index==0):ring=list(reversed(ring))
            rings.append([list(map(float,p)) for p in ring])
    streams={ext:io.BytesIO() for ext in ('shp','shx','dbf')}
    with shapefile.Writer(**streams,shapeType=5,encoding='utf-8') as writer:
        for name,size in [('NAME',120),('TASK_ID',36),('PURPOSE',16),('SOURCE',40),('GEOM_SHA',64)]:writer.field(name,'C',size=size)
        writer.field('REVISION','N',size=12,decimal=0)
        if polar or wrapped:
            writer.field('PW_KIND','C',size=24)
            writer.field('PW_POLE','C',size=5)
        writer.poly(rings)
        name=task['name'].encode('utf-8')[:120].decode('utf-8',errors='ignore')
        detail=()
        digest=geometry_hash(validated['geometry'])
        if wrapped:
            detail=(WRAPPED_RECT if region["kind"]=="rectangle" else WRAPPED_POLY,"")
            digest=geometry_hash(rings)
        elif polar:
            detail=(POLAR_SHAPE_KIND,validated['pole'])
            if region["kind"]=="polar_polygon":
                detail=(POLAR_POLYGON_KIND,validated["pole"])
                digest=geometry_hash(rings)
        writer.record(name,task['id'],region.get('purpose','study'),region.get('source',''),digest,task['revision'],*detail)
    buffer=io.BytesIO()
    with zipfile.ZipFile(buffer,'w',zipfile.ZIP_DEFLATED) as archive:
        for ext,stream in streams.items():archive.writestr('moon-region.'+ext,stream.getvalue())
        archive.writestr('moon-region.prj',wkt)
        archive.writestr('moon-region.cpg','UTF-8')
    return buffer.getvalue()
