"""同一等面积网格上的分区计划。核心格互斥，外扩区只用于邻域读取。"""
import math
from dataclasses import dataclass

from .compute_resources import MIB, capacity
from .domain import ValidationError

MAX_ACTIVE = 1024
MAX_CANDIDATES = 4096
DEFAULTS = dict(mode="auto", size_km=100, rows=2, cols=2, overlap_m=0, sample_m=0,
                workers=1, memory_mb=512, batch_size=50)


def validate(options=None):
    if options is None:
        options = {}
    if not isinstance(options, dict) or options.keys() - DEFAULTS.keys() - {"edits"}:
        raise ValidationError("分区参数无效，请重置分区方案")
    opts = DEFAULTS | options
    if opts["mode"] not in ("auto", "size", "grid"):
        raise ValidationError("请选择自动分区、按边长或按行列分区")
    for field, label, low, high in (
        ("rows", "分区行数", 1, 128), ("cols", "分区列数", 1, 128),
        ("workers", "并行数", 1, 4), ("memory_mb", "内存预算（MiB）", 64, 16384),
        ("batch_size", "每批影像数", 1, 1000),
    ):
        if type(opts[field]) is not int or not low <= opts[field] <= high:
            raise ValidationError(f"{label}请填 {low} 至 {high} 之间的整数")
    for field, label, low, high in (
        ("size_km", "分块边长（公里）", .01, 5000),
        ("overlap_m", "边缘外扩（米）", 0, 100000), ("sample_m", "采样间距（米）", 0, 100000),
    ):
        if type(opts[field]) not in (int, float) or not low <= opts[field] <= high:
            raise ValidationError(f"{label}请填 {low} 至 {high} 之间的数值")
    edits = options.get("edits", [])
    if not isinstance(edits, list) or len(edits) > 128:
        raise ValidationError("手动调整最多 128 步，请重置后改用行列分区")
    opts["edits"] = []
    for edit in edits:
        if (not isinstance(edit, dict) or set(edit) != {"action", "ids"}
                or edit["action"] not in ("split", "merge")):
            raise ValidationError("手动分区只支持细分和合并")
        ids = edit["ids"]
        if (not isinstance(ids, list) or not 1 <= len(ids) <= 256
                or any(not isinstance(k, str) or not 1 <= len(k) <= 64 for k in ids)
                or len(set(ids)) != len(ids)):
            raise ValidationError("每次请选择 1 至 256 个不同分块")
        opts["edits"].append(dict(action=edit["action"], ids=list(ids)))
    return opts


@dataclass
class Plan:
    grid: object
    options: dict
    tiles: list
    rows: int
    cols: int
    overlap_px: int
    minimum_pad: int
    workers: int
    memory_mb_estimate: int

    def description(self):
        return dict(grid=self.grid.description(), tiles=self.tiles, options=self.options, count=len(self.tiles),
                    rows=self.rows, cols=self.cols, overlap_px=self.overlap_px,
                    minimum_pad=self.minimum_pad, workers=self.workers,
                    memory_mb_estimate=self.memory_mb_estimate)


def _windows(x, y, width, height, rows, cols, edge=None):
    """按行列平分到整数像元。指定物理边长时仅末行、末列缩短。"""
    def cuts(length, n):
        return [i*edge if edge else i*length//n for i in range(n)] + [length]

    xs, ys = cuts(width, cols), cuts(height, rows)
    for row in range(rows):
        for col in range(cols):
            yield row+1, col+1, [x+xs[col], y+ys[row], xs[col+1]-xs[col], ys[row+1]-ys[row]]


def _layout(grid, opts, pad, max_pixels):
    w, h = grid.w, grid.h
    edge = None
    if opts["mode"] == "grid":
        rows, cols = opts["rows"], opts["cols"]
        if rows > h or cols > w:
            raise ValidationError(f"分析网格为 {h} 行 × {w} 列，请减少分区行列数或调小采样间距")
    elif opts["mode"] == "size":
        edge = math.floor(opts["size_km"]*1000/grid.scale)
        if not edge:
            raise ValidationError(f"边长小于一个采样格，请增至至少 {math.ceil(grid.scale)/1000:g} 公里或调小采样间距")
        rows, cols = math.ceil(h/edge), math.ceil(w/edge)
    else:
        # 自动布局由网格与用户预算确定，不随暂时空闲内存变化，便于重开和续算。
        minimum = math.ceil(max(w, h)/math.isqrt(MAX_ACTIVE))
        target = max(minimum, min(384, math.floor(100000/grid.scale)))
        while target > minimum and min(w, target+2*pad)*min(h, target+2*pad) > max_pixels:
            target = max(minimum, target//2)
        rows, cols = math.ceil(h/target), math.ceil(w/target)
    if rows*cols > MAX_CANDIDATES or max(rows, cols) > 128:
        raise ValidationError(f"预计 {rows} 行 × {cols} 列，请增大分块边长、减少行列数或切换自动分区")
    return rows, cols, edge


def _edit(windows, edits, cells):
    for step, edit in enumerate(edits, 1):
        if not windows.keys() >= set(edit["ids"]):
            raise ValidationError(f"第 {step} 步引用的分块已改变，请撤销该步或清空手动调整")
        group = [(k, windows.pop(k)) for k in edit["ids"]]
        if edit["action"] == "split":
            for key, (x, y, w, h) in group:
                if w == h == 1:
                    raise ValidationError(f"{key} 已是单个采样格，调小采样间距后才能继续细分")
                parts = _windows(x, y, w, h, min(2, h), min(2, w))
                for i, (_, _, window) in enumerate(parts, 1):
                    if cells(window):
                        windows[f"{key}.{i}"] = window
        else:
            if len(group) < 2:
                raise ValidationError("合并时请至少选中两个相邻分块")
            x = min(v[0] for _, v in group)
            y = min(v[1] for _, v in group)
            w = max(v[0]+v[2] for _, v in group) - x
            h = max(v[1]+v[3] for _, v in group) - y
            # 已有矩形互不重叠。只有完全拼满外接矩形时才可合并。
            if w*h != sum(v[2]*v[3] for _, v in group):
                raise ValidationError("只能合并拼成完整矩形的相邻分块，请补选缺少的分块或撤销合并")
            windows[f"M{step}"] = [x, y, w, h]
        if len(windows) > MAX_ACTIVE:
            raise ValidationError(f"细分后超过 {MAX_ACTIVE} 块，请减少细分数量")


def _padded(window, grid, pad):
    x, y, w, h = window
    left, top = max(0, x-pad), max(0, y-pad)
    return [left, top, min(grid.w, x+w+pad)-left, min(grid.h, y+h+pad)-top]


def build(grid, options=None, *, minimum_pad=0):
    if type(minimum_pad) is not int or minimum_pad < 0:
        raise ValidationError("必需邻域宽度应为非负整数")
    opts = validate(options)
    pad = max(minimum_pad, math.ceil(opts["overlap_m"]/grid.scale))
    # 估算坐标、索引、合并掩膜等全区数组及每个读取窗口的采样和质量分析数组。
    # 这是工作集预算，不涵盖库本身、GDAL 子进程或其他工作台任务。
    shared = grid.w*grid.h*90
    per_worker, per_pixel = 24*MIB, 256
    budget = opts["memory_mb"]*MIB
    rows, cols, edge = _layout(grid, opts, pad, (budget-shared-per_worker)//per_pixel)
    mask = grid.expand(grid.inside)

    def cells(window):
        x, y, w, h = window
        return int(mask[y:y+h, x:x+w].sum())

    windows = {f"R{r}C{c}": v for r, c, v in _windows(0, 0, grid.w, grid.h, rows, cols, edge) if cells(v)}
    if len(windows) > MAX_ACTIVE:
        raise ValidationError(f"研究区内有 {len(windows)} 块，最多 {MAX_ACTIVE} 块，请增大边长或减少行列数")
    _edit(windows, opts["edits"], cells)

    tiles = []
    west, _, _, north = grid.extent
    total_read = required_read = largest = core = 0
    for key, window in sorted(windows.items(), key=lambda item: (item[1][1], item[1][0])):
        x, y, w, h = window
        read = _padded(window, grid, pad)
        total_read += read[2]*read[3]
        required_read += math.prod(_padded(window, grid, minimum_pad)[2:])
        largest = max(largest, read[2]*read[3])
        core += w*h
        extent = [west+x*grid.scale, north-(y+h)*grid.scale, west+(x+w)*grid.scale, north-y*grid.scale]
        tiles.append(dict(id=key, window=window, read=read,
                          cells=cells(window), extent=extent))
    if not tiles or sum(tile["cells"] for tile in tiles) != grid.n:
        raise ValidationError("分区无法覆盖研究区，请重置方案并核对采样间距")
    if total_read > max(16*core, 2*required_read):
        raise ValidationError("边缘外扩产生过多重复读取，请缩小外扩距离或增大分块")
    host = capacity(".", probe_gpu=False)
    if host["ram_mib"]:
        budget = min(budget, host["available_mib"]*MIB)
    worker_cost = per_worker + largest*per_pixel
    workers = min(opts["workers"], host["cpu"], len(tiles), (budget-shared)//worker_cost)
    if workers < 1:
        minimum = math.ceil((shared+worker_cost)/MIB)
        raise ValidationError(f"当前分区预计至少需要 {minimum} MiB，可用预算 {budget//MIB} MiB。"
                              "请降低分块边长、增大采样间距、减少外扩或释放内存后提高预算")
    return Plan(grid, opts, tiles, rows, cols, pad, minimum_pad, workers,
                math.ceil((shared+worker_cost*workers)/MIB))
