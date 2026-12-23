"""Verify the advisory DOM sources against a previously frozen visual mosaic.

Run with the GDAL science environment. Only reads registered lab outputs.
"""
from argparse import ArgumentParser
from collections import Counter
from pathlib import Path
import sys

import numpy as np
from osgeo import gdal

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lunar_dom_compare import read_run, open_images, geo, tr
import dom_review as review
import dom_model


def compare(root, baseline, name):
    before, old_report, old = read_run(root, baseline)
    plan, report, ds = read_run(root, name)
    assert plan["upstream"] == before["upstream"] and plan["grids"] == before["grids"]
    assert plan["options"] == {**before["options"], "source_review": True}
    assert {**old_report, "source_review": report["source_review"]} == report
    expected = {v[0] for v in review.SPECS}
    assert set(ds) - set(old) <= expected and not set(old) - set(ds)
    grid = plan["grids"]["output"]
    inputs = open_images(plan, report)
    n = 0
    counts = Counter(dict.fromkeys(review.FLAGS,0))
    for win, outer, core in tr.tiles(grid, edge=259, margin=dom_model.TONE_SUPPORT):
        for k in old:
            a, b = old[k], ds[k]
            assert a.RasterCount == b.RasterCount and a.GetGeoTransform() == b.GetGeoTransform()
            for i in range(1, a.RasterCount + 1):
                x, y = a.GetRasterBand(i), b.GetRasterBand(i)
                assert x.GetNoDataValue() == y.GetNoDataValue()
                assert np.array_equal(x.ReadAsArray(*win), y.ReadAsArray(*win)), (k, i, win)
                n += win[2] * win[3]
        selected, valid = geo.pixels(ds["source"], win)
        chips = []
        for im in inputs:
            z, good, attr, _ = im.read(outer)
            _, eligible, _, texture = im.quality(z,good,attr)
            m = dict(signal=review.signal(im,z,good,attr,core), good=eligible[core].copy(),
                     texture=texture[core].copy())
            if plan["options"].get("sun_guided"):
                m["light"] = im.light(outer)[core].copy()
            chips.append(m)
        result = review.review(inputs, chips, selected.astype("i8") - 1, valid)
        review.accumulate(counts,result)
        for role, (data, known) in result.items():
            raw, ok = geo.pixels(ds[role],win)
            assert np.array_equal(known,ok) and np.array_equal(data[ok],raw[ok]), (role,win)
    assert counts == report["source_review"]["counts"]
    print("identical raster layers", len(old), "samples", n)
    print("review", dict(counts))


if __name__ == "__main__":
    cli = ArgumentParser(description=__doc__)
    cli.add_argument("root",type=Path)
    cli.add_argument("baseline")
    cli.add_argument("version")
    args = cli.parse_args()
    gdal.UseExceptions()
    compare(args.root.resolve(),args.baseline,args.version)
