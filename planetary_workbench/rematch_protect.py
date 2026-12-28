"""Carry verified edits onto a freshly fused surface without touching stereo.

An edit is the set of cells actually changed, not its bounding rectangle.
The two integer evidence layers describe the most recent rematch. Later local
edits leave them intact, and their exact deltas supersede those cells on the
next rematch. Pending edits are never automatically promoted on a later pass.
"""
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from osgeo import gdal
from scipy import ndimage as ndi

if __package__:
    from . import production_raster as geo, terrain_raster as tr, terrain_merge as tm
    from . import terrain_review as review, rework_raster as edits
else:
    import production_raster as geo
    import terrain_raster as tr
    import terrain_merge as tm
    import terrain_review as review
    import rework_raster as edits


MUTABLE=("product","source","fill")
HISTORY=("edit_index","edit_review")
PAIR=("product","accepted","mean-ray","mean-lr","angle","sigma","quality","risks","scatter")
KEPT=1
STEREO=2
CONFLICT=3
EVIDENCE=4
NEIGHBOUR=5
BOUNDARY=6
CANDIDATE=7
REFERENCE=8


def _evidence(before,after,grid,roles,loaded=None):
    pairs=[]
    for role in roles:
        # Single-band review layers have already passed tr.aligned for this
        # request. Always validate other roles, including multiband evidence.
        if loaded and role in loaded[0] and role in loaded[1]:
            a,b=loaded[0][role],loaded[1][role]
        else:
            a,b=[edits.registered(row[role],role,grid) for row in (before,after)]
        if a.RasterCount!=b.RasterCount:
            raise ValueError("重匹配后证据层波段数已改变 · "+role)
        for i in range(1,a.RasterCount+1):
            la,lb=a.GetRasterBand(i),b.GetRasterBand(i)
            if (la.DataType!=lb.DataType or la.GetNoDataValue()!=lb.GetNoDataValue()
                    or la.GetUnitType()!=lb.GetUnitType() or la.GetDescription()!=lb.GetDescription()):
                raise ValueError("重匹配后证据层的数据类型、无效值或含义变化 · "+role)
        pairs.append((a,b))
    return pairs


def _different(pairs,window):
    """Compare all retained evidence, including weights and the modified pair."""
    out=np.zeros(window[2:][::-1],bool)
    for left,right in pairs:
        for i in range(1,left.RasterCount+1):
            a,b=left.GetRasterBand(i),right.GetRasterBand(i)
            out|=a.ReadAsArray(*window)!=b.ReadAsArray(*window)
            out|=a.GetMaskBand().ReadAsArray(*window)!=b.GetMaskBand().ReadAsArray(*window)
    return out


def _frame_reader(grid):
    """Bound read-only GDAL handles to one restore. Don't reuse a changed file."""
    @lru_cache(maxsize=24)
    def opened(path,identity):
        return tr.aligned(path,grid)
    def read(path):
        st=Path(path).stat()
        return opened(path,(st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns))
    return read


def _owners(info,old,read,win,area,observed):
    """Replay only the registered deltas, in order, with later edits winning."""
    ids=np.zeros(area.shape,"u4")
    status=np.zeros_like(ids)
    n=info["inherited"]
    if n:
        ids[area]=old["edit_index"].ReadAsArray(*win)[area]
        status[area]=old["edit_review"].ReadAsArray(*win)[area]
        if np.any((ids>n)|(status>REFERENCE)|((ids==0)!=(status==0))):
            raise ValueError("上次重匹配的编辑图与版本清单不一致")
        for i in np.unique(ids):
            if i:
                seen=observed[int(i)-1]
                seen["kept"]+=int(((ids==i)&(status==KEPT)).sum())
                seen["pending"]+=int(((ids==i)&(status>KEPT)).sum())
    before=info["before"]
    for j,frame in enumerate(before):
        op=info["records"][j+n]
        if not edits.overlaps(win,op["window"]):
            continue
        take=np.zeros_like(area)
        for key in MUTABLE:
            prior=read(frame[key])
            after=read(before[j+1][key]) if j+1<len(before) else old[key]
            changed=_different([(prior,after)],win)
            take|=changed
            observed[j+n][key]+=int(changed.sum())
        if (take&~(area&edits.subset(win,op["window"]))).any():
            raise ValueError("局部修改超出已核验的范围")
        ids[take]=j+n+1
        status[take]=0
    return ids,status


def _rule(op,cells,old,now,win,expanded,core,area,grid,ref,conflict):
    """Replay the original acceptance/withdrawal and hole rules on new support."""
    z,present=geo.pixels(old["product"],win)
    source=old["source"].ReadAsArray(*win)
    fill=old["fill"].ReadAsArray(*win)
    action=op["action"]
    if action in ("accept","revoke"):
        _,_,_,_,_,accepted=review.selected(old,win,cells,op)
        expect=accepted if action=="accept" else ~accepted&~present&(fill==0)&(source==0)
        _,candidate,_,_,nominated,_=review.selected(now,win,cells,op)
        eligible=nominated&(candidate==z) if action=="accept" else nominated
        reason=CANDIDATE
    elif action=="clear":
        expect=~present&(fill==0)&(source==0)
        eligible=expect
        reason=EVIDENCE
    else:
        lola=action=="lola"
        expect=present&(source==(5 if lola else 4))&(fill==(2 if lola else 1))
        if lola:
            if ref is None:
                raise ValueError("未冻结原版 LOLA 参考地形，不能复用补缺")
            proposed=tm.read(ref,win)
            reason=REFERENCE
        elif action=="interpolate":
            stereo=tm.read(now["stereo"],expanded)
            blocked=(now["risks"].ReadAsArray(*expanded)&(1|2|4|128))!=0
            outside=~edits.subset(expanded,op["window"])&~np.isfinite(stereo)
            proposed=tm.interpolate(stereo,area,blocked|outside,op["diameter_m"],
                                    grid["resolution_m"],conflict)[core]
            reason=BOUNDARY
        else:
            raise ValueError("无法复核的历史修改方式")
        eligible=np.isfinite(proposed)&(np.abs(proposed)<=25000)&(proposed.astype("f4")==z)
    if (cells&~expect).any() or (cells&geo.pixels(old["stereo"],win)[1]).any():
        raise ValueError("历史编辑与已保存的最终地形、来源或纯立体结果不一致")
    return eligible,reason


def _evaluate(info,old,now,pairs,win,expanded,core,area,grid,ref,conflict,ids,status):
    prior=status>KEPT
    active=(ids!=0)&~prior
    if not active.any():
        return
    different=_different(pairs,expanded)
    distance=ndi.distance_transform_cdt(~different,metric="chessboard")[core] if different.any() else None
    flags=now["risks"].ReadAsArray(*win)
    old_flags=old["risks"].ReadAsArray(*win)
    blocked=(flags&(1|2|4|128))!=0
    fresh=(flags&~old_flags&(1|2|4|128))!=0
    measured=geo.pixels(now["stereo"],win)[1]
    status[active]=KEPT
    for index in np.unique(ids[active]):
        op=info["records"][int(index)-1]
        cells=active&(ids==index)
        ok,reason=_rule(op,cells,old,now,win,expanded,core,area,grid,ref,conflict)
        if distance is not None:
            status[cells&(distance<=op["halo"])]=NEIGHBOUR
            status[cells&different[core]]=EVIDENCE
        status[cells&~ok]=reason
        if op["action"] in ("interpolate","lola"):
            status[cells&blocked]=CONFLICT
    status[active&fresh]=CONFLICT
    status[active&measured]=STEREO


def _summary(rows,ids,status,win):
    for i in np.unique(ids):
        if not i:
            continue
        row=rows[int(i)-1]
        select=ids==i
        row["kept"]+=int((select&(status==KEPT)).sum())
        for code in np.unique(status[select]):
            if code<=KEPT:
                continue
            rr,cc=np.nonzero(select&(status==code))
            x,y=win[0]+int(cc[0]),win[1]+int(rr[0])
            item=row["issues"].setdefault(int(code),dict(code=int(code),first=[x,y],count=0))
            item["count"]+=int(rr.size)
            row["pending"]+=int(rr.size)
            l,t=win[0]+int(cc.min()),win[1]+int(rr.min())
            right,bottom=win[0]+int(cc.max())+1,win[1]+int(rr.max())+1
            if "window" in item:
                a,b,w,h=item["window"]
                l,t=min(l,a),min(t,b)
                right,bottom=max(right,a+w),max(bottom,b+h)
            item["window"]=[l,t,right-l,bottom-t]


def _local_file(path):
    """Require the same private single-link output at the beginning and at publish."""
    file=Path(path)
    if file.resolve().parent!=Path.cwd() or file.is_symlink() or not file.is_file():
        raise ValueError("只能更新本步骤生成的独立地形文件")
    st=file.stat()
    if st.st_nlink!=1:
        raise ValueError("只能更新本步骤生成的独立地形文件")
    return st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns


def _fresh(path,ds,grid):
    band=ds.GetRasterBand(1)
    if band.DataType not in (gdal.GDT_UInt32,gdal.GDT_Float32):
        raise ValueError("当前融合结果的栅格类型与预期不符")
    out=geo.make_tiff(str(path),grid,band.DataType)
    out.SetMetadata(ds.GetMetadata())
    dst=out.GetRasterBand(1)
    # A Float32 nodata value is rounded by the driver when the TIFF reopens.
    nodata=dst.GetNoDataValue()
    if band.DataType==gdal.GDT_Float32:
        nodata=float(np.float32(nodata))
    if band.GetNoDataValue()!=nodata:
        raise ValueError("当前融合结果的无效值与预期不符")
    dst.SetMetadata(band.GetMetadata())
    dst.SetDescription(band.GetDescription())
    if band.GetUnitType():
        dst.SetUnitType(band.GetUnitType())
    return out


def _write_cell_changes(old,now,outfiles,win,status):
    use=status==KEPT
    pending=status>KEPT
    stereo=geo.pixels(now["stereo"],win)[1]
    if (use&stereo).any():
        raise ValueError("旧编辑不得覆盖新的立体量测")
    # A new stereo measurement takes precedence. On an unresolved edit,
    # keep a real void rather than quietly reinstating an automatic fill.
    blank=pending&~stereo
    out={}
    for key in MUTABLE:
        band=now[key].GetRasterBand(1)
        values=band.ReadAsArray(*win)
        if use.any() or blank.any():
            values[use]=old[key].ReadAsArray(*win)[use]
            values[blank]=band.GetNoDataValue() if key=="product" else 0
        dst=outfiles[key].GetRasterBand(1)
        dst.WriteArray(values,*win[:2])
        if not np.array_equal(dst.ReadAsArray(*win),values):
            raise ValueError("重匹配后修改格回读不一致")
        out[key]=values
    if not np.array_equal(out["fill"]==4,np.isin(out["source"],list(review.SOURCE.values()))):
        raise ValueError("人工复核来源编码与最终标记不一致")
    return out


def restore(req,rec):
    """Compare evidence on the full grid; return one local, auditable decision per changed cell."""
    # Updating previously compressed partial tiles in place can yield different
    # TIFF bytes for identical pixels. Stream each result into a new private file.
    with TemporaryDirectory(dir=Path.cwd(),prefix="carry-") as tmp:
        return _restore(req,rec,Path(tmp))


def _restore(req,rec,folder):
    op=req["patch"]
    info=op["edits"]
    records=info["records"]
    n=info["inherited"]
    if (n!=len(info["prior"]) or len(records)!=n+len(info["before"]) or not records):
        raise ValueError("重匹配编辑清单长度不一致")
    grid=req["grid"]
    old_paths=op["old"]
    files={k:path for path,k in rec["files"] if path.endswith(".tif")}
    if set(old_paths)-set(HISTORY)!=set(files):
        raise ValueError("重匹配前后融合证据层清单不一致，不能自动沿用修改")
    original_files={k:_local_file(files[k]) for k in MUTABLE}
    if len(set(original_files.values()))!=len(MUTABLE):
        raise ValueError("重匹配前的融合结果图层重复")
    manual=any(r["action"] in ("accept","revoke") for r in records)
    if manual:
        old=review.open_layers(old_paths,grid)
        now=review.open_layers(files,grid)
    else:
        old={k:tr.aligned(old_paths[k],grid) for k in (*MUTABLE,"stereo","risks")}
        now={k:tr.aligned(files[k],grid) for k in (*MUTABLE,"stereo","risks")}
    if n:
        old.update({k:tr.aligned(old_paths[k],grid) for k in HISTORY})
    pairs=_evidence(old_paths,files,grid,sorted(set(files)-set(MUTABLE)),loaded=(old,now))
    pairs+=_evidence(info["pair_before"],info["pair_after"],grid,PAIR)
    paths={k:folder/(k+".tif") for k in MUTABLE}
    outfiles={k:_fresh(paths[k],now[k],grid) for k in MUTABLE}
    mask=tr.aligned("area.tif",grid)
    ref=None
    if any(r["action"]=="lola" for r in records) and req.get("reference"):
        ref=geo.align(req["reference"],grid,"edit-reference")
    counts=dict(interpolation=0,lola=0)
    totals=dict.fromkeys(review.SOURCE,0)
    if manual:
        outfiles["fill"].SetMetadataItem("MANUAL_REVIEW","4")
        outfiles["source"].SetMetadataItem("REVIEWED_SOURCES","6=NAC,7=ShadowCam")
        outfiles["product"].SetMetadataItem("REVIEW_PROVENANCE","final-source.tif")
    layers={}
    for role in HISTORY:
        name=role.replace("_","-")+".tif"
        layers[role]=tr.layer(name,grid,role,req["run_id"],gdal.GDT_UInt32)
        rec["files"].append([name,role])
    rows=[dict(id=row["id"],action=row["action"],kept=0,pending=0,issues={}) for row in records]
    observed=[dict(kept=0,pending=0) if i<n else dict.fromkeys(MUTABLE,0) for i in range(len(records))]
    read_frame=_frame_reader(grid)
    halo=max(r["halo"] for r in records)
    for win,expanded,core in tr.tiles(grid,edge=384,margin=halo):
        area=mask.ReadAsArray(*expanded)>0
        ids,status=_owners(info,old,read_frame,win,area[core],observed)
        _evaluate(info,old,now,pairs,win,expanded,core,area,grid,ref,req["options"]["conflict_m"],ids,status)
        if np.any((ids==0)!=(status==0)):
            raise ValueError("编辑来源与复核决定不符")
        _summary(rows,ids,status,win)
        for role,values in zip(HISTORY,(ids,status),strict=True):
            tr.write(layers[role],*win[:2],values,area[core])
        out=_write_cell_changes(old,now,outfiles,win,status)
        counts["interpolation"]+=int((out["fill"]==1).sum())
        counts["lola"]+=int((out["fill"]==2).sum())
        for sensor,code in review.SOURCE.items():
            totals[sensor]+=int((out["source"]==code).sum())
    for key in MUTABLE:
        outfiles.pop(key).FlushCache()
        del now[key]
    for key in HISTORY:
        layers.pop(key).FlushCache()
    for i,(row,seen) in enumerate(zip(rows,observed,strict=True)):
        expected=info["prior"][i] if i<n else records[i]["expected"]
        if {k:v for k,v in seen.items() if v}!={k:v for k,v in expected.items() if v}:
            raise ValueError("历史编辑的实测改值数或上次核验状态与登记不符")
        row["issues"]=sorted(row["issues"].values(),key=lambda q:q["code"])
    f=rec["fusion"]
    f["fill"]=counts
    if manual:
        f["reviewed"]=totals
        f["source_codes"].update(reviewed_nac=6,reviewed_shadowcam=7)
    stats=tr.stats_for(str(paths["product"]),grid,mask,allow_empty=True)
    if stats["valid_pixels"]!=f["stereo"]["valid_pixels"]+sum(counts.values())+sum(totals.values()):
        raise ValueError("沿用编辑后纯立体、补缺、人工采纳与最终覆盖不符")
    if original_files!={k:_local_file(files[k]) for k in MUTABLE}:
        raise ValueError("本次融合结果在重匹配复核期间发生变化")
    for k in MUTABLE:
        paths[k].replace(files[k])
    rec["files"]=[row for row in rec["files"] if row[1]!="preview"]
    Path("preview.png").unlink(missing_ok=True)
    if stats["valid_pixels"] and (pic:=geo.preview(tr.aligned(files["product"],grid))):
        rec["files"].append(["preview.png","preview"])
        stats["preview"]=pic
    rec.update(raster=stats,rematch_edits=dict(version=1,rows=rows,
               kept=sum(r["kept"] for r in rows),pending=sum(r["pending"] for r in rows)))
    return rec
