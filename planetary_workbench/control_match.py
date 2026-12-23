"""控制网前端计算，在科学环境中用 -I -B 独立执行，输入影像只读。

特征 ID 是每景特征表的行号。每景只建立一次特征表，各像对共用同一坐标。
几何误差为局部二维模型的双向预测误差，不代表相机交会或平差精度。
"""

import base64
import hashlib
import io
import tempfile
import itertools
import json
import math
import os
import sys
from pathlib import Path

if __name__ == "__main__":
    for key in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
        os.environ[key] = "1"
    os.environ.update(GDAL_PAM_ENABLED="NO", GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR", PROJ_NETWORK="OFF")

try:
    import cv2 as cv
    import numpy as np
    from osgeo import gdal
except ImportError as exc:
    if __name__ == "__main__":
        sys.exit("控制网需要当前科学环境提供 OpenCV、NumPy 和 GDAL · " + str(exc)[:300])
    raise


DRIVERS = {".cub": "ISIS3", ".tif": "GTiff", ".tiff": "GTiff", ".img": "PDS"}
MAX_LEVEL_PIXELS = 20_000_000
MAX_PAIR = 6000
# ISIS SpecialPixel.h 的有效整数范围。Float32/64 特殊值在量级筛选中剔除。
ISIS_LIMITS = {
    "uint8": (1, 254), "int8": (-126, 127), "uint16": (3, 65522), "int16": (-32752, 32767),
    "int32": (-2147483632, 2147483647), "uint32": (3, 4294967282),
}


def write_json(name, data):
    path = Path(name)
    tmp = path.with_suffix(".tmp")
    with tmp.open("x", encoding="utf8") as stream:
        json.dump(data, stream, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    tmp.replace(path)


def open_image(path):
    driver = DRIVERS.get(path.suffix.lower())
    if not driver or not path.is_absolute() or path.resolve() != path or not path.is_file():
        raise ValueError("需要本地常规 CUB、GeoTIFF 或 PDS IMG 文件")
    try:
        ds = gdal.OpenEx(str(path), gdal.OF_READONLY | gdal.OF_RASTER, allowed_drivers=[driver])
    except RuntimeError:
        ds = None
    if not ds:
        raise ValueError(f"无法按 {driver} 读取，请先处理为单波段 ISIS3 CUB 或 GeoTIFF")
    if ds.RasterCount != 1:
        raise ValueError("只支持单波段影像，请先选择单个波段")
    if any(Path(p).resolve() != path for p in ds.GetFileList() or []):
        raise ValueError("影像依赖其他文件，请先转换成自包含的单波段影像")
    band = ds.GetRasterBand(1)
    if band.GetColorTable() is not None or gdal.DataTypeIsComplex(band.DataType):
        raise ValueError("请先转换为无调色板的单波段实数影像")
    w, h = ds.RasterXSize, ds.RasterYSize
    if min(w, h) < 1 or max(w, h) > 500_000 or w * h > 1_000_000_000:
        raise ValueError("影像尺寸超限，请先裁切研究区")
    return ds


def read_valid(ds, window):
    band = ds.GetRasterBand(1)
    data = band.ReadAsArray(*window)
    valid = np.isfinite(data) & (data > -1e29) & (data < 1e29)
    nd = band.GetNoDataValue()
    if nd is not None:
        valid &= data != nd
    if not (band.GetMaskFlags() & gdal.GMF_ALL_VALID):
        valid &= band.GetMaskBand().ReadAsArray(*window) != 0
    driver = ds.GetDriver().ShortName
    if driver == "ISIS3" or (driver == "PDS" and data.dtype == np.int16):
        bounds = ISIS_LIMITS.get(data.dtype.name)
        if bounds:
            valid &= (data >= bounds[0]) & (data <= bounds[1])
    return data, valid


def header_request(request):
    gdal.UseExceptions()
    gdal.SetCacheMax(16*1024**2)
    result = {}
    for key,path in request["headers"].items():
        try:
            ds = open_image(Path(path))
            wkt = ds.GetProjectionRef()
            gt = ds.GetGeoTransform(can_return_null=True)
            if wkt and len(wkt.encode())<=16384 and gt:
                result[key] = dict(wkt=wkt,gt=gt,size=[ds.RasterXSize,ds.RasterYSize])
        except (RuntimeError,ValueError,OSError):
            continue
        finally:
            ds = None
    write_json("headers.json",result)


def window_request(request):
    """Original sample grid, no resampling, even at the edges of the image."""
    gdal.UseExceptions()
    gdal.SetCacheMax(32*1024**2)
    cv.setNumThreads(1)
    results = []
    side = request["side"]
    if type(side) is not int or side not in (1, 33, 65, 129, 257, 513):
        raise ValueError("原图小窗边长无效")
    for item in request["windows"]:
        ds = open_image(Path(item["path"]))
        w,h = ds.RasterXSize, ds.RasterYSize
        if (w,h) != (item["width"],item["height"]):
            raise ValueError("影像尺寸已有变化")
        x,y = (math.floor(item[key]+.5) for key in ("sample","line"))
        if not (0 <= x < w and 0 <= y < h):
            raise ValueError("影像坐标越界")
        nx,ny = min(side,w),min(side,h)
        left,top = max(0,min(w-nx,x-side//2)),max(0,min(h-ny,y-side//2))
        data,valid = read_valid(ds, (left,top,nx,ny))
        ds = None
        pixel = data[y-top,x-left].item() if valid[y-top,x-left] else None
        result = dict(left=left, top=top, width=nx, height=ny, sample=x, line=y, raw=pixel,
                      valid_pixels=int(valid.sum()))
        if side > 1:
            grey = stretch(np.where(valid, data.astype(np.float32), np.nan))
            ok,png = cv.imencode(".png",grey)
            if not ok:
                raise ValueError("无法编码原图小窗")
            result["png"] = base64.b64encode(png).decode("ascii")
        results.append(result)
    write_json("windows.json", results)


def read_level(ds):
    """逐块排除无效样本后做整数倍面积缩减。用同一比例保留狭长条带的形状。"""
    w, h = ds.RasterXSize, ds.RasterYSize
    factor = math.ceil(math.sqrt(w * h / MAX_LEVEL_PIXELS))
    width, height = w // factor, h // factor
    if min(width, height) < 1:
        raise ValueError("影像过于狭长，请先裁切")
    level = np.full((height, width), np.nan, dtype=np.float32)
    block = 2048 // factor
    for top in range(0, height, block):
        for left in range(0, width, block):
            nx, ny = min(block, width - left), min(block, height - top)
            window = (left * factor, top * factor, nx * factor, ny * factor)
            data,valid = read_valid(ds, window)
            out = level[top:top + ny, left:left + nx]
            if factor == 1:
                np.copyto(out, data, where=valid, casting="unsafe")
            else:
                # 无效区不填零参与均值。至少八成原始像素有效时才保留该单元。
                shape = (ny, factor, nx, factor)
                count = valid.reshape(shape).sum(axis=(1, 3), dtype=np.int32)
                data[~valid] = 0
                total = data.reshape(shape).sum(axis=(1, 3), dtype=np.float64)
                np.divide(total, count, out=out, where=count >= .8 * factor * factor)
    return level, factor


def stretch(data):
    """无效区灰度为 0。局部稳健拉伸也适用于低亮度、高位深或含负值的影像。"""
    good = np.isfinite(data)
    grey = np.zeros(data.shape, dtype=np.uint8)
    if not good.any():
        return grey
    values = data[good]
    lo, hi = np.percentile(values[::max(1, len(values) // 500_000)], [1, 99])
    if hi <= lo:
        lo, hi = float(values.min()), float(values.max())
    if hi > lo:
        values = np.clip((values - lo) * (254.0 / (hi - lo)), 0, 254)
        grey[good] = (values + 1).astype(np.uint8)
    else:
        grey[good] = 127
    return grey


def preview(level, factor, w, h, index):
    scale = min(1, 2048 / max(w, h))
    size = (max(1, round(w * scale)), max(1, round(h * scale)))
    # 预览只用于定位。对高纵横比条带限制长边，仍保留原始影像宽高供坐标换算。
    # 从原图域的预览像元中心取样。最后不足一个缩减单元的边缘也计入预览宽高。
    cols = ((np.arange(size[0]) + .5) * w / (size[0] * factor)).astype(int)
    rows = ((np.arange(size[1]) + .5) * h / (size[1] * factor)).astype(int)
    small = level[np.ix_(np.minimum(rows, len(level) - 1), np.minimum(cols, level.shape[1] - 1))]
    ok, encoded = cv.imencode(".png", stretch(small))
    if not ok:
        raise ValueError("生成影像预览失败")
    with Path(f"{index}.png").open("xb") as stream:
        stream.write(encoded.tobytes())


def detect(level, factor, limit):
    """各块带重叠边界计算 SIFT，仅接受中心在本块的点，按空间格轮流取强响应。"""
    height, width = level.shape
    tiles_x, tiles_y = math.ceil(width / 768), math.ceil(height / 768)
    budget = max(40, math.ceil(limit * 3 / (tiles_x * tiles_y)))
    settings = dict(nfeatures=budget * 2, contrastThreshold=.02, edgeThreshold=12)
    try:
        sift = cv.SIFT_create(**settings, enable_precise_upscale=True)
    except (cv.error, TypeError):
        sift = cv.SIFT_create(**settings)  # 兼容旧版 OpenCV。
    candidates = []
    for iy in range(tiles_y):
        for ix in range(tiles_x):
            x0, x1 = ix * width // tiles_x, (ix + 1) * width // tiles_x
            y0, y1 = iy * height // tiles_y, (iy + 1) * height // tiles_y
            x, y = max(0, x0 - 64), max(0, y0 - 64)
            tile = level[y:y1 + 64, x:x1 + 64]
            if min(tile.shape) < 16 or np.count_nonzero(np.isfinite(tile)) < 64:
                continue
            grey = stretch(tile)
            mask = (grey > 0).astype(np.uint8)
            if np.ptp(grey[mask != 0]) == 0:
                continue
            distance = cv.distanceTransform(np.pad(mask, 1), cv.DIST_L2, 5)[1:-1, 1:-1]
            points, desc = sift.detectAndCompute(grey, (distance >= 4).astype(np.uint8))
            chosen = set()
            for i in sorted(range(len(points)), key=lambda k: -points[k].response):
                k = points[i]
                px, py = k.pt
                col, row = round(px), round(py)
                if (not (x0 <= x + px < x1 and y0 <= y + py < y1) or
                        (col, row) in chosen or distance[row, col] < max(4, 1.6 * k.size)):
                    continue
                # SIFT 会在同一位置返回多种主方向。只保留其中一个量测。
                chosen.add((col, row))
                candidates.append((k.response, px + x, py + y, desc[i].copy()))
                if len(chosen) >= budget:
                    break
    if not candidates:
        return np.empty((0, 2)), np.empty((0, 128), dtype=np.float32)
    candidates.sort(key=lambda k: (-k[0], k[2], k[1]))
    cell = max(24, math.sqrt(width * height * 8 / limit))
    counts = {}
    occupied = set()
    ranked = []
    for i, (_, x, y, _) in enumerate(candidates):
        # 同一峰在相邻块内的拟合坐标可能恰好分居块缝两侧。
        pixel = (round(x), round(y))
        if pixel in occupied:
            continue
        occupied.add(pixel)
        key = (int(x / cell), int(y / cell))
        rank = counts.get(key, 0)
        ranked.append((rank, i))
        counts[key] = rank + 1
    selected = [candidates[i] for _, i in sorted(ranked)[:limit]]
    # 原图和缩减图均以首个像元中心为 (0, 0)，需补偿缩减后的半像元偏移。
    xy = (np.array([[x, y] for _, x, y, _ in selected]) + .5) * factor - .5
    return xy, np.stack([d for _, _, _, d in selected])


def extract(record, index, limit):
    path = Path(record["path"])
    try:
        ds = open_image(path)
        width, height = ds.RasterXSize, ds.RasterYSize
        level, factor = read_level(ds)
        metadata = dict(width=width, height=height, driver=ds.GetDriver().ShortName, factor=factor)
        metadata["space"] = ("map_raster" if ds.GetSpatialRef() and ds.GetGeoTransform(can_return_null=True)
                             else "unprojected_cube" if metadata["driver"] == "ISIS3" else "unverified_raster")
        ds = None
        preview(level, factor, width, height, index)
        xy, descriptors = detect(level, factor, limit)
        metadata.update(features=len(xy))
        return metadata, xy, descriptors
    except (ValueError, OSError, RuntimeError, cv.error) as exc:
        raise ValueError(f"{path.name} · {exc}") from exc


def nearest_two(d):
    """每行最小、次小平方距离。等距时保留最小索引，次小值仍含并列项。"""
    index = d.argmin(axis=1)
    pos = np.arange(len(index)), index
    first = d[pos]
    d[pos] = np.inf
    second = d.min(axis=1)
    d[pos] = first
    return index, first, second


def mutual(a, b):
    """每块同时更新两侧的两名最近邻。避免整幅 12000×12000 距离矩阵常驻。"""
    an = np.sum(a * a, axis=1)
    bn = np.sum(b * b, axis=1)
    forward = np.empty(len(a), dtype=np.int32)
    a2 = np.empty(len(a), dtype=np.float32)
    reverse = np.zeros(len(b), dtype=np.int32)
    b1 = np.full(len(b), np.inf, dtype=np.float32)
    b2 = b1.copy()
    for start in range(0, len(a), 512):
        block = slice(start, start + 512)
        d = a[block] @ b.T
        d *= -2
        d += an[block, None]
        d += bn[None, :]
        np.maximum(d, 0, out=d)
        forward[block], _, a2[block] = nearest_two(d)
        indices, first, second = nearest_two(d.T)
        better = first < b1
        b2 = np.where(better, np.minimum(b1, second), np.minimum(b2, first))
        b1[better] = first[better]
        reverse[better] = indices[better] + start
    left = np.flatnonzero(reverse[forward] == np.arange(len(a)))
    right = forward[left]
    # 互配的最小距离相同，因此较小的次近距离对应较差的比值。全等描述子记为 1。
    second = np.minimum(a2[left], b2[right])
    ratio = np.sqrt(np.divide(b1[right], second, out=np.ones_like(second), where=second > 0))
    keep = np.argsort(ratio, kind="stable")[:MAX_PAIR]
    return left[keep], right[keep], ratio[keep]


def residual(xy, target, matrix):
    p = xy @ matrix[:2, :2].T + matrix[:2, 2]
    den = xy @ matrix[2, :2] + matrix[2, 2]
    projected = np.full_like(p, np.nan)
    np.divide(p, den[:, None], out=projected, where=np.abs(den[:, None]) > 1e-10)
    return np.linalg.norm(projected - target, axis=1)


def geometry(a, b, ratio, model, tolerance):
    """只用有区分度的候选估计模型，但为全部互配保留原始几何误差。"""
    minimum = 5 if model == "affine" else 6
    seed = ratio <= .95
    empty = np.full(len(a), np.nan)
    if seed.sum() < minimum:
        return None, empty, f"近邻比不超过 0.95 的互配少于 {minimum} 个，无法可靠估计模型"
    x, y = a[seed], b[seed]
    try:
        if model == "affine":
            matrix, _ = cv.estimateAffine2D(
                x, y, method=cv.RANSAC, ransacReprojThreshold=tolerance,
                maxIters=5000, confidence=.999, refineIters=10,
            )
            if matrix is not None:
                matrix = np.vstack((matrix, [0, 0, 1]))
        else:
            matrix, _ = cv.findHomography(
                x, y, method=cv.RANSAC, ransacReprojThreshold=tolerance, maxIters=5000, confidence=.999,
            )
        if matrix is None or not np.isfinite(matrix).all() or np.max(np.abs(matrix)) > 1e20:
            return None, empty, "无法估计非退化的几何模型"
        inverse = np.linalg.inv(matrix)
        err = np.maximum(residual(a, b, matrix), residual(b, a, inverse))
        err[err > 1e20] = np.nan
        inliers = seed & (err <= tolerance)
        if inliers.sum() < minimum:
            return None, empty, "双向几何检核后支持模型的量测过少"
        for xy in (a[inliers], b[inliers]):
            major, minor = np.linalg.svd(xy - xy.mean(axis=0), compute_uv=False)
            if minor < max(1e-3, major * 1e-5):
                return None, empty, "量测近似共线，几何模型退化"
        return matrix.tolist(), err, ""
    except (cv.error, np.linalg.LinAlgError):
        return None, empty, "几何模型退化，无法反算匹配误差"


def match(features, left, right, model, tolerance):
    a, da = features[left]
    b, db = features[right]
    result = dict(left=left, right=right, model=model, matrix=None, note="", matches=[])
    if min(len(a), len(b)) < 2:
        result["note"] = "影像有效纹理不足，无法进行双向近邻匹配"
        return result
    ia, ib, ratio = mutual(da, db)
    if not len(ia):
        result["note"] = "影像间没有双向最近邻互配"
        return result
    matrix, err, note = geometry(a[ia], b[ib], ratio, model, tolerance)
    matches = [
        [int(i), int(j), *a[i].tolist(), *b[j].tolist(), float(r), float(e) if np.isfinite(e) else None]
        for i, j, r, e in zip(ia, ib, ratio, err)
    ]
    if len(ia) == MAX_PAIR:
        note = (note + " " if note else "") + "保留近邻比最小的 6000 个候选"
    result.update(matrix=matrix, matches=matches, note=note)
    return result


def _hash(data):
    return hashlib.sha256(data).hexdigest()


def _key(*data):
    return _hash(json.dumps(data,sort_keys=True,allow_nan=False,separators=(",",":")).encode())


class Checkpoints:
    """Independent image and edge commits. Never write through the retry parent."""
    def __init__(self, request):
        self.path = Path(request["cache"]) if request.get("cache") else None
        self.prior = Path(request["resume"]) if request.get("resume") else None
        self.recipe = _key(_hash(Path(__file__).read_bytes()),cv.__version__,np.__version__,
                           gdal.VersionInfo(),sys.version,str(sys.executable))
        self.count = {"images":0, "pairs":0}
        if self.path:
            if self.path.resolve()!=self.path or self.path.parent!=Path.cwd().parent:
                raise ValueError("断点目录与当前运行不符")
            self.path.mkdir(mode=0o700,exist_ok=True)
        if self.prior and (self.prior.resolve()!=self.prior or not self.path
                           or self.prior.parent.parent!=self.path.parent.parent or self.prior.name!="cache"):
            raise ValueError("断点来源与当前任务不符")

    def read(self, name, key):
        if not self.prior:
            return None
        path=self.prior/name
        info=path.with_suffix(".commit")
        try:
            if (path.is_symlink() or info.is_symlink() or not path.is_file() or not info.is_file()
                    or info.stat().st_size>512 or not 0<path.stat().st_size<32*1024**2):
                return None
            token,sha=info.read_text().split()
            if token==key:
                data=path.read_bytes()
                if _hash(data)==sha:
                    return data
        except (ValueError,OSError):
            pass
        return None

    def write(self, name, key, payload):
        if not self.path:
            return
        path=self.path/name
        for final,data in ((path,payload),(path.with_suffix(".commit"),(key+" "+_hash(payload)).encode())):
            with tempfile.NamedTemporaryFile(dir=self.path,delete=False) as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            Path(f.name).replace(final)

    def image(self,record,index,limit):
        key=_key(self.recipe,record.get("sha256"),record["path"],index,limit)
        name=f"image-{index}.npz"
        preview_path=Path(f"{index}.png")
        cached=self.read(name,key)
        if cached:
            try:
                with np.load(io.BytesIO(cached),allow_pickle=False) as z:
                    info=json.loads(z["info"].item())
                    xy,desc=z["xy"],z["desc"]
                    png=z["png"].tobytes()
                    if (xy.shape!=(info["features"],2) or desc.shape[0]!=len(xy) or
                            not png.startswith(b"\x89PNG\r\n\x1a\n") or len(xy)>limit):
                        raise ValueError()
                preview_path.write_bytes(png)
                self.write(name,key,cached)
                self.count["images"]+=1
                return info,xy,desc,_hash(cached)
            except (KeyError,ValueError,OSError,TypeError):
                pass
        info,xy,desc=extract(record,index,limit)
        if not self.path:
            return info,xy,desc,None
        stream=io.BytesIO()
        np.savez(stream,info=json.dumps(info),xy=xy,desc=desc,png=np.frombuffer(preview_path.read_bytes(),dtype="uint8"))
        blob=stream.getvalue()
        self.write(name,key,blob)
        return info,xy,desc,_hash(blob)

    def pair(self, left, right, features, hashes, info, model, tolerance, limit):
        name=f"pair-{left}-{right}.json"
        key=_key(self.recipe,left,right,hashes[left],hashes[right],model,tolerance,limit)
        cached=self.read(name,key)
        if cached:
            try:
                result=json.loads(cached)
                if (result["left"],result["right"])==(left,right) and not result.get("failed"):
                    self.count["pairs"]+=1
                    self.write(name,key,cached)
                    return result
            except (KeyError,ValueError,TypeError):
                pass
        # RANSAC and feature extraction must not depend on earlier cache hits.
        cv.setRNGSeed(0)
        try:
            result=match(features,left,right,model,tolerance)
        except (cv.error,RuntimeError,ValueError,np.linalg.LinAlgError) as exc:
            return dict(left=left,right=right,model=model,matrix=None,matches=[],failed=True,
                        note="匹配失败，可单独重试 · "+str(exc)[:300])
        rows=result["matches"]
        if len(rows)>limit:
            result["observed"]=len(rows)
            # Round-robin over both images, in order of descriptor quality.
            seen={}
            ranked=[]
            for k,m in enumerate(rows):
                cells=[(i,int((x+.5)*8/info[i]["width"]),int((y+.5)*8/info[i]["height"]))
                       for i,x,y in ((left,m[2],m[3]),(right,m[4],m[5]))]
                ranked.append((max(seen.get(c,0) for c in cells),k))
                for c in cells:
                    seen[c]=seen.get(c,0)+1
            keep={k for _,k in sorted(ranked)[:limit]}
            result["matches"]=[m for k,m in enumerate(rows) if k in keep]
            result["note"]+=f" · 双侧分格保留 {limit}/{len(rows)} 个候选"
        if self.path:
            self.write(name,key,json.dumps(result,allow_nan=False,separators=(",",":")).encode())
        return result


def preview_request(request):
    """Read just the display samples for imported, externally measured tracks."""
    gdal.UseExceptions()
    gdal.SetCacheMax(64*1024**2)
    metadata=[]
    for i,image in enumerate(request["images"]):
        write_json("progress.json",dict(message=f"生成第 {i+1} 景原图预览",completed=i))
        ds=open_image(Path(image["path"]))
        w,h=ds.RasterXSize,ds.RasterYSize
        ratio=min(1,2048/max(w,h))
        size=(max(1,round(w*ratio)),max(1,round(h*ratio)))
        data,valid=read_valid(ds,(0,0,w,h,*size))
        ok,png=cv.imencode(".png",stretch(np.where(valid,data,np.nan)))
        if not ok:
            raise ValueError("无法生成导入预览")
        Path(f"{i}.png").write_bytes(png.tobytes())
        driver=ds.GetDriver().ShortName
        space=("map_raster" if ds.GetSpatialRef() and ds.GetGeoTransform(can_return_null=True)
               else "unprojected_cube" if driver=="ISIS3" else "unverified_raster")
        metadata.append(dict(width=w,height=h,features=0,driver=driver,space=space,factor=1))
        ds=None
    write_json("matches.json",dict(images=metadata,pairs=[],algorithm="导入独立原像量测 · CSV"))

def run(request):
    gdal.UseExceptions()
    gdal.SetCacheMax(96 * 1024**2)
    cv.setNumThreads(1)
    cv.setRNGSeed(0)
    cv.ocl.setUseOpenCL(False)
    if not hasattr(cv, "SIFT_create"):
        raise ValueError("当前 OpenCV 不提供 SIFT，请检查科学环境")
    images = request["images"]
    opts = request.get("options", {})
    limit = opts.get("features", 4000)
    model = opts.get("model", "affine")
    tolerance = opts.get("tolerance", 4)
    if (not 2 <= len(images) <= 64 or type(limit) is not int or not 500 <= limit <= 12000
            or model not in ("affine", "homography") or type(tolerance) not in (int, float)
            or not .25 <= tolerance <= 100):
        raise ValueError("影像数量或匹配参数无效")
    n = len(images)
    edges = request.get("edges")
    if edges is None:
        edges = list(itertools.combinations(range(n),2))
    if not edges or len(edges)>768 or len(set(map(tuple,edges)))!=len(edges) or any(not 0<=a<b<n for a,b in edges):
        raise ValueError("像对连接计划无效")
    per_pair = request.get("max_matches",MAX_PAIR)
    if not 1<=per_pair<=MAX_PAIR or per_pair*len(edges)>480000:
        raise ValueError("像对候选预算超限，请减少连接数")
    cache = Checkpoints(request)
    total = n + len(edges)
    features, metadata, pairs, hashes = [], [], [], []

    def progress(message):
        write_json("progress.json", dict(completed=len(features) + len(pairs), total=total, message=message, reused=cache.count))

    for index, record in enumerate(images):
        progress(f"提取影像 {index + 1}/{n} 的 SIFT 特征")
        cv.setRNGSeed(0)
        info, xy, descriptors, token = cache.image(record, index, limit)
        hashes.append(token)
        features.append((xy, descriptors))
        metadata.append(info)
    for left, right in edges:
        progress(f"匹配第 {left + 1} 景与第 {right + 1} 景，进行双向几何检核")
        pairs.append(cache.pair(left,right,features,hashes,metadata,model,tolerance,per_pair))
    progress("已完成匹配，正在保存候选量测")
    display = "仿射" if model == "affine" else "单应"
    algorithm = (
        f"分块 SIFT · 双向 L2 最近邻 · {display} RANSAC · 双向最大预测误差（原图像素）"
        f" · OpenCV {cv.__version__} · GDAL {gdal.VersionInfo('RELEASE_NAME')} · NumPy {np.__version__}"
    )
    write_json("matches.json", dict(images=metadata, pairs=pairs, algorithm=algorithm, reused=cache.count))


if __name__ == "__main__":
    try:
        request = json.loads(Path("request.json").read_text(encoding="utf8"))
        if "headers" in request:
            header_request(request)
        elif request.get("preview_only"):
            preview_request(request)
        elif "windows" in request:
            window_request(request)
        else:
            run(request)
    except Exception as exc:
        sys.exit("控制网影像读取或匹配失败 · " + str(exc)[:1000])
