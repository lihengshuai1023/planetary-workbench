"""预投影专用校验。核对 ASP 反算需要的来源图、模型、地形与改正。"""
import json
import runpy
from pathlib import Path

import numpy as np
from osgeo import gdal, osr


_parameters = runpy.run_path(str(Path(__file__).with_name('production_raster.py')))['_projection_parameters']


def check(name,side,grid,bundle):
    ds = gdal.OpenEx(str(name),gdal.OF_RASTER|gdal.OF_READONLY,allowed_drivers=["GTiff"])
    target = osr.SpatialReference()
    target.ImportFromWkt(grid["wkt"])
    actual = ds.GetSpatialRef()
    if (not actual or not actual.IsProjected() or actual.IsCompound() or ds.RasterCount != 1 or
            (not actual.IsSame(target) and _parameters(actual) != _parameters(target))):
        raise ValueError("预投影的月球坐标系与本次匹配不一致")
    tags = ds.GetMetadata()
    wanted={"INPUT_IMAGE_FILE":side+".cub","CAMERA_MODEL_TYPE":"isis","DEM_FILE":"terrain.tif"}
    if any(tags.get(k)!=v for k,v in wanted.items()):
        raise ValueError("ASP 预投影缺少对应原图、ISIS 相机或地形头信息")
    prefix = tags.get("BUNDLE_ADJUST_PREFIX","")
    if (bundle and prefix!="ba") or (not bundle and prefix not in ("","NONE")):
        raise ValueError("预投影与当前相机改正不一致，已停止交会")
    if bundle or any(k in tags for k in ("ADJUSTMENT_TRANSLATION","ADJUSTMENT_QUATERNION")):
        original = (list(map(float,Path("ba-"+side+".adjust").read_text().split())) if bundle
                    else [0,0,0,1,0,0,0])
        if len(original)==10 and original[7:]==[0.,0.,1.]:
            original=original[:7]
        t = tags.get("ADJUSTMENT_TRANSLATION","").split(",")
        q = tags.get("ADJUSTMENT_QUATERNION","").split(",")
        if (len(original)!=7 or len(t)!=3 or len(q)!=4 or not np.all(np.isfinite(original)) or
                not np.allclose(original,list(map(float,t+q)),atol=1e-10,rtol=1e-10)):
            raise ValueError("预投影记录的相机平移或旋转与当前改正文件不符")
    transform = [grid["extent"][0],grid["resolution_m"],0,grid["extent"][3],0,-grid["resolution_m"]]
    if ((ds.RasterXSize,ds.RasterYSize)!=(grid["width"],grid["height"]) or
            not np.allclose(ds.GetGeoTransform(),transform,atol=1e-5,rtol=0)):
        raise ValueError("预投影栅格中心与匹配格网不一致，请核对像元间距")
    return {key:tags.get(key) for key in (*wanted,"BUNDLE_ADJUST_PREFIX","ADJUSTMENT_TRANSLATION","ADJUSTMENT_QUATERNION")}


if __name__=="__main__":
    gdal.UseExceptions()
    data=json.loads(Path("mapping.json").read_text())
    grid=data["grid"]
    headers={s:check("m"+s+".tif",s,grid,data["bundle"]) for s in ("left","right")}
    info={k:grid[k] for k in ("proj","extent","resolution_m","height","width")}
    Path("headers.json").write_text(json.dumps(dict(info,headers=headers)))
