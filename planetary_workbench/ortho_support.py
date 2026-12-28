"""Measure mapproject's missing-terrain footprint; retain support per DOM pixel."""
import csv
import json
import math
from pathlib import Path
import sys

import numpy as np
from osgeo import gdal
from scipy import ndimage as ndi

if __package__:
    from . import production_raster as geo, terrain_raster as tr, terrain_model as model
    from . import height_native, terrain_worker
else:
    sys.path.insert(0,str(Path(__file__).resolve().parent))
    import production_raster as geo, terrain_raster as tr, terrain_model as model
    import height_native, terrain_worker

FLAGS = dict(no_height=1, incomplete=2, projected_missing=4, interpolation=8,
             lola=16, terrain_risk=32, kernel_unknown=64, outside_dem=128,
             contradictory=256, local_blocked=512, sight_unknown=1024,reviewed_height=4096)
KERNELS = (1,2,4,6,8)


def probe(req):
    """Use a flat synthetic grid only for the test. Never put it into a product."""
    grid,dem = req["grid"],req["dem"]
    product=tr.aligned(req["product"],grid)
    surface=tr.aligned("terrain.tif",dem)
    best=None
    for win in geo.windows(product):
        _,valid=geo.pixels(product,win)
        if not valid.any():
            continue
        d=ndi.distance_transform_edt(np.pad(valid,1))[1:-1,1:-1]
        r,c=np.unravel_index(np.argmax(d),d.shape)
        if best is None or d[r,c]>best[0]:
            best=(d[r,c],int(c+win[0]),int(r+win[1]))
        if best[0]>=32:
            break
    if not best:
        return {}
    res=dem["resolution_m"]
    x=grid["extent"][0]+(best[1]+.5)*grid["resolution_m"]
    y=grid["extent"][3]-(best[2]+.5)*grid["resolution_m"]
    col=math.floor((x-dem["extent"][0])/res)
    row=math.floor((dem["extent"][3]-y)/res)
    if not (0<=col<dem["width"] and 0<=row<dem["height"]):
        return {}
    z,ok=geo.pixels(surface,(col,row,1,1))
    if not ok[0,0]:
        return {}
    # Align the artificial grid to the real DEM. Sample subdivisions at
    # half-spacing so no probe centre coincides with a DEM pixel centre.
    cx=round(dem["extent"][0]/res)+col
    cy=round(dem["extent"][3]/res)-row
    def extent(n):
        return [(cx-n)*res,(cy-n-1)*res,(cx+n+1)*res,(cy+n)*res]
    template=dict(dem,width=31,height=31,extent=extent(15))
    values=np.full((31,31),z[0,0],np.float32)
    for key in ("plane","hole"):
        if key=="hole":
            values[15,15]=geo.NODATA
        out=geo.make_tiff(key+".tif",template)
        out.GetRasterBand(1).WriteArray(values)
        out.FlushCache()
        out=None
    return dict(width=22,height=22,resolution_m=res/2,extent=extent(5),proj=dem["proj"])


def infer(a,b):
    """Identify support only with a fully measured, diagnostic step response."""
    if a.shape!=(22,22) or b.shape!=a.shape or not a.all():
        return None
    yy,xx=np.indices(a.shape)
    for width in KERNELS:
        bad=(np.abs(yy-10.5)<width)&(np.abs(xx-10.5)<width)
        if np.array_equal(~b,bad):
            return width
    return None


def measured(req):
    probe=req.get("probe")
    if not probe:
        return None
    masks=[]
    for key in ("plane","hole"):
        ds=geo.open_raster("probe-"+key+".tif")
        if (ds.RasterXSize!=22 or ds.RasterYSize!=22 or
                not np.allclose(ds.GetGeoTransform(),geo.geotransform(probe),rtol=0,atol=1e-6)):
            return None
        masks.append(geo.pixels(ds,(0,0,22,22))[1])
    return infer(*masks)


def view_samples(req, dem):
    grid=req["dem"]
    cell=4
    while math.ceil(grid["width"]/cell)*math.ceil(grid["height"]/cell)>8192:
        cell+=1
    pos,usable=tr.sample_heights(dem,grid,cell)
    field=np.full((*usable.shape,3),np.nan)
    shift=np.asarray(req.get("shift") or [0.,0.,0.])
    points=model.xyz(grid,*pos[usable].T)
    if not len(points):
        raise ValueError("缺少通视检查所需的地形位置")
    with height_native.Cameras(Path("height_camera").resolve(),["scene-0.cub"]) as cameras:
        uv=cameras.evaluate("P",[0]*len(points),points-shift)
        valid=(np.isfinite(uv).all(axis=1)&(uv[:,0]>=0)&(uv[:,0]<req["samples"])&
               (uv[:,1]>=0)&(uv[:,1]<req["lines"]))
        centres=np.full_like(points,np.nan)
        if valid.any():
            rays=cameras.evaluate("R",[0]*int(valid.sum()),uv[valid])
            centres[valid]=rays[:,:3]+shift
            to=points[valid]-centres[valid]
            good=(np.linalg.norm(np.cross(to,rays[:,3:]),axis=1)<2)&(np.sum(to*rays[:,3:],axis=1)>0)
            valid[valid]=good
            centres[~valid]=np.nan
        field[usable]=centres
    with open("view-samples.csv","w",encoding="utf8",newline="") as f:
        writer=csv.writer(f)
        writer.writerow(["dem_row0","dem_col0","height_m","sample0","line0","x_m","y_m","z_m","valid"])
        for (r,c,z),uv0,centre,ok in zip(pos[usable],uv,centres,valid,strict=True):
            writer.writerow([int(r),int(c),z,*[v if np.isfinite(v) else "" for v in [*uv0,*centre]],int(ok)])
    lines=np.full(usable.shape,np.nan)
    lines[usable]=np.where(valid,uv[:,1],np.nan)
    return field,lines,dict(cell=cell,usable=int(valid.sum()),total=len(uv),distance_m=req["trace_m"])


def visibility(req,dem,field,cell):
    """Estimates on the terrain lattice, using the local line-time camera centre.

    Unknown terrain along a ray never becomes evidence of clear visibility.
    A blocked estimate is a quality flag; it does not modify the raw ortho.
    """
    grid=req["dem"]
    out=tr.layer("local-visibility.tif",grid,"visibility",req["run_id"],gdal.GDT_Byte)
    res=grid["resolution_m"]
    pad=math.ceil(req["trace_m"]/res*1.25)+2
    for (x,y,w,h),window,core in tr.tiles(grid,edge=256,margin=pad):
        elev,valid=geo.pixels(dem,window)
        rr=np.arange(y,y+h)[:,None]//cell
        cc=np.arange(x,x+w)[None,:]//cell
        field_tile=field[rr,cc]
        inside=valid[core]&np.isfinite(field_tile).all(axis=-1)
        value=np.where(valid[core],3,0).astype("u1")
        if inside.any():
            view={"observers":field_tile[inside]}
            left=grid["extent"][0]+x*res
            top=grid["extent"][3]-y*res
            part=dict(grid,extent=[left,top-h*res,left+w*res,top])
            padded=np.full((h+2*pad,w+2*pad),np.nan,np.float32)
            i=pad-core[0].start
            j=pad-core[1].start
            padded[i:i+window[3],j:j+window[2]]=np.where(valid,elev,np.nan)
            data=terrain_worker.trace(part,padded,inside,pad,view,req["trace_m"])
            value[inside]=data[inside]
        out.GetRasterBand(1).WriteArray(value,x,y)
    out.FlushCache()
    out=None
    return tr.aligned("local-visibility.tif",grid)


def offsets(grid,dem,win):
    x,y,w,h=win
    q=grid["resolution_m"]
    scale=dem["resolution_m"]
    left=(grid["extent"][0]-dem["extent"][0])/scale
    top=(dem["extent"][3]-grid["extent"][3])/scale
    return (left+(x+.5+np.arange(w))*q/scale, top+(y+.5+np.arange(h))*q/scale)


def evidence(grid,dem,win,kernel,terrain,fill=None,risks=None,sight=None):
    cols,rows=offsets(grid,dem,win)
    cx,cy=np.floor(cols).astype(int),np.floor(rows).astype(int)
    width,height=dem["width"],dem["height"]
    outer=(cy[:,None]<0)|(cy[:,None]>=height)|(cx[None,:]<0)|(cx[None,:]>=width)
    tag=np.where(outer,FLAGS["outside_dem"],0).astype("u4")
    if outer.all():
        return tag,np.zeros(tag.shape,"u1")
    # For unknown support only report the actual cell. No inferred missing
    # neighbourhood is promoted to an observed interpolation failure.
    n=kernel or 1
    if n==1:
        u,v=cx,cy
    else:
        u=np.floor(cols-.5).astype(int)+1-n//2
        v=np.floor(rows-.5).astype(int)+1-n//2
    x0,y0=max(0,int(u.min())),max(0,int(v.min()))
    x1,y1=min(width,int(u.max()+n)),min(height,int(v.max()+n))
    sub=(x0,y0,x1-x0,y1-y0)
    _,known=geo.pixels(terrain,sub)
    codes=fill.ReadAsArray(*sub) if fill else None
    flags=risks.ReadAsArray(*sub) if risks else None
    centre=np.ix_(np.clip(cy-y0,0,y1-y0-1),np.clip(cx-x0,0,x1-x0-1))
    direct=known[centre]&~outer
    tag[~outer&~direct]|=FLAGS["no_height"]
    if kernel is None:
        tag[~outer]|=FLAGS["kernel_unknown"]
    complete=direct.copy()
    for i in range(n):
        for j in range(n):
            r,c=v+i,u+j
            inside=(r[:,None]>=0)&(r[:,None]<height)&(c[None,:]>=0)&(c[None,:]<width)
            idx=np.ix_(np.clip(r-y0,0,y1-y0-1),np.clip(c-x0,0,x1-x0-1))
            good=inside&known[idx]
            complete&=good
            if fill:
                tag[good&(codes[idx]==1)]|=FLAGS["interpolation"]
                tag[good&(codes[idx]==2)]|=FLAGS["lola"]
                tag[good&(codes[idx]==4)]|=FLAGS["reviewed_height"]|FLAGS["terrain_risk"]
            if risks:
                tag[good&(flags[idx]&(1|2|4|8|128)>0)]|=FLAGS["terrain_risk"]
    tag[direct&~complete]|=FLAGS["incomplete"]
    local=np.zeros(tag.shape,"u1")
    if sight:
        local=sight.ReadAsArray(*sub)[centre]
        local[~direct]=0
        tag[local==2]|=FLAGS["local_blocked"]
        tag[local==3]|=FLAGS["sight_unknown"]
    return tag,local


def inspect(req):
    grid,dem=req["grid"],req["dem"]
    product=tr.aligned(req["product"],grid)
    surface=tr.aligned("terrain.tif",dem)
    fill=tr.aligned(req["fill"],dem) if req["fill"] else None
    risks=tr.aligned(req["risks"],dem) if req["risks"] else None
    kernel=measured(req)
    mask=geo.area_mask(grid)
    out=tr.layer("terrain-support.tif",grid,"support_flags",req["run_id"],gdal.GDT_UInt32)
    out.SetMetadataItem("KERNEL_WIDTH",str(kernel or "unknown"))
    sight,summary,vis=None,None,None
    cfg=req.get("solar")
    if req["trace_m"] or cfg:
        field,lines,sampled=view_samples(req,surface)
    if cfg:
        if __package__:
            from . import solar_field as sun
        else:
            import solar_field as sun
        solar=sun.local_map(req,surface,fill,risks,lines,sampled["cell"])
        sun_out=tr.layer("illumination.tif",grid,"illumination",req["run_id"],gdal.GDT_UInt32)
        sun_angle=tr.layer("sun-margin.tif",grid,"sun_margin",req["run_id"],unit="degree")
        for layer in (sun_out,sun_angle):
            layer.SetMetadataItem("RANGE_METRES",str(cfg["distance_m"]))
            layer.SetMetadataItem("TERRAIN_STEP_METRES",str(dem["resolution_m"]))
            layer.SetMetadataItem("MODEL","Local centre-azimuth profile at camera line time")
        sun_counts=dict.fromkeys(sun.CODES,0)
    if req["trace_m"]:
        summary=sampled
        sight=visibility(req,surface,field,summary["cell"])
        vis=tr.layer("visibility.tif",grid,"visibility",req["run_id"],gdal.GDT_UInt32)
    counts=dict.fromkeys(FLAGS,0)
    missing=dict(outside=0,centre=0,neighbour=0,other=0)
    edge=max(1,min(384,int(dem["resolution_m"]*1536/grid["resolution_m"])))
    visible=available=filled=total=blocked=unknown=0
    for win,_,_ in tr.tiles(grid,edge=edge):
        x,y=win[:2]
        inside=mask.ReadAsArray(*win)>0
        _,ok=geo.pixels(product,win)
        tag,local=evidence(grid,dem,win,kernel,surface,fill,risks,sight)
        tag[~ok]|=FLAGS["projected_missing"]
        tag[ok&(tag&(1|2|128)>0)]|=FLAGS["contradictory"]
        for key,flag in FLAGS.items():
            counts[key]+=int((inside&(tag&flag>0)).sum())
        valid=ok&inside
        lost=~ok&inside
        for k,bit in (("outside",128),("centre",1),("neighbour",2)):
            missing[k]+=int((lost&(tag&bit>0)).sum())
        missing["other"]+=int((lost&((tag&(1|2|128))==0)).sum())
        available+=int(valid.sum())
        total+=int(inside.sum())
        filled+=int((valid&((tag&(8|16))>0)).sum())
        visible+=int((valid&(local==1)).sum())
        blocked+=int((valid&(local==2)).sum())
        unknown+=int((valid&~np.isin(local,(1,2))).sum())
        tr.write(out,x,y,tag,inside)
        if vis:
            tr.write(vis,x,y,local,inside)
        if cfg:
            light,margin=sun.sample(solar,dem,*offsets(grid,dem,win))
            # Only a measured image location can be described as illuminated.
            # Projection with a missing / filled support kernel is insufficient.
            doubtful=(tag&(1|2|8|16|32|64|128|256))>0
            light[doubtful]=sun.CODES["unknown"]
            tr.write(sun_out,x,y,light,valid)
            tr.write(sun_angle,x,y,margin,valid&~doubtful)
            for k,v in sun.CODES.items():
                sun_counts[k]+=int((valid&(light==v)).sum())
    out.FlushCache()
    if vis:
        vis.FlushCache()
    if available+sum(missing.values())!=total:
        raise ValueError("正射地形支撑与实际缺测数量无法核对")
    if summary:
        if visible+blocked+unknown!=available:
            raise ValueError("通视计数与实际正射支持不一致")
        summary.update(blocked=blocked,unknown=unknown)
    extra={}
    if cfg:
        sun_out.FlushCache()
        sun_angle.FlushCache()
        if sum(sun_counts.values())!=available:
            raise ValueError("太阳光照分类与正射有效格数不一致")
        extra["solar"]=dict(source=cfg["source"],distance_m=cfg["distance_m"],cell=sampled["cell"],
                terrain_m=dem["resolution_m"],usable=sampled["usable"],total=sampled["total"],
                positions=sum(1 for k in cfg["knots"] if k["sun_m"]),warning=cfg["warning"],
                checked=sum(k["checked"] for k in cfg["knots"]),counts=sun_counts,
                codes=sun.CODES,radius_m=sun.R_SUN,method="solar_section_v1")
    return dict(**extra,kernel=kernel,flags=FLAGS,counts=counts,missing=missing,available=available,
                affected=filled,trace=summary,clear=visible if summary else None,
                verified=bool(kernel and not counts["contradictory"]))


if __name__=="__main__":
    gdal.UseExceptions()
    req=json.loads(Path("support-input.json").read_text(encoding="utf8"))
    key=sys.argv[1]
    data=probe(req) if key=="probe" else inspect(req)
    Path(key+".json" if key=="probe" else "support.json").write_text(json.dumps(data,allow_nan=False))

