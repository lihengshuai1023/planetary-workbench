"""Optional display-only transition driven by compatible seam endpoints.

Start from the frozen unadjusted display, not either older offset. The
illumination classification, primary scene and protection bits are inputs.
A 0-255 level correction never changes eligibility, masks or physical data.
"""
from functools import partial
import math
from types import SimpleNamespace

import numpy as np

if __package__:
    from . import dom_transition as base, dom_profiles as profiles
else:
    import dom_transition as base
    import dom_profiles as profiles


VERSION = 3
AMPLITUDE = 3.2
STEPS = 14
WIDTH = 24
DIRECTIONS = profiles.DIRECTIONS
# 8 paired samples + 2 nearby endpoints, 11 hops, three smoothing steps.
# Each projection has <=15 adjacent steps. base.limits can affect a
# pixel at distance 8 then relay the bound at most twice (8-pixel links
# cost 3.5 > AMPLITUDE, adjacent links cost >=1.5). Include five such
# projections, two 3*24 filters, rounding, fallback and review at 3*48.
# 24 + 5*(15+8+2) + 2*71 + 1 + 2*143 = 578. Extra space for neighbours.
HALO = 624
FLAGS = dict(seed=1, propagated=2, limited=4, reverted=8, profile_turn=16, increased=32,
             crest=64, quantized=128, unverified=256, conflict=512, existing_peak=1024, new_peak=2048,
             round_turn=4096, rollback=8192, seam_check=16384)
PARAMETERS = dict(halo_px=HALO, max_offset=AMPLITUDE, paired_px=8, neighbourhood_px=2,
                  clip_difference=24., target_difference=6., endpoint_fraction=.45,
                  propagation_px=11, smoothing_steps=3, edge_steps=STEPS,
                  max_profile_px=WIDTH, growth=[1.40,1.85], rounded_growth=[1.90,1.99],
                  display_rounding="nearest-even", source="unadjusted", review_px=48,
                  tolerance=2., base_limits=base.PARAMETERS)

# Keep a safety margin around nearest-even ties after Float32 addition.
# A change strictly below one level moves each rounded sample by at most
# one, bounding the change of a difference of two group means by two.
PROTECTED_OFFSET = .9999
PEAK_LIMITED = 32768
PEAK_TAPER = 8
# The optional correction uses the final v3 audit, then another local
# projection and a fresh audit. A 48-wide triplet spans 143 neighbours.
PROJECT_RADIUS = STEPS+1+8+2
PROTECTED_HALO = HALO+PEAK_TAPER+PROJECT_RADIUS+3*PARAMETERS["review_px"]-1


def engine(options):
    """Bind identical display parameters for the writer and independent replay."""
    protect = options.get("protect_peaks",False)
    flags = dict(FLAGS,peak_limited=PEAK_LIMITED) if protect else FLAGS
    params = (dict(PARAMETERS,protect_peaks=True,protected_offset=PROTECTED_OFFSET,
                   peak_taper_px=PEAK_TAPER,halo_px=PROTECTED_HALO)
              if protect else PARAMETERS)
    return SimpleNamespace(VERSION=VERSION,FLAGS=flags,PARAMETERS=params,HALO=params["halo_px"],
                           AMPLITUDE=AMPLITUDE,compute=partial(compute,protect_peaks=protect))


def targets(z, label, guard, sensor, light):
    """Average signed contrast on each *ordered* scene pair, then at p.

    Each incident orthogonal camera change constrains its endpoint, including
    non-seeding edges. Conflicting directions or equal neighbours pin it to
    zero. The correction on either side cannot traverse the other side.
    """
    h,w = z.shape
    src = label.ravel()
    data = z.ravel()
    available = (src!=0)&(guard.ravel()==0)
    sky = light.ravel() if light is not None else None
    p,q = profiles.edge_pair(list(profiles.cuts(sensor[label])))
    good = available[p]&available[q]
    if sky is not None:
        good &= (sky[p]==sky[q])&((sky[p]==1)|(sky[p]==2))
    ends = np.unique(np.r_[p,q])
    hi,lo = np.minimum(255.-data[ends],AMPLITUDE),np.maximum(-data[ends],-AMPLITUDE)
    for a,b in ((p,q),(q,p)):
        r = .45*(data[b]-data[a])
        slots = np.searchsorted(ends,a)
        np.minimum.at(hi,slots,np.maximum(r,0.))
        np.maximum.at(lo,slots,np.minimum(r,0.))
    caps = ends,lo,hi
    seeds = np.zeros(z.size,bool)
    target = np.zeros(z.size,"f8")
    if not good.any():
        return target.reshape(z.shape),seeds.reshape(z.shape),caps
    p,q = np.r_[p[good],q[good]],np.r_[q[good],p[good]]
    seeds[p] = True
    r = data[q]-data[p]
    total = r.copy()
    count = np.ones(len(p),"i4")
    y,x = np.divmod(p,w)
    dy,dx = q//w-y,q%w-x
    rows = np.arange(len(p))
    for j in range(1,8):
        a,b = p[rows]-j*(q[rows]-p[rows]),q[rows]+j*(q[rows]-p[rows])
        left,right = x[rows]-j*dx[rows],x[rows]+(j+1)*dx[rows]
        inside = (a>=0)&(b>=0)&(a<src.size)&(b<src.size)&(left>=0)&(left<w)&(right>=0)&(right<w)
        a,b,rows = a[inside],b[inside],rows[inside]
        ok = available[a]&available[b]&(src[a]==src[p[rows]])&(src[b]==src[q[rows]])
        if sky is not None:
            ok &= (sky[a]==sky[p[rows]])&(sky[b]==sky[q[rows]])
        rows = rows[ok]
        if not len(rows):
            break
        total[rows] += data[b[ok]]-data[a[ok]]
        count[rows] += 1
    val = np.clip(.3*r+.7*total/count,-24.,24.)
    # Sparse table avoids allocating scene_count**2 full-size convolutions.
    # Multiple exposures meeting in the same pixel retain separate votes.
    code = src[p].astype("i8")*len(sensor)+src[q]
    keys = code*z.size+p
    unique,reverse = np.unique(keys,return_inverse=True)
    sums = np.bincount(reverse,weights=val)
    n = np.bincount(reverse)
    value,weight = np.zeros(len(p)),np.zeros(len(p))
    for j in range(-2,3):
        for i in range(-2,3):
            valid = np.flatnonzero((x+i>=0)&(x+i<w)&(y+j>=0)&(y+j<h))
            key = keys[valid]+j*w+i
            idx = np.minimum(np.searchsorted(unique,key),len(unique)-1)
            take = (unique[idx]==key)
            indices,rows = idx[take],valid[take]
            f = 3-max(abs(i),abs(j))
            value[rows] += f*sums[indices]
            weight[rows] += f*n[indices]
    raw = AMPLITUDE*np.clip((.7*value/weight+.3*r)/6.,-1.,1.)
    vote = np.zeros(z.size,"u1")
    np.add.at(target,p,raw)
    np.add.at(vote,p,1)
    target[seeds] /= vote[seeds]
    target[ends] = np.clip(target[ends],lo,hi)
    return target.reshape(z.shape),seeds.reshape(z.shape),caps


def field(z,label,guard,light,targets,seeds,caps):
    """Reach masks propagate synchronously, never crossing masked corners."""
    distances = base.distance(seeds)
    valid = (guard==0)&(label!=0)&(distances<12)
    if light is not None:
        valid &= (light==1)|(light==2)
    ids = np.flatnonzero(valid)
    if not len(ids):
        return np.zeros_like(z)
    h,w = z.shape
    y,x = np.divmod(ids,w)
    rank = np.full(z.size,-1,"i4")
    rank[ids] = np.arange(len(ids))
    src = label.ravel()
    illum = light.ravel() if light is not None else None
    here,there,factors = [],[],[]
    for dy,dx in DIRECTIONS:
        p = ids[(x+dx>=0)&(x+dx<w)&(y+dy<h)]
        q = p+dy*w+dx
        ok = (rank[q]>=0)&(src[p]==src[q])
        if illum is not None:
            ok &= illum[p]==illum[q]
        if dy*dx:
            for b in (p+dx,p+dy*w):
                ok &= (rank[b]>=0)&(src[p]==src[b])
                if illum is not None:
                    ok &= illum[p]==illum[b]
        here.append(rank[p[ok]])
        there.append(rank[q[ok]])
        factors.append(np.full(np.count_nonzero(ok),.5 if dx*dy else 1.))
    p,q,weight = map(np.concatenate,(here,there,factors))
    size = len(ids)
    def total(v):
        return (np.bincount(p,weights=weight*v[q],minlength=size)+
                np.bincount(q,weights=weight*v[p],minlength=size))
    s = seeds.ravel()[ids]
    anchor = targets.ravel()[ids]
    dst = np.where(s,0,12)
    d = anchor.copy()
    for k in range(1,12):
        n = total(dst<k)
        frontier = (n>0)&(dst>k)
        if not frontier.any():
            break
        d[frontier] = total(d)[frontier]/n[frontier]
        dst[frontier] = k
    d *= base.smooth(1.5*(1.-dst/12.))
    ends,lo,hi = caps
    endpoint = rank[ends]>=0
    local = rank[ends[endpoint]]
    reached = dst<12
    denominator = total(reached)+1+8*s
    data = z.ravel()[ids]
    for _ in range(3):
        d = (total(d)+d+8*anchor)/denominator
        d[~reached] = 0.
        np.clip(d,-data,255.-data,out=d)
        d[local] = np.clip(d[local],lo[endpoint],hi[endpoint])
    out = np.zeros(z.size,"f8")
    out[ids] = d
    return out.reshape(z.shape)


def links(z,d,label,sensor):
    """Yield each active undirected edge once, including fixed endpoints."""
    src = label.ravel()
    base_values = z.ravel()
    h,w = label.shape
    y,x = np.nonzero(d)
    ids = y*w+x
    for dy,dx in DIRECTIONS:
        step = dy*w+dx
        forward = ids[(y+dy<h)&(x+dx>=0)&(x+dx<w)]
        prior = ids[(y>=dy)&(x>=dx)&(x-dx<w)]-step
        p = np.r_[forward,prior[d.ravel()[prior]==0]]
        p = p[(src[p]!=0)&(src[p+step]!=0)]
        q = p+step
        same = src[p]==src[q]
        cross = sensor[src[p]]!=sensor[src[q]]
        dz = base_values[p]-base_values[q]
        # Detail bounds apply only within the same image (not same camera).
        detail = np.minimum(math.hypot(dx,dy),.65+.25*np.abs(dz))
        detail[np.abs(dz)>=16] = .16
        slack = np.where(cross,.8 if dx*dy else 0.,0.)
        slope = np.where(cross & (dx*dy==0),.9,.8)
        up = np.where(same,detail,slack+slope*np.maximum(-dz,0.))
        down = np.where(same,detail,slack+slope*np.maximum(dz,0.))
        yield p,q,up,down


def limit(z,d,label,sensor):
    """Enforce signed bounds by reducing magnitudes, never reversing sign.

    After the initial allowance for opposite signs, like-signed inequalities
    are propagated by synchronous relaxation. Use sparse active links only.
    """
    a = d.ravel()
    magnitude = np.abs(a)
    cap = magnitude.copy()
    pending = []
    for p,q,up,down in links(z,d,label,sensor):
        like = a[p]*a[q]>0.
        diff = a[p]-a[q]
        allowed = np.where(diff>0,up,down)
        reduce = ~like & (np.abs(diff)>allowed)
        if reduce.any():
            ratio = allowed[reduce]/np.abs(diff[reduce])
            for j in (p[reduce],q[reduce]):
                np.minimum.at(cap,j,magnitude[j]*ratio)
        for u,v,b in ((p,q,np.where(a[p]>0,up,down)),(q,p,np.where(a[q]>0,down,up))):
            take = like&(magnitude[u]>b)
            if take.any():
                pending.append((u[take],v[take],b[take]))
    if pending:
        u,v,b = (np.concatenate(x) for x in zip(*pending,strict=True))
        for _ in range(STEPS):
            upper = cap[v]+b
            active = cap[u]>upper
            if not active.any():
                break
            np.minimum.at(cap,u[active],upper[active])
    return np.copysign(cap,a).reshape(d.shape)


def lines(active,dy,dx,width):
    """Runs of candidate pixels in one direction, expanded by 3k-1 samples.

    A window can affect a decision only if it contains at least one moving
    pixel. Merge overlapping runs before evaluating the window starts, and
    bound temporary storage independently of the total number of profiles.
    """
    y,x = np.nonzero(active)
    if not len(y):
        return
    line = x-dx*y if dy else y
    along = y if dy else x
    order = np.lexsort((along,line))
    step = dy*active.shape[1]+dx
    spread = 3*width-1
    breaks = (np.diff(line[order])!=0)|(np.diff(along[order])>2*spread+1)
    start = np.r_[0,np.flatnonzero(breaks)+1]
    end = np.r_[start[1:]-1,len(y)-1]
    pts = (y*active.shape[1]+x)[order]
    first,last = pts[start],pts[end]
    left = np.minimum(spread,profiles.margins(first,active.shape,dy,dx)[0]-1)
    right = np.minimum(spread,profiles.margins(last,active.shape,dy,dx)[1])
    lengths = along[order[end]]-along[order[start]]+left+right+1
    begin = first-left*step
    stop = np.cumsum(lengths)
    a = 0
    while a<len(begin):
        offset = stop[a-1] if a else 0
        b = max(a+1,np.searchsorted(stop,offset+65536,side="right"))
        loc = np.arange(stop[b-1]-offset)
        remaining = np.repeat(stop[a:b]-offset,lengths[a:b])-loc
        indices = np.repeat(begin[a:b],lengths[a:b])+step*(np.repeat(lengths[a:b],lengths[a:b])-remaining)
        yield indices,remaining,step
        a = b


def peaks(z,d,label,width,rounded=False,ceiling=None,reduce=False):
    """All axial and diagonal triplets of k-pixel groups over continuous data.

    Differences of integer prefixes do not depend on the tile's position
    within a scanline. At most 65536 samples of 255 * 2**30 per batch.
    """
    unit = 1 if rounded else 1<<30
    for dy,dx in DIRECTIONS:
        for ids,remaining,step in lines(d,dy,dx,width):
            a = z.ravel()[ids]
            b = (a+d.ravel()[ids]).astype("f4")
            # Use the actual float32 product (and nearest-even preview).
            if rounded:
                a,b = np.rint(a),np.rint(b)
            def prefix(v):
                return np.r_[np.int64(0),np.cumsum(v,dtype="i8")]
            before = prefix(np.rint(a.astype("f8")*unit))
            after = prefix(np.rint(b.astype("f8")*unit))
            bad = prefix(label.ravel()[ids]==0)
            delta = after-before
            if not delta.any():
                continue
            for k in range(1,min(width,int(remaining.max())//3)+1):
                threshold = (min(ceiling) if ceiling else 0.)*unit*k
                # Prominence is the lesser of two signed differences. If it
                # grew past the threshold, at least one difference changed
                # by that much. Use the same integer prefixes and round the
                # bound down, then apply the original exact tests below.
                sums = delta[k:]-delta[:-k]
                changed = np.abs(sums[k:]-sums[:-k]) >= max(1, int(threshold))
                possible = changed[:-k]|changed[k:]
                starts = np.flatnonzero(possible & (remaining[:len(possible)]>=3*k))
                i = starts[bad[starts]==bad[starts+3*k]]
                if not len(i):
                    continue
                mids = i+k
                def slopes(v):
                    centre = v[mids+k]-v[mids]
                    return centre-(v[mids]-v[i]),centre-(v[i+3*k]-v[mids+k])
                left,right = slopes(after)
                sign = np.sign(left)
                peak = np.minimum(np.abs(left),sign*right)
                # A negative or zero prominence is not a peak or a trough.
                check = peak>threshold
                if not check.any():
                    continue
                old_l,old_r = slopes(before)
                old_l,old_r = old_l*sign,old_r*sign
                old = np.minimum(old_l,old_r)
                excess = (peak-np.maximum(old,0))/(unit*k)
                if ceiling:
                    excess -= np.where(old>0,ceiling[1],ceiling[0])
                keep = check&(excess>0)
                if keep.any():
                    if reduce:
                        # Shrink along the side that minimised the original
                        # prominence. It can have become the higher side.
                        selected = np.where(old_l<=old_r,left,right)*sign
                        excess += (selected-peak)/(unit*k)
                    yield (ids[mids[keep]],np.where(old_l[keep]<=old_r[keep],-k*step,k*step),
                           k,step,sign[keep],excess[keep],old[keep]>0)


def suppress(z,d,label,seeds,rounded):
    """Shrink only offsets contributing to a bright peak or dark trough.

    Transfer at most 35% of an endpoint's reduction to available non-edge
    pixels. Intersect all proposals simultaneously. Never increase a shift.
    """
    caps = np.ones(d.size,"f8")
    limit = PARAMETERS["rounded_growth" if rounded else "growth"]
    for start,side,k,step,sign,over,_ in peaks(z,d,label,WIDTH,rounded,limit,reduce=True):
        for a in range(0,len(start),2048):
            take = np.s_[a:a+2048]
            middle = start[take,None]+np.arange(k)*step
            idx = np.c_[middle,middle+side[take,None]]
            signed = d.ravel()[idx]*sign[take,None]
            signed[:,k:] *= -1.
            positive = np.maximum(signed,0.)
            total = positive.sum(axis=1)
            needed = np.minimum(total,k*(over[take]+(.2 if rounded else .1)))
            factor = 1.-needed/np.maximum(total,1e-15)
            ratios = np.broadcast_to(factor[:,None],positive.shape)
            if not rounded:
                endpoint = seeds.ravel()[idx]
                anchor = (positive*endpoint).sum(axis=1)
                other = np.maximum(total-anchor,0.)
                transfer = np.minimum(.35*anchor*(1.-factor),factor*other)
                ratios = np.where(endpoint,(factor+transfer/np.maximum(anchor,1e-15))[:,None],
                                  (factor-transfer/np.maximum(other,1e-15))[:,None])
            hit = positive>0
            np.minimum.at(caps,idx[hit],np.clip(ratios[hit],0.,1.))
    return d*caps.reshape(d.shape)


def rounding(z,d,label,sensor):
    """Check real quantization on adjacent seams between like cameras."""
    x = z.ravel()
    y = (x+d.ravel()).astype("f4")
    a = np.abs(d.ravel())
    for p,q,_ in base.neighbours(label):
        use = sensor[label.ravel()[p]]==sensor[label.ravel()[q]]
        p,q = p[use],q[use]
        p,q = np.where(x[p]>=x[q],p,q),np.where(x[p]>=x[q],q,p)
        gap = np.rint(x[p])-np.rint(x[q])
        bad = np.rint(y[p])-np.rint(y[q])>gap
        p,q,gap = p[bad],q[bad],gap[bad]
        for i,j,sign in ((p,q,1.),(q,p,-1.)):
            shift = d.ravel()[i]*sign
            limit = sign*(np.rint(y[j]).astype("f8")-x[i])+gap+.49995
            take = shift>0.
            np.minimum.at(a,i[take],np.maximum(limit[take],0.))
    return np.copysign(a,d.ravel()).reshape(d.shape)


def apply(z,label,guard,sensor,light,*,protect_peaks=False):
    """Compute one offset, independent of both earlier transition versions."""
    qa = np.zeros(z.shape,"u4")
    z = z.astype("f8",copy=False)
    target,seed,caps = targets(z,label,guard,sensor,light)
    if not seed.any():
        return np.zeros(z.shape,"f4"),qa
    qa[seed] |= FLAGS["seed"]
    d = field(z,label,guard,light,target,seed,caps)
    qa[~seed&(d!=0)] |= FLAGS["propagated"]
    if light is None:
        qa[(d!=0)|seed] |= FLAGS["unverified"]
    def project(a,local=None):
        v = limit(z,a,label,sensor)
        v = base.limits(z,v,label)
        if local is not None:
            v[~local] = a[~local]
        qa[np.abs(v)<np.abs(a)] |= FLAGS["limited"]
        return v
    d = project(d)
    for rounded in (False,True):
        reduced = suppress(z,d,label,seed,rounded)
        qa[reduced!=d] |= FLAGS["quantized" if rounded else "crest"]
        d = project(reduced)
    reduced = rounding(z,d,label,sensor)
    qa[reduced!=d] |= FLAGS["quantized"]
    # Also project when this tile had no rounded violation. A different
    # sweep count based on a distant violation can change boundary pixels.
    d = project(reduced)
    # Recheck the actual saved products. Retract failed neighbourhoods,
    # including every contributing pixel of a new extreme, once locally.
    d = d.astype("f4")
    failed = audit(z,d,label,sensor,qa)
    qa[failed] |= FLAGS["rollback"]
    d[failed] = 0.
    # The pass is fixed, even for tiles with no failures. Round-trip the
    # saved representation so 8-bit and floating decisions agree on ties.
    d = project(d.astype("f8")).astype("f4")
    qa &= np.uint32(0xffffffff ^ AUDIT_FLAGS)
    # Check the saved v3 representation *after* rollback. A rollback can
    # expose a previously hidden peak. Intersect all over-amplified windows,
    # limit their contributors and project only within the dependency radius.
    enhanced = np.zeros_like(d,bool) if protect_peaks else None
    audit(z,d,label,sensor,qa,enhanced)
    if enhanced is not None:
        limited = enhanced & (np.abs(d)>PROTECTED_OFFSET)
        if limited.any():
            # Abrupt clipping at a profile boundary can create a new
            # extremum. Taper within the same image and illumination only.
            owner = label if light is None else np.where(label!=0,8*label+light,0)
            taper = np.abs(profiles.spread(owner,np.sign(d).astype("f8"),enhanced,guard,radius=PEAK_TAPER))
            cap = AMPLITUDE-(AMPLITUDE-PROTECTED_OFFSET)*taper
            take = (taper>0)&(np.abs(d)>cap)
            d[take] = np.copysign(cap[take],d[take])
            qa[take] |= FLAGS["limited"]
            qa[limited] |= PEAK_LIMITED
            d = project(d.astype("f8"),base.distance(take)<=PROJECT_RADIUS).astype("f4")
            qa &= np.uint32(0xffffffff ^ AUDIT_FLAGS)
            audit(z,d,label,sensor,qa)
    qa[((qa&(FLAGS["limited"]|FLAGS["crest"]|FLAGS["quantized"]|FLAGS["rollback"]))!=0)&(d==0)] |= FLAGS["reverted"]
    if (np.any(d[guard!=0]) or np.any(d[label==0]) or np.any(~np.isfinite(d))
            or np.any(np.abs(d)>AMPLITUDE+1e-5) or np.any(qa[label==0])):
        raise ValueError("局部亮度调整超出保护边界或幅度限制，请检查来源与光照图")
    return d,qa


AUDIT_FLAGS = sum(FLAGS[k] for k in ("new_peak","round_turn","existing_peak","conflict","seam_check","increased"))


def audit(z,d,label,sensor,qa,enhanced=None):
    """Flag signs of new features separately from amplification of old ones.

    Check all valid starts out to twice the fitted profile width. A flag is
    not evidence that a physical feature is false. Failures that remain
    after one bounded fallback are exposed rather than hidden by averages.
    """
    bad = np.zeros(d.size,bool)
    raw = z.ravel()
    adjusted = (raw+d.ravel()).astype("f4")
    for p,q,up,down in links(z,d,label,sensor):
        change = d.ravel()[p]-d.ravel()[q]
        fail = (change>up+1e-5)|(change< -down-1e-5)
        for end in (p[fail],q[fail]):
            bad[end] = True
            qa.ravel()[end] |= FLAGS["conflict"]
    for p,q,_ in base.neighbours(label):
        a,b = raw[p],raw[q]
        u,v = adjusted[p],adjusted[q]
        increase = np.abs(u-v)>np.abs(a-b)+.01
        rounded = np.abs(np.rint(u)-np.rint(v))>np.abs(np.rint(a)-np.rint(b))
        cross = sensor[label.ravel()[p]]!=sensor[label.ravel()[q]]
        for end in (p,q):
            bad[end[increase|rounded]] = True
            qa.ravel()[end[increase&cross]] |= FLAGS["increased"]
            qa.ravel()[end[increase|rounded]] |= FLAGS["seam_check"]
    for rounded in (False,True):
        for start,_,k,step,_,_,growth in peaks(z,d,label,PARAMETERS["review_px"],rounded,(2.,2.)):
            centre = start+(k//2)*step
            qa.ravel()[centre[growth]] |= FLAGS["existing_peak"]
            qa.ravel()[centre[~growth]] |= FLAGS["round_turn" if rounded else "new_peak"]
            for mask,which in ((bad,~growth),(enhanced,growth)):
                if mask is None:
                    continue
                centres = start[which]
                for i in range(0,len(centres),1024):
                    mask.ravel()[centres[i:i+1024,None]+np.arange(-k,2*k)*step] = True
    return bad.reshape(d.shape)&(d!=0)



def compute(layers,outer,core,sensor,*,protect_peaks=False):
    z,_,source,guard,light,ok = profiles.read_window(layers,outer,sensor,direct=True)
    d,qa = apply(z,source,guard,sensor,light,protect_peaks=protect_peaks)
    stats = profiles.diagnostic(z,None,d,source,sensor,light,qa,core)
    return dict(product=np.clip(z+d,0.,255.),tone_shift=d,tone_review=qa),ok,stats


def generate(req,inputs,files,edge,reuse,op):
    return profiles.generate(req,inputs,files,edge,reuse,op,direct=engine(req["options"]))

