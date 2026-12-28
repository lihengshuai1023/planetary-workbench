"""所有实算分支使用相同的月球米制像元边界和研究区掩膜。"""

import math
from itertools import pairwise

from .domain import MOON_CRS, ValidationError
from .meridian_regions import POLAR_KINDS, high_latitude, polar_lonlat_bounds, projected_geometry

RADIUS = MOON_CRS["radius_m"]
MAX_PIXELS = 100_000_000
MAX_EDGE = 32768
MAX_POINTS = 32768
MAX_RESOLUTION = 1000
MAX_TILED_EDGE = 131072
MAX_TILED_PIXELS = 2_000_000_000
MAX_TILES = 512
TILE_SIZES = (128, 256, 512, 1024, 2048, 4096, 8192)


def interpolation_grid(grid):
    """给 ASP 反投影保留真实高程邻域，最终交付仍使用原研究区边界。"""
    padding = grid.get("reference_padding",4)
    d = padding * grid["resolution_m"]
    x0, y0, x1, y1 = grid["extent"]
    padded={
        **grid,
        "extent": [round(v, 4) for v in (x0 - d, y0 - d, x1 + d, y1 + d)],
        "width": grid["width"] + 2 * padding,
        "height": grid["height"] + 2 * padding,
    }
    if grid.get("tiling"):
        edge=grid["tiling"]["edge"]
        # A dense snapshot (including legacy plans) has no sparse key. Keep
        # its padded checkpoint numbering whenever that dense layout fits.
        dense=math.ceil(padded["width"]/edge)*math.ceil(padded["height"]/edge)
        context=padded if "active" in grid["tiling"] or dense>MAX_TILES else dict(padded,mask=None)
        padded["tiling"]=layout(context,edge,support=padding)
    return padded


def pixel_size(value):
    if type(value) not in (int, float) or not 0.1 <= value <= MAX_RESOLUTION or round(value, 4) != value:
        raise ValidationError(f"分辨率为 0.1–{MAX_RESOLUTION} 米/像元，最多四位小数")
    return float(value)


def region_center(bounds):
    w, e = bounds["west"], bounds["east"]
    lon = (w + e + (360 if w > e else 0)) / 2
    return [lon - 360 if lon > 180 else lon, (bounds["south"] + bounds["north"]) / 2]


def projection(bounds):
    """极区用月球极地立体投影，其他区域以中心纬线作标准纬线。"""
    west, east = bounds["west"], bounds["east"]
    south, north = bounds["south"], bounds["north"]
    lon, lat = region_center(bounds)
    if not high_latitude(bounds) and (east - west + (360 if west > east else 0) > 180 or north - south > 90):
        raise ValidationError("此范围无法统一投影。请缩小至经度跨度 ≤180°、纬度跨度 ≤90°，或在南北纬 60° 以外选择极区")
    return _projection(lon, lat)


def polar_projection(pole):
    """极区框选使用绘制视图的投影，外接经纬范围可跨越接缝或含极点。"""
    if pole not in ("north", "south"):
        raise ValidationError("极区矩形缺少有效的南北极标识")
    return _projection(0, 90 if pole == "north" else -90)


def _projection(lon, lat):
    if abs(lat) >= 60:
        pole = 1 if lat > 0 else -1
        name = "Moon_North_Polar" if pole > 0 else "Moon_South_Polar"
        proj = f"+proj=stere +lat_0={pole * 90} +k=1 +lon_0=0"
        params = (
            f'PROJECTION["Polar_Stereographic"],PARAMETER["latitude_of_origin",{pole * 90}],'
            'PARAMETER["central_meridian",0],PARAMETER["scale_factor",1]'
        )

        def project(x, y):
            rho = 2 * RADIUS * math.tan(math.radians(90 - pole * y) / 2)
            # ±180° 必须精确重合。轴上舍入残差也会让向外取整多出一列或一行。
            return [0.0 if x % 180 == 0 else rho * math.sin(math.radians(x)),
                    0.0 if x % 180 == 90 else -pole * rho * math.cos(math.radians(x))]
    else:
        name = "Moon_Equidistant_Cylindrical"
        proj = f"+proj=eqc +lat_ts={lat} +lon_0={lon}"
        params = (
            f'PROJECTION["Equirectangular"],PARAMETER["standard_parallel_1",{lat}],'
            f'PARAMETER["central_meridian",{lon}]'
        )

        def project(x, y):
            dx = x - lon
            if abs(dx) > 180:
                dx = (dx + 180) % 360 - 180
            return [RADIUS * math.radians(dx) * math.cos(math.radians(lat)), RADIUS * math.radians(y)]

    wkt = (
        f'PROJCS["{name}",GEOGCS["Moon 2000",DATUM["D_Moon_2000",SPHEROID["Moon",1737400,0]],'
        'PRIMEM["Reference meridian",0],UNIT["degree",0.0174532925199433]],'
        f'{params},PARAMETER["false_easting",0],PARAMETER["false_northing",0],UNIT["metre",1]]'
    )
    return name, proj + f" +R={RADIUS} +units=m +no_defs", wkt, project


def _geographic_mask(geometry, project, res):
    parts = geometry["coordinates"]
    if geometry["type"] == "Polygon":
        parts = [parts]
    points = []

    def ring(vertices):
        # 经纬度矩形的纬线在极地投影中是圆弧，不能只投四个角。
        out = []

        def edge(a, b, start, end, depth=0):
            mid = [(a[i] + b[i]) / 2 for i in (0, 1)]
            xy = project(*mid)
            chord = [(start[i] + end[i]) / 2 for i in (0, 1)]
            if len(out) + len(points) >= MAX_POINTS or depth > 18:
                raise ValidationError("研究区投影边界过于密集，请分区或降低输出分辨率")
            if math.dist(xy, chord) > res * 0.1:
                edge(a, mid, start, xy, depth + 1)
                edge(mid, b, xy, end, depth + 1)
            elif not out or start != out[-1]:
                out.append(start)

        for a, b in pairwise(vertices):
            edge(a, b, project(*a), project(*b))
        if len(out) < 3:
            raise ValidationError("投影后研究区环退化")
        if out[-1] != out[0]:
            out.append(out[0])
        points.extend(out)
        return out

    polygons = [[ring(vertices) for vertices in part] for part in parts]
    return polygons, points


def _project_grid(region, resolution):
    if not region or region.get("coordinate_system") != MOON_CRS:
        raise ValidationError("请先保存月球研究区，才能确定输出投影和裁切范围")
    res = pixel_size(resolution)
    if region.get("kind") in POLAR_KINDS:
        from .polar_rectangle import lonlat

        pole = region["pole"]
        name, proj, wkt, _ = polar_projection(pole)
        x0, y0, x1, y1 = region["extent"]
        center = lonlat((x0 + x1) / 2, (y0 + y1) / 2, pole)
        # 掩膜保留原始框选直边，只有输出栅格的外边界向外取整至像元。
        native = projected_geometry(region)
        polygons = [native["coordinates"]] if native["type"] == "Polygon" else native["coordinates"]
        points = [p for part in polygons for r in part for p in r]
    elif band := polar_lonlat_bounds(region):
        pole, paths = band
        name, proj, wkt, project = polar_projection(pole)
        center = [0, 90 if pole == "north" else -90]
        polygons, points = _geographic_mask(paths, project, res)
    else:
        bounds = region["bounds"]
        if high_latitude(bounds) and bounds["east"] - bounds["west"] > 180:
            raise ValidationError("高纬区域跨越半周，请在「研究区」明确选择经纬度矩形或极区绘制后重新保存")
        name, proj, wkt, project = projection(bounds)
        center = region_center(bounds)
        polygons, points = _geographic_mask(region.get("unwrapped", region["geometry"]), project, res)
    xs, ys = zip(*points)
    left, bottom = math.floor(min(xs) / res), math.floor(min(ys) / res)
    right, top = math.ceil(max(xs) / res), math.ceil(max(ys) / res)
    width, height = right - left, top - bottom
    if min(width, height) <= 0:
        raise ValidationError("输出网格为空，请检查研究区边界")
    return {
        "name": name,
        "center_lonlat": center,
        "proj": proj,
        "wkt": wkt,
        "resolution_m": res,
        "width": width,
        "height": height,
        "radius_m": RADIUS,
        "extent": [round(x * res, 4) for x in (left, bottom, right, top)],
        "mask": {"type": "MultiPolygon", "coordinates": polygons},
    }


def _fits(grid):
    width, height = grid["width"], grid["height"]
    return max(width, height) <= MAX_EDGE and width * height <= MAX_PIXELS


def _scoped_grid(region, resolution, partition_scope=None):
    grid=_project_grid(region,resolution)
    if partition_scope is not None:
        from .production_scope import resolve,clip
        grid=clip(grid,resolve(region,partition_scope))
    return grid


def _suggest_grid(region, grid):
    """按边长和总像元数估算，再用同一投影和向外取整规则验证建议值。"""
    width, height = grid["width"], grid["height"]
    factor = max(width / MAX_EDGE, height / MAX_EDGE, math.sqrt(width * height / MAX_PIXELS))
    estimate = grid["resolution_m"] * factor
    scale = 100 if estimate < 1 else 10
    # 地理边界的加密精度随像元大小变化，直接按原尺寸等比缩小可能仍超限。
    for step in range(3):
        candidate = min(MAX_RESOLUTION, (math.ceil(estimate * scale) + step) / scale)
        try:
            trial = _scoped_grid(region, candidate, grid.get("partition_scope"))
        except ValidationError:
            return None
        if _fits(trial):
            return {key: trial[key] for key in ("resolution_m", "width", "height")}
        if candidate >= MAX_RESOLUTION:
            break
    return None


class GridLimitError(ValidationError):
    def __init__(self, kind, grid, suggestion):
        width, height, res = grid["width"], grid["height"], grid["resolution_m"]
        field = "DEM 米/像元" if kind == "dem" else "影像米/像元"
        self.issue = dict(kind=kind, width=width, height=height, resolution_m=res,
                          max_edge=MAX_EDGE, max_pixels=MAX_PIXELS, suggestion=suggestion)
        if max(width, height) <= MAX_TILED_EDGE and width*height <= MAX_TILED_PIXELS:
            self.issue["tiling"] = layout(grid, 8192)
        message = f"输出网格 {width} × {height} 超出范围。"
        if suggestion:
            message += f"建议将「{field}」从 {res:g} 改为 {suggestion['resolution_m']:g}，再检查方案。"
        if "tiling" in self.issue:
            message+=f"保留 {res:g} 米/像元可选择分块处理（预计 {self.issue['tiling']['count']} 块），或在「研究区」缩小范围并保存。"
        else:
            message+=f"如需保留 {res:g} 米/像元，请在「研究区」缩小范围并保存。"
        super().__init__(message)


def _active_tiles(grid, edge, rows, cols, support):
    """Conservative core intersections. Include the terrain read margin even inside holes."""
    if not grid.get("mask") or rows * cols == 1:
        return None
    try:
        import shapely as sh
        from shapely.geometry import shape
    except ImportError:
        return None
    geometry = shape(grid["mask"])
    if geometry.is_empty or not geometry.is_valid:
        # The raster validator will diagnose invalid boundaries. Never drop work on that basis.
        return None
    step = grid["resolution_m"]
    west, _, _, north = grid["extent"]
    width, height = grid["width"], grid["height"]
    # All potentially valid pixel centres plus another quarter pixel against rounding.
    inset = (.25 - support) * step
    sh.prepare(geometry)
    active = []
    def visit(x, y, stop_x, stop_y):
        if len(active) > MAX_TILES:
            return
        box = sh.box(west+x*edge*step+inset, north-min(height,stop_y*edge)*step+inset,
                     west+min(width,stop_x*edge)*step-inset, north-y*edge*step-inset)
        if not geometry.intersects(box):
            return
        if stop_x == x+1 and stop_y == y+1:
            active.append(y*cols+x)
        elif geometry.covers(box):
            if len(active)+(stop_y-y)*(stop_x-x) > MAX_TILES:
                raise ValidationError(f"有效分块超过 {MAX_TILES} 块。请增大分块边长或减少选块")
            active.extend(j*cols+i for j in range(y,stop_y) for i in range(x,stop_x))
        elif stop_x-x > stop_y-y:
            mid = (x+stop_x)//2
            visit(x,y,mid,stop_y)
            visit(mid,y,stop_x,stop_y)
        else:
            mid = (y+stop_y)//2
            visit(x,y,stop_x,mid)
            visit(x,mid,stop_x,stop_y)
    visit(0,0,cols,rows)
    if not active:
        raise ValidationError("所选范围没有可用格心，请减小米/像元或扩大选区")
    return sorted(active) if len(active)<rows*cols else None


def layout(grid, edge, *, support=0):
    if type(edge) is not int or edge not in TILE_SIZES:
        raise ValidationError("请使用 128–8192 之间的二次幂作为分块边长")
    if type(support) is not int or support < 0:
        raise ValidationError("地形分块邻域需为非负整数格，请重新检查方案")
    width, height = grid["width"], grid["height"]
    cols, rows = math.ceil(width / edge), math.ceil(height / edge)
    if max(width, height) > MAX_TILED_EDGE or width * height > MAX_TILED_PIXELS:
        raise ValidationError("分块合并后单边最多 131072 像元，总量最多 20 亿像元。请增大米/像元值或缩小研究区")
    active = _active_tiles(grid,edge,rows,cols,support)
    count = len(active) if active is not None else cols*rows
    if count > MAX_TILES:
        raise ValidationError(f"有效分块超过 {MAX_TILES} 块。请增大分块边长或缩小研究区")
    blocks = dict(edge=edge, cols=cols, rows=rows, count=count)
    if active is not None:
        blocks.update(active=active,skipped=cols*rows-count,support_px=support)
    return blocks


def tiles(grid, *, halo=4):
    """在同一投影的整数像元边界上切分。相邻块仅在采样时共享外扩邻域。"""
    edge = grid["tiling"]["edge"]
    res = grid["resolution_m"]
    west, _, _, north = grid["extent"]
    cols = math.ceil(grid["width"]/edge)
    for index in grid["tiling"].get("active",range(cols*math.ceil(grid["height"]/edge))):
        row,col=divmod(index,cols)
        x,y=col*edge,row*edge
        w, h = min(edge, grid["width"]-x), min(edge, grid["height"]-y)
        x0, y0 = max(0, x-halo), max(0, y-halo)
        x1, y1 = min(grid["width"], x+w+halo), min(grid["height"], y+h+halo)
        extent = [round(value, 4) for value in (
            west+x0*res, north-y1*res, west+x1*res, north-y0*res)]
        yield {"window": [x, y, w, h], "extent": extent, "resolution_m": res, "proj": grid["proj"]}


def make_grid(region, resolution, *, kind=None, tile_size=None, partition_scope=None):
    grid = _scoped_grid(region, resolution, partition_scope)
    if tile_size is not None:
        grid["tiling"] = layout(grid, tile_size)
        return grid
    if not _fits(grid):
        if kind:
            raise GridLimitError(kind, grid, _suggest_grid(region, grid))
        raise ValidationError(
            f"输出网格 {grid['width']} × {grid['height']} 超出范围，请缩小研究区或增大米/像元值"
            f"（每边不超过 {MAX_EDGE}，合计不超过 {MAX_PIXELS:,} 像元）"
        )
    return grid


def inherited_edge(region, parent, resolution):
    """以冻结地形的物理块宽为目标。格距变化时仍按原投影像元边界切块。"""
    edge = parent.get("tiling", {}).get("edge")
    if type(edge) is not int or edge not in TILE_SIZES:
        raise ValidationError("上游没有可沿用的地形分块，请指定正射分块边长")
    out = _scoped_grid(region, pixel_size(resolution), parent.get("partition_scope"))
    span = edge * pixel_size(parent["resolution_m"])
    # 先保证块数、合并尺寸合规，再选最接近原块宽的二次幂。
    layout(out, TILE_SIZES[-1])
    for size in sorted(TILE_SIZES,key=lambda s: abs(math.log(s * resolution / span))):
        try:
            layout(out,size)
            return size
        except ValidationError:
            continue
    raise ValidationError("没有可沿用的分块边长，请缩小范围")


def recommend_tiles(service, task_id, raw):
    """只换算分区意图。分析与生产的投影、像元和读取邻域可以不同。"""
    from . import effective_coverage, partitions
    from .production_plan import grid_options

    if not isinstance(raw, dict) or raw.get("mode") not in ("geometry", "ortho", "dom", "dem", "stereo_dom"):
        raise ValidationError("请先选择几何校正、正射或立体成果。已有正射影像镶嵌固定使用 512 像元窗口")
    mode = raw["mode"]
    opts = grid_options(raw)
    if "tile_size" in raw or raw.keys() - opts.keys() - {"mode"}:
        raise ValidationError("仅能按当前生产格距及检查距离推荐分块")
    task = service.store.get_task(task_id)
    region = task.get("region")
    scope = opts.get("partition_scope")
    grids = {"dem" if mode == "dem" else "image": _scoped_grid(region, opts["resolution_m"], scope)}
    if mode == "stereo_dom":
        grids["dem"] = _scoped_grid(region, opts["dem_resolution_m"], scope)
    saved = scope["options"] if scope else effective_coverage.settings(service.searches, task_id, region)
    prefs = partitions.validate(saved)

    # 光照、通视检查还会增大参考地形的邻域，沿用实际正射方案的推算规则。
    if opts.get("trace_m") or opts.get("sun_m"):
        from .final_ortho import reference_grid
        output = grids["image"]
        trial = dict(output, tiling=layout(output, TILE_SIZES[-1]))
        reference_grid(trial, opts, [])
        output["reference_padding"] = trial["reference_padding"]

    plans = {}
    for edge in TILE_SIZES:
        try:
            items = []
            for kind, grid in grids.items():
                blocks = layout(grid, edge)
                span = min(edge, max(grid["width"], grid["height"]))
                entry = dict(blocks, kind=kind, resolution_m=grid["resolution_m"],
                             max_length_m=round(span * grid["resolution_m"], 4))
                if mode in ("dom", "ortho") or (mode == "stereo_dom" and kind == "dem"):
                    entry["support"] = interpolation_grid(dict(grid, tiling=blocks))["tiling"]
                items.append(entry)
            plans[edge] = items
        except ValidationError:
            if edge == TILE_SIZES[-1]:
                raise

    # 现有生产流程只接受一个方形像元块边长，影像与 DEM 必须同时可行。
    warning = ""
    if prefs["mode"] == "size":
        limit = prefs["size_km"] * 1000 / max(g["resolution_m"] for g in grids.values())
        chosen = max((edge for edge in plans if edge <= limit), default=min(plans))
        source = f"有效区分块边长 {prefs['size_km']:g} 公里"
        if any(item["max_length_m"] > prefs["size_km"] * 1000 for item in plans[chosen]):
            warning = "原边长过小。受可选边长和块数上限约束，只能推荐更大的生产块。"
    elif prefs["mode"] == "grid":
        # 对每一格网的行、列分别比较相对差异，避免长边单独决定结果。
        def score(edge):
            return sum(math.log(item[axis]/prefs[axis])**2 for item in plans[edge] for axis in ("rows", "cols"))
        chosen = min(plans, key=score)
        source = f"有效区分区 {prefs['rows']} 行 × {prefs['cols']} 列"
        if score(chosen):
            warning = "统一的方形像元块无法完全复现原行列数，下方为最接近的可用布局。"
    else:
        chosen = min(edge for edge in plans if edge >= 4096)
        source = "有效区采用自动分区" if saved else "已保存的研究区暂无有效区分区记录，按生产网格自动推荐"
    if scope:
        source = f"仅所选 {len(scope['tile_ids'])} 块 · " + source
    return dict(revision=task["revision"], source=source, edits=len(prefs["edits"]), warning=warning,
                tile_size=chosen, grids=plans[chosen])
