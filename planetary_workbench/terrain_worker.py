"""隔离进程中的月球 DEM 通视估算。输入由工作台构造，输出只写作业目录。"""
import json
import math
from pathlib import Path
import sys

import numpy as np

R = 1737400.0


class Frame:
    """实算网格的球面单位向量与投影米坐标变换。"""

    def __init__(self, proj):
        parts = dict(arg.split("=",1) for arg in proj.split() if "=" in arg)
        self.lon = math.radians(float(parts["+lon_0"]))
        self.pole = 0
        if parts["+proj"] == "stere" and abs(float(parts["+lat_0"])) == 90 and self.lon == 0:
            self.pole = 1 if float(parts["+lat_0"]) > 0 else -1
        elif parts["+proj"] == "eqc":
            self.scale = R*math.cos(math.radians(float(parts["+lat_ts"])))
        else:
            raise ValueError("此研究区的地形分析投影尚不支持")

    def unit(self, x, y):
        if self.pole:
            q = (x*x + y*y)/(4*R*R)
            return np.column_stack(((-self.pole*y/R)/(1+q), (x/R)/(1+q), self.pole*(1-q)/(1+q)))
        lon, lat = self.lon + x/self.scale, y/R
        return np.column_stack((np.cos(lat)*np.cos(lon), np.cos(lat)*np.sin(lon), np.sin(lat)))

    def project(self, points):
        x,y,z = points.T
        if self.pole:
            k = 2*R / (1+self.pole*z)
            return k*y, -self.pole*k*x
        delta = np.arctan2(y,x)-self.lon
        return self.scale*((delta+math.pi)%(2*math.pi)-math.pi), R*np.arcsin(np.clip(z,-1,1))


def rays(ground, radius, view):
    if "azimuth" in view:
        # 用户给出的方位角相对各点的真北，顺时针为正。
        az = math.radians(view["azimuth"])
        lon = np.arctan2(ground[:,1],ground[:,0])
        east = np.column_stack((-np.sin(lon),np.cos(lon),np.zeros(len(lon))))
        tangent = math.cos(az)*np.cross(ground,east)+math.sin(az)*east
        slope = np.full(len(ground),math.tan(math.radians(view["elevation"])))
        return tangent,slope,np.full(len(ground),math.pi)
    to = np.broadcast_to(view["observer"],ground.shape)
    radial = np.sum(to*ground,axis=1)
    horiz = to-radial[:,None]*ground
    length = np.linalg.norm(horiz,axis=1)
    den = np.maximum(length,1e-8)
    return horiz/den[:,None], (radial-radius)/den, np.arctan2(length,radial)


def trace(grid, heights, inside, pad, view, distance):
    """沿球面大圆逐点采样射线。地面夹角 δ 处的射线半径为 r/(cosδ - tan(e) sinδ)。"""
    frame = Frame(grid["proj"])
    step = grid["resolution_m"]
    left,_,_,top = grid["extent"]
    yy,xx = np.nonzero(inside)
    z = heights[yy+pad,xx+pad]
    out = np.zeros(inside.shape,dtype=np.uint8)
    out[inside] = 3
    valid = np.flatnonzero(np.isfinite(z))
    steps = max(1,math.ceil(distance/(.7*step)))
    for start in range(0,len(valid),32768):
        pos = valid[start:start+32768]
        x,y = xx[pos],yy[pos]
        up = frame.unit(left+(x+.5)*step,top-(y+.5)*step)
        radius = R+z[pos].astype(np.float64)
        local={"observer":view["observers"][pos]} if "observers" in view else view
        tangent,slope,end = rays(up,radius,local)
        blocked = np.zeros(len(pos),dtype=bool)
        # 星下点低于当地地平线时，有限追踪距离不能证明整条光路可见。
        unknown = slope < 0
        active = np.arange(len(pos))
        for i in range(1,steps+1):
            theta = i*distance/(R*steps)
            c,s = math.cos(theta),math.sin(theta)
            denom = c-s*slope[active]
            keep = (denom>0)&(theta<end[active])
            active,denom = active[keep],denom[keep]
            if not active.size:
                break
            px,py = frame.project(c*up[active]+s*tangent[active])
            col = np.floor((px-left)/step).astype(int)+pad
            row = np.floor((top-py)/step).astype(int)+pad
            ok = (row>=0)&(col>=0)&(row<heights.shape[0])&(col<heights.shape[1])
            terrain = np.full(len(row),np.nan)
            terrain[ok] = heights[row[ok],col[ok]]
            unknown[active] |= ~np.isfinite(terrain)
            hit = R+terrain > radius[active]/denom + .01
            blocked[active[hit]] = True
            active = active[~hit]
        out[y,x] = np.where(blocked,2,np.where(unknown,3,1))
    return out


def stats(array):
    count = np.bincount(array.ravel(),minlength=4)
    total = int(count[1:].sum())
    if not total:
        raise ValueError("分析范围内没有像元中心，请减小分析间距")
    return {"total": total, "clear": int(count[1]), "blocked": int(count[2]), "unknown":int(count[3]),
            "clear_percent":round(count[1]*100/total,3), "blocked_percent":round(count[2]*100/total,3)}


def run(request):
    from osgeo import gdal
    sys.path.insert(0,str(Path(__file__).resolve().parent))
    from production_raster import align, area_mask, make_tiff, pixels

    gdal.UseExceptions()
    gdal.SetCacheMax(64*1024**2)
    grid, distance = request["grid"],request["distance_m"]
    step = grid["resolution_m"]
    pad = math.ceil(distance*1.2/step)+2
    extra = pad*step
    x0,y0,x1,y1 = grid["extent"]
    expanded = {**grid,"extent":[x0-extra,y0-extra,x1+extra,y1+extra],
                "width":grid["width"]+2*pad,"height":grid["height"]+2*pad}
    mask = area_mask(grid)
    inside = mask.ReadAsArray()!=0
    mask = None
    if not inside.any():
        raise ValueError("分析间距过大，范围内没有可检查的像元中心")
    raster = align(request["path"],expanded,"terrain","near")
    heights,valid = pixels(raster,(0,0,expanded["width"],expanded["height"]))
    raster = None
    if np.any(valid & (np.abs(heights)>25000)):
        raise ValueError("高程超出 ±25 km，请核对参考 DEM 的单位、基准和空值")
    heights[~valid] = np.nan
    if not np.isfinite(heights[pad:-pad,pad:-pad][inside]).any():
        raise ValueError("分析范围缺少有效 DEM 高程，请检查覆盖和空值")
    arrays = [trace(grid,heights,inside,pad,view,distance) for view in request["views"]]
    merged = np.maximum.reduce(arrays)
    merged[np.any(np.asarray(arrays)==2,axis=0)] = 2
    out = make_tiff("visibility.tif",grid,gdal.GDT_Byte)
    out.SetMetadataItem("WORKBENCH_PRODUCT","terrain_visibility")
    out.SetMetadataItem("CLASS_VALUES","0=outside 1=clear_in_range 2=blocked 3=unknown")
    out.SetMetadataItem("RANGE_METRES",str(distance))
    out.GetRasterBand(1).WriteArray(merged)
    out.FlushCache()
    out = None
    merged.tofile("preview.bin")
    return {"combined": stats(merged),"individual":[stats(a) for a in arrays]}


if __name__=="__main__":
    try:
        print(json.dumps(run(json.loads(sys.stdin.read())),allow_nan=False))
    except Exception as exc:
        sys.exit(str(exc)[:500])
