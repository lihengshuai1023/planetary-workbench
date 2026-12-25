"""在整景足迹内等面积采样，独立于任务研究区和栅格外接框。"""

import math

from .domain import ValidationError
from .polar_coverage import RADIUS, spherical_area
from .search_spatial import validate_outline

MAX_SAMPLES = 120_000


def _footprint(outline, np, sh, Transformer):
    from .stereo_pairs import GEO, projected

    validate_outline(outline, polar=True)
    parts = [outline["coordinates"]] if outline["type"] == "Polygon" else outline["coordinates"]
    lon, lat = np.radians([p for part in parts for p in part[0][:-1]]).T
    x = np.mean(np.cos(lat) * np.cos(lon))
    y = np.mean(np.cos(lat) * np.sin(lon))
    z = np.mean(np.sin(lat))
    center = math.degrees(math.atan2(y, x)), math.degrees(math.atan2(z, math.hypot(x, y)))
    params = f" +lat_0={center[1]} +lon_0={center[0]} +R={RADIUS} +units=m +no_defs"
    gnom, laea = "+proj=gnom" + params, "+proj=laea" + params

    # 同心球面心射投影中短大圆弧为直线。先合并跨缝分片并计算球面面积，
    # 再加密，避免将长边在等积投影中的弯曲误计入狭长足迹。
    raw = projected(outline, Transformer.from_crs(GEO, gnom, always_xy=True), center)
    area = spherical_area(raw)
    dense = sh.segmentize(raw, max(500.0, raw.length / 16384))
    forward = Transformer.from_crs(gnom, laea, always_xy=True)
    poly = sh.transform(dense, forward.transform, interleaved=False)
    if not poly.is_valid or not 0 < area or not math.isclose(poly.area, area, rel_tol=1e-4):
        raise ValidationError("整景足迹无法可靠投影，请核对边界和孔洞")
    return poly, laea, area


def _centers(poly, np, sh):
    # 在旋转包围矩形中布点，斜长条带仍能充分采样。两轴整分后所有格子等面积。
    rect = sh.get_coordinates(sh.minimum_rotated_rectangle(poly))
    u, v = rect[1] - rect[0], rect[3] - rect[0]
    width, height = math.hypot(*u), math.hypot(*v)
    scale = math.sqrt(width * height / MAX_SAMPLES)
    nx, ny = int(width / scale), int(height / scale)
    if min(nx, ny) < 4:
        raise ValidationError("整景足迹过窄，横向采样不足")
    i = (np.arange(nx)[None, :] + .5) / nx
    j = (np.arange(ny)[:, None] + .5) / ny
    x = rect[0, 0] + i * u[0] + j * v[0]
    y = rect[0, 1] + i * u[1] + j * v[1]
    sh.prepare(poly)
    inside = sh.intersects_xy(poly, x, y)
    count = np.count_nonzero(inside)
    cell = width * height / (nx * ny)
    if count < 1024 or abs(count * cell / poly.area - 1) > .02:
        raise ValidationError("整景足迹内采样不足，无法可靠估计整景比例")
    return x[inside], y[inside], math.sqrt(cell)


def _projections(laea, crs, center, np, Transformer):
    from .stereo_pairs import GEO

    yield Transformer.from_crs(laea, crs, always_xy=True).transform
    # 圆柱图幅可能连续跨过 +180 或 -180，经度分支须以栅格为准。
    inverse = Transformer.from_crs(laea, GEO, always_xy=True)
    forward = Transformer.from_crs(GEO, crs, always_xy=True, force_over=True)
    reference, _ = forward.transform(*center, direction="INVERSE", errcheck=True)

    def continuous(x, y, *, errcheck):
        lon, lat = inverse.transform(x, y, errcheck=errcheck)
        lon += 360 * np.rint((reference - lon) / 360)
        return forward.transform(lon, lat, errcheck=errcheck)

    yield continuous


def _check_clip(grid, crs, geo, width, height, footprint, np, sh, Transformer):
    res = grid["resolution_m"]
    west, south, east, north = grid["extent"]
    # GDAL 可能将极地立体的 k=1 导出为 lat_ts=±90。直接比较格点坐标。
    check = Transformer.from_crs(grid["proj"], crs, always_xy=True)
    xy = np.meshgrid(np.linspace(west, east, 3), np.linspace(south, north, 3))
    if ((width, height) != (grid["width"], grid["height"]) or grid["radius_m"] != RADIUS
            or not np.allclose(geo, (west, res, 0, north, 0, -res), rtol=0, atol=1e-7)
            or not np.allclose((east, south), (west + width*res, north - height*res), rtol=0, atol=1e-7)
            or not np.allclose(check.transform(*xy, errcheck=True), xy, rtol=0, atol=1e-5)):
        raise ValidationError("生产裁切网格与影像定位不一致，无法估算整景比例")
    if not isinstance(grid.get("mask"), dict) or grid["mask"].get("type") not in ("Polygon", "MultiPolygon"):
        raise ValidationError("缺少有效的生产裁切掩膜，无法确认整景范围")
    mask = sh.geometry.shape(grid["mask"])
    if (not mask.is_valid or mask.is_empty or not footprint.is_valid
            or not (mask.covers(footprint) or mask.buffer(1e-6).covers(footprint))):
        raise ValidationError("生产裁切范围或内部孔洞截掉了部分足迹，请改用未裁切的整景影像")


def _positions(poly, laea, info, np, sh, Transformer):
    from pyproj import CRS

    crs = CRS.from_user_input(info["proj"])
    geo = info["transform"]
    level = info["levels"][0]
    width, height = level["width"], level["height"]
    if (not crs.is_projected or any(abs(axis.unit_conversion_factor - 1) > 1e-9 for axis in crs.axis_info)
            or max(abs(a - RADIUS) for a in (crs.ellipsoid.semi_major_metre, crs.ellipsoid.semi_minor_metre)) > 1e-5
            or not geo or len(geo) != 6 or not all(map(math.isfinite, geo))
            or not (geo[1] > 0 > geo[5] and geo[2] == geo[4] == 0)
            or not (0 < width <= 2**23 and 0 < height <= 2**23)):
        raise ValidationError("整景估计需要完整的月球米制投影与栅格定位")

    def pixel(east, north):
        return (east - geo[0]) / geo[1], (north - geo[3]) / geo[5]

    # 顶点和加密边界也必须落入原幅，避免小裁口恰好位于采样中心之间。
    # 仅为最外围像元的中心与边界约定保留半格余量，实际样点仍逐一核对。
    center = geo[0] + width * geo[1] / 2, geo[3] + height * geo[5] / 2
    for project in _projections(laea, crs, center, np, Transformer):
        boundary = project(*sh.get_coordinates(poly).T, errcheck=True)
        cols, rows = pixel(*boundary)
        if (cols.min() >= -.5 and rows.min() >= -.5 and
                cols.max() <= width + .5 and rows.max() <= height + .5):
            break
    else:
        raise ValidationError("投影栅格未覆盖完整足迹，请使用未经局部裁切的整景影像")
    if info.get("clip_grid") is not None:
        footprint = sh.set_coordinates(poly, np.column_stack(boundary))
        _check_clip(info["clip_grid"], crs, geo, width, height, footprint, np, sh, Transformer)
    x, y, scale = _centers(poly, np, sh)
    cols, rows = pixel(*project(x, y, errcheck=True))
    inside = (cols >= 0) & (cols < width) & (rows >= 0) & (rows < height)
    if not inside.all():
        raise ValidationError("整景样点超出投影栅格范围，请核对影像配准和裁切范围")
    return cols, rows, scale


def samples(outline, info):
    """返回原幅连续列、行（像元边界从 0 起）、等效采样格距及整景球面面积。"""
    from .stereo_pairs import dependencies

    np, sh, Transformer, *_ = dependencies()
    from pyproj.exceptions import ProjError

    try:
        poly, laea, area = _footprint(outline, np, sh, Transformer)
        cols, rows, scale = _positions(poly, laea, info, np, sh, Transformer)
        return cols, rows, scale, area
    except ValidationError:
        raise
    except (KeyError, IndexError, TypeError, ValueError, ArithmeticError, sh.errors.GEOSException, ProjError) as exc:
        raise ValidationError("缺少可靠的整景足迹或月球栅格定位，无法估算整景比例") from exc
