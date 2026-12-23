"""Read measured locations independently on each registered image. Worker side."""
import json
import math

import numpy as np
from osgeo import ogr

if __package__:
    from . import result_raster as rr
else:
    import result_raster as rr


def _inside(mask, x, y):
    if not math.isfinite(x) or not math.isfinite(y):
        return False
    p = ogr.Geometry(ogr.wkbPoint)
    p.AddPoint_2D(float(x), float(y))
    return bool(mask.Intersects(p))


def _measure(entry, pts, context):
    grid = entry["grid"]
    if grid["radius_m"] != 1737400:
        raise ValueError("平面检验要求半径 1737400 米的月球基准球")
    # Use an innocuous value outside the raster only for indexing missing points.
    col, row = np.array([v if v is not None else [-1, -1] for v in pts], float).T
    x, y = rr.coordinates(grid, col, row)
    i, j = np.floor(col + .5).astype("i8"), np.floor(row + .5).astype("i8")
    lon, lat = rr.geographic(grid, x, y)
    values = rr.nullable(rr.sample_values(entry, i, j))
    mask = ogr.CreateGeometryFromJson(json.dumps(grid["mask"]))
    rows = []
    extra = {k:rr.nullable(rr.sample_values(a, i, j)) for k, a in context.items()}
    for n, p in enumerate(pts):
        status = "ok"
        if p is None:
            rows.append(dict(status="unmeasured"))
            continue
        if not (0 <= i[n] < grid["width"] and 0 <= j[n] < grid["height"]):
            rows.append(dict(status="off_image"))
            continue
        if not math.isfinite(lon[n]+lat[n]):
            rows.append(dict(status="projection"))
            continue
        if not _inside(mask, x[n], y[n]):
            status = "outside"
        elif values[n] is None:
            status = "void"
        rows.append(dict(status=status, xy=[float(x[n]), float(y[n])],
                         ll=[float(lon[n]), float(lat[n])], value=values[n],
                         context={k:v[n] for k,v in extra.items()}))
    return rows


def _ground(grid, pts):
    mask = ogr.CreateGeometryFromJson(json.dumps(grid["mask"]))
    proj = rr.transforms(grid["proj"])
    out = []
    for lon, lat in pts:
        x, y = proj(lon, lat)
        if not math.isfinite(x+y):
            out.append(dict(status="projection"))
        else:
            out.append(dict(status="ok" if _inside(mask, x, y) else "outside",
                            xy=[x,y], ll=[lon,lat]))
    return out


def sample(req):
    from pyproj import Geod

    image, grid = req["entry"], req["entry"]["grid"]
    a = _measure(image, req["measured"], req["context"])
    b = (_measure(req["peer"], req["reference"], {}) if "peer" in req
         else _ground(grid, req["reference"]))
    # Geodesic inverse gives true east/north at the reference, even in polar grids.
    geod = Geod(a=1737400, f=0)
    mask = ogr.CreateGeometryFromJson(json.dumps(grid["mask"]))
    out = []
    for here, there in zip(a, b):
        p = dict(image=here, ref=there)
        out.append(p)
        if there["status"] != "ok":
            p.update(status="ref_"+there["status"])
            continue
        if not _inside(mask, *there["xy"]):
            p.update(status="ref_outside")
            continue
        if here["status"] != "ok":
            p.update(status=here["status"])
            continue
        az, _, radius = geod.inv(*there["ll"], *here["ll"])
        east = north = None
        if abs(there["ll"][1]) < 90 and abs(radius-1737400*math.pi) > 1e-6:
            east, north = radius*math.sin(math.radians(az)), radius*math.cos(math.radians(az))
        p.update(status="ok", east_m=east, north_m=north, radial_m=radius)
    return out
