"""Read-only multi-scale comparison of original, held-out map measurements.

Use the isolated scientific Python with OpenCV/GDAL. Select development
points before viewing residuals. This does not re-assign points or run a
bundle adjustment. No final checks are read.
"""
from argparse import ArgumentParser
from contextlib import ExitStack
import json
import math
from pathlib import Path
import sys

import cv2 as cv
import numpy as np
from osgeo import gdal

root=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(root),str(root/"tests"),str(root/"planetary_workbench")]
from lunar_scale_check import Library,correspondence,open_ortho,orthos,require
from planetary_workbench import joint_orthos,control_measurements
from ground_patches import diagnose


def resolve(net,lib,track,edge):
    item=control_measurements.record(net,track)
    require(item["purpose"]==item["status"]=="tune" and edge in item["links"],"只读直接调参量测")
    m={q["index"]:q for q in item["measures"] if q["active"]}
    ev=joint_orthos.observation(net,item,edge,m)
    joint_orthos.locations(ev,lib.grid,False,129)
    return ev["xy"]


def main():
    ap=ArgumentParser(description=__doc__)
    ap.add_argument("reference",type=Path)
    ap.add_argument("trial",type=Path)
    ap.add_argument("--prior",default="gradient-dense")
    ap.add_argument("--track",nargs="+")
    ap.add_argument("--radii",type=int,nargs="+",default=[56,80,112,160,208,280])
    ap.add_argument("--distance",type=int,default=64)
    ap.add_argument("--from-scene",type=int,default=1)
    ap.add_argument("--to-scene",type=int,default=100)
    ap.add_argument("--baseline-only",action="store_true")
    opt=ap.parse_args()
    gdal.UseExceptions()
    gdal.SetConfigOption("GDAL_PAM_ENABLED","NO")
    gdal.SetCacheMax(192*1024**2)
    cv.setNumThreads(1)
    old,new=Library(opt.reference),Library(opt.trial)
    job,net,token=old.network(opt.prior)
    solution=correspondence(old,new,job,False)
    require(token==solution["network_sha256"],"网络不符")
    keys={str(old.camera(product,False)[0]):product for product in old.cameras}
    names=[keys[i["path"]] for i in net["images"]]
    sources=[(lib,orthos(lib)) for lib in ([old] if opt.baseline_only else [old,new])]
    recipe=[]
    for key,item in net["overrides"].items():
        if item["purpose"]!="tune" or (opt.track and key not in opt.track):
            continue
        for edge in item["links"]:
            if not opt.from_scene<=max(edge)+1<=opt.to_scene:
                continue
            e=[names[i] for i in edge]
            if all(prod in src for _,src in sources for prod in e):
                recipe.append((key,edge,e))
    require(recipe and (not opt.track or {r[0] for r in recipe}==set(opt.track)), "暂无要求的完整已保存影像对")
    print(json.dumps(dict(source=old.run.name,trial=new.run.name,version=token,spacing=[g.grid["resolution_m"] for g,_ in sources],
                          count=len(recipe),group="tune",accuracy="not_evaluated",radii=opt.radii,distance=opt.distance)))
    with ExitStack() as stack:
        opened={}
        for key,edge,products in recipe:
            xy=resolve(net,old,key,edge)
            detail=[]
            for lib,rec in sources:
                for prod in products:
                    if (lib,prod) not in opened:
                        handle=open_ortho(lib,rec[prod],prod)
                        stack.callback(handle.Close)
                        opened[lib,prod]=handle
                detail.append(diagnose([opened[lib,prod] for prod in products],lib.grid,xy,opt.radii,opt.distance,full_support=False))
            print(json.dumps(dict(point=key,edge=edge,scenes=products,xy=xy,patches=detail),allow_nan=False))


if __name__=="__main__":
    main()
