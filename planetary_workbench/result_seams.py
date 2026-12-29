"""Compare visual jumps at identical grid edges in two rendered products.

Labels are local to each version. A change is measured *within* each label
raster. We never subtract normalised sensor products from one another.
"""
import math

import numpy as np


NAMES=("interior","removed","added","retained")
GROUPS={**{key:(i,) for i,key in enumerate(NAMES)},
        "initial":(1,3),"final":(2,3),"union":(1,2,3)}
# Codes in result_raster.PALETTE. Max pooling favours added, then retained.
STYLE=np.asarray([0,1,4,3],dtype="u1")


SOURCE_NAMES=("same","within","unknown","to_shadowcam","to_nac")


def _codes(req):
    # "Same" concerns only the primary instrument and product. It makes no
    # claim that the exposure was projected through the same camera solution.
    grid=np.full((65,65),2,dtype="u1")
    a,b=(s.get("identities",{}) for s in req["seams"])
    for i,left in a.items():
        for j,right in b.items():
            if left==right:
                code=0
            elif left[0]==right[0]:
                code=1
            else:
                code=3 if right[0]=="shadowcam" else 4
            grid[int(i),int(j)]=code
    return grid


def _labels(first,second,common):
    a,b=first[common],second[common]
    for values in (a,b):
        if not np.all((values>=1)&(values<=64)&(values==np.floor(values))):
            raise ValueError("主来源编号不在工作台记录范围内")
    return a.astype("i4"),b.astype("i4")


def switch_overlay(req,win,read,area_for):
    (a,m),(b,n)=[read(src,win) for src in req["seams"]]
    common=m&n&area_for(req["entry"]["grid"],win)
    result=np.zeros(common.shape,"u1")
    result[common]=_codes(req)[_labels(a,b,common)]
    return result,result>0


class Switches:
    """Histograms and one deterministic map link per pair of actual sources."""
    def __init__(self,req):
        self.grid=_codes(req)
        self.ids=[s.get("identities",{}) for s in req["seams"]]
        self.hist=np.zeros(self.grid.size,"i8")
        self.loc={}

    def add(self,window,a,b,area):
        i,j=_labels(a,b,area)
        labels=i*65+j
        self.hist+=np.bincount(labels,minlength=self.grid.size)
        if not len(labels):
            return
        rows,cols=np.nonzero(area)
        for label,idx in zip(*np.unique(labels,return_index=True),strict=True):
            pos=(window[1]+int(rows[idx]),window[0]+int(cols[idx]))
            self.loc[int(label)]=min(self.loc.get(label,pos),pos)

    def report(self):
        records=[]
        counts=dict.fromkeys(SOURCE_NAMES,0)
        for key,(r,c) in self.loc.items():
            i,j=divmod(key,65)
            kind=SOURCE_NAMES[self.grid[i,j]]
            count=int(self.hist[key])
            counts[kind]+=count
            if kind=="same":
                continue
            a,b=[table.get(str(k)) for table,k in zip(self.ids,(i,j),strict=True)]
            records.append(dict(a=a,b=b,id_a=i,id_b=j,kind=kind,count=count,row=r,col=c))
        records.sort(key=lambda s:(-s["count"],s["row"],s["col"]))
        return dict(counts=counts,pairs=records)


def edges(req,window,read,area_for,switches=None):
    """Count each edge once, at its right or lower endpoint.

    One preceding row and column are read even at tile boundaries. A missing
    neighbour or an AOI hole excludes the edge for both versions.
    """
    x,y,w,h=window
    l,t=int(x>0),int(y>0)
    win=(x-l,y-t,w+l,h+t)
    core=np.s_[t:,l:]
    ok=area_for(req["entry"]["grid"],win)
    products=[]
    sources=[]
    for ref,src in zip(("entry","peer"),req["seams"],strict=True):
        image,visible=read(req[ref],win)
        source,present=read(src,win)
        if not np.array_equal(visible&ok,present&ok):
            raise ValueError("显示图和主来源的有效范围不一致，请重新核对该版本")
        if np.any(visible&((image<0)|(image>255)|(source<1))):
            raise ValueError("显示灰度值或主来源编号超出范围")
        products.append((image,visible))
        sources.append(source)
    (a,m),(b,n)=products
    common=ok&m&n
    if switches is not None:
        switches.add(window,sources[0][core],sources[1][core],common[core])
    state=m.astype("u1")+2*n
    for axis,offset in ((0,t),(1,l)):
        def previous(v):
            return np.roll(v,1,axis=axis)
        use=(common&previous(common))[core]
        if not offset:
            (use[:,0] if axis else use[0,:]).fill(False)
        first,second=((src!=previous(src))[core] for src in sources)
        kind=first.astype("u1")+2*second
        jump_a,jump_b=(np.abs(z-previous(z))[core] for z in (a,b))
        yield axis,use,kind,jump_a,jump_b,state[core],ok[core]


def overlay(req,window,read,area_for):
    result=np.zeros((window[3],window[2]),"u1")
    for _,valid,kind,*_ in edges(req,window,read,area_for):
        np.maximum(result,STYLE[kind],where=valid,out=result)
    return result,result>0


def compare(req,read,area_for,edge):
    grid=req["entry"]["grid"]
    counts=np.zeros(4,"i8")
    histogram=np.zeros((4,2,256),"i8")
    sums=np.zeros((4,2),"f8")
    peaks={}
    switches=Switches(req)
    for y in range(0,grid["height"],edge):
        for x in range(0,grid["width"],edge):
            win=(x,y,min(edge,grid["width"]-x),min(edge,grid["height"]-y))
            for axis,use,kind,a,b,state,area in edges(req,win,read,area_for,switches):
                if axis==0:
                    counts+=np.bincount(state[area],minlength=4)
                for i in range(4):
                    rows,cols=np.nonzero(use&(kind==i))
                    if not len(rows):
                        continue
                    for j,delta in enumerate((a,b)):
                        sample=delta[rows,cols]
                        sums[i,j]+=sample.sum(dtype="f8")
                        histogram[i,j]+=np.bincount(np.rint(sample).astype("i4"),minlength=256)
                        best=sample.argmax()
                        candidate=(float(sample[best]),-int(y+rows[best]),-int(x+cols[best]),-axis)
                        peaks[i,j]=max(peaks.get((i,j),candidate),candidate)
    summary={}
    for name,indices in GROUPS.items():
        group=list(indices)
        n=int(histogram[group,0].sum())
        d=summary[name]=dict(n=n)
        if not n:
            continue
        for j,stage in enumerate(("a","b")):
            arr=histogram[group,j].sum(axis=0)
            maximum,r,c,axis=max(peaks[i,j] for i in group if (i,j) in peaks)
            d[stage]=dict(mean=float(sums[group,j].sum()/n),
                          p90=int(np.searchsorted(np.cumsum(arr),math.ceil(n*.9))),
                          peak=maximum,row=-r,col=-c,neighbor="above" if axis==0 else "left")
    empty,lost,gained,common=map(int,counts)
    return dict(neither=empty,lost=lost,gained=gained,common=common,area=int(counts.sum()),
                numeric=False,seams=summary,switches=switches.report())



def preview(req):
    """Inspect pixel centres with the production polygon rasterizer, without touching any sources."""
    if __package__:
        from . import production_raster as geo,terrain_raster as tr,result_raster as rr,dom_model
    else:
        import production_raster as geo,terrain_raster as tr,result_raster as rr,dom_model
    grid,rule=req["grid"],req["rule"]
    x,y,w,h=req["window"]
    ortho=tr.aligned(req["ortho"],grid)
    files={k:tr.aligned(v,grid) for k,v in req["layers"].items()}
    lock=rule["action"]=="lock"
    known={"source","count"}<=files.keys()
    values=dict(area=0,displayed=0,available=0,primary=0,loss=0)
    compare=req.get("action")=="source_window"
    if compare:
        values["lock_loss"]=0
    bands={}
    if req.get("weights"):
        if __package__:
            from . import rework_raster as patch
        else:
            import rework_raster as patch
        weights=patch.registered(req["weights"],"weights",grid)
        scene=req["scene"]
        if weights.RasterCount!=req["sources"]*3 or not 1<=scene<=req["sources"]:
            raise ValueError("频带记录与原始正射数量不符，请检查父版")
        for i,key in enumerate(("base","mid","detail")):
            band=weights.GetRasterBand((scene-1)*3+i+1)
            if band.GetDescription()!=rule["step"]+"_"+key:
                raise ValueError("频带来源与所选影像不符，请重新打开原融合版")
            bands[key]=band
        values["weights"]=dict(contributing=0,secondary=0,base=0,mid=0,detail=0,unknown=0)
    for j in range(y,y+h,512):
        for i in range(x,x+w,512):
            win=i,j,min(x+w-i,512),min(y+h-j,512)
            area=dom_model.polygon_mask(rule["vertices"],grid,win)&rr.area_for(grid,win)
            if not area.any():
                continue
            _,valid=geo.pixels(ortho,win)
            _,visible=geo.pixels(files["product"],win)
            loss=visible&~valid if lock else np.zeros_like(area)
            if compare:
                values["lock_loss"]+=int((area&visible&~valid).sum())
            main=np.zeros_like(area)
            if "source" in files:
                labels,ok=geo.pixels(files["source"],win)
                main=visible&ok&(labels==req["scene"])
            if bands:
                totals=values["weights"]
                masks={}
                good=area&visible
                for key,band in bands.items():
                    weight=band.ReadAsArray(*win)
                    good&=np.isfinite(weight)&(weight>=0)&(weight<=1.00001)&(band.GetMaskBand().ReadAsArray(*win)!=0)
                    masks[key]=weight>0
                active=good&np.logical_or.reduce(list(masks.values()))
                totals["contributing"]+=int(active.sum())
                totals["secondary"]+=int((active&~main).sum())
                totals["unknown"]+=int((area&visible&~good).sum())
                for key,mask in masks.items():
                    totals[key]+=int((good&mask).sum())
            if not lock and known:
                count,ok=geo.pixels(files["count"],win)
                loss=main&ok&(count==1)
            for key,row in (("area",area),("available",valid),("displayed",visible),("primary",main),("loss",loss)):
                values[key]+=int((area&row).sum())
    if "source" not in files:
        values["primary"]=None
    if not known and not lock:
        values["loss"]=None
    return values


def compare_inputs(req):
    """Use the same cell mask and weight checks as the lock/exclude preflight."""
    layers=dict(req["layers"])
    weights=layers.pop("weights",None) if "source" in layers else None
    items=[]
    for index,scene in enumerate(req["inputs"],1):
        rule=dict(step=scene["step"],action="exclude",vertices=req["vertices"])
        info=preview(dict(req,layers=layers,ortho=scene["ortho"],rule=rule,scene=index,
                          sources=len(req["inputs"]),weights=weights))
        if not info["area"]:
            raise ValueError("绘制区域内没有落在出图范围内的像元中心，请扩大范围或避开内环")
        info["exclude_loss"]=info.pop("loss")
        items.append(dict(step=scene["step"],**info))
    return dict(items=items)
