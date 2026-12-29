"""Windowed map and value inspection, in the selected isolated GDAL interpreter.

Identifiers, paths, fingerprints and grids are resolved by result_index. There
is no arbitrary remote or local dataset opening interface.
"""
from collections import OrderedDict
import csv
from functools import lru_cache
import json
import math
import os
from pathlib import Path
import sys

import numpy as np
from osgeo import gdal, ogr, osr

if __package__:
    from . import production_raster as geo,result_seams,result_spots,result_alignment
else:
    sys.path.insert(0,str(Path(__file__).resolve().parent))
    import production_raster as geo
    import result_seams
    import result_spots
    import result_alignment


R=1737400.
TILE=256
LIMIT=512
_data=OrderedDict()


def _check(entry):
    st=os.stat(entry["path"],follow_symlinks=False)
    if [st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns]!=entry["attrs"]:
        raise ValueError("原始成果已改变，请重新打开成果")


def dataset(entry):
    _check(entry)
    key=entry["path"],entry["layer"]["sha256"],tuple(entry["attrs"])
    ds=_data.get(key)
    if ds is None:
        ds=gdal.OpenEx(entry["path"],gdal.OF_RASTER|gdal.OF_READONLY,allowed_drivers=["GTiff"])
        grid=entry["grid"]
        srs=osr.SpatialReference()
        srs.ImportFromWkt(grid["wkt"])
        actual=ds.GetSpatialRef() if ds else None
        if (not actual or not actual.IsProjected() or actual.IsCompound() or
                abs(actual.GetSemiMajor()-R)>1.e-4 or abs(actual.GetSemiMinor()-R)>1.e-4 or
                abs(actual.GetLinearUnits()-1)>1.e-9 or
                (not actual.IsSame(srs) and geo._projection_parameters(actual)!=geo._projection_parameters(srs))
                or not np.allclose(ds.GetGeoTransform(),geo.geotransform(grid),atol=1.e-6,rtol=0)
                or (ds.RasterXSize,ds.RasterYSize)!=(grid["width"],grid["height"])
                or ds.RasterCount!=entry["layer"]["bands"]):
            raise ValueError("实际投影、图幅或波段与此运行的月球网格不一致")
        if entry["layer"]["type"]=="elevation" and (
                ds.GetMetadataItem("HEIGHT_REFERENCE")!="sphere_1737400"
                or ds.GetRasterBand(1).GetUnitType()!="m"):
            raise ValueError("高程缺少月球参考球与米制单位声明")
        _data[key]=ds
        if len(_data)>24:
            _data.popitem(last=False)
    _data.move_to_end(key)
    return ds


def band_for(entry):
    ds=dataset(entry)
    band=ds.GetRasterBand(entry["band"])
    if (gdal.DataTypeIsComplex(band.DataType) or band.GetColorTable() is not None or
            band.GetScale() not in (None,1.) or band.GetOffset() not in (None,0.)):
        raise ValueError("该波段不能按原始标量读取")
    return band


def read(entry,win,step=1):
    band=band_for(entry)
    opts={} if step==1 else dict(buf_xsize=math.ceil(win[2]/step),buf_ysize=math.ceil(win[3]/step))
    z=band.ReadAsArray(*win,**opts)
    valid=np.isfinite(z)&(np.abs(z.astype("f8"))<1.e29)
    if not band.GetMaskFlags()&gdal.GMF_ALL_VALID:
        valid&=band.GetMaskBand().ReadAsArray(*win,**opts)!=0
    nd=band.GetNoDataValue()
    if nd is not None:
        valid&=z!=nd
    return z,valid


def gridsame(a,b):
    return all(a[k]==b[k] for k in ("width","height","extent","resolution_m","proj","radius_m"))


@lru_cache(maxsize=10)
def transforms(proj):
    from pyproj import Proj
    return Proj(proj)


def coordinates(grid,cols,rows):
    """Map from zero-based centres to the projected coordinates."""
    x0,_,_,y0=grid["extent"]
    res=grid["resolution_m"]
    return x0+(np.asarray(cols)+.5)*res,y0-(np.asarray(rows)+.5)*res


def pixels(grid,x,y):
    x0,_,_,y0=grid["extent"]
    res=grid["resolution_m"]
    return np.floor((np.asarray(x)-x0)/res).astype("i8"),np.floor((y0-np.asarray(y))/res).astype("i8")


def geographic(grid,x,y):
    lon,lat=transforms(grid["proj"])(x,y,inverse=True)
    return (np.asarray(lon)+180)%360-180,np.asarray(lat)


def _vector(lon,lat):
    l,b=np.deg2rad(lon),np.deg2rad(lat)
    return np.stack([np.cos(l)*np.cos(b),np.sin(l)*np.cos(b),np.sin(b)],axis=-1)


def area_for(grid,win,step=1):
    """Rasterise the frozen AOI only over this window, holes included."""
    if "mask" not in grid:
        raise ValueError("未找到冻结的出图范围")
    x,y,w,h=win
    srs=osr.SpatialReference()
    srs.ImportFromWkt(grid["wkt"])
    srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    geom=ogr.CreateGeometryFromJson(json.dumps(grid["mask"]))
    if geom is None:
        raise ValueError("无法重建原出图范围")
    geom.AssignSpatialReference(srs)
    driver="MEM" if int(gdal.VersionInfo("VERSION_NUM"))>=3110000 else "Memory"
    data=ogr.GetDriverByName(driver).CreateDataSource("")
    lyr=data.CreateLayer("boundary",srs,geom.GetGeometryType())
    feature=ogr.Feature(lyr.GetLayerDefn())
    feature.SetGeometry(geom)
    lyr.CreateFeature(feature)
    pixel=grid["resolution_m"]
    ds=gdal.GetDriverByName("MEM").Create("",math.ceil(w/step),math.ceil(h/step),1,gdal.GDT_Byte)
    ds.SetProjection(grid["wkt"])
    ds.SetGeoTransform((grid["extent"][0]+x*pixel,pixel*step,0,grid["extent"][3]-y*pixel,0,-pixel*step))
    if gdal.RasterizeLayer(ds,[1],lyr,burn_values=[1])!=0:
        raise ValueError("不能确定像元中心是否位于出图范围内")
    return ds.ReadAsArray()>0


def relief(entry,win,mode,azimuth=315.,sun=45.):
    """Resolve gradients in the true east/north frame, including polar convergence."""
    grid=entry["grid"]
    x,y,w,h=win
    a,b=max(0,x-1),max(0,y-1)
    right=min(x+w+1,grid["width"])
    bottom=min(y+h+1,grid["height"])
    z,valid=read(entry,(a,b,right-a,bottom-b))
    pad=np.full((h+2,w+2),np.nan)
    pad[b-y+1:bottom-y+1,a-x+1:right-x+1]=np.where(valid,z,np.nan)
    # Height increments for a one-cell step east in grid coordinates and
    # one step upwards. Local east/north dot products handle seam wrapping.
    dzx=(pad[1:-1,2:]-pad[1:-1,:-2])*.5
    dzy=(pad[:-2,1:-1]-pad[2:,1:-1])*.5
    xx,yy=coordinates(grid,*np.meshgrid(np.arange(x,x+w),np.arange(y,y+h)))
    lon,lat=geographic(grid,xx,yy)
    l,t=np.deg2rad(lon),np.deg2rad(lat)
    def offsets(x1,y1):
        l1,t1=map(np.deg2rad,geographic(grid,x1,y1))
        return (R*np.cos(t1)*np.sin(l1-l),
                R*(np.sin(t1)*np.cos(t)-np.cos(t1)*np.sin(t)*np.cos(l1-l)))
    r=grid["resolution_m"]
    ex,nx=offsets(xx+r,yy)
    ey,ny=offsets(xx,yy+r)
    det=ex*ny-ey*nx
    known=np.isfinite(pad[1:-1,1:-1])&np.isfinite(dzx)&np.isfinite(dzy)&(np.abs(det)>1.e-12)
    east=(ny*dzx-nx*dzy)/np.where(known,det,1)
    north=(ex*dzy-ey*dzx)/np.where(known,det,1)
    gradient=np.hypot(east,north)
    slope=np.arctan(gradient)
    if mode=="slope":
        return np.degrees(slope),known
    bearing=np.arctan2(-east,-north)
    oriented=np.abs(lat)<90-1.e-9
    if mode=="aspect":
        return np.degrees(bearing)%360,known&(gradient>1.e-10)&oriented
    az,alt=math.radians(azimuth),math.radians(sun)
    cos_i=math.sin(alt)*np.cos(slope)+math.cos(alt)*np.sin(slope)*np.cos(az-bearing)
    return np.clip(255*cos_i,0,255),known&oriented


def sample_values(entry,cols,rows,*,inside_aoi=False):
    """Group random reads into occupied tiles without reading a large bbox."""
    g=entry["grid"]
    values=np.full(len(cols),np.nan)
    inside=(cols>=0)&(rows>=0)&(cols<g["width"])&(rows<g["height"])
    idx=np.flatnonzero(inside)
    keys=(rows[idx]//TILE)*math.ceil(g["width"]/TILE)+cols[idx]//TILE
    order=np.argsort(keys)
    for seq in np.split(idx[order],np.flatnonzero(np.diff(keys[order]))+1):
        if len(seq)==0:
            continue
        x,y=cols[seq].min(),rows[seq].min()
        win=tuple(map(int,(x,y,cols[seq].max()-x+1,rows[seq].max()-y+1)))
        z,ok=read(entry,win)
        if inside_aoi:
            ok &= area_for(g,win)
        rc=rows[seq]-y,cols[seq]-x
        values[seq]=np.where(ok[rc],z[rc],np.nan)
    return values


def nullable(values):
    return [float(z) if math.isfinite(z) else None for z in values]


def _trace_length(chain,z,cols,rows,ok):
    """Join each occupied cell once per traversal at its mid-distance, with
    exact endpoints per valid run. No 3-D distance across missing support.
    """
    edges=np.flatnonzero(np.diff(np.r_[False,ok,False])).reshape(-1,2)
    if not len(edges):
        return 0.
    start,end=edges[:,0],edges[:,1]-1
    split=(~ok[1:]|~ok[:-1]|(cols[1:]!=cols[:-1])|(rows[1:]!=rows[:-1]))
    first=np.flatnonzero(ok&np.r_[True,split])
    last=np.flatnonzero(ok&np.r_[split,True])
    d=np.r_[chain[start],(chain[first]+chain[last])*.5,chain[end]]
    r=R+z[np.r_[start,first,end]]
    idx=d.argsort(kind="stable")
    gaps=np.searchsorted(chain[start],d[idx],side="right")
    r=r[idx]
    s=np.diff(d[idx])/(2*R)
    length=np.hypot(np.diff(r),2*np.sqrt(r[:-1]*r[1:])*np.sin(s))
    return float(length[np.diff(gaps)==0].sum())


def _profile_display(z,limit):
    # Keep peaks, valleys and a missing sample from every bucket. Also
    # return an explicit break bit if multiple gaps cannot all be drawn.
    if len(z)<=limit:
        return np.arange(len(z))
    selection=[0,len(z)-1]
    for idx in np.array_split(np.arange(1,len(z)-1),(limit-2)//3):
        zz=z[idx]
        valid=np.isfinite(zz)
        if valid.any():
            selection.extend([idx[np.nanargmax(zz)],idx[np.nanargmin(zz)]])
        if not valid.all():
            selection.append(idx[np.argmin(valid)])
    return np.unique(selection)


def profile(req):
    entry=req["entry"]
    g=entry["grid"]
    xy=np.array(req["points"],float)
    vectors=_vector(*geographic(g,xy[:,0],xy[:,1]))
    a,b=vectors[:-1],vectors[1:]
    theta=np.arctan2(np.linalg.norm(np.cross(a,b),axis=1),np.sum(a*b,axis=1))
    if not np.isfinite(theta).all() or np.any(theta>math.pi-1e-6):
        raise ValueError("测线跨度过大，请分段绘制")
    distances=R*theta
    length=float(distances.sum())
    if length<=.0001:
        raise ValueError("请选择不同的剖面端点")
    spacing=g["resolution_m"]*.45
    if length/spacing>240_000:
        raise ValueError("测线过长，请分段绘制，每段不超过约 10 万像元")
    parts=[]
    for start,end,alpha,d in zip(a,b,theta,distances,strict=True):
        if d<=1.e-6:
            continue
        steps=max(1,math.ceil(d/spacing))
        fraction=(np.arange(steps)/steps)[:,None]
        u=(np.sin((1-fraction)*alpha)*start+np.sin(fraction*alpha)*end)/math.sin(alpha)
        parts.append((u,np.arange(steps)*d/steps,d))
    vectors=np.concatenate([p[0] for p in parts]+[vectors[-1:]])
    chain=np.concatenate([p[1]+sum(t[2] for t in parts[:i]) for i,p in enumerate(parts)]+[[length]])
    lon,lat=np.degrees(np.arctan2(vectors[:,1],vectors[:,0])),np.degrees(np.arcsin(np.clip(vectors[:,2],-1,1)))
    x,y=transforms(g["proj"])(lon,lat)
    cols,rows=pixels(g,x,y)
    if not np.isfinite([x,y]).all():
        raise ValueError("测线超出当前投影，请调整端点")
    z=sample_values(entry,cols,rows,inside_aoi=True)
    ok=np.isfinite(z)
    idx=_profile_display(z,req["limit"])
    breaks=np.r_[False,np.diff(np.cumsum(~ok)[idx])>0]
    out=dict(length_m=length,spacing_m=spacing,distance=chain[idx].tolist(),values=nullable(z[idx]),
             x=x[idx].tolist(),y=y[idx].tolist(),lon=lon[idx].tolist(),lat=lat[idx].tolist(),
             rows=rows[idx].tolist(),cols=cols[idx].tolist(),valid=int(ok[idx].sum()),
             break_before=breaks.tolist(),traced=len(z),decimated=len(idx)<len(z))
    if entry["layer"]["type"]=="elevation":
        pairs=ok[:-1]&ok[1:]
        out["supported_m"]=float(np.diff(chain)[pairs].sum())
        out["slope_length_m"]=_trace_length(chain,z,cols,rows,ok)
    for name,source in req.get("context",{}).items():
        if gridsame(g,source["grid"]):
            context=sample_values(source,cols[idx],rows[idx])
            out.setdefault("context",{})[name]=nullable(np.where(ok[idx],context,np.nan))
    return out



def _cutout(grid,col,row,radius):
    x0,y0=max(0,col-radius),max(0,row-radius)
    x1,y1=min(grid["width"],col+radius+1),min(grid["height"],row+radius+1)
    win=(x0,y0,x1-x0,y1-y0)
    dst=np.s_[y0-row+radius:y1-row+radius,x0-col+radius:x1-col+radius]
    return win,dst,area_for(grid,win)


def _contrast(z,ok,side,dst):
    """Display contrast is local to each image, never used to infer validity."""
    import base64

    raw=z[ok].astype("f8")
    grey=np.zeros((side,side),"u1")
    valid=np.zeros((side,side),bool)
    valid[dst]=ok
    lo=hi=None
    if raw.size:
        lo,hi=map(float,np.percentile(z[ok],[2,98]))
        if hi<=lo:
            lo,hi=float(raw.min()),float(raw.max())
        grey[valid]=np.rint(np.clip((raw-lo)/(hi-lo),0,1)*255) if hi>lo else 127
    image=png(np.repeat(grey[:,:,None],3,axis=2),valid)
    return base64.b64encode(image).decode("ascii"),valid,[lo,hi]


def ground_pair(req):
    """Orthos on the original grid, padded with transparency outside the AOI."""
    side=req["side"]
    if len(req["sources"])!=2 or side not in (33,65,129,257,513):
        raise ValueError("请指定两景正射和可用窗口大小")
    frames=[]
    for ref in req["sources"]:
        entry=ref["entry"]
        grid=entry["grid"]
        col,row=ref["center"]
        x,y=ref["pixel"]
        radius=side//2
        if (not gridsame(req["sources"][0]["entry"]["grid"],grid) or
                not 0<=x<grid["width"] or not 0<=y<grid["height"] or
                abs(x-col)>radius or abs(y-row)>radius):
            raise ValueError("正射窗口与所选量测不符")
        win,dst,inside=_cutout(grid,col,row,radius)
        z,ok=read(entry,win)
        ok &= inside
        idx=y-win[1],x-win[0]
        data,_,stretch=_contrast(z,ok,side,dst)
        frames.append(dict(left=col-radius,top=row-radius,width=side,height=side,
                           sample=x,line=y,raw=float(z[idx]) if ok[idx] else None,
                           valid_pixels=int(ok.sum()),stretch=stretch,png=data))
    return frames


def source_pair(req):
    """Two full-resolution, same-position cutouts, each in its own native units."""
    import base64

    grid=req["entry"]["grid"]
    col,row,radius=req["column"],req["row"],req["radius"]
    single=(col,row,1,1)
    if not area_for(grid,single)[0,0]:
        raise ValueError("该位置在出图范围外")
    win,dst,inside=_cutout(grid,col,row,radius)
    x0,y0=win[:2]
    side=radius*2+1
    outputs=[]
    if len(req["sources"])!=2:
        raise ValueError("请同时指定主景和备选景")
    # Bit 0 / 1: measured values of the primary / alternate orthos. Bit 2:
    # this pixel already has a selected source on the parent DOM. Never
    # infer validity from the stretched greyscale or the selected label at
    # just the centre. Padding, the exterior and holes remain zero.
    support=np.zeros((side,side),"u1")
    for i,ref in enumerate(req["sources"]):
        label,known=read(ref["labels"],single if i else win)
        index=(0,0) if i else (row-y0,col-x0)
        if not known[index] or label[index]!=ref["index"]:
            raise ValueError("该格的主景或备选编号与查值记录不一致，请重新点选")
        entry=ref["entry"]
        layer=entry["layer"]
        z,ok=read(entry,win)
        ok &= inside
        if not ok[row-y0,col-x0]:
            raise ValueError("此处缺少原正射观测，请核查来源")
        value=float(z[row-y0,col-x0])
        image,valid,stretch=_contrast(z,ok,side,dst)
        if not i:
            support[dst][inside & known & (label>0)]=4
        support[valid]|=1<<i
        outputs.append(dict(product=ref["product"],index=ref["index"],unit=layer["unit"],
                            sensor=layer["sensor"],value=value,valid=int(ok.sum()),
                            sha256=layer["sha256"],stretch=stretch,png=image))
    return dict(column=col,row=row,side=side,resolution_m=grid["resolution_m"],sources=outputs,
                support=base64.b64encode(support.tobytes()).decode("ascii"))


def seam_neighbours(entry,context,col,row):
    """Four-connected primary-source changes, in display units only."""
    g=entry["grid"]
    src=context.get("source")
    if not src or not gridsame(g,src["grid"]):
        return []
    x,y=max(col-1,0),max(row-1,0)
    win=x,y,min(g["width"],col+2)-x,min(g["height"],row+2)-y
    z,m=read(entry,win)
    labels,known=read(src,win)
    ok=m&known&(labels>0)&(labels==np.floor(labels))&area_for(g,win)
    center=row-y,col-x
    if not ok[center]:
        return []
    others=[]
    for r,c in zip(*np.nonzero(ok&(labels!=labels[center]))):
        if abs(r+y-row)+abs(c+x-col)!=1:
            continue
        others.append(dict(row=int(r+y),column=int(c+x),primary=int(labels[center]),
                           other=int(labels[r,c]),value=float(z[r,c]),
                           delta=float(z[r,c])-float(z[center])))
    before=context.get("unadjusted")
    if others and before and gridsame(g,before["grid"]):
        raw,good=read(before,win)
        for item in others:
            index=item["row"]-y,item["column"]-x
            if good[center] and good[index]:
                item["before"]=float(raw[index])-float(raw[center])
    return sorted(others,key=lambda a:-abs(a["delta"]))


def probe(req):
    grid=req["entry"]["grid"]
    px,py=req["point"]
    col,row=map(int,pixels(grid,px,py))
    if col<0 or row<0 or col>=grid["width"] or row>=grid["height"]:
        raise ValueError("请在成果图幅内点选")
    x,y=map(float,coordinates(grid,col,row))
    lon,lat=geographic(grid,x,y)
    inside=bool(area_for(grid,(col,row,1,1))[0,0])
    data=[]
    for entry in [req["entry"],*req.get("context",{}).values()]:
        g=entry["grid"]
        if g["proj"]==grid["proj"]:
            u,v=x,y
        else:
            u,v=transforms(g["proj"])(float(lon),float(lat))
        c,r=map(int,pixels(g,u,v))
        value=None
        layer=entry["layer"]
        if 0<=c<g["width"] and 0<=r<g["height"]:
            z,ok=read(entry,(c,r,1,1))
            if ok[0,0]:
                value=float(z[0,0])
        band=band_for(entry)
        item=dict(id=layer["id"],role=layer["role"],unit=layer["unit"],value=value,
                  title=layer["title"],band=entry["band"],label=band.GetDescription()[:150],
                  row=r,column=c,sha256=layer["sha256"])
        if value is not None and layer["type"]=="category":
            item["meaning"]=layer["codes"].get(str(int(value)))
        if value is not None and layer["type"]=="flags":
            item["flags"]=[t for bit,t in layer["bits"].items() if int(value)&int(bit)]
        data.append(item)
    result=dict(inside=inside,row=row,column=col,x=x,y=y,lon=float(lon),lat=float(lat),values=data)
    if req.get("alignment","").startswith("projected_"):
        u,v=result_alignment.projected_xy(grid,req["peer"]["grid"],row,col)
        if math.isfinite(u) and math.isfinite(v):
            result["peer_point"]=[u,v]
    if req.get("alignment"):
        aligned,ok,common_area=result_alignment.aligned(req,(col,row,1,1),read,area_for)
        result.update(in_common_area=bool(common_area[0,0]),peer_supported=bool(ok[0,0]))
        if req.get("numeric"):
            value=data[0]["value"]
            b=float(aligned[0,0]) if ok[0,0] else None
            result.update(aligned_b=b,delta=b-value if b is not None and value is not None else None)
    primary=req["entry"]["layer"]
    if inside and primary.get("kind")=="dom_fusion" and primary["role"]=="product":
        result["seam_neighbours"]=seam_neighbours(req["entry"],req.get("context",{}),col,row)
    if primary["type"]=="elevation" and inside:
        for key in ("slope","aspect"):
            v,m=relief(req["entry"],(col,row,1,1),key)
            result[key]=float(v[0,0]) if m[0,0] else None
        if data[0]["value"] is not None:
            l,t=max(0,col-1),max(0,row-1)
            win=l,t,min(grid["width"],col+2)-l,min(grid["height"],row+2)-t
            z,known=read(req["entry"],win)
            known &= area_for(grid,win)
            neighbours=[]
            for r,c in zip(*np.nonzero(known)):
                if abs(r+t-row)+abs(c+l-col)!=1:
                    continue
                delta=float(z[r,c])-data[0]["value"]
                neighbours.append(dict(row=int(r)+t,column=int(c)+l,delta_m=delta,value_m=float(z[r,c])))
            if neighbours:
                result["adjacent"]=max(neighbours,key=lambda n:abs(n["delta_m"]))
    return result


RAMPS={
    "grey":((10,13,17),(248,250,252)),
    "terrain":((21,36,81),(38,101,144),(87,170,160),(205,216,146),(218,154,93),(130,73,74),(252,248,241)),
    "change":((28,69,151),(65,160,225),(235,237,233),(255,165,70),(172,41,48)),
    "heat":((20,37,80),(23,115,162),(25,195,185),(246,214,82),(248,94,66)),
    "aspect":((249,91,77),(237,182,67),(159,213,65),(41,201,132),(30,189,223),(80,122,242),(186,98,229),(231,81,180),(249,91,77))
}
PALETTE=np.array([(45,59,80),(58,153,234),(21,191,151),(202,129,237),(247,183,72),
                  (248,108,87),(119,201,243),(128,208,103),(246,135,198),(111,108,228),
                  (214,215,114),(238,130,53),(0,162,184)],"u1")


def colour(z,valid,palette,bounds):
    if palette=="codes":
        indices=np.where(valid,z,0).astype("i8")
        return PALETTE[np.where(indices>0,1+(indices-1)%(len(PALETTE)-1),0)]
    if palette=="risk":
        return np.where((z>0)[:,:,None],np.uint8([255,125,56]),np.uint8([47,102,116]))
    low,high=bounds
    t=np.clip((np.where(valid,z,low)-low)/(high-low),0,1)
    ramp=np.array(RAMPS[palette],float)
    p=t*(len(ramp)-1)
    left=np.minimum(len(ramp)-2,p.astype(int))
    return np.rint(ramp[left]+(p-left)[...,None]*(ramp[left+1]-ramp[left])).astype("u1")


def png(rgb,valid):
    ds=gdal.GetDriverByName("MEM").Create("",rgb.shape[1],rgb.shape[0],4,gdal.GDT_Byte)
    for k,meaning in enumerate((gdal.GCI_RedBand,gdal.GCI_GreenBand,gdal.GCI_BlueBand,gdal.GCI_AlphaBand)):
        band=ds.GetRasterBand(k+1)
        band.SetColorInterpretation(meaning)
        band.WriteArray(rgb[:,:,k] if k<3 else (valid.astype("u1")*255))
    path="/vsimem/workbench-tile.png"
    try:
        gdal.GetDriverByName("PNG").CreateCopy(path,ds,options=["ZLEVEL=2"]).FlushCache()
        return bytes(gdal.VSIGetMemFileBuffer_unsafe(path))
    finally:
        gdal.Unlink(path)


def _height_peak(entry,w,h):
    """Never infer an extremum from display samples or overviews."""
    if w*h>4*1024**2:
        table=entry.get("spot_table")
        if not table or table["attrs"][2]>16*1024**2:
            return None
        try:
            _check(table)
            best=result_spots.peak_cell(table["path"])
            _check(table)
        except (OSError,ValueError,IndexError,KeyError,csv.Error):
            return None
        if not best or not (0<=best["row"]<h and 0<=best["column"]<w):
            return None
        z,ok=read(entry,(best["column"],best["row"],1,1))
        if ok[0,0] and z[0,0]>=0 and math.isclose(float(z[0,0]),best["value"],rel_tol=2e-6,abs_tol=1e-7):
            return best
        return None
    found=None
    for y in range(0,h,512):
        for x in range(0,w,512):
            z,ok=read(entry,(x,y,min(w-x,512),min(h-y,512)))
            if not ok.any():
                continue
            r,c=np.unravel_index(np.argmax(np.where(ok,z,-np.inf)),z.shape)
            value=float(z[r,c])
            if value>=0 and (found is None or value>found["value"]):
                found=dict(row=y+int(r),column=x+int(c),value=value)
    return found


def inspect(entry):
    ds=dataset(entry)
    band=band_for(entry)
    layer=entry["layer"]
    lo,hi=layer["range"]
    cls=layer["type"]
    palette={"elevation":"terrain","terrain":"terrain","residual":"change","flags":"risk","category":"codes",
             "count":"heat","metric":"heat"}.get(cls,"grey")
    if cls=="visual":
        lo,hi=0,255
    if layer.get("role") in ("tone_shift","tone_initial"):
        lo,hi=-10,10
    if cls in ("category","flags"):
        lo,hi=0,len(PALETTE)-1
    if lo is None or hi is None or not lo<hi:
        # Small, deterministic samples only. The display range is never
        # interpreted as a minimum/maximum measurement or a coverage statistic.
        w,h=ds.RasterXSize,ds.RasterYSize
        sample=[]
        size=min(5,math.ceil(max(w,h)/256))
        for y in np.linspace(0,max(0,h-96),min(size,math.ceil(h/96)),dtype=int):
            for x in np.linspace(0,max(0,w-96),min(size,math.ceil(w/96)),dtype=int):
                z,ok=read(entry,(int(x),int(y),min(96,w),min(96,h)))
                if ok.any():
                    sample.append(z[ok])
        if sample:
            v=np.concatenate(sample)
            lo,hi=map(float,np.percentile(v,[2,98]))
            if lo==hi:
                lo,hi=float(v.min()),float(v.max())
        if lo is None or hi is None:
            lo,hi=0,1
        if not lo<hi:
            gap=max(.0001,abs(lo)*.02)
            lo,hi=lo-gap,hi+gap
    if cls=="residual":
        top=max(abs(lo),abs(hi),1.e-6)
        lo,hi=-top,top
    extra={}
    if layer.get("kind")=="height_check" and layer.get("role")=="absolute":
        extra["peak"]=_height_peak(entry,ds.RasterXSize,ds.RasterYSize)
        if extra["peak"] and extra["peak"]["value"]>0:
            # This layer is a maximum per cell. A percentile stretch can
            # otherwise clip the very cell the user has just asked to see.
            lo,hi=0.,extra["peak"]["value"]
    return dict(label=band.GetDescription()[:150],number=entry["band"],nodata=band.GetNoDataValue(),**extra,
                unit=band.GetUnitType() or layer["unit"],palette=palette,range=[lo,hi],
                colors=PALETTE.tolist() if palette=="codes" else RAMPS.get(palette),
                bands=[ds.GetRasterBand(i+1).GetDescription()[:150] or str(i+1) for i in range(ds.RasterCount)])


def get_grid(req,win):
    mode=req["mode"]
    entry=req["entry"]
    if mode in ("aspect","slope","shade"):
        return relief(entry,win,mode,req["azimuth"],req["sun"])
    if mode=="switches":
        return result_seams.switch_overlay(req,win,read,area_for)
    if mode=="seams":
        return result_seams.overlay(req,win,read,area_for)
    if mode=="mapped":
        vals,valid,_=result_alignment.aligned(req,win,read,area_for)
        return vals,valid
    a,known=read(entry,win)
    if mode in ("difference","changes"):
        if req.get("alignment"):
            b,other,area=result_alignment.aligned(req,win,read,area_for)
        else:
            b,other=read(req["peer"],win)
            area=area_for(entry["grid"],win)
        if mode=="changes":
            return known.astype("u1")+other.astype("u1")*2,area
        return b.astype("f8")-a,known&other&area
    if entry["layer"]["type"] in ("count","category","flags") or entry["layer"]["role"]=="weights":
        known&=area_for(entry["grid"],win)
    return a,known


def _reduce(a,scale,operation=np.add):
    return operation.reduceat(operation.reduceat(a,np.arange(0,len(a),scale),axis=0),
                              np.arange(0,a.shape[1],scale),axis=1)


def flag_seek(req,*,budget=4*1024**2):
    """Find the next marked cell in row order within a bounded source read.

    Cursors are inclusive flat pixel numbers. A sparse search may return a
    continuation even if no location has been encountered in this batch.
    """
    grid=req["entry"]["grid"]
    w,h=grid["width"],grid["height"]
    bit=req["flag_mask"]
    cursor=req["cursor"]
    direction=-1 if req["reverse"] else 1
    while 0<=cursor<w*h and budget>0:
        row,col=divmod(cursor,w)
        # Scan full rows in GDAL-friendly chunks, limiting memory per read.
        rows=max(1,min(budget,1024**2)//w)
        lo,hi=(max(0,row-rows+1),row+1) if direction<0 else (row,min(h,row+rows))
        values,ok=get_grid(req,(0,lo,w,hi-lo))
        match=ok&((np.where(ok,values,0).astype("u4")&bit)!=0 if bit else values!=0)
        step=cursor-lo*w
        eligible=match.ravel()[step::direction]
        if eligible.any():
            index=cursor+direction*int(np.argmax(eligible))
            return dict(row=index//w,column=index%w,value=int(values.ravel()[index-lo*w]),cursor=None)
        budget-=(hi-lo)*w
        cursor=lo*w-1 if direction<0 else hi*w
    return dict(cursor=cursor if 0<=cursor<w*h else None)


def tile(req):
    col,row=req["tile"]
    scale=req["scale"]
    grid=req["entry"]["grid"]
    x,y=col*TILE*scale,row*TILE*scale
    w=min(TILE*scale,grid["width"]-x)
    h=min(TILE*scale,grid["height"]-y)
    if min(x,y)<0 or min(w,h)<1:
        raise ValueError("瓦片在成果图幅之外")
    z=np.zeros((TILE,TILE),float)
    visible=np.zeros_like(z,bool)
    cls=req["entry"]["layer"]["type"] if req["mode"]=="values" else req["mode"]
    if cls=="mapped" and not req["numeric"]:
        cls="category"
    size=max(LIMIT,scale)
    # Bounded source reads even for a single overview of a large product.
    for y0 in range(0,h,size):
        for x0 in range(0,w,size):
            ww,hh=min(size,w-x0),min(size,h-y0)
            area=(x+x0,y+y0,ww,hh)
            values,valid=get_grid(req,area)
            if cls=="flags":
                if req.get("flag_mask"):
                    values=np.where(valid,values,0).astype("u4")&req["flag_mask"]
                if req.get("flag_overlay"):
                    valid&=values!=0
            if scale>1:
                if cls in ("category","changes","aspect"):
                    r=np.minimum(np.arange(0,hh,scale)+scale//2,hh-1)
                    c=np.minimum(np.arange(0,ww,scale)+scale//2,ww-1)
                    ix=np.ix_(r,c)
                    values,valid=values[ix],valid[ix]
                elif cls in ("seams","switches"):
                    values=_reduce(values,scale,np.maximum)
                    valid=values>0
                elif cls=="flags":
                    values=_reduce(np.where(valid,values,0).astype("u4"),scale,np.bitwise_or)
                    valid=_reduce(valid,scale,np.logical_or)
                else:
                    count=_reduce(valid.astype("u4"),scale)
                    values=_reduce(np.where(valid,values,0.).astype("f8"),scale)/np.maximum(count,1)
                    valid=count>0
            yy,xx=y0//scale,x0//scale
            dest=np.s_[yy:yy+len(valid),xx:xx+valid.shape[1]]
            z[dest]=values
            visible[dest]=valid
    rgb=colour(z,visible,req["palette"],req["range"])
    return png(rgb,visible)


class _Difference:
    """Streaming aggregates for one part of A's frame, without rereading either raster."""
    def __init__(self):
        self.counts=np.zeros(4,"i8")
        self.squares=self.total=self.absolute=0.
        self.minimum,self.maximum=math.inf,-math.inf
        self.peak=None
        self.higher=self.lower=0

    def update(self,g,x,y,classes,a,b,numeric):
        self.counts+=np.bincount(classes.ravel(),minlength=5)[:4]
        common=classes==3
        if not numeric or not common.any():
            return
        z=b[common].astype("f8")-a[common]
        self.total+=float(z.sum())
        self.squares+=float(z@z)
        self.absolute+=float(np.abs(z).sum())
        self.higher+=int(np.count_nonzero(z>0))
        self.lower+=int(np.count_nonzero(z<0))
        k=int(np.argmax(np.abs(z)))
        if self.peak is None or abs(z[k])>abs(self.peak["delta"]):
            j,i=divmod(int(np.flatnonzero(common)[k]),common.shape[1])
            xy=list(map(float,coordinates(g,x+i,y+j)))
            self.peak=dict(row=y+j,column=x+i,point=xy,delta=float(z[k]))
        self.minimum=min(self.minimum,float(z.min()))
        self.maximum=max(self.maximum,float(z.max()))

    def summary(self):
        empty,lost,gained,common=map(int,self.counts)
        data=dict(neither=empty,lost=lost,gained=gained,common=common,area=int(self.counts.sum()))
        if self.peak:
            data.update(bias=self.total/common,rmse=math.sqrt(self.squares/common),mae=self.absolute/common,
                        min=self.minimum,max=self.maximum,peak=self.peak,higher=self.higher,lower=self.lower)
        return data


def _partitions(start,n,total):
    parts=min(4,total)
    for i in range(parts):
        lo,hi=total*i//parts,total*(i+1)//parts
        if lo<start+n and hi>start:
            yield i,lo,hi,slice(max(0,lo-start),min(n,hi-start))


def _fill_markers(spec,win,aligned=None):
    """Trace all contributors to an aligned height, never average mask codes."""
    if spec is None:
        return None
    shape=win[3],win[2]
    # 8 denotes a standalone reference, 16 a missing or invalid record.
    if spec["kind"]!="mask":
        return np.full(shape,{"stereo":0,"reference":8,"unknown":16}[spec["kind"]],"u1")
    layer=spec["entry"]
    def codes(box):
        values,ok=read(layer,box)
        return np.where(ok&np.isin(values,(0,1,2,4)),values,16).astype("u1")
    if not aligned or gridsame(aligned["entry"]["grid"],aligned["peer"]["grid"]):
        return codes(win)
    # The same support test as for B's height requires all positive-weight
    # contributors. Its complement detects even a tiny filled overlap.
    seen=set()
    def complete(_,box):
        v=codes(box)
        seen.update(np.unique(v))
        return np.zeros_like(v),v!=16
    _,known,_=result_alignment.aligned(aligned,win,complete,area_for)
    result=np.where(known,0,16).astype("u1")
    seen.discard(16)
    for code in seen-{0}:
        if len(seen)==1:
            result[known]=code
            break
        def absent(_,box):
            v=codes(box)
            return np.zeros_like(v),v!=code
        _,without,_=result_alignment.aligned(aligned,win,absent,area_for)
        result[known&~without]|=code
    return result


class _PairChange:
    """B compared to A, independently of holes or clipped extents in other peers."""
    def __init__(self,heights):
        self.values=_Difference()
        self.outside=self.unsupported=0
        self.sites={}
        self.clean=_Difference() if heights else None
        self.sources={k:np.zeros(17,"i8") for k in ("a","b","lost","gained")} if heights else {}

    def add(self,g,win,inside,overlap,a,av,b,bv,aligned,af,bf):
        x,y=win[:2]
        eligible=inside&overlap
        if aligned and aligned["peer"]["grid"]["proj"]==g["proj"]:
            # AOI polygons can extend past a clipped source raster.
            left,bottom,right,top=aligned["peer"]["grid"]["extent"]
            px,py=coordinates(g,np.arange(win[2])+x,np.arange(win[3])+y)
            eligible&=((px>=left)&(px<right))[None,:]&((py>bottom)&(py<=top))[:,None]
        self.outside+=int((inside&~eligible).sum())
        if aligned and (eligible&~bv).any():
            # A failed bilinear/area sample can mean an out-of-bounds
            # neighbour, partial support or an entirely empty B footprint.
            # Only the last is proof of a missing value in B.
            def missing(e,box):
                z,ok=read(e,box)
                return np.zeros_like(z),~ok
            _,empty,_=result_alignment.aligned(aligned,win,missing,area_for)
            incomplete=eligible&~bv&~empty
            self.unsupported+=int(incomplete.sum())
            eligible&=~incomplete
        classes=np.where(eligible,av.astype("u1")+2*bv.astype("u1"),4)
        self.values.update(g,x,y,classes,a,b,True)
        def sample(name,mask):
            previous=self.sites.get(name)
            if (previous and previous["row"]<=y) or not mask.any():
                return
            row,col=divmod(int(np.argmax(mask)),mask.shape[1])
            if previous and previous["row"]<=y+row:
                return
            self.sites[name]=dict(row=y+row,column=x+col,point=list(map(float,coordinates(g,x+col,y+row))))
        sample("gained",classes==2)
        sample("lost",classes==1)
        sample("neither",classes==0)
        sample("unassessed",inside&~eligible)
        if self.clean is None:
            return
        for name,mask,flags in (("a",eligible&av,af),("b",eligible&bv,bf),
                                ("lost",classes==1,af),("gained",classes==2,bf)):
            self.sources[name]+=np.bincount(flags[mask],minlength=17)
        sample("lola_a",eligible&av&((af&2)>0))
        sample("lola_b",eligible&bv&((bf&2)>0))
        clean=(classes==3)&(af==0)&(bf==0)
        self.clean.update(g,x,y,np.where(clean,3,4),a,b,True)

    def summary(self):
        row=dict(self.values.summary(),unassessed=self.outside+self.unsupported,
                 outside_b=self.outside,unsupported=self.unsupported,sites=self.sites)
        if self.clean is not None:
            # 'lola', 'interpolation' and 'reviewed' can overlap when the
            # resampling footprint crosses a source boundary.
            row["unfilled"]=self.clean.summary()
            row["sources"]={k:dict(unfilled=int(v[0]),interpolation=int(v[1:8:2].sum()),
                lola=int(v[2]+v[3]+v[6]+v[7]),reviewed=int(v[4:8].sum()),
                mixed=int(v[3]+v[5:8].sum()),reference=int(v[8]),unknown=int(v[16]))
                for k,v in self.sources.items()}
        return row


def series(req):
    """Preserve the fixed intersection and add a separate A-to-each comparison."""
    entry=req["entry"]
    g=entry["grid"]
    peers=req["groups"]
    weights=req.get("weights",[])
    totals=np.zeros(len(weights),"f8")
    supported=0
    stats=[_Difference() for _ in peers]
    fills=req.get("fills") or [None]*(1+len(peers))
    if len(fills)!=1+len(peers) or any(fills) and not all(fills):
        raise ValueError("对照版本与补缺记录数量不一致")
    pairs=[_PairChange(bool(fills[0])) for _ in peers]
    step=min(256,LIMIT)
    area=valid=anchor_area=0
    for y in range(0,g["height"],step):
        for x in range(0,g["width"],step):
            win=x,y,min(step,g["width"]-x),min(step,g["height"]-y)
            inside=area_for(g,win)
            if not inside.any():
                continue
            anchor_area+=int(inside.sum())
            a,av=read(entry,win)
            af=_fill_markers(fills[0],win)
            shared=inside.copy()
            common=inside&av
            values=[]
            for i,item in enumerate(peers):
                aligned=dict(entry=entry,**item) if item.get("alignment") else None
                if aligned:
                    b,bv,overlap=result_alignment.aligned(aligned,win,read,area_for)
                    shared&=overlap
                else:
                    b,bv=read(item["peer"],win)
                    overlap=inside
                bf=_fill_markers(fills[i+1],win,aligned)
                pairs[i].add(g,win,inside,overlap,a,av,b,bv,aligned,af,bf)
                common&=bv
                values.append(b)
            area+=int(shared.sum())
            common&=shared
            valid+=int(common.sum())
            if common.any():
                classes=np.where(common,3,4)
                for record,b in zip(stats,values):
                    record.update(g,x,y,classes,a,b,True)
                # Compare only the subset where every recorded stereo weight
                # stack sums to one. Fills and conflict adoptions have zero sum.
                if any(weights):
                    subset=common.copy()
                    shares={}
                    for index,stack in enumerate(weights):
                        if not stack:
                            continue
                        total=np.zeros(common.shape,"f8")
                        nac=np.zeros_like(total)
                        for band,sensor in enumerate(stack["sensors"],1):
                            z,ok=read(dict(stack["entry"],band=band),win)
                            subset&=ok&(z>=0)&(z<=1)
                            total+=z
                            if sensor=="nac":
                                nac+=z
                        subset&=np.abs(total-1)<=1.e-5
                        shares[index]=np.divide(nac,total,out=nac,where=subset)
                    supported+=int(subset.sum())
                    for index,nac in shares.items():
                        totals[index]+=nac[subset].sum()
    means=[float(v/supported) if stack and supported else None for stack,v in zip(weights,totals)]
    contributions=[None if value is None else dict(nac=value,shadowcam=1-value,
                   nac_delta_vs_a=value-means[0] if means[0] is not None else None,
                   shadowcam_delta_vs_a=means[0]-value if means[0] is not None else None) for value in means]
    return dict(area=area,common=valid,results=[item.summary() for item in stats],
                anchor_area=anchor_area,pairs=[item.summary() for item in pairs],
                weights=dict(sample="common_unit_sum_stereo_same_grid",cells=supported,contributions=contributions))


def compare(req):
    """Compare on A with the same support, AOI and sampling as the map."""
    if req.get("seams"):
        return result_seams.compare(req,read,area_for,LIMIT)
    entry,other=req["entry"],req["peer"]
    g=entry["grid"]
    regions={}
    for y in range(0,g["height"],LIMIT):
        for x in range(0,g["width"],LIMIT):
            win=(x,y,min(LIMIT,g["width"]-x),min(LIMIT,g["height"]-y))
            if req.get("alignment"):
                b,bv,area=result_alignment.aligned(req,win,read,area_for)
                if not area.any():
                    continue
            else:
                area=area_for(g,win)
                b,bv=read(other,win)
            a,av=read(entry,win)
            classes=np.where(area,av.astype("u1")+2*bv.astype("u1"),4)
            for row,y0,y1,ys in _partitions(y,win[3],g["height"]):
                for col,x0,x1,xs in _partitions(x,win[2],g["width"]):
                    key=row,col,x0,y0,x1,y1
                    if key not in regions:
                        regions[key]=_Difference()
                    regions[key].update(g,x+xs.start,y+ys.start,classes[ys,xs],a[ys,xs],b[ys,xs],req["numeric"])
    total=_Difference()
    details=[]
    for (row,col,x0,y0,x1,y1),part in sorted(regions.items()):
        if not part.counts.any():
            continue
        total.counts+=part.counts
        if part.peak:
            total.total+=part.total
            total.absolute+=part.absolute
            total.squares+=part.squares
            total.higher+=part.higher
            total.lower+=part.lower
            total.minimum=min(total.minimum,part.minimum)
            total.maximum=max(total.maximum,part.maximum)
            if total.peak is None or abs(part.peak["delta"])>abs(total.peak["delta"]):
                total.peak=part.peak
        details.append(dict(row=row,column=col,bounds=[x0,y0,x1,y1],**part.summary()))
    result=dict(total.summary(),numeric=req["numeric"],regions=details)
    if req.get("alignment"):
        result.update(alignment=req["alignment"],resolution_a=g["resolution_m"],
                      resolution_b=other["grid"]["resolution_m"])
    if req.get("spot_warning"):
        result["spot_warning"]=req["spot_warning"]
    if req.get("spots"):
        for table in req["spots"]["tables"]:
            _check(table)
        result["spots"]=result_spots.compare(req["spots"])
        for table in req["spots"]["tables"]:
            _check(table)
    return result

