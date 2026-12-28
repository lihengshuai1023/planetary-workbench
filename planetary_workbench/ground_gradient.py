"""Optional multi-directional matching on a common terrain grid.

The ordinary matcher is frozen separately for reproducible existing networks.
Directional nominations do not depend on fitted translations or final check
residuals. A point earns its second coordinate only through measurements of the
other image, with return, scale, spatial and native-camera checks.
"""
from collections import Counter, defaultdict
import json
import math
from pathlib import Path
import sys

import cv2 as cv
import numpy as np
from osgeo import gdal, osr

# This processor is launched with the isolated scientific interpreter (-I).
sys.path.insert(0, str(Path(__file__).resolve().parent))
import ground_match as core


RADIUS = 14
SECOND = 20
MARGIN = 34


def gradient_image(image):
    smooth = cv.GaussianBlur(image, (5, 5), .8)
    return [cv.Sobel(smooth, cv.CV_32F, i, 1-i, ksize=3) for i in (1, 0)]


def correlation(reference, target, radius):
    """Largest canonical gradient correlation at each translation.

    Orthogonalize the template once. In the search region the trace and
    determinant of the 2x2 generalized eigenproblem suffice. Computing all
    shifts together avoids inverting two small matrices for every pixel.
    """
    a, b = reference
    c, d = target
    xx, yy, xy = [np.sum(z, dtype=np.float64) for z in (a*a, b*b, a*b)]
    det_a = xx*yy - xy*xy
    if xx+yy < 1.e-5 or det_a <= .01*(xx+yy)**2:
        return None
    a, b = a/math.sqrt(xx), (b-a*float(xy/xx))/math.sqrt(det_a/xx)
    n = 2*radius+1

    def box(z):
        return cv.boxFilter(z, cv.CV_64F, (n, n), normalize=False)[radius:-radius, radius:-radius]

    u, v, w = box(c*c), box(d*d), box(c*d)
    det_b = u*v-w*w
    ok = (u+v > 1.e-5) & (det_b > .01*(u+v)**2)
    if not ok.any():
        return None
    det_b[~ok] = 1.
    h, i, j, k = [cv.matchTemplate(y, x, cv.TM_CCORR) for x in (a, b) for y in (c, d)]
    tr = (v*(h*h+j*j)+u*(i*i+k*k)-2*w*(h*i+j*k))/det_b
    det = (h*k-i*j)**2/det_b
    rho = np.sqrt(np.clip(.5*(tr+np.sqrt(np.maximum(0., tr*tr-4*det))), 0., 1.))
    rho[~ok] = -1.
    return rho


def search(left, right, a, center, radius, reach):
    x, y = a
    u, v = center
    h, w = left["mask"].shape
    half = radius+reach
    if min(x, y, w-1-x, h-1-y) < radius or min(u, v, w-1-u, h-1-v) < half:
        return None
    ref = np.s_[y-radius:y+radius+1, x-radius:x+radius+1]
    dst = np.s_[v-half:v+half+1, u-half:u+half+1]
    score = correlation([g[ref] for g in left["gradient"]], [g[dst] for g in right["gradient"]], radius)
    if score is None:
        return None
    # A peak abutting a masked edge has insufficient support for subpixels.
    support = (right["dist"][v-reach:v+reach+1, u-reach:u+reach+1] > radius+5) & (score >= 0)
    score[~support] = -1.
    _, _, _, (px, py) = cv.minMaxLoc(score)
    if not support[max(0,py-1):py+2, max(0,px-1):px+2].all():
        return None
    return core.subpixel(score, center, reach)


def refine(left, right, a, opts, reach):
    evidence = search(left, right, a, a, RADIUS, reach)
    if not evidence:
        return "edge"
    guess, coarse, margin = evidence
    score = opts["correlation"]
    gap = opts["peak_gap"]
    if coarse < score or margin < gap:
        return "ambiguous"
    # Independent full search in reverse guards against repeated small
    # craters. Search around the observed second-image location, without
    # assuming a fitted displacement or the original first-image position.
    q = tuple(map(round, guess))
    inverse = search(right, left, q, q, RADIUS, reach)
    if not inverse or inverse[1] < score*.9 or inverse[2] < gap*.9:
        return "gradient_reciprocal"
    if math.dist(inverse[0], (a[0]+q[0]-guess[0], a[1]+q[1]-guess[1])) > opts["consistency"]*1.5:
        return "gradient_reciprocal"
    first = core.directional_peak(left, right, a, guess, RADIUS, 6)
    if not first or first[1] < score:
        return "ambiguous"
    t, c, _ = first
    back = core.directional_peak(right, left, t, a, RADIUS, 8)
    other = core.directional_peak(left, right, a, t, SECOND, 5)
    if not back or not other:
        return "reverse_edge"
    scale, fb = math.dist(other[0], t), math.dist(a, back[0])
    if (min(other[1], back[1]) < score*.9 or back[2] < gap*.9 or math.dist(guess,t) > 1.5
            or fb > opts["consistency"] or scale > opts["consistency"]*1.5 or math.dist(a,t) > reach):
        return "inconsistent"
    return dict(b=t, corr=c, gap=margin, reverse_corr=back[1], reverse_gap=inverse[2],
                scale_corr=other[1], scale_shift=scale, roundtrip=fb, search_px=reach,
                initial_corr=coarse, reciprocal_corr=inverse[1], radius_px=RADIUS, second_radius_px=SECOND)


def groups_for(x0, y0, w, h, opts):
    """Same partition as core.zone. Never normalize a fit patch with withheld pixels."""
    step = opts["block"]
    groups = np.empty((h, w), np.uint8)
    names = ("fit", "tune", "check")
    for y in range(y0//step*step, y0+h, step):
        for x in range(x0//step*step, x0+w, step):
            role = core.zone(x+step/2, y+step/2, opts, 0)
            groups[max(0,y-y0):y+step-y0, max(0,x-x0):x+step-x0] = names.index(role)
    return groups


PURPOSES = ("fit", "tune", "check")


class Partition:
    """Expose a masked, read-only window for conventional multiple-method matching.

    Apply the partition before contrast normalization, descriptor ranking and
    phase correlation. The legacy processor can read it as a single-band
    dataset without materializing an entire orthophoto per purpose.
    """
    def __init__(self, dataset, opts, group):
        self.source, self.opts, self.group = dataset, opts, group
        self.RasterXSize = dataset.RasterXSize
        self.RasterYSize = dataset.RasterYSize

    def GetRasterBand(self, index):
        if index != 1:
            raise ValueError("方向梯度只使用单波段正射影像")
        return self

    def ReadAsArray(self, x, y, w, h):
        raw, mask = core.valid(self.source, x, y, w, h)
        mask &= groups_for(x, y, w, h, self.opts) == self.group
        return np.where(mask, raw, np.float32(np.nan))

    def GetNoDataValue(self):
        return None

    def GetMaskFlags(self):
        # Non-finite samples are already excluded by core.valid.
        return gdal.GMF_ALL_VALID


def seeds(left, right, origin, core_bounds, opts, reach):
    """One well-textured centre per cell, independent of other tiles' results."""
    h, w = left["mask"].shape
    a, b = [np.maximum(0., cv.cornerMinEigenVal(v["norm"], blockSize=15, ksize=3)) for v in (left, right)]
    quality = np.sqrt(a*b)
    quality[(left["dist"] <= MARGIN) | (right["dist"] <= RADIUS+5)] = 0
    x0, y0 = origin
    x, y, x1, y1 = core_bounds
    side = max(32, opts["spacing"])
    bound = reach+RADIUS
    for j in range(y, y1, side):
        v, bottom = max(bound,j-y0), min(j+side-y0,y1-y0,h-bound)
        if bottom <= v:
            continue
        for i in range(x, x1, side):
            u, end = max(bound,i-x0), min(i+side-x0,x1-x0,w-bound)
            if end <= u:
                continue
            _, val, _, (xx, yy) = cv.minMaxLoc(quality[v:bottom,u:end])
            if val > 1.e-7:
                yield xx+u, yy+v


def candidates(sources, opts, proposed, rejected, *, holdout_only=False):
    width, height = sources[0].RasterXSize, sources[0].RasterYSize
    reach = min(opts["search"], opts.get("gradient_search", 32))
    halo = 2*reach+2*MARGIN
    for y in range(0, height, core.CORE):
        for x in range(0, width, core.CORE):
            x0, y0 = max(0,x-halo), max(0,y-halo)
            x1, y1 = min(x+core.CORE,width), min(y+core.CORE,height)
            w, h = min(width,x1+halo)-x0, min(height,y1+halo)-y0
            raw = [core.valid(src, x0, y0, w, h) for src in sources]
            overlap = raw[0][1] & raw[1][1]
            if overlap.sum() < 1000:
                rejected["gradient_empty"] += 1
                continue
            groups = groups_for(x0, y0, w, h, opts)
            for group, purpose in enumerate(PURPOSES):
                allowed = groups == group
                if (overlap & allowed).sum() < 1000:
                    continue
                left, right = [core.prepare(z, mask & allowed) for z, mask in raw]
                if not left or not right:
                    rejected["gradient_weak"] += 1
                    continue
                count_only = holdout_only and purpose == "fit"
                if not count_only:
                    for v in (left, right):
                        v["gradient"] = gradient_image(v["norm"])
                accepted = []
                for a in seeds(left, right, (x0,y0), (x,y,x1,y1), opts, reach):
                    p = [a[0]+x0,a[1]+y0]
                    if core.zone(*p, opts, MARGIN) != purpose:
                        rejected["holdout_buffer"] += 1
                        continue
                    proposed["gradient"] += 1
                    if count_only:
                        continue
                    g = refine(left, right, a, opts, reach)
                    if isinstance(g, str):
                        rejected[g] += 1
                        continue
                    q = [g["b"][0]+x0,g["b"][1]+y0]
                    if core.zone(*q, opts, MARGIN) != purpose:
                        rejected["holdout_buffer"] += 1
                        continue
                    accepted.append(dict(g, a=p, b=q, method="gradient", purpose=purpose,
                         spatial_cells=[core.cell(*pt, opts) for pt in (p,q)] if opts["stride"] else None,
                         window=f"{x//core.CORE}-{y//core.CORE}"))
                for i, row in enumerate(core.uniform(accepted)):
                    if i < 128:
                        yield row
                    else:
                        rejected["tile_limit"] += 1


def merge(rows, opts, surface, gt, rejected):
    """A single geometric screen, spacing gate and quota per purpose."""
    qualified = core.screen(rows, opts, rejected)
    limit = opts["maximum"]
    held = limit//2
    tune = (held+1)//2 if opts["holdout"]=="both" else held if opts["holdout"]=="tune" else 0
    spacing = opts["spacing"]
    for purpose, cap in (("fit",limit), ("tune",tune), ("check",held-tune)):
        occupied = [defaultdict(list), defaultdict(list)]
        n = 0
        for row in core.uniform([r for r in qualified if r["purpose"]==purpose]):
            if n >= cap:
                rejected["pair_limit"] += 1
                continue
            pts = (row["a"],row["b"])
            bins = [(int(p[0]//spacing),int(p[1]//spacing)) for p in pts]
            if any(math.dist(q,p) < spacing for p,(x,y),table in zip(pts,bins,occupied)
                   for i in (x-1,x,x+1) for j in (y-1,y,y+1) for q in table.get((i,j),())):
                rejected["cluster"] += 1
                continue
            xy = [core.projected(gt,p) for p in pts]
            xyz = [surface.at(location) for location in xy]
            if None in xyz:
                rejected["terrain"] += 1
                continue
            for table, cell, p in zip(occupied,bins,pts):
                table[cell].append(p)
            n += 1
            yield dict(row,xy=xy,xyz=xyz)


def measure(req, *, holdout_only=False):
    opts = req["options"]
    sources = [core.raster(r, req["run"], "ortho") for r in req["views"]]
    left, right = sources
    gt = left.GetGeoTransform()
    if (gt != right.GetGeoTransform() or left.RasterXSize != right.RasterXSize or
            left.RasterYSize != right.RasterYSize or not left.GetSpatialRef().IsSame(right.GetSpatialRef())):
        raise ValueError("方向梯度匹配需要同一正射格网")
    dem = core.raster(req["terrain"], req["run"], "reference")
    surface = core.Height(dem, left.GetSpatialRef())
    proposed, rejected = Counter(), Counter()
    hints, evidence = core.crater_hints(req["craters"],opts) if "craters" in req else ([],None)
    other = [m for m in opts["methods"] if m != "gradient"]
    rows = list(candidates(sources, opts, proposed, rejected, holdout_only=holdout_only))
    if other or hints or req["hints"]:
        regular = dict(opts,methods=other)
        if not opts["stride"]:
            rows.extend(core.candidates(left, right, regular, req["hints"], rejected, proposed, hints))
        else:
            for group, purpose in enumerate(PURPOSES):
                if purpose != "fit" and opts["holdout"] not in ("both",purpose):
                    continue
                views = [Partition(ds,opts,group) for ds in sources]
                seeds = [(a,b) for a,b in req["hints"] if core.zone(*a,opts,56) == purpose]
                boxes = [item for item in hints if item["purpose"] == purpose]
                batch = core.candidates(*views, regular, seeds, rejected, proposed, boxes)
                rows.extend(p for p in batch if p["purpose"] == purpose)
    if holdout_only:
        rows = [r for r in rows if r["purpose"] != "fit"]
    points = list(merge(rows, opts, surface, gt, rejected))
    return dict(proposed=dict(proposed),rejected=dict(rejected),points=points,craters=evidence)


if __name__=="__main__":
    gdal.UseExceptions()
    osr.UseExceptions()
    gdal.SetCacheMax(128*1024**2)
    cv.setNumThreads(1)
    cv.setRNGSeed(189)
    request = json.loads(Path("measure.json").read_text())
    data = measure(request)
    Path("optical.json").write_text(json.dumps(data,allow_nan=False))
