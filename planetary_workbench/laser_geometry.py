"""LOLA observations use planetocentric positive-east longitudes on the Moon.

The GDS looks up a frame, then its individual spots. Request overlapping
envelopes for every tile, then clip the individual spots against the same
projected polygon as the production grid. Do not use the request bbox for QA.
"""
import math

from .domain import MOON_CRS, ValidationError
from .meridian_regions import search_bounds
from .production_grid import _project_grid

RADIUS=MOON_CRS["radius_m"]
MAX_TILES=384


def require_science():
    try:
        import numpy
        import shapely
        import pyproj
        if not hasattr(shapely,"intersects_xy"):
            raise ImportError()
    except ImportError as exc:
        raise ValidationError("LOLA 光斑裁剪需要 NumPy、Shapely 2 和 pyproj，请先在基础配置中补齐空间组件") from exc
    return numpy,shapely,pyproj


def _ranges(w,e):
    if e-w>=360-1e-10:
        return [(0.,360.)]
    end=w%360+(e-w)
    return [(w%360,end)] if end<=360 else [(w%360,360.),(0.,end-360)]


def _expand(box,metres):
    west,south,east,north=box
    delta=math.degrees(metres/RADIUS)
    # True spherical disc envelope, conservative for polar stereographic.
    lat=max(abs(south),abs(north))
    if lat+delta>=90:
        left,right=0.,360.
    else:
        dl=math.degrees(math.asin(min(1.,math.sin(math.radians(delta))/math.cos(math.radians(lat)))))
        left,right=west-dl,east+dl
    return (left,max(-90.,south-delta),right,min(90.,north+delta))


def expanded(box,metres):
    w,s,e,n=_expand(box,metres)
    return [[math.floor(wi*1e8)/1e8,math.floor(s*1e8)/1e8,
             math.ceil(ei*1e8)/1e8,math.ceil(n*1e8)/1e8] for wi,ei in _ranges(w,e) if ei-wi>1e-10]


def split(box):
    west,south,east,north=box
    span=(east-west)*math.cos(math.radians((north+south)/2))
    if span>north-south and max(north,-south)<90:
        mid=(west+east)/2
        return [(west,south,mid,north),(mid,south,east,north)]
    mid=(south+north)/2
    return [(west,south,east,mid),(west,mid,east,north)]


def boxes(region,buffer,margin):
    if not region or region.get("coordinate_system")!=MOON_CRS:
        raise ValidationError("请先绘制并保存月球研究区")
    b=search_bounds(region)
    w,e=b["west"],b["east"]
    if e<=w:
        e+=360
    # Buffer is defined in the task's projected metres. Account for the
    # Equirectangular scale change away from its standard parallel.
    scale=1.
    if region.get("kind") not in ("polar_rectangle","polar_polygon"):
        mean=(b["south"]+b["north"])/2
        if abs(mean)<60:
            scale=1/math.cos(math.radians(mean))
    stage=[_expand((w,b["south"],e,b["north"]),scale*buffer)]
    tiles=[]
    while stage:
        box=stage.pop()
        x,y,u,v=box
        area=RADIUS**2*math.radians(u-x)*(math.sin(math.radians(v))-math.sin(math.radians(y)))
        # GDS synchronously counts all frame records. High-latitude
        # 8 km boxes may already time out before a count is returned.
        if area>(10e6 if max(abs(y),abs(v))>=85 else 100e6):
            stage.extend(split(box))
        else:
            tiles.extend((part,list(box)) for part in expanded(box,margin))
        if len(tiles)+len(stage)>MAX_TILES:
            raise ValidationError(f"查询超过 {MAX_TILES} 个分片，请缩小研究区或缓冲距离后分区获取")
    return sorted(tiles)


class Area:
    def __init__(self,region,buffer):
        np,shapely,pyproj=require_science()
        grid=_project_grid(region,0.25)
        from shapely.geometry import shape
        mask=shape(grid["mask"])
        if not mask.is_valid or mask.is_empty:
            raise ValidationError("研究区投影边界无效，请检查内环和接缝")
        self.grid=grid
        self.mask=mask
        self.outer=mask if not buffer else mask.buffer(buffer,quad_segs=64)
        self.buffer=buffer
        shapely.prepare(mask)
        shapely.prepare(self.outer)
        self.project=pyproj.Proj(grid["proj"])
        self.np=np
        self.intersects=shapely.intersects_xy
        self.bounds=mask.bounds
        self.extent=self.outer.bounds
        x,y,u,v=self.bounds
        xx,yy=np.meshgrid(x+(np.arange(16)+.5)*((u-x)/16),y+(np.arange(16)+.5)*((v-y)/16))
        self.cells=np.where(self.intersects(mask,xx,yy).ravel())[0].tolist()

    def locate(self,lon,lat):
        x,y=self.project(lon,lat)
        return x,y,self.intersects(self.mask,x,y),self.intersects(self.outer,x,y)

    def cell(self,x,y):
        w,s,e,n=self.bounds
        return max(0,min(15,int(16*(x-w)/(e-w))))+16*max(0,min(15,int(16*(y-s)/(n-s))))

    def describe(self):
        grid=self.grid
        # The exact saved AOI remains in the dataset snapshot.
        return dict(extent=list(self.extent),bounds=list(self.bounds),cells=self.cells,
                    proj=grid["proj"],wkt=grid["wkt"],radius_m=RADIUS,buffer_m=self.buffer)


    def polygons(self):
        """Display the actual clipped portions of the centre-sampled cells."""
        from shapely.geometry import box,mapping
        from .meridian_regions import polygons
        x,y,u,v=self.bounds
        dx,dy=(u-x)/16,(v-y)/16
        result={}
        for i in self.cells:
            a=x+dx*(i%16)
            b=y+dy*(i//16)
            part=self.mask.intersection(box(a,b,a+dx,b+dy))
            result[i]=[mapping(p)["coordinates"] for p in polygons(part)]
        return result
