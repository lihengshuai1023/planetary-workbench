"""在用户的 YOLO 环境中运行。只读取工作副本，不修改用户的 crater.py、模型或环境。"""
import argparse
import csv
from contextlib import ExitStack
import importlib.util
import json
import math
import os
from pathlib import Path
import sys
import tempfile

COLUMNS = ["id", "x", "y", "w", "h", "conf", "r"]
# 用户 utils.nms_crater 的四个输入表，顺序为小块、跨小块边界、大块、跨大块边界。
LABELS = ("notoverlaplabels.txt", "overlap.txt", "bignotoverlaplabels.txt", "bigoverlap.txt")


def options():
    p = argparse.ArgumentParser(description="在各正射影像原像元网格上检测撞击坑")
    p.add_argument("--source", required=True, type=Path)
    p.add_argument("--conf", type=float, default=0.3)
    p.add_argument("--iou", type=float, default=0.7)
    p.add_argument("--imgsz", type=int, default=640)
    p.add_argument("--max-det", type=int, default=1000)
    p.add_argument("--tile", type=int, default=640)
    p.add_argument("--large-tile", type=int, default=5000)
    p.add_argument("--min-aspect", type=float, default=0.7)
    p.add_argument("--max-aspect", type=float, default=1.43)
    p.add_argument("--stretch", choices=("auto", "percentile", "none"), default="auto")
    p.add_argument("--low", type=float, default=1)
    p.add_argument("--high", type=float, default=99.5)
    p.add_argument("--device", choices=("auto", "cpu", "cuda:0"), default="auto")
    p.add_argument("--threads", type=int, default=4)
    p.add_argument("--draw", action="store_true")
    p.add_argument("images", type=Path, nargs="+")
    return p.parse_args()


def notify(message):
    target = Path(".progress.json")
    tmp = target.with_suffix(".tmp")
    tmp.write_text(json.dumps({"message":message}, ensure_ascii=False), encoding="utf-8")
    tmp.replace(target)
    print(message, flush=True)


def load_detector(source, settings, tmp):
    # 在导入模型之前配置临时目录。Ultralytics 要求 YOLO_CONFIG_DIR 的父目录可写。
    os.environ.update(YOLO_CONFIG_DIR=str(tmp), YOLO_OFFLINE="true", YOLO_AUTOINSTALL="false",
                      MPLCONFIGDIR=str(tmp/"matplotlib"), OMP_NUM_THREADS=str(settings.threads))
    if settings.device == "cpu":
        os.environ["CUDA_VISIBLE_DEVICES"] = "-1"
    import torch
    torch.set_num_threads(settings.threads)
    if settings.device == "auto":
        settings.device = "cuda:0" if torch.cuda.is_available() else "cpu"
    if settings.device == "cuda:0" and not torch.cuda.is_available():
        raise ValueError("当前 YOLO 环境无法使用 CUDA 设备 0，请切换为 auto 或 cpu")
    # 由用户脚本按原有逻辑载入 v8x.pt 和 utils.py。不调用写死了推理参数的 main()。
    source = source.resolve(strict=True)
    sys.path.insert(0, str(source.parent))
    spec = importlib.util.spec_from_file_location("user_crater", source)
    detector = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(detector)
    if Path(sys.modules["utils"].__file__).resolve() != source.with_name("utils.py"):
        raise ValueError("未加载与 crater.py 配套的 utils.py")
    # 本机 Ultralytics 的 select_device 会在初始化 CPU 推理器时再次设置线程数。
    from ultralytics.utils import torch_utils
    torch_utils.NUM_THREADS = settings.threads
    print(f"推理设备 {settings.device} · CPU 线程数 {settings.threads}", flush=True)
    return detector


def read_pixels(band, x, y, width, height, max_side=None):
    import numpy as np
    from osgeo import gdal

    scale = max(1, max(width, height)/max_side) if max_side else 1
    args = (x, y, width, height, max(1, round(width/scale)), max(1, round(height/scale)))
    image = band.ReadAsArray(*args)
    mask = np.isfinite(image)
    if not (band.GetMaskFlags() & gdal.GMF_ALL_VALID):
        mask &= band.GetMaskBand().ReadAsArray(*args) != 0
    nodata = band.GetNoDataValue()
    if nodata is not None:
        mask &= image != nodata
    elif band.DataType == gdal.GDT_Byte:
        # 本机 ShadowCam 正射显示图有效灰度为 1–255，未必显式声明 0 为空值。
        mask &= image != 0
    if np.issubdtype(image.dtype, np.floating):
        mask &= image > -3e38  # ISIS 的特殊像元
    return image, mask


def scaled(data, valid, limits):
    import numpy as np
    if limits is None:
        return np.where(valid, data, 0).astype(np.uint8)
    lo, hi = limits
    out = np.zeros(data.shape, np.uint8)
    if hi > lo:
        pixels = data[valid].astype(np.float64)
        out[valid] = np.clip(1 + 254*(pixels-lo)/(hi-lo), 1, 255).astype(np.uint8)
    return out


def _full_range(band, width, height):
    """抽样全空或单值时才分块确认，避免细条、稀疏有效区被等距采样跳过。"""
    lo, hi = math.inf, -math.inf
    for y in range(0, height, 1024):
        for x in range(0, width, 1024):
            data, valid = read_pixels(band, x, y, min(1024, width-x), min(1024, height-y))
            if valid.any():
                values = data[valid]
                lo, hi = min(lo, float(values.min())), max(hi, float(values.max()))
    return (lo, hi) if lo <= hi else (0., 0.)


def image_info(path, settings):
    import numpy as np
    from osgeo import gdal

    ds = gdal.Open(str(path), gdal.GA_ReadOnly)
    gt = ds.GetGeoTransform(can_return_null=True)
    if (ds.GetDriver().ShortName != "GTiff" or ds.RasterCount != 1 or not ds.GetProjection()
            or not gt or not all(math.isfinite(v) for v in gt) or gt[1]*gt[5] == gt[2]*gt[4]):
        raise ValueError(f"{path.name} 需要有投影和有效仿射变换的单波段正射 GeoTIFF")
    band = ds.GetRasterBand(1)
    if gdal.DataTypeIsComplex(band.DataType):
        raise ValueError("不支持复数影像")
    byte = band.DataType == gdal.GDT_Byte
    if settings.stretch == "none" and not byte:
        raise ValueError("仅 8 位影像支持不拉伸，其他影像请使用 auto 或 percentile")
    limits = None
    if settings.stretch == "percentile" or not byte:
        sample, valid = read_pixels(band, 0, 0, ds.RasterXSize, ds.RasterYSize, 4096)
        values = sample[valid]
        if values.size:
            lo, hi = np.percentile(values, [settings.low, settings.high])
            if hi <= lo:
                lo, hi = values.min(), values.max()
            limits = float(lo), float(hi)
        else:
            limits = (0., 0.)
        if limits[0] == limits[1] and max(ds.RasterXSize, ds.RasterYSize) > 4096:
            limits = _full_range(band, ds.RasterXSize, ds.RasterYSize)
    return ds, limits


def windows(width, height, tile, large):
    # 主网格保留不满整块的右边缘和底边。跨缝半步网格仅用于跨越主网格分界的检测。
    for size, group in ((tile, 0), (large, 2)):
        if not size or (group and min(width, height) < size):
            continue
        half = size // 2
        for dy, dx in ((0, 0), (half, half), (0, half), (half, 0)):
            for y in range(dy, height-dy, size):
                for x in range(dx, width-dx, size):
                    yield size, x, y, dx, dy, group + int(bool(dx or dy))


def _bounds(x, y, w, h, width, height):
    # 表内的中心以左上像元外角为原点。右、下边恰落在像元边界时不含外侧像元。
    if min(w, h) <= 0:
        return None
    x0, y0 = math.floor(round(x-w/2, 8)), math.floor(round(y-h/2, 8))
    x1, y1 = math.ceil(round(x+w/2, 8)), math.ceil(round(y+h/2, 8))
    if 0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height:
        return x0, y0, x1, y1


def candidate(coords, confidence, window, valid, settings):
    size, x, y, dx, dy, group = window
    precision = 6 if group % 2 else 4
    if not all(map(math.isfinite, coords)) or not 0 <= confidence <= 1:
        raise ValueError("模型返回了无效的检测框或置信度")
    rows, cols = valid.shape
    # 先查模型坐标，避免越界部分被小数位舍入抹去。允许单精度归一化误差。
    u, v, du, dv = coords
    if min(u-du/2, v-dv/2, cols/size-u-du/2, rows/size-v-dv/2) < -1e-7:
        return None
    cx, cy, w, h = (round(v, precision)*size for v in coords)
    if not (w > 0 and h > 0 and settings.min_aspect <= w/h <= settings.max_aspect):
        return None
    if (dx and abs(cx-dx) >= w/2) or (dy and abs(cy-dy) >= h/2):
        return None
    # 整个输出框都必须有效。整块和带填充的边缘块使用相同的四边检查。
    box = round(x+cx, 1), round(y+cy, 1), round(w, 1), round(h, 1)
    bounds = _bounds(box[0]-x, box[1]-y, box[2], box[3], cols, rows)
    if not bounds:
        # 较大切片先对归一化数值取整，可能使原本恰好贴边的框越界。
        box = round(x+u*size, 1), round(y+v*size, 1), round(du*size, 1), round(dv*size, 1)
        bounds = _bounds(box[0]-x, box[1]-y, box[2], box[3], cols, rows)
    if not bounds:
        return None
    x0, y0, x1, y1 = bounds
    if valid[y0:y1, x0:x1].all():
        return *box, round(confidence, 3)


def infer(ds, limits, detector, settings, streams, progress):
    import numpy as np

    width, height = ds.RasterXSize, ds.RasterYSize
    band = ds.GetRasterBand(1)
    args = width, height, settings.tile, settings.large_tile
    before = 0
    total = sum(1 for _ in windows(*args))
    for i, window in enumerate(windows(*args), 1):
        size, x, y, _, _, group = window
        if i == 1 or i == total or i % 5 == 0:
            notify(f"{progress} · 分块 {i}/{total} · 已提取 {before} 个候选")
        image, valid = read_pixels(band, x, y, min(width-x, size), min(height-y, size))
        if not valid.any():
            continue
        pixels = scaled(image, valid, limits)
        if pixels.max() < 30 or pixels[valid].min() == pixels.max():
            continue
        rgb = np.zeros((size, size, 3), np.uint8)
        rgb[:pixels.shape[0], :pixels.shape[1]] = pixels[..., None]
        result = detector.model(rgb, conf=settings.conf, iou=settings.iou, imgsz=settings.imgsz,
                                device=settings.device, max_det=settings.max_det, verbose=False)[0]
        for coords, confidence in zip(result.boxes.xywhn.tolist(), result.boxes.conf.tolist(), strict=True):
            row = candidate(coords, confidence, window, valid, settings)
            if row and row[0] < width and row[1] < height and min(row[2:4]) > 0:
                streams[group].write(" ".join(map(str, row))+"\n")
                before += 1
    return before


def export(path, raw, ds, limits, draw):
    """消除原 NMS 提前退出时重复写入的首行，连续编号并保留原算法的 r 列定义。"""
    width, height = ds.RasterXSize, ds.RasterYSize
    if draw:
        from PIL import Image, ImageDraw
        canvas = Image.fromarray(scaled(*read_pixels(ds.GetRasterBand(1), 0, 0, width, height, 2048),
                                        limits)).convert("RGB")
        painter = ImageDraw.Draw(canvas)
        sx, sy = canvas.width/width, canvas.height/height
    seen = set()
    band = ds.GetRasterBand(1)
    with raw.open(encoding="utf-8", newline="") as src, path.with_suffix(".csv").open("x", newline="") as dst:
        writer = csv.writer(dst)
        writer.writerow(COLUMNS)
        reader = csv.DictReader(src, strict=True)
        if reader.fieldnames != COLUMNS:
            raise ValueError("原始检测表列名与 MatchCrater 不一致")
        for item in reader:
            try:
                if None in item or None in item.values():
                    raise ValueError
                values = [float(item[k]) for k in COLUMNS[1:]]
                x, y, w, h, score, radius = values
                if (not all(map(math.isfinite, values)) or min(w, h, radius) <= 0
                        or not 0 <= score <= 1 or not (0 <= x < width and 0 <= y < height)):
                    raise ValueError
            except ValueError as exc:
                raise ValueError(f"原始检测表第 {reader.line_num} 行无效，请核对坐标、尺寸和置信度") from exc
            if (x,y,w,h) in seen:
                continue
            bounds = _bounds(x, y, w, h, width, height)
            if not bounds:
                continue
            x0, y0, x1, y1 = bounds
            if not read_pixels(band, x0, y0, x1-x0, y1-y0)[1].all():
                continue
            writer.writerow([len(seen), *values])
            seen.add((x,y,w,h))
            if draw:
                painter.rectangle(((x-w/2)*sx, (y-h/2)*sy, (x+w/2)*sx, (y+h/2)*sy), outline="red")
    if draw:
        canvas.save(path.with_suffix(".png"))
    return len(seen)


def detect(path, settings, detector, tmp, progress):
    ds, limits = image_info(path, settings)
    with ExitStack() as stack:
        streams = [stack.enter_context((tmp / (path.name + label)).open("x")) for label in LABELS]
        before = infer(ds, limits, detector, settings, streams, progress)
    table = tmp/(path.name+".csv")
    if before:
        notify(progress + " · 正在合并分块并去除重复检测")
        folder = str(tmp) + os.sep
        detector.nms_crater(path.name, folder, folder)
    else:
        # 各版本的外部去重程序对零行输入处理不同。空表同样保留表头和可选预览。
        table.write_text(",".join(COLUMNS)+"\n", encoding="utf-8")
    count = export(path, table, ds, limits, settings.draw)
    info = dict(size=[ds.RasterXSize, ds.RasterYSize], count=count, device=settings.device,
                stretch=limits, before_nms=before)
    Path("."+path.stem+".json").write_text(json.dumps(info), encoding="utf-8")
    notify(f"{progress} · 完成，共 {count} 个候选坑" if count else f"{progress} · 没有有效候选坑，已保存空表")


def main():
    settings = options()
    notify("正在载入本机 YOLO 撞击坑模型")
    with tempfile.TemporaryDirectory(dir=Path.cwd(), prefix=".detection-") as work:
        tmp = Path(work)
        detector = load_detector(settings.source, settings, tmp)
        from osgeo import gdal
        gdal.UseExceptions()
        gdal.SetCacheMax(256*1024**2)
        for i, path in enumerate(settings.images, 1):
            with tempfile.TemporaryDirectory(dir=tmp) as tables:
                detect(path, settings, detector, Path(tables), f"正在检测 {i}/{len(settings.images)} · {path.name}")


if __name__ == "__main__":
    main()
