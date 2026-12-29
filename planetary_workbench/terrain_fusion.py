"""Freeze inputs to terrain screening, per-instrument and cross-source fusion."""
import math
from pathlib import Path
import re

from . import production_derived as derived
from .domain import ValidationError

DEFAULTS=dict(min_angle=0.,pixel_sigma=.5,position_sigma=0.,maximum_ray_error=None,maximum_lr=None,
              maximum_sigma=None,conflict_m=15.,edge_pixels=6,cell_pixels=16,
              min_points=0,max_bias_m=10.,align="report",use_lola=False,
              fill_lola=False,interpolate_m=0.,local_review=True)


def settings(raw):
    ids=raw.get("pair_ids")
    if (not isinstance(ids,list) or not 1<=len(ids)<=128 or
            not all(isinstance(s,str) and re.fullmatch("[0-9a-f]{16}",s) for s in ids) or len(set(ids))!=len(ids)):
        raise ValidationError("请在本组选择 1–128 对不同的已完成像对，其他运行请在跨组融合中追加")
    allowed=set(DEFAULTS)|{"parent_id","mode","pair_ids","target_version","weighting","weight_base","tune_run","additional_runs","point_fusion"}
    if "additional_runs" in raw:
        from .terrain_groups import validate
        validate(raw)
    if set(raw)-allowed:
        raise ValidationError("融合参数中包含未支持的字段，请重新打开方案")
    result={**DEFAULTS,**raw}
    for key,label,lo,hi in (("min_angle","最低交会角",0,90),("pixel_sigma","像点标准差",.001,25),
        ("position_sigma","相机位置标准差",0,1000),("maximum_ray_error","最大射线交会误差",.001,10000),
        ("maximum_lr","最大左右互检差",.01,1000),("maximum_sigma","最大模型高程标准差",.001,10000),("conflict_m","冲突高差",.001,10000),
        ("max_bias_m","最大高程改正量",.001,2000),("interpolate_m","内洞最大直径",0,2000),
        ("cell_pixels","相机采样步长",4,512),("edge_pixels","边缘渐减宽度",1,64),
        ("min_points","最低筛后落点数",0,100000)):
        v=result[key]
        if key in ("maximum_ray_error","maximum_sigma","maximum_lr") and v is None:
            continue
        integer=key in ("cell_pixels","edge_pixels","min_points")
        if type(v) not in (int,float) or not lo<=v<=hi or (integer and type(v) is not int):
            raise ValidationError(f"{label}请填 {lo}–{hi}"+(" 的整数" if integer else " 之间的数值"))
    if any(type(result[k]) is not bool for k in ("use_lola","fill_lola","local_review")):
        raise ValidationError("请确认参考地形及补缺方式")
    if type(result.get("point_fusion",False)) is not bool:
        raise ValidationError("请确认是否使用逐点联合处理")
    if result["align"] not in ("report","vertical","xyz"):
        raise ValidationError("请选择报告偏移、高程改正或点云三轴平移")
    if result["align"]=="xyz" and not result.get("point_fusion"):
        raise ValidationError("水平改正需要先启用逐点联合处理，避免移动原 DEM 或插值点数")
    if result["fill_lola"] and not result["use_lola"]:
        raise ValidationError("补缺需要同时确认使用已核验的 LOLA 参考地形")
    if set(raw)&{"weighting","weight_base","tune_run"}:
        from .terrain_prior import validate
        validate(result)
    return result


def lola(catalog,task):
    from .lola_catalog import candidate
    from .production import document
    ref=derived.resolve_reference(catalog,task)
    path=Path(ref["path"]).with_suffix(".lola.json")
    if not path.is_file() or path.is_symlink():
        raise ValidationError("参考地形缺少 LOLA 下载核验记录，请在影像处理检索并绑定 LOLA，或取消使用 LOLA")
    r=document(path)
    prod=r.get("product",{}) if isinstance(r,dict) else {}
    if (not isinstance(r,dict) or r.get("format")!="workbench_lola_v1" or not isinstance(prod,dict) or
            not isinstance(prod.get("id"),str)
            or r.get("height_units")!="m" or r.get("height_reference")!="sphere_1737400" or
            type(r.get("tiff_bytes")) is not int or r["tiff_bytes"]!=ref["size"] or
            any(not isinstance(r.get(k),str) or not re.fullmatch("[a-f0-9]{64}",r[k])
                for k in ("source_sha256","tiff_sha256"))):
        raise ValidationError("LOLA 来源、单位或核验记录不完整，请重新核对参考地形")
    # 从离线目录重建官方产品信息，不能只认网址前缀。运行时仍须校验 TIFF 内容摘要。
    row=candidate(task["region"],prod["id"])
    if any(prod.get(k)!=row[k] for k in ("url","label_url","width","height","bytes","resolution_m")):
        raise ValidationError("LOLA 产品编号与归档地址或栅格规格不一致，请重新核对参考地形")
    return dict(ref,lola_id=prod["id"],reference_sha256=r["tiff_sha256"],source=prod.get("url"))


def raster_bytes(grid,pairs):
    return grid["width"]*grid["height"]*(pairs*36+196)


def point_bytes(grid,counts,inside=None):
    # Two numeric tables (screened, finally contributing), rebinned points
    # and temporary projected evidence. Bound by the original cloud sizes,
    # not the usually much smaller number of DEM cells.
    # Joint CSV rows use at most 256 bytes in the registered numeric format.
    # Check the single-file cap independently of available disk space, using
    # only direct returns inside each actual AOI for the final table.
    n=sum(counts if inside is None else inside)
    if n*256+4096>24*1024**3:
        raise ValidationError(f"区内最多 {n:,} 个落点，逐点联合表可能超过单文件 24 GiB 上限。"
                              "请减少像对、缩小生产分区，或关闭逐点联合处理。")
    w,h=grid["width"],grid["height"]
    verification=n*22+((w+383)//384)*((h+383)//384)*8192
    return n*512+max(counts,default=0)*144+w*h*len(counts)*56+verification


def prepare(catalog,task,report,opts,path,state,source,invalid):
    if "additional_runs" in opts:
        from .terrain_groups import prepare as multi
        return multi(catalog,task,report,opts,path,state,source,invalid)
    from . import height_native, production_targets
    from .production import digest
    from .production_pairs import status
    if (not source.get("options",{}).get("pairs") or source["options"]["mode"]!="dem"
            or "trial" in source["options"]):
        raise ValidationError("请在多像对 DEM 运行中选择可用成果")
    rows={p["id"]:p for p in status(source,state,invalid)}
    if any(i not in rows or rows[i]["status"]!="succeeded" for i in opts["pair_ids"]):
        raise ValidationError("部分像对尚未完成或已失效，请重试该对或取消勾选")
    ordered=[rows[k] for k in opts["pair_ids"]]
    indices=sorted({i for p in ordered for i in p["indices"]})
    images,solution=derived.select_images(catalog.store.data_dir,source,indices,with_split=True)
    # Keep the camera object compatible with previous weight baselines.
    split=solution.pop("laser_split",None)
    reports={c["id"]:c for c in state["completed"]}
    records=[]
    files=[]
    groups=[]
    for p in ordered:
        if p["stereo"] not in reports:
            raise ValidationError(f"第 {p['number']} 对缺少对应点云，请核对上游记录")
        stereo,dem=(reports[p[k]] for k in ("stereo","dem"))
        # Early reports may omit raster statistics. A reported zero, however,
        # cannot represent a successful DEM even when the point cloud is dense.
        if "raster" in dem["result"]:
            derived.require_pixels(dem["result"]["raster"],f"第 {p['number']} 对 DEM")
        if (dem["result"].get("height_reference")!="sphere_1737400" or dem["result"].get("unit")!="m"
                or dem["parents"].get(stereo["id"])!=derived.fingerprint(stereo)):
            raise ValidationError("像对的高程基准或点云依赖不明确，请重新核验")
        item={k:p[k] for k in ("id","number","sensor","observations")}
        if opts.get("point_fusion"):
            item["cloud_pixels"]=stereo["result"]["cloud"]["area_pixels"]
            item["inside_points"]=stereo["result"]["cloud"].get("inside_points",item["cloud_pixels"])
        item["indices"]=[indices.index(i) for i in p["indices"]]
        item["files"]={}
        for rec,roles in ((stereo,["product","direct_count","ray_error"]),(dem,["product","error"])):
            records.append(rec)
            for role in roles:
                spec=derived.registered(path,rec,role)
                item["files"][rec["kind"] if role=="product" else role]=spec["id"]
                files.append(spec)
        if any(f["role"]=="disparity_difference" for f in stereo["files"]):
            spec=derived.registered(path,stereo,"disparity_difference")
            item["files"]["lr"]=spec["id"]
            files.append(spec)
        elif opts["maximum_lr"] is not None:
            raise ValidationError(f"第 {p['number']} 对没有左右视差互检图。请取消该门槛或排除此对")
        item["matching"]=stereo["result"].get("cloud",{}).get("disparity",{})
        groups.append(item)
    grid=source["grids"]["output"]
    n=grid["width"]*grid["height"]
    ref=lola(catalog,task) if opts["use_lola"] else None
    target=source.get("targets")
    if "target_version" in opts:
        target=production_targets.freeze(catalog.store,task["id"],opts["target_version"])
    if target:
        fills=target["settings"]["fills"]
        if (opts["fill_lola"] and "lola" not in fills) or (opts["interpolate_m"] and "interpolate" not in fills):
            raise ValidationError("该版本生产目标未允许所选补缺方法。请修改目标并保存，或关闭补缺")
    if opts["interpolate_m"]>64*grid["resolution_m"]:
        raise ValidationError(f"局部插值仅适合小内洞，请将直径调至 {64*grid['resolution_m']:g} 米以内")
    step=opts["cell_pixels"]
    while math.ceil(grid["width"]/step)*math.ceil(grid["height"]/step)>8192:
        step+=1
    warnings=["先按传感器融合，再比较两来源。"+("仅对点云尝试平移。水平超过半格、坡向不足或实测留出区未改善时不作水平改正。相机保持原版。"
                if opts["align"]=="xyz" else "改正仅限通过空间留出的垂直偏差。水平偏移留待相机复核。"),
              "角度与模型高程标准差按改正相机分区估算，像点和位置误差采用本次假设。共景及共同系统误差可能相关，不代表独立精度。"]
    if step!=opts["cell_pixels"]:
        warnings.append(f"按范围调整相机采样至每 {step} 像元一格，区内每格选 1 个有效高程位置。")
    if ref:
        warnings.append("LOLA 参考地形可能与相机或控制同源。用于配准或补缺后不能作为独立检核。")
    if opts["interpolate_m"] or opts["fill_lola"]:
        warnings.append("补缺只计完整率。差异冲突区保留待核查，不用补缺覆盖。")
    estimate=raster_bytes(grid,len(groups))+sum(sorted([im["size"] for im in images],reverse=True)[:2])
    estimate+=max(16*r["result"]["cloud"]["area_pixels"] for r in records if r["kind"]=="stereo")
    scripts=("terrain_model.py","terrain_raster.py","terrain_fusion.py","terrain_merge.py","production_raster.py","coverage_metrics.py")
    data=dict(title=f"DEM 质检与融合 · {len(groups)} 对",grids=dict(output=grid),images=images,reference=ref,
              warnings=warnings,estimate=estimate,upstream=derived.freeze_parent(path,state,records,files),
              camera_solution=solution,groups=groups,cell_pixels=step,geometry=height_native.describe(report),
              algorithm={k:digest(Path(__file__).with_name(k)) for k in scripts})
    if opts.get("point_fusion"):
        data["algorithm"]["terrain_points.py"]=digest(Path(__file__).with_name("terrain_points.py"))
        data["estimate"]+=point_bytes(grid,[g["cloud_pixels"] for g in groups],[g["inside_points"] for g in groups])
        data["title"]+=" · 逐点联合"
        warnings.append("只用筛后真实落点。输出按像对追溯的联合点表，保留中心无落点的空白。逐点表需要额外存储，仅本机运行。")
    if "weighting" in opts:
        if {g["sensor"] for g in groups}!={"nac","shadowcam"}:
            raise ValidationError("局部跨源调权需要同时勾选 NAC 和 ShadowCam 的同源像对。单源请用默认权重")
        for script in ("terrain_weighting.py","terrain_prior.py"):
            data["algorithm"][script]=digest(Path(__file__).with_name(script))
        data["estimate"]+=n*24
        data["title"]+=" · 局部调权试验"
        warnings.append("仅调整两源一致区的相对权重。配准、几何或质量证据不足时沿用默认结果。"
                        "冲突候选单独显示，纯立体与最终地形继续留空。")
        if "weight_base" in opts:
            from .terrain_prior import freeze
            source=freeze(catalog.store.data_dir,task["id"],opts,data)
            data["weight_source"]=source
            data["estimate"]+=sum(f["size"] for f in source["source"]["files"])
            warnings.append("沿用所选双源基线的逐对质检栅格，核验文件摘要后复制，不重复投影或匹配。")
            if "tune" in source:
                fit=source["tune"]
                warnings.append(f"仅用调参组 {fit['orbits']} 轨、{fit['points']} 个共同光斑。"
                                +("支撑不足，回退对称先验 0.5。" if fit["fallback"] else
                                  f"按轨等权，NAC 先验 {fit['prior']:.4f}。")
                                +"这些光斑已参与调参，以后只能作同点对照。")
                if "rematch" in opts:
                    warnings.append("重匹配后继续使用先前拟合的先验，需重新验证。")
    from .terrain_groups import check_splits
    tuned=data.get("weight_source",{}).get("tune",{}).get("laser")
    if preflight:=check_splits(dict(binding=solution["binding"],laser_split=split),tuned):
        data["laser_preflight"]=preflight
        warnings.insert(0,preflight["message"])
    if target:
        data["targets"]=target
    return data


def steps(plan):
    items=[]
    for j,p in enumerate(plan["groups"]):
        label=" ＋ ".join(plan["images"][i]["product_id"] for i in p["indices"])
        items.append(dict(id="review-"+p["id"],kind="terrain_pair",index=None,scene_indices=p["indices"],
                          group=j,tools=["python"],label=f"第 {p['number']} 对 · 直接支撑和相机几何 · {label}",dependencies=[]))
    items.append(dict(id="merged",kind="dem",index=None,tools=["python"],label="分源复核与 DEM 融合",
                      dependencies=[i["id"] for i in items]))
    return items


def request(ctx,paths):
    from . import camera_native, height_native
    from .production import digest,directory,artifact
    from .production_inputs import check_source
    plan=ctx.plan
    for name,val in plan["algorithm"].items():
        if digest(Path(__file__).with_name(name))!=val:
            raise ValidationError("融合程序已经变化，请重新检查方案")
    if "rework" in plan:
        ref=plan["reference"]
        return dict(reference=str(check_source(ref)) if ref else None), "rework_raster.py"
    if ctx.step["kind"]=="terrain_pair":
        group=plan["groups"][ctx.step["group"]]
        runtime=camera_native.Runtime(ctx.work,plan["geometry"],ctx.poll)
        ctx.save(activity=ctx.step["label"]+" · 核验相机与地形")
        height_native.build(runtime)
        inputs=[]
        for i,index in enumerate(group["indices"]):
            im=plan["images"][index]
            cam=plan["camera_solution"]["updated"][index]
            shift=cam.get("adjustment",{}).get("translation_m",[0.,0.,0.])
            name=f"scene-{i}.cub"
            ctx.input(im,name)
            inputs.append(dict(samples=im["samples"],lines=im["lines"],name=name,shift=shift))
        sources={k:paths[v] for k,v in group["files"].items()}
        req=dict(images=inputs,files=sources,cell_pixels=plan["cell_pixels"],group=group)
        if "source_run" in group:
            from .terrain_groups import offset
            native=plan["source_grids"][group["source_run"]]
            req.update(native_grid=native,offset=offset(plan["grids"]["output"],native))
        return req,"terrain_raster.py"
    reports={s["id"]:s for s in ctx.state["completed"]}
    items=[]
    for p,key in zip(plan["groups"],ctx.parents,strict=True):
        folder=directory(ctx.run/"results",key)
        files={item["role"]:str(artifact(folder,item,full=True,poll=ctx.poll))
               for item in reports[key]["files"] if item["role"]!="preview"}
        items.append(dict(p,files=files,pixels=reports[key]["result"]["raster"]["valid_pixels"]))
    ref=plan["reference"]
    req=dict(groups=items,reference=str(check_source(ref)) if ref else None)
    if plan.get("source_grids"):
        from .terrain_groups import offset
        req["group_scopes"]=[dict(run=key,grid=native,offset=offset(plan["grids"]["output"],native))
                            for key,native in plan["source_grids"].items()]
    if "weighting" in ctx.opts:
        req["nac_prior"]=plan.get("weight_source",{}).get("prior",.5)
    return req,"terrain_raster.py"

