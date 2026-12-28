"""Projected gap polygons, AOI rings, review points and native-grid contours."""
import csv
import json
import math
from pathlib import Path

import numpy as np
from osgeo import ogr,osr,gdal

if __package__:
    from . import result_diagnostics as rd, result_raster as rr, result_terrain as rt
    from . import delivery_raster as raster
else:
    import result_diagnostics as rd
    import result_raster as rr
    import result_terrain as rt
    import delivery_raster as raster


def gaps(work,g,reasons,*,sampled=False):
    table=np.load(work/"components.npy",mmap_mode="r")
    order=np.load(work/"order.npy",mmap_mode="r")
    res=g["resolution_m"]
    for i in order:
        v=table[i]
        x,y,w,h=int(v["left"]),int(v["top"]),int(v["right"]-v["left"])+1,int(v["bottom"]-v["top"])+1
        row,col=divmod(int(v["first"]),g["width"])
        mask=int(v["bits"])
        names=[k for k,b in reasons.items() if mask&b]
        yield dict(gap_id=int(i),pixels=int(v["n"]),edge=int(v["edge"]),surface_m2=float(v["surface_m2"]),
                    area_m2=res*res*int(v["n"]),col0=col,row0=row,left0=x,top0=y,columns=w,rows=h,bits=mask,
                    reasons="|".join(names),**rd.gap_metrics(v,res,sampled=sampled))


def table(work,g,reasons,folder,legend,*,sampled=False):
    kept=[]
    with (folder/"gaps.csv").open("w",encoding="utf-8-sig",newline="") as f:
        keys="gap_id pixels edge surface_m2 area_m2 col0 row0 left0 top0 columns rows bits reasons meaning advice".split()
        keys.extend("perimeter_m equivalent_width_m compactness box_fraction potential".split())
        writer=csv.DictWriter(f,fieldnames=keys)
        writer.writeheader()
        for row in gaps(work,g,reasons,sampled=sampled):
            tags=[legend[k] for k in row["reasons"].split("|") if k]
            writer.writerow(dict(row,meaning="、".join(x[0] for x in tags),advice=" / ".join(x[1] for x in tags)))
            if len(kept)<15:
                kept.append(row)
    return kept


SITE_FIELDS = {**dict.fromkeys("site_id category title unit verdict".split(),ogr.OFTString),
               **dict.fromkeys("rank_id row0 col0 left0 top0 columns rows pixels missing code".split(),ogr.OFTInteger),
               **dict.fromkeys(["cell_accepted","win_accepted",*["win_"+k for k in rd.DECISION_CLASSES]],ogr.OFTInteger),
               **dict.fromkeys("x_m y_m metric".split(),ogr.OFTReal)}


def site_records(work,g,analysis,context):
    """One representative per category and grid window, never a ground truth point."""
    size=(g["height"],g["width"])
    missing=np.memmap(work/"missing",mode="r",dtype="?",shape=size)
    bits=np.memmap(work/"bits",mode="r",dtype="u4",shape=size)
    for key,info in sorted(analysis["review"].items()):
        table=rd.review_table(work,key)
        tags=context.get({"cross":"decision","registration":"seam_code"}.get(key),{}).get("layer",{}).get("codes",{})
        if len(table)!=info["windows"] or int(table["n"].sum())!=info["pixels"]:
            raise ValueError("风险复核区与原图计数不一致")
        for p in rd.review_items(table,(0,0,g["width"],g["height"])):
            row,col=p["row"],p["col"]
            x,y=map(float,rr.coordinates(g,col,row))
            l,t,w,h=p["bounds"]
            if not (l<=col<l+w and t<=row<t+h and bits[row,col]):
                raise ValueError("风险点不在对应窗口或缺少原始风险标记")
            code=p["code"] if p["code"]>=0 else None
            verdict=tags.get(str(code))
            detail={k:None for k in SITE_FIELDS if k.startswith(("win_","cell_"))}
            if key=="cross":
                verdict={"unknown":"未知","unresolved":"冲突未决","review_nac":"复核 NAC · 未采用",
                         "review_shadowcam":"复核 ShadowCam · 未采用",
                         "candidate_nac":"NAC 候选","candidate_shadowcam":"ShadowCam 候选"}.get(p.get("representative"),"未知")
                if p.get("representative","").startswith("candidate_"):
                    verdict+=" · 已采纳" if p["manual"] else " · 未采用"
            if "decisions" in p:
                if sum(p["decisions"].values())!=p["pixels"]:
                    raise ValueError("跨源冲突分区计数与窗口不一致")
                detail.update({"win_"+k:v for k,v in p["decisions"].items()})
                detail.update(cell_accepted=int(p["manual"]),win_accepted=p["accepted"])
            yield dict(site_id=key+"-"+str(p["number"]),category=key,title=info["title"],
                       rank_id=p["number"],row0=row,col0=col,x_m=x,y_m=y,
                       left0=l,top0=t,columns=w,rows=h,pixels=p["pixels"],missing=int(missing[row,col]),
                       metric=p["metric"],unit=info["unit"],code=code,verdict=verdict,**detail)


def site_table(work,g,analysis,context,folder):
    if not analysis.get("review"):
        return
    if analysis["clipped"]:
        raise ValueError("请在全区分析后导出复核位置")
    sample=[]
    path=folder/"review-sites.csv"
    with path.open("w",encoding="utf-8-sig",newline="") as f:
        writer=csv.DictWriter(f,fieldnames=list(SITE_FIELDS))
        writer.writeheader()
        for row in site_records(work,g,analysis,context):
            writer.writerow(row)
            if row["rank_id"]<=3:
                sample.append(row)
    with path.open(encoding="utf-8-sig",newline="") as f:
        line=csv.DictReader(f)
        for actual,expected in zip(line,site_records(work,g,analysis,context),strict=True):
            if actual!={k:str(v) if v is not None else "" for k,v in expected.items()}:
                raise ValueError("复核区明细回读不一致")
    analysis["sample_sites"]=sample


def site_layer(ds,ref,work,g,analysis,context):
    layer=new_layer(ds,"review_sites",ref,ogr.wkbPoint,SITE_FIELDS)
    layer.StartTransaction()
    try:
        n=0
        for row in site_records(work,g,analysis,context):
            point=ogr.Geometry(ogr.wkbPoint)
            point.AddPoint_2D(row["x_m"],row["y_m"])
            add(layer,point,row)
            n+=1
        layer.CommitTransaction()
    except BaseException:
        layer.RollbackTransaction()
        raise
    return n


def new_layer(ds,name,ref,kind,fields):
    layer=ds.CreateLayer(name,ref,geom_type=kind,options=["GEOMETRY_NAME=geom","SPATIAL_INDEX=YES"])
    if not layer:
        raise ValueError("无法创建空间图层 "+name)
    for key,dtype in fields.items():
        layer.CreateField(ogr.FieldDefn(key,dtype))
    return layer


def add(layer,geom,fields):
    f=ogr.Feature(layer.GetLayerDefn())
    for k,v in fields.items():
        if v is not None:
            f.SetField(k,v)
    f.SetGeometry(geom)
    if layer.CreateFeature(f)!=0:
        raise ValueError("无法保存空间要素")


def multipolygon(geom):
    if not geom.IsValid():
        geom=geom.MakeValid()
    out=ogr.Geometry(ogr.wkbMultiPolygon)
    def append(node):
        if node.GetGeometryName()=="POLYGON":
            out.AddGeometry(node)
        else:
            for i in range(node.GetGeometryCount()):
                child=node.GetGeometryRef(i)
                if child.GetGeometryName() in ("POLYGON","MULTIPOLYGON","GEOMETRYCOLLECTION"):
                    append(child)
    append(geom)
    if out.IsEmpty() or not out.IsValid():
        raise ValueError("缺口轮廓无法无损生成，请保留缺口编号栅格并关闭矢量导出")
    return out


def gap_layer(ds,ref,grid,work,reasons,*,sampled=False):
    fields={k:ogr.OFTInteger64 for k in "gap_id pixels edge col0 row0 left0 top0 columns rows bits".split()}
    fields.update(area_m2=ogr.OFTReal,surface_m2=ogr.OFTReal,reasons=ogr.OFTString)
    fields.update(perimeter_m=ogr.OFTReal,equivalent_width_m=ogr.OFTReal,compactness=ogr.OFTReal,
                  box_fraction=ogr.OFTReal,potential=ogr.OFTInteger64)
    layer=new_layer(ds,"gaps",ref,ogr.wkbMultiPolygon,fields)
    order=np.load(work/"order.npy",mmap_mode="r")
    if len(order)>180_000:
        raise ValueError("缺口图斑超过 18 万。请取消矢量选项，保留缺口编号栅格与完整明细表")
    if not len(order):
        return 0
    w,h=grid["width"],grid["height"]
    ids=np.memmap(work/"labels",mode="r",dtype="i4",shape=(h,w))
    src=raster.tiff(work/"features.tif",grid,1,gdal.GDT_Int32)
    band=src.GetRasterBand(1)
    band.SetNoDataValue(0)
    for win,sl in rd.windows((0,0,w,h)):
        band.WriteArray(np.asarray(ids[sl]),*win[:2])
    src.FlushCache()
    # Stage in a separate temporary database. Native connected-component IDs
    # survive holes, image block boundaries and feature ordering.
    stage=ogr.GetDriverByName("GPKG").CreateDataSource(str(work/"rings.gpkg"))
    raw=new_layer(stage,"outlines",ref,ogr.wkbPolygon,{"gap_id":ogr.OFTInteger64})
    if gdal.Polygonize(band,band.GetMaskBand(),raw,0,[])!=0:
        raise ValueError("无法提取连通缺口轮廓")
    raw.ResetReading()
    table={r["gap_id"]:r for r in gaps(work,grid,reasons,sampled=sampled)}
    layer.StartTransaction()
    for f in raw:
        item=table.pop(f.GetField("gap_id"),None)
        if item is None:
            raise ValueError("缺口编号与轮廓不一致")
        geom=multipolygon(f.GetGeometryRef())
        if not math.isclose(geom.GetArea(),item["area_m2"],abs_tol=.0001,rel_tol=2.e-7):
            raise ValueError("缺口轮廓与原始像元面积不一致")
        add(layer,geom,item)
    layer.CommitTransaction()
    if table:
        raise ValueError("缺少部分缺口轮廓，已阻止不完整交付")
    raw=None
    stage=None
    return len(order)


def contour_layer(ds,ref,entry,work,interval,fill):
    layer=new_layer(ds,"contours",ref,ogr.wkbLineString,dict(height_m=ogr.OFTReal,fill=ogr.OFTInteger))
    g=entry["grid"]
    w,h=g["width"],g["height"]
    count=0
    # Values at shared pixel centres are read by both strips. Each elementary
    # square contributes exactly once. Combine native crossings before output.
    from collections import defaultdict
    parts=defaultdict(list)
    remaining=350_000
    for win,_ in rd.windows((0,0,w-1,h-1),1024):
        x,y,width,height=win
        extended=x,y,width+1,height+1
        z,ok=rt.window(dict(entry=entry,window=extended),allow_empty=True)
        if not ok.any():
            continue
        filled=None
        if fill:
            data,known=rr.read(fill,extended)
            filled=known&(data>0)
        for level,color,line in rt.contour_rows(z,ok,interval,filled,limit=remaining):
            remaining-=len(line)-1
            if remaining<0:
                raise ValueError("等高线超过 35 万段，请增大等高距或取消等高线")
            mapped=[(round(x+a,10),round(y+b,10)) for a,b in line]
            parts[(level,color)].extend(zip(mapped,mapped[1:]))
    layer.StartTransaction()
    for (level,color),segments in sorted(parts.items()):
        for points in rt.stitch(segments):
            geom=ogr.Geometry(ogr.wkbLineString)
            c,r=np.asarray(points).T
            xx,yy=rr.coordinates(g,c,r)
            for x,y in zip(xx,yy):
                geom.AddPoint_2D(float(x),float(y))
            add(layer,geom,dict(height_m=level,fill=int(color) if fill else None))
            count+=1
    layer.CommitTransaction()
    return count


def point_layer(ds,ref,collection):
    layer=new_layer(ds,"review",ref,ogr.wkbPoint,
                    dict(row0=ogr.OFTInteger,col0=ogr.OFTInteger,jump_m=ogr.OFTReal))
    g=collection["grid"]
    for p in collection["points"]:
        x,y=rr.coordinates(g,p["col"],p["row"])
        geom=ogr.Geometry(ogr.wkbPoint)
        geom.AddPoint_2D(x,y)
        add(layer,geom,dict(row0=p["row"],col0=p["col"],jump_m=p["delta"]))
    return len(collection["points"])


def write(folder,work,req,analysis):
    entry=req["entry"]
    g=entry["grid"]
    ref=osr.SpatialReference()
    ref.ImportFromWkt(g["wkt"])
    ref.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    path=folder/"quality.gpkg"
    ds=ogr.GetDriverByName("GPKG").CreateDataSource(str(path),options=["VERSION=1.3"])
    layer=new_layer(ds,"aoi",ref,ogr.wkbMultiPolygon,dict(radius_m=ogr.OFTReal,spacing_m=ogr.OFTReal))
    geom=multipolygon(ogr.CreateGeometryFromJson(json.dumps(g["mask"])))
    add(layer,geom,dict(radius_m=rr.R,spacing_m=g["resolution_m"]))
    layer=None
    counts=dict(aoi=1)
    if analysis:
        counts["gaps"]=gap_layer(ds,ref,g,work,req["bits"],sampled=entry["layer"]["kind"]=="height_check")
        if analysis.get("review"):
            counts["review_sites"]=site_layer(ds,ref,work,g,analysis,req.get("context",{}))
        if analysis["peaks"]:
            counts["review"]=point_layer(ds,ref,dict(grid=g,points=analysis["peaks"]))
    if req.get("planar"):
        rows=req["planar"]
        points=new_layer(ds,"planar",ref,ogr.wkbPoint,dict(idx=ogr.OFTInteger,code=ogr.OFTString,
                    status=ogr.OFTString,east_m=ogr.OFTReal,north_m=ogr.OFTReal,radial_m=ogr.OFTReal,
                    ref_x=ogr.OFTReal,ref_y=ogr.OFTReal,excess=ogr.OFTInteger))
        counts["planar"]=0
        for p in rows:
            if p["image_x"] is None:
                continue
            geom=ogr.Geometry(ogr.wkbPoint)
            geom.AddPoint_2D(p["image_x"],p["image_y"])
            add(points,geom,dict(idx=p["index"],code=p["id"],status=p["status"],
                east_m=p.get("east_m"),north_m=p.get("north_m"),radial_m=p.get("radial_m"),
                ref_x=p["ref_x"],ref_y=p["ref_y"],excess=int(p["over"]) if p["over"] is not None else None))
            counts["planar"]+=1
        points=None
    if req.get("contour_m"):
        counts["contours"]=contour_layer(ds,ref,entry,work,req["contour_m"],req.get("context",{}).get("fill"))
    ds=None
    # Independently reopen on disk, re-check the sphere, projection and counts.
    check=ogr.Open(str(path),0)
    for name,n in counts.items():
        layer=check.GetLayerByName(name)
        if layer is None or layer.GetFeatureCount()!=n or not raster.spatial_match(layer.GetSpatialRef(),ref):
            raise ValueError("GeoPackage 图层、月球投影或要素数量不符")
        if name=="review_sites":
            for feature,row in zip(layer,site_records(work,g,analysis,req.get("context",{})),strict=True):
                geom=feature.GetGeometryRef()
                if not geom or (geom.GetX(),geom.GetY())!=(row["x_m"],row["y_m"]) or any(
                        feature.GetField(k)!=v and not (v=="" and feature.GetField(k) is None)
                        for k,v in row.items()):
                    raise ValueError("风险点的坐标、编号或量测回读不符")
            layer.ResetReading()
        feature=layer.GetNextFeature()
        if n and (not feature or feature.GetGeometryRef().IsEmpty()):
            raise ValueError("GeoPackage 交付中存在空要素")
        feature=layer=None
    check=None
    from osgeo_utils.samples.validate_gpkg import check as validate
    if validate(str(path),abort_at_first_error=False,verbose=False):
        raise ValueError("GDAL 未能核验 GeoPackage，请检查输出文件系统与科研环境版本")
    return counts
