"""在科研进程中流式统计 ASP 输出。原始落点与 point2dem 邻域插值分开保存。"""
from pathlib import Path

import numpy as np
from osgeo import gdal


class Statistics:
    """流式计数和对数直方图。百分位近似至 0.5%，零值单列。"""
    def __init__(self):
        self.count = 0
        self.total = 0.
        self.edges = np.r_[0.,np.geomspace(1e-9,1e9,9001),np.inf]
        self.hist = np.zeros(len(self.edges),dtype="i8")

    def feed(self, data):
        self.count += data.size
        self.total += float(data.sum(dtype="f8"))
        self.hist += np.bincount(np.searchsorted(self.edges,data),minlength=len(self.edges))

    def result(self):
        def quantile(p):
            i = int(np.searchsorted(np.cumsum(self.hist),np.ceil(self.count*p)))
            return float(self.edges[i]) if i<len(self.edges)-1 else None
        if not self.count:
            return None
        return dict(count=self.count, mean=self.total/self.count, median=quantile(.5), p95=quantile(.95))


class PointSupport:
    def __init__(self, grid):
        self.grid = grid
        shape = grid["height"],grid["width"]
        def array(name,dtype):
            if shape[0]*shape[1]<=4_000_000:
                return np.zeros(shape,dtype)
            return np.memmap(name+".dat",mode="w+",dtype=dtype,shape=shape)
        self.count = array("density","u4")
        self.error = array("error","f8")
        self.stats = Statistics()

    def add(self, rows, cols, error):
        self.stats.feed(error)
        np.add.at(self.count,(rows,cols),1)
        np.add.at(self.error,(rows,cols),error)

    def save(self, area, make_tiff, windows):
        density = make_tiff("direct-count.tif",self.grid,gdal.GDT_UInt32)
        density.GetRasterBand(1).SetNoDataValue(4294967295)
        errors = make_tiff("ray-error.tif",self.grid)
        errors.GetRasterBand(1).SetUnitType("m")
        for ds,kind in ((density,"point_count"),(errors,"mean_intersection_error")):
            ds.SetMetadata({"WORKBENCH_PRODUCT":kind,"LUNAR_RADIUS_M":"1737400",
                            "QUALITY_STATUS":"not_evaluated"})
        for x,y,w,h in windows(density):
            ys,xs=slice(y,y+h),slice(x,x+w)
            n=self.count[ys,xs]
            density.GetRasterBand(1).WriteArray(np.where(area[ys,xs]>0,n,np.uint32(4294967295)),x,y)
            e=self.error[ys,xs]/np.maximum(n,1)
            errors.GetRasterBand(1).WriteArray(np.where(n>0,e,-1e30).astype("f4"),x,y)
        density.FlushCache()
        errors.FlushCache()
        return self.stats.result()


def disparity(directory, windows):
    """统计左片配准网格。左右一致性缺失时保持未知，拒绝把缺测作 0 像素误差。"""
    files = {}
    for kind, bands in (("F",3),("L-R-disp-diff",1),("lMask",1)):
        name = Path(directory)/("run-"+kind+".tif")
        if not name.is_file() or name.is_symlink():
            continue
        ds = gdal.OpenEx(str(name),gdal.OF_RASTER|gdal.OF_READONLY,allowed_drivers=["GTiff"])
        if ds is None or ds.RasterCount!=bands:
            continue
        files[kind]=ds
    disp = files.get("F")
    if not disp:
        return {}
    def same_grid(key):
        dataset = files.get(key)
        return dataset and (dataset.RasterXSize,dataset.RasterYSize)==(disp.RasterXSize,disp.RasterYSize)
    counts = 0
    usable = 0
    xcorr = Statistics()
    above = 0
    for window in windows(disp):
        block = disp.ReadAsArray(*window)
        valid = (block[2]>0)&np.all(np.isfinite(block),axis=0)
        if same_grid("lMask"):
            left = files["lMask"].ReadAsArray(*window)>0
            valid &= left
            usable += int(np.count_nonzero(left))
        counts += int(valid.sum())
        if same_grid("L-R-disp-diff"):
            band = files["L-R-disp-diff"].GetRasterBand(1)
            data = band.ReadAsArray(*window)
            ok = valid & np.isfinite(data) & (data>=0) & (data<1e9)
            if band.GetNoDataValue() is not None:
                ok &= data!=band.GetNoDataValue()
            xcorr.feed(data[ok])
            above += int(np.count_nonzero(data[ok]>1))
    lr = xcorr.result()
    if lr:
        lr["above_one_px"] = above
    return dict(filtered=counts, valid_left=usable if same_grid("lMask") else None, left_right_px=lr,
                retained_percent=round(counts*100/usable,5) if usable else None)

