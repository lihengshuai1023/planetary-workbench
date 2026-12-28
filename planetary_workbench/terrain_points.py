"""Opt-in, local-only point fusion.

The immutable per-pair tables retain projected point locations (not cell
centres), relative lunar heights and the rectified cloud pixel. Every accepted
point belongs to exactly one pair, generation and destination pixel. All large
arrays are tile-local. Camera and disparity products are never edited.
"""
from pathlib import Path
import math
import warnings

import numpy as np
from osgeo import gdal

if __package__:
    from . import terrain_raster as tr, terrain_model as model, production_raster as geo
else:
    import terrain_raster as tr
    import terrain_model as model
    import production_raster as geo


SCREEN="screened-points.csv"
JOINT="joint-points.csv"
HEADER=("x_m,y_m,height_m,ray_m,lr_px,cloud_col0,cloud_row0,generation,angle_deg,sigma_m,"
        "quality,risks,original_col0,original_row0")
FORMAT="%.17g,%.17g,%.9g,%.9g,%.9g,%d,%d,%d,%.9g,%.9g,%.9g,%d,%d,%d"
COLUMNS=len(HEADER.split(","))
CHUNK=50000


def consistent(index,heights,first,resolution):
    """Only reject an isolated return if at least three peers support it.

    Calculate the leave-one-out variance using all chunks of this cell.
    Large coherent slopes / multimodal cells retain their dispersion flag.
    """
    n,z,z2=first[:,index]
    h=heights.astype("f8")
    peers=np.maximum(n-1,1)
    mean=(z-h)/peers
    sd=np.sqrt(np.maximum(0,(z2-h*h)/peers-mean*mean))
    return (n<4)|(np.abs(h-mean)<=np.maximum(4.5*sd,2.*resolution))


def screen_table():
    Path(SCREEN).write_text(HEADER+"\n",encoding="ascii")
    return SCREEN


def save_records(key,keep,angle,sigma,quality,flags,generation,left,top):
    path=Path(f"screened-{key}.bin")
    if not path.exists():
        return
    with path.open("rb") as source, open(SCREEN,"a",encoding="ascii") as fp:
        while len(pts:=np.fromfile(source,dtype=tr.LOCATED,count=CHUNK)):
            row,col=np.divmod(pts["index"],tr.TILE)
            ok=keep[row,col]
            if not np.any(ok):
                continue
            ij=row[ok],col[ok]
            v=pts[ok]
            table=np.column_stack((v["x"],v["y"],v["h"],v["ray"],v["lr"],v["sample"],v["line"],
                                   np.full(len(v),generation),angle[ij],sigma[ij],quality[ij],flags[ij],
                                   col[ok]+left,row[ok]+top))
            np.savetxt(fp,table,fmt=FORMAT)
    path.unlink()


def read_points(path):
    with open(path,encoding="ascii") as stream:
        if stream.readline().strip()!=HEADER:
            raise ValueError("缺少逐对原始落点列，请重新生成点云质检")
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore",message="loadtxt: input contained no data")
            while True:
                a=np.loadtxt(stream,delimiter=",",ndmin=2,max_rows=CHUNK)
                if not len(a):
                    break
                if (a.shape[1]!=COLUMNS or not np.isfinite(a[:,[0,1,2,3,5,6,7,10,11,12,13]]).all()
                        or (np.abs(a[:,2])>25000).any() or (a[:,3]<0).any() or (a[:,10]<=0).any()
                        or (a[:,5:8]<0).any() or (a[:,11:]<0).any() or np.isinf(a).any()
                        or np.any(a[:,[5,6,7,11,12,13]]%1)):
                    raise ValueError("逐对点表包含异常位置、高程或质量，请核对来源")
                yield a


def locations(a,grid):
    x0,y0,x1,y1=grid["extent"]
    res=grid["resolution_m"]
    x,y=a[:,0],a[:,1]
    use=(x>=x0)&(x<x1)&(y>y0)&(y<=y1)
    c=np.minimum(np.floor((x[use]-x0)/res).astype("i8"),grid["width"]-1)
    r=np.minimum(np.floor((y1-y[use])/res).astype("i8"),grid["height"]-1)
    return r,c,use


def blocks(path,grid,move=(0.,0.)):
    """Group one input chunk by destination tile without materialising the whole cloud."""
    edge=tr.TILE
    nx=math.ceil(grid["width"]/edge)
    for a in read_points(path):
        # Native rows/columns plus the group's exact integer grid offset are
        # authoritative. Recomputing floor() in a union grid can move a point
        # exactly on a cell boundary by one cell due to floating-point roundoff.
        x0,_,_,y1=grid["extent"]
        res=grid["resolution_m"]
        c,r=a[:,12],a[:,13]
        if ((c>=grid["width"]).any() or (r>=grid["height"]).any()
                or np.any(np.abs((a[:,0]-x0)/res-c-.5)>.500001)
                or np.any(np.abs((y1-a[:,1])/res-r-.5)>.500001)):
            raise ValueError("点表位置与原像对的落格记录不一致，请复核坐标和格网")
        if np.any(move):
            a[:,:2]+=move
            r,c,use=locations(a,grid)
            if not use.all():
                a=a[use]
        else:
            r,c=r.astype("i8"),c.astype("i8")
        if not len(r):
            continue
        keys=(r//edge)*nx+(c//edge)
        perm=np.argsort(keys,kind="stable")
        ids,starts=np.unique(keys[perm],return_index=True)
        for k,start,end in zip(ids,starts,[*starts[1:],len(perm)]):
            y,x=divmod(int(k),nx)
            x*=edge
            y*=edge
            win=(x,y,min(edge,grid["width"]-x),min(edge,grid["height"]-y))
            idx=perm[start:end]
            yield win,(r[idx]-y,c[idx]-x),a[idx]


def replace_generation(old,versions,grid,generation):
    """Keep old direct measurements outside the precise accepted match mask."""
    ds=tr.aligned(versions,grid)
    target=Path("updated-points.csv")
    count=0
    with target.open("x",encoding="ascii") as fp:
        fp.write(HEADER+"\n")
        for table,new in ((old,False),(SCREEN,True)):
            for win,ij,a in blocks(table,grid):
                which,valid=geo.pixels(ds,win)
                take=valid[ij]&((which[ij]==generation)==new)
                v=a[take]
                if len(v):
                    if np.any(v[:,7]!=which[ij][take]):
                        raise ValueError("返工点云代次与实际采用掩膜不符")
                    np.savetxt(fp,v,fmt=FORMAT)
                    count+=len(v)
    target.replace(SCREEN)
    return count


def redistribute(group,grid,move,work,minimum):
    """Re-bin original horizontal positions, never interpolate counts/flags.

    Preserve the original region of this pair including cut-outs. Unknown
    geometry remains unknown even if another point has a valid estimate.
    """
    base=Path(work)/("pair-"+str(group["number"]))
    base.mkdir()
    for (x,y,_,_),_,a in blocks(group["files"]["screened_points"],grid,move):
        with (base/f"{x}-{y}.bin").open("ab") as fp:
            a.tofile(fp)
    domain=tr.aligned(group["files"]["risks"],grid)
    keys=("product","quality","sigma","angle","accepted","risks","mean-ray","mean-lr","scatter","origins")
    tmp={k:str(base/(k+".tif")) for k in keys}
    dst={k:tr.layer(v,grid,k,"trial",gdal.GDT_UInt32 if k in ("accepted","risks","origins") else gdal.GDT_Float32)
         for k,v in tmp.items()}
    total=cells=0
    for win,_,_ in tr.tiles(grid):
        x,y,w,h=win
        path=base/f"{x}-{y}.bin"
        _,area=geo.pixels(domain,win)
        n,z,z2,ray,nlr,lr,angle,sigma,quality=np.zeros((9,h*w))
        flags=np.zeros(h*w,dtype="u4")
        origins=np.zeros(h*w,dtype="u4")
        if path.exists():
            with path.open("rb") as fp:
                while len(raw:=np.fromfile(fp,dtype="f8",count=CHUNK*COLUMNS)):
                    a=raw.reshape(-1,COLUMNS)
                    row,col,use=locations(a,grid)
                    if not use.all():
                        raise ValueError("点云配准后出现越界的临时记录")
                    idx=(row-y)*w+col-x
                    for acc,value in ((n,None),(z,a[:,2]),(z2,a[:,2]**2),(ray,a[:,3]),
                                      (nlr,np.isfinite(a[:,4])),(lr,np.nan_to_num(a[:,4])),
                                      (angle,a[:,8]),(sigma,a[:,9]),(quality,a[:,10])):
                        acc+=np.bincount(idx,weights=value,minlength=h*w)
                    np.bitwise_or.at(flags,idx,a[:,11].astype("u4"))
                    # Accepted shifts are at most half a cell. Keep the full
                    # inverse mapping even for conflicts with zero final weight.
                    dc=a[:,12].astype("i8")-col
                    dr=a[:,13].astype("i8")-row
                    if np.any(np.abs(dc)>1) or np.any(np.abs(dr)>1):
                        raise ValueError("配准后落点不在原量测邻域，不能反查对应的像元")
                    np.bitwise_or.at(origins,idx,(1<<((dr+1)*3+dc+1)).astype("u4"))
            path.unlink()
        for arr in (z,z2,ray,angle,sigma,quality):
            arr/=np.maximum(n,1)
        lr/=np.maximum(nlr,1)
        sd=np.sqrt(np.maximum(z2-z*z,0))
        flags[sd>grid["resolution_m"]]|=tr.FLAGS["dispersion"]
        valid=area&(n.reshape(h,w)>=max(minimum,1))
        cells+=int(valid.sum())
        total+=int(n[valid.ravel()].sum())
        for role,value in zip(keys,(z,quality,sigma,angle,n,flags,ray,lr,sd,origins),strict=True):
            ok=area if role in ("accepted","risks") else valid
            if role=="mean-lr":
                ok=ok&(nlr.reshape(h,w)>0)
            tr.write(dst[role],x,y,value.reshape(h,w),ok)
    dst.clear()
    return dict(group,files={**group["files"],**tmp},pixels=cells),total


def test_shift(group,fit,grid,fixed,moving,blocks_map,common,step,blur,opts,work,sampling):
    """Only accept a small translation if *re-binned* spatial check cells improve.

    The fitted convention is moving-fixed = b - slope·d. To correct the
    moving points we subtract d in map coordinates (Y increases northwards)
    and subtract b from the radial height. A candidate never modifies a camera.
    """
    if (fit.get("horizontal")!="estimated" or fit.get("status") not in ("adjusted","no_improvement")
            or fit["condition"]>300 or abs(fit["plane_bias_m"])>opts["max_bias_m"]):
        fit["xy_check"]="insufficient"
        return group
    dx,dy=-fit["dx_m"],-fit["dy_m"]
    if not 1e-4*grid["resolution_m"]<math.hypot(dx,dy)<=.5*grid["resolution_m"]:
        fit["xy_check"]="negligible"
        return group
    trial,total=redistribute(group,grid,(dx,dy),work,opts["min_points"])
    candidate=sampling(tr.aligned(trial["files"]["product"],grid),grid,step,blur)
    test=common&(blocks_map%5==0)
    keep=test&np.isfinite(candidate[0])
    n=int(keep.sum())
    fit.update(xy_test_count=n,xy_missing=int(test.sum())-n)
    if (n<12 or len(np.unique(blocks_map[keep]))<2 or n<.95*test.sum()
            or trial["pixels"]<.95*group["pixels"]):
        fit["xy_check"]="lost_support"
        return group
    raw=moving[0][keep]-fixed[0][keep]
    previous=model.difference_stats(raw+fit["correction_m"])
    dz=-fit["plane_bias_m"]
    # Compare against both the accepted baseline and the *same* Z correction
    # with XY left untouched. In sparse clouds a proposed move may not change
    # a single sample's cell. A better height bias alone cannot justify it.
    stationary=model.difference_stats(raw+dz)
    proposed=model.difference_stats(candidate[0][keep]+dz-fixed[0][keep])
    fit.update(before_xyz=previous,same_z=stationary,after_xyz=proposed)
    for control,reason in ((previous,"no_gain"),(stationary,"no_xy_gain")):
        if (proposed["mae"]+1e-5>=control["mae"] or proposed["p90"]>control["p90"]+1e-6
                or proposed["rmse"]>=control["rmse"] or abs(proposed["bias"])>abs(control["bias"])+.01*grid["resolution_m"]):
            fit["xy_check"]=reason
            return group
    fit.update(status="adjusted_xyz",xy_check="accepted",move_m=[dx,dy],correction_m=dz,aligned_points=total)
    return trial


# Read the actual rounded CSV back. The temporary records are packed (22
# bytes/point), grouped by tile and still in increasing pair-band order.
_JOINT_HEADER="pair_band,output_col0,output_row0,point_weight,"
_AUDIT=np.dtype([("band","u2"),("cell","u4"),("weight","f8"),("height","f8")])


def _partition_table(root,grid,bands,total):
    edge=tr.TILE
    nx=math.ceil(grid["width"]/edge)
    rows=last=0
    with open(JOINT,encoding="ascii") as stream,warnings.catch_warnings():
        if stream.readline().strip()!=_JOINT_HEADER+HEADER:
            raise ValueError("联合点表回读缺少来源列")
        warnings.filterwarnings("ignore",message="loadtxt: input contained no data")
        while True:
            a=np.loadtxt(stream,delimiter=",",ndmin=2,max_rows=CHUNK,comments=None)
            if not len(a):
                break
            rows+=len(a)
            if (rows>total or a.shape[1]!=4+COLUMNS or not np.isfinite(a[:,:7]).all()
                    or np.any(a[:,:3]!=np.floor(a[:,:3])) or np.any(a[:,1:3]<0)
                    or np.any(a[:,1]>=grid["width"]) or np.any(a[:,2]>=grid["height"])
                    or a[0,0]<max(1,last) or a[-1,0]>bands or np.any(np.diff(a[:,0])<0)
                    or np.any(a[:,3]<=0)):
                raise ValueError("联合点表回读的波段、格号、权重或高程无效")
            last=int(a[-1,0])
            col,row=a[:,1:3].astype("i8").T
            left,_,_,top=grid["extent"]
            res=grid["resolution_m"]
            # Preserve the recorded native cell on a floating-point boundary.
            if (np.any(np.abs((a[:,4]-left)/res-col-.5)>.500001)
                    or np.any(np.abs((top-a[:,5])/res-row-.5)>.500001)):
                raise ValueError("联合点表回读的坐标与最终落格不一致")
            tiles=row//edge*nx+col//edge
            width=np.minimum(edge,grid["width"]-col//edge*edge)
            batch=np.empty(len(a),dtype=_AUDIT)
            batch["cell"]=(row%edge)*width+col%edge
            batch["band"],batch["weight"],batch["height"]=a[:,0],a[:,3],a[:,6]
            order=np.argsort(tiles,kind="stable")
            keys,starts=np.unique(tiles[order],return_index=True)
            for key,start,end in zip(keys,starts,[*starts[1:],len(order)]):
                with (root/f"{int(key)}.bin").open("ab") as f:
                    batch[order[start:end]].tofile(f)
    if rows!=total:
        raise ValueError("联合点表回读行数与贡献点数不一致")


def _band_runs(path):
    if not path.exists():
        return
    with path.open("rb") as fp:
        while len(a:=np.fromfile(fp,dtype=_AUDIT,count=CHUNK)):
            starts=np.flatnonzero(a["band"][1:]!=a["band"][:-1])+1
            for run in np.split(a,starts):
                yield int(run["band"][0]),run


def _check_table_tile(path,win,grid,groups,registration,weights,projection,support,stereo):
    """At most one tile of a single pair in memory, even for a dense cloud."""
    from contextlib import closing
    x,y,w,h=win
    size=w*h
    n=np.zeros(size,dtype="i8")
    mass,height,absolute=np.zeros((3,size))
    with closing(_band_runs(path)) as runs:
        batch=next(runs,None)
        for band,(group,fit) in enumerate(zip(groups,registration,strict=True),1):
            nominal=weights.GetRasterBand(band).ReadAsArray(*win).ravel().astype("f8")
            active=nominal>0
            has_points=batch is not None and batch[0]==band
            if not has_points and not active.any():
                continue
            if projection:
                counts=projection[0].GetRasterBand(band).ReadAsArray(*win).ravel()
                pair_z=projection[1].GetRasterBand(band).ReadAsArray(*win).ravel()
            else:
                counts=tr.aligned(group["files"]["accepted"],grid).ReadAsArray(*win).ravel()
                values=tr.aligned(group["files"]["product"],grid).ReadAsArray(*win)
                pair_z=values.ravel().astype("f8")+fit["correction_m"]
            count=np.zeros(size,dtype="i8")
            share,z,abs_z=np.zeros((3,size))
            wrong_point=False
            while batch is not None and batch[0]==band:
                v=batch[1]
                index=v["cell"]
                if not np.allclose(v["weight"]*counts[index],nominal[index],rtol=1e-10,atol=0):
                    wrong_point=True
                np.add.at(count,index,1)
                np.add.at(share,index,v["weight"])
                np.add.at(z,index,v["weight"]*v["height"])
                np.add.at(abs_z,index,v["weight"]*np.abs(v["height"]))
                batch=next(runs,None)
            label=f"第 {group['number']} 对 · 联合点表分块 ({x},{y}) "
            if not np.array_equal(count>0,active):
                raise ValueError(label+"逐格贡献范围与像对权重不一致")
            if not np.array_equal(count[active],counts[active]):
                raise ValueError(label+"逐格点数与该对实际落点不一致")
            if not np.allclose(share[active],nominal[active],rtol=1e-8,atol=0):
                raise ValueError(label+"逐格贡献权重与像对权重不一致")
            if wrong_point:
                raise ValueError(label+"单点权重与实际落点分摊不一致")
            # Pair rasters and the stereo DEM are Float32. Allow for their
            # rounding and the nine significant digits of the point heights.
            if not np.allclose(z[active]/share[active],pair_z[active],rtol=2e-7,atol=2e-4):
                raise ValueError(label+"逐格复算高程与单对校正高程不一致")
            n+=count
            mass+=share
            height+=z
            absolute+=abs_z
        if batch is not None:
            raise ValueError("联合点表含未登记的像对贡献")
    points,known=geo.pixels(support,win)
    original,valid=geo.pixels(stereo,win)
    if (not np.array_equal(n,np.where(known,points,0).ravel())
            or not np.array_equal(n>0,valid.ravel())):
        raise ValueError("联合点表逐格点数与纯立体支撑不一致")
    if not np.allclose(mass,valid.ravel().astype(float),rtol=1e-7,atol=0):
        raise ValueError("联合点表逐格权重未归一")
    delta=np.abs(original.ravel()-height)
    if (valid.ravel()&(delta>2e-4+3e-7*absolute)).any():
        raise ValueError("联合点表逐格加权高程与纯立体 DEM 不一致")


def _verify_table(groups,registration,grid,weights,total):
    from tempfile import TemporaryDirectory
    support=tr.aligned("support-points.tif",grid)
    stereo=tr.aligned("stereo-DEM.tif",grid)
    layers=("cloud_counts.tif","cloud_heights.tif")
    projection=[]
    if any(s.get("move_m") for s in registration) or any(Path(f).exists() for f in layers):
        projection=[gdal.OpenEx(f,gdal.OF_RASTER|gdal.OF_READONLY,allowed_drivers=["GTiff"]) for f in layers]
    if any(ds is None or ds.RasterCount!=len(groups) for ds in [weights,*projection]):
        raise ValueError("联合点表回读缺少对应的像对贡献或重落格证据")
    with TemporaryDirectory(dir=".",prefix="audit-points-") as tmp:
        root=Path(tmp)
        _partition_table(root,grid,len(groups),total)
        for key,(win,_,_) in enumerate(tr.tiles(grid,edge=tr.TILE)):
            path=root/f"{key}.bin"
            _check_table_tile(path,win,grid,groups,registration,weights,projection,support,stereo)
            path.unlink(missing_ok=True)


def export(groups,registration,grid,votes,total_points):
    """Publish actual contributing locations. No filled or conflicted cells.

    Per-point weight is the normalized pair weight divided by its real
    accepted point count. The cell height can be reconstructed from the table.
    """
    # A local rematch can have more observations than the planning estimate.
    if total_points*256+4096>24*1024**3:
        raise ValueError("本次筛后点数超出逐点联合表的单文件预算。请减少像对或缩小选区。")
    weights=gdal.OpenEx("pair-weights.tif",gdal.OF_RASTER|gdal.OF_READONLY,allowed_drivers=["GTiff"])
    seen=used=0
    with open(JOINT,"x",encoding="ascii") as fp:
        fp.write(_JOINT_HEADER+HEADER+"\n")
        for j,(g,fit,vote) in enumerate(zip(groups,registration,votes,strict=True),1):
            count=tr.aligned(g["files"]["accepted"],grid)
            band=weights.GetRasterBand(j)
            n=0
            weight_sum=0.
            for win,ij,a in blocks(g["files"]["screened_points"],grid,fit.get("move_m",(0.,0.))):
                w=band.ReadAsArray(*win)[ij].astype("f8")
                take=(w>0)&np.isfinite(w)
                if not take.any():
                    continue
                v=a[take]
                v[:,2]+=fit["correction_m"]
                x,y=win[:2]
                rows,cols=ij[0][take],ij[1][take]
                counts,valid=geo.pixels(count,win)
                counts=counts[rows,cols]
                if not valid[rows,cols].all() or (counts<1).any():
                    raise ValueError("联合点表与单对有效落点不一致，未采纳本次结果")
                point_weights=w[take]/counts
                weight_sum+=float(point_weights.sum())
                n+=len(v)
                np.savetxt(fp,np.column_stack((np.full(len(v),j),cols+x,rows+y,point_weights,v)),
                           fmt="%d,%d,%d,%.12g,"+FORMAT)
            if not math.isclose(weight_sum,vote["weight"],rel_tol=2e-6,abs_tol=1e-7):
                raise ValueError(f"第 {g['number']} 对贡献与逐点权重复算不符")
            vote["points"]=n
            used+=n
            seen+=int(n>0)
    if used!=total_points:
        raise ValueError("联合点表与逐格实际参与点数不符")
    _verify_table(groups,registration,grid,weights,total_points)
    return dict(points=used,contributing_pairs=seen,table=JOINT,reference="sphere_1737400",
                frame="projected_metres",source_grid="rectified_cloud_0_based",
                xy_applied=sum(1 for f in registration if f.get("move_m")))
