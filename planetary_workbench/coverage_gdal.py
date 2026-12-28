"""仅读取本地 TIFF 或已收到的稀疏分块。科研解释器下运行，不自行访问远程文件。"""
import json
import math
import re
import sys

import numpy as np
from osgeo import gdal


def projection_source(ds):
    """Read embedded provenance only. Never open or return paths recorded by mapproject."""
    product, kind, run = (ds.GetMetadataItem(k) for k in ("SOURCE_PRODUCT_ID", "WORKBENCH_PRODUCT", "WORKBENCH_RUN"))
    if any(v is not None for v in (product, kind, run)):
        # asp_ortho is an internal analysis-only classification, never a trusted file tag.
        return (None, None, None) if kind == "asp_ortho" else (product, kind, run)
    if (ds.GetMetadataItem("CAMERA_MODEL_TYPE") or "").lower() != "csm":
        return None, None, None
    def basename(key):
        return (ds.GetMetadataItem(key) or "").replace("\\", "/").rsplit("/", 1)[-1].upper()
    image = re.fullmatch(r"(M[0-9]{9,10}[LRS][EC])\.CUB", basename("INPUT_IMAGE_FILE"))
    if (not image or basename("CAMERA_FILE") != image[1]+".JSON"
            or not basename("DEM_FILE").endswith((".TIF", ".TIFF", ".CUB"))):
        return None, None, None
    return image[1], "asp_ortho", None


def level_info(b):
    return {"width": b.XSize, "height": b.YSize, "block": b.GetBlockSize(),
            "ifd": int(b.GetMetadataItem("IFD_OFFSET", "TIFF") or 0)}


def run():
    gdal.UseExceptions()
    gdal.SetCacheMax(64 * 1024**2)
    gdal.SetConfigOption("GDAL_DISABLE_READDIR_ON_OPEN", "EMPTY_DIR")
    gdal.SetConfigOption("GDAL_PAM_ENABLED", "NO")
    req = json.load(sys.stdin)
    flags = gdal.OF_RASTER | gdal.OF_READONLY
    if "identify" in req:
        result = []
        for path in req["identify"]:
            try:
                ds = gdal.OpenEx(path, flags, allowed_drivers=["GTiff"])
                result.append(projection_source(ds))
                ds = None
            except (RuntimeError, OSError, AttributeError):
                result.append([None,None,None])
        print(json.dumps(result))
        return
    path = req["path"]
    if req.get("directory_offset"):
        path = "GTIFF_DIR:off:" + str(int(req["directory_offset"])) + ":" + path
    ds = gdal.OpenEx(path, flags, allowed_drivers=["GTiff"])
    if not ds or ds.RasterCount != 1:
        raise ValueError("只支持单波段科学栅格或单波段预览")
    b = ds.GetRasterBand(1)
    if b.GetOverviewCount() > 24 or gdal.DataTypeIsComplex(b.DataType):
        raise ValueError("栅格分层或像元类型不支持")
    bands = [b]+[b.GetOverview(i) for i in range(b.GetOverviewCount())]
    if "level" not in req:
        srs = ds.GetSpatialRef()
        moon = bool(srs and srs.IsProjected() and not srs.IsCompound() and
                    "moon" in srs.ExportToWkt().lower() and abs(srs.GetLinearUnits()-1)<1e-9 and
                    max(abs(a-1737400) for a in (srs.GetSemiMajor(), srs.GetSemiMinor()))<1e-5)
        transform = ds.GetGeoTransform(can_return_null=True)
        product, kind, run_id = projection_source(ds)
        metadata = dict(levels=[level_info(v) for v in bands],
                        proj=srs.ExportToProj4() if moon else None, transform=transform,
                        dtype=gdal.GetDataTypeName(b.DataType), has_nodata=b.GetNoDataValue() is not None,
                        mask=b.GetMaskFlags(), product=kind,
                        unit=ds.GetMetadataItem("PIXEL_VALUES"), identity=product,
                        run=run_id, surface=ds.GetMetadataItem("SURFACE"),
                        layout=ds.GetMetadataItem("LAYOUT","IMAGE_STRUCTURE"))
        print(json.dumps(metadata, allow_nan=False))
        return
    band = bands[req["level"]]
    width, height = band.GetBlockSize()
    if min(width, height)<1 or width*height>16_777_216:
        raise ValueError("影像分块过大或无效")
    if req["remote"] and band.GetMaskFlags() not in (gdal.GMF_ALL_VALID, gdal.GMF_NODATA):
        raise ValueError("不支持带独立掩膜的远程 TIFF，未读完整掩膜")
    xy = np.load("indices.npy", allow_pickle=False)
    x, y = xy
    if (x.size>2**20 or (x<0).any() or (y<0).any() or (x>=band.XSize).any() or (y>=band.YSize).any()):
        raise ValueError("采样位置越界")
    nx = math.ceil(band.XSize/width)
    tile = x//width + (y//height)*nx
    order = tile.argsort()
    blocks, offsets = np.unique(tile[order], return_index=True)
    values = np.zeros(len(x), dtype=np.float32)
    valid = np.zeros(len(x), dtype=bool)
    if req["remote"] and blocks.tolist()!=req["blocks"]:
        raise ValueError("已读取的分块与采样位置不符")
    nd = band.GetNoDataValue()
    if nd is None:
        nd = b.GetNoDataValue()
    for key, start, stop in zip(blocks, offsets, list(offsets[1:])+[len(order)]):
        ix = order[start:stop]
        x0, y0 = int((key%nx)*width), int((key//nx)*height)
        window = x0,y0,min(width,band.XSize-x0),min(height,band.YSize-y0)
        sub = y[ix]-y0,x[ix]-x0
        a = band.ReadAsArray(*window)[sub]
        v = np.isfinite(a) & (np.abs(a.astype(np.float64))<1e29)
        if nd is not None:
            v &= a!=nd
        if req.get("zero_null"):
            v &= a!=0
        if not req["remote"] and not band.GetMaskFlags()&gdal.GMF_ALL_VALID:
            v &= band.GetMaskBand().ReadAsArray(*window)[sub]!=0
        values[ix],valid[ix] = a,v
    np.savez("pixels.npz",values=values,valid=valid)
    print("{}")


if __name__=="__main__":
    try:
        run()
    except (RuntimeError, OSError, ValueError, IndexError, OverflowError) as exc:
        sys.exit("影像预览读取失败 · "+str(exc)[:350])
