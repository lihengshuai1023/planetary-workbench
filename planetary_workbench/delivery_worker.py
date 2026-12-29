"""Offline subprocess for delivery rasters and vector QA. Input by parent only."""
import json
import os
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parent))
from osgeo import gdal,ogr
import delivery_raster as dr
import delivery_vectors as dv
import result_diagnostics as rd


def step(done,total,text):
    print(json.dumps(dict(done=done,total=total,text=text),ensure_ascii=False),flush=True)


def build(req,base):
    gdal.UseExceptions()
    ogr.UseExceptions()
    gdal.SetCacheMax(160*1024**2)
    gdal.SetConfigOption("GDAL_TIFF_INTERNAL_MASK","YES")
    gdal.SetConfigOption("GDAL_PAM_ENABLED","NO")
    gdal.SetConfigOption("CPL_TMPDIR",str(base))
    package=base/"product"
    folder=package/"quality"
    folder.mkdir()
    qa=req["qa"]
    entry=qa["entry"]
    opts=req["options"]
    total=len(req["maps"])+4
    rasters={}
    cog=opts["format"]=="cog"
    for i,layer in enumerate(req["maps"]):
        name=layer["file"]
        step(i,total,"写出并逐格核对 "+name)
        rasters[name]=dr.copy_map(layer["entry"],package/name,base,cog)
    diagnostic=None
    largest=[]
    work=base/"diagnostic"
    g=entry["grid"]
    if opts["diagnose"]:
        step(total-4,total,"核对上游证据和出图范围内的连通缺口")
        work.mkdir()
        diagnostic=rd.diagnose(dict(qa,work=dict(path=str(work),win=[0,0,g["width"],g["height"]])))
        largest=dv.table(work,g,qa["bits"],folder,req["legend"],sampled=entry["layer"]["kind"]=="height_check")
        dv.site_table(work,g,diagnostic,qa.get("context",{}),folder)
        if opts["format"]!="none":
            step(total-3,total,"回读缺口编号和问题标记")
            for kind in ("labels","bits"):
                name="quality/"+kind+".tif"
                rasters[name]=dr.diagnostic_map(package/name,work,g,kind,cog)
    step(total-2,total,"按原格核对覆盖率和报告地图")
    figure=dr.preview(entry,folder,work if diagnostic else None,largest,qa["bits"])
    if diagnostic and (figure["area"]!=diagnostic["pixels"] or figure["valid"]!=diagnostic["valid"]):
        raise ValueError("原格统计与缺口诊断不一致，已阻止生成报告")
    vectors={}
    if opts["gpkg"]:
        step(total-1,total,"生成与核验月球投影 GeoPackage")
        vectors=dv.write(folder,work,dict(qa,contour_m=opts["contour_m"]),diagnostic)
    result=dict(rasters=rasters,diagnostic=diagnostic,largest=largest,map=figure,vectors=vectors,
                gdal=gdal.VersionInfo("RELEASE_NAME"))
    if req.get("series"):
        step(total-1,total,"按冻结图层重算全部版本的共同样本与贡献")
        result["series"]=dr.rr.series(req["series"])
    (base/"proof.json").write_text(json.dumps(result,allow_nan=False,ensure_ascii=False),"utf8")
    step(total,total,"栅格与空间图层已回读")


if __name__=="__main__":
    try:
        os.nice(6)
        build(json.loads(Path("request.json").read_text("utf8")),Path.cwd())
    except Exception as exc:
        print(json.dumps(dict(error=(str(exc) or type(exc).__name__)[:450]),ensure_ascii=False),flush=True)
        raise SystemExit(1)
