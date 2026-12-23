"""科研子进程，将双向外部视差还原为 ASP 左图网格的可信量测。"""
import json
import sys
from pathlib import Path

import numpy as np
from osgeo import gdal


# 进行双向核验，避免把任意颜色图、像素坐标、相反符号或无效值带入三角交会。
MAX_CELLS = 25_000_000


def raster(name, bands=1, shape=None):
    path=Path(name)
    if not path.is_file() or path.is_symlink():
        raise ValueError(f"缺少 {name}。请核对自定义匹配程序的输出")
    ds=gdal.OpenEx(str(path),gdal.OF_READONLY|gdal.OF_RASTER,allowed_drivers=["GTiff"])
    if (not ds or ds.RasterCount!=bands or ds.RasterXSize*ds.RasterYSize>MAX_CELLS or
            max(ds.RasterXSize,ds.RasterYSize)>32768 or shape and shape!=(ds.RasterYSize,ds.RasterXSize)):
        raise ValueError(f"{name} 的网格或通道数不符。自定义匹配每片最多 2500 万像元，请缩小范围或外扩量")
    if bands==3 and any(ds.GetRasterBand(b).DataType!=gdal.GDT_Float32 for b in (1,2,3)):
        raise ValueError("视差须为 Float32 三波段 TIFF，依次为横向位移、纵向位移和有效标记")
    return ds


def prepare():
    for name,mask in (("L","l"),("R","r")):
        ds=raster("pair/run-"+name+".tif")
        raster("pair/run-"+mask+"Mask.tif",shape=(ds.RasterYSize,ds.RasterXSize))


def output(name,shape,bands):
    return gdal.GetDriverByName("GTiff").Create(name,shape[1],shape[0],bands,gdal.GDT_Float32,
              options=["TILED=YES","COMPRESS=DEFLATE","PHOTOMETRIC=MINISBLACK","BIGTIFF=IF_SAFER"])


def check_block(block):
    flags=block[2]
    if not np.all((flags==0)|(flags==1)):
        raise ValueError("自定义视差第 3 波段仅允许 1 表示有效，0 表示缺测")
    if not np.isfinite(block[:2,flags==1]).all():
        raise ValueError("自定义视差包含标为有效的非有限位移")


def convert(forward, reverse, limit):
    left=raster("pair/run-lMask.tif")
    right=raster("pair/run-rMask.tif")
    shape=(left.RasterYSize,left.RasterXSize)
    other=(right.RasterYSize,right.RasterXSize)
    source=raster(forward,3,shape)
    backward=raster(reverse,3,other).ReadAsArray()
    check_block(backward)
    backward[2]*=right.ReadAsArray()>0
    dest=output("pair/run-F.tif",shape,3)
    errors=output("pair/run-L-R-disp-diff.tif",shape,1)
    errors.GetRasterBand(1).SetNoDataValue(-32768.)
    kept,proposed,compared=0,0,0
    for y in range(0,shape[0],256):
        area=(0,y,shape[1],min(shape[0]-y,256))
        a=source.ReadAsArray(*area)
        check_block(a)
        valid=(a[2]==1)&(left.ReadAsArray(*area)>0)
        proposed+=int(valid.sum())
        yy,xx=np.where(valid)
        tx=xx+a[0,yy,xx]
        ty=yy+y+a[1,yy,xx]
        inside=(tx>=0)&(tx<=other[1]-1)&(ty>=0)&(ty<=other[0]-1)
        tx,ty,xx,yy=(v[inside] for v in (tx,ty,xx,yy))
        # 亚像元反查。所有非零权重邻居都须通过有效性检查。
        x0,y0=tx.astype(int),ty.astype(int)
        bx,by=tx-x0,ty-y0
        usable=np.ones(len(tx),dtype=bool)
        reverse_xy=np.zeros((2,len(tx)),dtype="f8")
        for j,wy in enumerate((1-by,by)):
            for i,wx in enumerate((1-bx,bx)):
                w=wx*wy
                src=backward[:,np.minimum(y0+j,other[0]-1),np.minimum(x0+i,other[1]-1)]
                usable &= (src[2]>0)|(w==0)
                reverse_xy+=np.where((w>0)&(src[2]>0),src[:2],0)*w
        compared+=int(usable.sum())
        residual=np.hypot(*(a[:2,yy,xx]+reverse_xy))
        ok=usable&(residual<=limit)
        valid.fill(False)
        valid[yy[ok],xx[ok]]=True
        kept+=int(ok.sum())
        diff=np.full(valid.shape,-32768.,dtype="f4")
        diff[yy[ok],xx[ok]]=residual[ok]
        errors.GetRasterBand(1).WriteArray(diff,0,y)
        for k in range(3):
            dest.GetRasterBand(k+1).WriteArray(np.where(valid,a[k],0),0,y)
    if not kept:
        raise ValueError("双向核验后没有可信视差，请检查方向、搜索范围、掩膜与左右一致性阈值")
    dest.FlushCache()
    errors.FlushCache()
    return dict(proposed=proposed,compared=compared,accepted=kept,limit_px=limit)


if __name__=="__main__":
    gdal.UseExceptions()
    if sys.argv[1]=="prepare":
        prepare()
    else:
        result=convert("forward.tif","reverse.tif",float(sys.argv[1]))
        Path("pair/crosscheck.json").write_text(json.dumps(result))
