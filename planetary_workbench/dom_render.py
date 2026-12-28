"""Produce separate quantitative orthos and a traceable visual mosaic."""

import csv
import json
import math
from pathlib import Path
import sys

import numpy as np
from osgeo import gdal
from scipy import ndimage as ndi

if __package__:
    from . import dom_model as model, dom_review, terrain_raster as tr, production_raster as geo, rework_raster as patch
else:
    sys.path.insert(0,str(Path(__file__).resolve().parent))
    import dom_model as model
    import dom_review
    import rework_raster as patch
    import terrain_raster as tr
    import production_raster as geo


FLAGS=dict(fallback=1,displacement=2,registration_unknown=4,disagreement=8,visibility_unknown=16,
           terrain_risk=32,interpolated=64,lola=128,blocked=256,manual=512,mixed=1024,weak_texture=2048)
BANDS=("base","mid","detail")


def outputs(req,groups):
    grid,run=req["grid"],req["run_id"]
    specs=[("product","display","display_dom","display"),("baseline","before-blend","display_baseline","display"),
           ("source","source","source",""),("count","count","raw_count",""),
           ("observations","usable-observations","observation_count",""),
           ("eligible","usable-source","source",""),("fallback","fallback","fallback",""),
           ("risk","risk","risk_bits",""),("registration","relative-registration","relative_registration",""),
           ("support","terrain-flags","terrain_flags",""),("quality","quality","display_quality","relative")]
    if req["options"]["blend"]=="adaptive":
        specs.extend([("coarse","coarse-display","display_coarse","display"),
                      ("coarse_source","coarse-source","source","")])
    if req["options"].get("source_review"):
        specs.extend(dom_review.SPECS)
    if req["options"].get("sun_guided"):
        specs.append(("illumination","selected-illumination","illumination",""))
    if req["options"].get("seam_pairs"):
        if __package__:
            from . import dom_pairs
        else:
            import dom_pairs
        specs.extend(dom_pairs.SPECS)
    for group in groups:
        specs.extend([(group,group,"quantitative_dom",group.split("-")[1]),
                      (group+"_source",group+"-source","source","")])
    layers={}
    files=[["registration.csv","registration_table"],["sources.csv","source_table"],["weights.tif","weights"]]
    for role,stem,kind,unit in specs:
        frozen=role=="product" and req["options"].get("transition")
        if frozen:
            stem,kind="before-transition","display_original"
        name=stem+".tif"
        ds=tr.layer(name,grid,kind,run,gdal.GDT_Float32 if unit else gdal.GDT_UInt32,unit)
        if kind=="quantitative_dom":
            ds.SetMetadataItem("SOURCE_SERIES",role)
        layers[role]=ds
        files.append([name,"unadjusted" if frozen else role])
    weights=gdal.GetDriverByName("GTiff").Create("weights.tif",grid["width"],grid["height"],
                  len(req["scenes"])*3,gdal.GDT_Float32,options=[*geo.OPTIONS,"INTERLEAVE=BAND"])
    weights.SetGeoTransform(geo.geotransform(grid))
    weights.SetProjection(grid["wkt"])
    weights.SetMetadata(dict(WORKBENCH_PRODUCT="display_weights",WORKBENCH_RUN=run))
    for i,image in enumerate(req["scenes"]):
        for j,freq in enumerate(BANDS):
            band=weights.GetRasterBand(i*3+j+1)
            band.SetDescription(image["step"]+"_"+freq)
            band.SetNoDataValue(geo.NODATA)
    return layers,files,weights


def soft(z,radius,legacy=False):
    # Separable triangular kernel with compact support exactly 2*radius.
    v=model.average(z.astype("f8"),2*radius+1,legacy)
    return model.average(v,2*radius+1,legacy).astype("f4")


def components(tone,mask,radius,legacy=False):
    num=np.where(mask,tone,0.)
    def band(r):
        return soft(num,r,legacy)/np.maximum(soft(mask,r,legacy),1e-7)
    base,mid=band(radius),band(2)
    return base,mid-base,tone-mid


def field(a,win,stride):
    x,y,w,h=win
    return a[((np.arange(h)+y)//stride)[:,None],((np.arange(w)+x)//stride)[None,:]]


def chip(im,i,window,core,labels,opts):
    z,valid,flags,lock=im.read(window)
    tone,good,score,texture=im.quality(z,valid,flags)
    r=opts["feather_px"]
    data=dict(z=z[core].copy(),valid=valid[core].copy(),good=good[core].copy(),
              flags=flags[core].copy(),lock=lock[core].copy(),tone=tone[core].copy(),
              score=score[core].copy(),texture=texture[core].copy())
    if opts.get("source_review"):
        data["signal"]=dom_review.signal(im,z,valid,flags,core)
    if opts.get("sun_guided"):
        data["light"]=im.light(window)[core].copy()
        im.prefer_light(score[core],data["good"],data["light"])
        data["score"]=score[core].copy()
    # Distance needs only the fixed halo because of the upper bound.
    if data["good"].any():
        dist=ndi.distance_transform_edt(np.pad(good,1))[1:-1,1:-1][core]
        t=np.minimum(1,dist/r).astype("f4")
        vote=soft(labels==i,2,opts.get("_legacy_box",False))[core]
        data.update(base=score[core]*(.008+.992*t*t*(3-2*t)),vote=np.clip(vote,0,1))
    else:
        data.update(base=np.zeros_like(data["tone"]),vote=np.zeros_like(data["tone"]))
    return data


def combine(win,window,core,area,inputs,groups,labels,stride,registration,block,weights,opts,pairs=None,mask=None):
    x,y,w,h=win
    local_labels=field(labels,window,stride)
    adaptive=opts["blend"]=="adaptive"
    pair_review=None
    if adaptive:
        radius=model.FINE_STEPS+(pairs.margin if pairs else 0)
        parts=tuple(slice(max(0,s.start-radius),min(limit,s.stop+radius))
                    for s,limit in zip(core,(window[3],window[2])))
        inner=tuple(slice(s.start-o.start,s.stop-o.start) for s,o in zip(core,parts))
        chips=[chip(im,i,window,parts,local_labels,opts) for i,im in enumerate(inputs)]
        original,refined=model.refine(chips,opts["seam_cost"],window[0]+parts[1].start,window[1]+parts[0].start,
                                      guard_edges=opts.get("guard_edges",False))
        if pairs:
            corner=(window[0]+parts[1].start,window[1]+parts[0].start)
            visible=mask.ReadAsArray(*corner,refined.shape[1],refined.shape[0])==1
            pair_review=pairs.evaluate(np.where(visible,refined,-1),chips,inner,win,registration)
        original,refined=original[inner],refined[inner]
        chips=[{k:v[inner] for k,v in record.items()} for record in chips]
    else:
        chips=[chip(im,i,window,core,local_labels,opts) for i,im in enumerate(inputs)]
    register=field(registration,win,block)
    full=np.zeros((h,w),"u4")
    good_n=full.copy()
    observations={}
    min_v=np.full((h,w),np.inf,"f4")
    max_v=np.full((h,w),-np.inf,"f4")
    lock=np.zeros_like(area)
    if adaptive:
        unadjusted_min=min_v.copy()
        unadjusted_max=max_v.copy()
    for im,imdata in zip(inputs,chips,strict=True):
        key=(im.meta["sensor"],im.meta["observation"])
        m=imdata["good"]
        full+=imdata["valid"]
        good_n+=m
        lock|=imdata["lock"]
        observations[key]=observations.get(key,False)|m
        min_v[m]=np.minimum(min_v[m],imdata["tone"][m])
        max_v[m]=np.maximum(max_v[m],imdata["tone"][m])
        if adaptive:
            # Local contrast compression can hide a major illumination
            # discrepancy. It cannot grant mixing in such an overlap.
            reference=im.stretch(imdata["z"][m])
            unadjusted_min[m]=np.minimum(unadjusted_min[m],reference)
            unadjusted_max[m]=np.maximum(unadjusted_max[m],reference)
    count=sum(observations.values(),start=np.zeros_like(full))
    eligible=area&(good_n>0)
    overlap=eligible&(good_n>1)
    fallback=area&(full>0)&~eligible&opts["fallback"]
    valid=eligible|fallback
    # A normalised display difference, never a physical threshold applied to
    # the radiance or I/F. Do not mix divergent appearances or uncertain ties.
    spread=max_v-min_v
    if adaptive:
        spread=np.maximum(spread,unadjusted_max-unadjusted_min)
    disagree=overlap&(spread>.32)
    # A hard decision on an entire registration cell can print its square
    # outline into the display. Feather INWARD on measured cells, never
    # spreading their permission to blend into an untested or displaced cell.
    distance=ndi.distance_transform_edt(np.pad(field(registration,window,block)==1,1))[1:-1,1:-1][core]
    t=np.clip((distance-1)/(2*opts["feather_px"]),0,1).astype("f4")
    contrast=np.clip((.32-spread)/.12,0,1)
    strength=t*t*(3-2*t)*contrast*contrast*(3-2*contrast)
    mixed=overlap&(strength>0)&~disagree&~lock&(opts["blend"] in ("multiscale","adaptive"))
    def preference(a):
        # Fully eligible pixels always precede weak ones for quantitative choice.
        q=a["base"]*(1+3*a["vote"])
        return np.where(a["good"],q,np.where(a["valid"],a["score"]*1e-5,-1))
    priorities=np.stack([preference(a) for a in chips])
    dominant=priorities.argmax(axis=0)
    if adaptive:
        original=np.where(eligible,original,dominant)
        dominant=np.where(eligible,refined,dominant)
    if pair_review:
        pair_data,register,partner,strength=pair_review
        mixed=pair_data["seam_code"][0]==1
        if np.any(mixed&(~overlap|lock|(partner==dominant)|(partner<0))):
            raise ValueError("接缝复核遇到无共同观测、锁定区或重复主来源")
        disagree=pair_data["seam_code"][0]==6
    if opts.get("sun_guided"):
        selected_light=np.zeros((h,w),"u1")
        for i,m in enumerate(chips):
            owner=dominant==i
            selected_light[owner]=m["light"][owner]
        if not pair_review:
            for m in chips:
                mixed&=~(m["good"]&model.incompatible_sun(selected_light,m["light"]))
    baseline=np.zeros((h,w),"f4")
    attr=np.zeros_like(full)
    quality=np.zeros_like(baseline)
    texture=np.zeros_like(baseline)
    out=pair_data if pair_review else {}
    if opts.get("source_review"):
        out.update(dom_review.review(inputs,chips,dominant,valid))
    if opts.get("sun_guided"):
        out["illumination"]=selected_light,valid
    if adaptive:
        coarse=np.zeros_like(baseline)
        for i,m in enumerate(chips):
            chosen=original==i
            coarse[chosen]=m["tone"][chosen]
        out["coarse"]=255*coarse,valid
        out["coarse_source"]=original+1,valid
    for group,ids in groups.items():
        top=np.asarray(ids)[priorities[ids].argmax(axis=0)]
        raw=np.zeros_like(baseline)
        observed=np.zeros_like(area)
        for i in ids:
            m=chips[i]
            use=(top==i)&area&m["valid"]
            raw[use]=m["z"][use]
            observed|=use
        out[group]=raw,observed
        out[group+"_source"]=top+1,observed
    del priorities
    norm=np.zeros((3,h,w),"f4")
    for i,m in enumerate(chips):
        best=dominant==i
        baseline[best]=m["tone"][best]
        attr[best]=m["flags"][best]
        quality[best]=m["score"][best]
        texture[best]=m["texture"][best]
        for j,gain in enumerate((.22,1.5,3.)):
            norm[j]+=m["base"]*(1+m["vote"]*gain)*m["good"]
    blend=baseline.copy()
    blend[mixed]=0.
    sum_w=np.zeros_like(norm)
    for i,(im,m) in enumerate(zip(inputs,chips,strict=True)):
        use=mixed&m["good"]
        best=dominant==i
        if pair_review:
            use&=best|(partner==i)
        if use.any():
            z,ok,flags,_=im.read(window)
            tone,good,_,_=im.quality(z,ok,flags)
            bands=components(tone,good,opts["feather_px"],opts.get("_legacy_box",False))
        for j,gain in enumerate((.22,1.5,3.)):
            factor=np.where(best&valid&~mixed,1.,0.).astype("f4")
            if use.any():
                if pair_review:
                    # Only the two verified sources enter. The finest band
                    # keeps the primary surface to avoid a second rim.
                    portion=(.5,.30,0.)[j]*strength[use]
                    factor[use]=np.where(best[use],1.-portion,portion)
                else:
                    share=m["base"][use]*(1+m["vote"][use]*gain)/norm[j][use]
                    factor[use]=share*strength[use]+best[use]*(1-strength[use])
                blend[use]+=bands[j][core][use]*factor[use]
            sum_w[j]+=factor
            weights.GetRasterBand(3*i+j+1).WriteArray(np.where(valid,factor,geo.NODATA),x,y)
        # Propagate all material contributors' terrain flags, not just winner.
        attr[use]|=m["flags"][use]
    if not np.allclose(sum_w,valid,rtol=1.e-5,atol=1.e-7):
        raise ValueError("频带权重没有归一化，已停止写入")
    reasons=dict(fallback=fallback,displacement=overlap&(register==3),
                 registration_unknown=overlap&((register==2)|(register==0)),disagreement=disagree,
                 visibility_unknown=(attr&(model.UNOBSERVED|1024))>0,terrain_risk=(attr&(32|64|256))>0,
                 interpolated=(attr&8)>0,lola=(attr&16)>0,blocked=(attr&model.BLOCKED)>0,manual=lock,
                 mixed=mixed,weak_texture=texture<.25)
    risks=np.zeros_like(full)
    for key,v in reasons.items():
        risks[v&valid]|=FLAGS[key]
    out.update(product=(255*np.clip(blend,0,1),valid),baseline=(255*baseline,valid),source=(dominant+1,valid),
               eligible=(dominant+1,eligible),count=(full,area),observations=(count,area),support=(attr,valid),
               quality=(quality,valid),registration=(register,overlap),fallback=(fallback,area),risk=(risks,area))
    return out



def seam_changes(grid):
    """Follow identical neighbour edges, counting seams lost as well as gained."""
    rasters=[tr.aligned(f+".tif",grid) for f in
             ("coarse-source","source","coarse-display","before-blend","display")]
    hist=np.zeros((4,3,256),dtype="i8")
    totals=np.zeros((4,3),"f8")
    changed=0
    for (x,y,w,h),win,core in tr.tiles(grid,margin=1):
        pairs=[geo.pixels(ds,win) for ds in rasters]
        ok=pairs[0][1]
        if any(not np.array_equal(p[1],ok) for p in pairs[1:]):
            raise ValueError("精修前后显示与来源图的有效掩膜不一致")
        a,b,*tones=[p[0] for p in pairs]
        changed+=int(((a!=b)&ok)[core].sum())
        for axis,start in ((0,y),(1,x)):
            use=ok&np.roll(ok,1,axis=axis)
            if not start:
                (use[0,:] if axis==0 else use[:,0]).fill(False)
            category=((a!=np.roll(a,1,axis=axis)).astype("u1")+
                      2*(b!=np.roll(b,1,axis=axis)))
            for stage,z in enumerate(tones):
                diff=np.abs(z-np.roll(z,1,axis=axis))
                for i in range(4):
                    sample=diff[core][(use&(category==i))[core]]
                    totals[i,stage]+=sample.sum(dtype="f8")
                    hist[i,stage]+=np.bincount(np.clip(np.rint(sample),0,255).astype(int),minlength=256)
    def stats(groups,index):
        counts=hist[groups,index].sum(axis=0)
        n=int(counts.sum())
        if not n:
            return dict(n=0)
        return dict(n=n,mean=float(totals[groups,index].sum()/n),
                    p90=int(np.searchsorted(np.cumsum(counts),math.ceil(n*.9))))
    result=dict(changed_pixels=changed,half_steps=model.FINE_STEPS,local_radius=model.TONE_RADIUS)
    for key,groups in (("interior",[0]),("removed",[1]),("added",[2]),("retained",[3]),
                       ("initial",[1,3]),("final",[2,3]),("union",[1,2,3])):
        result[key]={name:stats(groups,k) for k,name in enumerate(("coarse","refined","mixed"))}
    return result


def seam_statistics(grid):
    """Compare identical pixel edges, including tile boundaries, before/after."""
    labels=tr.aligned("source.tif",grid)
    sources=[tr.aligned(name,grid) for name in ("before-blend.tif","display.tif")]
    hist=np.zeros((2,2,256),dtype="i8")
    totals=np.zeros((2,2),"f8")
    for (x,y,w,h),win,core in tr.tiles(grid,margin=1):
        idx,valid=geo.pixels(labels,win)
        values=[ds.ReadAsArray(*win) for ds in sources]
        for axis,start in ((0,y),(1,x)):
            usable=valid&np.roll(valid,1,axis=axis)
            if not start:
                (usable[0,:] if axis==0 else usable[:,0]).fill(False)
            seam=idx!=np.roll(idx,1,axis=axis)
            for stage,z in enumerate(values):
                delta=np.abs(z-np.roll(z,1,axis=axis))[core]
                for group,pick in enumerate((seam,~seam)):
                    sample=delta[(usable&pick)[core]]
                    totals[group,stage]+=sample.sum(dtype="f8")
                    hist[group,stage]+=np.bincount(np.clip(np.rint(sample),0,255).astype(int),minlength=256)
    def stats(i,j):
        counts=hist[i,j]
        n=int(counts.sum())
        if not n:
            return dict(n=0)
        return dict(n=n,mean=float(totals[i,j]/n),p90=int(np.searchsorted(np.cumsum(counts),math.ceil(n*.9))))
    return {name:dict(before=stats(i,0),after=stats(i,1)) for i,name in enumerate(("seams","interior"))}


def render(req,*,edge=None):
    grid,opts=req["grid"],req["options"]
    rework=req.get("rework")
    refresh=req.get("refresh")
    if refresh:
        if __package__:
            from . import refresh_raster as update
        else:
            import refresh_raster as update
    method=rework["statistics"].get("filter_method","running") if rework else "stencil"
    if method not in ("running","stencil"):
        raise ValueError("不支持的父版辐射滤波方法，请使用完整融合")
    opts=dict(opts,_legacy_box=method=="running")
    inputs=[model.Image(item,dict(req,options=opts)) for item in req["scenes"]]
    if rework:
        groups,registration,local=patch.load_display(req,inputs)
        labels,stride=model.seam_map(inputs,selection=patch.coarse_selection(req))
        if stride!=rework["statistics"]["cell_px"]:
            raise ValueError("接缝网格改变，请改用完整方案")
    else:
        retained=bool(refresh and refresh.get("retain"))
        groups=update.retain_transfer(req,inputs) if retained else model.prepare(inputs)
        registration,local=model.geometry(inputs)
        if retained:
            local["retained_transfer"]=True
        if refresh:
            update.check_display(req,inputs,registration,local["block_px"])
            labels,stride=model.seam_map(inputs,selection=patch.coarse_selection(update.scope(req)))
            if not refresh["full_replay"] and stride!=refresh["statistics"]["cell_px"]:
                raise ValueError("接缝格网变化，请使用整幅更新")
        else:
            labels,stride=model.seam_map(inputs)
    pairs=None
    if opts.get("seam_pairs"):
        if __package__:
            from . import dom_pairs
        else:
            import dom_pairs
        pairs=dom_pairs.Review(inputs,local["block_px"])
    mask=geo.area_mask(grid)
    layers,files,weights=outputs(req,groups)
    np.savetxt("registration-grid.csv",registration,delimiter=",",fmt="%d")
    files.append(["registration-grid.csv","registration_grid"])
    hist=np.zeros(len(inputs)+1,dtype="i8")
    dominant=hist.copy()
    counts=dict.fromkeys(FLAGS,0)
    checks=dict.fromkeys(dom_review.FLAGS,0)
    solar=dict.fromkeys(model.SUN_CODES,0)
    observed=dict.fromkeys(groups,0)
    # Include the full blur support plus the quality neighbourhood. Masks are
    # recomputed on the expanded window before any core pixel is written.
    margin=opts["feather_px"]*2+4
    if opts["blend"]=="adaptive":
        margin+=model.TONE_SUPPORT+model.FINE_STEPS+(pairs.margin if pairs else 0)
    if not edge:
        edge=max(96,min(512,int(math.sqrt(1_600_000/len(inputs)))))
    for win,window,core in tr.tiles(grid,edge=edge,margin=margin):
        x,y,w,h=win
        area=mask.ReadAsArray(*win)==1
        if refresh and not refresh["full_replay"] and not patch.overlaps(win,refresh["affected"]):
            out=patch.reuse_display(update.scope(req),layers,weights,win)
        elif rework and not rework["full_replay"] and not patch.overlaps(win,rework["affected"]):
            out=patch.reuse_display(req,layers,weights,win)
        else:
            out=combine(win,window,core,area,inputs,groups,labels,stride,registration,
                        local["block_px"],weights,opts,pairs,mask)
        for k,(data,valid) in out.items():
            tr.write(layers[k],x,y,data,valid)
        if opts.get("source_review"):
            dom_review.accumulate(checks,out)
        if opts.get("sun_guided"):
            light,valid=out["illumination"]
            for key,code in model.SUN_CODES.items():
                solar[key]+=int(((light==code)&valid).sum())
        for k,bit in FLAGS.items():
            counts[k]+=int(((out["risk"][0]&bit)>0).sum())
        for group in groups:
            observed[group]+=int(out[group][1].sum())
        hist+=np.bincount(out["observations"][0][area],minlength=len(hist))
        dominant+=np.bincount(out["source"][0][out["source"][1]],minlength=len(hist))
    if pairs:
        pair_stats=dom_pairs.summarize(layers,grid,inputs)
        if pair_stats["pixels"]["passed"]!=counts["mixed"]:
            raise ValueError("局部接缝复核与实际混合标记不符")
    weights.FlushCache()
    weights=None
    for key in list(layers):
        layers.pop(key).FlushCache()
    if opts.get("transition"):
        if __package__:
            from . import dom_transition
        else:
            import dom_transition
        transition=dom_transition.produce(req,inputs,files,FLAGS,edge)
    raster=tr.stats_for("display.tif",grid,mask,False,allow_empty=True)
    eligible=tr.stats_for("usable-source.tif",grid,mask,False,allow_empty=True)
    eligible.update(source_count_histogram=hist.tolist())
    if "support_goal" in req:
        eligible["support_gap"]=geo.support_gap(req,mask,tr.aligned("usable-observations.tif",grid))
    if (eligible["valid_pixels"]!=hist[1:].sum() or raster["valid_pixels"]!=dominant.sum()
            or raster["valid_pixels"]!=eligible["valid_pixels"]+counts["fallback"]
            or raster["area_pixels"]!=int(hist.sum())):
        raise ValueError("显示图、有效掩膜与来源统计不一致，请核对原始正射")
    if not raster["valid_pixels"] and not sum(observed.values()):
        raise ValueError("所选正射与指定接缝区域没有有效像元，请取消锁定或调整研究区")
    info=[]
    for i,im in enumerate(inputs,1):
        info.append(dict(id=i,step=im.meta["step"],product=im.meta["product"],series=im.meta["series"],
                         selected=int(dominant[i]),offset=im.offset,**im.stats,**im.tone))
    with open("sources.csv","w",newline="",encoding="utf8") as out:
        rows=csv.DictWriter(out,fieldnames=list(info[0]))
        rows.writeheader()
        rows.writerows(info)
    if raster["valid_pixels"] and (pic:=geo.preview(tr.aligned("display.tif",grid))):
        files.append(["preview.png","preview"])
        raster["preview"]=pic
    display=dict(eligible=eligible,sources=info,series=observed,counts=counts,flags=FLAGS,
                 registration=local,cell_px=stride,appearance=seam_statistics(grid),
                 weights_per_source=list(BANDS),accuracy_status="not_evaluated")
    if opts["blend"]=="adaptive":
        display["refinement"]=seam_changes(grid)
        if opts.get("guard_edges"):
            display["edge_rule"]=model.EDGE_RULE.copy()
    if opts.get("transition"):
        display["transition"]=transition
    if opts.get("source_review"):
        display["source_review"]=dom_review.summary(checks,opts.get("sun_guided"))
    if opts.get("sun_guided"):
        if sum(solar.values())!=raster["valid_pixels"]:
            raise ValueError("光照分类与主景有效掩膜不一致")
        display["solar"]=dict(counts=solar,codes=model.SUN_CODES,boost=model.SUN_BOOST)
    if pairs:
        display["seam_pairs"]=pair_stats
    display.update(patch_version=1,filter_method=method,edge_px=edge)
    result=dict(files=files,raster=raster,unit="display",display=display)
    if rework:
        result["rework"]=patch.audit(req,files)
    if refresh:
        result["refresh"]=update.audit(req,files)
    return result


if __name__=="__main__":
    gdal.UseExceptions()
    gdal.SetCacheMax(384*1024**2)
    doc=json.loads(Path("request.json").read_text(encoding="utf8"))
    Path("result.json").write_text(json.dumps(render(doc),ensure_ascii=False,allow_nan=False),encoding="utf8")

