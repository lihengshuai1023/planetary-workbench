"""Isolated read-only pass over successful DEM branches. Never count filled terrain."""
from bisect import bisect_right
import json
from pathlib import Path
import runpy

import numpy as np
from osgeo import gdal,osr


class _GapSamples:
    """Track only sampled cells while GapCounter merges four-connected runs."""
    def __init__(self,points):
        self.row=0
        self.rows={}
        self.hits={}
        self.areas={}
        self.sizes=np.zeros(len(points),dtype="i8")
        for i,(x,y) in enumerate(points):
            self.rows.setdefault(int(y),[]).append((int(x),i))

    def __call__(self,runs,merged,active):
        for old,new in merged.items():
            if old in self.hits:
                self.hits.setdefault(new,[]).extend(self.hits.pop(old))
        # Retire labels before they can be reused by a new, disconnected gap.
        for key in self.hits.keys()-active.keys():
            self.sizes[self.hits.pop(key)]=self.areas[key]
        for x,i in self.rows.pop(self.row,()):
            j=bisect_right(runs,(x,float("inf")))-1
            if j>=0 and x<runs[j][1]:
                self.hits.setdefault(runs[j][2],[]).append(i)
        self.row+=1
        self.areas={k:active[k] for k in self.hits}


def measure(grid,files,points):
    ops=runpy.run_path(str(Path(__file__).with_name("production_raster.py")))
    gaps=runpy.run_path(str(Path(__file__).with_name("coverage_metrics.py")))["GapCounter"]()
    mask=ops["area_mask"](grid)
    ref=osr.SpatialReference()
    ref.ImportFromWkt(grid["wkt"])
    def aligned(path):
        ds=ops["open_raster"](path)
        if ((ds.RasterXSize,ds.RasterYSize)!=(grid["width"],grid["height"])
                or not np.allclose(ds.GetGeoTransform(),ops["geotransform"](grid),rtol=0,atol=1.e-6)
                or not ds.GetSpatialRef().IsSame(ref)):
            raise ValueError("主备实测支撑图与冻结格网不一致")
        return ds
    products=[aligned(f["product"]) for f in files]
    counts=[aligned(f["count"]) for f in files if f.get("count")]
    direct=len(counts)==len(products)
    total=valid=occupied=0
    codes=np.zeros(len(points),dtype="u1")
    track=_GapSamples(points) if len(points) else None
    order=np.argsort(points[:,1])
    y=points[order,1]
    for win in ops["strips"](mask):
        area=mask.ReadAsArray(*win)>0
        present=np.zeros_like(area)
        measured=np.zeros_like(area)
        for ds in products:
            present|=ops["pixels"](ds,win)[1]
        if direct:
            for ds in counts:
                n,ok=ops["pixels"](ds,win)
                measured|=ok&(n>0)
            occupied+=int(np.count_nonzero(area&measured))
        present&=area
        total+=int(area.sum())
        valid+=int(present.sum())
        gaps.feed(area & ~present,track)
        lo,hi=np.searchsorted(y,[win[1],win[1]+win[3]])
        at=order[lo:hi]
        at=at[(points[at,0]>=0)&(points[at,0]<grid["width"])]
        ix=points[at,1]-win[1],points[at,0]
        # 0 outside / 1 DEM gap / 2 DEM available. Bit 4 denotes a direct point.
        codes[at]=area[ix]*(1+present[ix].astype("u1")+4*measured[ix].astype("u1"))
    if not total:
        raise ValueError("实测支撑图没有有效的研究区格心")
    if track and gaps.largest:
        track([],{}, {})  # close gaps touching the last row
        # Bit 8 marks ALL tied maxima, including components crossing strips.
        codes[track.sizes==gaps.largest]|=8
    return dict(area_pixels=total,valid_pixels=valid,direct_pixels=occupied if direct else None,
                largest_gap_m2=gaps.report(grid["resolution_m"])["largest_gap_m2"]),codes


if __name__=="__main__":
    gdal.UseExceptions()
    gdal.SetConfigOption("GDAL_PAM_ENABLED","NO")
    gdal.SetConfigOption("GDAL_DISABLE_READDIR_ON_OPEN","EMPTY_DIR")
    gdal.SetCacheMax(64*1024**2)
    req=json.loads(Path("request.json").read_text("utf-8"))
    stats,codes=measure(req["grid"],req["files"],np.load("points.npy",allow_pickle=False))
    np.save("codes.npy",codes,allow_pickle=False)
    Path("support.json").write_text(json.dumps(stats,allow_nan=False),"utf-8")
