"""Temporary spatial diagnosis of a frozen result. No production files are written."""
from collections import Counter
import json
import math
from pathlib import Path
import shutil
import sys

import numpy as np
from scipy import ndimage as ndi
from osgeo import gdal

if __package__:
    from . import result_raster as rr, production_raster as geo, ortho_support as support
else:
    sys.path.insert(0,str(Path(__file__).resolve().parent))
    import result_raster as rr
    import production_raster as geo
    import ortho_support as support


CROSS=ndi.generate_binary_structure(2,1)
PAGE=50
TABLE=np.dtype([("n","i8"),("left","i4"),("top","i4"),("right","i4"),("bottom","i4"),
                ("first","i8"),("edge","?"),("bits","u4"),("surface_m2","f8")])


def windows(win,edge=512):
    l,t,width,height=win
    for y in range(0,height,edge):
        for x in range(0,width,edge):
            w=min(edge,width-x)
            h=min(edge,height-y)
            yield (l+x,t+y,w,h),np.s_[y:y+h,x:x+w]


def area_weight(grid,win):
    """Spherical area estimate from the local inverse projection Jacobian."""
    x,y,w,h=win
    r=grid["resolution_m"]
    xg,yg=rr.coordinates(grid,np.arange(x,x+w)[None,:],np.arange(y,y+h)[:,None])
    if "Polar" in grid["name"]:
        return r*r/(1+(xg*xg+yg*yg)/(4*rr.R**2))**2
    lat0=math.radians(grid["center_lonlat"][1])
    return np.broadcast_to(r*r*np.cos(yg/rr.R)/math.cos(lat0),(h,w))


def raw_support(desc,grid,scope):
    """Reconstruct direct support from an older registered four-band ASP cloud."""
    rr._check(desc)
    ds=gdal.OpenEx(desc["path"],gdal.OF_RASTER|gdal.OF_READONLY,allowed_drivers=["GTiff"])
    if ds.RasterCount!=4 or ds.RasterXSize*ds.RasterYSize>720_000_000:
        return None
    offset=np.fromstring(ds.GetMetadataItem("POINT_OFFSET") or "0 0 0",sep=" ")
    if offset.shape!=(3,) or not np.isfinite(offset).all():
        return None
    l,t,w,h=scope
    hit=np.zeros((h,w),dtype="u4")
    for win in geo.windows(ds):
        data=ds.ReadAsArray(*win).astype("f8")
        valid=np.isfinite(data).all(axis=0)&np.any(data[:3]!=0,axis=0)&(data[3]>=0)
        xyz=data[:3,valid]+offset[:,None]
        radii=np.linalg.norm(xyz,axis=0)
        moon=np.abs(radii-rr.R)<=25000
        r,c=geo.point_cells(xyz[:,moon],radii[moon],grid)
        m=(r>=t)&(r<t+h)&(c>=l)&(c<l+w)
        np.add.at(hit,(r[m]-t,c[m]-l),1)
    rr._check(desc)
    return hit


def old_kernel(entry,terrain,scope):
    """Infer only when the original padded DEM explains the mask exactly.

    Testing on cropped DEMs would discard legitimate edge neighbourhoods.
    Ambiguous and partial fits remain unverified.
    """
    grid=entry["grid"]
    dem=terrain["grid"]
    errors=dict.fromkeys(support.KERNELS,0)
    measured=0
    step=max(1,min(512,int(dem["resolution_m"]*1024/grid["resolution_m"])))
    if scope[2]*scope[3]>20_000_000 or step<8:
        return None,{}
    surface=rr.dataset(terrain)
    for win,_ in windows(scope,step):
        _,ok=rr.read(entry,win)
        inside=rr.area_for(grid,win)
        measured+=int((inside&~ok).sum())
        for k in errors:
            tag,_=support.evidence(grid,dem,win,k,surface)
            errors[k]+=int((((tag&131==0)!=ok)&inside).sum())
    choices=[k for k in errors if not errors[k]]
    return (choices[0] if len(choices)==1 and measured else None),errors


def inner_holes(terrain):
    """IDs of holes strictly surrounded by real high ground support, no AOI edges."""
    g=terrain["grid"]
    if g["width"]*g["height"]>12_000_000:
        return None
    win=0,0,g["width"],g["height"]
    inside=rr.area_for(g,win)
    _,valid=rr.read(terrain,win)
    labels,n=ndi.label(inside&~valid,structure=CROSS)
    if n>500000:
        return None
    exterior=~ndi.binary_erosion(inside,structure=CROSS)
    outer=np.unique(labels[exterior])
    lookup=np.arange(n+1,dtype="i4")
    lookup[outer]=0
    sizes=np.bincount(labels.ravel())
    ids=lookup[labels]
    ids[~valid&(ids==0)]=-1  # required but ineligible for interior repair
    return dict(ids=ids,sizes=sizes,inside=int(np.count_nonzero(lookup)),
                independent=Counter(),combined=0,involved=Counter())


def benefit(grid,dem,win,holes,kernel,blocked):
    """Count each blocked destination once, requiring all missing support cells."""
    if not blocked.any():
        return
    cols,rows=support.offsets(grid,dem,win)
    def start(z):
        return np.floor(z if kernel==1 else z-.5).astype(int)+(0 if kernel==1 else 1-kernel//2)
    v,u=start(rows),start(cols)
    yy,xx=np.nonzero(blocked)
    base_x,base_y=u[xx],v[yy]
    ids=holes["ids"]
    h,w=ids.shape
    possible=(base_x>=0)&(base_x+kernel<=w)&(base_y>=0)&(base_y+kernel<=h)
    low=np.full(len(xx),np.iinfo("i4").max,"i4")
    high=np.zeros_like(low)
    for dr in range(kernel):
        for dc in range(kernel):
            labels=ids[np.clip(base_y+dr,0,h-1),np.clip(base_x+dc,0,w-1)]
            possible&=labels>=0
            np.maximum(high,labels,out=high)
            np.minimum(low,labels,out=low,where=labels>0)
    possible&=high>0
    alone=possible&(low==high)
    holes["combined"]+=int(possible.sum())
    names,n=np.unique(low[alone],return_counts=True)
    holes["independent"].update(dict(zip(map(int,names),map(int,n))))


def gradients(entry,win,valid):
    """Risk screen only. Use four-direction differences on a one-cell halo."""
    g=entry["grid"]
    x,y,w,h=win
    l,t=max(0,x-1),max(0,y-1)
    right,bottom=min(g["width"],x+w+1),min(g["height"],y+h+1)
    z,ok=rr.read(entry,(l,t,right-l,bottom-t))
    padded=np.full((h+2,w+2),np.nan)
    padded[t-y+1:bottom-y+1,l-x+1:right-x+1]=np.where(ok,z,np.nan)
    centre=padded[1:-1,1:-1]
    peak=np.zeros((h,w))
    for step in (padded[2:,1:-1],padded[:-2,1:-1],padded[1:-1,2:],padded[1:-1,:-2]):
        np.fmax(peak,np.abs(centre-step),out=peak)
    return peak*valid


# Spatial review is separate from connected NoData components. A retained
# DEM height or a visually valid DOM pixel can still need a local repair.
# The upper three tile-selector bits refine the public conflict flag in
# scratch memory only. Do not leak these into the issue/CSV bit schema.
CONFLICT_OVERLAY = {"cross": 1 << 21, "nac": 1 << 22, "shadowcam": 1 << 23}
PUBLIC_BITS = (1 << 21) - 1
REVIEW_EDGE = 64
REVIEW_PAGE = 12
REVIEW_TYPES = {
    "cross": ("conflict", "跨传感器高差冲突", "m"),
    "nac": ("conflict", "NAC 内部冲突", ""),
    "shadowcam": ("conflict", "ShadowCam 内部冲突", ""),
    "seam": ("seam", "接缝亮度突变", "级"),
    "registration": ("registration", "配准或换源风险", "px"),
    "weak": ("weak", "立体支撑薄弱", ""),
}
SITES = np.dtype([("row","i4"),("col","i4"),("n","i4"),("metric","f8"),("code","i4")])


class ReviewIndex:
    """At most one peak per cause and 64x64 region. Never assume a missing metric is zero."""

    def __init__(self):
        self.cells = {}

    def collect(self, kind, win, affected, metric=None, code=None):
        if not affected.any():
            return
        x, y, width, height = win
        by_cell = self.cells.setdefault(kind, {})
        # Anchor buckets to the full raster even when the user selected a box.
        for j in range(-(y % REVIEW_EDGE), height, REVIEW_EDGE):
            for i in range(-(x % REVIEW_EDGE), width, REVIEW_EDGE):
                top, left = max(0,j), max(0,i)
                window = np.s_[top:j+REVIEW_EDGE, left:i+REVIEW_EDGE]
                block = affected[window]
                n = int(block.sum())
                if not n:
                    continue
                r = c = 0
                value = None
                if metric is not None:
                    values = metric[window]
                    usable = block & np.isfinite(values)
                    if usable.any():
                        r, c = np.unravel_index(np.where(usable, np.abs(values), -1.).argmax(), block.shape)
                        value = float(values[r, c])
                if value is None:
                    r, c = np.unravel_index(block.argmax(), block.shape)
                row, col = int(top+r), int(left+c)
                rank = (abs(value) if value is not None else -1., -y-row, -x-col)
                key = y+j, x+i
                previous = by_cell.get(key)
                cell = (rank, y+row, x+col, value, int(code[row,col]) if code is not None else -1)
                if previous and previous[1][0] > rank:
                    cell = previous[1]
                by_cell[key] = (n + (previous[0] if previous else 0), cell)

    def save(self, path):
        out = {}
        for kind, group in self.cells.items():
            reason, title, unit = REVIEW_TYPES[kind]
            entries = sorted(group.values(), key=lambda item:(item[1][0][0], item[0], *item[1][0][1:]), reverse=True)
            table = np.empty(len(entries), SITES)
            for i, (n, (_, row, col, metric, code)) in enumerate(entries):
                table[i] = row, col, n, metric if metric is not None else np.nan, code
            np.save(path/("review-"+kind+".npy"),table,allow_pickle=False)
            out[kind] = dict(title=title,reason=reason,unit=unit,windows=len(entries),
                             pixels=sum(n for n,_ in entries),edge=REVIEW_EDGE,page_size=REVIEW_PAGE)
            if kind in CONFLICT_OVERLAY:
                out[kind]["overlay_bit"] = CONFLICT_OVERLAY[kind]
        return out


def review_table(path,kind):
    if kind not in REVIEW_TYPES:
        raise ValueError("请选择已有的风险类别")
    return np.load(Path(path)/("review-"+kind+".npy"),mmap_mode="r",allow_pickle=False)


def review_items(table,win,start=0,limit=None):
    """Use identical, one-based risk IDs and projected grid windows on screen and in exports."""
    l,t,w,h=win
    for i, rec in enumerate(table[start:None if limit is None else start+limit], start+1):
        r,c = int(rec["row"]),int(rec["col"])
        x,y = c//REVIEW_EDGE*REVIEW_EDGE, r//REVIEW_EDGE*REVIEW_EDGE
        x0,y0 = max(x,l),max(y,t)
        metric = float(rec["metric"])
        yield dict(number=i,row=r,col=c,pixels=int(rec["n"]),code=int(rec["code"]),
                   metric=metric if math.isfinite(metric) else None,
                   bounds=[x0,y0,min(l+w,x+REVIEW_EDGE)-x0,min(t+h,y+REVIEW_EDGE)-y0])


def review_page(req):
    kind=req["review"]
    table=review_table(req["work"]["path"],kind)
    start=min(req["page"],max(0,len(table)-1)//REVIEW_PAGE)*REVIEW_PAGE
    items=list(review_items(table,req["work"]["win"],start,REVIEW_PAGE))
    return dict(review=kind,page=start//REVIEW_PAGE,total=len(table),page_size=REVIEW_PAGE,items=items)


def seam_jump(entry,source,win):
    """Flag a change of source with a large same-location tone jump.

    The threshold is tied to the documented 0–255 display, never radiance.
    It signals visual review, not incorrect geometry or an automatic edit.
    """
    x,y,w,h=win
    g=entry["grid"]
    left,top=max(0,x-1),max(0,y-1)
    right=min(x+w+1,g["width"])
    bottom=min(y+h+1,g["height"])
    window=left,top,right-left,bottom-top
    z,m=rr.read(entry,window)
    z=z.astype("f8",copy=False)
    label,has=rr.read(source,window)
    peak=np.zeros(m.shape,"f8")
    usable=m&has&(label>0)&rr.area_for(g,window)
    for axis in (0,1):
        other=np.roll(label,1,axis=axis)
        change=(label!=other)&usable&np.roll(usable,1,axis=axis)
        (change[:,0] if axis else change[0]).fill(False)
        jump=np.where(change,np.abs(z-np.roll(z,1,axis=axis)),0)
        peak=np.maximum(peak,np.maximum(jump,np.roll(jump,-1,axis=axis)))
    return peak[y-top:y-top+h,x-left:x-left+w]


def label_stats(grid,scope,inside,missing,bits,path):
    l,t,w,h=scope
    labels=np.memmap(path/"labels",mode="w+",dtype="i4",shape=(h,w))
    # scipy carries equivalences across scanlines including input block seams.
    count=ndi.label(missing,structure=CROSS,output=labels)
    if count>3_000_000:
        raise ValueError("缺口过于零碎，请在地图上选定局部区域后再分析")
    table=np.lib.format.open_memmap(path/"components.npy",mode="w+",dtype=TABLE,shape=(count+1,))
    table["left"]=w
    table["top"]=h
    table["first"]=h*w
    # Retain a pixel belonging to each component rather than its centroid,
    # which may lie outside a concavity or on a valid interior island.
    for window,sl in windows(scope):
        x,y,width,height=window
        a,b=x-l,y-t
        patch=labels[sl]
        rr0,cc0=np.nonzero(patch)
        if not len(rr0):
            continue
        key=patch[rr0,cc0]
        area=inside[max(0,b-1):b+height+1,max(0,a-1):a+width+1]
        edge=~ndi.binary_erosion(area,structure=CROSS)
        border=edge[rr0+(b>0),cc0+(a>0)]
        r,c=rr0+b,cc0+a
        for method,field,value in ((np.add,"n",1),(np.minimum,"left",c),(np.maximum,"right",c),
                      (np.minimum,"top",r),(np.maximum,"bottom",r),(np.minimum,"first",r*w+c),
                      (np.logical_or,"edge",border),(np.bitwise_or,"bits",bits[sl][rr0,cc0]&PUBLIC_BITS),
                      (np.add,"surface_m2",area_weight(grid,window)[rr0,cc0])):
            method.at(table[field],key,value)
    order=np.argsort(-table["n"][1:],kind="stable")+1
    np.save(path/"order.npy",order)
    rank=np.zeros(len(order)+1,"i4")
    rank[order]=np.arange(len(order),dtype="i4")
    np.save(path/"rank.npy",rank)
    labels.flush()
    table.flush()
    inner=table["n"][1:][~table["edge"][1:]]
    return dict(count=int(count),interior=int(len(inner)),interior_cells=int(inner.sum()),
                largest=int(table["n"].max()),surface_m2=float(table["surface_m2"].sum()))


def diagnose(req):
    entry,ctx,work=req["entry"],req["context"],req["work"]
    l,t,w,h=scope=work["win"]
    path=Path(work["path"])
    if w*h>400_000_000 or shutil.disk_usage(path).free<256*1024**2+18*w*h:
        raise ValueError("临时诊断空间不足，请框选较小范围，原成果保持不变")
    grid=entry["grid"]
    reasons=req["bits"]
    if any(v & ~PUBLIC_BITS for v in reasons.values()):
        raise ValueError("诊断标记和分源图层的编码重叠，请升级诊断版本")
    kind=entry["layer"]["kind"]
    elevation=entry["layer"]["type"]=="elevation"
    terrain=req.get("terrain")
    verified=bool(req.get("kernel"))
    kernel=req["kernel"]
    errors={}
    edge=512
    if terrain:
        dem=terrain["grid"]
        if dem["proj"]!=grid["proj"]:
            raise ValueError("地形与正射不在相同投影上，无法追溯插值邻域")
        edge=max(1,min(edge,int(dem["resolution_m"]*1024/grid["resolution_m"])))
        if not kernel and kind in ("ortho","mosaic"):
            # Only infer using the complete valid-area pattern, even for a
            # smaller diagnosis. A small empty patch may fit several kernels.
            kernel,errors=old_kernel(entry,terrain,[0,0,grid["width"],grid["height"]])
    holes=inner_holes(terrain) if kernel and terrain else None
    if req.get("cloud") and w*h<=24_000_000:
        points=raw_support(req["cloud"],grid,scope)
        if points is not None:
            np.save(path/"points.npy",points,allow_pickle=False)
    else:
        points=None
    inside=np.memmap(path/"inside",mode="w+",dtype="?",shape=(h,w))
    missing=np.memmap(path/"missing",mode="w+",dtype="?",shape=(h,w))
    bits=np.memmap(path/"bits",mode="w+",dtype="u4",shape=(h,w))
    totals=dict.fromkeys(reasons,0)
    flagged=area_total=missing_conflicts=0
    risks=[]
    sites=ReviewIndex()
    source_risks=req["flags"]
    for win,sl in windows(scope,edge):
        x,y,_,_=win
        area=rr.area_for(grid,win)
        inside[sl]=area
        area_total+=int(area.sum())
        if not area.any():
            continue
        z,ok=rr.read(entry,win)
        void=~ok&area
        missing[sl]=void
        valid=ok&area
        flags=np.zeros(z.shape,"u4")
        def mark(k,test):
            flags[test&area]|=reasons[k]
        def values(k):
            a,m=rr.read(ctx[k],win)
            return np.where(m,a,0)
        def metric(k):
            if k not in ctx:
                return None
            a,m=rr.read(ctx[k],win)
            return np.where(m,a,np.nan)
        if elevation:
            jump=gradients(entry,win,valid)
            high=jump>3*grid["resolution_m"]
            mark("spike",high)
            if high.any():
                # A sample for quick location, not the total count.
                n=min(8,jump.size)
                candidates=np.argpartition(-jump.ravel(),n-1)[:n]
                for index in candidates:
                    row,col=map(int,np.unravel_index(index,jump.shape))
                    if not high[row,col]:
                        continue
                    risks.append((float(jump[row,col]),y+row,x+col))
                risks=sorted(risks,reverse=True)[:16]
            direct=points[sl] if points is not None else values("direct_count") if "direct_count" in ctx else None
            if direct is not None:
                mark("indirect",valid&(direct==0))
                mark("rejected",void&(direct>0))
                mark("no_points",void&(direct==0))
            if "risks" in ctx:
                risk=values("risks").astype("u4")
                def has(*names):
                    return (risk&sum(source_risks.get(k,0) for k in names))>0
                if kind=="terrain_pair":
                    mark("screened",void&~has("no_raster"))
                    mark("weak",has("angle","sigma")&~has("no_raster"))
                    mark("unverified",valid&has("unknown_geometry","lr_unknown"))
                    mark("spike",valid&has("isolated_spike"))
                    mark("indirect",valid&has("no_direct"))
                else:
                    mark("conflict",has("nac_conflict","shadowcam_conflict","cross_conflict"))
                    if (flags&reasons["conflict"]).any():
                        for sensor,selector in CONFLICT_OVERLAY.items():
                            affected=area&has(sensor+"_conflict")
                            if not affected.any():
                                continue
                            flags[affected]|=selector
                            if sensor=="cross":
                                sites.collect(sensor,win,affected,metric("difference"),
                                              values("decision") if "decision" in ctx else None)
                            else:
                                sites.collect(sensor,win,affected)
                    mark("unverified",valid&has("unknown_model"))
                    mark("support",valid&has("review","outlier"))
                    mark("indirect",valid&has("no_direct"))
            if "fill" in ctx:
                mark("fill",valid&(values("fill")>0))
            if "valid_pairs" in ctx:
                minimum=req["targets"].get("repeat",1)
                mark("weak",valid&(values("valid_pairs")<minimum))
                mark("screened",void&(values("possible")>0)&((flags&reasons["conflict"])==0))
        if terrain:
            tag,_=support.evidence(grid,dem,win,kernel,rr.dataset(terrain))
            for bit,k in ((1,"centre"),(2,"neighbour"),(128,"outside")):
                mark(k,void&(tag&bit!=0))
            mark("inconsistent",valid&((tag&131)!=0))
            if holes is not None:
                benefit(grid,dem,win,holes,kernel,void&((tag&3)>0))
        if not elevation and "support" in ctx:
            tag=values("support").astype("u4")
            mark("fill",valid&((tag&24)>0))
            mark("support",valid&((tag&(512|32))>0))
            mark("unverified",valid&((tag&(1024|2048|64))>0))
            mark("inconsistent",valid&((tag&256)>0))
        if kind=="dom_fusion":
            if "source" in ctx:
                jump=seam_jump(entry,ctx["source"],win)
                mark("seam",valid&(jump>48))
                sites.collect("seam",win,valid&(jump>48),jump)
            if "count" in ctx:
                mark("display",void&(values("count")>0))
            risk=values("risk").astype("u4") if "risk" in ctx else np.zeros(z.shape,"u4")
            code=values("seam_code") if "seam_code" in ctx else None
            warning=(risk&(source_risks.get("displacement",0)|source_risks.get("disagreement",0)))>0
            if code is not None:
                warning|=np.isin(code,(3,4,8))
            mark("registration",valid&warning)
            if (valid&warning).any():
                sites.collect("registration",win,valid&warning,metric("seam_shift"),code)
            if "risk" not in ctx or "source" not in ctx or not source_risks.get("registration_unknown"):
                mark("unverified",valid)
            else:
                mark("unverified",valid&((risk&source_risks["registration_unknown"])>0))
        if "above" in ctx:
            mark("over",valid&(values("above")>0))
            mark("untested",void&(values("candidates")==0))
            mark("spot_failed",void&(values("candidates")>0))
        if elevation:
            sites.collect("weak",win,(flags&reasons["weak"])!=0)
        mark("unknown",void&(flags==0))
        for k,bit in reasons.items():
            totals[k]+=int(np.count_nonzero(flags&bit))
        flagged+=int(np.count_nonzero(valid&(flags!=0)))
        missing_conflicts+=int(np.count_nonzero(void&((flags&reasons["conflict"])!=0)))
        bits[sl]=flags
    if not area_total:
        raise ValueError("范围内没有研究区像元中心，请重新框选")
    bits.flush()
    pieces=label_stats(grid,scope,inside,missing,bits,path)
    n=int(np.count_nonzero(missing))
    result=dict(pixels=area_total,missing=n,valid=area_total-n,valid_risk=flagged,missing_conflicts=missing_conflicts,review=sites.save(path),
                gap=pieces,totals=totals,kernel=kernel,kernel_verified=verified,legacy_errors=errors,
                direct="cloud" if points is not None else "record" if "direct_count" in ctx else None,
                spike_step_m=3*grid["resolution_m"] if elevation else None,
                peaks=[dict(delta=d,row=r,col=c) for d,r,c in risks],
                clipped=scope!=[0,0,grid["width"],grid["height"]])
    if kind=="dom_fusion":
        if "source" in ctx:
            result["seam_step"]=48
        result["missing_evidence"]=[key for key in ("source","risk","count") if key not in ctx]
    if holes is not None:
        separate=holes["independent"]
        result["support"]=dict(interior=holes["inside"],combined=holes["combined"],separate=sum(separate.values()),
            gains=[dict(hole=k,cells=int(holes["sizes"][k]),restored=v) for k,v in separate.most_common(20)])
    return result



def page(req):
    if req.get("review"):
        return review_page(req)
    l,t,w,h=req["work"]["win"]
    path=Path(req["work"]["path"])
    g=req["entry"]["grid"]
    res=g["resolution_m"]
    table=np.load(path/"components.npy",mmap_mode="r")
    order=np.load(path/"order.npy",mmap_mode="r")
    def item(i):
        v=table[i]
        x,y=l+int(v["left"]),t+int(v["top"])
        width=int(v["right"]-v["left"])+1
        height=int(v["bottom"]-v["top"])+1
        r,c=divmod(int(v["first"]),w)
        return dict(id=int(i),pixels=int(v["n"]),touches=bool(v["edge"]),bits=int(v["bits"]),
                    bounds=[x,y,width,height],surface_m2=float(v["surface_m2"]),
                    area_m2=res*res*int(v["n"]),row=r+t,col=c+l)
    count=len(order)
    start=min(req["page"]*PAGE,max(0,(count-1)//PAGE)*PAGE)
    result=dict(page=start//PAGE,total=count,page_size=PAGE,items=[item(i) for i in order[start:start+PAGE]])
    if req.get("gap_id") is not None:
        i=req["gap_id"]
        if not 1<=i<=count:
            raise ValueError("缺口编号不在本次全区诊断中")
        p=int(np.load(path/"rank.npy",mmap_mode="r")[i])//PAGE
        result.update(hit=item(i),hit_page=p,page=p,items=[item(j) for j in order[p*PAGE:p*PAGE+PAGE]])
    elif req["point"]:
        x,y=map(int,rr.pixels(g,*req["point"]))
        if l<=x<l+w and t<=y<t+h:
            index=y-t,x-l
            def read(key,dtype):
                return int(np.memmap(path/key,mode="r",shape=(h,w),dtype=dtype)[index])
            i=read("labels","i4")
            if (path/"points.npy").exists():
                result["direct_count"]=int(np.load(path/"points.npy",mmap_mode="r")[index])
            if i:
                # Locate the component in area order when the user clicked
                # the raster rather than an item on the current list page.
                rank=int(np.load(path/"rank.npy",mmap_mode="r")[i])
                p=rank//PAGE
                result.update(hit_page=p,page=p,items=[item(j) for j in order[p*PAGE:p*PAGE+PAGE]])
            result.update(hit=item(i) if i else None,hit_bits=read("bits","u4")&PUBLIC_BITS,
                          inside=bool(read("inside","?")))
        else:
            result.update(outside=True)
    return result


def overlay(req):
    l,t,w,h=req["work"]["win"]
    path=Path(req["work"]["path"])
    bits=np.memmap(path/"bits",mode="r",dtype="u4",shape=(h,w))
    miss=np.memmap(path/"missing",mode="r",dtype="?",shape=(h,w))
    scale=req["scale"]
    x,y=[k*rr.TILE*scale for k in req["tile"]]
    result=np.zeros((rr.TILE,rr.TILE,3),"u1")
    visible=np.zeros((rr.TILE,rr.TILE),bool)
    # Align overview bins to the full raster grid even for a partial selection.
    size=max(scale,512)
    for a in range(0,rr.TILE*scale,size):
        for b in range(0,rr.TILE*scale,size):
            x0,y0=x+b,y+a
            left,top=max(l,x0),max(t,y0)
            right,bottom=min(l+w,x0+size,x+rr.TILE*scale),min(t+h,y0+size,y+rr.TILE*scale)
            if left>=right or top>=bottom:
                continue
            choose=np.s_[top-t:bottom-t,left-l:right-l]
            flag=bits[choose]
            if req["issue_bit"]:
                flag=flag&req["issue_bit"]
            cat=np.zeros((size,size),"u1")
            dst=cat[top-y0:bottom-y0,left-x0:right-x0]
            dst[flag>0]=1
            dst[flag&(512|4096|65536|262144)>0]=2
            dst[(flag>0)&miss[choose]]=3
            dst[flag&2>0]=4
            dst[flag&1>0]=5
            dst[flag&(32|32768|sum(CONFLICT_OVERLAY.values()))>0]=6
            block=rr._reduce(cat,scale,np.maximum)
            nr,nc=min(len(block),rr.TILE-a//scale),min(len(block[0]),rr.TILE-b//scale)
            dest=np.s_[a//scale:a//scale+nr,b//scale:b//scale+nc]
            codes=block[:nr,:nc]
            visible[dest]=codes>0
            palette=np.array([[0,0,0],[49,200,202],[249,195,64],[180,123,239],
                              [238,138,55],[238,72,79],[246,87,183]],"u1")
            result[dest]=palette[codes]
    return rr.png(result,visible)


def transfer(req):
    """Transfer the frozen production scope to the existing equal-area lattice.

    A bin is retained when a target centre falls into it or its own centre
    samples a target. This covers both fine and coarse original rasters without
    interpolating across an AOI boundary or manufacturing a new valid pixel.
    """
    import base64
    from pyproj import Transformer
    entry=req["entry"]
    src,dst=entry["grid"],req["destination"]
    fwd=Transformer.from_crs(src["proj"],dst["proj"],always_xy=True)
    inv=Transformer.from_crs(dst["proj"],src["proj"],always_xy=True)
    dw,dh=dst["width"],dst["height"]
    step=dst["spacing"]
    left,_,_,top=dst["extent"]
    out=np.zeros((dh,dw),bool)
    sample=out.copy()
    iy,ix=np.indices(sample.shape)
    c,r=rr.pixels(src,*inv.transform(left+(ix+.5)*step,top-(iy+.5)*step))
    l,t,w,h=req["window"]
    inside=(c>=l)&(c<l+w)&(r>=t)&(r<t+h)
    index=((r-t)//512)*math.ceil(w/512)+(c-l)//512
    bins={}
    for y,x in np.argwhere(inside):
        bins.setdefault(int(index[y,x]),[]).append((y,x))
    total=0
    target=req.get("target")
    if target and "risk" not in target:
        x0,y0,tw,th=target["work"]["win"]
        gap="gap" in target
        path=Path(target["work"]["path"])/("labels" if gap else "bits")
        mask=np.memmap(path,mode="r",dtype="i4" if gap else "u4",shape=(th,tw))
    for i,(win,_) in enumerate(windows(req["window"],512)):
        x,y,n,m=win
        chosen=rr.area_for(src,win)
        if target:
            if "risk" in target:
                flags,known=rr.read(target["risk"],win)
                chosen&=known&((np.where(known,flags,0).astype("u4")&target["bit"])!=0)
            else:
                block=mask[y-y0:y-y0+m,x-x0:x-x0+n]
                chosen&=(block==target["gap"]) if gap else ((block&target["bit"])!=0)
        elif req["voids"]:
            _,ok=rr.read(entry,win)
            chosen&=~ok
        if not chosen.any():
            continue
        total+=int(chosen.sum())
        if i in bins:
            yy,xx=np.asarray(bins[i]).T
            sample[yy,xx]=chosen[r[yy,xx]-y,c[yy,xx]-x]
        row,col=np.nonzero(chosen)
        ex,ey=fwd.transform(*rr.coordinates(src,col+x,row+y))
        u,v=np.floor((ex-left)/step).astype(int),np.floor((top-ey)/step).astype(int)
        hit=(u>=0)&(u<dw)&(v>=0)&(v<dh)
        out[v[hit],u[hit]]=True
    def encoded(mask):
        return base64.b64encode(np.packbits(mask,bitorder="little").tobytes()).decode("ascii")
    return dict(centres=encoded(sample),mapped=encoded(out),pixels=total)

