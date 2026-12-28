"""Bounded, optional brightness transition on an already frozen display DOM.

No interpolation of radiance or I/F. The source decision, terrain support,
visibility, geometry, fallback and frequency weights are immutable here.
Distances and limits are display-pixel quantities, not geodetic tolerances.
"""
import math
import sys
from pathlib import Path

import numpy as np
from scipy import ndimage as ndi
from osgeo import gdal

if __package__:
    from . import dom_model as model, production_raster as geo, terrain_raster as tr
else:
    sys.path.insert(0,str(Path(__file__).resolve().parent))
    import dom_model as model
    import production_raster as geo
    import terrain_raster as tr

VERSION=1
# 12 to construct the tone, 8 for neighbourhood limits, 7 synchronous
# sweeps of radius <=8. Include edge endpoints and the protection taper.
HALO=96
MAX_OFFSET=10.
STEP=1.5
REASONS=dict(unavailable=1,occluded=2,strong_edge=4,opposed=8,locked=16,fallback=32,
             saturation=64,stray_light=128,shadow_edge=256)
PARAMETERS=dict(halo_px=HALO,box_px=13,taper_px=12,guard_px=3,support=.15,
                strength=.4,centre=127.5,max_offset=MAX_OFFSET,strong_edge=24,
                opposed_edge=8,step=STEP,wide_step=3.5,profile_px=8,profile_step=3.,
                minimum_fraction=.25,metric="chessboard")


def smooth(x):
    x=np.clip(x,0.,1.)
    return x*x*(3.-2*x)


def distance(mask):
    if not mask.any():
        return np.full(mask.shape,HALO,dtype="i4")
    return ndi.distance_transform_cdt(~mask,metric="chessboard")


def neighbours(label):
    """Directed right/down label changes with observations at both ends."""
    h,w=label.shape
    edges=[]
    for step,first,second in ((1,label[:,:-1],label[:,1:]),(w,label[:-1],label[1:])):
        y,x=np.nonzero((first!=0)&(second!=0)&(first!=second))
        p=y*w+x
        edges.append((p,p+step,step))
    return edges


def guards(inputs,win,flags,risk,label,edges,extra=None):
    """Check each side *in each of the two images*, before local enhancement.

    Optional quality bits have to come from explicit scene evidence. In
    particular dark and clipped display values cannot identify shadows or
    saturation, and a blocked camera ray is not a solar shadow.
    """
    guard=np.zeros(risk.shape,dtype="u4")
    for key,reason in (("blocked","occluded"),("manual","locked"),("fallback","fallback")):
        guard[(risk&flags[key])!=0]|=REASONS[reason]
    if extra:
        for key in ("saturation","stray_light","shadow_edge"):
            if key in extra:
                guard[extra[key]]|=REASONS[key]
    p=np.concatenate([e[0] for e in edges])
    q=np.concatenate([e[1] for e in edges])
    left,right=label.ravel()[p],label.ravel()[q]
    diff=np.zeros((2,len(p)),dtype="f4")
    reject=np.zeros(len(p),dtype="u4")
    guided=bool(getattr(inputs[0],"illumination",None))
    if guided:
        primary=np.zeros(label.shape,"u1")
    for i in np.unique(label[label>0]) if guided else np.unique(np.r_[left,right]):
        im=inputs[i-1]
        z,ok,state,_=im.read(win)
        idx=np.flatnonzero((left==i)|(right==i))
        a,b=p[idx],q[idx]
        if guided:
            light=im.light(win)
            owner=label==i
            primary[owner]=light[owner]
            uncertain=model.incompatible_sun(light.ravel()[a],light.ravel()[b])
            reject[idx[uncertain]]|=REASONS["shadow_edge"]
        available=ok.ravel()[a]&ok.ravel()[b]
        hidden=((state.ravel()[a]|state.ravel()[b])&model.BLOCKED)!=0
        reject[idx[~available]]|=REASONS["unavailable"]
        reject[idx[hidden]]|=REASONS["occluded"]
        v=im.stretch(z.ravel()[a])*255-im.stretch(z.ravel()[b])*255
        diff[(right[idx]==i).astype("i4"),idx]=np.where(available&~hidden,v,0.)
    if guided:
        # Do not smooth over a shadow boundary within a single primary
        # exposure, or over incompatible illumination in the two exposures.
        guard[primary==model.SUN_CODES["limb"]]|=REASONS["shadow_edge"]
        for k in (0,1):
            before=np.swapaxes(primary,k,0)
            out=np.swapaxes(guard,k,0)
            boundary=((before[1:]==1)&(before[:-1]==2))|((before[1:]==2)&(before[:-1]==1))
            out[:-1][boundary]|=REASONS["shadow_edge"]
            out[1:][boundary]|=REASONS["shadow_edge"]
        reject[model.incompatible_sun(primary.ravel()[p],primary.ravel()[q])]|=REASONS["shadow_edge"]
    reject[np.abs(diff).max(axis=0)>=24]|=REASONS["strong_edge"]
    reject[(np.abs(diff).min(axis=0)>8)&(diff[0]*diff[1]<0)]|=REASONS["opposed"]
    np.bitwise_or.at(guard.ravel(),p,reject)
    np.bitwise_or.at(guard.ravel(),q,reject)
    guard[label==0]=0
    return guard


def initial(z,b,label,endpoint,guard):
    d=distance(endpoint)
    active=(d<12)&(label!=0)&(guard==0)
    shift=np.zeros(z.shape,dtype="f8")
    def box(a):
        return model.average(model.average(a.astype("f8"),13),13)
    for i in np.unique(label[active]):
        keep=label==i
        who=keep&active
        support=box(keep)[who]
        low=box(np.where(keep,b,0.))[who]/support
        shift[who]=np.clip(.4*(127.5-low),-MAX_OFFSET,MAX_OFFSET)*smooth(support/.15)
    shift*=smooth(1.-d/12.)*smooth(distance(guard!=0)/3.)
    # A clip after regularisation alone could break an edge inequality.
    shift[active]=np.clip(shift[active],-z[active],255.-z[active])
    return shift


def profiles(z,delta,label,cross):
    """Limit signed changes of continuous profiles on both sides of a seam.

    Allocate positive and negative budgets independently. Further shrinking
    any subset can then never exceed the signed budget for that window.
    """
    h,w=label.shape
    source=label.ravel()
    base=z.ravel()
    change=delta.ravel()
    cap=np.abs(change)
    for axis,(p,q,step) in enumerate(cross):
        if not p.size:
            continue
        for k in range(2,9):
            pos=p%w if axis==0 else p//w
            good=(pos>=k-1)&(pos+k<(w if axis==0 else h))
            p,q=p[good],q[good]
            good=(source[p-(k-1)*step]==source[p])&(source[q+(k-1)*step]==source[q])
            p,q=p[good],q[good]
            if not p.size:
                break
            offsets=step*np.arange(k)
            a,b=p[:,None]-offsets,q[:,None]+offsets
            indices=np.concatenate([a,b],axis=1)
            d=np.sum(base[a]-base[b],axis=1,dtype="f8")
            values=np.concatenate([change[a],-change[b]],axis=1)
            for sign in (-1.,1.):
                amount=np.maximum(sign*values,0.)
                total=amount.sum(axis=1)
                budget=3*k+.75*np.maximum(-sign*d,0.)
                over=total>budget
                if not over.any():
                    continue
                which=amount[over]>0
                scaled=amount[over]*(budget[over]/total[over])[:,None]
                np.minimum.at(cap,indices[over][which],scaled[which])
    return np.copysign(cap,change).reshape(delta.shape)


def limits(z,delta,label):
    """Monotone reduction of signed offsets over axial and diagonal edges."""
    h,w=label.shape
    a=delta.ravel()
    base=z.ravel().astype("f8")
    src=label.ravel()
    cap=np.abs(a)
    # Visit just the endpoints which can change, including fixed neighbours.
    y,x=np.nonzero(delta)
    if not len(y):
        return delta
    idx=y*w+x
    links=[]
    for dy,dx in ((0,1),(1,0),(1,1),(1,-1)):
        step=dy*w+dx
        forward=reverse=idx
        for k in range(1,9 if dx*dy==0 else 2):
            if k==1:
                forward=idx[(y+dy<h)&(x+dx>=0)&(x+dx<w)]
                reverse=idx[(y>=dy)&(x>=dx)&(x-dx<w)]
            else:
                # Endpoints in the reverse traversal may be fixed at k-1
                # and moving at k. Grow both continuous runs independently.
                forward=forward[((forward%w if dx else forward//w)+k)<(w if dx else h)]
                reverse=reverse[(reverse%w if dx else reverse//w)>=k]
            origin=reverse-step*k
            p=np.r_[forward,origin[a[origin]==0]]
            q=p+step*k
            have=(src[p]!=0)&(src[q]!=0)
            if k>1:
                have&=src[p]==src[q]
            p,q=p[have],q[have]
            if k==2:
                forward=forward[src[forward]==src[forward+k*step]]
                reverse=reverse[src[reverse]==src[reverse-k*step]]
                continue
            d=np.where(src[p]!=src[q],base[p]-base[q],0.)
            tol=STEP*math.hypot(dx,dy) if k==1 else 3.5
            up=tol+.75*np.maximum(-d,0.)
            down=tol+.75*np.maximum(d,0.)
            similar=(a[p]*a[q]>0)
            if similar.any():
                u,v=p[similar],q[similar]
                first,second=up[similar],down[similar]
                # Same sign. These upper bounds depend on the other pixel's
                # revised magnitude. Omit permanently inactive inequalities.
                for s,t,b in ((u,v,np.where(a[u]>0,first,second)),
                              (v,u,np.where(a[u]>0,second,first))):
                    take=np.abs(a[s])>b
                    if take.any():
                        links.append((s[take],t[take],b[take]))
            # Opposite signs or a fixed endpoint. All later reductions help.
            diff=a[p]-a[q]
            bound=np.where(diff>0,up,down)
            limit=(~similar)&(np.abs(diff)>bound)
            if limit.any():
                frac=bound[limit]/np.abs(diff[limit])
                for ids in (p[limit],q[limit]):
                    np.minimum.at(cap,ids,np.abs(a[ids])*frac)
            forward=forward[src[forward]==src[forward+k*step]]
            reverse=reverse[src[reverse]==src[reverse-k*step]]
    if links:
        for _ in range(math.ceil(MAX_OFFSET/STEP)):
            prev=cap.copy()
            for s,t,b in links:
                np.minimum.at(cap,s,prev[t]+b)
            if np.array_equal(prev,cap):
                break
    return np.copysign(cap,a).reshape(delta.shape)


def offsets(z,b,source,risk,inputs,win,flags,extra=None,guard_only=False):
    label=source.astype("i4",copy=False)
    if min(z.shape)<1 or label.min()<0 or label.max()>len(inputs):
        raise ValueError("显示图来源编号超出选景范围")
    sensor=np.asarray([0]+[1 if im.meta["sensor"]=="nac" else 2 for im in inputs])
    edges=neighbours(label)
    cross=[]
    endpoint=np.zeros(z.shape,dtype=bool)
    for p,q,step in edges:
        take=sensor[label.ravel()[p]]!=sensor[label.ravel()[q]]
        p,q=p[take],q[take]
        endpoint.ravel()[p]=endpoint.ravel()[q]=True
        cross.append((p,q,step))
    if not endpoint.any():
        return np.zeros_like(z,"f4"),np.zeros_like(label,"u4")
    guard=guards(inputs,win,flags,risk,label,edges,extra)
    # Only report protections relevant to a transition. Otherwise the mere
    # presence of a distant seam in the same tile could change the bitmask.
    guard[distance(endpoint)>=15]=0
    if guard_only:
        return np.zeros_like(z,'f4'),guard
    d=initial(z,b,label,endpoint,guard)
    d=profiles(z,d,label,cross)
    return limits(z,d,label).astype("f4"),guard


class SeamStats:
    """Compare the *same* horizontal/vertical cross-instrument edges."""
    def __init__(self,inputs):
        self.sensor=np.asarray([0]+[1 if im.meta["sensor"]=="nac" else 2 for im in inputs])
        self.n=self.increased=self.reduced=self.changed=self.active=self.protected=0
        self.maximum=self.max_increase=0.
        self.bins=np.zeros((2,25501),"i8")
        self.total=np.zeros(2,"f8")
        self.large=np.zeros(2,"i8")
        self.by_reason=dict.fromkeys(REASONS,0)
        self.strong=0
        self.gradients=np.zeros(2,"f8")

    def record(self,source,z,v,d,guard,core):
        self.active+=int((source[core]!=0).sum())
        self.protected+=int(np.count_nonzero(guard[core]))
        self.changed+=int(np.count_nonzero(z[core]!=v[core]))
        self.maximum=max(self.maximum,float(np.max(np.abs(d[core]),initial=0.)))
        for key,bit in REASONS.items():
            self.by_reason[key]+=int(np.count_nonzero(guard[core]&bit))
        sensor=self.sensor[source]
        for axis in (0,1):
            def prev(a):
                return np.roll(a,1,axis=axis)
            ok=(source!=0)&(prev(source)!=0)
            if axis==0:
                ok[0,:]=False
            else:
                ok[:,0]=False
            diff=np.abs(z-prev(z))
            after=np.abs(v-prev(v))
            cross=(ok&(sensor!=prev(sensor)))[core]
            strong=(ok&(source==prev(source))&(diff>16)&((d!=0)|(prev(d)!=0)))[core]
            self.strong+=int(strong.sum())
            self.n+=int(cross.sum())
            for i,delta in enumerate((diff[core],after[core])):
                sample=delta[cross]
                self.gradients[i]+=delta[strong].sum(dtype="f8")
                self.bins[i]+=np.bincount(np.rint(sample*100).astype("i4"),minlength=25501)
                self.total[i]+=sample.sum(dtype="f8")
                self.large[i]+=int(np.count_nonzero(sample>32))
            inc=(after[core]-diff[core])[cross]
            self.increased+=int(np.count_nonzero(inc>.01))
            self.reduced+=int(np.count_nonzero(inc<-.01))
            self.max_increase=max(self.max_increase,float(np.max(inc,initial=0.)))

    def finish(self):
        def stage(i):
            if not self.n:
                return None
            p90=int(np.searchsorted(self.bins[i].cumsum(),math.ceil(self.n*.90)))
            return dict(mean=float(self.total[i]/self.n),p90=p90/100.,over32=int(self.large[i]))
        return dict(version=VERSION,parameters=PARAMETERS,flags=REASONS,protected=self.protected,
                    protections=self.by_reason,changed=self.changed,valid=self.active,max_abs=self.maximum,
                    edges=self.n,before=stage(0),after=stage(1),increased=self.increased,reduced=self.reduced,
                    max_increase=self.max_increase,strong_edges=self.strong,
                    strong_contrast_ratio=float(self.gradients[1]/self.gradients[0]) if self.strong else None)


def tile(z,baseline,source,risk,win,inputs,flags,guard_only=False):
    """Materialise one expanded window. NoData on a radiance layer need not
    mean that a different sensor's primary label is invalid."""
    raw,valid=geo.pixels(z,win)
    b,m1=geo.pixels(baseline,win)
    label,m2=geo.pixels(source,win)
    evidence,m3=geo.pixels(risk,win)
    if (not np.array_equal(valid,m1) or not np.array_equal(valid,m2)
            or np.any(valid&(~m3|(label<1)|(label>len(inputs))|(raw<0)|(raw>255)))):
        raise ValueError("过渡前的显示值、主来源、风险或掩膜不符，请重新计算显示融合")
    data=np.where(valid,raw,0.)
    labels=np.where(valid,label,0)
    d,protection=offsets(data,b,labels,evidence,inputs,win,flags,guard_only=guard_only)
    return np.clip(data+d,0,255),d,protection,valid


def produce(req,inputs,files,flags,edge):
    if __package__:
        from . import rework_raster as patch
    else:
        import rework_raster as patch
    grid,run=req["grid"],req["run_id"]
    op=req.get("rework") or req.get("refresh")
    reuse=op and not op["full_replay"]
    current=[tr.aligned(f+".tif",grid) for f in ("before-transition","before-blend","source","risk")]
    layers={}
    direct=req["options"].get("seam_tone",False)
    second=direct or req["options"].get("halo_guard",False)
    if direct:
        if req["options"].get("halo_guard"):
            raise ValueError("接缝引导和初版明暗带保护不能同时开启")
        if __package__:
            from . import dom_seam_tone as prof
        else:
            import dom_seam_tone as prof
        outputs=[]
    elif second:
        if __package__:
            from . import dom_profiles as prof
        else:
            import dom_profiles as prof
        outputs=[("tone_initial","display-initial","display_initial","display")]
    else:
        outputs=[("product","display","display_dom","display"),
                 ("tone_shift","display-offset","display_offset","display")]
    outputs.append(("tone_guard","display-protection","display_protection",None))
    for role,stem,kind,unit in outputs:
        name=stem+".tif"
        ds=tr.layer(name,grid,kind,run,gdal.GDT_Float32 if unit else gdal.GDT_UInt32,unit)
        ds.SetMetadataItem("DISPLAY_TRANSITION_VERSION",str(prof.VERSION if direct else VERSION))
        ds.SetMetadataItem("DISPLAY_PARENT","before-transition.tif")
        layers[role]=ds
        files.append([name,role])
    ds=None
    old={k:tr.aligned(op["files"][k],grid) for k in layers} if reuse else {}
    reused=0
    for win,outer,core in tr.tiles(grid,edge=edge,margin=HALO):
        if reuse and not patch.overlaps(win,op["affected"]):
            for role,dest in layers.items():
                dest.GetRasterBand(1).WriteArray(old[role].ReadAsArray(*win),*win[:2])
            reused+=1
            continue
        z,d,guard,ok=tile(*current,outer,inputs,flags,guard_only=direct)
        tr.write(layers["tone_guard"],*win[:2],guard[core],ok[core])
        if not direct:
            tr.write(layers["tone_initial" if second else "tone_shift"],*win[:2],d[core],ok[core])
        if not second:
            tr.write(layers["product"],*win[:2],z[core],ok[core])
    dest=None
    for key in tuple(layers):
        layers.pop(key).FlushCache()
    if second:
        reviews=prof.generate(req,inputs,files,edge,reuse,op)
        if direct:
            prof=prof.engine(req["options"])
        else:
            initial=tr.aligned("display-initial.tif",grid)
        inspected=tr.aligned("display-review.tif",grid)
        original=SeamStats(inputs)
        counts=dict.fromkeys(prof.FLAGS,0)
    stats=SeamStats(inputs)
    new=[tr.aligned(f+".tif",grid) for f in ("display","display-offset","display-protection")]
    for _,outer,core in tr.tiles(grid,edge=384,margin=1):
        z,ok=geo.pixels(current[0],outer)
        label=np.where(ok,current[2].ReadAsArray(*outer),0)
        fields=[geo.pixels(layer,outer) for layer in new]
        if any(not np.array_equal(ok,mask) for _,mask in fields):
            raise ValueError("显示过渡改变了原有有效区，请关闭过渡并复核来源")
        v,d,guard=[np.where(ok,values,0) for values,_ in fields]
        z=np.where(ok,z,0.)
        if (not np.array_equal(v,np.clip(z+d,0,255)) or np.any((guard!=0)&(d!=0))
                or np.any(np.abs(d)>MAX_OFFSET)):
            raise ValueError("显示过渡未通过偏移量与保护区回读核对")
        stats.record(label,z,v,d,guard,core)
        if second:
            review,seen=geo.pixels(inspected,outer)
            review=np.where(ok,review,0)
            if not np.array_equal(ok,seen) or np.any(review>sum(prof.FLAGS.values())):
                raise ValueError("明暗带复核标记或范围与判读图不一致")
            if direct:
                if np.any(np.abs(d)>prof.AMPLITUDE+1e-5):
                    raise ValueError("接缝引导超出亮度调整幅度，请复核过渡区域")
                if "peak_limited" in prof.FLAGS:
                    limited=(review&prof.FLAGS["peak_limited"])!=0
                    if (np.any(np.abs(d[limited])>prof.PARAMETERS["protected_offset"]+1e-6)
                            or np.any(np.abs(np.rint(v[limited])-np.rint(z[limited]))>1)):
                        raise ValueError("峰谷保护区的显示改变量超过限制，请复核亮度和取整结果")
            else:
                first,mask=geo.pixels(initial,outer)
                first=np.where(ok,first,0.)
                if (not np.array_equal(ok,mask) or np.any((guard!=0)&(first!=0))
                        or np.any(np.abs(d)>np.abs(first)) or np.any(d*first<0)):
                    raise ValueError("明暗带保护的偏移量、保护区或来源变化，请检查初次过渡图")
                original.record(label,z,np.clip(z+first,0,255),first,guard,core)
            for k,bit in prof.FLAGS.items():
                counts[k]+=int(np.count_nonzero(review[core]&bit))
    report=stats.finish()
    if second:
        if counts!=reviews["counts"]:
            raise ValueError("明暗带复核图与统计不一致，请重新融合")
        if not direct:
            reviews["initial"]=original.finish()
        report.update(version=prof.VERSION,parameters=prof.PARAMETERS,profile_filter=reviews)
    report.update(parent="unadjusted",ortho_run=req["options"].get("parent_id"),reused_blocks=reused)
    if not report["edges"] and report["changed"]:
        raise ValueError("没有跨传感器接缝时不应改变显示值")
    if report["max_increase"]>STEP+.0001:
        raise ValueError("显示过渡导致局部接缝增量超出上限，请关闭过渡并复核来源")
    return report
