"""Scene quality, relative registration checks and spatial seam choice for DOM.

Generalises the HNP rad11 selection, mask-normalised detail bands and red/black
label updates. No scene numbers or fixed instrument brightness thresholds.
"""
from collections import defaultdict
import csv
from itertools import combinations
import math
import sys
from pathlib import Path

import numpy as np
from scipy import ndimage as ndi

if __package__:
    from . import terrain_raster as tr, production_raster as geo
else:
    sys.path.insert(0,str(Path(__file__).resolve().parent))
    import terrain_raster as tr
    import production_raster as geo

# One synthetic bit is private to this module, the others are ortho_support.FLAGS.
UNOBSERVED = 2048
BLOCKED = 512
RISK = 32|64|256|1024|UNOBSERVED
SUN_CODES=dict(exposed=1,shadow=2,unknown=3,limb=4)
SUN_BOOST=1.12


def incompatible_sun(a,b):
    """Only compatible local illumination can support a two-source blend."""
    return (a!=b)|((a!=SUN_CODES["exposed"])&(a!=SUN_CODES["shadow"]))


def polygon_mask(vertices, grid, win):
    """Half-open scanlines at pixel centres. Identical across block boundaries."""
    left,top,w,h=win
    xy=np.asarray(vertices)*[grid["width"],grid["height"]]
    events=np.zeros((h,w+1),np.uint8)
    for (x,y),(u,v) in zip(xy,np.roll(xy,-1,axis=0),strict=True):
        lo=max(top,math.ceil(min(y,v)-.5))
        hi=min(top+h,math.ceil(max(y,v)-.5))
        if hi<=lo:
            continue
        lines=np.arange(lo,hi)
        boundary=x+(lines+.5-y)*(u-x)/(v-y)
        cols=np.clip(np.ceil(boundary-.5).astype(int)-left,0,w)
        events[lines-top,cols]^=1
    return np.bitwise_xor.accumulate(events[:,:-1],axis=1)!=0


def average(a,n,legacy=False):
    # Running sums retain rounding history outside their nominal support.
    # Accumulate a fixed stencil in each axis so tile boundaries and edits
    # outside the halo cannot change the least significant output bit.
    if legacy:
        return ndi.uniform_filter(a,n,mode="constant")
    kernel=np.full(n,1./n)
    rows=ndi.correlate1d(a,kernel,0,mode="constant")
    return ndi.correlate1d(rows,kernel,1,mode="constant")


# The local display transform needs at most 24 pixels around the centre.
# A three-pixel quality support is also needed to build its input mask.
TONE_RADIUS=24
TONE_SUPPORT=TONE_RADIUS+3
FINE_STEPS=6


def local_contrast(z,good,stats,tone,offset):
    """Two compact normalised scales, adapted from the HNP rad11 experiment.

    Never use another sensor to set a pixel's tone. Estimate structure by
    comparing energy in neighbouring bands within the same exposure. Keep
    flat or low-signal observations available for display when alone. Penalise
    them continuously for ranking, without a common DN cut.
    """
    mask=good.astype("f4")
    limit=max(stats["noise"],1e-12)
    scale=max(tone["range"],limit)
    value=np.arcsinh((z-tone["zero"])/scale).astype("f4")
    value=np.where(good,value,0.)
    def stats_at(r):
        n=2*r+1
        weight=np.maximum(average(mask,n),1.e-6)
        mu=average(value,n)/weight
        var=average(value*value,n)/weight-mu*mu
        return mu,np.sqrt(np.maximum(0.,var))
    coarse,wide=stats_at(TONE_RADIUS)
    middle,local=stats_at(7)
    # Match only the appearance, keeping broad slopes visible even when the
    # local contrast is high. Floor the gain by propagated noise in asinh units.
    noise=limit/scale/np.cosh(middle)
    q=np.hypot(noise*3,.1)
    high=(value-middle)/np.hypot(local,q)
    low=(value-coarse)/np.hypot(wide,1.6*q)
    shade=np.tanh(.6*coarse+2.5*offset)
    detail=.6*high+.4*low
    # Suppress wide, low-amplitude banding that can have an artificially
    # high structure ratio even when the local signal is at the noise floor.
    # RMS is signed-value agnostic. This is a soft ranking and gain only.
    raw=np.where(good,z,0.).astype("f8")
    rms=np.sqrt(average(raw*raw,15)/np.maximum(average(mask,15),1.e-6))
    evidence=(rms/np.hypot(rms,4*limit)).astype("f4")
    gain=.22+.78*evidence
    display=np.clip(.5+.10*shade+.32*np.tanh(.42*gain*detail),.005,.995).astype("f4")
    def lowpass(n):
        return average(value,n)/np.maximum(average(mask,n),1.e-6)
    narrow=lowpass(3)
    fine=average(mask*np.abs(value-narrow),9)
    relief=average(mask*np.abs(narrow-lowpass(7)),9)
    structure=relief/(relief+fine+.20*noise+1.e-7)
    # An offset around zero has little dynamic range above the noise floor
    # for a calibrated NAC shadow. A high texture ratio can still support it.
    contrast=local/np.hypot(local,2.5*noise)
    strength=np.clip(structure*1.6,0,1)*contrast
    return display,(np.clip(strength,0,1)*evidence**2).astype("f4")


class Image:
    def __init__(self,item,req):
        self.meta=item
        self.grid=req["grid"]
        self.options=req["options"]
        self.ds=tr.aligned(item["files"]["product"],self.grid)
        attrs=self.ds.GetMetadata()
        if (attrs.get("WORKBENCH_PRODUCT")!="ortho" or attrs.get("PIXEL_VALUES")!=item["unit"]
                or attrs.get("SOURCE_PRODUCT_ID")!=item["product"]):
            raise ValueError(item["product"]+" 的定量单位、正射标识或来源产品不一致")
        self.support=tr.aligned(item["files"]["support"],self.grid) if "support" in item["files"] else None
        origin=item.get("source_run")
        if origin and (attrs.get("WORKBENCH_RUN")!=origin or self.support is not None and
                       self.support.GetMetadataItem("WORKBENCH_RUN")!=origin):
            raise ValueError(item["product"]+" 的原正射或地形支撑与所属运行不一致，请核对来源版本")
        self.offset=0.
        self.illumination=None
        if self.options.get("sun_guided"):
            self.illumination=tr.aligned(item["files"]["illumination"],self.grid)
            if (self.illumination.GetMetadataItem("WORKBENCH_PRODUCT")!="illumination" or
                    self.illumination.GetMetadataItem("WORKBENCH_RUN")!=(origin or self.options["parent_id"])):
                raise ValueError("局部光照图与本次使用的正射版本不符")

    def light(self,win):
        a,ok=geo.pixels(self.illumination,win)
        if not np.isin(a[ok],list(SUN_CODES.values())).all():
            raise ValueError("局部光照图包含未识别的分类")
        return np.where(ok,a,SUN_CODES["unknown"]).astype("u1")

    def prefer_light(self,score,good,light):
        # A modest prior is applied only to usable observations. It cannot
        # make a weak signal, a textureless area or an occluded view eligible.
        priority=SUN_CODES["exposed" if self.meta["sensor"]=="nac" else "shadow"]
        score[good&(light==priority)]*=SUN_BOOST

    def read(self,win):
        z,ok=geo.pixels(self.ds,win)
        z=np.where(ok,z,0.).astype("f4")
        flags=(self.support.ReadAsArray(*win) if self.support else np.full(z.shape,UNOBSERVED,np.uint32))
        lock=np.zeros_like(ok)
        allowed=np.ones_like(ok)
        for rule in self.options["rules"]:
            mine=self.meta["step"]==rule["step"]
            if mine or rule["action"]=="lock":
                region=polygon_mask(rule["vertices"],self.grid,win)
                lock[region]=mine and rule["action"]=="lock"
                allowed[region]=mine and rule["action"]=="lock"
        ok &= allowed
        return z,ok,flags,lock

    def stretch(self,z):
        # Signed asinh avoids clipping real negative I/F or radiance to NoData.
        v=np.arcsinh((z-self.tone["zero"])/self.tone["range"])
        return np.clip(.5+.235*v+self.offset,.005,.995).astype("f4")

    def estimate(self):
        values,noise=[],[]
        step=max(1,math.ceil(math.sqrt(self.grid["width"]*self.grid["height"]/200000)))
        fallback=None
        for win,_,_ in tr.tiles(self.grid,edge=512):
            x,y,w,h=win
            z,ok,flags,_=self.read(win)
            valid=ok&((flags&BLOCKED)==0)
            if not ok.any():
                continue
            if fallback is None:
                fallback=z[ok][:4096].copy()
            choose=np.s_[(-y)%step::step,(-x)%step::step]
            values.append(z[choose][valid[choose]])
            # Second differences at two axes reduce response to a linear slope.
            full=ndi.minimum_filter(valid,size=3,mode="constant")
            d=ndi.laplace(z)
            noise.append(np.abs(d[choose][full[choose]]))
        if values and any(len(q) for q in values):
            sample=np.concatenate(values)
        else:
            sample=np.array([0.]) if fallback is None else fallback
        self.sample=sample
        lo,md,hi=np.percentile(sample,[2,50,98])
        numerical=max(abs(md)*1e-7,(hi-lo)*1e-6,1e-12)
        # A noise proxy, not an instrument calibration or a saturation code.
        sd=max(numerical,float(np.median(np.concatenate(noise)))/(.67449*math.sqrt(20))
               if noise and any(len(q) for q in noise) else numerical)
        self.stats=dict(low=float(lo),median=float(md),high=float(hi),noise=float(sd),
                        samples=len(sample),sample_step_px=int(step))
        self.tone=dict(zero=float(md),range=float(max((hi-lo)*.2,numerical)))

    def quality(self,z,valid,flags):
        """Local contrast above the high-pass noise proxy, plus edge/terrain risk.

        Thresholds are dimensionless. Dim or negative centres alone cannot be
        classified as missing. Blocked views and constant patches are retained
        only as candidates for the explicit fallback option.
        """
        m=valid.astype("f4")
        legacy=self.options.get("_legacy_box",False)
        n=average(m,7,legacy)
        norm=np.maximum(n,1e-6)
        z0=np.where(valid,z-self.stats["median"],0).astype("f4")
        mean=average(z0,7,legacy)/norm
        var=average(z0*z0,7,legacy)/norm-mean*mean
        sig=np.sqrt(np.maximum(var,0.))
        # Quantisation and cancellation cannot turn a constant patch reliable.
        hi=ndi.maximum_filter(np.where(valid,z,-np.inf),5,mode="constant",cval=-np.inf)
        lo=ndi.minimum_filter(np.where(valid,z,np.inf),5,mode="constant",cval=np.inf)
        flat=(hi-lo)<=max(1e-12,self.stats["noise"]*.01)
        texture=np.clip(sig/(3*self.stats["noise"]),0,1)
        eligible=valid&(n>=.12)&~flat&((flags&BLOCKED)==0)
        tone=self.stretch(z)
        signal=np.clip(1.1-1.5*np.abs(tone-.5),.05,1)
        quality=(.2+.65*signal+self.options["favour_texture"]*.85*texture)*np.sqrt(np.clip(n,0,1))
        quality*=np.where((flags&RISK)>0,.78,1.)
        quality*=np.where((flags&24)>0,.85,1.)
        quality*=np.where((flags&BLOCKED)>0,.1,1.)
        if self.options.get("blend")=="adaptive":
            adapted,structure=local_contrast(z,eligible,self.stats,self.tone,self.offset)
            # A low-quality fallback has no reliable local neighbourhood.
            # Preserve its signed original stretch if explicitly requested.
            tone=np.where(eligible,adapted,tone)
            # A strong response in the finest band alone can be sensor noise.
            # Suppress flickering from a single DN by ranking a wider area.
            m=eligible.astype("f4")
            broad=average(m*quality,11)/np.maximum(average(m,11),1.e-6)
            quality=(.25*quality+.75*broad)*(.09+.91*structure)
            texture=structure
        return tone,eligible,np.where(valid,quality,0.).astype("f4"),texture


def prepare(inputs):
    series=defaultdict(list)
    for i,image in enumerate(inputs):
        image.estimate()
        series[image.meta["series"]].append(i)
    # Shared display transfer only within the same instrument AND unit.
    # Disjoint scenes are never offset toward an unrelated scene.
    for ids in series.values():
        samples=np.concatenate([inputs[i].sample for i in ids])
        lo,md,hi=np.percentile(samples,[2,50,98])
        for idx in ids:
            inputs[idx].tone=dict(zero=float(md),range=float(max((hi-lo)*.2,1e-12,abs(md)*1e-7)))
            del inputs[idx].sample
    return series


def _peak(a,b,r,c,size,search):
    """Peak and a separated runner-up with a bounded parabolic refinement."""
    import cv2
    template=a[r-size:r+size+1,c-size:c+size+1]
    d=size+search
    window=b[r-d:r+d+1,c-d:c+d+1]
    if not template.size or template.std()<1.e-5:
        return None
    response=cv2.matchTemplate(window,template,cv2.TM_CCOEFF_NORMED)
    y,x=np.unravel_index(response.argmax(),response.shape)
    if x in (0,2*search) or y in (0,2*search):
        return None
    best=float(response[y,x])
    if not np.isfinite(best) or best<.43:
        return None
    def adjust(m,v,p):
        denom=2*(m+p-2*v)
        return float(np.clip((m-p)/denom,-.5,.5)) if denom< -1e-6 else 0.
    dx=x-search+adjust(response[y,x-1],best,response[y,x+1])
    dy=y-search+adjust(response[y-1,x],best,response[y+1,x])
    response[max(0,y-2):y+3,max(0,x-2):x+3]=-1
    margin=best-float(response.max())
    if margin<.035:
        return None
    return np.array([dx,dy,best,margin])


def match(a,b,valid,*,cross=False):
    """Require reciprocal localisation and agreement at two support scales."""
    if min(valid.shape)<39 or valid.sum()<39**2:
        return None
    distance=ndi.distance_transform_edt(np.pad(valid,1))[1:-1,1:-1]
    r,c=np.unravel_index(distance.argmax(),distance.shape)
    if distance[r,c]<28 or min(r,c,a.shape[0]-1-r,a.shape[1]-1-c)<22:
        return None
    best=None
    for derivative in ([True,False] if cross else [False,True]):
        def feature(z):
            z=ndi.gaussian_filter(z,.8)
            if derivative:
                z=np.hypot(ndi.sobel(z,axis=0),ndi.sobel(z,axis=1))
            return (z-ndi.gaussian_filter(z,2.5)).astype("f4")
        u,v=feature(a),feature(b)
        fwd=_peak(u,v,r,c,16,6)
        back=_peak(v,u,r,c,16,6)
        small=_peak(u,v,r,c,10,6)
        if fwd is None or back is None or small is None:
            continue
        cycle=float(np.linalg.norm(fwd[:2]+back[:2]))
        if cycle>.55 or np.linalg.norm(fwd[:2]-small[:2])>.65:
            continue
        dx,dy=(fwd[:2]-back[:2])*.5
        if best and np.hypot(best["dx"]-dx,best["dy"]-dy)>.75:
            return None
        if not best or fwd[2]>best["peak"]:
            patch=np.s_[r-10:r+11,c-10:c+11]
            best=dict(row=int(r),column=int(c),dx=float(dx),dy=float(dy),
                      peak=float(fwd[2]),margin=float(fwd[3]),cycle=cycle,
                      signal="gradient" if derivative else "contrast",
                      delta=float(np.median(a[patch]-b[patch])))
    return best


def balance(n,rows):
    """Robust relative display offsets with one anchor per supported component.

    The per-block holdout never supplies an offset. Pairwise agreement in
    disjoint blocks is required before a correction can be applied.
    """
    edges=defaultdict(list)
    for row in rows:
        if row["same_series"] and row["status"]=="agree":
            edges[row["a"],row["b"]].append(row)
    fits=[]
    for (a,b),obs in edges.items():
        use,hold=[[v["delta"] for v in obs if bool(v["hold"])==flag] for flag in (False,True)]
        if len(use)<4 or len(hold)<2:
            continue
        trend=float(np.median(use))
        mad=float(np.median(np.abs(np.asarray(use)-trend)))
        if abs(trend)>.20 or mad>.07:
            continue
        fits.append((a,b,trend,np.asarray(hold),math.sqrt(len(use))/(.025+mad)))
    active=fits
    offsets=np.zeros(n)
    while active:
        matrix=np.zeros((len(active),n))
        delta=[]
        graph=defaultdict(set)
        for k,(a,b,trend,_,w) in enumerate(active):
            matrix[k,a],matrix[k,b]=-w,w
            graph[a].add(b)
            graph[b].add(a)
            delta.append(w*trend)
        free=set(graph)
        visited=set()
        for anchor in sorted(free):
            if anchor in visited:
                continue
            stack=[anchor]
            free.remove(anchor)
            while stack:
                i=stack.pop()
                if i not in visited:
                    visited.add(i)
                    stack.extend(graph[i]-visited)
        moving=sorted(free)
        proposal=np.zeros(n)
        proposal[moving]=np.linalg.lstsq(matrix[:,moving],delta,rcond=1.e-8)[0]
        kept=[]
        for edge in active:
            a,b,_,test,_=edge
            after=test+proposal[a]-proposal[b]
            if (max(abs(proposal[a]),abs(proposal[b]))<=.25 and
                    np.mean(abs(after))+1.e-5<np.mean(abs(test)) and
                    np.percentile(abs(after),90)<=np.percentile(abs(test),90)):
                kept.append(edge)
        if len(kept)==len(active):
            offsets=proposal
            break
        active=kept
    return offsets,len(active)



def geometry(inputs,*,limit=12000):
    """Local registration evidence, never extrapolated into untested cells.

    0 = no competition, 1 = every competing pair passed the reciprocal test,
    2 = unknown, 3 = measurable displacement beyond the user's tolerance.
    The cap limits template matching work in large stacks. Untested overlaps
    may still use the best single view, never a multi-view blend.
    """
    import cv2
    cv2.setNumThreads(1)
    grid,opts=inputs[0].grid,inputs[0].options
    block=128
    ny,nx=[math.ceil(grid[k]/block) for k in ("height","width")]
    status=np.zeros((ny,nx),np.uint8)
    observations=[]
    attempted=skipped=0
    possible=len(inputs)*(len(inputs)-1)//2
    with open("registration.csv","w",newline="",encoding="utf8") as out:
        fields=("row0","column0","height","width","step_a","step_b","same_series","hold",
                "status","row","column","dx","dy","peak","margin","cycle","signal","delta")
        csv_rows=csv.DictWriter(out,fieldnames=fields)
        csv_rows.writeheader()
        # Interleaving keeps samples spread across large extents.
        cells=ny*nx
        jump=max(1,int(cells*.61803398875))
        while math.gcd(jump,cells)!=1:
            jump+=1
        for p in range(cells if possible else 0):
            row,col=divmod((p*jump)%cells,nx)
            if attempted>=limit:
                status[row,col]=2
                skipped+=1
                continue
            x,y=col*block,row*block
            w,h=min(block,grid["width"]-x),min(block,grid["height"]-y)
            chips={}
            for i,image in enumerate(inputs):
                z,ok,flags,_=image.read((x,y,w,h))
                ok&=(flags&BLOCKED)==0
                if ok.any():
                    chips[i]=(image.stretch(z),ok)
            hold=(row*13+col*11)%5==0
            code=0
            for a,b in combinations(chips,2):
                u,m=chips[a]
                v,n=chips[b]
                valid=m&n
                if not valid.any():
                    continue
                if attempted>=limit:
                    skipped+=1
                    code=max(code,2)
                    break
                attempted+=1
                same=inputs[a].meta["series"]==inputs[b].meta["series"]
                result=match(u,v,valid,cross=not same)
                if result is None:
                    value=2
                else:
                    result["row"]+=y
                    result["column"]+=x
                    value=1 if math.hypot(result["dx"],result["dy"])<=opts["max_shift_px"] else 3
                code=max(code,value)
                record=dict(row0=y,column0=x,height=h,width=w,same_series=same,hold=hold,
                            status=("","agree","unknown","risk")[value],**(result or {}))
                csv_rows.writerow(dict(step_a=inputs[a].meta["step"],step_b=inputs[b].meta["step"],**record))
                observations.append(dict(a=a,b=b,**record))
            status[row,col]=code
    links=0
    if opts["balance"]:
        offsets,links=balance(len(inputs),observations)
        for im,offset in zip(inputs,offsets,strict=True):
            im.offset=float(offset)
    known=[v for v in observations if v["status"]!="unknown"]
    shifts=np.asarray([math.hypot(v["dx"],v["dy"]) for v in known])
    stats=dict(block_px=block,attempted=attempted,skipped_blocks=skipped,measured=len(known),
               risk=sum(v["status"]=="risk" for v in known),agree=sum(v["status"]=="agree" for v in known),
               balanced_edges=links,shift_px=tr.summary(shifts),
               cells={k:int((status==i).sum()) for i,k in enumerate(("alone","agree","unknown","risk"))})
    return status,stats


def _label(scores,tones,cost,*,cycles=5):
    """Red/black ICM with a brightness and edge-aware Potts penalty."""
    n,h,w=scores.shape
    labels=scores.argmax(axis=0).astype("i2")
    labels[scores.max(axis=0)<=0]=-1
    if not cost or n==1:
        return labels
    y,x=np.ogrid[:h,:w]
    active=labels>=0
    parity=(y+x)%2
    for _ in range(cycles):
        changed=0
        for side in (0,1):
            # Evaluate only the edges touching the currently updated colour.
            objective=scores.copy()
            for axis,step in ((0,-1),(0,1),(1,-1),(1,1)):
                near=np.roll(labels,step,axis=axis)
                if axis:
                    near[:,0 if step==1 else -1]=-1
                else:
                    near[0 if step==1 else -1,:]=-1
                ref=tones[near,y,x]
                valid=(near>=0)&(scores[near,y,x]>0)
                for i in range(n):
                    change=valid&(near!=i)
                    diff=np.abs(tones[i]-ref)
                    gradient=np.abs(np.roll(tones[i],step,axis=axis)-tones[i])
                    objective[i]-=cost*change*(.16+np.minimum(1.,2*diff)+.3*gradient)
            objective[scores<=0]=-np.inf
            next_labels=objective.argmax(axis=0)
            replace=(parity==side)&active&(labels!=next_labels)
            changed+=int(replace.sum())
            labels[replace]=next_labels[replace]
        if not changed:
            break
    return labels


# Dimensionless display tones. Never evaluate this loss on physical DN.
EDGE_RULE=dict(method="two_sided_slope_v1",excess=8.,change=3.,cap=1.)


def edge_penalty(here,there,other_here,own_there,pair):
    """Extra cost of a switch over the two native, consistently signed slopes.

    Penalise the jump beyond the native trend, plus a smaller cost for any
    strong cut. Both ends swap and both slopes change sign if we traverse an
    edge backwards. At a footprint edge there is no defensible trend estimate.
    """
    delta=np.abs(here-there)
    gradient=.5*((here-own_there)+(other_here-there))
    extra=np.where(pair,np.maximum(0.,delta-np.abs(gradient)),delta)
    return np.minimum(EDGE_RULE["cap"],EDGE_RULE["excess"]*extra+EDGE_RULE["change"]*delta)


def refine(chips,cost,x,y,*,guard_edges=False):
    """Reroute source changes at native resolution in a bounded support.

    The initial allocation uses the same coarse vote as the regular display.
    Only labels already present at a neighbouring pixel can cross the current
    boundary. Compare both images on both ends of an edge wherever supported.
    Six red/black half steps give a strict six-pixel propagation radius.
    There is no new observation, shift or blend in this stage.
    """
    scores=np.stack([v["base"]*v["good"] for v in chips])
    votes=np.stack([v["vote"] for v in chips])
    top=scores.max(axis=0)
    initial=(scores*(1+3*votes)).argmax(axis=0).astype("i2")
    active=top>0
    initial[~active]=-1
    if not cost or len(chips)<2 or not active.any():
        return initial,initial
    candidate=initial.copy()
    tones=np.stack([v["tone"] for v in chips])
    scores/=np.maximum(top,1.e-15)
    h,w=initial.shape
    iy,ix=np.ogrid[:h,:w]
    colour=(ix+iy+x+y)%2
    # Outside the footprint, an invalid neighbour cannot create a seam.
    neighbours=((-1,0),(0,1),(1,0),(0,-1))
    for step in range(FINE_STEPS):
        boundary=np.zeros_like(active)
        for axis in (0,1):
            prev=np.roll(candidate,1,axis)
            change=(candidate!=prev)&(prev>=0)&active
            if axis:
                change[:,0]=False
            else:
                change[0,:]=False
            boundary|=change|np.roll(change,-1,axis)
        rows,cols=np.nonzero(boundary&(colour==step%2))
        if not len(rows):
            continue
        locations=[]
        for dy,dx in neighbours:
            r=(rows+dy).clip(0,h-1)
            c=(cols+dx).clip(0,w-1)
            locations.append((r,c,np.where((rows==r)&(cols==c),-1,candidate[r,c])))
        def objective(label):
            own=scores[label,rows,cols]
            energy=(1-own)*.55+(1-votes[label,rows,cols])*.14
            here=tones[label,rows,cols]
            for r,c,other in locations:
                valid=(other>=0)&(other!=label)
                # The second term penalises cutting across strong natural
                # texture. A missing alternative uses only the other end.
                pair=(scores[other,rows,cols]>0)&(scores[label,r,c]>0)
                delta=np.abs(here-tones[other,r,c])
                switch=.5*(np.abs(here-tones[other,rows,cols])+
                           np.abs(tones[label,r,c]-tones[other,r,c]))
                penalty=.22+np.minimum(1.,2*np.where(pair,switch,delta))+.5*delta
                if guard_edges:
                    penalty+=edge_penalty(here,tones[other,r,c],tones[other,rows,cols],tones[label,r,c],pair)
                energy+=cost*valid*penalty
            return np.where((label>=0)&(own>0),energy,np.inf)
        winner=candidate[rows,cols]
        best=objective(winner)
        for _,_,label in locations:
            score=objective(label)
            move=score+1.e-6<best
            best[move]=score[move]
            winner[move]=label[move]
        candidate[rows,cols]=winner
    return initial,candidate


def seam_map(inputs,*,selection=None):
    """Aggregate raster evidence before choosing a single global seam field."""
    grid=inputs[0].grid
    stride=8
    while True:
        h,w=[math.ceil(grid[k]/stride) for k in ("height","width")]
        if h*w*len(inputs)<=4_000_000:
            break
        stride*=2
    scores=np.zeros((len(inputs),h,w),"f4")
    tones=np.zeros_like(scores)
    margin=TONE_SUPPORT if inputs[0].options.get("blend")=="adaptive" else 4
    for (x,y,width,height),win,core in tr.tiles(grid,edge=max(512,stride),margin=margin):
        if selection:
            # Keep grid origin and ICM parity. The caller has expanded by
            # the maximum propagation of ten red/black half-sweeps.
            l,t,w0,h0=selection
            if x+width<=l or y+height<=t or x>=l+w0 or y>=t+h0:
                continue
        r,c=np.arange(0,height,stride),np.arange(0,width,stride)
        dest=np.s_[y//stride:y//stride+len(r),x//stride:x//stride+len(c)]
        def sums(data):
            return np.add.reduceat(np.add.reduceat(data,r,axis=0),c,axis=1)
        total=sums(np.ones((height,width),"f4"))
        for i,im in enumerate(inputs):
            z,ok,flags,_=im.read(win)
            if not ok[core].any():
                continue
            tone,good,q,_=im.quality(z,ok,flags)
            if im.options.get("sun_guided"):
                im.prefer_light(q,good,im.light(win))
            m=good[core].astype("f4")
            if not m.any():
                continue
            count=sums(m)
            scores[i][dest]=sums(m*q[core])/total
            tones[i][dest]=sums(m*tone[core])/np.maximum(count,1)
    return _label(scores,tones,inputs[0].options["seam_cost"]),stride

