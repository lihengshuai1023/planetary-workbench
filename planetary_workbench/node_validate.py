"""Read back a node's rasters in the originating scientific environment."""
import json
import math
from pathlib import Path
import sys

import numpy as np
from osgeo import gdal, osr
import scipy


def runtime():
    return dict(python=".".join(map(str,sys.version_info[:3])), numpy=np.__version__,
                scipy=scipy.__version__,gdal=gdal.VersionInfo("RELEASE_NAME"),
                proj=".".join(str(getattr(osr,"GetPROJVersion"+key)())
                              for key in ("Major","Minor","Micro")))


def stats_close(reported, actual):
    for key, value in actual.items():
        got=reported.get(key)
        if isinstance(value,float) and isinstance(got,(int,float)):
            if math.isclose(got,value,rel_tol=1e-9,abs_tol=1e-9):
                continue
        if got!=value:
            raise ValueError(f"实读统计与节点报告的 {key} 不一致")


def display_inputs(req,report):
    """Use only the local worker's frozen names to check source pixels."""
    from planetary_workbench import dom_model,dom_render
    from planetary_workbench.node_stream import require
    local=json.loads(Path("request.json").read_text("utf8"))
    require(req["run_id"]==local["run_id"] and local["options"]==req["options"]
            and local["grid"]==req["grid"],"本机请求与送检版本不一致")
    images=[]
    for source,remote,record in zip(local["scenes"],req["scenes"],report["sources"],strict=True):
        require(all(source[k]==remote[k] for k in ("step","product","sensor","series","unit","observation"))
                and record["id"]==len(images)+1
                and all(source[k]==record[k] for k in ("step","product","series")),
                "分源标识与本机影像不一致")
        image=dom_model.Image(source,local)
        image.tone={key:record[key] for key in ("zero","range")}
        image.offset=record["offset"]
        images.append(image)
    require(report["flags"]==dom_render.FLAGS and report["weights_per_source"]==list(dom_render.BANDS),
            "质量位或频带顺序不符")
    return images


def check_display(win,layers,good,value,sources):
    from planetary_workbench import dom_render as dom,production_raster as geo
    from planetary_workbench.node_stream import require
    source,valid=geo.pixels(layers["source"],win)
    n=len(sources)
    require(np.array_equal(valid,good) and np.all((source[valid]>0)&(source[valid]<=n)),
            "显示主来源超出输入或有效范围")
    baseline,before=geo.pixels(layers["baseline"],win)
    risk=layers["risk"].ReadAsArray(*win)
    mixed=valid&((risk&dom.FLAGS["mixed"])>0)
    single=valid&~mixed
    excluded=sum(dom.FLAGS[k] for k in ("manual","disagreement","fallback","registration_unknown","displacement"))
    blended=value
    if "unadjusted" in layers:
        from planetary_workbench import dom_transition as dt
        blended,m1=geo.pixels(layers["unadjusted"],win)
        d,m2=geo.pixels(layers["tone_shift"],win)
        guard,m3=geo.pixels(layers["tone_guard"],win)
        require(all(np.array_equal(valid,m) for m in (m1,m2,m3)) and
                np.all(np.abs(d[valid])<=dt.MAX_OFFSET) and np.all(guard[valid]<=sum(dt.REASONS.values())) and
                not np.any(valid&(guard!=0)&(d!=0)) and
                np.array_equal(value[valid],np.clip(blended[valid]+d[valid],0,255)),
                "过渡前原图、亮度改变量或保护区有误")
    require(np.array_equal(before,valid) and not np.any(mixed&((risk&excluded)>0))
            and np.all(layers["registration"].ReadAsArray(*win)[mixed]==1)
            and np.all((value[valid]>=0)&(value[valid]<=255))
            and np.array_equal(blended[single],baseline[single]),"主片、配准标记或显示范围不符")
    if "coarse" in layers:
        coarse,previous=geo.pixels(layers["coarse_source"],win)
        require(np.array_equal(previous,valid) and np.all((coarse[previous]>0)&(coarse[previous]<=n)),
                "精修前的来源无效")
    if "partner" in layers:
        from planetary_workbench import dom_pairs as dp
        peer,active=geo.pixels(layers["partner"],win)
        state,eligible=geo.pixels(layers["seam_code"],win)
        shift,known=geo.pixels(layers["seam_shift"],win)
        gradient,observed=geo.pixels(layers["seam_gradient"],win)
        require(np.array_equal(eligible,geo.pixels(layers["eligible"],win)[1]) and
                np.all(state[eligible]<=max(dp.CODES.values())) and
                np.array_equal(eligible&(state>0),active) and np.all((peer[active]>0)&(peer[active]<=n))
                and not np.any(active&(peer==source)) and np.array_equal(known,observed)
                and np.array_equal(mixed,eligible&(state==dp.CODES["passed"])) and np.all(known[mixed])
                and np.all((shift[mixed]>=0)&(shift[mixed]<=sources[0].options["max_shift_px"]+1.e-6))
                and np.all(gradient[mixed]>=dp.PARAMS["gradient"]-1.e-6),
                "接缝复核与主景、相邻景、梯度或配准条件不一致")
    if "illumination" in layers:
        light,seen=geo.pixels(layers["illumination"],win)
        require(np.array_equal(valid,seen) and np.isin(light[valid],list(dom.model.SUN_CODES.values())).all(),
                "光照分类和显示有效范围不符")
    sums=np.zeros((3,*value.shape),"f8")
    raw={}
    for i,image in enumerate(sources,1):
        series=image.meta["series"]
        if series not in raw:
            z,ok=geo.pixels(layers[series],win)
            idx,exists=geo.pixels(layers[series+"_source"],win)
            require(np.array_equal(ok,exists),"分源原值与来源图有效区不符")
            raw[series]=z,ok,idx,np.zeros_like(ok)
        z,ok,idx,seen=raw[series]
        use=ok&(idx==i)
        seen|=use
        original,known,_,_=image.read(win)
        require(np.all(known[use|(valid&(source==i))]) and np.array_equal(z[use],original[use]),
                "定量原值与本机正射不一致")
        if "coarse" in layers:
            require(np.all(known[valid&(coarse==i)]),"精修前的来源影像缺测")
        if "illumination" in layers:
            local=image.light(win)
            selected=valid&(source==i)
            require(np.array_equal(light[selected],local[selected]),"主景光照来源不一致")
        for j,band_name in enumerate(dom.BANDS):
            band=layers["weights"].GetRasterBand(3*(i-1)+j+1)
            weight=band.ReadAsArray(*win)
            require(band.GetDescription()==image.meta["step"]+"_"+band_name
                    and np.array_equal(weight!=band.GetNoDataValue(),valid)
                    and np.all((weight[valid]>=0)&(weight[valid]<=1.000001))
                    and np.array_equal(weight[single],source[single]==i)
                    and not np.any(valid&~known&(weight>0)),"融合频带权重与来源不一致")
            if "partner" in layers:
                applied=(source==i)|((peer==i)&(j<2))
                require(np.array_equal(weight[mixed]>0,applied[mixed]) and
                        np.all(weight[mixed&(peer==i)]<=(.5,.30,0.)[j]+1.e-6),
                        "未通过两景复核的影像参与了接缝融合")
            if "illumination" in layers:
                require(not np.any(mixed&(weight>0)&dom.model.incompatible_sun(local,light)),
                        "光照未知或明暗不同的影像不能参与混合")
            sums[j][valid]+=weight[valid]
    require(all(np.array_equal(seen,ok) for _,ok,_,seen in raw.values())
            and np.allclose(sums,valid,rtol=0,atol=1.e-5),"定量来源编号错误或融合权重之和不为 1")
    return np.bincount(source[valid].astype("i8"),minlength=n+1)


def check_source_review(req, layers, display, sources):
    """Recompute indicators from registered originals, not from node labels."""
    from planetary_workbench import dom_model as model, dom_review as review
    from planetary_workbench import production_raster as geo, terrain_raster as tr
    from planetary_workbench.node_stream import require

    model.prepare(sources)
    for im, saved in zip(sources, display["sources"], strict=True):
        require(all(saved.get(k)==v for k,v in {**im.stats,**im.tone}.items()),
                "复核所用的逐景噪声估计或显示尺度与原图不符")
    counts=dict.fromkeys(review.FLAGS,0)
    guided=req["options"].get("sun_guided")
    for win,outer,core in tr.tiles(req["grid"],edge=256,margin=model.TONE_SUPPORT):
        selected,ok=geo.pixels(layers["source"],win)
        require(np.all((selected[ok]>0)&(selected[ok]<=len(sources))),"主景编号超出已登记范围")
        dominant=np.where(ok,selected,0).astype("i4")-1
        chips=[]
        for im in sources:
            z,valid,flags,_=im.read(outer)
            _,good,_,texture=im.quality(z,valid,flags)
            item=dict(good=good[core].copy(),texture=texture[core].copy(),
                      signal=review.signal(im,z,valid,flags,core))
            if guided:
                item["light"]=im.light(outer)[core].copy()
            chips.append(item)
        result=review.review(sources,chips,dominant,ok)
        for role,(expected,valid) in result.items():
            value,known=geo.pixels(layers[role],win)
            require(np.array_equal(valid,known) and np.array_equal(value[known],expected[valid]),
                    "主景信号、异源备选或复核图与本机原图复算不符")
        review.accumulate(counts,result)
    require(display.get("source_review")==review.summary(counts,guided),
            "主景质量复核计数与本机复算不一致")


def check_transition(req,layers,display,sources):
    from planetary_workbench import dom_render,dom_transition as dt,terrain_raster as tr
    from planetary_workbench.node_stream import require
    report=display["transition"]
    direct=req["options"].get("seam_tone",False)
    filtered=direct or req["options"].get("halo_guard",False)
    if direct:
        from planetary_workbench import dom_seam_tone
        dp=dom_seam_tone.engine(req["options"])
        if req["options"].get("protect_peaks"):
            require(all(layers[role].GetMetadataItem("PEAK_PROTECTION_MAX_SHIFT")==
                        str(dp.PARAMETERS["protected_offset"]) for role in ("product","tone_shift","tone_review")),
                    "接缝引导的峰谷保护标记或幅度限制与方案不一致")
    elif filtered:
        from planetary_workbench import dom_profiles as dp
    rule=dp if filtered else dt
    require(report["version"]==rule.VERSION and report["parameters"]==rule.PARAMETERS and
            report["flags"]==dt.REASONS and report["parent"]=="unadjusted" and
            report["ortho_run"]==req["options"]["parent_id"],"跨源过渡设置或来源有变")
    inputs=[layers[k] for k in ("unadjusted","baseline","source","risk")]
    for win,outer,core in tr.tiles(req["grid"],edge=384,margin=dt.HALO):
        z,d,protection,ok=dt.tile(*inputs,outer,sources,dom_render.FLAGS,guard_only=direct)
        expected={"tone_guard":protection}
        if filtered and not direct:
            expected["tone_initial"]=d
        elif not filtered:
            expected.update(product=z,tone_shift=d)
        for key,v in expected.items():
            require(np.array_equal(layers[key].ReadAsArray(*win)[ok[core]],v[core][ok[core]]),
                    "跨传感器亮度过渡与本机复算不一致")
    if filtered:
        from collections import Counter
        flags=Counter(dict.fromkeys(dp.FLAGS,0))
        diagnostics=Counter()
        sensor=dt.SeamStats(sources).sensor.astype("u1")
        from planetary_workbench.dom_profiles import profile_tiles
        for win,outer,core in profile_tiles(req["grid"],edge=384,margin=dp.HALO):
            predicted,valid,counts=dp.compute(layers,outer,core,sensor)
            for key,values in predicted.items():
                actual,known=dt.geo.pixels(layers[key],win)
                require(np.array_equal(valid[core],known) and np.array_equal(values[core][known],actual[known]),
                        "明暗带复核结果与本机复算不一致")
            for k,bit in dp.FLAGS.items():
                flags[k]+=int(np.count_nonzero(predicted["tone_review"][core]&bit))
            diagnostics.update(counts)
        checks=report["profile_filter"]
        require(checks["flags"]==dp.FLAGS and checks["counts"]==dict(flags)
                and checks["diagnostics"]==dict(diagnostics) and checks["parent"]==("unadjusted" if direct else "tone_initial")
                and ("initial" in checks)==(not direct)
                and checks["guided"]==bool(req["options"].get("sun_guided")),
                "明暗带保护的参数或位置统计与本机复算不符")


def check_weight_tile(req,win,layers,mask,stereo,final,values):
    """Check absolute provenance, candidate isolation and the two-source sum."""
    from planetary_workbench import production_raster as geo,terrain_weighting as tw
    from planetary_workbench.node_stream import require
    decision=layers["decision"].ReadAsArray(*win)
    choices=tw.DECISIONS
    require(np.all(decision[mask]<=max(choices.values())))
    risk=layers["risks"].ReadAsArray(*win)
    conflict=mask&((risk&4)>0)
    require(np.array_equal(conflict,mask&(decision>=choices["unresolved"])) and
            not (final&conflict).any(),"冲突位置混入正式高程")
    candidate,valid=geo.pixels(layers["candidate"],win)
    require(np.array_equal(valid,mask&np.isin(decision,[choices["candidate_nac"],choices["candidate_shadowcam"]])))
    share,weighted=geo.pixels(layers["nac_share"],win)
    require(np.array_equal(weighted,stereo) and np.all((share[stereo]>=0)&(share[stereo]<=1)))
    total=np.zeros(mask.shape)
    height=np.zeros_like(total)
    for sensor in ("nac","shadowcam"):
        src,known=geo.pixels(layers[sensor],win)
        take=mask&(decision==choices["candidate_"+sensor])
        require(np.all(known[take]) and np.array_equal(src[take],candidate[take]),"候选高程与来源不同")
        subtotal=np.zeros_like(total)
        for i,p in enumerate(req["groups"],1):
            if p["sensor"]!=sensor:
                continue
            band=layers["weights"].GetRasterBand(i)
            w=band.ReadAsArray(*win)
            require(band.GetDescription()==p["id"] and np.all((w[mask]>=0)&(w[mask]<=1)))
            subtotal[mask]+=w[mask]
        require(not np.any((subtotal>0)&~known))
        if sensor=="nac":
            require(np.allclose(subtotal[stereo],share[stereo],atol=2e-6,rtol=0))
        total+=subtotal
        height[known]+=subtotal[known]*src[known]
    require(np.allclose(total,stereo.astype(float),atol=2e-6,rtol=0) and
            np.allclose(height[stereo],values[stereo],atol=.01,rtol=1e-6),
            "像对权重、分源贡献和纯立体高程不一致")
    return np.bincount(decision[mask].astype("i8"),minlength=len(choices))


def verify():
    sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
    from planetary_workbench import production_raster as geo,terrain_raster as tr,node_contract as contract
    from planetary_workbench.node_stream import require
    gdal.UseExceptions()
    osr.UseExceptions()
    gdal.SetCacheMax(128*1024**2)
    req=json.loads(Path("transfer.json").read_text("utf8"))
    grid=req["grid"]
    mode=req.get("options",{}).get("mode","mosaic")
    record=json.loads(Path(contract.record_name(mode)).read_text("utf8"))
    names=contract.results(mode,req,record)
    # Every role is checked, including auxiliary masks and the multi-band weights.
    required_srs=osr.SpatialReference(wkt=grid["wkt"])
    layers={}
    for role,name in names.items():
        if not name.endswith(".tif"):
            continue
        if role in ("weights","contributors"):
            ds=gdal.OpenEx(name,gdal.OF_RASTER|gdal.OF_READONLY,allowed_drivers=["GTiff"])
            count=(geo.contributor_bands(len(req["sources"])) if role=="contributors"
                   else len(req.get("scenes",()))*3 or len(req["groups"]))
            require(ds.RasterCount==count and ds.RasterXSize==grid["width"] and ds.RasterYSize==grid["height"]
                    and (ds.GetSpatialRef().IsSame(required_srs) or
                         geo._projection_parameters(ds.GetSpatialRef())==geo._projection_parameters(required_srs))
                    and np.allclose(ds.GetGeoTransform(),geo.geotransform(grid),rtol=0,atol=1e-7),
                    "来源或权重层的波段数、投影或网格不一致")
            if role=="contributors":
                require(ds.GetMetadataItem("BIT_ENCODING")=="lsb15_v1"
                        and ds.GetMetadataItem("INPUT_COUNT")==str(len(req["sources"]))
                        and ds.GetMetadataItem("BLEND")==req["blend"]
                        and all(ds.GetRasterBand(i+1).DataType==gdal.GDT_UInt16
                                and ds.GetRasterBand(i+1).GetNoDataValue()==65535
                                for i in range(count)), "镶嵌来源编码或顺序不符")
        else:
            ds=tr.aligned(name,grid)
        require(ds.GetMetadataItem("WORKBENCH_RUN")==req["run_id"]
                and ds.GetMetadataItem("WORKBENCH_PRODUCT") is not None
                and ds.GetRasterBand(1).GetNoDataValue() is not None, "运行、角色或无效值标记不一致")
        if mode=="mosaic":
            require(ds.GetMetadataItem("WORKBENCH_PRODUCT")==("mosaic" if role=="product" else role)
                    and (role!="product" or (ds.GetMetadataItem("SURFACE")==req["surface"] and
                         ds.GetMetadataItem("PIXEL_VALUES")==req["unit"])), "镶嵌地形来源或辐射单位不一致")
        if mode=="terrain_fusion" and role in ("product","nac","shadowcam","stereo","candidate"):
            require(ds.GetMetadataItem("HEIGHT_REFERENCE")=="sphere_1737400"
                    and ds.GetRasterBand(1).GetUnitType()=="m", "地形单位或高程参考不一致")
        if mode=="dom_fusion" and role in contract.SERIES:
            require(ds.GetMetadataItem("SOURCE_SERIES")==role and ds.GetRasterBand(1).GetUnitType()==role.split("-")[1],
                    "分源图的传感器或辐射单位不一致")
        layers[role]=ds
    area=geo.area_mask(grid)
    terrain=mode=="terrain_fusion"
    if goal:=req.get("support_goal"):
        role="disjoint" if goal["basis"]=="disjoint" else "valid_pairs" if terrain else "observations" if mode=="dom_fusion" else "count"
        target=record["fusion"]["stereo"] if terrain else record["display"]["eligible"] if mode=="dom_fusion" else record
        require(target.get("support_gap")==geo.support_gap(req,area,layers[role]),"连续支撑缺口与本地回读不符")
    stats_close(record if mode=="mosaic" else record["raster"],
                tr.stats_for(names["product"],grid,area,terrain,allow_empty=True))
    weighted=terrain and bool(req["options"].get("weighting"))
    if weighted:
        from planetary_workbench import terrain_weighting as tw
        info=record["fusion"]["weighting"]
        require(info["mode"]==req["options"]["weighting"] and info["version"]==tw.VERSION and
                info["prior"]==req["nac_prior"] and info["decisions"]==tw.DECISIONS and
                info["reasons"]==tw.REASONS and layers["candidate"].GetMetadataItem("USAGE")=="review_only")
        decisions=np.zeros(len(tw.DECISIONS),dtype="i8")
    if terrain:
        for key,row in record["fusion"]["by_sensor"].items():
            stats_close(row,tr.stats_for(names[key],grid,area,allow_empty=True))
        stats_close(record["fusion"]["stereo"],tr.stats_for(names["stereo"],grid,area,allow_empty=True))
        require([g["id"] for g in req["groups"]]==[r["id"] for r in record["fusion"]["pairs"]])
    elif mode=="dom_fusion":
        stats_close(record["display"]["eligible"],tr.stats_for(names["eligible"],grid,area,False,allow_empty=True))
        from planetary_workbench import dom_render
        display=record["display"]
        sources=display_inputs(req,display)
        if req["options"].get("source_review"):
            check_source_review(req,layers,display,sources)
        else:
            require("source_review" not in display,"本次未要求主景质量复核")
        if req["options"].get("seam_pairs"):
            from planetary_workbench import dom_pairs
            require(dom_pairs.summarize(layers,grid,sources)==display.get("seam_pairs"),"接缝复核统计不符")
        if req["options"].get("transition"):
            check_transition(req,layers,display,sources)
        votes=np.zeros(len(sources)+1,dtype="i8")
        solar=dict.fromkeys(dom_render.model.SUN_CODES,0)
        require(dom_render.seam_statistics(grid)==display["appearance"],"接缝统计与本机实读不符")
        if req["options"]["blend"]=="adaptive":
            expect=dom_render.model.EDGE_RULE if req["options"].get("guard_edges") else None
            require(display.get("edge_rule")==expect,"接缝亮度检查与已确认方案不符")
            require(dom_render.seam_changes(grid)==display.get("refinement"),"接缝精修统计与本机实读不符")
    n=len(req.get("groups") or req.get("scenes") or req.get("sources"))
    hist=np.zeros(n+1,dtype="i8")
    used=np.zeros(n,dtype="i8")
    fills=np.zeros(3,dtype="i8")
    for win in geo.windows(area):
        mask=area.ReadAsArray(*win)>0
        value,good=geo.pixels(layers["product"],win)
        require(not np.any(good&~mask), "产物超出研究区")
        count_key="valid_pairs" if terrain else ("observations" if mode=="dom_fusion" else "count")
        count=layers[count_key].ReadAsArray(*win)[mask]
        require(np.all((count>=0)&(count<=n)), "来源计数超出已确认输入")
        hist+=np.bincount(count.astype("i8"),minlength=n+1)
        if terrain:
            h,stereo=geo.pixels(layers["stereo"],win)
            fill=layers["fill"].ReadAsArray(*win)[mask]
            require(np.all(fill<=2) and np.array_equal(stereo[mask],count>0)
                    and np.array_equal(h[stereo],value[stereo])
                    and np.array_equal(fill>0,good[mask]&~stereo[mask]), "纯立体与补缺标记不一致")
            fills+=np.bincount(fill.astype("i8"),minlength=3)
            if weighted:
                decisions+=check_weight_tile(req,win,layers,mask,stereo,good,h)
        elif mode=="dom_fusion":
            votes+=check_display(win,layers,good,value,sources)
            if "illumination" in layers:
                light=layers["illumination"].ReadAsArray(*win)
                for k,v in dom_render.model.SUN_CODES.items():
                    solar[k]+=int((good&(light==v)).sum())
            _,eligible=geo.pixels(layers["eligible"],win)
            fallback=layers["fallback"].ReadAsArray(*win)[mask]
            require(np.array_equal(eligible[mask],count>0)
                    and np.array_equal(good[mask],(count>0)|(fallback==1))
                    and (req["options"]["fallback"] or not np.any(fallback)), "有效观测与回退标记不符")
        else:
            require(np.array_equal(good[mask],count>0),"镶嵌来源计数与有效像元不符")
            actual=np.zeros(int(good.sum()),dtype="u2")
            for b in range(geo.contributor_bands(n)):
                packed=layers["contributors"].GetRasterBand(b+1).ReadAsArray(*win)
                width=min(15,n-b*15)
                codes=packed[good]
                require(np.all(packed[~good]==65535) and np.all(codes<1<<width),
                        "镶嵌来源有越界编号或缺测标记不符")
                for i in range(width):
                    on=(codes>>i)&1
                    used[b*15+i]+=int(on.sum())
                    actual+=on
            require(np.all(actual==1) if req["blend"]=="first" else
                    np.array_equal(actual,count[count>0]),"镶嵌贡献数与合成方式不符")
    if mode=="mosaic":
        require(record.get("contributors")==dict(encoding="lsb15_v1",blend=req["blend"],
                bands=geo.contributor_bands(n),used=used.tolist())
                and len(record["input_pixels"])==n and all(0<=a<=b<=hist.sum() for a,b in
                zip(used,record["input_pixels"])) and (req["blend"]=="first" or
                used.tolist()==record["input_pixels"]), "实际来源与逐景贡献统计不一致")
    if terrain:
        summary=record["fusion"]
        if weighted:
            require(info["counts"]=={k:int(decisions[v]) for k,v in tw.DECISIONS.items()})
        votes=summary["histogram"]["pairs"]
        require(not any(votes[n+1:]) and votes[:n+1]==hist.tolist()
                and summary["fill"]==dict(interpolation=int(fills[1]),lola=int(fills[2]))
                and (req["options"]["interpolate_m"] or not fills[1])
                and (req["options"]["fill_lola"] or not fills[2]), "补缺来源或合格像对统计不符")
    else:
        if mode=="dom_fusion":
            if "illumination" in layers:
                require(display.get("solar")==dict(counts=solar,codes=dom_render.model.SUN_CODES,
                        boost=dom_render.model.SUN_BOOST),"光照报告与本机复算不一致")
            require(votes[1:].tolist()==[q["selected"] for q in display["sources"]],
                    "主来源像元统计与本机实读不符")
        sub=record if mode=="mosaic" else record["display"]["eligible"]
        require(hist.tolist()==sub["source_count_histogram"],"有效覆盖次数与本地回读不一致")
    print(f"本地复核通过，共 {len(layers)} 个栅格，区内 {int(hist.sum())} 像元")


if __name__=="__main__":
    if sys.argv[1:]==["versions"]:
        print(json.dumps(runtime()))
    else:
        try:
            verify()
        except (ValueError,TypeError,KeyError,RuntimeError,IndexError,OSError) as exc:
            sys.exit("本机复核未通过。"+str(exc)[:700])

