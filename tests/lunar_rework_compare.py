"""Offline independent whole-grid comparison of a real scratch repair.

Run in the same scientific interpreter. Scratch contains isolated run references
from lunar_rework.py. No production code is invoked against writable sources.
"""
import argparse
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from osgeo import gdal
import numpy as np

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"planetary_workbench"))
import dom_render
import terrain_raster as tr


def run_for(base,name):
    ref=json.loads((base/(name+".json")).read_text())
    run=base/"app/production"/ref["task"]/(ref["id"] if "id" in ref else ref["production"])
    # Older minimal fixtures contain only the frozen plan and the result tree.
    if (run/"state.json").exists():
        state=json.loads((run/"state.json").read_text())
        if (state["status"]!="succeeded" or state["task_id"]!=ref["task"] or state["id"]!=run.name
                or "hash" in ref and ref["hash"]!=state["hash"]):
            raise ValueError(f"引用 {name} 与已完成的运行不符")
    return run


def read(base,name):
    return read_run(run_for(base,name))


def read_run(run):
    plan=json.loads((run/"snapshot.json").read_text())
    mode=plan["options"]["mode"]
    if mode in ("final_ortho","ortho","geometry","dem"):
        result={}
        kinds={"dem","stereo"} if mode=="dem" else {"geometry" if mode=="geometry" else "ortho"}
        for step in plan["steps"]:
            if step["kind"] not in kinds:
                continue
            folder=run/"results"/step["id"]
            for f in json.loads((folder/"step.json").read_text())["files"]:
                # Disparities and cloud tiles use camera coordinates, not the output grid.
                if step["kind"]=="stereo" and f["role"] not in ("direct_count","ray_error"):
                    continue
                if f["name"].endswith(".tif"):
                    result[step["id"]+"/"+f["role"]]=str(folder/f["name"])
    else:
        key=plan["steps"][-1]["id"]
        files=json.loads((run/"results"/key/"step.json").read_text())["files"]
        result={f["role"]:str(run/"results"/key/f["name"]) for f in files if f["name"].endswith(".tif")}
    if not result:
        raise ValueError(f"运行 {run.name} 没有可对照的 TIFF 栅格")
    return plan,result


def compare(first,second,g):
    if not first or set(first)!=set(second):
        raise ValueError("对照图层为空或双方图层不一致")
    if all(os.path.samefile(first[role],second[role]) for role in first):
        raise ValueError("双方引用了同一组栅格文件，请使用独立对照")
    n=0
    for role in first:
        a,b=[gdal.OpenEx(x[role],gdal.OF_READONLY|gdal.OF_RASTER,allowed_drivers=["GTiff"]) for x in (first,second)]
        assert a.RasterCount==b.RasterCount
        assert a.GetGeoTransform()==b.GetGeoTransform() and a.GetSpatialRef().IsSame(b.GetSpatialRef())
        assert (a.RasterXSize,a.RasterYSize)==(b.RasterXSize,b.RasterYSize)==(g["width"],g["height"])
        for k in range(1,a.RasterCount+1):
            u,v=a.GetRasterBand(k),b.GetRasterBand(k)
            assert u.DataType==v.DataType and u.GetNoDataValue()==v.GetNoDataValue()
            assert u.GetUnitType()==v.GetUnitType()
        for win,_,_ in tr.tiles(g,edge=512):
            for k in range(1,a.RasterCount+1):
                assert np.array_equal(*[ds.GetRasterBand(k).GetMaskBand().ReadAsArray(*win) for ds in (a,b)]),(role,win)
            values=[ds.ReadAsArray(*win) for ds in (a,b)]
            assert np.array_equal(*values),(role,win,np.count_nonzero(values[0]!=values[1]))
            n+=values[0].size
    if not n:
        raise ValueError("没有实际比较任何像元")
    print("equal",n,"values in",len(first),"TIFFs")


if __name__=="__main__":
    gdal.UseExceptions()
    gdal.SetConfigOption("GDAL_PAM_ENABLED","NO")
    gdal.SetCacheMax(256*1024**2)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root",type=Path)
    parser.add_argument("primary")
    parser.add_argument("--reference")
    parser.add_argument("--reference-root",type=Path)
    a=parser.parse_args()
    if a.reference_root and not a.reference:
        parser.error("--reference-root 需同时指定 --reference")
    base=a.root.resolve()
    primary=run_for(base,a.primary)
    plan,actual=read_run(primary)
    g=plan["grids"]["output"]
    if a.reference:
        other=run_for(a.reference_root.resolve() if a.reference_root else base,a.reference)
        if primary.parts[-2:]==other.parts[-2:] or primary.samefile(other):
            parser.error("主版和对照版是同一运行，请指定不同运行")
        compare(actual,read_run(other)[1],g)
    else:
        req=dict(run_id="whole",options=plan["options"],grid=g)
        paths={f["id"]:f["path"] for f in plan["upstream"]["files"]}
        req["scenes"]=[dict(v,files={k:paths[p] for k,p in v["files"].items()}) for v in plan["scenes"]]
        key="refresh" if "refresh" in plan else "rework"
        r=plan[key]
        req[key]=dict(r,full_replay=True,files={f["role"]:f["path"] for f in r["source"]["files"]})
        if key=="refresh":
            req[key].update(affected=[0,0,g["width"],g["height"]],recompute=r["blocks"])
        with TemporaryDirectory(dir=base) as wd:
            prev=Path.cwd()
            try:
                os.chdir(wd)
                result=dom_render.render(req)
                compare(actual,{role:name for name,role in result["files"] if name.endswith(".tif")},g)
            finally:
                os.chdir(prev)
