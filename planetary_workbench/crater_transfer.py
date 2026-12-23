"""Read-only re-identification of an old detection in a new orthophoto.

The old and current orthos must describe the same exposure and have the same
map projection and scale. No common motion across boxes is fitted, including
across holdout groups. A relocated box is a search hint, never a measurement.
"""
from collections import Counter
import json
import math
from pathlib import Path
import sys

import cv2 as cv
import numpy as np
from osgeo import gdal,osr

RADIUS=1737400.
PATCH=24
CORRELATION=.82
SEPARATION=.08
REVERSE=.8


def describe(ds):
    gt=ds.GetGeoTransform(can_return_null=True)
    s=ds.GetSpatialRef()
    if (not gt or not s or not s.IsProjected() or s.GetLinearUnits()!=1 or
            abs(float(s.GetAttrValue("PRIMEM",1) or "inf"))>1e-9 or abs(s.GetSemiMajor()-RADIUS)>1e-4 or abs(s.GetSemiMinor()-RADIUS)>1e-4):
        raise ValueError("需要以月球参考半径 1737400 米、零度本初子午线和米制投影登记的正射图")
    if (not all(math.isfinite(k) for k in gt) or gt[2]!=0 or gt[4]!=0 or
            gt[1]<=0 or not math.isclose(gt[1],-gt[5],rel_tol=1e-8) or ds.RasterCount!=1 or
            gdal.DataTypeIsComplex(ds.GetRasterBand(1).DataType)):
        raise ValueError("原检测图需单波段、北向上、方形像元的 GeoTIFF")
    w,h=ds.RasterXSize,ds.RasterYSize
    return dict(width=w,height=h,extent=[gt[0],gt[3]+h*gt[5],gt[0]+w*gt[1],gt[3]],resolution_m=gt[1])


def geometry(old,new):
    a,b=describe(old),describe(new)
    s,t=old.GetSpatialRef(),new.GetSpatialRef()
    # Older ISIS files name the spherical frame differently. Compare all
    # projection terms, as well as prime meridian, axes and linear units.
    if not s.IsSame(t):
        p,q=s.ExportToProj4().split(),t.ExportToProj4().split()
        if not p or sorted(p)!=sorted(q):
            raise ValueError("两幅正射图投影不同，请先在当前正射图重新检测")
    size=a["resolution_m"]
    if not math.isclose(size,b["resolution_m"],rel_tol=1e-9):
        raise ValueError("两幅正射图像元尺度不同，请使用与当前图相同分辨率的检测版本")
    offset=[(a["extent"][0]-b["extent"][0])/size,(b["extent"][3]-a["extent"][3])/size]
    return dict(grid=a,current=b,offset_px=offset,projection=t.ExportToProj4())


def chip(ds,x,y,r):
    """Padded near the raster edge. Invalid pixels never enter correlations."""
    i,j=max(0,x-r),max(0,y-r)
    w,h=min(x+r+1,ds.RasterXSize)-i,min(y+r+1,ds.RasterYSize)-j
    if w<=0 or h<=0:
        return None
    b=ds.GetRasterBand(1)
    z=b.ReadAsArray(i,j,w,h)
    keep=np.isfinite(z)&(np.abs(z)<1.e29)
    if b.GetNoDataValue() is not None:
        keep&=z!=b.GetNoDataValue()
    if b.GetMaskFlags()!=gdal.GMF_ALL_VALID:
        keep&=b.GetMaskBand().ReadAsArray(i,j,w,h)!=0
    if not keep.any():
        return None
    out=np.zeros((2*r+1,2*r+1),np.float32)
    ok=np.zeros_like(out,dtype=np.uint8)
    region=np.s_[j-y+r:j-y+r+h,i-x+r:i-x+r+w]
    out[region][keep]=z[keep]
    ok[region]=keep
    return out,ok


def locate(template,search,guess,radius):
    """Correlate local high-pass texture, checking full supports and uniqueness."""
    r=PATCH
    u,v=(int(round(k)) for k in guess)
    target=chip(search,u,v,r+radius)
    if target is None or template is None or not template[1].all():
        return None,"no_support"
    def filtered(z):
        return z-cv.GaussianBlur(z,(7,7),1.45)
    ref=filtered(template[0])[3:-3,3:-3]
    if float(ref.std())<1.e-9:
        return None,"flat"
    z,ok=target
    response=cv.matchTemplate(filtered(z)[3:-3,3:-3],ref,cv.TM_CCOEFF_NORMED)
    count=cv.integral(ok,sdepth=cv.CV_32S)
    n=2*r+1
    valid=(count[n:,n:]-count[:-n,n:]-count[n:,:-n]+count[:-n,:-n])==n*n
    if not valid.any():
        return None,"no_support"
    response[~valid]=-1.
    _,score,_,(x,y)=cv.minMaxLoc(response)
    if score<CORRELATION:
        return None,"low_correlation"
    if min(x,y,2*radius-x,2*radius-y)<1 or not valid[y-1:y+2,x-1:x+2].all():
        return None,"edge"
    def offset(a,b):
        return float(np.clip(.5*(a-b)/min(-1e-8,a+b-2*score),-.75,.75))
    px=u+x-radius+offset(response[y,x-1],response[y,x+1])
    py=v+y-radius+offset(response[y-1,x],response[y+1,x])
    response[max(0,y-4):y+5,max(0,x-4):x+5]=-1.
    gap=float(score-response.max())
    if gap<SEPARATION:
        return None,"ambiguous"
    return ((px,py),float(score),gap),None


def transfer(old,new,rows,radius,model):
    dx,dy=model["offset_px"]
    w,h=new.RasterXSize,new.RasterYSize
    failures=Counter()
    moved=[]
    for row in rows:
        # A detector box centre is edge-based. Round an anchor to a native
        # pixel centre, carry its fractional offset through both directions.
        x,y=[v-.5 for v in row["xy"]]
        i,j=round(x),round(y)
        guess=i+dx,j+dy
        if min(guess[0],guess[1],w-1-guess[0],h-1-guess[1])<PATCH-radius:
            failures["outside"]+=1
            continue
        result,why=locate(chip(old,i,j,PATCH),new,guess,radius)
        if why:
            failures[why]+=1
            continue
        (u,v),score,gap=result
        if math.dist((u,v),guess)>radius:
            failures["edge"]+=1
            continue
        a,b=round(u),round(v)
        reverse,why=locate(chip(new,a,b,PATCH),old,(i+a-u,j+b-v),12)
        if why:
            failures["reverse_"+why]+=1
            continue
        fb=math.dist(reverse[0],(i+a-u,j+b-v))
        if fb>REVERSE:
            failures["inconsistent"]+=1
            continue
        xy=[round(u+x-i+.5,5),round(v+y-j+.5,5)]
        if not (0<=xy[0]<w and 0<=xy[1]<h):
            failures["edge"]+=1
            continue
        offset=[round(u-guess[0],5),round(v-guess[1],5)]
        moved.append(dict(row,xy=xy,transfer=dict(original=row["xy"],offset_px=offset,
            correlation=round(min(score,reverse[1]),6),gap=round(min(gap,reverse[2]),6),roundtrip_px=round(fb,5))))
    offsets=np.array([r["transfer"]["offset_px"] for r in moved])
    return dict(rows=moved,report=dict(kept=len(moved),rejected=dict(failures),radius=radius,
        median_px=np.median(offsets,axis=0).round(3).tolist() if moved else None,
        max_roundtrip_px=max((r["transfer"]["roundtrip_px"] for r in moved),default=None),
        min_correlation=CORRELATION,min_gap=SEPARATION,max_reverse=REVERSE,patch_radius=PATCH))


def main(req):
    gdal.UseExceptions()
    osr.UseExceptions()
    gdal.SetConfigOption("GDAL_PAM_ENABLED","NO")
    gdal.SetConfigOption("GDAL_DISABLE_READDIR_ON_OPEN","EMPTY_DIR")
    gdal.SetConfigOption("PROJ_NETWORK","OFF")
    gdal.SetCacheMax(128*1024**2)
    cv.setNumThreads(1)
    cv.setRNGSeed(189)
    old,new=(gdal.OpenEx(req[key],gdal.OF_RASTER|gdal.OF_READONLY,allowed_drivers=["GTiff"])
             for key in ("original","current"))
    model=geometry(old,new)
    if "rows" not in req:
        return model
    return transfer(old,new,req["rows"],req["radius"],model)


if __name__=="__main__":
    try:
        output=main(json.loads(Path("transfer.json").read_text()))
        Path("moved.json").write_text(json.dumps(output,allow_nan=False))
    except Exception as exc:
        print(str(exc),file=sys.stderr)
        sys.exit(1)
