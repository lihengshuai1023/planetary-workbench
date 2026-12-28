"""Scientific child for spatial rework. Inputs stay read-only.

All new grids are materialised in the child job, including unaltered blocks.
Verify copied blocks by reading them back; never update an upstream TIFF.
"""
from collections import defaultdict
import csv
import hashlib
import json
import math
from pathlib import Path
import shutil
import sys

import numpy as np
from osgeo import gdal
from scipy import ndimage as ndi

if __package__:
    from . import terrain_raster as tr,production_raster as geo,terrain_merge as tm
else:
    sys.path.insert(0,str(Path(__file__).resolve().parent))
    import terrain_raster as tr
    import production_raster as geo
    import terrain_merge as tm


def overlaps(a,b):
    x,y,w,h=a
    l,t,m,n=b
    return x<l+m and l<x+w and y<t+n and t<y+h


def subset(win,selection):
    x,y,w,h=win
    l,t,m,n=selection
    yy,xx=np.ogrid[y:y+h,x:x+w]
    return (xx>=l)&(xx<l+m)&(yy>=t)&(yy<t+n)


def load_display(req,inputs):
    """Reuse the global radiometry and the original registration experiment.

    Local masks may remove an existing contributor but cannot improve the
    registration verdict of a block. New views require full production.
    """
    data=req["rework"]
    info,files=data["statistics"],data["files"]
    grid=req["grid"]
    series=defaultdict(list)
    for i,(scene,stat) in enumerate(zip(inputs,info["sources"],strict=True)):
        if (stat["step"]!=scene.meta["step"] or stat["product"]!=scene.meta["product"] or
                stat["series"]!=scene.meta["series"]):
            raise ValueError("父版标识与正射输入不一致")
        series[stat["series"]].append(i)
        scene.stats={k:stat[k] for k in ("low","median","high","noise","samples","sample_step_px")}
        scene.tone={k:stat[k] for k in ("zero","range")}
        scene.offset=stat["offset"]
        scene.options=dict(scene.options,rules=scene.options["rules"]+data["edits"])
    local=info["registration"]
    step=local["block_px"]
    shape=tuple(math.ceil(grid[k]/step) for k in ("height","width"))
    shutil.copyfile(files["registration_table"],"registration.csv")
    if "registration_grid" in files:
        status=np.loadtxt(files["registration_grid"],dtype="uint8",delimiter=",",ndmin=2)
    else:
        if local["skipped_blocks"]:
            raise ValueError("旧版配准检查没有完整的网格记录")
        status=np.zeros(shape,"u1")
        with open("registration.csv",encoding="utf8",newline="") as f:
            for row in csv.DictReader(f):
                index=int(row["row0"])//step,int(row["column0"])//step
                status[index]=max(status[index],{"agree":1,"unknown":2,"risk":3}[row["status"]])
    if status.shape!=shape or local["cells"]!={name:int((status==i).sum()) for i,name
                                              in enumerate(("alone","agree","unknown","risk"))}:
        raise ValueError("全局配准记录与父版本不一致")
    return series,status,local


def coarse_selection(req):
    r=req["rework"]
    if r["full_replay"]:
        return None
    grid=req["grid"]
    x,y,w,h=r["tiled"]
    # Label votes, quality, quantisation and at most ten ICM half sweeps.
    radius=r["statistics"]["cell_px"]*12+2*req["options"]["feather_px"]+8
    if req["options"].get("blend")=="adaptive":
        radius+=36
    l,t=max(0,x-radius),max(0,y-radius)
    return [l,t,min(x+w+radius,grid["width"])-l,min(y+h+radius,grid["height"])-t]


def registered(path,role,grid):
    if role not in ("weights","cloud_heights","cloud_counts","cloud_origins"):
        return tr.aligned(path,grid)
    ds=gdal.OpenEx(str(path),gdal.OF_RASTER|gdal.OF_READONLY,allowed_drivers=["GTiff"])
    from osgeo import osr
    expected=osr.SpatialReference()
    expected.ImportFromWkt(grid["wkt"])
    if (not ds or not 1<=ds.RasterCount<=256 or
            (ds.RasterXSize,ds.RasterYSize)!=(grid["width"],grid["height"]) or
            not np.allclose(ds.GetGeoTransform(),geo.geotransform(grid),atol=1.e-7,rtol=0.) or
            not ds.GetSpatialRef() or not ds.GetSpatialRef().IsSame(expected) and
            geo._projection_parameters(ds.GetSpatialRef())!=geo._projection_parameters(expected)):
        raise ValueError("父版贡献权重图与返工网格不一致")
    return ds


def reuse_display(req,layers,weights,win):
    old=req["rework"]["files"]
    out={}
    for role in layers:
        # The second pass consumes the original post-blend display, never
        # the already adjusted product copied from the previous run.
        key="unadjusted" if role=="product" and req["options"].get("transition") else role
        source=tr.aligned(old[key],req["grid"])
        data,ok=geo.pixels(source,win)
        out[role]=np.where(ok,data,0),ok
    ds=registered(old["weights"],"weights",req["grid"])
    for i in range(1,weights.RasterCount+1):
        weights.GetRasterBand(i).WriteArray(ds.GetRasterBand(i).ReadAsArray(*win),*win[:2])
    return out


def _offset(win):
    return ",".join(map(str,win)).encode("ascii")


def _seam_regions(edit):
    # A refresh also uses this auditor. It is not a new manual seam rule.
    if not edit.get("edits") or "reasons" in edit:
        return None
    rule=edit["edits"][-1]
    source=next(s for s in edit["statistics"]["sources"] if s["step"]==rule["step"])
    def counts():
        return dict(gained=0,lost=0,changed=0,switched=0,primary_before=0,primary_after=0)
    return dict(action=rule["action"],step=rule["step"],product=source["product"],label=source["id"],
                selected=counts(),surrounding=counts())


def _record_edit(report,core,affected,role,before,after,old,new):
    # Product changes and changes of source are separate observations.
    # A label can switch even if the rendered value stays exactly equal.
    if role=="product":
        masks=dict(gained=~old&new,lost=old&~new,changed=old&new&(before!=after))
    elif role=="source":
        labels=report["label"]
        masks=dict(switched=old&new&(before>0)&(after>0)&(before!=after),
                   primary_before=old&(before==labels),primary_after=new&(after==labels))
    else:
        return
    for group,inside in (("selected",core),("surrounding",affected&~core)):
        for name,mask in masks.items():
            report[group][name]+=int(np.count_nonzero(inside&mask))


def _source_identity(registry):
    """Bind the original layers to a single read-only review request."""
    def signature(name):
        path=Path(name).absolute()
        st=path.stat()
        return (path,st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns)
    return {role:signature(path) for role,path in registry.items() if str(path).endswith(".tif")}


def _check_sources(registry,identity):
    if identity is not None and identity!=_source_identity(registry):
        raise ValueError("返工期间原始图层已变化，请重新核对父版本")


def audit(req,files,*,original=None,identity=None):
    """Per-window hashes cover all roles and bands, including masks.

    Pixel presence changes are reported only for the product, never inferred
    from zero values. Compare every unmodified cell even in partial blocks.
    """
    r=req["rework"]
    old=r["files"]
    g=req["grid"]
    names={role:path for path,role in files if path.endswith(".tif")}
    if {k for k,v in old.items() if v.endswith(".tif")}!=set(names):
        raise ValueError("返工前后图层清单不同，不能复用")
    result=dict(changed=0,gained=0,lost=0,stable=0,changed_layers={},unchanged_tiles=0,
                blocks=r["blocks"],recomputed=r["recompute"],verified=0)
    seam=_seam_regions(r)
    if seam:
        if __package__:
            from .dom_model import polygon_mask
        else:
            from dom_model import polygon_mask
        result["seam_edit"]=seam
    # Reuse only handles checked on this grid before editing. New layers are
    # always reopened. Inspect all input/output pixels, masks and bands below.
    _check_sources(old,identity)
    before={}
    if original and identity is not None:
        for key,ds in original.items():
            if key in names and ds.RasterCount==1 and ds.GetFileList()==[str(old[key])]:
                before[key]=ds
    before.update({k:registered(old[k],k,g) for k in names if k not in before})
    after={k:registered(name,k,g) for k,name in names.items()}
    with open("tile-audit.csv","w",newline="",encoding="utf8") as f:
        rows=csv.writer(f)
        rows.writerow(["column0","row0","width","height","operation","source_sha256","output_sha256","changed_cells"])
        for win,_,_ in tr.tiles(g,edge=r["edge"]):
            affected=subset(win,r["affected"])
            recompute=r["full_replay"] or overlaps(win,r["affected"])
            core=None
            if seam and affected.any():
                core=polygon_mask(r["edits"][-1]["vertices"],g,win)&affected
            changed=np.zeros_like(affected)
            h1,h2=hashlib.sha256(_offset(win)),hashlib.sha256(_offset(win))
            for role in sorted(names):
                a,b=before[role],after[role]
                if a.RasterCount!=b.RasterCount:
                    raise ValueError("返工前后波段数不同")
                different=np.zeros_like(affected)
                for i in range(1,a.RasterCount+1):
                    first=a.GetRasterBand(i)
                    second=b.GetRasterBand(i)
                    if (first.DataType!=second.DataType or first.GetNoDataValue()!=second.GetNoDataValue()
                            or first.GetDescription()!=second.GetDescription() or first.GetUnitType()!=second.GetUnitType()):
                        raise ValueError("原始和目标图层波段或单位不一致 "+role)
                    z0,z1=first.ReadAsArray(*win),second.ReadAsArray(*win)
                    d0=first.GetMaskBand().ReadAsArray(*win)
                    d1=second.GetMaskBand().ReadAsArray(*win)
                    different|=(z0!=z1)|(d0!=d1)
                    for hh,z,m in ((h1,z0,d0),(h2,z1,d1)):
                        hh.update((role+"/"+str(i)).encode())
                        hh.update(z.tobytes())
                        hh.update(m.tobytes())
                    if core is not None and role in ("source","product"):
                        _record_edit(seam,core,affected,role,z0,z1,d0!=0,d1!=0)
                    if role=="product":
                        m0,m1=d0!=0,d1!=0
                        result["gained"]+=int((~m0&m1).sum())
                        result["lost"]+=int((m0&~m1).sum())
                        result["stable"]+=int((m0&m1&(z0==z1)).sum())
                        result["changed"]+=int((m0&m1&(z0!=z1)).sum())
                if (role=="product" and "project" in r and not r["full_replay"]
                        and (different&~subset(win,r["project"])).any()):
                    raise ValueError("正射变化超出预计插值范围，请改用整幅恢复原始分块")
                if (different&~affected).any():
                    raise ValueError("发现影响范围之外的变化，已停止提交。请检查 "+role+" 并改用完整方案")
                if different.any():
                    result["changed_layers"][role]=result["changed_layers"].get(role,0)+int(different.sum())
                changed|=different
            if not recompute and h1.digest()!=h2.digest():
                raise ValueError("未改块原值校验失败，原版未修改")
            result["verified"]+=1
            result["unchanged_tiles"]+=int(not changed.any())
            rows.writerow([*win,"recompute" if recompute else "reuse",h1.hexdigest(),h2.hexdigest(),int(changed.sum())])
    if seam:
        if any(seam["selected"][k]+seam["surrounding"][k]!=result[k] for k in ("changed","gained","lost")):
            raise ValueError("手绘区域和周边变化与整图核对不一致，请检查影响范围")
        if "support" in r and r["support"].get("primary") is not None:
            if r["support"]["primary"]!=seam["selected"]["primary_before"]:
                raise ValueError("圈内原主景数量与预演不一致，请重新核对父版和边界")
    if result["verified"]!=r["blocks"]:
        raise ValueError("未核验全部返工块")
    _check_sources(old,identity)
    files.append(["tile-audit.csv","tile_audit"])
    return result


def _fill_tile(arrays,original,win,expanded,core,area,op,g,reference,conflict):
    """Use precisely the same frozen pure-stereo support in preview and execution."""
    height,source,fill=(arrays[k] for k in ("product","source","fill"))
    action=op["action"]
    z=tm.read(original["stereo"],expanded)
    select=subset(expanded,op["window"])
    blocked=(original["risks"].ReadAsArray(*expanded)&(1|2|4|128))!=0
    target=select[core]&area[core]
    candidate=target&~np.isfinite(z[core])
    protected=candidate&(blocked[core]|(fill==4))
    if action=="clear":
        apply=candidate&np.isin(fill,[1,2])
        height[apply]=geo.NODATA
        source[apply]=0
        fill[apply]=0
    elif action=="interpolate":
        # Valid original boundary measurements may support the fit from outside.
        local=tm.interpolate(z,area,blocked|(~select&~np.isfinite(z)),op["diameter_m"],
                             g["resolution_m"],conflict)[core]
        apply=candidate&np.isfinite(local)&~protected
        height[apply]=local[apply]
        source[apply]=4
        fill[apply]=1
    elif action=="lola":
        local=tm.read(reference,win)
        apply=candidate&~protected&np.isfinite(local)
        if (np.abs(local[apply])>25000).any():
            raise ValueError("LOLA 高程超出 ±25 km，请核对单位和基准")
        height[apply]=local[apply]
        source[apply]=5
        fill[apply]=2
    else:
        raise ValueError("无法识别局部补缺方法")
    return target,candidate,protected


def preview_fill(req):
    """Read only tiles intersecting the edit. No derived product is materialised."""
    if __package__:
        from .result_raster import area_for
    else:
        from result_raster import area_for
    g,op=req["grid"],req["operation"]
    layers={k:tr.aligned(req["layers"][k],g) for k in ("product","source","fill","stereo","risks")}
    reference=geo.align(req["reference"],g,"lola") if op["action"]=="lola" else None
    counts=dict.fromkeys(("area","void","protected","previous_fill","gained","lost","changed","retagged"),0)
    for win,expanded,core in tr.tiles(g,edge=req["edge"],margin=req["halo"]):
        if not overlaps(win,op["window"]):
            continue
        area=area_for(g,expanded)
        before,valid=geo.pixels(layers["product"],win)
        prior=layers["fill"].ReadAsArray(*win)
        arrays=dict(product=before.copy(),source=layers["source"].ReadAsArray(*win),fill=prior.copy())
        target,void,protected=_fill_tile(arrays,layers,win,expanded,core,area,op,g,reference,req["conflict_m"])
        after=arrays["product"]
        present=np.isfinite(after)&(np.abs(after)<1e29)
        for key,mask in dict(area=target,void=void,protected=protected,previous_fill=np.isin(prior,[1,2]),
                             gained=~valid&present,lost=valid&~present,changed=valid&present&(after!=before),
                             retagged=valid&present&(prior!=arrays["fill"])).items():
            counts[key]+=int((target&mask).sum())
    return counts


def repair_heights(req):
    g=req["grid"]
    r=req["rework"]
    op=req["options"]["rework"]
    registry=r["files"]
    identity=_source_identity(registry)
    # These evidence layers are scientific results of the original stereo
    # run. Keep the generating run id, bands, metadata, and values intact.
    files=[]
    for role,path in registry.items():
        if role in ("product","source","fill","tile_audit"):
            continue
        if not path.endswith(".tif") and not (role=="joint_points" and Path(path).name=="joint-points.csv"):
            raise ValueError("额外的 DEM 依据不可识别，请从完整方案返工")
        name=Path(path).name
        shutil.copyfile(path,name)
        files.append([name,role])
    action=r["action"]
    reviewed="reviewed" in r["statistics"]
    manual=action in ("accept","revoke")
    if manual or reviewed:
        if __package__:
            from . import terrain_review as review
        else:
            import terrain_review as review
        totals=dict.fromkeys(review.SOURCE,0)
        if manual:
            if (op["action"]!=action or op["window"]!=r["window"] or not r.get("conflict_edit") or
                    r["conflict_edit"]["sensor"]!=op["sensor"] or r["conflict_edit"]["action"]!=action):
                raise ValueError("冲突复核与已确认的方案不同，请重新预演")
            original=review.open_layers(registry,g)
            changed=0
    if not manual:
        original={k:tr.aligned(registry[k],g) for k in ("product","source","fill","stereo","support","risks")}
    _check_sources(registry,identity)
    reference=geo.align(req["reference"],g,"lola") if action=="lola" else None
    mask=geo.area_mask(g)
    names={"product":"final-DEM.tif","source":"final-source.tif","fill":"fill-mask.tif"}
    out={k:tr.layer(name,g,"dem" if k=="product" else k,req["run_id"],
                    gdal.GDT_Float32 if k=="product" else gdal.GDT_UInt32,"m" if k=="product" else None)
         for k,name in names.items()}
    if manual or reviewed:
        out["fill"].SetMetadataItem("MANUAL_REVIEW","4")
        out["source"].SetMetadataItem("REVIEWED_SOURCES","6=NAC,7=ShadowCam")
        out["product"].SetMetadataItem("REVIEW_PROVENANCE","final-source.tif")
    counts=dict(interpolation=0,lola=0)
    for win,expanded,core in tr.tiles(g,edge=r["edge"],margin=r["halo"]):
        x,y,w,h=win
        arrays={k:original[k].ReadAsArray(*win) for k in names}
        if overlaps(win,r["affected"]):
            height,source,fill=[arrays[k] for k in names]
            area=mask.ReadAsArray(*expanded)>0
            if manual:
                select=subset(expanded,r["window"])
                use,values,*_=review.selected(original,win,area[core]&select[core],op)
                changed+=int(use.sum())
                height[use]=values[use] if action=="accept" else geo.NODATA
                source[use]=review.SOURCE[op["sensor"]] if action=="accept" else 0
                fill[use]=review.REVIEWED if action=="accept" else 0
            else:
                _fill_tile(arrays,original,win,expanded,core,area,op,g,reference,req["options"]["conflict_m"])
        for k,values in arrays.items():
            out[k].GetRasterBand(1).WriteArray(values,x,y)
        counts["interpolation"]+=int((arrays["fill"]==1).sum())
        counts["lola"]+=int((arrays["fill"]==2).sum())
        if manual or reviewed:
            for sensor,code in review.SOURCE.items():
                totals[sensor]+=int((arrays["source"]==code).sum())
            if not np.array_equal(arrays["fill"]==review.REVIEWED,np.isin(arrays["source"],list(review.SOURCE.values()))):
                raise ValueError("人工复核标记与来源不符")
    for k,name in names.items():
        out.pop(k).FlushCache()
        files.append([name,k])
    stats=tr.stats_for(names["product"],g,mask,allow_empty=True)
    report=dict(r["statistics"],fill=counts)
    if manual or reviewed:
        expected=dict.fromkeys(review.SOURCE,0)
        expected.update(report.get("reviewed",{}))
        if manual:
            expected[op["sensor"]]+=changed if action=="accept" else -changed
            if not changed or changed!=r["conflict_edit"]["change"]:
                raise ValueError("冲突复核格数与预演不同，未保留修改")
        if totals!=expected:
            raise ValueError("人工复核来源与父版记录不符")
        report.update(reviewed=totals,source_codes=dict(report["source_codes"],reviewed_nac=6,reviewed_shadowcam=7))
    if stats["valid_pixels"]!=report["stereo"]["valid_pixels"]+sum(counts.values())+sum(report.get("reviewed",{}).values()):
        raise ValueError("立体、补缺和实际覆盖率不一致，请核对父版本")
    if stats["valid_pixels"] and (pic:=geo.preview(tr.aligned(names["product"],g))):
        files.append(["preview.png","preview"])
        stats["preview"]=pic
    change=audit(req,files,original=original,identity=identity)
    if "fill_preview" in r and any(change[k]!=r["fill_preview"][k] for k in ("gained","lost","changed")):
        raise ValueError("实际高程增减或改值格数与预演不一致，已停止提交。请核对原始支撑、边界和参考地形")
    if manual:
        if ((change["gained"],change["lost"],change["changed"])!=
                ((changed,0,0) if action=="accept" else (0,changed,0)) or
                change["changed_layers"]!=dict.fromkeys(names,changed)):
            raise ValueError("冲突采纳或撤回影响了其他格或证据层，未保留结果")
        change["conflict_edit"]=r["conflict_edit"]
    result=dict(files=files,raster=stats,fusion=report,unit="m",height_reference="sphere_1737400",rework=change)
    if r.get("rematch_edits"):
        # Both versioned evidence maps are copied unchanged. Later fill
        # actions do not constitute a new measurement or a new review.
        result["rematch_edits"]=r["rematch_edits"]
    return result


if __name__=="__main__":
    gdal.UseExceptions()
    gdal.SetCacheMax(256*1024**2)
    req=json.loads(Path("request.json").read_text(encoding="utf8"))
    Path("result.json").write_text(json.dumps(repair_heights(req),ensure_ascii=False,allow_nan=False),encoding="utf8")

