"""显式栅格头部检查和参考地形准备状态，不评价像元或高程精度。"""
import json
import math
import os
import re
import subprocess
import tempfile
from pathlib import Path

from .dependencies import child_environment
from .domain import MOON_CRS, ValidationError
from .filechecks import inspect_reference
from .shapefiles import dependencies,validate_crs
from .store import now


class RasterReadError(ValidationError):
    """只在驱动可用且确实无法打开该栅格时抛出。"""


def probe_raster(path,prefix,lock_fd=None):
    if not prefix or not (Path(prefix)/'bin/python').is_file():raise ValidationError('请先在「基础配置」中接入含 GDAL 的处理环境')
    with tempfile.TemporaryDirectory(prefix='planetary-raster-header-') as scratch,tempfile.TemporaryFile() as output:
        env=child_environment(prefix);env.update(HOME=scratch,PYTHONDONTWRITEBYTECODE='1',GDAL_PAM_ENABLED='NO',GDAL_DISABLE_READDIR_ON_OPEN='EMPTY_DIR',PROJ_NETWORK='OFF')
        try:
            result=subprocess.run([str(Path(prefix)/'bin/python'),'-B',str(Path(__file__).with_name('raster_probe.py')),'--path',str(path)],
                                  cwd=scratch,env=env,stdin=subprocess.DEVNULL,stdout=output,stderr=subprocess.STDOUT,timeout=10,pass_fds=() if lock_fd is None else (lock_fd,))
        except (OSError,subprocess.TimeoutExpired) as exc:raise ValidationError('GeoTIFF 头部检查未完成：'+str(exc)) from exc
        length=output.tell()
        if length>65536:raise ValidationError('栅格检查输出超过限制，未保存结果')
        output.seek(0);raw=output.read().decode(errors='replace')
        try:document=json.loads(raw)
        except ValueError:raise ValidationError('处理环境没有可用的 GDAL 检查器，或检查输出无效：'+raw[-1000:])
        if result.returncode or not document.get('ok'):
            detail=str(document.get('error','解释器异常退出'))
            if document.get('read_error') is True:
                raise RasterReadError('栅格头部检查失败：'+detail)
            raise ValidationError('未完成栅格检查，请核对 GDAL 环境和检查限制：'+detail)
        return document['raster']


def non_ortho(header):
    """只排除已明确用途的图层。缺少工作台标记的外部影像仍可检查并由用户确认。"""
    return (header.get("workbench_product") not in ("", None, "ortho", "mosaic")
            or header.get("workbench_role") not in ("", None, "product")
            or bool(header.get("height_reference")))


def assess_header(header, *, terrain=True):
    checks=[]
    def add(key,ok,detail):checks.append({'id':key,'status':'passed' if ok else 'blocked','detail':detail})
    if terrain and (header.get('workbench_product') or header.get('workbench_role')):
        role = header.get('workbench_role')
        kind = header.get('workbench_product')
        height_layer = role in (None, '', 'product', 'nac', 'shadowcam', 'stereo', 'cloud_heights', 'interpolation')
        if kind:
            product = {'mosaic':'DOM', 'ortho':'正射影像', 'contributors':'来源图', 'count':'计数图',
                       'issue_bits':'诊断图', 'gap_id':'空洞编号图'}.get(kind, '该图层')
            add('terrain_kind', height_layer and kind in ('dem', 'reference'),
                product+'不能作为参考地形，请选择记录高程的 DEM。')
        else:
            # 旧交付的主图可为 DOM 或高差。要求同时有高程基准和米制单位。
            unit = (header.get('bands') or [{}])[0].get('unit', '')
            height = header.get('height_reference') == 'sphere_1737400' and unit == 'm'
            add('terrain_kind', height_layer and height,
                '旧交付图层没有可核实的地形用途，请选择带高程标记的 DEM 或从原运行重新交付')
    add('single_band',header.get('band_count')==1,'参考 DEM 需为单波段数值栅格')
    bands=header.get('bands',[]);kind=bands[0].get('type','') if bands else ''
    add('numeric_type',kind in ('Float32','Float64','Int16','Int32','Int64','UInt16','UInt32','UInt64','Byte','Int8'),'像元存储类型须为非复数数值；类型本身不证明它是高程')
    add('pixel_scale',bool(bands and bands[0].get('scale') in (None,1) and bands[0].get('offset') in (None,0)),
        '当前参考地形不支持非单位像元比例/偏移，须先明确转换')
    gt=header.get('geotransform')
    valid=isinstance(gt,list) and len(gt)==6 and all(type(v) in (int,float) and math.isfinite(v) for v in gt)
    add('grid',bool(valid and gt[1]>0 and gt[5]<0 and gt[2]==0 and gt[4]==0),'当前参考地形入口要求带有效仿射定义的北向上网格')
    add('dimensions',type(header.get('width')) is int and type(header.get('height')) is int and header['width']>0 and header['height']>0,'栅格尺寸须为正数')
    name=None
    try:
        _,CRS=dependencies();_,crs=validate_crs(header.get('wkt','').encode(),CRS);name=crs.name
        add('moon_crs',True,'已识别受支持的 Moon / R=1737400 m 坐标定义')
        if crs.is_geographic and valid:
            add('geographic_extent',bool(header['width']*gt[1]<=360+1e-7 and gt[3]<=90+1e-7 and gt[3]+header['height']*gt[5]>=-90-1e-7),
                '经纬 DEM 的网格须位于有效纬度范围内，纵向覆盖不超过一周经度')
    except ValidationError as exc:add('moon_crs',False,str(exc))
    return {'candidate':all(check['status']=='passed' for check in checks),'checks':checks,'crs_name':name,
            'notice':'仅检查栅格头部；未读取像元、计算统计或校验内容。高程单位/基准须单独声明，覆盖、空值和科学质量仍待核验。'}


def needs_role_check(header):
    """旧版缓存没有记录交付角色。仅对未声明类型和高程基准的旧头部要求复查。"""
    return bool(header.get("file_version") and header.get("workbench_product") == ""
                and "workbench_role" not in header and not header.get("height_reference"))


def height_conflict(header):
    """仅用于参考地形。空白、旧头部和未知标注仍由用户确认，不推算或改写像元值。"""
    if needs_role_check(header):
        return "旧记录未核对图层用途，请重新检查这份参考 DEM。"
    bands = header.get("bands") or []
    for value in (bands[0].get("unit") if bands else None, header.get("workbench_unit")):
        unit = str(value or "").strip().casefold()
        if (unit in {"km", "cm", "mm", "ft", "foot", "feet", "us survey foot", "千米", "公里", "厘米", "毫米", "英尺"}
                or re.fullmatch(r"(kilo|centi|milli)met(er|re)s?", unit)):
            return f"栅格标注的像元单位为 {value}，请先转换为米制高程，再重新导入。"
    reference = str(header.get("height_reference") or "").strip().casefold()
    sphere = re.fullmatch(r"sphere_([0-9]+(?:\.[0-9]+)?)", reference)
    if (sphere and float(sphere[1]) != MOON_CRS["radius_m"]) or reference in {"radius", "absolute_radius", "geocentric_radius"}:
        return f"栅格高程基准为 {reference}，请先转换为相对 1737400 米月球参考球的高程。"
    return None


def reference_status(task,product):
    config=task.get('reference_dem')
    result={'configured':bool(config),'metadata_ready':False,'blockers':[]}
    if not config:result['blockers'].append('尚未指定参考 DEM');return result
    if product is None:result['blockers'].append('参考 DEM 不再属于当前任务目录');return result
    result.update(product_id=product['id'],path=product['path'])
    check=inspect_reference(product,include_metadata=True)
    if check['status']!='attributes_match':result['blockers'].append('参考 DEM 文件或伴随元数据已变化/不可见，请重新导入并检查')
    record=product['metadata'].get('raster_metadata')
    if product['metadata'].get('raster_failure'):result['blockers'].append('上次栅格检查失败，请重新检查参考 DEM')
    if not record:result['blockers'].append('参考 DEM 尚未读取栅格空间信息')
    elif not record.get('candidate'):result['blockers'].extend(c['detail'] for c in record.get('checks',[]) if c['status']!='passed')
    elif conflict := height_conflict(record):
        result['blockers'].append(conflict)
    if config.get('height_reference')!='sphere_1737400' or config.get('height_units')!='m':result['blockers'].append('尚未明确声明高程为相对 1737400 m 月球球体的米制高程')
    result['metadata_ready']=not result['blockers']
    from .dem_coverage import boundary_coverage
    result['coverage']=boundary_coverage(task.get('region'),record) if result['metadata_ready'] else {'status':'not_checked','detail':'参考地形头部或高程声明尚未就绪'}
    result['preparation_ready']=result['metadata_ready'] and result['coverage']['status']=='boundary_samples_inside'
    if result['metadata_ready'] and not result['preparation_ready']:result['blockers'].append(result['coverage']['detail'])
    result['notice']='前置元数据就绪不等于科学质量通过；参考地形覆盖、空值和真实高程内容仍未验证。'
    return result
