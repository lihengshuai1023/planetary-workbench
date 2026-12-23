"""供命令库显式登记的双向匹配示例。只读 ASP 仿射极线校正后的两片。"""
import argparse

import cv2
import numpy as np
from osgeo import gdal


def read(name):
    image = gdal.OpenEx(name, gdal.OF_RASTER | gdal.OF_READONLY, allowed_drivers=["GTiff"])
    if not image or image.RasterCount != 1:
        raise ValueError("请输入两片单波段仿射极线 TIFF")
    band = image.GetRasterBand(1)
    data = band.ReadAsArray()
    valid = np.isfinite(data) & (band.GetMaskBand().ReadAsArray() > 0)
    if not valid.any():
        raise ValueError("输入没有有效像元")
    lo, hi = np.percentile(data[valid], [0.5, 99.5])
    if not lo < hi:
        raise ValueError("输入缺少可区分的灰度")
    signal = np.where(valid, (data-lo) * 255 / (hi-lo), 0)
    return np.clip(signal, 0, 255).astype("uint8"), valid


def compute(left, right, output, radius, block, uniqueness):
    cv2.setNumThreads(2)
    a, valid = read(left)
    b, _ = read(right)
    if a.shape != b.shape or radius % 8 or block % 2 != 1 or min(a.shape) <= block or a.shape[1] <= 2*radius+block:
        raise ValueError("两片尺寸须相同，搜索半径取 8 的倍数且小于半幅，窗口为奇数")
    method = cv2.StereoSGBM_create(
        minDisparity=-radius, numDisparities=2*radius, blockSize=block,
        P1=8*block**2, P2=32*block**2, uniquenessRatio=uniqueness,
        disp12MaxDiff=1, preFilterCap=31, mode=cv2.STEREO_SGBM_MODE_SGBM_3WAY,
    )
    # OpenCV 输出 X左−X右，工作台和 ASP 采用 X右−X左，单位为像元。
    disp = method.compute(a,b).astype("f4") / 16
    valid &= disp >= -radius
    dst = gdal.GetDriverByName("GTiff").Create(output, a.shape[1], a.shape[0], 3, gdal.GDT_Float32,
                                               options=["TILED=YES","COMPRESS=DEFLATE","PHOTOMETRIC=MINISBLACK"])
    dst.GetRasterBand(1).WriteArray(np.where(valid,-disp,0))
    dst.GetRasterBand(2).Fill(0)
    dst.GetRasterBand(3).WriteArray(valid.astype("f4"))
    dst.FlushCache()


if __name__ == "__main__":
    gdal.UseExceptions()
    parser = argparse.ArgumentParser()
    for key in ("left","right","output"):
        parser.add_argument(key)
    parser.add_argument("--radius",type=int,default=32)
    parser.add_argument("--block",type=int,default=5)
    parser.add_argument("--uniqueness",type=int,default=10)
    compute(**vars(parser.parse_args()))
