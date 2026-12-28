"""Local geometric support and robust estimators shared by DEM workers.

All positions and translations are body-fixed metres. A sample derived from a
camera model estimates sensitivity only, never an external accuracy check.
"""
from collections import deque

import numpy as np


def independent_pairs(edges):
    """Maximum number of observation-disjoint pairs in a general graph.

    Search for augmenting paths and contract odd cycles (Edmonds). A shared
    observation still counts once if more than one product/CCD represents it.
    """
    index={}
    graph=[]
    for a,b in edges:
        if a==b:
            continue
        for node in (a,b):
            if node not in index:
                index[node]=len(graph)
                graph.append(set())
        i,j=index[a],index[b]
        graph[i].add(j)
        graph[j].add(i)
    n=len(graph)
    mate=[-1]*n

    def augment(root):
        base=list(range(n))
        previous=[-1]*n
        queue=deque([root])
        reached={root}

        def ancestors(v):
            while True:
                v=base[v]
                yield v
                if mate[v]<0:
                    break
                v=previous[mate[v]]

        def mark(v,other,common):
            while base[v]!=common:
                cycle.update((base[v],base[mate[v]]))
                previous[v]=other
                other=mate[v]
                v=previous[other]

        while queue:
            u=queue.popleft()
            for v in graph[u]:
                if base[u]==base[v] or mate[u]==v:
                    continue
                if v==root or (mate[v]!=-1 and previous[mate[v]]!=-1):
                    path=set(ancestors(u))
                    ancestor=next(a for a in ancestors(v) if a in path)
                    cycle=set()
                    mark(u,v,ancestor)
                    mark(v,u,ancestor)
                    for w in range(n):
                        if base[w] in cycle:
                            base[w]=ancestor
                            if w not in reached:
                                reached.add(w)
                                queue.append(w)
                elif previous[v]<0:
                    previous[v]=u
                    if mate[v]<0:
                        while v!=-1:
                            a=previous[v]
                            nxt=mate[a]
                            mate[a]=v
                            mate[v]=a
                            v=nxt
                        return True
                    reached.add(mate[v])
                    queue.append(mate[v])
        return False

    return sum(augment(i) for i in range(n) if mate[i]<0)


def support_counts(contributors,edges,cache):
    """Count distinct observation edges, incident vertices and disjoint edges."""
    if not edges or len(edges)!=len(contributors):
        raise ValueError("像对与来源掩膜数量不符")
    signature=np.packbits(contributors,axis=0,bitorder="little")
    shape=signature.shape[1:]
    flat=signature.reshape(len(signature),-1).T.copy()
    # One sparse lookup per distinct combination and tile, not one graph per cell.
    codes=flat.view(np.dtype((np.void,flat.shape[1]))).reshape(-1)
    unique,inv=np.unique(codes,return_inverse=True)
    lookup=np.empty((len(unique),3),dtype=np.uint16)
    for j,code in enumerate(unique):
        s=code.tobytes()
        values=cache.get(s)
        if values is None:
            keep=np.unpackbits(np.frombuffer(s,dtype=np.uint8),bitorder="little")[:len(edges)]
            pairs={tuple(sorted(edge)) for edge,active in zip(edges,keep) if active}
            nodes={p for pair in pairs for p in pair}
            values=(len(pairs),len(nodes),independent_pairs(pairs))
            if len(cache)<32768:
                cache[s]=values
        lookup[j]=values
    return lookup[inv.reshape(-1)].T.reshape(3,*shape)


def measurement(points,centres,jacobian,sigma_px=1.,position_m=0.):
    """Propagate per-axis pixel scatter and per-camera translation uncertainty.

    The two rays and two local 2 x 3 Jacobians refer to the same ground sample.
    Independent, isotropic per-camera errors are an explicit scenario. Unknown
    attitude/control systematics are not estimated by the image residuals.
    """
    n=len(points)
    if points.shape!=(n,3) or centres.shape!=(n,2,3) or jacobian.shape!=(n,2,2,3):
        raise ValueError("相机采样坐标或雅可比不完整")
    if sigma_px<=0 or position_m<0 or not np.isfinite([sigma_px,position_m]).all():
        raise ValueError("像点标准差须大于零，相机位置标准差不能为负")
    rays=centres-points[:,None,:]
    with np.errstate(invalid="ignore",divide="ignore"):
        rays/=np.linalg.norm(rays,axis=2,keepdims=True)
        radial=points/np.linalg.norm(points,axis=1,keepdims=True)
    angles=np.degrees(np.arctan2(np.linalg.norm(np.cross(rays[:,0],rays[:,1]),axis=1),
                                 np.sum(rays[:,0]*rays[:,1],axis=1)))
    sigma=np.full(n,np.nan)
    good=np.isfinite(angles)&(angles>1e-6)&(angles<179.999999)&np.isfinite(jacobian).all(axis=(1,2,3))
    if good.any():
        j=jacobian[good]
        jt=j.swapaxes(-1,-2)
        covariance=sigma_px**2*np.eye(2)+position_m**2*(j@jt)
        normal=(jt@np.linalg.solve(covariance,j)).sum(axis=1)
        eigen=np.linalg.eigvalsh(normal)
        use=eigen[:,0]>np.maximum(1e-18,eigen[:,2]*1e-11)
        if use.any():
            v=radial[good][use]
            proj=np.linalg.solve(normal[use],v[...,None])[...,0]
            sigma[np.flatnonzero(good)[use]]=np.sqrt(np.maximum((v*proj).sum(axis=1),0))
    return angles,sigma


def xyz(grid,rows,cols,height):
    """Pixel centre -> lunar body-fixed point, inverse of production_raster.point_cells."""
    radius=grid["radius_m"]
    res=grid["resolution_m"]
    x=grid["extent"][0]+(np.asarray(cols)+.5)*res
    y=grid["extent"][3]-(np.asarray(rows)+.5)*res
    if grid["name"]=="Moon_Equidistant_Cylindrical":
        lon0,lat0=np.radians(grid["center_lonlat"])
        lon=lon0+x/(radius*np.cos(lat0))
        lat=y/radius
    else:
        pole=1 if grid["name"]=="Moon_North_Polar" else -1
        lon=np.arctan2(x,-pole*y)
        lat=pole*(np.pi/2-2*np.arctan2(np.hypot(x,y),2*radius))
    c=np.cos(lat)
    return np.stack([c*np.cos(lon),c*np.sin(lon),np.sin(lat)],axis=-1)*(radius+np.asarray(height))[...,None]


def camera_field(cameras,images,translations,points,pixel_sigma,position_sigma):
    """Differentiate the push-broom projection at real terrain samples.

    A translated camera projects P-t through the base model. Its centre is
    C+t. Embedded corrections get zero t. Conditions and round trips are checked
    prior to assigning a value to the local field.
    """
    n=len(points)
    deriv=np.full((n,2,2,3),np.nan)
    centres=np.full((n,2,3),np.nan)
    for i,(image,offset) in enumerate(zip(images,translations,strict=True)):
        local=points-np.asarray(offset)
        idx=np.full(n,i)
        d=cameras.evaluate("D",idx,local,step=.5)
        valid=np.isfinite(d).all(axis=1)&(d[:,0]>=-.5)&(d[:,1]>=-.5)
        valid&=(d[:,0]<image["samples"]-.5)&(d[:,1]<image["lines"]-.5)
        if not valid.any():
            continue
        rr=cameras.evaluate("R",idx[valid],d[valid,:2])
        origin=rr[:,:3]+offset
        line=points[valid]-origin
        rt=np.linalg.norm(np.cross(line,rr[:,3:]),axis=1)
        ok=(rt<=2.)&((line*rr[:,3:]).sum(axis=1)>0)&(np.abs(np.linalg.norm(rr[:,3:],axis=1)-1)<1e-6)
        hits=np.flatnonzero(valid)[ok]
        centres[hits,i]=origin[ok]
        deriv[hits,i]=d[hits,2:].reshape(-1,3,2).transpose(0,2,1)
    return measurement(points,centres,deriv,pixel_sigma,position_sigma)


def difference_stats(residual):
    if not len(residual):
        return None
    residual=np.asarray(residual,dtype=float)
    med=float(np.median(residual))
    return dict(n=len(residual),bias=float(residual.mean()),median=med,
                nmad=float(np.median(np.abs(residual-med))*1.4826),
                rmse=float(np.sqrt(np.mean(residual**2))),
                mae=float(np.mean(np.abs(residual))),p90=float(np.percentile(np.abs(residual),90)))


def registration(delta,gx,gy,blocks,resolution,max_bias,apply):
    """Robust relative shift diagnostics in map metres, not camera adjustment.

    Fit moving - fixed = b - gx*dx - gy*dy. This fit never moves a camera.
    The optional point branch separately evaluates measured re-binned samples.
    An optional height correction must improve a
    spatially separate internal comparison. This is not an accuracy holdout.
    """
    use=np.isfinite(delta)&np.isfinite(gx)&np.isfinite(gy)
    z=np.asarray(delta,dtype=float)[use]
    block=blocks[use]
    test=block%5==0
    train=~test
    result=dict(samples=len(z),fit=int(train.sum()),check=int(test.sum()),
                common=difference_stats(z),correction_m=0.,status="no_support",
                dx_m=None,dy_m=None,offset_m=None)
    if train.sum()<48 or test.sum()<12 or len(np.unique(block[train]))<4 or len(np.unique(block[test]))<2:
        return result
    A=np.stack([np.ones(len(z)),-gx[use],-gy[use]],axis=1)
    y,X=z[train],A[train]
    trend=float(np.median(y))
    result["offset_m"]=trend
    flat=float(np.percentile(np.linalg.norm(X[:,1:],axis=1),95))<1e-5
    w=np.ones(len(y))
    for _ in range(10):
        root=np.sqrt(w)
        params,_,rank,s=np.linalg.lstsq(X*root[:,None],y*root,rcond=1e-7)
        if rank<3 or s[-1]<s[0]/1000:
            result["horizontal"]="flat" if flat else "degenerate"
            break
        residual=y-X@params
        mad=max(1e-5,1.4826*np.median(np.abs(residual-np.median(residual))))
        w=np.minimum(1.,1.345*mad/np.maximum(1e-12,np.abs(residual)))
    else:
        result.update(horizontal="estimated",dx_m=float(params[1]),dy_m=float(params[2]),
                      plane_bias_m=float(params[0]),condition=float(s[0]/s[-1]),
                      full_model_check=difference_stats(z[test]-A[test]@params))
    before=difference_stats(z[test])
    after=difference_stats(z[test]-trend)
    result.update(before=before,after_vertical=after)
    if result["horizontal"]=="degenerate":
        result["status"]="rank_deficient"
    elif result["dx_m"] is not None and np.hypot(result["dx_m"],result["dy_m"])>.5*resolution:
        result["status"]="horizontal_review"
    elif abs(trend)>max_bias:
        result["status"]="large_bias"
    elif (after["mae"]+1e-6>=before["mae"] or after["p90"]>before["p90"]+1e-6 or
          abs(after["median"])>=abs(before["median"])):
        result["status"]="no_improvement"
    else:
        result["status"]="adjusted" if apply else "reported"
        if apply:
            result["correction_m"]=-trend
    return result


def weighted_median(values,weights):
    order=np.argsort(values,axis=0,kind="stable")
    ranked=np.take_along_axis(weights,order,axis=0)
    half=.5*ranked.sum(axis=0)
    k=np.argmax(np.cumsum(ranked,axis=0)>=half,axis=0)
    indices=np.take_along_axis(order,k[None],axis=0)
    return np.take_along_axis(values,indices,axis=0)[0]


def cap_incident(weights,edges):
    """The sum incident to one exposure cannot exceed its largest raw weight."""
    index={}
    for i,edge in enumerate(edges):
        for v in set(edge):
            index.setdefault(v,[]).append(i)
    scale=np.ones_like(weights)
    for ids in index.values():
        if len(ids)<2:
            continue
        group=weights[ids]
        total=group.sum(axis=0)
        cap=group.max(axis=0)/np.maximum(total,1.e-30)
        for i in ids:
            np.minimum(scale[i],cap,out=scale[i])
    return weights*scale


def _spread(z,ok):
    hi=np.max(np.where(ok,z,-np.inf),axis=0)
    lo=np.min(np.where(ok,z,np.inf),axis=0)
    return np.where(ok.sum(axis=0)>1,hi-lo,np.nan)


def within_sensor(values,initial,edges,threshold,cache):
    """Reject unresolvable conflicts. Only an exposure-disjoint majority may
    overrule a discrepant observation inside a sensor."""
    valid=initial>0
    count=valid.sum(axis=0)
    conflict=_spread(values,valid)>threshold
    keep=valid.copy()
    resolved=np.zeros(conflict.shape,bool)
    if len(edges)>=3 and conflict.any():
        z=np.where(valid,values,np.inf)
        rank=np.maximum(0,(count-1)//2)
        centre=np.take_along_axis(np.sort(z,axis=0),rank[None],axis=0)[0]
        agree=(np.abs(values-centre)<=threshold/2)&valid
        votes=support_counts(agree,edges,cache)
        other=support_counts(valid&~agree,edges,cache)
        # Many pairs sharing one exposure must not break a tie between
        # equally well supported surfaces. Products from the same observation
        # do not get a second vote, even if both NAC detectors were retained.
        resolved=conflict&(votes[0]>other[0])&(votes[2]>=2)&(votes[2]>other[2])
        keep&=(~conflict|(resolved&agree))
    else:
        keep&=~conflict
    base=cap_incident(initial*keep,edges)
    z=np.where(keep,values,0.)
    w=base
    if len(edges)>2:
        median=weighted_median(z,base)
        mad=weighted_median(np.abs(z-median),base)
        # A two-observation cell has no majority. Keep its quality weights.
        delta=np.where(keep.sum(axis=0)>2,np.maximum(1e-3,1.345*1.4826*mad),np.inf)
        for _ in range(4):
            u=np.minimum(1.,delta/np.maximum(1e-9,np.abs(z-median)))
            w=base*u
            median=(w*z).sum(axis=0)/np.maximum(1e-30,w.sum(axis=0))
    total=w.sum(axis=0)
    fused=np.where(total>0,(w*z).sum(axis=0)/np.maximum(total,1e-30),np.nan)
    return dict(height=fused,weights=w,conflict=conflict&~resolved,resolved=resolved)


def combine(values,quality,sigma,angle,edges,sensors,limit,res,cache,*,local=None):
    """Fuse inside each sensor, then across agreeing sensors. Count actual votes."""
    known=np.isfinite(sigma)&(sigma>0)
    scenario=np.where(known,np.maximum(sigma,.05*res),max(limit,3*res))
    initial=np.where(np.isfinite(values)&np.isfinite(quality)&(quality>0),quality/(scenario**2),0.)
    weights=np.zeros_like(initial)
    source=np.zeros(values.shape[1:],dtype="u1")
    risk=np.zeros_like(source)
    result={}
    for sensor,flag in (("nac",1),("shadowcam",2)):
        idx=[j for j,v in enumerate(sensors) if v==sensor]
        if not idx:
            continue
        part=within_sensor(values[idx],initial[idx],[edges[j] for j in idx],limit,cache.setdefault(sensor,{}))
        result[sensor]=part["height"]
        source[np.isfinite(part["height"])]|=flag
        risk[part["conflict"]]|=flag
        risk[part["resolved"]]|=8
        weights[idx]=part["weights"]
    diagnostics=None
    if len(result)==2:
        diff=result["nac"]-result["shadowcam"]
        conflict=np.abs(diff)>limit
        risk[conflict]|=4
        if local is not None:
            if __package__:
                from . import terrain_weighting
            else:
                import terrain_weighting
            diagnostics=terrain_weighting.adjust(values,weights,result,edges,sensors,limit,conflict,risk,local)
        weights[:,conflict]=0.
        source[conflict]=0
        result["difference"]=diff
    total=weights.sum(axis=0)
    weights/=np.maximum(total,1.e-30)
    accepted=weights>0
    any_ok=accepted.any(axis=0)
    z=np.where(accepted,values,0.)
    mean=(weights*z).sum(axis=0)
    # Retain correlation rather than reporting spuriously small sqrt(1/n)
    # error bars. This is a scenario plus between-pair spread, not a measured
    # height variance or an assertion of independence.
    spread=(weights*(z-mean)**2).sum(axis=0)
    scale=np.sqrt((weights*scenario**2).sum(axis=0)+spread)
    scale[~any_ok|np.any(accepted&~known,axis=0)]=np.nan
    ang=(weights*np.where(accepted,angle,0.)).sum(axis=0)
    counts=support_counts(accepted,edges,cache.setdefault("all",{}))
    direct_candidate=initial>0
    if diagnostics is not None:
        indices=[j for j,sensor in enumerate(sensors) if sensor=="nac"]
        diagnostics["nac_share"]=np.where(any_ok,weights[indices].sum(axis=0),np.nan)
    return dict(diagnostics=diagnostics,height=np.where(any_ok,mean,np.nan),weights=weights,sources=source,flags=risk,
                counts=counts,sigma=scale,angle=np.where(any_ok,ang,np.nan),by_sensor=result,
                spread=_spread(values,direct_candidate),candidate_count=direct_candidate.sum(axis=0))

