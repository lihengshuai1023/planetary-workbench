"""GDAL-only side of a portable bundle. No mutable GDAL handles on sources."""
import csv
import json
import math
from pathlib import Path
import re

import numpy as np
from osgeo import gdal,ogr,osr

if __package__:
    from . import result_raster as rr,result_diagnostics as rd,result_terrain as rt
else:
    import result_raster as rr
    import result_diagnostics as rd
    import result_terrain as rt


TILE=256
MISSING=4294967295


def same(a,b):
    return a==b or (a is not None and b is not None and math.isnan(a) and math.isnan(b))


def spatial_match(srs,ref):
    return bool(srs and srs.IsProjected() and not srs.IsCompound()
                and abs(srs.GetSemiMajor()-rr.R)<1.e-4 and abs(srs.GetSemiMinor()-rr.R)<1.e-4
                and abs(srs.GetLinearUnits()-1)<1.e-9 and
                (srs.IsSame(ref) or rr.geo._projection_parameters(srs)==rr.geo._projection_parameters(ref)))


def tiff(path,g,count,dtype):
    driver=gdal.GetDriverByName("GTiff")
    options=["BIGTIFF=IF_SAFER","COMPRESS=DEFLATE","TILED=YES","BLOCKXSIZE=256","BLOCKYSIZE=256","NUM_THREADS=1"]
    ds=driver.Create(str(path),g["width"],g["height"],count,dtype,options=options)
    ds.SetProjection(g["wkt"])
    ds.SetGeoTransform(rr.geo.geotransform(g))
    ds.SetMetadataItem("LUNAR_RADIUS_M","1737400")
    return ds


def convert(src,path,classes):
    options=["COMPRESS=DEFLATE","BIGTIFF=IF_SAFER","BLOCKSIZE=256","NUM_THREADS=1",
             "OVERVIEWS=IGNORE_EXISTING","RESAMPLING="+("NEAREST" if classes else "AVERAGE")]
    out=gdal.GetDriverByName("COG").CreateCopy(str(path),src,options=options)
    out.FlushCache()
    out=None


def validate_copy(src,path,cog,generated=None,*,tags=None):
    ds=gdal.OpenEx(str(path),gdal.OF_RASTER|gdal.OF_READONLY,allowed_drivers=["GTiff"])
    if (not ds or ds.RasterCount!=src.RasterCount or ds.RasterXSize!=src.RasterXSize
            or ds.RasterYSize!=src.RasterYSize or not spatial_match(ds.GetSpatialRef(),src.GetSpatialRef())
            or not np.allclose(ds.GetGeoTransform(),src.GetGeoTransform(),rtol=0,atol=1.e-7)):
        raise ValueError("回读图幅、投影或网格不一致")
    if ds.GetMetadataItem("HEIGHT_REFERENCE")!=src.GetMetadataItem("HEIGHT_REFERENCE"):
        raise ValueError("回读高程基准不一致")
    if any(ds.GetMetadataItem(key) != value for key, value in (tags or {}).items()):
        raise ValueError("回读的交付图层用途或物理量不一致")
    if cog:
        if ds.GetMetadataItem("LAYOUT","IMAGE_STRUCTURE")!="COG":
            raise ValueError("文件未通过 COG 布局核对")
        from osgeo_utils.samples.validate_cloud_optimized_geotiff import validate
        _,errors,_=validate(ds,full_check=True)
        if errors:
            raise ValueError("COG 分块与概览层结构未通过 GDAL 完整核对")
    total=0
    samples=[]
    for k in range(1,ds.RasterCount+1):
        a,b=src.GetRasterBand(k),ds.GetRasterBand(k)
        nd=b.GetNoDataValue()
        sample=None
        if (a.DataType!=b.DataType or not same(a.GetNoDataValue(),b.GetNoDataValue())
                or a.GetUnitType()!=b.GetUnitType()):
            raise ValueError("原始数据类型、单位或 NoData 未能完整保留")
        if cog and max(b.XSize,b.YSize)>TILE and b.GetOverviewCount()==0:
            raise ValueError("COG 大图缺少概览层")
        for win,sl in rd.windows((0,0,a.XSize,a.YSize)):
            aa,bb=a.ReadAsArray(*win),b.ReadAsArray(*win)
            ma,mb=a.GetMaskBand().ReadAsArray(*win),b.GetMaskBand().ReadAsArray(*win)
            if (not np.array_equal(aa,bb,equal_nan=True) or not np.array_equal(ma,mb)
                    or generated is not None and not np.array_equal(generated(sl),bb)):
                raise ValueError("导出回读存在原值或掩膜差异，未交付此目录")
            # 为稀疏图层保留一个回读位置，避免 QGIS 抽查只碰到缺测格后再扫描全图。
            if sample is None:
                valid=(mb!=0)&np.isfinite(bb)&(np.abs(bb.astype("f8"))<1.e29)
                if nd is not None:
                    valid&=bb!=nd
                if valid.any():
                    row,col=divmod(int(valid.argmax()),win[2])
                    sample=[win[0]+col,win[1]+row]
            total+=aa.size
        samples.append(sample)
    return {"values_checked":total,"overviews":ds.GetRasterBand(1).GetOverviewCount(),"samples":samples}


def layer_tags(layer):
    """只写已核验的图层语义。主文件角色本身不能说明是 DOM、高差还是 DEM。"""
    role = layer["role"]
    kind = layer.get("kind") if role == "product" else role
    if layer["type"] in ("elevation", "terrain"):
        kind = "reference" if kind == "reference" else "dem"
    if not kind or not re.fullmatch(r"[a-zA-Z0-9_-]{1,40}", kind):
        kind = "unclassified"
    tags = {"WORKBENCH_ROLE": role, "WORKBENCH_PRODUCT": kind}
    unit = layer.get("unit") or ""
    if unit != "unknown" and (unit == "I/F" or re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,39}", unit)):
        tags["PIXEL_VALUES"] = unit
    return tags


def copy_map(e,dest,tmp,cog):
    src=rr.dataset(e)
    g=e["grid"]
    path=tmp/"clean.tif" if cog else dest
    path.parent.mkdir(parents=True,exist_ok=True)
    dest.parent.mkdir(parents=True,exist_ok=True)
    dtype=src.GetRasterBand(1).DataType
    out=tiff(path,g,src.RasterCount,dtype)
    role=e["layer"]["role"]
    tags = layer_tags(e["layer"])
    for key, value in tags.items():
        out.SetMetadataItem(key, value)
    for k in ("HEIGHT_REFERENCE","AREA_OR_POINT"):
        v=src.GetMetadataItem(k)
        if v and re.fullmatch(r"[A-Za-z0-9_.-]{1,60}",v):
            out.SetMetadataItem(k,v)
    masks=False
    for k in range(1,src.RasterCount+1):
        a,b=rr.band_for(dict(e,band=k)),out.GetRasterBand(k)
        nd=a.GetNoDataValue()
        if a.DataType!=dtype:
            raise ValueError("当前交付格式需各波段数据类型相同")
        if nd is not None:
            b.SetNoDataValue(nd)
        text=a.GetDescription()
        b.SetDescription(text if re.fullmatch(r"[a-zA-Z0-9_ .:一-鿿()%-]{1,100}",text) else role+" "+str(k))
        unit=a.GetUnitType()
        if unit:
            if not re.fullmatch(r"[A-Za-z0-9一-鿿 %°*/.()²_-]{1,60}",unit) or unit.startswith("/"):
                raise ValueError("波段单位包含无法核实的文本")
            b.SetUnitType(unit)
        if k==1 and a.GetMaskFlags()&gdal.GMF_PER_DATASET:
            out.CreateMaskBand(gdal.GMF_PER_DATASET)
            masks=True
        for win,_ in rd.windows((0,0,g["width"],g["height"])):
            b.WriteArray(a.ReadAsArray(*win),*win[:2])
            if masks and k==1:
                b.GetMaskBand().WriteArray(a.GetMaskBand().ReadAsArray(*win),*win[:2])
    out.FlushCache()
    out=None
    categorical=e["layer"]["type"] in ("flags","category","count")
    if cog:
        clean=gdal.Open(str(path))
        convert(clean,dest,categorical)
        clean=None
        path.unlink()
    result=validate_copy(src,dest,cog,tags=tags)
    rr._check(e)
    result.update(dtype=gdal.GetDataTypeName(dtype),unit=src.GetRasterBand(1).GetUnitType(),
        resampling=("nearest" if categorical else "average") if cog else None)
    return result


def diagnostic_map(path,work,g,key,cog):
    width,height=g["width"],g["height"]
    valid=np.memmap(work/"inside",mode="r",dtype="?",shape=(height,width))
    bits=np.memmap(work/key,mode="r",dtype="u4" if key=="bits" else "i4",shape=(height,width))
    def values(sl):
        return np.where(valid[sl],bits[sl].astype("u4"),MISSING).astype("u4")
    src_path=work/(key+".tif")
    out=tiff(src_path,g,1,gdal.GDT_UInt32)
    b=out.GetRasterBand(1)
    b.SetNoDataValue(MISSING)
    kind = "issue_bits" if key == "bits" else "gap_id"
    b.SetDescription(kind)
    tags = {"WORKBENCH_ROLE": kind, "WORKBENCH_PRODUCT": kind}
    for name, value in tags.items():
        out.SetMetadataItem(name, value)
    for win,sl in rd.windows((0,0,width,height)):
        b.WriteArray(values(sl),*win[:2])
    out.FlushCache()
    out=None
    src=gdal.Open(str(src_path))
    if cog:
        convert(src,path,True)
    else:
        gdal.GetDriverByName("GTiff").CreateCopy(str(path),src,options=["COMPRESS=DEFLATE","BIGTIFF=IF_SAFER","TILED=YES"]).FlushCache()
    return validate_copy(src,path,cog,values,tags=tags)


def labelled_issues(rgb,scale,largest):
    """Add callouts only to the quicklook. Anchor to a confirmed cell of the
    connected component (an arithmetic centroid can lie outside a crescent).
    """
    def plain():
        return rr.png(rgb,np.ones(rgb.shape[:2],bool)),[]
    if not largest:
        return plain()
    try:
        from PIL import Image,ImageDraw,ImageFont
        font=ImageFont.load_default(size=40)
    except (ImportError,TypeError,OSError):
        return plain()
    from io import BytesIO
    h,w=rgb.shape[:2]
    zoom=min(8,max(1,1100//max(h,w)))
    w,h=w*zoom,h*zoom
    pic=Image.fromarray(rgb.astype("uint8")).resize((w,h),Image.Resampling.NEAREST)
    draw=ImageDraw.Draw(pic)
    labels=[]
    occupied=[]
    def place(x,y,text):
        left,top,right,bottom=draw.textbbox((0,0),text,font=font)
        width,height=right-left+17,bottom-top+12
        if width+16>=w or height+16>=h:
            return None
        for radius in (1,2,3):
            for dx,dy in ((1,-1),(1,1),(-1,-1),(-1,1),(0,1),(0,-1),(1,0),(-1,0)):
                cx=x+dx*(width//2+20*radius)
                cy=y+dy*(height//2+22*radius)
                ax=max(4,min(cx-width//2,w-4-width))
                ay=max(4,min(cy-height//2,h-4-height))
                bx,by=ax+width,ay+height
                if ax-8<x<bx+8 and ay-8<y<by+8:
                    continue
                if any(ax-5<c and ay-5<d and bx+5>a and by+5>b for a,b,c,d in occupied):
                    continue
                return ax,ay,bx,by,left,top
    for p in largest[:5]:
        x=(p["col0"]//scale)*zoom+zoom//2
        y=(p["row0"]//scale)*zoom+zoom//2
        key=p["gap_id"]
        text="#"+str(key)
        loc=place(x,y,text)
        if loc:
            a,b,c,d,left,top=loc
            occupied.extend([(a,b,c,d),(x-7,y-7,x+7,y+7)])
            labels.append((key,(a,b,c,d),(x,y),(a+9-left,b+6-top)))
    for _,(a,b,c,d),(x,y),_ in labels:
        arrow=(x,y,min(c,max(a,x)),min(d,max(b,y)))
        draw.line(arrow,"#ffffff",6)
        draw.line(arrow,"#112b41",3)
        draw.ellipse((x-6,y-6,x+6,y+6),"#ffffff","#112b41",3)
    for key,rect,_,offset in labels:
        draw.rounded_rectangle(rect,7,"#112b41","#ffffff",2)
        draw.text(offset,"#"+str(key),font=font,fill="#ffffff")
    dst=BytesIO()
    pic.save(dst,format="PNG")
    return dst.getvalue(),[rec[0] for rec in labels]


def preview(entry,dest,work,largest=(),reasons=None):
    """Aggregate native values over valid AOI support for this single figure."""
    g=entry["grid"]
    info=rr.inspect(entry)
    scale=max(1,math.ceil(max(g["width"],g["height"])/1100))
    w,h=math.ceil(g["width"]/scale),math.ceil(g["height"]/scale)
    values=np.zeros((h,w),"f8")
    valid=np.zeros((h,w),"i8")
    area=np.zeros_like(valid)
    sampled=entry["layer"]["kind"]=="height_check"
    flagged=np.zeros((h,w),"u1") if sampled else np.zeros_like(valid)
    reasons=reasons or {}
    extent=(0,0,g["width"],g["height"])
    if work:
        shape=(g["height"],g["width"])
        inside=np.memmap(work/"inside",mode="r",dtype="?",shape=shape)
        flags=np.memmap(work/"bits",mode="r",dtype="u4",shape=shape)
    for win,sl in rd.windows(extent):
        x,y,width,height=win
        z,ok=rr.read(entry,win)
        a=inside[sl] if work else rr.area_for(g,win)
        ok &= a
        i,j=np.arange(y,y+height)//scale,np.arange(x,x+width)//scale
        loc=np.ix_(i,j)
        np.add.at(values,loc,np.where(ok,z,0.))
        np.add.at(valid,loc,ok)
        np.add.at(area,loc,a)
        if work:
            if sampled:
                # Only an explicit, unambiguous diagnosis establishes sample support.
                # Reduce in legend priority order, including across block boundaries.
                mask=flags[sl]
                state=np.ones(mask.shape,"u1")  # missing / conflicting evidence
                for key,rank in (("untested",0),("spot_failed",3)):
                    if bit:=reasons.get(key):
                        state[mask==bit]=rank
                state[ok]=2
                state[ok&((mask&(reasons.get("over") or 0))!=0)]=4
                state[~a]=0
                np.maximum.at(flagged,loc,state)
            else:
                np.add.at(flagged,loc,ok&(flags[sl]!=0))
    rgb=rr.colour(values/np.maximum(1,valid),valid>0,info["palette"],info["range"])
    rgb[area==0]=[238,242,247]
    rgb[(area>0)&(valid==0)]=[40,51,70]
    (dest/"overview.png").write_bytes(rr.png(rgb,np.ones_like(area,bool)))
    label_ids=[]
    if work:
        if sampled:
            palette=np.array([[197,209,225],[145,99,175],[45,146,138],[246,185,62],[195,71,67]],"u1")
            rgb[area>0]=palette[flagged[area>0]]
        else:
            rgb[valid>0]=[45,146,138]
            rgb[flagged>0]=[246,185,62]
            rgb[area>valid]=[195,71,67]
        preview,label_ids=labelled_issues(rgb,scale,largest)
        (dest/"issues.png").write_bytes(preview)
    # Direction of true north and approximate scale at the map centre.
    cx,cy=(g["width"]-1)/2,(g["height"]-1)/2
    x,y=rr.coordinates(g,cx,cy)
    lon,lat=map(float,rr.geographic(g,x,y))
    east=None
    if abs(lat)<89.999999:
        x1,y1=rr.transforms(g["proj"])(lon,lat+.0000001)
        east=math.degrees(math.atan2(x1-x,y1-y))
    factor=(1+(x*x+y*y)/(4*rr.R**2)) if "Polar" in g["name"] else (
        math.cos(math.radians(g["center_lonlat"][1]))/max(1.e-12,math.cos(math.radians(lat))))
    count=int(valid.sum())
    result=dict(width=w,height=h,step=scale,range=info["range"] if count else [None,None],palette=info["palette"],
                colors=info["colors"] if count else None,resolution_m=g["resolution_m"],valid=count,
                area=int(area.sum()),m_per_px=float(g["resolution_m"]*scale/factor),
                north_deg=east,centre=[lon,lat],label_ids=label_ids)
    if sampled and work:
        result["sample_legend"]="separate_unknown"
    return result
