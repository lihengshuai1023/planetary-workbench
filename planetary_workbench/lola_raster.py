"""独立 GDAL 解释器中的 LOLA GDRDEM 转换器，仅处理工作台核过标签的 16 位 IMG。"""

import json
import sys

import numpy as np
from osgeo import gdal


def write_dem(driver, spec):
    width, height = spec["width"], spec["height"]
    transform = list(spec["geotransform"])
    global_grid = spec["kind"] == "global"
    if global_grid:
        if width % 2 or transform != [0, 360 / width, 0, 90, 0, -180 / height]:
            raise ValueError("全球 LDEM 须从东经 0° 起覆盖完整一周。")
        transform[0] = -180.0
    # LDEM 的 OFFSET 指天体基准半径。写入相对高程时仅用 DN × 0.5，
    # 16 位有符号整数和半米高程均可由 Float32 无损表示。
    output = driver.Create(
        "terrain.tif", width, height, 1, gdal.GDT_Float32,
        options=["TILED=YES", "BLOCKYSIZE=256", "COMPRESS=DEFLATE", "PREDICTOR=3", "BIGTIFF=IF_SAFER"],
    )
    output.SetProjection(spec["wkt"])
    output.SetGeoTransform(transform)
    output.SetMetadata({
        "WORKBENCH_PRODUCT": "reference",
        "PIXEL_VALUES": "m",
        "HEIGHT_REFERENCE": "sphere_1737400",
        "LOLA_PRODUCT_ID": spec["id"],
    })
    band = output.GetRasterBand(1)
    band.SetUnitType("m")
    nodata = spec.get("nodata")
    if nodata is not None:
        band.SetNoDataValue(-1e30)
    valid = False
    with open(spec["src"], "rb") as source:
        for y in range(0, height, 256):
            rows = min(height - y, 256)
            raw = np.fromfile(source, dtype="<i2", count=width * rows).reshape(rows, width)
            # 部分全球产品在标签中明确给出原始 DN 上下界。
            if nodata is None and (("minimum" in spec and raw.min() < spec["minimum"])
                                   or ("maximum" in spec and raw.max() > spec["maximum"])):
                raise ValueError("LOLA IMG 的高程编码超出标签声明的范围，请重新下载。")
            if global_grid:
                # 移动整列（0…360° → −180…180°），不插值，不改变像元中心。
                raw = np.roll(raw, width // 2, axis=1)
            values = raw.astype(np.float32)
            values *= 0.5
            if nodata is not None:
                missing = raw == nodata
                values[missing] = -1e30
                valid |= not missing.all()
            else:
                valid = True
            band.WriteRaster(0, y, width, rows, values.tobytes(), buf_type=gdal.GDT_Float32)
        if source.read(1) or not valid:
            raise ValueError("LDEM 数据尺寸与标签不符或没有可用高程。")
    band = None
    output.FlushCache()
    output = None


if __name__ == "__main__":
    gdal.UseExceptions()
    gdal.SetCacheMax(64 * 1024**2)
    driver = gdal.GetDriverByName("GTiff")
    if not driver or driver.GetMetadataItem("DCAP_CREATE") != "YES":
        raise ValueError("GDAL 缺少可写的 GeoTIFF 驱动。")
    request = json.load(sys.stdin)
    if request is not None:
        write_dem(driver, request)
