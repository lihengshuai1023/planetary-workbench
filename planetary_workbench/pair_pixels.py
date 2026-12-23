"""只在科研环境读取同版相机副本和有来源的月球地形。

采样点来自同一研究区的等面积格网。量测敏感度分析以地形上的同一个假设点
计算两条视线，不能拿这些投影位置充当实测同名点。
"""
from pathlib import Path
import json
import math
import sys

import numpy as np

R = 1737400.
MISSING, OUTSIDE, SPECIAL, VALID, SIGNAL, TEXTURE = range(6)
UNCHECKED, CLEAR, BLOCKED, INCOMPLETE = range(4)


def unit(lon, lat):
    a, b = np.radians(lon), np.radians(lat)
    c = np.cos(b)
    return np.stack((np.cos(a)*c, np.sin(a)*c, np.sin(b)), axis=-1)


def values(band, x, y, width, height):
    """保留有效的负辐亮度。ISIS 特殊值在比例与偏移生效前排除。"""
    from osgeo import gdal
    raw = band.ReadAsArray(int(x), int(y), int(width), int(height))
    good = np.isfinite(raw) & (np.abs(raw.astype(float)) < 1.e29)
    if raw.dtype == np.int16:
        good &= raw >= -32752
    nodata = band.GetNoDataValue()
    if nodata is not None:
        good &= raw != nodata
    if not band.GetMaskFlags() & gdal.GMF_ALL_VALID:
        good &= band.GetMaskBand().ReadAsArray(int(x), int(y), int(width), int(height)) != 0
    scale, offset = band.GetScale(), band.GetOffset()
    a = np.where(good, raw, 0.).astype(float) * (1. if scale is None else scale) + (offset or 0.)
    return np.where(good, a, np.nan)


def dataset(path, cube):
    from osgeo import gdal
    driver = "ISIS3" if cube else "GTiff"
    ds = gdal.OpenEx(str(path), gdal.OF_RASTER | gdal.OF_READONLY, allowed_drivers=[driver])
    if not ds or ds.RasterCount != 1:
        raise ValueError("需要单波段月球栅格")
    band = ds.GetRasterBand(1)
    if gdal.DataTypeIsComplex(band.DataType) or math.prod(band.GetBlockSize()) > 16777216:
        raise ValueError("栅格为复数或分块过大")
    return ds


class Surface:
    """双线性取样，缺少必要邻域时保留未知。"""
    def __init__(self, spec):
        from pyproj import Transformer
        from osgeo import gdal
        self.cube = spec["kind"] == "radius_cube"
        self.ds = dataset(spec["path"], self.cube)
        srs = self.ds.GetSpatialRef()
        if (not srs or srs.IsCompound() or not (srs.IsProjected() or srs.IsGeographic())
                or "moon" not in srs.ExportToWkt().lower()
                or max(abs(r-R) for r in (srs.GetSemiMajor(), srs.GetSemiMinor())) > 1.e-5
                or (srs.IsProjected() and abs(srs.GetLinearUnits()-1) > 1.e-8)):
            raise ValueError("地形必须为半径 1737400 米的月球地理或米制投影格网")
        self.geo = bool(srs.IsGeographic())
        self.transform = Transformer.from_crs("+proj=longlat +R=1737400 +no_defs",
                                              srs.ExportToWkt(), always_xy=True)
        gt = self.ds.GetGeoTransform(can_return_null=True)
        self.inv = gdal.InvGeoTransform(gt) if gt else None
        if self.inv is None:
            raise ValueError("地形仿射变换不可逆")
        self.pixel = max(math.hypot(gt[1], gt[4]), math.hypot(gt[2], gt[5]))
        if self.geo:
            self.pixel *= math.pi * R / 180.
        self.band = self.ds.GetRasterBand(1)
        self.w, self.h = self.ds.RasterXSize, self.ds.RasterYSize
        self.bx, self.by = (max(16,min(512,v)) for v in self.band.GetBlockSize())

    def read(self, lon, lat):
        x,y = self.transform.transform(lon, lat)
        gt = self.inv
        if self.geo:
            center = self.ds.GetGeoTransform()
            middle = center[0]+.5*self.w*center[1]+.5*self.h*center[2]
            x = x+360*np.rint((middle-x)/360)
        i, j = gt[0]+gt[1]*x+gt[2]*y-.5, gt[3]+gt[4]*x+gt[5]*y-.5
        valid = (i>=0)&(i<=self.w-1)&(j>=0)&(j<=self.h-1)
        result = np.full(len(i), np.nan)
        if not valid.any():
            return result
        a, b = np.floor(i[valid]).astype(int),np.floor(j[valid]).astype(int)
        ids = np.flatnonzero(valid)
        nx = math.ceil(self.w/self.bx)
        cells = a//self.bx + nx*(b//self.by)
        order = np.argsort(cells)
        keys, offsets = np.unique(cells[order], return_index=True)
        for cell, first, last in zip(keys, offsets, [*offsets[1:],len(order)], strict=True):
            group = order[first:last]
            dst = ids[group]
            left, top = cell%nx*self.bx, cell//nx*self.by
            z = values(self.band, left, top, min(self.w-left,self.bx+1),min(self.h-top,self.by+1))
            u, v = a[group]-left, b[group]-top
            dx,dy = i[dst]-a[group],j[dst]-b[group]
            acc = np.zeros(len(dst))
            for xx,fx in enumerate((1-dx,dx)):
                for yy,fy in enumerate((1-dy,dy)):
                    w = fx*fy
                    val = z[np.minimum(len(z)-1,v+yy), np.minimum(z.shape[1]-1,u+xx)]
                    acc += np.where(w>1.e-10, w*val, 0.)
            result[dst] = acc if self.cube else acc+R
        return np.where(np.abs(result-R)<=25000.,result,np.nan)


def terrain(request):
    spec = request["terrain"]
    with np.load("coordinates.npz",allow_pickle=False) as d:
        lon,lat = d["lon"],d["lat"]
    if spec["kind"]=="height":
        radius = np.full(len(lon),R+spec["height_m"])
        scale = None
    else:
        surface = Surface(spec)
        radius = surface.read(lon,lat)
        scale = surface.pixel
    pts = unit(lon, lat)*radius[:,None]
    np.save("points.npy",pts,allow_pickle=False)
    return dict(support=int(np.isfinite(radius).sum()),pixel_m=scale,
                min_m=float(np.nanmin(radius)-R) if np.isfinite(radius).any() else None,
                max_m=float(np.nanmax(radius)-R) if np.isfinite(radius).any() else None)


def trace(surface, points, centres, distance):
    """沿每个点的局部真实视线追踪，只能说明所查距离内的遮挡。"""
    radius = np.linalg.norm(points,axis=1)
    norm = points/radius[:,None]
    ray = centres-points
    vertical = (ray*norm).sum(axis=1)
    tangent = ray-vertical[:,None]*norm
    run = np.linalg.norm(tangent,axis=1)
    unit_t = tangent/np.maximum(run,1.e-9)[:,None]
    result = np.full(len(radius),CLEAR,dtype="u1")
    result[vertical<=0] = INCOMPLETE
    remaining = np.flatnonzero((vertical>0)&(run>1.e-6))
    count = max(2, math.ceil(2*distance/max(.1,surface.pixel)))
    if count>384:
        raise ValueError(f"通视范围过长，请减至约 {192*surface.pixel:.0f} 米以内")
    for k in range(1,count+1):
        t = distance*k/(R*count)
        c,s = math.cos(t),math.sin(t)
        denom = c-s*vertical[remaining]/run[remaining]
        keep = (denom>0)&(t<np.arctan2(run[remaining],vertical[remaining]+radius[remaining]))
        remaining = remaining[keep]
        if not len(remaining):
            break
        u = c*norm[remaining]+s*unit_t[remaining]
        heights = surface.read(np.degrees(np.arctan2(u[:,1],u[:,0])),np.degrees(np.arcsin(u[:,2].clip(-1,1))))
        result[remaining[~np.isfinite(heights)]]=INCOMPLETE
        bad = heights>radius[remaining]/denom[keep]+.01
        result[remaining[bad]] = BLOCKED
        remaining = remaining[~bad]
    return result

def quality(ds,pixels,*,classify=True):
    """从每个落点周围原分辨率 17 × 17 窗口取信号和纹理，不用投影缩略图灰度。"""
    if __package__:
        from .coverage_quality import diagnose
    else:
        from coverage_quality import diagnose
    results = np.full(len(pixels),SPECIAL,dtype="u1")
    intensity = np.full(len(pixels),np.nan)
    width,height = ds.RasterXSize,ds.RasterYSize
    cols,rows = np.floor(pixels+.5).astype(int).T
    size = 128
    nx = math.ceil(width/size)
    key = rows//size*nx + cols//size
    order = np.argsort(key)
    codes,offsets = np.unique(key[order],return_index=True)
    band = ds.GetRasterBand(1)
    for tile,first,last in zip(codes,offsets,[*offsets[1:],len(order)],strict=True):
        group = order[first:last]
        x = max(0,tile%nx*size-8)
        y = max(0,tile//nx*size-8)
        a = values(band,x,y,min(width-x,size+16),min(height-y,size+16))
        valid = np.isfinite(a)
        local = rows[group]-y,cols[group]-x
        intensity[group]=a[local]
        if classify:
            signal,texture,_ = diagnose(a, valid)
            results[group[valid[local]]] = VALID
            results[group[signal[local]]] = SIGNAL
            results[group[texture[local]]] = TEXTURE
    return results,intensity


def project(cameras,ds,points,translation,derivatives=True):
    """Return only forward-facing locations supported by a reverse ray."""
    n=len(points)
    states=np.zeros(n,dtype="u1")
    err=np.full(n,np.nan)
    valid=np.flatnonzero(np.isfinite(points).all(axis=1))
    empty=(states,err,np.empty(0,int),np.empty((0,8 if derivatives else 2)),np.empty((0,3)))
    if not len(valid):
        return empty
    local=points[valid]-translation
    sample=cameras.evaluate("D" if derivatives else "P",np.zeros(len(valid),int),local,step=.5)
    known=np.isfinite(sample[:,:2]).all(axis=1)
    inside=(sample[:,0]>=-.5)&(sample[:,0]<ds.RasterXSize-.5)&(sample[:,1]>=-.5)&(sample[:,1]<ds.RasterYSize-.5)
    states[valid[known&~inside]]=OUTSIDE
    take=known&inside&np.isfinite(sample).all(axis=1)
    if not take.any():
        return empty
    dst=valid[take]
    measured=sample[take]
    rays=cameras.evaluate("R",np.zeros(len(dst),int),measured[:,:2])
    c=rays[:,:3]+translation
    sight=points[dst]-c
    distance_m=np.linalg.norm(np.cross(sight,rays[:,3:]),axis=1)
    err[dst]=distance_m
    ok=((distance_m<=2.)&((sight*rays[:,3:]).sum(axis=1)>0)
        &(np.abs(np.linalg.norm(rays[:,3:],axis=1)-1)<1.e-6))
    return states,err,dst[ok],measured[ok],c[ok]


def camera_samples(cameras,ds,points,translation,surface=None,distance=0):
    n=len(points)
    states,err,dst,measured,c=project(cameras,ds,points,translation)
    clear=np.zeros(n,dtype="u1")
    jac=np.full((n,2,3),np.nan)
    origin=np.full((n,3),np.nan)
    gsd=np.full(n,np.nan)
    xy=np.full((n,2),np.nan)
    intensity=np.full(n,np.nan)
    out=dict(states=states,clear=clear,jacobian=jac,origin=origin,gsd=gsd,xy=xy,rt_m=err,intensity=intensity)
    if not len(dst):
        return out
    a=measured[:,2:].reshape(-1,3,2).transpose(0,2,1)
    u=points[dst]/np.linalg.norm(points[dst],axis=1)[:,None]
    transverse=a-(a*u[:,None,:]).sum(axis=2)[:,:,None]*u[:,None,:]
    singular=np.linalg.svd(transverse,compute_uv=False)
    # 取切平面中分辨率较粗的方向，不把标称中心像元尺寸用于整幅。
    good=(singular[:,1]>1.e-6)&(singular[:,0]<1.e4)
    kept=dst[good]
    if not len(kept):
        return out
    origin[kept]=c[good]
    jac[kept]=a[good]
    xy[kept]=measured[good,:2]
    gsd[kept]=1./singular[good,1]
    states[kept],intensity[kept]=quality(ds,xy[kept])
    if distance:
        useful=kept[states[kept]>=VALID]
        if len(useful):
            clear[useful]=trace(surface,points[useful],origin[useful],distance)
    return out


def inspect(request):
    from height_native import Cameras
    names=["scene-0.cub"]
    ds=dataset(names[0],True)
    if [ds.RasterXSize,ds.RasterYSize]!=request["dimensions"]:
        raise ValueError("相机原图尺寸与登记信息不一致")
    points=np.load("points.npy",allow_pickle=False)
    surface=Surface(request["terrain"]) if request["visibility_m"] else None
    with Cameras(Path("height_camera").resolve(),names) as cameras:
        shift=np.asarray(request["shift"])
        if request["phase"]=="preview":
            _,_,idx,xy,_=project(cameras,ds,points,shift,derivatives=False)
            intensity=np.full(len(points),np.nan)
            if len(idx):
                intensity[idx]=quality(ds,xy,classify=False)[1]
            samples=dict(intensity=intensity)
        else:
            samples=camera_samples(cameras,ds,points,shift,surface,request["visibility_m"])
    np.savez("samples.npz",**samples)
    return dict(n=len(points))


if __name__=="__main__":
    sys.path.insert(0,str(Path(__file__).resolve().parent))
    from osgeo import gdal
    gdal.UseExceptions()
    gdal.SetCacheMax(128*1024**2)
    gdal.SetConfigOption("GDAL_PAM_ENABLED","NO")
    gdal.SetConfigOption("GDAL_DISABLE_READDIR_ON_OPEN","EMPTY_DIR")
    try:
        body=json.load(sys.stdin)
        reply=terrain(body) if body["phase"]=="terrain" else inspect(body)
        print(json.dumps(reply,allow_nan=False))
    except (RuntimeError,ValueError,OSError) as error:
        sys.exit(str(error)[-680:])
