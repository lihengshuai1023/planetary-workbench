"""在受限分辨率的小图上寻找代表区。仅为试验定位，不对原始影像做质量剔除。"""
import json
import math
from pathlib import Path
import runpy

import numpy as np


def average(values, valid, half):
    """掩膜盒式平均，边缘不环绕。"""
    rows,cols=values.shape
    y=np.arange(rows)[:,None]
    x=np.arange(cols)
    def limits(coord,length):
        n=min(length,max(1,round(2*half)))
        start=np.clip(np.rint(coord+.5-n/2).astype(int),0,length-n)
        return start,start+n
    y0,y1=limits(y,rows)
    x0,x1=limits(x,cols)
    def total(a):
        integral=np.pad(a.astype("f8").cumsum(axis=0).cumsum(axis=1),((1,0),(1,0)))
        return integral[y1,x1]-integral[y1,x0]-integral[y0,x1]+integral[y0,x0]
    weights=total(valid)
    return total(np.where(valid,values,0))/np.maximum(weights,1),weights


def choose(grid, area, zone, width_m, samples):
    res=grid["resolution_m"]
    radius=width_m/res/2
    terrain=zone in ("flat","steep")
    signals=[]
    joint=area.copy()
    for raw, valid in samples:
        valid=valid & np.isfinite(raw)
        if valid.sum()<9 or min(raw.shape)<3:
            raise ValueError("可用采样过少，请选择区内中心或指定左右匹配窗口")
        a=raw.astype("f8")
        if not terrain:
            low,high=np.percentile(a[valid],(2,98))
            if high-low<=0:
                raise ValueError("小图没有可区分的有效信号，请改用中心位置")
            a=np.clip((a-low)/(high-low),0,1)
        if zone!="dark":
            active=valid.copy()
            active[[0,-1],:]=False
            active[:,[0,-1]]=False
            active[1:-1,1:-1]&=valid[2:,1:-1]&valid[:-2,1:-1]&valid[1:-1,2:]&valid[1:-1,:-2]
            valid=active
            a=np.hypot(*np.gradient(a))
            if terrain:
                a=np.degrees(np.arctan(a/res))
        joint &= valid
        signals.append(a)
    feature=np.maximum.reduce(signals) if zone=="dark" else np.minimum.reduce(signals)
    avg,n=average(feature,joint,radius)
    # 优先保留支撑接近本区最佳的窗口，避免边界几个孤立像元决定推荐。
    candidates=joint & (n>=max(9,.8*n.max()))
    if not candidates.any():
        raise ValueError("缺少共同可用的试验区，请扩大试验宽度或改用中心位置")
    scores=np.where(candidates,-avg if zone=="steep" else avg,np.inf)
    good=np.argwhere(scores==scores.min())
    y,x=min(good,key=lambda p:(p[0]-grid["height"]/2)**2+(p[1]-grid["width"]/2)**2)
    x0,_,_,y1=grid["extent"]
    return {"point":[float(x0+(x+.5)*res),float(y1-(y+.5)*res)], "score":float(avg[y,x]),
            "samples":int(n[y,x]),"scout_m":res,"unit":"degree" if terrain else "relative"}


def main():
    tools=runpy.run_path(str(Path(__file__).with_name("production_raster.py")))
    tools["gdal"].UseExceptions()
    req=json.loads(Path("site.json").read_text())
    grid,zone=req["grid"],req["zone"]
    area=tools["area_mask"](grid).ReadAsArray()==1
    terrain=zone in ("flat","steep")
    files=["terrain.tif"] if terrain else ["preview0.tif","preview1.tif"]
    samples=[]
    for i,file in enumerate(files):
        ds=tools["align"](file,grid,"site-"+str(i))
        samples.append(tools["pixels"](ds,(0,0,grid["width"],grid["height"])))
    result=choose(grid,area,zone,req["width_m"],samples)
    Path("chosen.json").write_text(json.dumps(result,allow_nan=False))


if __name__=="__main__":
    main()
