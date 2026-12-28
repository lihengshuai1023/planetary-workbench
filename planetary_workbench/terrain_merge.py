"""Windowed DEM registration, per-sensor fusion and explicit hole provenance."""
import math
import tempfile

import numpy as np
from osgeo import gdal
from scipy import ndimage as ndi

if __package__:
    from . import production_raster as geo,terrain_model as model,terrain_raster as tr,terrain_weighting as weighting
else:
    import production_raster as geo
    import terrain_model as model
    import terrain_raster as tr
    import terrain_weighting as weighting

SOURCE={"missing":0,"nac":1,"shadowcam":2,"both":3,"interpolation":4,"lola":5}
RISK={"nac_conflict":1,"shadowcam_conflict":2,"cross_conflict":4,"outlier":8,
      "shared":16,"unknown_model":32,"no_direct":64,"review":128}


def read(ds,window):
    values,valid=geo.pixels(ds,window)
    return np.where(valid,values,np.nan).astype(float)


def read_layer(info,role,window):
    # Do not keep 128 x 9 GDAL descriptors open.
    ds=gdal.OpenEx(info["files"][role],gdal.OF_RASTER|gdal.OF_READONLY,allowed_drivers=["GTiff"])
    return read(ds,window)


def sampling(ds,grid,step,blur=0.):
    """Sparse common lattice with same-scale adjacent samples and spatial blocks."""
    shape=(math.ceil(grid["height"]/step),math.ceil(grid["width"]/step))
    samples=np.full((3,*shape),np.nan)
    spacing=grid["resolution_m"]
    halo=1+math.ceil(blur*4)
    for (x,y,w,h),window,core in tr.tiles(grid,edge=512,margin=halo):
        z=read(ds,window)
        good=np.isfinite(z)
        if blur>0:
            f=ndi.gaussian_filter(good.astype(float),blur,mode="constant")
            m=ndi.gaussian_filter(np.where(good,z,0.),blur,mode="constant")
            z=np.where((f>.95)&good,m/np.maximum(f,1e-8),np.nan)
        rr=np.arange((-y)%step,h,step)+core[0].start
        cc=np.arange((-x)%step,w,step)+core[1].start
        rr=rr[(rr>0)&(rr<z.shape[0]-1)]
        cc=cc[(cc>0)&(cc<z.shape[1]-1)]
        if not len(rr) or not len(cc):
            continue
        r=(rr+window[1])//step
        c=(cc+window[0])//step
        i,j=np.ix_(rr,cc)
        values=np.stack([z[i,j],(z[i,j+1]-z[i,j-1])/(2*spacing),(z[i-1,j]-z[i+1,j])/(2*spacing)])
        samples[:,r[:,None],c[None,:]]=values
    return samples


def registrations(req,ref,work=None):
    opts,grid,groups=req["options"],req["grid"],req["groups"]
    res=grid["resolution_m"]
    # Bound the sample sets independently of output size. Bias corrections
    # are always direct to one anchor, never daisy-chained.
    step=max(1,math.ceil(math.sqrt(grid["height"]*grid["width"]/100_000)))
    while math.ceil(grid["height"]/step)*math.ceil(grid["width"]/step)>140_000:
        step+=1
    scale=1.
    if ref:
        src=geo.open_raster(req["reference"])
        scale=abs(src.GetGeoTransform()[1])*(1737400*math.pi/180 if src.GetSpatialRef().IsGeographic() else 1.)/res
    if scale>32:
        return [dict(id=g["id"],status="resolution",correction_m=0.,samples=0) for g in groups]
    blur=.5*math.sqrt(max(0,scale*scale-1.))
    if ref:
        fixed=sampling(ref,grid,step)
        anchor="lola"
    else:
        preferred=max(groups,key=lambda g:(g["pixels"],-g["number"]))
        fixed=sampling(tr.aligned(preferred["files"]["product"],grid),grid,step)
        anchor=preferred["id"]
    chunks=max(4,int(math.sqrt(np.prod(fixed.shape[1:]))//16))
    row,col=np.indices(fixed.shape[1:])
    blocks=(row//chunks)*7919+(col//chunks)*101
    rows=[]
    for i,g in enumerate(groups):
        if g["id"]==anchor:
            item=dict(status="anchor",correction_m=0.,samples=0)
        else:
            moving=sampling(tr.aligned(g["files"]["product"],grid),grid,step,blur)
            delta=moving[0]-fixed[0]
            keep=(np.isfinite(moving).all(axis=0)&np.isfinite(fixed).all(axis=0)&
                  (np.hypot(fixed[1],fixed[2])<1.)&(np.hypot(moving[1],moving[2])<1.))
            item=model.registration(delta[keep],fixed[1][keep],fixed[2][keep],blocks[keep],
                                    res,opts["max_bias_m"],opts["align"] in ("vertical","xyz"))
            if opts["align"]=="xyz":
                if not opts.get("point_fusion") or not work:
                    raise ValueError("水平平移必须使用有来源的真实点云")
                groups[i]=tr.point_module().test_shift(g,item,grid,fixed,moving,blocks,keep,step,blur,opts,work,sampling)
        rows.append(dict(item,id=g["id"],anchor=anchor,step_px=step,scale_ratio=scale))
    return rows


def interpolate(z,area,blocked,diameter,resolution,limit):
    """Fill only completely supported, small 4-connected interior holes.

    This routine is called with a halo larger than the physical maximum hole.
    A component truncated by the tile boundary is never filled. All support is
    measured on the original surface, including withheld rim locations.
    """
    output=np.full_like(z,np.nan,dtype=float)
    if diameter<=0:
        return output
    missing=area&~np.isfinite(z)
    labels,_=ndi.label(missing)
    ring=2
    for label,box in enumerate(ndi.find_objects(labels),1):
        sy,sx=box
        if (sy.start<ring or sx.start<ring or sy.stop+ring>z.shape[0] or sx.stop+ring>z.shape[1]
                or math.hypot(sy.stop-sy.start,sx.stop-sx.start)*resolution>diameter+1e-8):
            continue
        local=(slice(sy.start-ring,sy.stop+ring),slice(sx.start-ring,sx.stop+ring))
        hole=labels[local]==label
        boundary=ndi.binary_dilation(hole,np.ones((5,5),bool))&~hole
        if (blocked[local][hole|boundary].any() or not area[local][hole|boundary].all()
                or not np.isfinite(z[local][boundary]).all()):
            continue
        # Do not bridge an abrupt change in slope. Require complete, smooth
        # enclosing rings and a stable plane on a held-out subset of the rim.
        y,x=np.indices(hole.shape)
        design=np.stack([np.ones_like(x),x,y],axis=-1)
        heights=z[local][boundary]
        X=design[boundary]
        hold=(x[boundary]+2*y[boundary])%4==0
        if hold.sum()<2 or (~hold).sum()<8:
            continue
        coeff,_,rank,_=np.linalg.lstsq(X[~hold],heights[~hold],rcond=None)
        error=np.abs(X@coeff-heights)
        if (rank<3 or np.linalg.norm(coeff[1:])/resolution>1. or
                np.max(error)>min(limit*.5,resolution) or
                np.percentile(error[hold],90)>min(limit*.25,resolution*.25)):
            continue
        output[local][hole]=design[hole]@coeff
    return output


def sigma_summary(group,grid):
    """Exact median by counts. Model samples are piecewise constant (<=8192 cells)."""
    from collections import Counter
    counts=Counter()
    dem=tr.aligned(group["files"]["product"],grid)
    sigma=tr.aligned(group["files"]["sigma"],grid)
    for window,_,_ in tr.tiles(grid,edge=512):
        values=read(sigma,window)
        valid=np.isfinite(read(dem,window))&np.isfinite(values)&(values>0)
        levels,pixels=np.unique(values[valid],return_counts=True)
        counts.update(dict(zip(levels.tolist(),pixels.tolist())))
        if len(counts)>8192:
            return dict(id=group["id"],pixels=None,median_m=None)
    n=sum(counts.values())
    median=None
    if n:
        levels=sorted(counts)
        indices=np.searchsorted(np.cumsum([counts[v] for v in levels]),[(n-1)//2,n//2],side="right")
        median=.5*(levels[indices[0]]+levels[indices[1]])
    return dict(id=group["id"],pixels=n,median_m=median)


def calibration(req,registration):
    mode=req["options"].get("weighting")
    if not mode:
        return None
    grid=req["grid"]
    spacing=grid["resolution_m"]
    issues=weighting.registration_issues(registration,spacing,req["options"]["conflict_m"])
    summaries=[]
    for group in req["groups"]:
        if not {"mean-ray","mean-lr","scatter"}<=group["files"].keys():
            issues.append(dict(id=group["id"],reason="incomplete"))
        summary=sigma_summary(group,grid)
        if not summary["median_m"]:
            issues.append(dict(id=group["id"],reason="sigma"))
        summaries.append(summary)
    prior=req.get("nac_prior",.5 if mode=="local" else None)
    if type(prior) not in (int,float) or not .01<=prior<=.99 or (mode=="local" and prior!=.5):
        raise ValueError("传感器权重先验无效，请重新核对调参记录")
    return dict(mode=mode,prior=prior,spacing=spacing,version=weighting.VERSION,
                enabled=not issues,issues=issues,models=summaries,
                decisions=weighting.DECISIONS,reasons=weighting.REASONS,
                counts=dict.fromkeys(weighting.DECISIONS,0))


def source_weights(groups,corrections,window,core,edge,calibration=None):
    scores,risks,weakly=[],[],[]
    vals,qualities,sigmas,angles,counts,flags=[],[],[],[],[],[]
    for g,fit in zip(groups,corrections,strict=True):
        h=read_layer(g,"product",window)
        support=np.isfinite(h)
        # The one-cell outer frame is invalid, distance saturates inside
        # the tile halo. It cannot create artificial seams at internal edges.
        dist=ndi.distance_transform_edt(np.pad(support,1))[1:-1,1:-1]
        factor=np.minimum(1.,dist/edge)
        vals.append(h[core]+fit["correction_m"])
        qualities.append((read_layer(g,"quality",window)*factor)[core])
        sigmas.append(read_layer(g,"sigma",window)[core].copy())
        angles.append(read_layer(g,"angle",window)[core].copy())
        counts.append(np.nan_to_num(read_layer(g,"accepted",window)[core]))
        flags.append(np.nan_to_num(read_layer(g,"risks",window)[core]).astype("u4"))
        if calibration and calibration["enabled"]:
            i=len(vals)-1
            extra=[read_layer(g,k,window)[core] for k in ("mean-ray","mean-lr","scatter")]
            score,reasons,weak=weighting.evidence(
                h,core,qualities[i],sigmas[i],angles[i],calibration["models"][i]["median_m"],
                dist[core],counts[i],*extra,flags[i],tr.FLAGS,calibration["spacing"])
            scores.append(score)
            risks.append(reasons)
            weakly.append(weak)
    result=tuple(map(np.stack,[vals,qualities,sigmas,angles,counts,flags]))
    if calibration:
        local=dict(calibration)
        if scores:
            local.update(score=np.stack(scores),reasons=np.stack(risks),weak=np.stack(weakly))
        return (*result,local)
    return result


def weight_map(groups,grid,run,name="pair-weights.tif",kind="pair_weights"):
    count=kind in ("cloud_counts","cloud_origins")
    ds=gdal.GetDriverByName("GTiff").Create(name,grid["width"],grid["height"],
        len(groups),gdal.GDT_UInt32 if count else gdal.GDT_Float32,options=[*geo.OPTIONS,"INTERLEAVE=BAND"])
    ds.SetGeoTransform(geo.geotransform(grid))
    ds.SetProjection(grid["wkt"])
    ds.SetMetadata(dict(WORKBENCH_PRODUCT=kind,WORKBENCH_RUN=run))
    for i,g in enumerate(groups,1):
        band=ds.GetRasterBand(i)
        band.SetDescription(g["id"])
        band.SetNoDataValue(4294967295 if count else geo.NODATA)
        if kind=="cloud_heights":
            band.SetUnitType("m")
    if kind=="cloud_heights":
        ds.SetMetadataItem("HEIGHT_REFERENCE","sphere_1737400")
    return ds


def layers_for(groups,grid,run,weighted=False):
    specs=[("stereo","stereo-DEM","dem","m"),("angle","intersection-angle","angle","degree"),
           ("sigma","model-sigma","model_sigma","m"),("spread","height-range","height_range","m"),
           ("valid_pairs","pair-count","pair_count",""),("observations","observation-count","observation_count",""),
           ("disjoint","disjoint-count","disjoint_count",""),("possible","candidate-count","candidate_count",""),
           ("points","support-points","point_count",""),("support","stereo-source","source",""),
           ("risks","fusion-risks","risk_bits","")]
    sensors=sorted({g["sensor"] for g in groups})
    for sensor in sensors:
        specs.append((sensor,sensor+"-DEM","dem","m"))
    if len(sensors)==2:
        specs.append(("difference","NAC-minus-ShadowCam","difference","m"))
    if weighted:
        specs.extend(weighting.SPECS)
    layers={}
    files=[["pair-weights.tif","weights"]]
    for role,stem,kind,unit in specs:
        name=stem+".tif"
        layers[role]=tr.layer(name,grid,kind,run,gdal.GDT_Float32 if unit else gdal.GDT_UInt32,unit)
        if role=="candidate":
            layers[role].SetMetadataItem("HEIGHT_REFERENCE","sphere_1737400")
            layers[role].SetMetadataItem("USAGE","review_only")
        files.append([name,role])
    return layers,files


def check_group_alignment(groups,registration,*,bias_limit=None):
    if len({g.get("camera_id") for g in groups})<=1:
        return
    for group,fit in zip(groups,registration,strict=True):
        if fit["status"]=="anchor":
            continue
        if fit["status"] not in ("reported","adjusted","adjusted_xyz","no_improvement") or fit.get("horizontal")!="estimated":
            raise ValueError(f"运行 {group['source_run'][:8]} 第 {group['source_number']} 对与共同基准缺少可靠配准或偏移过大"
                             f"（{fit['status']}）。请核对重叠、坡向分布与相机解，或改选同版像对。")
        # Check actual retained heights, including when no correction was
        # applied. The training offset can be small while a held-out sector
        # is displaced. Local weighting must not mask a camera disagreement.
        if bias_limit is not None:
            applied=fit["status"]
            stats=fit["after_xyz" if applied=="adjusted_xyz" else "after_vertical" if applied=="adjusted" else "before"]
            residual=fit["plane_bias_m" if applied=="adjusted_xyz" else "offset_m"]+fit["correction_m"]
            if not max(abs(stats["median"]),abs(residual))<=bias_limit:
                raise ValueError(f"运行 {group['source_run'][:8]} 第 {group['source_number']} 对跨组配准未通过。"
                                 f"实际采用后，拟合区残差 {residual:.3f} m，留出区高差中位数 {stats['median']:.3f} m，"
                                 f"限值 {bias_limit:g} m。请核对高程基准和对应相机解，或改选同组像对。")


class GroupStats:
    """Contributions retained after fusion, on each source's original core."""
    def __init__(self,req,edges):
        self.rows=[]
        for i,scope in enumerate(req.get("group_scopes",())):
            indices=[j for j,g in enumerate(req["groups"]) if g["source_run"]==scope["run"]]
            if not indices:
                raise ValueError("缺少跨组统计的原始像对")
            grid=scope["grid"]
            mask=None if grid==req["grid"] else geo.area_mask(grid,f"group-area-{i}.tif")
            self.rows.append((scope,mask,indices,[edges[j] for j in indices],{},
                              np.zeros((2,len(indices)+1),dtype="i8")))

    def update(self,x,y,area,current):
        h,w=area.shape
        for scope,mask,indices,edges,cache,hist in self.rows:
            dx,dy=scope["offset"]
            if mask is None:
                inside=area
            else:
                left,top=max(dx,x),max(dy,y)
                right,bottom=min(x+w,dx+mask.RasterXSize),min(y+h,dy+mask.RasterYSize)
                if left>=right or top>=bottom:
                    continue
                inside=np.zeros_like(area)
                inside[top-y:bottom-y,left-x:right-x]=mask.ReadAsArray(left-dx,top-dy,right-left,bottom-top)>0
                if (inside&~area).any():
                    raise ValueError("跨组统计范围超出核心并集，请检查分区边界")
            selected=current[indices][:,inside]
            n=selected.shape[1]
            if not n:
                continue
            if not selected.any() or len(indices)==1:
                hits=int(selected.sum())
                hist[:,0]+=n-hits
                hist[:,1]+=hits
            else:
                pairs,_,disjoint=model.support_counts(selected,edges,cache)
                hist[0]+=np.bincount(pairs,minlength=hist.shape[1])
                hist[1]+=np.bincount(disjoint,minlength=hist.shape[1])

    def report(self):
        return {scope["run"]:dict(area_pixels=int(hist[0].sum()),pairs=hist[0].tolist(),disjoint=hist[1].tolist())
                for scope,_,_,_,_,hist in self.rows}


def stereo(req,mask,ref,work=None):
    if req["options"].get("point_fusion") and work is None:
        with tempfile.TemporaryDirectory(dir=".",prefix="projected-points-") as tmp:
            return stereo(dict(req,groups=list(req["groups"])),mask,ref,work=tmp)
    groups,grid,run=req["groups"],req["grid"],req["run_id"]
    opts=req["options"]
    edges=[tuple((p["sensor"],v) for v in p["observations"]) for p in groups]
    sensors=[p["sensor"] for p in groups]
    group_stats=GroupStats(req,edges)
    registration=registrations(req,ref,work) if work else registrations(req,ref)
    check_group_alignment(groups,registration,bias_limit=min(opts["max_bias_m"],opts["conflict_m"]))
    for g in groups:
        for path in g["files"].values():
            if path.endswith(".tif"):
                tr.aligned(path,grid)
    calibration_info=calibration(req,registration)
    if calibration_info and len(set(sensors))!=2:
        raise ValueError("局部跨源调权需要同时选择 NAC 与 ShadowCam 同源像对")
    layers,files=layers_for(groups,grid,run,bool(calibration_info))
    weights=weight_map(groups,grid,run)
    projections={}
    counted=0
    if work and opts["align"]=="xyz":
        # Identity stencils are evidence too. The layer set must stay stable
        # if a later rematch starts or stops accepting a fitted XY correction.
        for role in ("cloud_heights","cloud_counts","cloud_origins"):
            file=role+".tif"
            projections[role]=weight_map(groups,grid,run,file,role)
            files.append([file,role])
    hist=np.zeros((3,2*len(groups)+1),dtype="i8")
    hits=np.zeros(len(groups),dtype="i8")
    contribution=np.zeros(len(groups))
    flags=dict.fromkeys(RISK,0)
    direct=0
    unresolved=0
    distinct=0
    cache={}
    edge=opts["edge_pixels"]
    size=min(384,max(64,int(math.sqrt(1_500_000/len(groups)))))
    halo=max(edge,2) if calibration_info else edge
    for (x,y,w,h),window,core in tr.tiles(grid,edge=size,margin=halo):
        z,q,s,a,n,r,*more=source_weights(groups,registration,window,core,edge,calibration_info)
        area=mask.ReadAsArray(x,y,w,h)>0
        q[:,~area]=0
        combined=model.combine(z,q,s,a,edges,sensors,opts["conflict_m"],grid["resolution_m"],cache,local=more[0] if more else None)
        normalized=combined["weights"]
        valid=np.isfinite(combined["height"])
        current=normalized>0
        group_stats.update(x,y,area,current)
        if not np.allclose(normalized.sum(axis=0),valid.astype(float),atol=1e-6):
            raise ValueError("像对相对贡献回算不一致，未保留融合结果")
        points=(n*current).sum(axis=0)
        if work:
            if np.any(valid&(points<1)) or np.any(points>=np.iinfo("u4").max):
                raise ValueError("逐点融合出现无支撑格或累计点数溢出，请检查点云来源")
            counted+=int(points.sum())
        pair_counts=combined["counts"]
        risk=combined["flags"]
        risk[(pair_counts[1]<2*pair_counts[0])&valid]|=16
        risk[valid&~np.isfinite(combined["sigma"])]|=32
        risk[valid&(points==0)]|=64
        risk[((r&(tr.FLAGS["isolated_spike"]|tr.FLAGS["dispersion"])>0)&current).any(axis=0)]|=128
        for key,bit in RISK.items():
            flags[key]+=int(np.sum((risk&bit>0)&area))
        direct+=int(np.sum((points>0)&area))
        unresolved+=int(np.sum((risk&7>0)&~valid&area))
        distinct+=int(np.sum(valid&(pair_counts[2]>1)))
        for i,values in enumerate(pair_counts):
            hist[i]+=np.bincount(values[area],minlength=hist.shape[1])
        for i,weight in enumerate(normalized,1):
            contribution[i-1]+=weight.sum()
            hits[i-1]+=int((weight>0).sum())
            weights.GetRasterBand(i).WriteArray(np.where(area,weight,geo.NODATA).astype("f4"),x,y)
            if projections:
                screened=area&np.isfinite(z[i-1])
                tr.write_band(projections["cloud_heights"],i,x,y,z[i-1],screened)
                tr.write_band(projections["cloud_counts"],i,x,y,n[i-1],screened)
                if "cloud_origins" in projections:
                    # Row-major 3 x 3 neighbourhood around each destination.
                    # An unshifted observation contributes from its centre.
                    offsets=read_layer(groups[i-1],"origins",(x,y,w,h)) if registration[i-1].get("move_m") else 16
                    tr.write_band(projections["cloud_origins"],i,x,y,offsets,screened)
        arrays=dict(stereo=combined["height"],angle=combined["angle"],sigma=combined["sigma"],
                    spread=combined["spread"],valid_pairs=pair_counts[0],observations=pair_counts[1],
                    disjoint=pair_counts[2],possible=combined["candidate_count"],points=points,
                    support=combined["sources"],risks=risk,**combined["by_sensor"])
        if calibration_info:
            diagnostics=combined["diagnostics"]
            arrays.update(diagnostics)
            for key,code in weighting.DECISIONS.items():
                calibration_info["counts"][key]+=int(((diagnostics["decision"]==code)&area).sum())
            if (np.isfinite(diagnostics["candidate"])&(valid|((risk&4)==0))).any():
                raise ValueError("冲突候选与正式高程重叠，请重新核查")
        for role,v in arrays.items():
            tr.write(layers[role],x,y,v,area)
    for name in list(layers):
        layers.pop(name).FlushCache()
    weights.FlushCache()
    weights=None
    projections.clear()
    stats=tr.stats_for("stereo-DEM.tif",grid,mask,allow_empty=True)
    if goal:=req.get("support_goal"):
        counts="disjoint-count.tif" if goal["basis"]=="disjoint" else "pair-count.tif"
        stats["support_gap"]=geo.support_gap(req,mask,tr.aligned(counts,grid))
    if any(sum(v)!=stats["area_pixels"] or sum(v[1:])!=stats["valid_pixels"] for v in hist):
        raise ValueError("立体覆盖统计与回读 DEM 不符")
    by_sensor={}
    for sensor in set(sensors):
        by_sensor[sensor]=tr.stats_for(sensor+"-DEM.tif",grid,mask,allow_empty=True)
    votes=[dict(id=g["id"],number=g["number"],band=i+1,pixels=int(hits[i]),weight=float(contribution[i]))
           for i,g in enumerate(groups)]
    for vote,g in zip(votes,groups):
        if "source_run" in g:
            vote.update({k:g[k] for k in ("source_run","source_number","source_pair","camera_id")})
    extra={}
    if work:
        points=tr.point_module()
        extra["cloud"]=points.export(groups,registration,grid,votes,counted)
        files.append([points.JOINT,"joint_points"])
    if group_stats.rows:
        extra["group_support"]=group_stats.report()
    if calibration_info:
        if sum(calibration_info["counts"].values())!=stats["area_pixels"]:
            raise ValueError("权重分区统计与研究区不一致")
        extra["weighting"]=calibration_info
    return files,dict(**extra,stereo=stats,by_sensor=by_sensor,pairs=votes,histogram=dict(zip(
        ("pairs","observations","disjoint"),hist.tolist())),registration=registration,direct=direct,
        disjoint_multiple=distinct,conflicts=unresolved,risks=flags,flags=RISK,source_codes=SOURCE)


def complete(req,mask,ref):
    grid,opts,run=req["grid"],req["options"],req["run_id"]
    original=tr.aligned("stereo-DEM.tif",grid)
    source=tr.aligned("stereo-source.tif",grid)
    risks=tr.aligned("fusion-risks.tif",grid)
    out=tr.layer("final-DEM.tif",grid,"dem",run,unit="m")
    provenance=tr.layer("final-source.tif",grid,"source",run,gdal.GDT_UInt32)
    filled=tr.layer("fill-mask.tif",grid,"fill",run,gdal.GDT_UInt32)
    spacing=grid["resolution_m"]
    limit=opts["interpolate_m"]
    margin=math.ceil(limit/spacing)+3 if limit else 0
    counts=dict(interpolation=0,lola=0)
    for (x,y,w,h),window,core in tr.tiles(grid,margin=margin):
        z=read(original,window)
        area=mask.ReadAsArray(*window)>0
        flags=risks.ReadAsArray(*window)
        blocked=(flags&(1|2|4|128))!=0
        local=interpolate(z,area,blocked,limit,spacing,opts["conflict_m"])[core]
        height=z[core].copy()
        allowed=area[core]&~blocked[core]&~np.isfinite(height)
        src=source.ReadAsArray(x,y,w,h)
        use=allowed&np.isfinite(local)
        counts["interpolation"]+=int(use.sum())
        height[use]=local[use]
        src[use]=4
        if opts["fill_lola"]:
            v=read(ref,(x,y,w,h))
            if (np.abs(v)>25000).any():
                raise ValueError("LOLA 参考高程超出 ±25 km，请核实月球基准和单位")
            take=allowed&~use&np.isfinite(v)
            counts["lola"]+=int(take.sum())
            height[take]=v[take]
            src[take]=5
        tr.write(out,x,y,height,area[core])
        tr.write(provenance,x,y,src,area[core])
        tr.write(filled,x,y,np.where(src>=4,src-3,0),area[core])
    out.FlushCache()
    provenance.FlushCache()
    filled.FlushCache()
    return counts


def merge(req):
    grid=req["grid"]
    mask=geo.area_mask(grid)
    ref=geo.align(req["reference"],grid,"lola") if req.get("reference") else None
    files,report=stereo(req,mask,ref)
    report["fill"]=complete(req,mask,ref)
    files.extend([["final-DEM.tif","product"],["final-source.tif","source"],["fill-mask.tif","fill"]])
    result=tr.stats_for("final-DEM.tif",grid,mask,allow_empty=True)
    if report["stereo"]["valid_pixels"]+sum(report["fill"].values())!=result["valid_pixels"]:
        raise ValueError("纯立体、补缺和最终完整率无法相互核对")
    if result["valid_pixels"] and (pic:=geo.preview(tr.aligned("final-DEM.tif",grid))):
        files.append(["preview.png","preview"])
        result.update(preview=pic)
    return dict(files=files,raster=result,fusion=report,unit="m",height_reference="sphere_1737400")

