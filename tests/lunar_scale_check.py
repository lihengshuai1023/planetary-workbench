"""Read-only audit of the same exposures projected on two different grids.

Run with PYTHONPATH=.:tests. Only completed orthos in the isolated project
libraries enter the comparison. No matches or bundle controls are generated.
"""
from argparse import ArgumentParser
from collections import Counter
from contextlib import chdir, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from osgeo import gdal, osr

from lunar_camera_transfer import Library, correspondence, require
from planetary_workbench import production_raster as raster
from planetary_workbench.production import artifact


def averages(a, edges):
    """Piecewise-constant integration on the last axis, including fractional ends.

    Values beyond the grid contribute zero. Keep the *full* requested width
    as denominator even on the edge. Do this for the support mask as well.
    """
    width = np.diff(edges)
    t = np.clip(edges, 0, a.shape[-1])
    i = np.minimum(t.astype(np.int64), a.shape[-1]-1)
    sums = np.empty(a.shape, dtype=np.float64)
    sums[..., 0] = 0.
    np.cumsum(a[..., :-1], axis=-1, dtype=np.float64, out=sums[..., 1:])
    return np.diff(sums[..., i] + a[..., i]*(t-i), axis=-1) / width


def to_coarse(values, good, x, y):
    def reduce(a):
        return averages(averages(a, x).T, y).T
    support = reduce(good)
    sums = reduce(np.where(good, values, 0.))
    return np.divide(sums, support, out=np.zeros_like(sums), where=support>1e-10), support


def ncc(a, b, ok):
    """Compare all nine integer offsets on exactly the same interior samples."""
    inner = ok[1:-1, 1:-1].copy()
    for j in range(3):
        for i in range(3):
            inner &= ok[j:j+inner.shape[0], i:i+inner.shape[1]]
    count = int(inner.sum())
    if count < 128:
        return {}
    target = a[1:-1, 1:-1][inner].astype(np.float64)
    target -= target.mean()
    energy = np.sum(target**2)
    if not energy:
        return {}
    scores = {}
    for j in range(3):
        for i in range(3):
            v = b[j:j+inner.shape[0], i:i+inner.shape[1]][inner].astype(np.float64)
            v -= v.mean()
            denom = np.sqrt(energy*np.sum(v**2))
            if not denom:
                return {}
            scores[i-1, j-1] = float(np.sum(target*v)/denom)
    return scores


@contextmanager
def aoi(grid):
    # area_mask creates area.tif. Keep it confined to its own temporary dir.
    with TemporaryDirectory() as directory, chdir(directory):
        dataset = raster.area_mask(grid)
        try:
            yield dataset
        finally:
            dataset.Close()


def orthos(lib):
    steps = {step["id"]:step for step in lib.plan["steps"]}
    out = {}
    for rec in lib.state["completed"]:
        if rec["kind"]=="ortho":
            product = lib.plan["images"][steps[rec["id"]]["index"]]["product_id"]
            require(product not in out and product in lib.cameras, "正射步骤无对应相机或重复")
            out[product] = rec
    return out


def open_ortho(lib, rec, product):
    item, = [f for f in rec["files"] if f["role"]=="product"]
    path = artifact(lib.run/"results"/rec["id"], item, full=True)
    ds = raster.open_raster(path)
    g = lib.grid
    srs = osr.SpatialReference()
    srs.ImportFromWkt(g["wkt"])
    # GDAL may write scale_factor=1 for a polar true-scale latitude at ±90.
    actual = ds.GetSpatialRef()
    expected = raster._projection_parameters(srs)
    require((actual.IsSame(srs) or (expected and raster._projection_parameters(actual)==expected
            and actual.GetDataAxisToSRSAxisMapping()==srs.GetDataAxisToSRSAxisMapping())) and
            np.allclose(ds.GetGeoTransform(), raster.geotransform(g), atol=1e-8, rtol=0) and
            (ds.RasterXSize, ds.RasterYSize)==(g["width"], g["height"]),
            f"{product} 投影或格网与冻结方案不符")
    meta = dict(WORKBENCH_PRODUCT="ortho", WORKBENCH_RUN=lib.run.name, SOURCE_PRODUCT_ID=product,
                PIXEL_VALUES=rec["result"]["unit"], LUNAR_RADIUS_M="1737400", SURFACE="reference_dem")
    require(all(ds.GetMetadataItem(k)==v for k,v in meta.items()), f"{product} 正射来源不符")
    return ds


def audit_grid(ds, mask, summary):
    valid = area = 0
    for window in raster.windows(ds):
        _, ok = raster.pixels(ds, window)
        inside = mask.ReadAsArray(*window)!=0
        require(not (ok & ~inside).any(), "在研究区外或内环发现有效值")
        valid += int(ok.sum())
        area += int(inside.sum())
    require((valid, area)==(summary["valid_pixels"], summary["area_pixels"]),
            "统计与实测有效像元或研究区不符")
    return valid


def compare(coarse, fine, a, b, n_old, n_new, block=192):
    g, h = coarse.grid, fine.grid
    p, q = g["resolution_m"], h["resolution_m"]
    require(g["proj"]==h["proj"] and g["mask"]==h["mask"] and 0<q<p, "投影、格距或研究区不兼容")
    x = (g["extent"][0]-h["extent"][0]+np.arange(g["width"]+1)*p)/q
    y = (h["extent"][3]-g["extent"][3]+np.arange(g["height"]+1)*p)/q
    centres, offcentre, results = [], Counter(), []
    intersection = 0.
    for row in range(0, g["height"], block):
        end = min(row+block, g["height"])
        top = max(0, int(np.floor(y[row])))
        bottom = min(h["height"], int(np.ceil(y[end])))
        if top>=bottom:
            continue
        values, good = raster.pixels(b,(0,top,h["width"],bottom-top))
        mean, support = to_coarse(values, good, x, y[row:end+1]-top)
        old, ok = raster.pixels(a,(0,row,g["width"],end-row))
        intersection += float(support[ok].sum())*p**2
        common = ok & (support >= 1.-1e-8)
        for col in range(0,g["width"],block):
            region = np.s_[:, col:col+block]
            if common[region].sum()<128:
                continue
            scores = ncc(old[region], mean[region], common[region])
            if scores:
                centre = scores[0,0]
                centres.append(centre)
                best = max(scores, key=scores.get)
                if scores[best] > centre + 1.e-10:
                    offcentre[best] += 1
                    results.append((col,row, best, round(scores[best]-centre,6)))
    union = n_old*p*p + n_new*q*q - intersection
    require(0 <= intersection <= min(n_old*p*p,n_new*q*q)+1e-4, "交集面积超出有效面积")
    print("valid", n_old, n_new, "intersection_m2", round(intersection,3),
          "mask_iou", round(intersection/union,6) if union else None,
          "centred/available", len(centres)-len(results), "/", len(centres),
          "median_r", round(float(np.median(centres)),6) if centres else None,
          "offsets", dict(offcentre), "top_delta", sorted(results,key=lambda r:-r[3])[:3])


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("reference",type=Path)
    parser.add_argument("trial",type=Path)
    parser.add_argument("--prior",default="gradient-dense")
    parser.add_argument("--start",type=int,default=1,help="First completed image, 1 based")
    parser.add_argument("--full",action="store_true",help="Also rehash all frozen cameras")
    args = parser.parse_args()
    gdal.UseExceptions()
    gdal.SetConfigOption("GDAL_PAM_ENABLED","NO")
    gdal.SetCacheMax(192*1024**2)
    old, new = Library(args.reference), Library(args.trial)
    job, _, token = old.network(args.prior)
    solved = correspondence(old,new,job,args.full)
    require(token==solved["network_sha256"],"原解与来源版本不符")
    first, second = orthos(old), orthos(new)
    require(1<=args.start<=len(second) and set(second)<=set(first), "输入景缺失")
    print("steps", len(second), "/", len(first), "metres", old.grid["resolution_m"],new.grid["resolution_m"])
    with aoi(old.grid) as ma, aoi(new.grid) as mb:
        for i, (prod, cur) in enumerate(second.items(), 1):
            if i<args.start:
                continue
            prev = first[prod]
            require(prev["result"]["unit"]==cur["result"]["unit"], "定量单位不同")
            print(i, prod, end=" ")
            with open_ortho(old,prev,prod) as a, open_ortho(new,cur,prod) as b:
                count_a = audit_grid(a,ma,prev["result"]["raster"])
                count_b = audit_grid(b,mb,cur["result"]["raster"])
                compare(old,new,a,b,count_a,count_b)
    print("same observation resampling only, no independent test or production changes")


if __name__=="__main__":
    main()
