"""Co-register scalar products on A's frozen grid without writing new rasters.

Coordinates in this module are B pixel edges (not centres). The caller checks
the lunar projection and the physical units before requesting any differences.
"""

import math
from functools import lru_cache

import numpy as np


def _integrate(values, edges, axis):
    """Integrate a piecewise-constant pixel field, including fractional end cells."""
    a = np.moveaxis(values, axis, 0)
    cuts = np.clip(edges, 0, len(a))
    cells = np.minimum(np.floor(cuts).astype(int), len(a)-1)
    before = np.zeros((len(a)+1, a.shape[1]))
    np.cumsum(a, axis=0, dtype="f8", out=before[1:])
    at = before[cells] + (cuts-cells)[:, None] * a[cells]
    return np.moveaxis(np.diff(at, axis=0), 0, axis)


def _mean(entry, x, y, read, area_for):
    # Read a bounded number of source pixels even for a single coarse output cell.
    g = entry["grid"]
    left, top = max(0, math.floor(x[0])), max(0, math.floor(y[0]))
    right, bottom = min(g["width"], math.ceil(x[-1])), min(g["height"], math.ceil(y[-1]))
    sums = np.zeros((len(y)-1, len(x)-1))
    supported = ((x[:-1] >= 0) & (x[1:] <= g["width"]))[None, :] & (
        (y[:-1] >= 0) & (y[1:] <= g["height"]))[:, None]
    if not supported.any():
        return sums, supported
    for row in range(top, bottom, 512):
        for col in range(left, right, 512):
            win = col, row, min(512, right-col), min(512, bottom-row)
            vals, valid = read(entry, win)
            valid &= area_for(g, win)
            sums += _integrate(_integrate(np.where(valid, vals, 0.), x-col, 1), y-row, 0)
            if not valid.all():
                # Count missing contributors with positive intersection, even
                # if a fractional corner is too small to affect the float sum.
                missing = np.zeros((win[3]+1, win[2]+1), dtype="i4")
                np.cumsum(~valid, axis=0, out=missing[1:, 1:])
                np.cumsum(missing, axis=1, out=missing)
                i0 = np.floor(x[:-1]-col).astype(int).clip(0, win[2])
                i1 = np.ceil(x[1:]-col).astype(int).clip(0, win[2])
                j0 = np.floor(y[:-1]-row).astype(int).clip(0, win[3])
                j1 = np.ceil(y[1:]-row).astype(int).clip(0, win[3])
                count = missing[np.ix_(j1,i1)] - missing[np.ix_(j0,i1)]
                count -= missing[np.ix_(j1,i0)] - missing[np.ix_(j0,i0)]
                supported &= count == 0
    full = np.diff(y)[:, None] * np.diff(x)
    return sums/full, supported


def _centres(entry, x, y, read, area_for, linear):
    g = entry["grid"]
    sx, sy = (x[1:]+x[:-1])/2, (y[1:]+y[:-1])/2
    z = np.zeros((len(sy), len(sx)))
    ok = np.zeros_like(z, bool)
    if linear:
        sx, sy = np.round(sx-.5, 10), np.round(sy-.5, 10)
    u, v = np.floor(sx).astype(int), np.floor(sy).astype(int)
    lo, hi = max(0, u[0]), min(g["width"], u[-1]+1+int(linear))
    top, end = max(0, v[0]), min(g["height"], v[-1]+1+int(linear))
    if lo >= hi or top >= end:
        return z, ok
    win = tuple(map(int, (lo, top, hi-lo, end-top)))
    src, known = read(entry, win)
    known &= area_for(g, win)
    ok.fill(True)
    ref0=np.ix_((v-top).clip(0,end-top-1),(u-lo).clip(0,hi-lo-1))
    anchor=np.where(known[ref0],src[ref0],0.).astype("f8")
    z[:]=anchor
    for j, wy in enumerate((1-(sy-v), sy-v) if linear else (np.ones_like(v),)):
        for i, wx in enumerate((1-(sx-u), sx-u) if linear else (np.ones_like(u),)):
            w = wy[:, None] * wx
            cols, rows = u+i-lo, v+j-top
            ref = np.ix_(rows.clip(0, end-top-1), cols.clip(0, hi-lo-1))
            inside = ((rows >= 0) & (rows < end-top))[:, None] & ((cols >= 0) & (cols < hi-lo))
            valid = inside & known[ref]
            ok &= valid | (w == 0)
            z += w * np.where(valid, src[ref]-anchor, 0.)
    return z, ok


@lru_cache(maxsize=16)
def _projection(proj):
    from pyproj import Proj
    return Proj(proj)


def _inside(mask,x,y):
    """Even–odd test in B's coordinates. Only visit rows spanned by each edge."""
    order=np.argsort(y)
    sorted_y=y[order]
    polygons=mask["coordinates"]
    if mask["type"]=="Polygon":
        polygons=[polygons]
    inside=np.zeros(len(x),bool)
    for rings in polygons:
        part=np.ones(len(x),bool)
        for index,ring in enumerate(rings):
            odd=np.zeros(len(x),bool)
            for (u,v),(s,t) in zip(ring,ring[1:]+ring[:1]):
                if v==t:
                    continue
                lo,hi=sorted_y.searchsorted(sorted((v,t)),side="right")
                ids=order[lo:hi]
                if len(ids):
                    odd[ids]^=x[ids]<=u+(y[ids]-v)*(s-u)/(t-v)
            part &= ~odd if index else odd
        inside |= part
    return inside


def projected_xy(a,b,rows,cols):
    """Use identical centres and longitude convention for probes and tiles."""
    lon,lat=_projection(a["proj"])(a["extent"][0]+(cols+.5)*a["resolution_m"],
                                   a["extent"][3]-(rows+.5)*a["resolution_m"],inverse=True)
    return _projection(b["proj"])((lon+180)%360-180,lat)


def _projected(req,win,read,area_for):
    """Sample B at A centres. Avoid a huge source rectangle across a longitude seam."""
    a,b=req["entry"]["grid"],req["peer"]["grid"]
    linear=req["alignment"]=="projected_linear"
    left,top,w,h=win
    z=np.zeros((h,w))
    ok=np.zeros((h,w),bool)
    area=area_for(a,win)
    indices=np.flatnonzero(area)
    if not len(indices):
        return z,ok,area
    rows,cols=np.divmod(indices,w)
    x,y=projected_xy(a,b,rows+top,cols+left)
    u=(x-b["extent"][0])/b["resolution_m"]
    v=(b["extent"][3]-y)/b["resolution_m"]
    keep=(u>=0)&(u<b["width"])&(v>=0)&(v<b["height"])
    keep[keep]=_inside(b["mask"],x[keep],y[keep])
    area.flat[indices]=keep
    if linear:
        u,v=u-.5,v-.5
        for coord in (u,v):
            close=np.isclose(coord,np.rint(coord),rtol=0,atol=1e-7)
            coord[close]=np.rint(coord[close])
        keep &= (u>=0)&(v>=0)&(u<=b["width"]-1)&(v<=b["height"]-1)
    if not keep.any():
        return z,ok,area
    indices,u,v=indices[keep],u[keep],v[keep]
    col,row=u.astype(int),v.astype(int)
    # Evaluate contributor centres together, avoiding thousands of temporary
    # GDAL vector layers when B is much finer than A.
    support=np.ones(len(indices),bool)
    for j in range(1+linear):
        for i in range(1+linear):
            needs=support.copy()
            if i:
                needs &= u>col
            if j:
                needs &= v>row
            if needs.any():
                cx=b["extent"][0]+(col[needs]+i+.5)*b["resolution_m"]
                cy=b["extent"][3]-(row[needs]+j+.5)*b["resolution_m"]
                support[needs]=_inside(b["mask"],cx,cy)
    if not support.any():
        return z,ok,area
    indices,u,v,col,row=(arr[support] for arr in (indices,u,v,col,row))
    key=(row//256)*((b["width"]+255)//256)+col//256
    order=key.argsort()
    for group in np.split(order,1+np.flatnonzero(np.diff(key[order]))):
        c,r=col[group],row[group]
        lo,up=int(c.min()),int(r.min())
        right=min(int(c.max())+1+linear,b["width"])
        end=min(int(r.max())+1+linear,b["height"])
        box=lo,up,right-lo,end-up
        data,known=read(req["peer"],box)
        ids=indices[group]
        dx,dy=u[group]-c,v[group]-r
        ok.flat[ids]=True
        ref=r-up,c-lo
        anchor=np.where(known[ref],data[ref],0.).astype("f8")
        z.flat[ids]=anchor
        for j,wy in enumerate((1-dy,dy) if linear else (np.ones(len(ids)),)):
            for i,wx in enumerate((1-dx,dx) if linear else (np.ones(len(ids)),)):
                weight=wx*wy
                src=np.minimum(r+j,end-1)-up,np.minimum(c+i,right-1)-lo
                ok.flat[ids] &= known[src] | (weight==0)
                z.flat[ids] += np.where(known[src],data[src]-anchor,0.)*weight
    return z,ok,area


def aligned(req, win, read, area_for):
    """Return B on A, valid support, and common study area at A centres."""
    a, b = req["entry"]["grid"], req["peer"]["grid"]
    if req["alignment"].startswith("projected_"):
        return _projected(req,win,read,area_for)
    x0, y0, width, height = win
    # production_grid freezes both the resolution and the edges to 0.0001 m.
    # Subtract in those units before division so that a large polar origin
    # cannot give a zero-weight neighbour a tiny, nonzero contribution.
    def ticks(v):
        return round(v*10000)
    step, scale = ticks(a["resolution_m"]), ticks(b["resolution_m"])
    ratio = step/scale
    dx = ticks(a["extent"][0])-ticks(b["extent"][0])
    dy = ticks(b["extent"][3])-ticks(a["extent"][3])
    x = (dx+(x0+np.arange(width+1))*step)/scale
    y = (dy+(y0+np.arange(height+1))*step)/scale
    z = np.zeros((height, width))
    ok = np.zeros(z.shape, bool)
    if x[-1]<=0 or y[-1]<=0 or x[0]>=b["width"] or y[0]>=b["height"]:
        return z, ok, ok.copy()
    area = area_for(a, win)
    if a["mask"] != b["mask"]:
        area &= area_for(dict(a, mask=b["mask"]), win)
    if not area.any():
        return z, ok, area
    if ratio > 1:
        # Keep the two integration passes local to the contributing source window.
        stride = max(1, int(512/ratio))
        cols = np.unique(np.flatnonzero(area.any(axis=0))//stride)*stride
        for j in np.unique(np.flatnonzero(area.any(axis=1))//stride)*stride:
            for i in cols:
                at = np.s_[j:j+stride, i:i+stride]
                if area[at].any():
                    args = req["peer"], x[i:i+stride+1], y[j:j+stride+1], read, area_for
                    if req["alignment"] == "average":
                        z[at], ok[at] = _mean(*args)
                    else:
                        z[at], ok[at] = _centres(*args, False)
    else:
        z, ok = _centres(req["peer"], x, y, read, area_for, req["alignment"]=="bilinear")
    return z, ok & area, area
