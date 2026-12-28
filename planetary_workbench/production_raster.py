"""在选择的科研解释器中运行。只处理作业目录内的固定请求。"""

import hashlib
import json
import math
import os
import re
import runpy
import struct
import sys
import tempfile
import time
from pathlib import Path

import numpy as np
from osgeo import gdal, ogr, osr

NODATA = -1e30
BLOCK_SIZE = 512
OPTIONS = ["TILED=YES", "COMPRESS=DEFLATE", "BIGTIFF=IF_SAFER", "NUM_THREADS=1"]


def open_raster(name, cube=False):
    driver = "ISIS3" if cube else "GTiff"
    dataset = gdal.OpenEx(str(name), gdal.OF_RASTER | gdal.OF_READONLY, allowed_drivers=[driver])
    if not dataset or dataset.RasterCount != 1:
        raise ValueError(f"{name} 须为单波段 {driver}")
    band = dataset.GetRasterBand(1)
    if (
        gdal.DataTypeIsComplex(band.DataType)
        or band.GetColorTable() is not None
        or band.GetScale() not in (None, 1)
        or band.GetOffset() not in (None, 0)
    ):
        raise ValueError("不支持复数、调色板或带比例及偏移的输入")
    if not cube:
        srs = dataset.GetSpatialRef()
        if not srs or not (srs.IsProjected() or srs.IsGeographic()) or srs.IsCompound():
            raise ValueError("栅格未声明可用的月球坐标系")
        if "moon" not in str(srs.GetAttrValue("GEOGCS")).lower() + str(
            srs.GetAttrValue("DATUM")
        ).lower() + str(srs.GetAttrValue("SPHEROID")).lower() or any(
            abs(axis - 1737400) > 1e-5 for axis in (srs.GetSemiMajor(), srs.GetSemiMinor())
        ):
            raise ValueError("仅接收明确的 Moon / 1737400 m 球体栅格")
        transform = dataset.GetGeoTransform(can_return_null=True)
        if (
            not transform
            or not all(map(math.isfinite, transform))
            or not (transform[1] > 0 and transform[5] < 0 and transform[2] == transform[4] == 0)
        ):
            raise ValueError("缺少有效的北向上仿射网格")
    return dataset


def pixels(dataset, window):
    band = dataset.GetRasterBand(1)
    values = band.ReadAsArray(*window)
    valid = np.isfinite(values) & (np.abs(values.astype(np.float64)) < 1e29)
    if not band.GetMaskFlags() & gdal.GMF_ALL_VALID:
        valid &= band.GetMaskBand().ReadAsArray(*window) != 0
    nd = band.GetNoDataValue()
    if nd is not None:
        valid &= values != nd
    return values, valid


def windows(dataset):
    for y in range(0, dataset.RasterYSize, BLOCK_SIZE):
        for x in range(0, dataset.RasterXSize, BLOCK_SIZE):
            yield (x, y, min(BLOCK_SIZE, dataset.RasterXSize - x), min(BLOCK_SIZE, dataset.RasterYSize - y))


def geotransform(grid):
    return (grid["extent"][0], grid["resolution_m"], 0, grid["extent"][3], 0, -grid["resolution_m"])


def make_tiff(name, grid, dtype=gdal.GDT_Float32, *, sparse=False):
    output = gdal.GetDriverByName("GTiff").Create(
        name, grid["width"], grid["height"], 1, dtype, options=OPTIONS + (["SPARSE_OK=YES"] if sparse else [])
    )
    output.SetGeoTransform(geotransform(grid))
    output.SetProjection(grid["wkt"])
    output.GetRasterBand(1).SetNoDataValue({gdal.GDT_Byte:0, gdal.GDT_UInt32:4294967295}.get(dtype,NODATA))
    return output


def area_mask(grid,name="area.tif"):
    # 传入的坐标已投影，按像元中心栅格化，多部件和洞保留。
    driver = "MEM" if int(gdal.VersionInfo("VERSION_NUM")) >= 3110000 else "Memory"
    vector = ogr.GetDriverByName(driver).CreateDataSource("")
    srs = osr.SpatialReference()
    srs.ImportFromWkt(grid["wkt"])
    layer = vector.CreateLayer("area", srs, ogr.wkbMultiPolygon)
    poly = ogr.Geometry(ogr.wkbMultiPolygon)
    for rings in grid["mask"]["coordinates"]:
        shape = ogr.Geometry(ogr.wkbPolygon)
        for vertices in rings:
            ring = ogr.Geometry(ogr.wkbLinearRing)
            for x, y in vertices:
                ring.AddPoint_2D(x, y)
            shape.AddGeometry(ring)
        poly.AddGeometry(shape)
    if not poly.IsValid() or poly.IsEmpty():
        raise ValueError("研究区在目标投影中拓扑无效，已停止裁切")
    feature = ogr.Feature(layer.GetLayerDefn())
    feature.SetGeometry(poly)
    layer.CreateFeature(feature)
    mask = make_tiff(name, grid, gdal.GDT_Byte)
    if gdal.RasterizeLayer(mask, [1], layer, burn_values=[1]) != 0:
        raise ValueError("研究区栅格化失败")
    return mask


def _aligned_warp(source, grid):
    """同一投影下按实际格距确定插值核的缩放，避免 VRT 把裁去的缓冲区算成降采样。"""
    actual = source.GetSpatialRef()
    if not actual.IsProjected():
        return None
    target = osr.SpatialReference()
    target.ImportFromWkt(grid["wkt"])
    if not actual.IsSame(target):
        # ASP 和工作台的月球基准名称不同。只认投影参数相同的已检查月球球体。
        canonical = _projection_parameters(target)
        if not canonical or _projection_parameters(actual) != canonical:
            return None
    x0, y0, x1, y1 = grid["extent"]
    transform = source.GetGeoTransform()
    # 四条边均与源像元边界重合时按格直接读取。只比较分辨率会误吞半格位移。
    west, east = ((x - transform[0]) / transform[1] for x in (x0, x1))
    north, south = ((y - transform[3]) / transform[5] for y in (y1, y0))
    if (all(abs(v-round(v)) < 1e-7 for v in (west, east, north, south)) and
            round(east)-round(west) == grid["width"] and round(south)-round(north) == grid["height"]):
        return {"resampleAlg": "near"}
    xscale = transform[1] * grid["width"] / (x1-x0)
    yscale = -transform[5] * grid["height"] / (y1-y0)
    return {"warpOptions": [f"XSCALE={xscale:.17g}", f"YSCALE={yscale:.17g}"]}


def align(name, grid, work_name, resampling="bilinear", *, legacy=False):
    """Warp 对齐到明确的像元边界。以 VRT 分块读取，避免生成多份大文件。"""
    source = open_raster(name)
    options = {"resampleAlg": resampling}
    if not legacy and resampling == "bilinear":
        options.update(_aligned_warp(source, grid) or {})
    warped = gdal.Warp(
        work_name + ".vrt",
        source,
        format="VRT",
        dstSRS=grid["wkt"],
        width=grid["width"],
        height=grid["height"],
        outputBounds=grid["extent"],
        outputType=gdal.GDT_Float32,
        dstNodata=NODATA,
        **options,
        errorThreshold=0.0,
        multithread=False,
        warpMemoryLimit=64,
    )
    if warped is None:
        raise ValueError("无法将输入对齐至月球网格")
    return warped


def strips(ds):
    # 同宽分条，连通分量可以跨越分块边缘。控制单次读取的内存。
    step = max(1, min(128, 1048576 // ds.RasterXSize))
    for y in range(0, ds.RasterYSize, step):
        yield (0, y, ds.RasterXSize, min(step, ds.RasterYSize - y))


def support_gap(req, mask, counts):
    """Count connected cells below the required multiplicity, including holes."""
    goal=req["support_goal"]
    # An observation mosaic and a stack of stereo pairs have different limits.
    # Bound the counts by the frozen sources (old stand-alone requests lack them).
    pairs=goal["basis"] in ("pairs","disjoint")
    cap=256 if pairs else 240
    sources=req.get("groups") if pairs else req.get("sources",req.get("inputs"))
    if isinstance(sources,list):
        cap=min(cap,len(sources))
    gaps=runpy.run_path(str(Path(__file__).with_name("coverage_metrics.py")))["GapCounter"]()
    for window in strips(mask):
        values=counts.ReadAsArray(*window)
        area=mask.ReadAsArray(*window)>0
        if np.any(area & (~np.isfinite(values)|(values>cap)|(values<0)|(values!=np.floor(values)))):
            raise ValueError(f"区内出现无效的支撑次数，本次应为 0–{cap} 的整数。请核对来源计数图")
        gaps.feed(area & (values<goal["repeat"]))
    return dict(goal,**gaps.report(req["grid"]["resolution_m"]))


def summarize(ds, mask=None, height=False, cdr=None, quality=None):
    n, inside = 0, 0
    original=None
    if cdr and "md5" in cdr:
        original=gdal.OpenEx("source.cub",gdal.OF_READONLY|gdal.OF_RASTER,allowed_drivers=["ISIS3"])
        if (not original or original.RasterCount!=1 or original.RasterXSize!=ds.RasterXSize or
                original.RasterYSize!=ds.RasterYSize or original.GetRasterBand(1).DataType!=gdal.GDT_Int16
                or original.GetRasterBand(1).GetScale()!=cdr["scale"] or original.GetRasterBand(1).GetOffset() not in (None,0)):
            raise ValueError("整型相机 CDR 的 GDAL 比例或尺寸与归档标签不一致")
        checksum=hashlib.md5(usedforsecurity=False)
    elif cdr:
        raw = np.memmap(
            "cdr.IMG", dtype="<i2", mode="r", offset=cdr["offset"], shape=(ds.RasterYSize, ds.RasterXSize)
        )
    low, high, total = math.inf, -math.inf, 0.0
    if mask is not None:
        # 也支持以科学环境的 python -I 独立启动。
        gaps = runpy.run_path(str(Path(__file__).with_name("coverage_metrics.py")))["GapCounter"]()
    for window in strips(ds) if mask is not None or original is not None else windows(ds):
        values, valid = pixels(ds, window)
        if quality is not None:
            quality.feed(*window[:2],values,valid)
        if cdr:
            x, y, w, h = window
            if original is not None:
                dn=original.GetRasterBand(1).ReadAsArray(*window)
                checksum.update(dn.astype("<i2",copy=False).tobytes())
            else:
                dn = raw[y : y + h, x : x + w]
            if not np.array_equal(valid, dn >= -32752):
                raise ValueError("CDR 导入前后的空值或特殊像元位置不一致")
            if not np.allclose(values[valid], dn[valid] * cdr["scale"], rtol=2e-7, atol=0):
                raise ValueError("CDR 导入后 I/F 与归档整数及缩放系数不一致")
        if mask is not None:
            area = mask.GetRasterBand(1).ReadAsArray(*window) == 1
            inside += int(area.sum())
            gaps.feed(area & ~valid)
            valid &= area
        else:
            inside += valid.size
        block = values[valid]
        if block.size:
            n += int(block.size)
            low, high = min(low, float(block.min())), max(high, float(block.max()))
            total += block.sum(dtype=np.float64)
    if original is not None and checksum.hexdigest()!=cdr["md5"]:
        raise ValueError("相机 CUB 整型像元摘要与内嵌 PDS 归档不符，不能按原始 CDR 继续")
    if not inside:
        raise ValueError("研究区内没有像元中心，请减小米/像元值或扩大范围")
    if not n:
        raise ValueError("没有有效像元，请检查影像、地形与研究区重叠，或检查立体匹配结果")
    if height and (low < -25000 or high > 25000):
        raise ValueError("高程超出 ±25 km，请核对米制相对高程、NoData、匹配误差和月球基准")
    return {
        "width": ds.RasterXSize,
        "height": ds.RasterYSize,
        "valid_pixels": n,
        "area_pixels": inside,
        "coverage_percent": round(100 * n / inside, 5),
        "min": low,
        "max": high,
        "mean": float(total / n),
        **(gaps.report(ds.GetGeoTransform()[1]) if mask is not None else {}),
    }


def preview(dataset):
    """仅供目视检查，显示拉伸不写回定量产品。"""
    width, height = dataset.RasterXSize, dataset.RasterYSize
    ratio = min(1, 768 / max(width, height))
    w, h = max(1, round(width * ratio)), max(1, round(height * ratio))
    band = dataset.GetRasterBand(1)
    data = band.ReadAsArray(buf_xsize=w, buf_ysize=h, buf_type=gdal.GDT_Float32)
    valid = np.isfinite(data) & (np.abs(data) < 1e29)
    valid &= band.GetMaskBand().ReadAsArray(buf_xsize=w, buf_ysize=h) != 0
    if not np.any(valid):
        return None
    lo, hi = np.percentile(data[valid].astype(np.float64), [2, 98])
    shown = np.zeros((h, w), dtype=np.uint8)
    shown[valid] = (
        127 if hi <= lo else np.clip(1 + (data[valid].astype(np.float64) - lo) * 254 / (hi - lo), 1, 255)
    )
    mem = gdal.GetDriverByName("MEM").Create("", w, h, 1, gdal.GDT_Byte)
    mem.GetRasterBand(1).WriteArray(shown)
    gdal.GetDriverByName("PNG").CreateCopy("preview.png", mem)
    return {"width": w, "height": h, "p02": float(lo), "p98": float(hi)}


def contributor_bands(n):
    # Bit 0 of band 1 is the first input of the frozen plan. Keep the high
    # bit unused so 65535 is unambiguously NoData, even with 15 valid inputs.
    return (n + 14) // 15


def contributor_raster(req):
    grid = req["grid"]
    n = len(req["sources"])
    out = gdal.GetDriverByName("GTiff").Create(
        "contributors.tif", grid["width"], grid["height"], contributor_bands(n),
        gdal.GDT_UInt16, options=[*OPTIONS, "INTERLEAVE=BAND"])
    out.SetGeoTransform(geotransform(grid))
    out.SetProjection(grid["wkt"])
    out.SetMetadata(dict(WORKBENCH_PRODUCT="contributors", WORKBENCH_RUN=req["run_id"],
                         INPUT_COUNT=str(n), BLEND=req["blend"], BIT_ENCODING="lsb15_v1"))
    for b in range(out.RasterCount):
        band = out.GetRasterBand(b + 1)
        band.SetNoDataValue(65535)
        band.SetDescription(f"Inputs {15*b+1}-{min(n, 15*b+15)}, LSB first")
    return out


class MosaicCache:
    """独立校验每块的浮点结果、覆盖次数和各输入贡献，进度文件只供界面显示。"""

    def __init__(self, req):
        run = Path.cwd().parent
        key = req["checkpoint_key"]
        if run.name != req["run_id"] or not re.fullmatch("[0-9a-f]{64}", key):
            raise ValueError("镶嵌检查点与本次运行不一致")
        self.root = run / "checkpoints" / "mosaic" / key
        if not self.root.is_dir() or self.root.resolve() != self.root:
            raise ValueError("镶嵌检查点目录无效")
        self.control = run / "request.json"
        grid = req["grid"]
        self.total = math.ceil(grid["width"] / BLOCK_SIZE) * math.ceil(grid["height"] / BLOCK_SIZE)
        self.header = struct.Struct(f"<{len(req['sources'])}I")
        self.bands = contributor_bands(len(req["sources"]))
        self.key = f"{key}:lsb15_v1:{gdal.VersionInfo()}:{np.__version__}".encode()
        self.reused = self.size = self.updated = 0

    def write(self, path, data):
        with tempfile.NamedTemporaryFile(dir=self.root, delete=False) as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(stream.name, path)

    def block(self, index, window, compute):
        path = self.root / f"{index:06d}.blk"
        x, y, w, h = window
        signature = self.key + struct.pack("<5I", index, x, y, w, h)
        # 摘要、每景有值数、Float32 像元值、UInt8 覆盖次数和逐景实际贡献位图。
        offset = 32 + self.header.size
        size = offset + w * h * (5 + 2*self.bands)
        raw = None
        if path.is_file() and not path.is_symlink() and path.stat().st_size == size:
            with path.open("rb") as stream:
                raw = stream.read(size)
        if raw and len(raw) == size and hashlib.sha256(signature + raw[32:]).digest() == raw[:32]:
            inputs = self.header.unpack_from(raw, 32)
            values = np.frombuffer(raw, "<f4", w * h, offset).reshape(h, w)
            counts = np.frombuffer(raw, "u1", w * h, offset + 4*w*h).reshape(h, w)
            bits = np.frombuffer(raw, "<u2", offset=offset + 5*w*h).reshape(self.bands, h, w)
            self.reused += 1
        else:
            values, counts, inputs, bits = compute()
            payload = (self.header.pack(*inputs) + values.astype("<f4", copy=False).tobytes()
                       + counts.tobytes() + bits.astype("<u2", copy=False).tobytes())
            self.write(path, hashlib.sha256(signature + payload).digest() + payload)
        self.size += size
        completed = index + 1
        pause = (
            completed < self.total
            and self.control.is_file()
            and not self.control.is_symlink()
            and json.loads(self.control.read_text()).get("action") == "pause"
        )
        if pause or completed == self.total or time.monotonic() - self.updated >= 0.4:
            progress = dict(completed=completed, total=self.total, bytes=self.size, reused=self.reused)
            self.write(self.root / "progress.json", json.dumps(progress).encode())
            self.updated = time.monotonic()
        if pause:
            raise SystemExit(77)
        return values, counts, inputs, bits


def blend_window(req, window, sources, terrain, mask):
    w, h = window[2:]
    area = mask.GetRasterBand(1).ReadAsArray(*window) == 1
    valid_area = area.copy()
    if terrain is not None:
        _, dem_valid = pixels(terrain, window)
        valid_area &= dem_valid
    total = np.zeros((h, w), dtype=np.float64)
    n = np.zeros((h, w), dtype=np.uint8)
    inputs = []
    bits = (np.zeros((contributor_bands(len(sources)), h, w), dtype="u2")
            if req["kind"] == "mosaic" else None)
    for i, ds in enumerate(sources):
        values, valid = pixels(ds, window)
        # 供相机插值的地形副本保留研究区外的边界像元。
        if req["kind"] != "reference":
            valid &= valid_area
        inputs.append(int((valid & area).sum()))
        use = valid if req.get("blend") != "first" else valid & (n == 0)
        if bits is not None:
            bits[i // 15][use] |= 1 << (i % 15)
        total[use] += values[use]
        n[valid] += 1
    if req.get("blend") != "first":
        more = n > 1
        total[more] /= n[more]
    total[n == 0] = NODATA
    if bits is not None:
        bits[:, n == 0] = 65535
    return total.astype(np.float32), n, inputs, bits


def render(req):
    grid, kind = req["grid"], req["kind"]
    mask = area_mask(grid)
    sources = [align(path, grid, f"source{i}", legacy=req.get("legacy_alignment", False))
               for i, path in enumerate(req["sources"])]
    if not sources:
        raise ValueError("未提供输入")
    terrain = align(req["terrain"], grid, "terrain", "near") if req.get("terrain") else None
    out = make_tiff("product.tif", grid)
    heights = kind in ("dem", "reference")
    out.SetMetadata(
        {
            "WORKBENCH_PRODUCT": kind,
            "WORKBENCH_RUN": req["run_id"],
            "LUNAR_RADIUS_M": "1737400",
            "QUALITY_STATUS": "not_evaluated",
            "SURFACE": req["surface"],
            "PIXEL_VALUES": req["unit"],
        }
    )
    if req.get("source_product"):
        out.SetMetadataItem("SOURCE_PRODUCT_ID", req["source_product"])
    if heights:
        out.SetMetadataItem("HEIGHT_REFERENCE", "sphere_1737400")
    if heights or kind == "error":
        out.GetRasterBand(1).SetUnitType("m")
    count = make_tiff("count.tif", grid, gdal.GDT_Byte) if kind == "mosaic" else None
    if count is not None:
        count.SetMetadata({"WORKBENCH_PRODUCT": "count", "WORKBENCH_RUN": req["run_id"]})
        attribution = contributor_raster(req)
        used = [0] * len(sources)
    contributors = [0] * len(sources)
    overlap = 0
    histogram = np.zeros(len(sources) + 1, dtype=np.int64)
    cache = MosaicCache(req) if kind == "mosaic" and "checkpoint_key" in req else None
    for index, window in enumerate(windows(out)):
        x, y = window[:2]
        if cache:
            total, n, inputs, bits = cache.block(
                index, window, lambda: blend_window(req, window, sources, terrain, mask)
            )
        else:
            total, n, inputs, bits = blend_window(req, window, sources, terrain, mask)
        for i, size in enumerate(inputs):
            contributors[i] += size
        overlap += int((n > 1).sum())
        out.GetRasterBand(1).WriteArray(total, x, y)
        if count is not None:
            histogram += np.bincount(n.ravel(), minlength=len(histogram))
            count.GetRasterBand(1).WriteArray(n, x, y)
            for b, packed in enumerate(bits, 1):
                attribution.GetRasterBand(b).WriteArray(packed, x, y)
            if req["blend"] == "first":
                for i, size in enumerate(inputs):
                    if size:
                        used[i] += int(np.count_nonzero(bits[i // 15][n > 0] & (1 << (i % 15))))
    if count is not None:
        count.FlushCache()
        count = None
        attribution.FlushCache()
        attribution = None
    out.FlushCache()
    out = None
    result = open_raster("product.tif")
    if (result.RasterXSize, result.RasterYSize) != (grid["width"], grid["height"]) or not np.allclose(
        result.GetGeoTransform(), geotransform(grid), rtol=0, atol=1e-7
    ):
        raise ValueError("输出文件网格与冻结方案不一致")
    stats = summarize(result, mask, heights)
    if kind == "mosaic":
        histogram[0] = stats["missing_pixels"]
        stats["source_count_histogram"] = histogram.tolist()
        stats["contributors"] = dict(encoding="lsb15_v1", bands=contributor_bands(len(sources)),
                                     blend=req["blend"], used=used if req["blend"] == "first" else contributors)
        if "support_goal" in req:
            stats["support_gap"]=support_gap(req,mask,open_raster("count.tif"))
    if cache:
        stats.update(reused_tiles=cache.reused, tile_count=cache.total)
    if kind == "reference":
        summarize(result, height=True)
    if kind == "mosaic" and any(v == 0 for v in contributors):
        raise ValueError("至少一幅待镶嵌影像在研究区没有有效像元，请复核来源和范围")
    if kind == "error" and stats["min"] < 0:
        raise ValueError("三角交会误差含无效负值")
    stats.update(
        input_pixels=contributors,
        overlap_pixels=overlap,
        preview=preview(result),
        projection=grid["name"],
        resolution_m=grid["resolution_m"],
    )
    return stats


def point_cells(xyz, radii, grid, *, indices=False, projected=False):
    """向量化与 production_grid 相同的月球投影，取各三维点所在的 DEM 像元。"""
    x, y, z = xyz
    radius = grid["radius_m"]
    if grid["name"] == "Moon_Equidistant_Cylindrical":
        lon0, lat0 = map(math.radians, grid["center_lonlat"])
        angle = (np.arctan2(y, x) - lon0 + np.pi) % (2 * np.pi) - np.pi
        east = radius * angle * math.cos(lat0)
        north = radius * np.arctan2(z, np.hypot(x, y))
    else:
        pole = 1 if grid["name"] == "Moon_North_Polar" else -1
        # x、y、z 为月固系坐标。在对跖点处没有有限投影坐标。
        with np.errstate(divide="ignore", invalid="ignore"):
            scale = 2 * radius / (radii + pole * z)
            east, north = scale * y, -pole * scale * x
    x0, y0, x1, y1 = grid["extent"]
    keep = (east >= x0) & (east < x1) & (north > y0) & (north <= y1)
    cols = np.floor((east[keep] - x0) / grid["resolution_m"]).astype(np.int64)
    rows = np.floor((y1 - north[keep]) / grid["resolution_m"]).astype(np.int64)
    rc = np.minimum(rows, grid["height"] - 1), np.minimum(cols, grid["width"] - 1)
    if projected:
        return *rc,keep,east[keep],north[keep]
    return (*rc,keep) if indices else rc


def point_cloud(name, grid=None, *, diagnostics=False):
    """ASP 的 Float32 XYZ 保存相对 POINT_OFFSET 的残差，零向量为空点。"""
    ds = gdal.OpenEx(name, gdal.OF_RASTER | gdal.OF_READONLY, allowed_drivers=["GTiff"])
    if not ds or ds.RasterCount != 4 or ds.RasterXSize * ds.RasterYSize > 720_000_000:
        raise ValueError("立体点云应为 ASP 的四波段 XYZ 与交会误差")
    raw = ds.GetMetadataItem("POINT_OFFSET")
    offset = np.array([float(v) for v in raw.split()] if raw else [0.0, 0.0, 0.0])
    if offset.shape != (3,) or not np.isfinite(offset).all():
        raise ValueError("点云原点偏移无效")
    support = None
    if grid:
        if diagnostics:
            helpers = runpy.run_path(str(Path(__file__).with_name("match_quality.py")))
            support = helpers["PointSupport"](grid)
        if grid.get("tiling"):
            # 大范围格网逐块读入磁盘映射。标记命中时只改临时掩膜。
            mask = area_mask(grid)
            area = np.memmap("occupied.bin", mode="w+", dtype=np.uint8,
                             shape=(grid["height"], grid["width"]))
            for x, y, w, h in windows(mask):
                area[y:y+h, x:x+w] = mask.ReadAsArray(x, y, w, h)
        else:
            area = area_mask(grid).ReadAsArray()
        region_pixels = int(np.count_nonzero(area))
        if not region_pixels:
            raise ValueError("研究区内没有 DEM 像元中心，请减小米/像元值或扩大范围")
    n, total, inside = 0, 0.0, 0
    for window in windows(ds):
        block = ds.ReadAsArray(*window).astype(np.float64)
        valid = np.all(np.isfinite(block), axis=0) & np.any(block[:3] != 0, axis=0) & (block[3] >= 0)
        xyz = block[:3, valid] + offset[:, None]
        radii = np.linalg.norm(xyz, axis=0)
        lunar = np.abs(radii - 1737400) <= 25000
        n += int(lunar.sum())
        total += float(block[3, valid][lunar].sum())
        if grid:
            rows, cols, keep = point_cells(xyz[:, lunar], radii[lunar], grid, indices=True)
            hits = area[rows, cols] > 0
            inside += int(hits.sum())
            if support is not None:
                support.add(rows[hits],cols[hits],block[3,valid][lunar][keep][hits])
            area[rows[hits], cols[hits]] = 2
    if not n:
        raise ValueError("点云没有落在月球参考半径附近的有效三维点")
    count = ds.RasterXSize * ds.RasterYSize
    result = {
        "width": ds.RasterXSize,
        "height": ds.RasterYSize,
        "valid_pixels": n,
        "area_pixels": count,
        "coverage_percent": round(100 * n / count, 5),
        "mean_intersection_error_m": total / n,
        "point_offset": offset.tolist(),
    }
    if grid:
        occupied = sum(int(np.count_nonzero(area[y:y+64] == 2)) for y in range(0, len(area), 64))
        result.update(inside_points=inside, occupied_cells=occupied, region_cells=region_pixels)
        if support is not None:
            result["intersection_m"] = support.save(area,make_tiff,windows)
            result["disparity"] = helpers["disparity"](Path(name).parent,windows)
            result["direct_percent"] = round(occupied*100/region_pixels,5)
            result["points_per_m2"] = inside/(region_pixels*grid["resolution_m"]**2)
    return result


def _projection_parameters(srs):
    """消除极点为真比例纬线与极点比例因子 1 之间的等价写法，保留中央经线及半球。"""
    params=dict(part[1:].split("=",1) for part in srs.ExportToProj4().split() if "=" in part)
    if params.get("proj")=="stere" and params.get("lat_ts") in ("90","-90") and params["lat_ts"]==params.get("lat_0"):
        params.pop("lat_ts")
        params.setdefault("k","1")
    return params


def stitch(req):
    """逐块裁掉外扩邻域，块边界完全由原始网格决定，保持 NoData。"""
    grid = req["grid"]
    edge, step = grid["tiling"]["edge"], grid["resolution_m"]
    cols, rows = math.ceil(grid["width"]/edge), math.ceil(grid["height"]/edge)
    ordered = grid["tiling"].get("active")
    if ordered is not None and (not ordered or len(ordered)!=grid["tiling"]["count"]
            or ordered!=sorted(set(ordered)) or min(ordered)<0 or max(ordered)>=cols*rows):
        raise ValueError("有效分块编号重复、缺失或越界")
    expected = []
    for i in (ordered if ordered is not None else range(cols*rows)):
        x,y = (i%cols)*edge,(i//cols)*edge
        expected.append([x,y,min(edge,grid["width"]-x),min(edge,grid["height"]-y)])
    if [tile["window"] for tile in req["tiles"]] != expected:
        raise ValueError("分块不完整或顺序有误，无法合并")
    expected_srs=osr.SpatialReference()
    expected_srs.ImportFromWkt(grid["wkt"])
    # ASP 与工作台对同一月球基准使用不同名称，比较规范化投影及参数。
    canonical=_projection_parameters(expected_srs)
    for index, target in enumerate(req["outputs"]):
        # Empty cores stay NoData. Only the internal stitch raster is sparse,
        # the delivered product still goes through normal mask/CRS validation.
        out = make_tiff(target, grid, sparse=ordered is not None)
        for tile in req["tiles"]:
            name = tile["names"][index]
            x, y, w, h = tile["window"]
            src = open_raster(name)
            actual=src.GetSpatialRef()
            if not actual.IsSame(expected_srs) and (not canonical or _projection_parameters(actual)!=canonical):
                raise ValueError(f"{name} 与冻结的月球投影不符，未拼接")
            geo = src.GetGeoTransform()
            if not np.allclose([geo[1], -geo[5]], [step, step], rtol=1e-7, atol=1e-8):
                raise ValueError("分块分辨率与冻结网格不符")
            west, north = grid["extent"][0]+x*step, grid["extent"][3]-y*step
            col, row = (west-geo[0])/step, (geo[3]-north)/step
            if (abs(col-round(col))>1e-5 or abs(row-round(row))>1e-5
                    or min(round(col),round(row))<0
                    or round(col)+w>src.RasterXSize or round(row)+h>src.RasterYSize):
                raise ValueError(f"{name} 的像元边界与冻结网格不符，已停止合并")
            for i in range(0, h, BLOCK_SIZE):
                for j in range(0, w, BLOCK_SIZE):
                    values, valid = pixels(src, (round(col)+j, round(row)+i, min(BLOCK_SIZE,w-j), min(BLOCK_SIZE,h-i)))
                    out.GetRasterBand(1).WriteArray(np.where(valid,values,NODATA).astype(np.float32),x+j,y+i)
        out.FlushCache()
        out = None


def main():
    gdal.UseExceptions()
    ogr.UseExceptions()
    osr.UseExceptions()
    gdal.SetCacheMax(128 * 1024**2)
    req = json.loads(Path("request.json").read_text())
    if req["kind"] == "stitch":
        stitch(req)
        return
    if req["kind"] == "stereo":
        stats = point_cloud(req["sources"][0], req["grid"], diagnostics=req.get("diagnostics",False))
    elif req["kind"] == "cube":
        ds = open_raster(req["sources"][0], cube=True)
        qc = None
        if req.get("sensor") in ("nac","shadowcam"):
            qc = runpy.run_path(str(Path(__file__).with_name("sensor_quality.py")))["CubeQuality"](
                ds.RasterXSize,ds.RasterYSize,req["sensor"],req["unit"])
        stats = summarize(ds, cdr=req.get("cdr"),quality=qc)
        if qc:
            summary,quality = qc.report()
            if sum(summary["special"].values())+stats["valid_pixels"]!=stats["area_pixels"]:
                raise ValueError("特殊像元数量与有效掩膜不一致")
            stats["sensor_quality"] = summary
            Path("quality.json").write_text(json.dumps(quality,separators=(",",":"),allow_nan=False))
        if req.get("cdr"):
            stats["cdr_scale_checked"] = req["cdr"]["scale"]
        stats["preview"] = preview(ds)
    else:
        stats = render(req)
    stats["gdal_version"] = gdal.VersionInfo("RELEASE_NAME")
    Path("validated.json").write_text(json.dumps(stats, allow_nan=False))
    print(f"有效像元 {stats['valid_pixels']}/{stats['area_pixels']}，覆盖 {stats['coverage_percent']:.3f}%")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, MemoryError, OverflowError) as exc:
        sys.exit("栅格处理失败 " + str(exc)[:1800])
