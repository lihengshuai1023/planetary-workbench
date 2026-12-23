"""Terrain-guided optical proposals, run with isolated GDAL / OpenCV.

The HNP optical recipe (mutual RootSIFT, two patch sizes, competing peak
and reverse check) is applied per projected tile. Each end is measured in
its own image. Proposal coordinates are never used as a second observation.
"""
from collections import Counter, defaultdict
import json
import math
from pathlib import Path
import sys

import cv2 as cv
import numpy as np
from osgeo import gdal, osr

RADIUS=1737400.
CORE=768
PATCH=23


def valid(ds,x,y,w,h,out=None):
    band=ds.GetRasterBand(1)
    kw={} if out is None else dict(buf_xsize=out[0],buf_ysize=out[1])
    a=band.ReadAsArray(x,y,w,h,**kw)
    nd=band.GetNoDataValue()
    good=np.isfinite(a)&(np.abs(a)<1.e29)
    if nd is not None:
        good &= a!=np.float32(nd)
    if not (band.GetMaskFlags() & (gdal.GMF_ALL_VALID|gdal.GMF_NODATA)):
        good &= band.GetMaskBand().ReadAsArray(x,y,w,h,**kw)!=0
    return a.astype(np.float32,copy=False),good


def raster(record,run,kind):
    ds=gdal.OpenEx(record["path"],gdal.OF_READONLY|gdal.OF_RASTER,allowed_drivers=["GTiff"])
    meta=ds.GetMetadata()
    if (ds.RasterCount!=1 or meta.get("WORKBENCH_PRODUCT")!=kind or meta.get("WORKBENCH_RUN")!=run
            or meta.get("LUNAR_RADIUS_M")!="1737400" or
            (kind=="reference" and (meta.get("HEIGHT_REFERENCE")!="sphere_1737400" or
                                   ds.GetRasterBand(1).GetUnitType()!="m")) or
            (kind=="ortho" and meta.get("SURFACE")!="reference_dem")):
        raise ValueError("请使用同版月球参考 DEM 与逐景正射影像")
    s=ds.GetSpatialRef()
    if (not s or not s.IsProjected() or s.GetLinearUnits()!=1 or
            max(abs(s.GetSemiMajor()-RADIUS),abs(s.GetSemiMinor()-RADIUS))>.0001):
        raise ValueError("月球球半径或投影单位不一致")
    return ds


def _sample(ds,x,y):
    # Explicit nearest centres. A prebuilt average overview could bring
    # reserved cells or invalid borders into a fitting cell.
    width,height=ds.RasterXSize,ds.RasterYSize
    data=np.empty((len(y),len(x)),np.float32)
    good=np.empty(data.shape,bool)
    for start in range(0,height,512):
        stop=min(start+512,height)
        rows=slice(y.searchsorted(start),y.searchsorted(stop))
        if rows.start<rows.stop:
            a,mask=valid(ds,0,start,width,stop-start)
            ix=np.ix_(y[rows]-start,x)
            data[rows],good[rows]=a[ix],mask[ix]
    return data,good


def _texture(data,mask,fit,sx,sy):
    """Rank coherent local detail, without a common DN cutoff for NAC and SC."""
    good=mask&fit
    rx,ry=(max(1,math.ceil((PATCH+5)/d)) for d in (sx,sy))
    # Keep the full support of the two filters out of the reserved lattice.
    kernel=cv.getStructuringElement(cv.MORPH_RECT,(2*max(7,rx)+1,2*max(7,ry)+1))
    inside=cv.erode(good.astype("uint8"),kernel,borderType=cv.BORDER_CONSTANT,borderValue=0)>0
    if not inside.any():
        return inside,inside
    values=data[good]
    med=float(np.median(values))
    scale=float(np.median(np.abs(values-med)))
    if not scale:
        scale=float(np.max(np.abs(values-med)))
    if not scale:
        return inside,np.zeros_like(inside)
    v=np.arcsinh((np.where(good,data,med)-med)/max(1.e-30,scale))
    smooth=cv.GaussianBlur(v,(5,5),1.)
    band=smooth-cv.GaussianBlur(smooth,(5,5),1.6)
    signal=cv.boxFilter(band*band,-1,(7,7))
    noise=cv.boxFilter((v-smooth)**2,-1,(7,7))
    return inside,inside&(signal>np.maximum(1.e-8,noise*.12))


def coverage(req):
    # A bounded, common sampling lattice. Bitmaps stay in this worker, only
    # per-frame and per-edge counts go into the immutable network plan.
    opts=req["options"]
    def bits(array):
        return int.from_bytes(np.packbits(array).tobytes(),"little")
    masks=[]
    frames=[]
    for i,record in enumerate(req["ortho"]):
        ds=raster(record,req["run"],"ortho")
        w,h=ds.RasterXSize,ds.RasterYSize
        if i==0:
            grid=w,h,ds.GetGeoTransform()
            srs=ds.GetSpatialRef().Clone()
            step=max(1,math.ceil(math.sqrt(w*h)/2048),math.ceil(max(w,h)/8192))
            nx,ny=math.ceil(w/step),math.ceil(h/step)
            sx,sy=w/nx,h/ny
            x,y=((np.arange(n)*2+1)*d//(2*n) for n,d in [(nx,w),(ny,h)])
            fit=np.ones((ny,nx),bool)
            if opts["stride"]:
                col,row=x//opts["block"],y//opts["block"]
                fit=(col+2*row[:,None]+opts["seed"])%opts["stride"]!=0
            rx,ry=(math.ceil(opts["search"]/d) for d in (sx,sy))
            kernel=cv.getStructuringElement(cv.MORPH_RECT,(2*rx+1,2*ry+1))
        elif (w,h,ds.GetGeoTransform())!=grid or not ds.GetSpatialRef().IsSame(srs):
            raise ValueError("正射影像的采样格网不一致，请使用同一版本的同格网正射")
        data,good=_sample(ds,x,y)
        ds=None
        inside,texture=_texture(data,good,fit,sx,sy)
        nearby=cv.dilate(texture.astype("uint8"),kernel)
        frame=tuple(map(bits,(good,inside,texture,nearby)))
        masks.append(frame)
        frames.append(dict(samples=frame[0].bit_count(),interior=frame[1].bit_count(),
                           texture=frame[2].bit_count()))
    pairs=[]
    for a,(am,af,at,an) in enumerate(masks):
        for b in range(a+1,len(masks)):
            bm,bf,bt,bn=masks[b]
            pairs.append(dict(left=a,right=b,samples=(am&bm).bit_count(),
                              interior=(af&bf).bit_count(),texture=(at&bt).bit_count(),
                              nearby=min((at&bn).bit_count(),(bt&an).bit_count())))
    return dict(width=nx,height=ny,sx=sx,sy=sy,frames=frames,pairs=pairs)


def prepare(a,good):
    """Local contrast is for feature matching only. No DN or instrument cut."""
    data=a[good]
    if data.size<1000:
        return None
    med=float(np.median(data))
    scale=max(float(np.median(np.abs(data-med))),float(np.percentile(data,90)-np.percentile(data,10))*.05,1.e-16)
    v=np.arcsinh((np.where(good,a,med)-med)/scale).astype(np.float32)
    smooth=cv.GaussianBlur(v,(0,0),1.05)
    band=smooth-cv.GaussianBlur(smooth,(0,0),7)
    sig=np.sqrt(np.maximum(cv.boxFilter(band*band,-1,(31,31)),0))
    norm=np.clip(band/np.maximum(sig,1.e-4),-3,3)
    feat=np.clip(128+40*norm,0,255).astype("uint8")
    dist=cv.distanceTransform(np.pad(good.astype("uint8"),1),cv.DIST_L2,5)[1:-1,1:-1]
    mask=(dist>PATCH+5)&(sig>1.e-4)
    if not mask.any():
        return None
    return dict(img=feat,norm=norm,dist=dist,mask=mask)


def descriptors(view,method,n):
    if method=="rootsift":
        detector=cv.SIFT_create(nfeatures=n,contrastThreshold=.023,edgeThreshold=9)
    else:
        detector=cv.KAZE_create(threshold=.0015,nOctaves=3)
    pts,d=detector.detectAndCompute(view["img"],view["mask"].astype("uint8")*255)
    if d is None or len(pts)<2:
        return None
    if len(pts)>n:
        indices=sorted(range(len(pts)),key=lambda i:-pts[i].response)[:n]
        pts=[pts[i] for i in indices]
        d=d[indices]
    if method=="rootsift":
        d=np.sqrt(d/(d.sum(1,keepdims=True)+1e-12))
    return pts,d


def mutual(left,right,method,opts):
    features=[descriptors(v,method,opts["features"]) for v in (left,right)]
    if any(q is None for q in features):
        return
    (a,x),(b,y)=features
    bf=cv.BFMatcher(cv.NORM_L2)
    def pairs(u,v):
        return {k.queryIdx:(k.trainIdx,k.distance/max(l.distance,1.e-10)) for k,l in bf.knnMatch(u,v,k=2)
                if k.distance<opts["ratio"]*l.distance}
    forward=pairs(x,y)
    reverse=pairs(y,x)
    for i,(j,r) in forward.items():
        if j not in reverse or reverse[j][0]!=i or not .5<=a[i].size/b[j].size<=2:
            continue
        if math.dist(a[i].pt,b[j].pt)<=opts["search"]:
            yield a[i].pt,b[j].pt,method,1.-max(r,reverse[j][1])


def phase(left,right,opts):
    """Independent local phase estimates provide seeds in descriptor-poor areas."""
    h,w=left["mask"].shape
    size=192
    pad=size//2
    hann=cv.createHanningWindow((size,size),cv.CV_32F)
    for y in range(pad,h-pad+1,128):
        for x in range(pad,w-pad+1,128):
            sl=np.s_[y-pad:y+pad,x-pad:x+pad]
            if min(float(v["mask"][sl].mean()) for v in (left,right))<.9:
                continue
            u,v=(np.ascontiguousarray(q["norm"][sl]).copy() for q in (left,right))
            (dx,dy),q=cv.phaseCorrelate(u,v,hann)
            if q>.08 and math.hypot(dx,dy)<min(opts["search"],pad-8):
                yield (float(x),float(y)),(x+dx,y+dy),"phase",q


def level(view,point):
    x,y=map(round,point)
    if not 0<=x<view["mask"].shape[1] or not 0<=y<view["mask"].shape[0] or not view["mask"][y,x]:
        return 0
    return float(view["dist"][y,x])


def peak(left,right,a,b,r,s):
    if level(left,a)<r+2 or level(right,b)<r+s+2:
        return None
    m=2*r+1
    ref=cv.getRectSubPix(left["norm"],(m,m),tuple(a))
    tar=cv.getRectSubPix(right["norm"],(m+2*s,m+2*s),tuple(b))
    z=cv.matchTemplate(tar,ref,cv.TM_CCOEFF_NORMED)
    return subpixel(z,b,s)


def subpixel(z,b,s):
    if not np.isfinite(z).all():
        return None
    _,val,_,(x,y)=cv.minMaxLoc(z)
    if min(x,y,2*s-x,2*s-y)<1:
        return None
    def sub(u,v,w):
        return float(np.clip(.5*(u-w)/min(-1.e-8,u-2*v+w),-.75,.75))
    ex=sub(z[y,x-1],val,z[y,x+1])
    ey=sub(z[y-1,x],val,z[y+1,x])
    z[max(0,y-4):y+5,max(0,x-4):x+5]=-1.
    return [b[0]+x+ex-s,b[1]+y+ey-s],float(val),float(val-z.max())


def directional_peak(left,right,a,b,r,s):
    """Compare directional derivatives with unknown illumination directions.

    On a locally Lambertian patch with moderate slopes, two different light
    directions can make the raw albedos uncorrelated. The mixed derivatives of
    the relief along these directions are equal. Estimate the most correlated
    linear combinations of the two local gradients. Do not trust a 1-D edge,
    empty support, a truncated peak or a single high correlation alone.
    """
    if level(left,a)<r+5 or level(right,b)<r+s+5:
        return None
    def gradients(view,p,radius):
        size=2*radius+9
        image=cv.getRectSubPix(view["norm"],(size,size),tuple(p))
        image=cv.GaussianBlur(image,(0,0),1.)
        return [cv.Sobel(image,cv.CV_32F,i,1-i,ksize=3)[4:-4,4:-4] for i in (1,0)]
    reference=gradients(left,a,r)
    search=gradients(right,b,r+s)
    n=2*r+1
    # Uncentred gradient cross moments. The images are locally normalised
    # bandpass data. Box sums and four cross-correlations avoid patch loops.
    def box(z):
        return cv.boxFilter(z,cv.CV_64F,(n,n),normalize=False)[r:-r,r:-r]
    aa=np.array([[np.sum(x*y,dtype=np.float64) for x in reference] for y in reference])
    bb=np.array([[box(x*y) for x in search] for y in search]).transpose(2,3,0,1)
    ab=np.array([[cv.matchTemplate(y,x,cv.TM_CCORR) for y in search] for x in reference]).transpose(2,3,0,1)
    def textured(m):
        tr=m[...,0,0]+m[...,1,1]
        return (tr>1.e-5)&(np.linalg.det(m)>.01*tr*tr)
    if not textured(aa):
        return None
    mask=textured(bb)
    bb[~mask]=np.eye(2)
    if not mask.any():
        return None
    prod=np.linalg.inv(aa)@ab@np.linalg.inv(bb)@ab.swapaxes(2,3)
    half=(prod[:,:,0,0]+prod[:,:,1,1])/2
    rho=np.sqrt(np.clip(half+np.sqrt(np.maximum(0,half*half-np.linalg.det(prod))),0.,1.))
    rho[~mask]=-1
    _,_,_,(ix,iy)=cv.minMaxLoc(rho)
    if not mask[max(0,iy-1):iy+2,max(0,ix-1):ix+2].all():
        return None
    return subpixel(rho,b,s)


def refine(left,right,a,b,opts,matcher=peak):
    first=matcher(left,right,a,b,PATCH,10)
    if not first:
        return "edge"
    t,c,g=first
    if c<opts["correlation"] or g<opts["peak_gap"]:
        return "ambiguous"
    second=matcher(left,right,a,t,33,5)
    back=matcher(right,left,t,a,PATCH,10)
    if not second or not back:
        return "reverse_edge"
    t2,c2,g2=second
    au,cb,gb=back
    scale=math.dist(t,t2)
    fb=math.dist(a,au)
    if (min(c2,cb)<opts["correlation"]*.9 or gb<opts["peak_gap"]*.9 or
            scale>opts["consistency"]*1.5 or fb>opts["consistency"] or math.dist(a,t)>opts["search"]):
        return "inconsistent"
    return dict(corr=c,reverse_corr=cb,scale_corr=c2,gap=g,reverse_gap=gb,scale_shift=scale,roundtrip=fb,b=t)


def cell(x,y,opts):
    return math.floor(x/opts["block"]),math.floor(y/opts["block"])


def zone(x,y,opts,pad):
    # Same ground lattice for every pair, computed without fitting a transform.
    side=opts["block"]
    col,row=cell(x,y,opts)
    def group(i,j):
        phase=(i+2*j+opts["seed"])%opts["stride"]
        if phase:
            return "fit"
        # Split only the reserved lattice, with the same role for this cell
        # across all images. The training subset never depends on the split.
        choice=opts.get("holdout","check")
        if choice=="both":
            offsets=opts["row_offsets"]
            periods,y=divmod(j,opts["stride"])
            index=periods*offsets[-1]+offsets[y]+i//opts["stride"]
            return "check" if index%2 else "tune"
        return choice
    if not opts["stride"]:
        return "fit"
    intended=group(col,row)
    for dx in (-1,0,1):
        for dy in (-1,0,1):
            if group(col+dx,row+dy)==intended:
                continue
            u=x-col*side
            v=y-row*side
            if math.hypot(max(0,dx*side-u,u-(dx+1)*side),max(0,dy*side-v,v-(dy+1)*side))<=pad:
                return None
    return intended


def uniform(rows,side=160):
    bins=defaultdict(list)
    for r in rows:
        key=tuple(math.floor(x/side) for x in r["a"])
        bins[key].append(r)
    for batch in bins.values():
        batch.sort(key=lambda t:(-min(t["corr"],t["reverse_corr"]),t["roundtrip"]))
    for j in range(max(map(len,bins.values()),default=0)):
        yield from sorted((v[j] for v in bins.values() if len(v)>j),key=lambda t:-t["corr"])


def screen(rows,opts,rejected):
    fit=[r for r in rows if r["purpose"]=="fit"]
    if len(fit)<opts["minimum"]:
        rejected["too_few"]+=len(fit)
        return [r for r in rows if r["purpose"]!="fit"]
    # Robust translation vote, then a local median gate. Withheld offsets
    # neither determine nor pass through this model.
    offsets=np.array([np.subtract(r["b"],r["a"]) for r in fit])
    median=np.median(offsets,axis=0)
    cells=defaultdict(list)
    for r,off in zip(fit,offsets):
        cells[tuple(int(x//640) for x in r["a"])].append(off)
    out=[]
    for r,off in zip(fit,offsets):
        local=cells[tuple(int(x//640) for x in r["a"])]
        expected=np.median(local,axis=0) if len(local)>=6 else median
        if (np.linalg.norm(expected-median)>opts["drift"] or
                np.linalg.norm(off-expected)>opts["residual"]):
            rejected["geometry"]+=1
        else:
            out.append(r)
    if len(out)<opts["minimum"]:
        rejected["too_few"]+=len(out)
        out=[]
    return out+[r for r in rows if r["purpose"]!="fit"]

def crater_hints(spec,opts):
    """No held crater determines even the translation seed of a fitting one."""
    import hashlib
    from importlib.util import spec_from_file_location,module_from_spec
    path=Path(__file__).resolve().with_name("crater_links.py")
    if hashlib.sha256(path.read_bytes()).hexdigest()!=spec["algorithm"]:
        raise ValueError("撞击坑提名算法与方案不一致")
    definition=spec_from_file_location("crater_links",path)
    engine=module_from_spec(definition)
    definition.loader.exec_module(engine)
    groups=defaultdict(lambda:[[],[]])
    unassigned=0
    for side,table in enumerate(spec["tables"]):
        for r in table:
            role=zone(*(v-.5 for v in r["xy"]),opts,56)
            if role:
                groups[role][side].append(r)
            else:
                unassigned+=1
    hints=[]
    record=dict(buffer=unassigned,groups={})
    for role,tables in groups.items():
        rows,counts=engine.nominate(*tables,spec["settings"])
        record["groups"][role]=dict(sizes=list(map(len,tables)),windows=counts,nominated=len(rows))
        for row in rows:
            hints.append(dict(row,purpose=role,signal=spec["settings"]["signal"]))
    return hints,record


def landmark(left,right,a,b,item,opts,x0,y0):
    """Use one nearby feature of a crater, not its unmeasured box centre.

    Corners originate in the first image. The other endpoint must be observed
    in the second image via a distinct peak and pass the reverse measurement.
    """
    h,w=left["mask"].shape
    radius=min(96,max(5,round(.65*min(item["diameters"]))))
    u,v=map(round,a)
    x,y=max(0,u-radius),max(0,v-radius)
    section=np.s_[y:min(h,v+radius+1),x:min(w,u+radius+1)]
    mask=left["mask"][section].astype("uint8")*255
    if not mask.size or not mask.any():
        return None
    corners=cv.goodFeaturesToTrack(left["img"][section],maxCorners=12,qualityLevel=.05,minDistance=4,mask=mask)
    if corners is None:
        return None
    candidates=[]
    for u,v in corners[:,0,:]:
        p=float(u+x),float(v+y)
        if math.dist(p,a)>radius:
            continue
        q=b[0]+p[0]-a[0],b[1]+p[1]-a[1]
        if any(zone(pt[0]+x0,pt[1]+y0,opts,56)!=item["purpose"] for pt in (p,q)):
            continue
        mode=item["signal"]
        g=refine(left,right,p,q,opts,peak if mode=="intensity" else directional_peak)
        if isinstance(g,str) or zone(g["b"][0]+x0,g["b"][1]+y0,opts,56)!=item["purpose"]:
            continue
        if mode=="agree":
            second=refine(left,right,p,q,opts)
            if isinstance(second,str) or math.dist(second["b"],g["b"])>opts["consistency"]:
                continue
            g["intensity_delta"]=math.dist(second["b"],g["b"])
        candidates.append((min(g["corr"],g["reverse_corr"]),p,q,g))
    if not candidates:
        return None
    _,p,q,match=max(candidates,key=lambda r:r[0])
    match["crater"]=item
    return p,q,match


def candidates(ds1,ds2,opts,hints,rejected,proposed,nominated=()):
    """Disjoint core assignment and halos avoid truncating boundary matches."""
    width,height=ds1.RasterXSize,ds1.RasterYSize
    pad=opts["search"]+64
    seed_bins=defaultdict(list)
    for a,b in hints:
        seed_bins[max(0,int(a[0]//CORE)),max(0,int(a[1]//CORE))].append((a,b,None))
    for item in nominated:
        a,b=([v-.5 for v in item[k]] for k in ("a","b"))
        seed_bins[max(0,int(a[0]//CORE)),max(0,int(a[1]//CORE))].append((a,b,item))
    for y in range(0,height,CORE):
        for x in range(0,width,CORE):
            x0,y0=max(0,x-pad),max(0,y-pad)
            w,h=min(width,x+CORE+pad)-x0,min(height,y+CORE+pad)-y0
            aa,am=valid(ds1,x0,y0,w,h)
            bb,bm=valid(ds2,x0,y0,w,h)
            if min(am.sum(),bm.sum())<1000:
                rejected["empty_windows"]+=1
                continue
            left,right=prepare(aa,am),prepare(bb,bm)
            if not left or not right:
                rejected["weak_windows"]+=1
                continue
            seeds=[]
            for a,b,item in seed_bins[x//CORE,y//CORE]:
                a=(a[0]-x0,a[1]-y0)
                b=(b[0]-x0,b[1]-y0)
                if item is None:
                    seeds.append((a,b,"crater",2.))
                    continue
                proposed["landmark"]+=1
                found=landmark(left,right,a,b,item,opts,x0,y0)
                if found:
                    p,q,g=found
                    seeds.append((p,q,"landmark",2.+min(g["corr"],g["reverse_corr"]),g))
                else:
                    rejected["unmeasured_crater"]+=1
            for m in opts["methods"]:
                if m=="phase":
                    seeds.extend(phase(left,right,opts))
                else:
                    seeds.extend(mutual(left,right,m,opts))
            used_by_role=defaultdict(lambda:[defaultdict(list),defaultdict(list)])
            step=opts["spacing"]
            accepted=[]
            for a,b,label,score,*pair in sorted(seeds,key=lambda t:-t[3]):
                p=[a[0]+x0,a[1]+y0]
                if not pair:
                    if not (x<=p[0]<x+CORE and y<=p[1]<y+CORE):
                        continue
                    proposed[label]+=1
                border=100 if label=="phase" else 56
                part=zone(*p,opts,border)
                if not part or part!=zone(b[0]+x0,b[1]+y0,opts,border):
                    rejected["holdout_buffer"]+=1
                    continue
                g=pair[0] if pair else refine(left,right,a,b,opts)
                if isinstance(g,str):
                    rejected[g]+=1
                    continue
                t=g["b"]
                q=[t[0]+x0,t[1]+y0]
                if zone(*q,opts,border)!=part:
                    rejected["holdout_buffer"]+=1
                    continue
                used=used_by_role[part]
                if any(math.dist(pt,old)<step for pt,bins in zip((p,q),used)
                       for i in range(int(pt[0]//step)-1,int(pt[0]//step)+2)
                       for j in range(int(pt[1]//step)-1,int(pt[1]//step)+2)
                       for old in bins.get((i,j),[])):
                    rejected["cluster"]+=1
                    continue
                for pt,bins in zip((p,q),used):
                    bins[int(pt[0]//step),int(pt[1]//step)].append(pt)
                accepted.append(dict(g,a=p,b=q,method=label,purpose=part,
                                     spatial_cells=[cell(*pt,opts) for pt in (p,q)] if opts["stride"] else None,
                                     window=f"{x//CORE}-{y//CORE}"))
            # Keep a spatial cross-section of each purpose independently.
            for purpose in ("fit","tune","check"):
                for i,r in enumerate(uniform([v for v in accepted if v["purpose"]==purpose])):
                    if i<128:
                        yield r
                    else:
                        rejected["tile_limit"]+=1


def projected(gt,point):
    """OpenCV zero-based centres to map coordinates, including a rotated affine."""
    x,y=point[0]+.5,point[1]+.5
    return gt[0]+gt[1]*x+gt[2]*y,gt[3]+gt[4]*x+gt[5]*y


def cubic(t):
    return np.array([-.5*t*(1-t)**2,1.-2.5*t**2+1.5*t**3,.5*t+2.*t*t-1.5*t**3,-.5*t*t*(1.-t)])


class Height:
    def __init__(self,dem,projection):
        self.dem=dem
        self.inverse=gdal.InvGeoTransform(dem.GetGeoTransform())
        s=dem.GetSpatialRef()
        if not projection.IsSame(s):
            raise ValueError("正射与参考地形必须使用同一投影")
        geo=s.CloneGeogCS()
        for obj in (s,geo):
            obj.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        self.convert=osr.CoordinateTransformation(s,geo)

    def at(self,location):
        x,y=gdal.ApplyGeoTransform(self.inverse,*location)
        x,y=x-.5,y-.5
        i,j=math.floor(x),math.floor(y)
        if min(i,j)<1 or i+2>=self.dem.RasterXSize or j+2>=self.dem.RasterYSize:
            return None
        block,keep=valid(self.dem,i-1,j-1,4,4)
        if not keep.all():
            return None
        h=float(cubic(y-j)@block@cubic(x-i))
        if not abs(h)<25000:
            return None
        lon,lat=map(math.radians,self.convert.TransformPoint(*location)[:2])
        r=RADIUS+h
        return [r*math.cos(lat)*math.cos(lon),r*math.cos(lat)*math.sin(lon),r*math.sin(lat)]


def measure(req):
    left,right=[raster(r,req["run"],"ortho") for r in req["views"]]
    dem=raster(req["terrain"],req["run"],"reference")
    gt=left.GetGeoTransform()
    if (gt!=right.GetGeoTransform() or left.RasterXSize!=right.RasterXSize
            or left.RasterYSize!=right.RasterYSize or not left.GetSpatialRef().IsSame(right.GetSpatialRef())):
        raise ValueError("两景未使用同一正射网格")
    surface=Height(dem,left.GetSpatialRef())
    rejected=Counter()
    proposed=Counter()
    opts=req["options"]
    hints,evidence=crater_hints(req["craters"],opts) if "craters" in req else ([],None)
    rows=list(candidates(left,right,opts,req["hints"],rejected,proposed,hints))
    qualified=screen(rows,opts,rejected)
    points=[]
    maximum=opts["maximum"]
    held=maximum//2
    tune=(held+1)//2 if opts.get("holdout")=="both" else held if opts.get("holdout")=="tune" else 0
    for purpose,limit in (("fit",maximum),("tune",tune),("check",held-tune)):
        used=[set(),set()]
        count=0
        for r in uniform([r for r in qualified if r["purpose"]==purpose]):
            if count>=limit:
                rejected["pair_limit"]+=1
                continue
            key=[(round(r[k][0]/opts["spacing"]),round(r[k][1]/opts["spacing"])) for k in ("a","b")]
            if any(k in bag for k,bag in zip(key,used)):
                rejected["cluster"]+=1
                continue
            xy=[projected(gt,r["a"]),projected(right.GetGeoTransform(),r["b"])]
            xyz=list(map(surface.at,xy))
            if None in xyz:
                rejected["terrain"]+=1
                continue
            for k,bag in zip(key,used):
                bag.add(k)
            points.append(dict(r,xy=xy,xyz=xyz))
            count+=1
    return dict(proposed=dict(proposed),rejected=dict(rejected),points=points,craters=evidence)


def main():
    gdal.UseExceptions()
    osr.UseExceptions()
    gdal.SetCacheMax(128*1024**2)
    cv.setNumThreads(1)
    cv.setRNGSeed(189)
    req=json.loads(Path("measure.json").read_text())
    data=coverage(req) if "ortho" in req else measure(req)
    Path("optical.json").write_text(json.dumps(data,allow_nan=False))


if __name__=="__main__":
    try:
        main()
    except Exception as exc:
        print(str(exc),file=sys.stderr)
        raise
