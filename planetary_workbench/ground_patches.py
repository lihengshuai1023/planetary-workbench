"""Read-only optical remeasurement of two original, independent map locations.

Runs under the isolated, already selected scientific interpreter. The inputs
do not include a corrected camera, a residual, an adjustment or a check point.
"""
from contextlib import ExitStack
import json
import math
from pathlib import Path
import sys

import cv2 as cv
import numpy as np
from osgeo import gdal

if __package__:
    from . import ground_match as core
else:
    sys.path.insert(0,str(Path(__file__).resolve().parent))
    import ground_match as core


def read_patch(dataset, grid, xy, half, bounds=None):
    unit=grid["resolution_m"]
    x=(xy[0]-grid["extent"][0])/unit-.5
    y=(grid["extent"][3]-xy[1])/unit-.5
    l,t=max(0,round(x)-half),max(0,round(y)-half)
    r,b=min(grid["width"],round(x)+half+1),min(grid["height"],round(y)+half+1)
    if bounds is not None:
        l,t=max(l,bounds[0]),max(t,bounds[1])
        r,b=min(r,bounds[2]),min(b,bounds[3])
    if l>=r or t>=b:
        return None,(x-l,y-t)
    z,ok=core.valid(dataset,l,t,r-l,b-t)
    view=core.prepare(z,ok)
    if view is not None:
        view["valid_pixels"]=ok
    return view,(x-l,y-t)


def covered(view,point,radius):
    x,y=map(round,point)
    good=view["valid_pixels"]
    return (min(x,y,good.shape[1]-x-1,good.shape[0]-y-1)>=radius and
            bool(good[y-radius:y+radius+1,x-radius:x+radius+1].all()))


def diagnose(images, grid, positions, radii, distance, *, full_support=True, missing=None, bounds=None):
    """Forward and backward searches start at their own measured locations."""
    res=grid["resolution_m"]
    s=max(5,math.ceil(distance/res-1e-10))
    m=math.ceil(max(radii)/res)+s+50
    if m>512:
        raise ValueError("window too large")
    limits=bounds if bounds is not None else [None,None]
    (a,p),(b,q)=[read_patch(ds,grid,xy,m,box) for ds,xy,box in zip(images,positions,limits,strict=True)]
    def clipped(margin):
        for (u,v),box in zip(positions,limits,strict=True):
            if box is None:
                continue
            x=round((u-grid["extent"][0])/res-.5)
            y=round((grid["extent"][3]-v)/res-.5)
            if ((box[0]>0 and x-margin<box[0]) or (box[1]>0 and y-margin<box[1]) or
                    (box[2]<grid["width"] and x+margin>=box[2]) or
                    (box[3]<grid["height"] and y+margin>=box[3])):
                return True
        return False
    result={}
    for radius in radii:
        size=max(6,round(radius/res))
        # The circular distance bound in the matcher cannot exclude a
        # NoData hole at the corner of this larger, square search window.
        margin=size+s+5
        if full_support and clipped(margin):
            result[radius]=None
            if missing is not None:
                missing.append("window_boundary")
            continue
        if (a is None or b is None or (full_support and
                (not covered(a,p,margin) or not covered(b,q,margin)))):
            result[radius]=None
            if missing is not None:
                missing.append("masked" if a is not None and b is not None else "low_texture")
            continue
        f=core.directional_peak(a,b,p,q,size,s)
        g=core.directional_peak(b,a,q,p,size,s)
        if not f or not g:
            result[radius]=None
            continue
        fwd=np.subtract(f[0],q)*[res,-res]
        bwd=np.subtract(g[0],p)*[res,-res]
        result[radius]=dict(r=size*res,search=s*res,delta=fwd.tolist(),reverse=bwd.tolist(),
                            closure=math.hypot(*(fwd+bwd)),score=min(f[1],g[1]),gap=min(f[2],g[2]))
    return result


def measure(req):
    grid=req["grid"]
    r=grid["resolution_m"]
    expected=(grid["extent"][0],r,0.,grid["extent"][3],0.,-r)
    r1,r2,s=req["radius_px"],req["second_px"],req["reach_px"]
    if not (6<=r1<r2<=160 and 5<=s<=96) or len(req["items"])>256:
        raise ValueError("重测窗口或批次数量超出范围")
    outputs=[]
    with ExitStack() as stack:
        dem=stack.enter_context(core.raster(req["terrain"],req["run"],"reference"))
        surface=core.Height(dem,dem.GetSpatialRef())
        opened={}
        for entry in req["items"]:
            images=[]
            for key in entry["edge"]:
                if key not in opened:
                    src=req["ortho"][str(key)]
                    ds=stack.enter_context(core.raster(src,req["run"],"ortho"))
                    if (not np.allclose(ds.GetGeoTransform(),expected,atol=1e-7,rtol=0) or
                            ds.RasterXSize!=grid["width"] or ds.RasterYSize!=grid["height"] or
                            not ds.GetSpatialRef().IsSame(dem.GetSpatialRef()) or
                            ds.GetMetadataItem("SOURCE_PRODUCT_ID")!=src["product"] or
                            ds.GetMetadataItem("PIXEL_VALUES")!=src["unit"]):
                        raise ValueError("重测正射的产品、单位或格网已变化")
                    opened[key]=ds
                images.append(opened[key])
            xy=entry["xy"]
            if len(images)!=2 or len(xy)!=2:
                raise ValueError("缺少重测位置")
            if any(not (0<=x<grid["width"] and 0<=y<grid["height"]) for x,y in
                   (((u-expected[0])/r,(expected[3]-v)/r) for u,v in xy)):
                outputs.append(dict(first=None,second=None,positions={},outside=True))
                continue
            missing=[]
            rmap=diagnose(images,grid,xy,[r1*r,r2*r],s*r,missing=missing,bounds=entry["bounds"])
            first,second=rmap[r1*r],rmap[r2*r]
            positions={}
            for name in ("same","forward","reverse"):
                if name!="same" and first is None:
                    continue
                # The template observation stays in place. Test each direction
                # separately and also transport the unaltered original locations.
                measured=[list(p) for p in xy]
                if name!="same":
                    end=int(name=="forward")
                    d=first["delta" if end else "reverse"]
                    measured[end]=[v+dv for v,dv in zip(xy[end],d,strict=True)]
                xyz=list(map(surface.at,measured))
                if None not in xyz:
                    positions[name]=dict(xy=measured,xyz=xyz)
            outputs.append(dict(first=first,second=second,positions=positions,missing=missing))
    return outputs


if __name__=="__main__":
    gdal.UseExceptions()
    gdal.SetCacheMax(160*1024**2)
    cv.setNumThreads(1)
    payload=json.load(sys.stdin)
    print(json.dumps(measure(payload),allow_nan=False,separators=(",",":")))
