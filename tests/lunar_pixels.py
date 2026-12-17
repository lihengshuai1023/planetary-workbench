"""用科研环境独立回读小范围月球公开验收成果，按两幅正射重新计算 DOM。"""
import json
from pathlib import Path
import sys

import numpy as np
from osgeo import gdal


def read(root, step, role, spacing):
    report = json.loads((root / step / "step.json").read_text())
    entry = next(item for item in report["files"] if item["role"] == role)
    path = root / step / entry["name"]
    result = report["result"]
    expected = result["intersection_error_m" if role == "error" else "raster"]
    ds = gdal.Open(str(path), gdal.GA_ReadOnly)
    shape = (ds.RasterYSize, ds.RasterXSize)
    if ds.RasterCount != 1 or shape != (expected["height"], expected["width"]):
        raise ValueError(f"{path.name} 波段或尺寸与记录不符")
    srs = ds.GetSpatialRef()
    if not (srs and srs.IsProjected() and srs.GetSemiMajor() == srs.GetSemiMinor() == 1737400
            and srs.GetLinearUnits() == 1):
        raise ValueError(f"{path.name} 未采用月球球体米制投影")
    geo = ds.GetGeoTransform()
    if geo[1] != spacing or geo[5] != -spacing or geo[2] or geo[4]:
        raise ValueError(f"{path.name} 像元大小或方向不符")
    band = ds.GetRasterBand(1)
    no_data = band.GetNoDataValue()
    values = band.ReadAsArray()
    if role == "count":
        if values.dtype != np.uint8 or no_data != 0:
            raise ValueError("覆盖计数类型或空值不符")
    else:
        if values.dtype != np.float32 or not np.isfinite(values).all() or not np.isclose(no_data, -1e30):
            raise ValueError(f"{path.name} 数据类型或空值不符")
        valid = values[values != no_data]
        if (valid.size != expected["valid_pixels"] or not np.isclose(valid.min(), expected["min"])
                or not np.isclose(valid.max(), expected["max"]) or role == "error" and valid.min() < 0):
            raise ValueError(f"{path.name} 有效范围与记录不符")
    return values, values != no_data, geo, srs.Clone()


def check(root, resolution, dem_resolution):
    gdal.UseExceptions()
    if dem_resolution:
        dem = read(root, "dem", "product", dem_resolution)
        error = read(root, "dem", "error", dem_resolution)
        if dem[2] != error[2] or not dem[3].IsSame(error[3]):
            raise ValueError("DEM 与交会误差图的网格不一致")
    left, right = [read(root, name, "product", resolution) for name in ("ortho-01", "ortho-02")]
    dom = read(root, "mosaic", "product", resolution)
    count = read(root, "mosaic", "count", resolution)
    if any(item[2] != dom[2] or not dom[3].IsSame(item[3]) or item[0].shape != dom[0].shape
           for item in (left, right, count)):
        raise ValueError("正射影像、覆盖计数和 DOM 的网格不一致")
    hits = left[1].astype(int) + right[1]
    if not np.array_equal(count[0], hits) or not np.array_equal(dom[1], hits > 0):
        raise ValueError("重算的覆盖次数或 DOM 掩膜不一致")
    summed = sum(np.where(mask, data, 0).astype(np.float64) for data, mask, _, _ in (left, right))
    if not np.allclose(dom[0][dom[1]], summed[dom[1]] / hits[dom[1]], rtol=1e-6, atol=1e-9):
        raise ValueError("按正射像元均值重算的 DOM 与成果不一致")
    print("逐像元核验通过，DOM 有效像元", int(dom[1].sum()))


if __name__ == "__main__":
    check(Path(sys.argv[1]), float(sys.argv[2]), float(sys.argv[3]))
