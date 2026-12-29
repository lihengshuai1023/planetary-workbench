"""从已核对的输入推导本次成图区域。只冻结估计边界，成果有效性仍由实际像元决定。"""
import math
from itertools import pairwise
from types import SimpleNamespace

from . import production_grid, stereo_pairs
from .auditstate import fingerprint
from .complex_regions import MAX_VERTICES
from .domain import ValidationError, validate_region
from .meridian_regions import polygons
from .search_spatial import validate_outline


class MissingFootprints(ValidationError):
    """The UI may offer camera preparation without assuming a new area."""

    def __init__(self, images):
        names = [im.get("name") or im.get("product_id") or key for key, im in images.items()]
        self.can_prepare = any(not im.get("attached_camera") for im in images.values())
        advice = ("可先准备相机，完成后使用已初始化影像继续出图。" if self.can_prepare else
                  "请核对相机表和足迹采样。")
        super().__init__(f"{len(names)} 景缺少可核实的足迹或相机采样（{'、'.join(names[:3])}）。"
                         + advice + "如需裁切，可在出图范围选择研究区。")


def _local(catalog, task_id, images):
    """沿用本地组对的来源链和时间、版本校验，不按文件名匹配同景的其它版本。"""
    from .production import Production
    service = SimpleNamespace(catalog=catalog, store=catalog.store, searches=catalog.searches,
                              production=Production(catalog, None))
    if service.searches is None:
        # 不带在线索引的离线目录仍可以使用已登记的原幅相机采样。
        from .pair_inputs import LocalReview, Unusable
        rows = catalog.list(task_id, ids=list(images))
        review = LocalReview(service, task_id, rows)
        for row in rows:
            try:
                item, _ = review.resolve(row, review.index[row["id"]]["input_stage"])
                yield item
            except Unusable:
                continue
    else:
        yield from stereo_pairs.records(service, task_id, "local", None, requested=list(images))


def _cameras(catalog, task_id, images, outlines, fallback):
    found = {i: (outlines[i], "camera_sample") for i in images if outlines.get(i)}
    pending = {i: image for i, image in images.items() if i not in found}
    if pending and catalog is not None:
        for item in _local(catalog, task_id, pending):
            if not item or not item.get("footprint") or item.get("windowed") or item.get("flags"):
                continue
            key = item["id"]
            im = pending[key]
            ref = im.get("original", im)
            version = item["file_version"]
            if (version["path"] != ref["path"] or version["size"] != ref["size"]
                    or version["mtime_ns"] != str(ref["attrs"][3])):
                raise ValidationError("推算出图范围时发现输入版本变化，请刷新后重试")
            start, observed = map(stereo_pairs.utc, (im.get("start"), item.get("observed_at")))
            if (stereo_pairs.identity(im["product_id"]) != item["scene"]
                    or observed is None or start is None or abs(observed-start) > 2):
                continue
            found[key] = item["footprint"], "camera_grid" if item.get("sampled_outline") else "footprint"
    missing = [i for i in images if i not in found]
    if missing and fallback:
        extra = fallback(missing)
        for key in missing:
            if extra.get(key):
                found[key] = extra[key], "camera_sample"
    if missing := {i: im for i, im in images.items() if i not in found}:
        raise MissingFootprints(missing)
    return found


def _raster(header, transformer):
    """沿四条像元外边界采样。投影矩形的经纬极值可能在边中，不能仅取四角。"""
    x, dx, rx, y, ry, dy = header["geotransform"]
    w, h = header["width"], header["height"]
    if rx or ry or dx <= 0 or dy >= 0 or min(w, h) <= 0:
        raise ValidationError("正射栅格缺少可用的北向上网格")
    corners = [(x, y), (x+w*dx, y), (x+w*dx, y+h*dy), (x, y+h*dy), (x, y)]
    boundary = [(a+(c-a)*i/128, b+(d-b)*i/128)
                for (a, b), (c, d) in pairwise(corners) for i in range(128)]
    transform = transformer.from_crs(header["wkt"], stereo_pairs.GEO, always_xy=True)
    lon, lat = transform.transform(*zip(*boundary), errcheck=True)
    # 经度栅格可以采用东经 0–360°。只在超出显示经度时归一化。
    ring = [[a if -180 <= a <= 180 else (a+180) % 360-180, b] for a, b in zip(lon, lat)]
    return {"type": "Polygon", "coordinates": [ring+ring[:1]]}


def _system(outlines, transformer):
    # 圆周上去掉最大的空段，得到跨 ±180° 时仍连续的最短经度区间。
    points = []
    for outline, _ in outlines.values():
        validate_outline(outline, polar=True)
        parts = outline["coordinates"]
        if outline["type"] == "Polygon":
            parts = [parts]
        points.extend(p for part in parts for p in part[0])
    xs = sorted({p[0] % 360 for p in points})
    gap, end = max((b-a, b) for a, b in pairwise(xs + [xs[0]+360]))
    lon = (end + (360-gap)/2 + 180) % 360-180
    south, north = min(p[1] for p in points), max(p[1] for p in points)
    lat = (south+north)/2
    if abs(lat) >= 60:
        pole = "north" if lat > 0 else "south"
        proj = production_grid.polar_projection(pole)[1]
        center = (0, 90 if lat > 0 else -90)
    else:
        if gap < 180 or north-south > 90:
            raise ValidationError("所选影像跨度过大，无法在同一月球投影内成图，请分组处理")
        pole = None
        proj = production_grid.projection(dict(west=lon, east=lon, south=south, north=north))[1]
        center = (lon, lat)
    return pole, center, transformer.from_crs(stereo_pairs.GEO, proj, always_xy=True)


def _polar_band(area, pole, south, north, sh, west=None, east=None):
    """将纬线带转换为极地平面上的环或扇区。内圈外切，外圈内接。"""
    sign = 1 if pole == "north" else -1
    inner, outer = (north, south) if pole == "north" else (south, north)
    if inner*sign <= 0:
        raise ValidationError("参考 DEM 与所选极区影像不相交")

    def radius(lat):
        angle = max(0, min(90, lat*sign))
        return 2*production_grid.RADIUS*math.tan(math.radians(90-angle)/2)

    near, far = radius(inner), radius(outer)
    if west is None:
        if outer*sign > 0:
            area = area.intersection(sh.Point(0, 0).buffer(far, quad_segs=240))
        if near > 0:
            circle = sh.Point(0, 0).buffer(near/math.cos(math.pi/960), quad_segs=240)
            area = area.difference(circle)
        return area
    # 非整周的经度栅格在极点经度不唯一，留出亚毫米的奇点，避免把另一侧扇区算进来。
    steps = max(2, math.ceil((east-west)/.375))
    delta = math.radians(east-west)/steps
    near = max(.0001, near/math.cos(delta/2))
    if far <= near:
        raise ValidationError("参考 DEM 在极区的支撑过窄，无法可靠确定出图范围")
    # 极轴处取精确零值。否则 180° 左右极细的舍入余量会被误识为跨缝的另一个面。
    project = production_grid.polar_projection(pole)[3]
    rays = [project(west+(east-west)*i/steps, 0) for i in range(steps+1)]

    def arc(r):
        scale = r/radius(0)
        return [(x*scale, y*scale) for x, y in rays]

    return area.intersection(sh.Polygon(arc(far)+arc(near)[::-1]))


def _reference(area, header, pole, center, forward, transformer, sh):
    """参考地形只限定几何支撑。整周栅格的首尾列相邻，不能投成一条线。"""
    from pyproj import CRS
    from .dem_coverage import _full_longitude_grid, boundary_coverage

    gt = header["geotransform"]
    crs = CRS.from_wkt(header["wkt"])
    full = _full_longitude_grid(crs, gt, header["width"])
    if full or crs.is_geographic:
        middle = gt[0] + header["width"]*gt[1]/2
        south, north = gt[3]+header["height"]*gt[5], gt[3]
        if not crs.is_geographic:
            inverse = transformer.from_crs(crs, stereo_pairs.GEO, always_xy=True)
            _, (south, north) = inverse.transform([middle]*2, [south, north], errcheck=True)
        if full and south <= -90+1e-9 and north >= 90-1e-9:
            return area
        if pole:
            if full:
                return _polar_band(area, pole, south, north, sh)
            return _polar_band(area, pole, south, north, sh, gt[0], gt[0]+gt[1]*header["width"])
        bottom, top = (forward.transform(center[0], lat, errcheck=True)[1] for lat in (south, north))
        if full:
            start, _, end, _ = area.bounds
            return area.intersection(sh.box(start-1, bottom, end+1, top))
        # 局部等距圆柱中的经线、纬线均为直线。考虑相邻两周，避免把 300° 宽的
        # 参考地形当作 60° 窄带，或因其远边位于背面而错拒与影像相交的部分。
        west = (gt[0]-center[0]) % 360
        east = west+gt[1]*header["width"]
        scale = production_grid.RADIUS*math.cos(math.radians(center[1]))*math.pi/180
        bands = [sh.box((west+i)*scale, bottom, (east+i)*scale, top) for i in (-720, -360, 0)]
        return area.intersection(sh.union_all(bands))
    if boundary_coverage(_region(area, pole, forward), header)["status"] == "boundary_samples_inside":
        return area
    try:
        tile = stereo_pairs.projected(_raster(header, transformer), forward, center).simplify(1e-5)
    except (ValueError, RuntimeError, sh.errors.GEOSException) as exc:
        raise ValidationError("参考 DEM 的栅格边界无法在本次范围内可靠裁切，请核对地形覆盖") from exc
    return area.intersection(tile)


def _region(area, pole, forward):
    from pyproj.enums import TransformDirection

    def vertices(ring):
        points = list(ring.coords)[:-1]
        if pole:
            return [list(p) for p in points]
        lon, lat = forward.transform(*zip(*points), direction=TransformDirection.INVERSE, errcheck=True)
        return [list(p) for p in zip(lon, lat)]

    parts = [dict(vertices=vertices(p.exterior), holes=[vertices(h) for h in p.interiors])
             for p in polygons(area)]
    if not parts:
        raise ValidationError("所选输入没有可成图面积")
    return validate_region(dict(kind="polar_polygon", pole=pole, parts=parts) if pole
                           else dict(kind="multipolygon", parts=parts))


def derive(catalog, task_id, opts, images, *, headers=None, outlines=None, fallback=None, reference_header=None):
    """输入为核验后的影像，额外轮廓只接受服务内部采样。绝不修改任务研究区。"""
    _, sh, transformer, _, _ = stereo_pairs.dependencies()
    by_id = {v["id"]: v for v in images}
    ids = opts["image_ids"]
    if not ids or len(by_id) != len(images) or list(by_id) != ids:
        raise ValidationError("出图范围与所选影像不一致，请重新核对输入")
    raster = opts["mode"] == "mosaic"
    stereo = opts["mode"] in ("dem", "stereo_dom")
    try:
        if raster:
            if not headers or any(i not in headers for i in ids):
                raise ValidationError("正射栅格缺少边界信息，请重新读取头部")
            found = {i: (_raster(headers[i], transformer), "raster") for i in ids}
        else:
            found = _cameras(catalog, task_id, by_id, outlines or {}, fallback)
        pole, center, forward = _system(found, transformer)
        sources, projected = [], {}
        for key in ids:
            outline, origin = found[key]
            projected[key] = stereo_pairs.projected(outline, forward, center)
            sources.append(dict(id=key, source=origin, sha256=fingerprint(outline)))
        selected = list(projected.values())
        trial_pairs = []
        if stereo:
            if len(ids) != 2 and not opts.get("pairs"):
                raise ValidationError("多景立体出图需明确指定像对")
            rows = opts.get("pairs") or [dict(left=ids[0], right=ids[1])]
            selected = []
            for number, row in enumerate(rows, 1):
                overlap = projected[row["left"]].intersection(projected[row["right"]])
                if overlap.area <= 0:
                    raise ValidationError(f"第 {number} 对的影像足迹没有共同面积，请核对像对或改用研究区裁切")
                # 分片可能有一处重叠、另一处只触边。后者不能因外扩而变为可成图区域。
                selected.extend(polygons(overlap))
                if opts.get("trial") and len(rows) > 1:
                    trial_pairs.append((row, overlap))
        area = sh.union_all(selected)
        # 相机网格从像元中心采样。给几何估计留边，不把无支撑位置当作实测。
        pixel = max(opts["resolution_m"], opts.get("dem_resolution_m", 0))
        padding = 0 if raster else 2*pixel
        if padding:
            area = area.buffer(padding, quad_segs=2)
        else:
            # 米制极区网格经纬往返约有亚微米误差，避免向外取整时多出整行、整列。
            area = sh.set_precision(sh.set_precision(area, 1e-5), 0)
        compact = area.simplify(pixel/8)
        if compact.covers(area):
            area = compact
        elif sh.get_num_coordinates(area) > MAX_VERTICES:
            # 多景曲边重投影可能超出区域的顶点预算。仅当覆盖原面时采用带亚像元留边的近似。
            expanded = compact.buffer(pixel/4, quad_segs=1)
            if expanded.covers(area):
                area = expanded
                padding += pixel/4
        reference_clipped = False
        if reference_header is not None:
            clipped = _reference(area, reference_header, pole, center, forward, transformer, sh)
            if clipped.is_empty or clipped.area <= 0:
                raise ValidationError("参考 DEM 与本次影像出图范围没有共同面积，请更换参考地形")
            reference_clipped = not clipped.equals(area)
            if reference_clipped:
                area = clipped
        region = _region(area, pole, forward)
        # 各对重叠范围可能相距很远。仅为试匹配保存各自的区内位置，不改变共同成果格网。
        anchors = []
        if trial_pairs:
            from pyproj.enums import TransformDirection
            for row, overlap in trial_pairs:
                part = max(polygons(overlap.intersection(area)), key=lambda p:p.area, default=None)
                point = None
                if part is not None and part.area > 0:
                    p = part.centroid
                    if not part.contains(p):
                        p = part.representative_point()
                    point = list(forward.transform(p.x, p.y, direction=TransformDirection.INVERSE, errcheck=True))
                anchors.append(dict(ids=[row["left"],row["right"]], lonlat=point))
    except ValidationError:
        raise
    except (ValueError, KeyError, TypeError, IndexError, RuntimeError, OverflowError, sh.errors.GEOSException) as exc:
        raise ValidationError("无法从所选影像推算统一出图范围，请核对足迹、相机或正射投影") from exc
    return region, dict(kind="stereo_overlap" if stereo else "image_union", sources=sources,
                        padding_m=padding, pair_count=len(rows) if stereo else 0,
                        **({"pair_centers": anchors} if anchors else {}),
                        reference_clipped=reference_clipped)
