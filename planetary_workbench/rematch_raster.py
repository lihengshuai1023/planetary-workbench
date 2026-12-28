"""Branch replacement on the registered DEM grid, never in epipolar space."""
from pathlib import Path
import json
import sys

import numpy as np
from osgeo import gdal

if __package__:
    from . import terrain_raster as tr, production_raster as geo
else:
    sys.path.insert(0,str(Path(__file__).resolve().parent))
    import terrain_raster as tr
    import production_raster as geo

ROLES=("product","accepted","mean-ray","mean-lr","angle","sigma","quality","risks","scatter")


def region(window,core):
    l,t,w,h=window
    x,y,a,b=core
    i,j=l+np.arange(w),t+np.arange(h)
    return ((i>=x)&(i<x+a))[None,:]&((j>=y)&(j<y+b))[:,None]


def flagged(dataset,win,target):
    flags,known=geo.pixels(dataset,win)
    code=np.where(known,flags,0).astype("u4")
    return ((code & target["include"])!=0)&((code & target["exclude"])==0)


def _origins(target,grid):
    if not target or "origin_band" not in target:
        return None
    if __package__:
        from .rework_raster import registered
    else:
        from rework_raster import registered
    ds=registered(target["origins"],"cloud_origins",grid)
    i=target["origin_band"]
    if (ds.GetMetadataItem("WORKBENCH_PRODUCT")!="cloud_origins" or not 1<=i<=ds.RasterCount
            or ds.GetRasterBand(i).GetDescription()!=target["pair"]
            or ds.GetRasterBand(i).GetNoDataValue()!=4294967295):
        raise ValueError("点云原格对应图与所选像对不一致，请重新核对来源")
    return ds


def _expanded(win,grid):
    x,y,w,h=win
    l,t=max(0,x-1),max(0,y-1)
    return (l,t,min(x+w+1,grid["width"])-l,min(y+h+1,grid["height"])-t)


def _inverse(win,grid,core,target,risks,domain,origins):
    """Select raw measurements that reached the flagged destination cells.

    Each destination stores a 3 by 3 inverse stencil. Read one neighbouring
    cell across each tile boundary. Count destinations only in this tile's
    core, and deduplicate source pixels reached from multiple destinations.
    """
    x,y,w,h=win
    halo=_expanded(win,grid)
    l,t,_,_=halo
    flagged_cells=region(halo,core)&flagged(risks,halo,target)
    if domain is not None:
        flagged_cells&=geo.pixels(domain,halo)[1]
    bits=origins.GetRasterBand(target["origin_band"]).ReadAsArray(*halo)
    valid=bits!=4294967295
    if np.any(valid&((bits==0)|(bits>511))):
        raise ValueError("原始量测格的追溯标记无效，未覆盖原量测")
    used=flagged_cells&valid
    out=np.zeros((h,w),dtype=bool)
    for k in range(9):
        rows,cols=np.nonzero(used&((bits & (1<<k))!=0))
        if not len(rows):
            continue
        rows+=t-y+k//3-1
        cols+=l-x+k%3-1
        take=(rows>=0)&(rows<h)&(cols>=0)&(cols<w)
        out[rows[take],cols[take]]=True
    own=region(halo,win)
    return out,int((own&flagged_cells).sum()),int((own&used).sum())


def preview(req):
    """Parent risk rasters have NoData outside the AOI, including interior rings."""
    g=req["grid"]
    target=req["target"]
    masks=tr.aligned(target["risks"],g)
    domain=tr.aligned(target["domain"],g) if target.get("domain") else None
    old=tr.aligned(target["product"],g)
    core=req["window"]
    origins=_origins(target,g)
    x,y,w,h=_expanded(core,g) if origins else core
    total=participating=outside=0
    bounds=None
    cells=valid=0
    for j in range(y,y+h,512):
        for i in range(x,x+w,512):
            win=(i,j,min(x+w-i,512),min(y+h-j,512))
            if origins:
                chosen,raw,used=_inverse(win,g,core,target,masks,domain,origins)
                total+=raw
                participating+=used
                outside+=int((chosen&~region(win,core)).sum())
                bounds=_include(bounds,win,chosen)
            else:
                chosen=flagged(masks,win,target)
                if domain is not None:
                    chosen&=geo.pixels(domain,win)[1]
            if chosen.any():
                cells+=int(chosen.sum())
                valid+=int((geo.pixels(old,win)[1]&chosen).sum())
    info=dict(pixels=cells,valid=valid,missing=cells-valid)
    if origins:
        if cells!=valid or bool(cells)!=bool(participating):
            raise ValueError("反查到的原格与本对筛后量测不符，请重建融合对照")
        info.update(destination_pixels=total,supported_targets=participating,outside=outside,
                    source_window=bounds,move_m=target["move_m"])
    return info


def choose(strategy,area,inside,old,new,mask=None):
    if strategy in ("cross","nac","shadowcam","weak","outliers"):
        if mask is None:
            raise ValueError("缺少原版风险掩膜，不能扩大到整框重匹配")
        return area&inside&mask
    if strategy not in ("full","replace","holes"):
        raise ValueError("未声明像对量测替换规则")
    active=area&inside
    if strategy=="holes":
        active=active&new&~old
    return active


def counts():
    return dict(reused=0,chosen=0,gained=0,lost=0,both=0,changed=0,changed_outside=0,
                chosen_valid=0,bias_sum=0.,max_abs=0.,sum_sq=0.)


def measure(stats,old,ok,new,valid,active,area,inside):
    common=ok&valid&area
    delta=new[common].astype(float)-old[common].astype(float)
    changed=(ok^valid | (ok&valid&(old!=new)))&area
    for k,a in (("gained",~ok&valid&area),("lost",ok&~valid&area),("both",common),
                ("changed",changed),("changed_outside",changed&~inside),
                ("reused",area&~active),("chosen",area&active),("chosen_valid",area&active&valid)):
        stats[k]+=int(a.sum())
    if delta.size:
        stats["sum_sq"]+=float(delta@delta)
        stats["bias_sum"]+=float(delta.sum())
        stats["max_abs"]=max(stats["max_abs"],float(np.abs(delta).max()))


def finish(s):
    if s["both"]:
        s["rmse"]=(s.pop("sum_sq")/s["both"])**.5
        s["bias"]=s.pop("bias_sum")/s["both"]
    else:
        s.pop("sum_sq");s.pop("bias_sum")
        s.update(bias=None,rmse=None,max_abs=None)
    return s


def patched(req,rec):
    g=req["grid"]
    op=req["patch"]
    parent=op["old"]
    files={role:name for name,role in rec["files"]}
    old={k:tr.aligned(parent[k],g) for k in ROLES}
    current={}
    for k in ROLES:
        path=files[k]
        if Path(path).resolve().parent!=Path.cwd() or Path(path).is_symlink():
            raise ValueError("只能写入独立运行新生成的筛选栅格")
        tr.aligned(path,g)
        current[k]=gdal.OpenEx(path,gdal.OF_RASTER|gdal.OF_UPDATE,allowed_drivers=["GTiff"])
        a,b=old[k].GetRasterBand(1),current[k].GetRasterBand(1)
        if a.GetNoDataValue()!=b.GetNoDataValue() or a.DataType!=b.DataType:
            raise ValueError("原有支撑图的无效值或类型不一致，请重新构建像对")
    del a,b
    history=tr.aligned(parent["match_generation"],g) if "match_generation" in parent else None
    versions=tr.layer("match-generation.tif",g,"match_generation",req["run_id"],gdal.GDT_UInt32)
    mask=tr.aligned("area.tif",g)
    stats=counts()
    area_total=0
    supported=retained=destinations=participating=outside=0
    bounds=None
    target=op.get("target")
    origins=_origins(target,g)
    risks=tr.aligned(target["risks"],g) if target else None
    domain=tr.aligned(op["domain"],g) if op.get("domain") else None
    prior=0
    for win,_,_ in tr.tiles(g):
        x,y,w,h=win
        start,ok=geo.pixels(old["product"],win)
        candidate,valid=geo.pixels(current["product"],win)
        inside=region(win,op["window"])
        if domain is not None:
            inside&=geo.pixels(domain,win)[1]
        area=mask.ReadAsArray(*win)==1
        area_total+=int((area&inside).sum())
        selected=None
        if origins:
            selected,raw,used=_inverse(win,g,op["window"],target,risks,domain,origins)
            destinations+=raw
            participating+=used
            outside+=int((selected&~region(win,op["window"])).sum())
            bounds=_include(bounds,win,selected)
            if np.any(selected&~(area&ok)):
                raise ValueError("原始量测位置超出该对支撑范围")
            inside=selected
        elif target:
            selected=flagged(risks,win,target) if inside.any() else inside
        active=choose(op["strategy"],area,inside,ok,valid,selected)
        prior+=int((active&ok).sum())
        version=history.ReadAsArray(*win) if history else np.zeros((h,w),dtype="u4")
        tr.write(versions,x,y,np.where(active,op["generation"],version),area)
        if not active.all():
            for k in ROLES:
                band=current[k].GetRasterBand(1)
                data=band.ReadAsArray(*win)
                data[~active]=old[k].ReadAsArray(*win)[~active]
                band.WriteArray(data,x,y)
            del band
        after,final=geo.pixels(current["product"],win)
        measure(stats,start,ok,after,final,active,area,active if target else inside)
        n=current["accepted"].ReadAsArray(*win)
        supported+=int(np.count_nonzero(area&final&(n>0)))
        retained+=int(n[area&final].sum(dtype="uint64"))
        if np.any(final!=np.where(active,valid,ok)) or np.any(final&(after!=np.where(active,candidate,start))):
            raise ValueError("替换后回读的像对高程与来源不符")
    if target and (stats["chosen"]!=target["expected"]["pixels"] or prior!=target["expected"]["valid"]):
        raise ValueError("风险掩膜与预演格数不一致，未采用本次结果")
    if origins and any(target["expected"][k]!=v for k,v in
           dict(destination_pixels=destinations,supported_targets=participating,outside=outside,source_window=bounds).items()):
        raise ValueError("配准后的冲突格与原量测格的对应关系已变化，请重新预演")
    if not area_total or stats["changed_outside"]:
        raise ValueError("待替换范围没有区内像元或改变了框外的原始对内量测")
    for k in ROLES:
        current.pop(k).FlushCache()
    versions=None
    if req.get("options",{}).get("point_fusion"):
        if not parent.get("screened_points") or not files.get("screened_points"):
            raise ValueError("原版缺少已核验的逐点表，不能合并重匹配点云")
        merged_points=tr.point_module().replace_generation(
            parent["screened_points"],"match-generation.tif",g,op["generation"])
        if merged_points!=retained:
            raise ValueError("重匹配后点表的记录数与合并后的有效格落点不一致")
    if "preview" in files:
        Path(files["preview"]).unlink()
    rec["files"]=[x for x in rec["files"] if x[1]!="preview"]+[["match-generation.tif","match_generation"]]
    raster=tr.stats_for(files["product"],g,mask,allow_empty=True)
    if raster["valid_pixels"]!=stats["both"]+stats["gained"]:
        raise ValueError("新旧像对的覆盖增减与独立回读不一致")
    if raster["valid_pixels"] and (pic:=geo.preview(tr.aligned(files["product"],g))):
        rec["files"].append(["preview.png","preview"])
        raster["preview"]=pic
    rec.update(raster=raster,rematched=dict(generation=op["generation"],method=op["method"],
               strategy=op["strategy"],core=op["window"],source=op["source"],direct=supported,
               delta=finish(stats),eligible_area=area_total))
    if target:
        rec["rematched"]["target"]=target["expected"]
    if req.get("options",{}).get("point_fusion"):
        rec["rematched"]["screened_points"]=merged_points
    rec["screening"]["scope"]="candidate"
    return rec


def conflict_delta(old,new,stereo,inside,area):
    """Loss of conflict evidence alone does not mean the DEM has recovered."""
    original=area&inside&old
    cleared=original&~new
    introduced=area&~old&new
    return dict(original=int(original.sum()),remaining=int((original&new).sum()),
                with_stereo=int((cleared&stereo).sum()),without_stereo=int((cleared&~stereo).sum()),
                new_inside=int((introduced&inside).sum()),new_outside=int((introduced&~inside).sum()))


def _include(box,win,different):
    """Union of changed cell edges, including the rim outside the AOI mask."""
    rows=np.flatnonzero(different.any(axis=1))
    if not rows.size:
        return box
    cols=np.flatnonzero(different.any(axis=0))
    x,y=win[:2]
    left,top=x+int(cols[0]),y+int(rows[0])
    right,bottom=x+int(cols[-1])+1,y+int(rows[-1])+1
    if box:
        left,top=min(box[0],left),min(box[1],top)
        right,bottom=max(box[0]+box[2],right),max(box[1]+box[3],bottom)
    return [left,top,right-left,bottom-top]


def change(req,rec):
    grid=req["grid"]
    op=req["patch"]
    if "edits" in op:
        if __package__:
            from .rematch_protect import restore
        else:
            from rematch_protect import restore
        rec=restore(req,rec)
    files={role:name for name,role in rec["files"]}
    results={}
    footprints={}
    compare=op.get("conflict")
    domain=tr.aligned(op["domain"],grid) if op.get("domain") else None
    if compare:
        counts_by_flag={}
        after_bit=rec["fusion"]["flags"][op["strategy"]+"_conflict"]
        stereo=tr.aligned(files["stereo"],grid)
    for k in ("product","stereo","risks","fill","support"):
        before=tr.aligned(op["old"][k],grid)
        after=tr.aligned(files[k],grid)
        mask=tr.aligned("area.tif",grid)
        stats=counts()
        bounds=None
        inspected=changed=0
        for win,_,_ in tr.tiles(grid):
            old,ok=geo.pixels(before,win)
            new,valid=geo.pixels(after,win)
            difference=(ok^valid)|(ok&valid&(old!=new))
            bounds=_include(bounds,win,difference)
            inspected+=difference.size
            changed+=int(difference.sum())
            area=mask.ReadAsArray(*win)==1
            inside=region(win,op["window"])
            if domain is not None:
                inside&=geo.pixels(domain,win)[1]
            measure(stats,old,ok,new,valid,area,area,inside)
            if compare and k=="risks":
                a=(np.where(ok,old,0).astype("u4")&compare["before"])!=0
                b=(np.where(valid,new,0).astype("u4")&after_bit)!=0
                if (area&~(ok&valid)).any():
                    raise ValueError("原版或新版缺少区内风险证据，无法核对冲突变化")
                delta=conflict_delta(a,b,geo.pixels(stereo,win)[1],inside,area)
                for key,num in delta.items():
                    counts_by_flag[key]=counts_by_flag.get(key,0)+num
        data=finish(stats)
        footprints[k]=dict(inspected=inspected,changed=changed,window=bounds)
        results[k]={p:v for p,v in data.items() if p in ("gained","lost","changed","changed_outside","both")
                    or (k in ("product","stereo") and p in ("rmse","max_abs","bias"))}
    if compare:
        if counts_by_flag["original"]!=compare["pixels"]:
            raise ValueError("重融核对的原冲突格数与预演不符")
        rec["rematch_conflicts"]=counts_by_flag
    rec["rematch_delta"]=results
    rec["rematch_extent"]=dict(version=1,source=op["source"],roles=footprints)
    return rec


if __name__=="__main__":
    gdal.UseExceptions()
    data=json.loads(Path("request.json").read_text(encoding="utf-8"))
    if data["kind"]=="terrain_pair":
        result=patched(data,tr.review(data))
    else:
        from terrain_merge import merge
        result=change(data,merge(data))
    Path("result.json").write_text(json.dumps(result,allow_nan=False,ensure_ascii=False),encoding="utf-8")
