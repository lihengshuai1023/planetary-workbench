"""Densify gradient nominations for selected rejected links only.

Invoked by control_ground with the isolated scientific interpreter. Preserve
the parent's holdout measurements and acceptance thresholds. The candidate
mesh below has no bearing on the minimum *accepted* ground point spacing.
"""

from collections import Counter
import json
from pathlib import Path
import sys

import cv2 as cv
import numpy as np
from osgeo import gdal, osr

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ground_gradient as grad
import ground_match as core


# Per tile, choose by local texture within subcells before the expensive
# two-way search. A soft per-pair limit is enforced at tile boundaries.
MESH = 8
TILE_LIMIT = 4096
PAIR_LIMIT = 80000


def centres(left, right, origin, bounds, reach):
    h, w = left["mask"].shape
    for v in (left, right):
        v["gradient"] = grad.gradient_image(v["norm"])
    scores = [np.maximum(0., cv.cornerMinEigenVal(v["norm"], blockSize=15, ksize=3)) for v in (left, right)]
    quality = np.sqrt(scores[0]*scores[1])
    quality[(left["dist"]<=grad.MARGIN) | (right["dist"]<=grad.RADIUS+5)] = 0
    x0, y0 = origin
    x, y, x1, y1 = bounds
    pad = reach+grad.RADIUS
    choices = []
    for j in range(y, y1, MESH):
        v, bottom = max(pad,j-y0), min(j+MESH-y0,y1-y0,h-pad)
        if bottom <= v:
            continue
        for i in range(x, x1, MESH):
            u, end = max(pad,i-x0), min(i+MESH-x0,x1-x0,w-pad)
            if end <= u:
                continue
            _, val, _, (xx, yy) = cv.minMaxLoc(quality[v:bottom,u:end])
            if val > 1.e-7:
                choices.append((xx+u, yy+v, val))
    if len(choices)>TILE_LIMIT:
        # Uniform coverage before score. Avoid spending the entire budget
        # on a single high-contrast rim.
        choices = core.uniform([dict(a=(x,y),corr=v,reverse_corr=v,roundtrip=0.)
                                for x,y,v in choices], side=64)
        for i, row in enumerate(choices):
            if i == TILE_LIMIT:
                return
            yield row["a"]
    else:
        for x,y,_ in choices:
            yield x,y


def candidates(sources, opts, proposed, rejected):
    width, height = sources[0].RasterXSize, sources[0].RasterYSize
    reach = min(opts["search"], opts["gradient_search"])
    halo = 2*reach+2*grad.MARGIN
    for y in range(0, height, core.CORE):
        for x in range(0, width, core.CORE):
            if proposed["gradient_dense"] >= PAIR_LIMIT:
                rejected["dense_budget"] += 1
                return
            x0, y0 = max(0,x-halo), max(0,y-halo)
            x1, y1 = min(x+core.CORE,width), min(y+core.CORE,height)
            w, h = min(width,x1+halo)-x0, min(height,y1+halo)-y0
            raw = [core.valid(src, x0, y0, w, h) for src in sources]
            # No withheld pixel participates in the normalization, feature
            # selection, displacement model or decision to increase density.
            fit = grad.groups_for(x0,y0,w,h,opts)==0
            if (fit & raw[0][1] & raw[1][1]).sum()<1000:
                continue
            left, right = [core.prepare(z, mask & fit) for z, mask in raw]
            if not left or not right:
                continue
            accepted = []
            for a in centres(left, right, (x0,y0), (x,y,x1,y1), reach):
                p = [a[0]+x0,a[1]+y0]
                if core.zone(*p, opts, grad.MARGIN) != "fit":
                    continue
                proposed["gradient_dense"] += 1
                g = grad.refine(left, right, a, opts, reach)
                if isinstance(g, str):
                    rejected[g] += 1
                    continue
                q = [g["b"][0]+x0,g["b"][1]+y0]
                if core.zone(*q, opts, grad.MARGIN) != "fit":
                    rejected["holdout_buffer"] += 1
                    continue
                accepted.append(dict(g, a=p, b=q, method="gradient", purpose="fit", mesh_px=MESH,
                    spatial_cells=[core.cell(*pt, opts) for pt in (p,q)] if opts["stride"] else None,
                    window=f"{x//core.CORE}-{y//core.CORE}"))
            for i, row in enumerate(core.uniform(accepted)):
                if i < 128:
                    yield row
                else:
                    rejected["tile_limit"] += 1


def measure(req):
    # Reproduce the original held-out observations using the same frozen
    # parameters. Never densify them or move a held observation into fitting.
    # Keep the original proposal counts for the audit. Only the dense pass
    # contributes fit observations and rejection counts to this decision.
    original = grad.measure(req, holdout_only=True)
    holdout = original["points"]
    opts = req["options"]
    sources = [core.raster(r, req["run"], "ortho") for r in req["views"]]
    surface = core.Height(core.raster(req["terrain"],req["run"],"reference"), sources[0].GetSpatialRef())
    proposed, rejected = Counter(), Counter()
    rows = list(candidates(sources, opts, proposed, rejected))
    gt = sources[0].GetGeoTransform()
    points = list(grad.merge(rows, opts, surface, gt, rejected))
    return dict(proposed=dict(proposed),rejected=dict(rejected),points=points+holdout,
                craters=original["craters"],revisit=dict(mesh_px=MESH,accepted_spacing_px=opts["spacing"],
                previous_candidates=original["proposed"],held=len(holdout),algorithm=req["revisit"]))


if __name__=="__main__":
    gdal.UseExceptions()
    osr.UseExceptions()
    gdal.SetCacheMax(128*1024**2)
    cv.setNumThreads(1)
    cv.setRNGSeed(189)
    data = measure(json.loads(Path("measure.json").read_text()))
    Path("optical.json").write_text(json.dumps(data,allow_nan=False))
