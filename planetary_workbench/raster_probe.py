"""独立解释器中的只读 GeoTIFF 头部检查，不导入工作台或运行影像处理。"""
import argparse
import json
import math
import os
import resource
from pathlib import Path


class RasterOpenError(ValueError):
    """有可用的 GTiff 驱动，但本文件未能打开。"""


def inspect(path):
    path=Path(path)
    if not path.is_absolute() or path.suffix.lower() not in ('.tif','.tiff') or not path.is_file():raise ValueError('只支持本地普通 GeoTIFF 文件')
    resource.setrlimit(resource.RLIMIT_CPU,(6,6))
    resource.setrlimit(resource.RLIMIT_FSIZE,(65536,65536))
    from osgeo import gdal
    gdal.UseExceptions()
    for key,value in {'GDAL_PAM_ENABLED':'NO','GDAL_DISABLE_READDIR_ON_OPEN':'EMPTY_DIR','GDAL_NUM_THREADS':'1','PROJ_NETWORK':'OFF'}.items():gdal.SetConfigOption(key,value)
    gdal.SetCacheMax(8*1024**2)
    if not gdal.GetDriverByName("GTiff"):
        raise RuntimeError("GDAL 环境缺少 GTiff 驱动")
    try:
        dataset=gdal.OpenEx(str(path),gdal.OF_RASTER|gdal.OF_READONLY,allowed_drivers=['GTiff'])
    except RuntimeError as exc:
        raise RasterOpenError(str(exc)) from exc
    if dataset is None:raise RasterOpenError('无法按 GeoTIFF 打开')
    try:
        wkt=dataset.GetProjectionRef()
        if len(wkt.encode())>16384:raise ValueError('空间坐标定义超过 16 KiB')
        transform=dataset.GetGeoTransform(can_return_null=True)
        bands=[]
        for index in range(1,min(dataset.RasterCount,16)+1):
            band=dataset.GetRasterBand(index);nodata=band.GetNoDataValue()
            if isinstance(nodata,float) and not math.isfinite(nodata):nodata=str(nodata)
            bands.append({'index':index,'type':gdal.GetDataTypeName(band.DataType),'unit':band.GetUnitType()[:128],
                          'nodata':nodata,'scale':band.GetScale(),'offset':band.GetOffset()})
        height_reference=(dataset.GetMetadataItem('HEIGHT_REFERENCE') or '')[:128]
        role = (dataset.GetMetadataItem('WORKBENCH_ROLE') or '')[:80]
        # 早期诊断图只在波段上标记用途。不能靠文件名猜测。
        if not role and dataset.RasterCount == 1 and dataset.GetMetadataItem('LUNAR_RADIUS_M') == '1737400':
            label = dataset.GetRasterBand(1).GetDescription()
            if label in ('issue_bits', 'gap_id'):
                role = label
        return {'driver':dataset.GetDriver().ShortName,'width':dataset.RasterXSize,'height':dataset.RasterYSize,
                **({'height_reference':height_reference} if height_reference else {}),
                **({'workbench_role':role} if role else {}),
                'workbench_product':(dataset.GetMetadataItem('WORKBENCH_PRODUCT') or '')[:40],
                'workbench_unit':(dataset.GetMetadataItem('PIXEL_VALUES') or '')[:40],
                'band_count':dataset.RasterCount,'bands':bands,'geotransform':list(transform) if transform else None,
                'wkt':wkt,'gdal_version':gdal.VersionInfo('RELEASE_NAME')}
    finally:dataset=None


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--path',required=True);args=parser.parse_args()
    try:
        result=inspect(args.path)
        print(json.dumps({'ok':True,'raster':result},ensure_ascii=False,allow_nan=False));return 0
    except Exception as exc:
        print(json.dumps({'ok':False,'error':str(exc)[:1500],
                          'read_error':isinstance(exc,RasterOpenError)},ensure_ascii=False));return 1


if __name__=='__main__':raise SystemExit(main())
