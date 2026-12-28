"""只用保存区域和栅格头部检查边界采样；不读高程像元或计算覆盖率。"""
import math

from .complex_regions import geometry_parts
from .meridian_regions import POLAR_KINDS, high_latitude, projected_geometry
from .domain import MOON_CRS


class _Outside(Exception):pass
class _Budget(Exception):pass


def _full_longitude_grid(crs,gt,width):
    """整周栅格跨缝时首末列相邻，列号突变不代表边界采样偏离。"""
    if crs.is_geographic:
        return width*gt[1]>=360-1e-7
    op=crs.coordinate_operation
    if not op or op.method_name not in ('Equidistant Cylindrical (Spherical)','Equidistant Cylindrical'):
        return False
    # 球体等距圆柱投影的标准纬线和假东距，分别换算成弧度与米。
    params={str(p.code):p.value*p.unit_conversion_factor for p in op.params}
    if not {'8823','8806'}<=params.keys():return False
    half=math.pi*MOON_CRS['radius_m']*math.cos(params['8823'])
    easting=params['8806']
    return gt[0]<=easting-half+1e-7 and gt[0]+width*gt[1]>=easting+half-1e-7


def interpolation_warning(coverage, header):
    """提示贴边时的邻域缺失风险。采样余量不是有效覆盖率，也不是生产门槛。"""
    margin = coverage.get("minimum_sampled_margin_pixels")
    if coverage.get("status") != "boundary_samples_inside" or margin is None or margin >= 2-1e-7:
        return ""
    # 全球栅格的东西两侧相连，列号跳变不能作为缺少余量的依据。
    from pyproj import CRS
    if _full_longitude_grid(CRS.from_wkt(header["wkt"]), header["geotransform"], header["width"]):
        return ""
    return (f"研究区边界采样点距参考 DEM 边缘最近约 {max(0, margin):.2f} 格。"
            "正射插值需要周边高程，边缘可能缺值。可改用范围更大的 DEM，或缩小研究区。")


def boundary_coverage(region,header,max_samples=20000):
    result={'status':'not_checked','sample_count':0,'minimum_sampled_margin_pixels':None,
            'sample_tolerance_pixels':.05,'maximum_segment_degrees':1.0,'max_samples':max_samples,
            'notice':'仅检查保存研究区的边界采样是否位于栅格外边界内；不代表连续边界严格证明、NoData 有效覆盖、影像足迹覆盖或科学精度。'}
    if not region:result['detail']='尚未保存研究区，参考地形覆盖未检查';return result
    minimum=None;max_deviation=0.0;cache={}
    try:
        from pyproj import CRS,Transformer
        crs=CRS.from_wkt(header['wkt']);gt=header['geotransform'];width=header['width'];height=header['height']
        if not isinstance(gt,list) or len(gt)!=6 or not all(math.isfinite(v) for v in gt) or gt[1]<=0 or gt[5]>=0 or gt[2]!=0 or gt[4]!=0 or width<=0 or height<=0:
            raise ValueError('栅格不是已支持的北向上网格')
        transform=Transformer.from_crs(crs.geodetic_crs,crs,always_xy=True,allow_ballpark=False)
        center=gt[0]+width*gt[1]/2
        polar=region.get('kind') in POLAR_KINDS
        # 明确标识的经纬矩形按西界至东界的连续经度采样，保留扇区的长弧。
        polar_box=region.get('kind')=='rectangle' and high_latitude(region['bounds'])
        max_step=result['maximum_segment_degrees']
        if polar:
            from .polar_rectangle import lonlat

            # 边上的插值点必须先在框选平面求出，再转换到参考 DEM 的坐标系。
            max_step=MOON_CRS['radius_m']*math.radians(max_step)
            result['maximum_segment_m']=max_step
            del result['maximum_segment_degrees']
        # 栅格接缝也可能在 0°，与研究区的经度接缝无关。整周时仍逐点检查列范围。
        all_longitudes=_full_longitude_grid(crs,gt,width)

        def project(point):
            nonlocal minimum
            key=tuple(point)
            if key in cache:return cache[key]
            if len(cache)>=max_samples:raise _Budget('边界采样达到预算，未宣称覆盖通过；请缩小研究区')
            lon,lat=lonlat(*point,region['pole']) if polar else point
            if not polar and not polar_box and abs(lat)>=90:raise ValueError('研究区触及极点，当前区域边界模型不支持')
            if crs.is_geographic:x,y=lon+360*round((center-lon)/360),lat
            else:x,y=transform.transform(lon,lat,errcheck=True)
            col,row=(x-gt[0])/gt[1],(y-gt[3])/gt[5]
            if not all(math.isfinite(v) for v in (col,row)):raise ValueError('研究区点超出投影有效范围')
            margin=min(col,row,width-col,height-row);minimum=margin if minimum is None else min(minimum,margin)
            cache[key]=(col,row)
            if margin< -1e-7:
                result['first_outside']={'longitude':lon,'latitude':lat,'column':col,'row':row}
                raise _Outside
            return col,row

        def segment(a,b,pa,pb,depth=0):
            nonlocal max_deviation
            if not polar and not polar_box and abs(a[0]-b[0])>180:raise ValueError('研究区跨经度接缝，当前边界模型不能验证覆盖')
            worst=0.0;mid=None;pm=None
            for t in (.25,.5,.75):
                point=[a[i]+(b[i]-a[i])*t for i in (0,1)];actual=project(point)
                expected=[pa[i]+(pb[i]-pa[i])*t for i in (0,1)]
                deviation=abs(actual[1]-expected[1]) if all_longitudes else math.dist(actual,expected)
                worst=max(worst,deviation)
                if t==.5:mid,pm=point,actual
            if worst>.05 or max(abs(a[i]-b[i]) for i in (0,1))>max_step:
                if depth>=16:raise _Budget('投影曲线采样未收敛，未宣称覆盖通过')
                segment(a,mid,pa,pm,depth+1);segment(mid,b,pm,pb,depth+1)
            else:max_deviation=max(max_deviation,worst)

        geometry=projected_geometry(region) if polar else region.get("unwrapped",region['geometry'])
        rings=[r for part in geometry_parts(geometry) for r in [part['vertices'], *part['holes']]]
        if region.get("kind")=="polar_polygon":
            from shapely.geometry import Point, shape
            from shapely.ops import nearest_points
            project(nearest_points(Point(0,0),shape(geometry))[1].coords[0])
        elif polar:
            # 最近极点的极值可能位于边内或矩形内部；经纬度栅格可能恰好缺失极冠。
            x0,y0,x1,y1=region['extent']
            project((min(x1,max(x0,0)),min(y1,max(y0,0))))
        for ring in rings:
            for a,b in zip(ring,ring[1:]):segment(a,b,project(a),project(b))
        if not cache:raise ValueError('研究区没有可检查的边界采样点')
        result.update(status='boundary_samples_inside',detail='已检查的研究区边界采样均在参考 DEM 栅格范围内；有效高程和空值覆盖仍未验证')
    except _Outside:
        result.update(status='boundary_samples_outside',detail='发现研究区边界采样点超出参考 DEM 栅格范围')
    except Exception as exc:
        result.update(status='not_checked',detail='边界覆盖尚未通过检查：'+str(exc)[:1000])
    result.update(sample_count=len(cache),minimum_sampled_margin_pixels=minimum,max_accepted_sample_deviation_pixels=max_deviation)
    return result
