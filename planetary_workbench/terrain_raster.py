"""Read-only analysis of registered DEM and cloud products, in the GDAL child."""
import csv
import json
import math
import sys
from pathlib import Path

import numpy as np
from osgeo import gdal,osr
from scipy import ndimage as ndi

if __package__:
    from . import production_raster as geo,terrain_model as model,height_native
else:
    sys.path.insert(0,str(Path(__file__).resolve().parent))
    import production_raster as geo
    import terrain_model as model
    import height_native


TILE=384
BUCKET=np.dtype([("index","u4"),("h","f4"),("ray","f4"),("lr","f4")])
LOCATED=np.dtype(BUCKET.descr+[("x","f8"),("y","f8"),("sample","u4"),("line","u4")])
FLAGS={"no_direct":1,"unknown_geometry":2,"angle":4,"ray_or_lr":8,"isolated_spike":16,
       "point_count":32,"dispersion":64,"no_raster":128,"sigma":256,"lr_unknown":512}


def aligned(path,grid):
    ds=geo.open_raster(path)
    srs=osr.SpatialReference()
    srs.ImportFromWkt(grid["wkt"])
    if ((ds.RasterXSize,ds.RasterYSize)!=(grid["width"],grid["height"]) or
            not np.allclose(ds.GetGeoTransform(),geo.geotransform(grid),rtol=0,atol=1e-7) or
            (not ds.GetSpatialRef().IsSame(srs) and
             geo._projection_parameters(ds.GetSpatialRef())!=geo._projection_parameters(srs))):
        raise ValueError("上游产品的格网或月球坐标参考不一致，请按同一方案重建")
    return ds


def tiles(grid,edge=TILE,margin=0):
    for y in range(0,grid["height"],edge):
        for x in range(0,grid["width"],edge):
            w=min(edge,grid["width"]-x)
            h=min(edge,grid["height"]-y)
            left=max(0,x-margin)
            top=max(0,y-margin)
            right=min(grid["width"],x+w+margin)
            bottom=min(grid["height"],y+h+margin)
            yield (x,y,w,h),(left,top,right-left,bottom-top),(slice(y-top,y-top+h),slice(x-left,x-left+w))


def layer(name,grid,kind,run,dtype=gdal.GDT_Float32,unit=None):
    out=geo.make_tiff(name,grid,dtype)
    out.SetMetadata(dict(WORKBENCH_PRODUCT=kind,WORKBENCH_RUN=run,LUNAR_RADIUS_M="1737400",
                         QUALITY_STATUS="not_evaluated",PIXEL_VALUES=unit or kind))
    if kind=="dem":
        out.SetMetadataItem("HEIGHT_REFERENCE","sphere_1737400")
    if unit:
        out.GetRasterBand(1).SetUnitType(unit)
    return out


def write(ds,x,y,values,valid):
    write_band(ds,1,x,y,values,valid)


def write_band(ds,i,x,y,values,valid):
    band=ds.GetRasterBand(i)
    data=np.where(valid&np.isfinite(values),values,band.GetNoDataValue())
    band.WriteArray(data,x,y)


def points_by_tile(req):
    """Bucket real ASP points on disk. Keep original direct support independent
    from point2dem and retain the corresponding rectified-image LR residual."""
    source=req["files"]
    located=req["options"].get("point_fusion",False)
    mode=gdal.OF_RASTER|gdal.OF_READONLY
    cloud=gdal.OpenEx(source["stereo"],mode,allowed_drivers=["GTiff"])
    if cloud.RasterCount!=4 or cloud.RasterXSize*cloud.RasterYSize>720_000_000:
        raise ValueError("立体点云需要四波段 XYZ 与交会误差")
    offset=np.fromstring(cloud.GetMetadataItem("POINT_OFFSET") or "0 0 0",sep=" ")
    if offset.size!=3 or not np.isfinite(offset).all():
        raise ValueError("点云原点偏移无效")
    lr=None
    if source.get("lr"):
        lr=gdal.OpenEx(source["lr"],mode,allowed_drivers=["GTiff"])
        if (lr.RasterCount!=1 or (cloud.RasterYSize,cloud.RasterXSize)!=(lr.RasterYSize,lr.RasterXSize)):
            lr=None
    if lr is None and req["options"]["maximum_lr"] is not None:
        raise ValueError("缺少与点云逐像元对应的左右差栅格，不能按左右差过滤")
    grid=req["grid"]
    nx=math.ceil(grid["width"]/TILE)
    for win in geo.windows(cloud):
        data=cloud.ReadAsArray(*win).astype("f8")
        valid=np.isfinite(data).all(axis=0)&np.any(data[:3]!=0,axis=0)&(data[3]>=0)
        if not valid.any():
            continue
        xyz=data[:3,valid]+offset[:,None]
        radii=np.linalg.norm(xyz,axis=0)
        lunar=np.abs(radii-1737400)<=25000
        rows,cols,ok,*xy=geo.point_cells(xyz[:,lunar],radii[lunar],grid,indices=True,projected=located)
        if not len(rows):
            continue
        rec=np.empty(len(rows),dtype=LOCATED if located else BUCKET)
        if located:
            rec["x"],rec["y"]=xy
            line,sample=np.nonzero(valid)
            rec["sample"]=win[0]+sample[lunar][ok]
            rec["line"]=win[1]+line[lunar][ok]
        rec["index"]=(rows%TILE)*TILE+(cols%TILE)
        rec["h"]=radii[lunar][ok]-1737400
        rec["ray"]=data[3,valid][lunar][ok]
        if lr:
            v,mask=geo.pixels(lr,win)
            mask&=(v>=0)&(v<1e9)
            rec["lr"]=np.where(mask,v,np.nan)[valid][lunar][ok]
        else:
            rec["lr"]=np.nan
        tile=rows//TILE*nx+cols//TILE
        order=np.argsort(tile,kind="stable")
        ids,start=np.unique(tile[order],return_index=True)
        for key,a,b in zip(ids,start,[*start[1:],len(order)]):
            with open(f"points-{int(key)}.bin","ab") as out:
                rec[order[a:b]].tofile(out)
    return bool(lr)


def aggregate(key,h,w,opts,*,spacing=None,rejected=None):
    """Screen individual points before aggregation, with bounded heap use."""
    sums=np.zeros((7,TILE*TILE),dtype="f8")
    raw,n,z,z2,ray,nlr,lr=sums
    path=Path(f"points-{key}.bin")
    located=opts.get("point_fusion",False)
    if path.exists():
        def collect(first=None,out=None):
            with path.open("rb") as stream:
                while True:
                    chunk=np.fromfile(stream,dtype=LOCATED if located else BUCKET,count=200_000)
                    if not len(chunk):
                        break
                    mask=np.ones(len(chunk),bool)
                    for field,option in (("ray","maximum_ray_error"),("lr","maximum_lr")):
                        if opts[option] is not None:
                            mask&=chunk[field]<=opts[option]
                    def add(target,index,values=None):
                        target+=np.bincount(index,weights=values,minlength=target.size)
                    if first is not None:
                        mask&=point_module().consistent(chunk["index"],chunk["h"],first,spacing)
                    add(raw,chunk["index"])
                    c=chunk[mask]
                    if out is not None:
                        c.tofile(out)
                    i=c["index"]
                    add(n,i)
                    add(z,i,c["h"])
                    add(z2,i,c["h"].astype("f8")**2)
                    add(ray,i,c["ray"])
                    known=np.isfinite(c["lr"])
                    add(nlr,i[known])
                    add(lr,i[known],c["lr"][known])
        collect()
        if located:
            first=sums[1:4].copy()
            sums.fill(0)
            with Path(f"screened-{key}.bin").open("xb") as out:
                collect(first,out)
            if rejected is not None:
                rejected[:]=(first[0]-n).reshape(TILE,TILE)[:h,:w]
        path.unlink()
    z/=np.maximum(n,1)
    z2[:]=np.sqrt(np.maximum(0,z2/np.maximum(n,1)-z*z))
    ray/=np.maximum(n,1)
    lr/=np.maximum(nlr,1)
    return sums.reshape(7,TILE,TILE)[:,:h,:w]


def point_module():
    # The raster-only node kernel never receives the local point table.
    if __package__:
        from . import terrain_points
    else:
        import terrain_points
    return terrain_points


def sample_heights(ds,grid,cell):
    """Pick one real, non-NoData cell near each sampling square's centre."""
    ncol=math.ceil(grid["width"]/cell)
    shape=(math.ceil(grid["height"]/cell),ncol)
    score=np.full(shape,np.inf)
    pos=np.full((*shape,3),np.nan)
    for (x,y,w,h),_,_ in tiles(grid):
        v,mask=geo.pixels(ds,(x,y,w,h))
        rows,cols=np.nonzero(mask)
        if not len(rows):
            continue
        r,c=rows+y,cols+x
        dist=((r%cell+.5)-cell/2)**2+((c%cell+.5)-cell/2)**2
        tile=(r//cell)*ncol+c//cell
        order=np.lexsort((dist,tile))
        _,first=np.unique(tile[order],return_index=True)
        i=order[first]
        i=i[dist[i]<score.ravel()[tile[i]]]
        score.ravel()[tile[i]]=dist[i]
        pos.reshape(-1,3)[tile[i]]=np.stack([r[i],c[i],v[rows[i],cols[i]]],axis=1)
    return pos,np.isfinite(score)


def summary(a):
    known=a[np.isfinite(a)]
    if not len(known):
        return dict(n=0)
    lo,md,p90,hi=map(float,np.percentile(known,[0,50,90,100]))
    return dict(n=len(known),min=lo,median=md,p90=p90,max=hi)


def geometry(req,ds):
    cell,opts=req["cell_pixels"],req["options"]
    pos,valid=sample_heights(ds,req["grid"],cell)
    field=np.full((2,*valid.shape),np.nan)
    if not valid.any():
        raise ValueError("该像对没有可供复核的地形格网")
    images=req["images"]
    xyz=model.xyz(req["grid"],*pos[valid].T)
    with height_native.Cameras(Path("height_camera").resolve(),[im["name"] for im in images]) as cameras:
        ang,sigma=model.camera_field(cameras,images,[im["shift"] for im in images],xyz,
                                      opts["pixel_sigma"],opts["position_sigma"])
    field[0,valid]=ang
    field[1,valid]=sigma
    with open("camera-samples.csv","w",encoding="utf8",newline="") as out:
        csvrows=csv.writer(out)
        csvrows.writerow(["row0","column0","height_m","angle_deg","estimated_sigma_z_m"])
        dx,dy=req.get("offset",(0,0))
        for (r,c,h),a,s in zip(pos[valid],ang,sigma,strict=True):
            csvrows.writerow([int(r)+dy,int(c)+dx,h,a if np.isfinite(a) else "",s if np.isfinite(s) else ""])
    return field,dict(step_px=cell,step_m=cell*req["grid"]["resolution_m"],sampled=len(ang),
                      angle=summary(ang),sigma=summary(sigma),pixel_sigma=opts["pixel_sigma"],
                      position_sigma=opts["position_sigma"])


def local_risk(data,mask,core,spacing):
    """Flag isolated deviations with opposite-side support, without deleting cliffs."""
    # Average opposing neighbours to cancel the first-order local slope.
    h,w=data.shape
    z=np.pad(np.where(mask,data,np.nan).astype(float),1,constant_values=np.nan)
    def at(i,j):
        return z[1+i:1+i+h,1+j:1+j+w]
    pairs=[(at(i,j)+at(-i,-j))/2 for i,j in ((0,1),(1,0),(1,-1),(1,1))]
    known=np.isfinite(pairs).all(axis=0)
    med=np.median(pairs,axis=0)
    mad=1.4826*np.median(np.abs(np.array(pairs)-med),axis=0)
    diff=np.abs(data-med)
    return (known&mask&(diff>np.maximum(2*spacing,6*mad)))[core]


def stats_for(file,grid,mask,height=True,*,allow_empty=False):
    ds=aligned(file,grid)
    try:
        result=geo.summarize(ds,mask,height)
    except ValueError as exc:
        if not allow_empty or "没有有效像元" not in str(exc):
            raise
        n=sum(int((mask.ReadAsArray(*win)>0).sum()) for win in geo.windows(mask))
        result=dict(width=grid["width"],height=grid["height"],area_pixels=n,valid_pixels=0,
                    missing_pixels=n,coverage_percent=0.)
    result.update(resolution_m=grid["resolution_m"],projection=grid["name"])
    return result


def review(req):
    # Recount the points in the original frame. Only place the reviewed cells
    # on the union lattice. Missing neighbours must remain NoData, even in count layers.
    output=req["grid"]
    dx,dy=req.get("offset",(0,0))
    if "native_grid" in req:
        req=dict(req,grid=req["native_grid"])
    opts,grid,sources=req["options"],req["grid"],req["files"]
    dem=aligned(sources["dem"],grid)
    density=aligned(sources["direct_count"],grid)
    intersection=aligned(sources["error"],grid)
    if dem.GetMetadataItem("HEIGHT_REFERENCE")!="sphere_1737400" or dem.GetRasterBand(1).GetUnitType()!="m":
        raise ValueError("上游 DEM 未声明 1737400 m 月球球体相对高程，不能融合")
    mask=geo.area_mask(grid)
    field,geometry_stats=geometry(req,dem)
    lr_available=points_by_tile(req)
    specs=[("product","dem","m"),("accepted","accepted_points",""),("mean-ray","ray","m"),
           ("mean-lr","lr","px"),("angle","angle","degree"),("sigma","model_sigma","m"),
           ("quality","relative_quality",""),("risks","risk_bits",""),("scatter","scatter","m")]
    layers={}
    files=[["camera-samples.csv","camera_samples"]]
    for role,kind,unit in specs:
        name=role+".tif" if role!="product" else "screened-DEM.tif"
        layers[role]=layer(name,output,kind,req["run_id"],
                           gdal.GDT_UInt32 if role in ("accepted","risks") else gdal.GDT_Float32,unit)
        if (grid["height"],grid["width"])!=(output["height"],output["width"]):
            band=layers[role].GetRasterBand(1)
            band.Fill(band.GetNoDataValue())
            band=None
        files.append([name,role])
    nx=math.ceil(grid["width"]/TILE)
    counts={"raw":0,"passed":0,"direct":0,"direct_screened":0,"neighbour":0,"accepted":0,
            "outside_dem":0,"raw_dem":0,"unknown":0,**dict.fromkeys(FLAGS,0)}
    cell=req["cell_pixels"]
    located=opts.get("point_fusion",False)
    strict=located or opts["maximum_lr"] is not None or opts["maximum_ray_error"] is not None
    if located:
        files.append([point_module().screen_table(),"screened_points"])
        counts.update(robust_reject=0,screened_points=0)
    for (x,y,w,h),window,core in tiles(grid,margin=1):
        raw_v,valid=geo.pixels(dem,window)
        local=local_risk(raw_v,valid,core,grid["resolution_m"]) if opts["local_review"] else np.zeros((h,w),bool)
        area=mask.ReadAsArray(x,y,w,h)==1
        z,has=raw_v[core].copy(),valid[core]&area
        rows,cols=(y+np.arange(h))//cell,(x+np.arange(w))//cell
        angle,sigma=field[:,rows[:,None],cols[None,:]]
        key=y//TILE*nx+x//TILE
        rejected=np.zeros((h,w)) if located else None
        raw,n,avg,scatter,ray,nlr,lr=aggregate(key,h,w,opts,spacing=grid["resolution_m"],rejected=rejected)
        if not np.array_equal(raw[area],density.ReadAsArray(x,y,w,h)[area]):
            raise ValueError("点云复算的直接落点数与立体记录不一致，请检查点云和网格")
        e,ev=geo.pixels(intersection,(x,y,w,h))
        unknown=~np.isfinite(angle)|~np.isfinite(sigma)
        # Keep published point2dem grid values by default. With explicit
        # point filtering, form a fresh direct-cell mean, not a masked copy of
        # a height potentially contributed by rejected neighbours.
        if strict:
            z=avg
        tests=dict(no_direct=raw==0,unknown_geometry=unknown,angle=angle<opts["min_angle"],
                   ray_or_lr=((n+rejected if located else n)<raw),isolated_spike=local,point_count=n<opts["min_points"],
                   dispersion=(scatter>grid["resolution_m"]),no_raster=~has,
                   sigma=sigma>opts["maximum_sigma"] if opts["maximum_sigma"] is not None else np.zeros_like(has),
                   lr_unknown=(nlr<n))
        flag=np.zeros_like(n,dtype="u4")
        for k,test in tests.items():
            flag[test]|=FLAGS[k]
            counts[k]+=int((test&area&(has if k!="no_raster" else ~has)).sum())
        keep=has&~tests["point_count"]&~tests["angle"]&~tests["sigma"]
        if opts["min_angle"]>0:
            keep&=np.isfinite(angle)
        if opts["maximum_sigma"] is not None:
            keep&=np.isfinite(sigma)
        if strict:
            keep&=n>0
        support=np.where(n>0,np.minimum(np.sqrt(n),3.)/3,.15)
        local_error=np.where(n>0,ray,np.where(ev,e,grid["resolution_m"]))
        # Relative weights only. Steep/isolated samples are flagged and
        # downweighted; there is no automatic deletion based on slope.
        reliability=support/(1+(local_error/grid["resolution_m"])**2)
        reliability*=np.where(nlr>0,1/(1+lr**2),.7)
        reliability*=np.where(local,.1,1.)*np.where(tests["dispersion"],.5,1.)*np.where(unknown,.25,1.)
        if located:
            counts["robust_reject"]+=int(rejected[area].sum())
            flag[rejected>0]|=1024
            point_module().save_records(key,keep,angle,sigma,np.maximum(reliability,1e-8),flag,
                req.get("patch",{}).get("generation",0),x+dx,y+dy)
            counts["screened_points"]+=int(n[keep].sum())
        counts["raw"]+=int(raw[area].sum())
        counts["passed"]+=int(n[area].sum())
        counts["direct"]+=int((area&(raw>0)).sum())
        counts["direct_screened"]+=int((keep&(n>0)).sum())
        counts["outside_dem"]+=int((area&~has&(raw>0)).sum())
        counts["neighbour"]+=int((keep&(n==0)).sum())
        counts["accepted"]+=int(keep.sum())
        counts["raw_dem"]+=int(has.sum())
        counts["unknown"]+=int((keep&unknown).sum())
        for key,value,ok in (("product",z,keep),("accepted",n,area),("mean-ray",ray,area&(n>0)),
                             ("mean-lr",lr,area&(nlr>0)),("angle",angle,has),("sigma",sigma,has),
                             ("quality",np.maximum(reliability,1e-8),keep),("risks",flag,area),
                             ("scatter",scatter,area&(n>0))):
            write(layers[key],x+dx,y+dy,value,ok)
    for role in list(layers):
        layers.pop(role).FlushCache()
    if output!=grid:
        mask=None
        mask=geo.area_mask(output)
    raster=stats_for("screened-DEM.tif",output,mask,allow_empty=True)
    if raster["valid_pixels"]!=counts["accepted"]:
        raise ValueError("筛选后高程未通过逐格回读")
    if raster["valid_pixels"] and (pic:=geo.preview(aligned("screened-DEM.tif",output))):
        files.append(["preview.png","preview"])
        raster.update(preview=pic)
    info=dict(counts=counts,geometry=geometry_stats,flags=dict(FLAGS,robust_reject=1024) if located else FLAGS,lr_available=lr_available,
              aggregation="screened_points" if located else "direct_mean" if strict else "point2dem",id=req["group"]["id"],
              sensor=req["group"]["sensor"],number=req["group"]["number"])
    return dict(files=files,raster=raster,screening=info,unit="m",height_reference="sphere_1737400")


def main():
    gdal.UseExceptions()
    req=json.loads(Path("request.json").read_text(encoding="utf8"))
    if req["kind"]=="terrain_pair":
        result=review(req)
    elif req["kind"]=="dem":
        from terrain_merge import merge
        result=merge(req)
    else:
        raise ValueError("未识别的成果处理步骤")
    Path("result.json").write_text(json.dumps(result,ensure_ascii=False,allow_nan=False),encoding="utf8")


if __name__=="__main__":
    main()

