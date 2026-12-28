"""Independently audit a small two-pair remeasurement using only delivered grids."""
import argparse
from pathlib import Path
import hashlib
import json

import numpy as np
from osgeo import gdal
from scipy.ndimage import distance_transform_edt

gdal.UseExceptions()


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def pair_products(base,expected_hash):
    steps={}
    state=read(base/"state.json")
    if (state["status"]!="succeeded" or state["id"]!=base.name or state["task_id"]!=base.parent.name
            or state["hash"]!=expected_hash):
        raise ValueError(f"重匹配运行 {base.name} 未完成或与引用不符")
    for step in state["completed"]:
        if step["kind"]!="terrain_pair" and step["id"]!="merged":
            continue
        product={}
        for row in step["files"]:
            path=base/"results"/step["id"]/row["name"]
            with path.open("rb") as f:
                assert hashlib.file_digest(f,"sha256").hexdigest()==row["sha256"],path
            product[row["role"]]=path
        if not product or step["id"] in steps:
            raise ValueError(f"步骤 {step['id']} 缺少文件或重复")
        steps[step["id"]]=product
    return steps,{s["id"]:s["result"] for s in state["completed"]}


def raster(files,role):
    ds=gdal.Open(str(files[role]))
    b=ds.GetRasterBand(1)
    return b.ReadAsArray(),b.GetMaskBand().ReadAsArray()>0


def check(root,name):
    ref=read(root/(name+".json"))
    base=root/"app"/"production"/ref["task"]
    new=base/ref["id"]
    snap=read(new/"snapshot.json")
    settings=snap["options"]
    op=settings["rematch"]
    action=snap["rematch"]
    parent=base/op["id"]
    if parent.samefile(new):
        raise ValueError("重匹配父版和新版指向同一运行")
    old=read(parent/"snapshot.json")
    assert snap["camera_solution"]==old["camera_solution"] and snap["upstream"]==old["upstream"]
    assert snap["groups"]==old["groups"] and len(snap["groups"])==2
    old_files,old_reports=pair_products(parent,op["hash"])
    new_files,new_reports=pair_products(new,ref["hash"])
    expected={"review-"+group["id"] for group in snap["groups"]}|{"merged"}
    if len(expected)!=3 or set(old_files)!=expected or set(new_files)!=expected:
        raise ValueError("父版和新版均须包含两个不同的像对和融合结果")
    x,y,w,h=action["core"]
    focus="review-"+op["pair"]
    for key,previous in old_files.items():
        after=new_files[key]
        if key not in ("merged",focus):
            assert after.keys()==previous.keys()
            for role,p in previous.items():
                assert p.read_bytes()==after[role].read_bytes() and not p.samefile(after[role]),role
    previous,after=old_files[focus],new_files[focus]
    start,valid=raster(previous,"product")
    final,ok=raster(after,"product")
    core=np.zeros_like(valid)
    if min(x,y)<0 or min(w,h)<=0 or x+w>core.shape[1] or y+h>core.shape[0]:
        raise ValueError("重匹配核心范围为空或超出栅格")
    core[y:y+h,x:x+w]=True
    lineage,area=raster(after,"match_generation")
    if not (core&area).any():
        raise ValueError("重匹配范围没有研究区内像元")
    old_lineage=raster(previous,"match_generation")[0] if "match_generation" in previous else np.zeros_like(lineage)
    chosen=area&(lineage==action["generation"])
    result=new_reports[focus]["rematched"]
    if action["strategy"]=="holes":
        assert np.array_equal(chosen,ok&~valid)
        assert not np.any(valid&~ok)
    else:
        assert np.array_equal(chosen,core&area)
    assert not np.any(chosen&~core)
    assert np.array_equal(old_lineage[~chosen&area],lineage[~chosen&area])
    assert chosen.sum()==result["delta"]["chosen"]
    for key in ("product","accepted","mean-ray","mean-lr","angle","sigma","quality","risks","scatter"):
        a,b=raster(previous,key)
        c,d=raster(after,key)
        assert np.array_equal(b[~chosen],d[~chosen]) and np.array_equal(a[~chosen],c[~chosen],equal_nan=True),key
    for key,field,greater in (("accepted","min_points",True),("mean-ray","maximum_ray_error",False),
                              ("angle","min_angle",True),("mean-lr","maximum_lr",False)):
        data,good=raster(after,key)
        verified=chosen&ok
        assert good[verified].all(),key
        if settings[field] is not None:
            assert np.all((data>=settings[field] if greater else data<=settings[field])[verified]),key
    merged=new_files["merged"]
    original=old_files["merged"]
    for key,limit in (("valid_pairs",2),("disjoint",1),("observations",3)):
        data,good=raster(merged,key)
        assert data[good].max()<=limit,(key,data[good].max())
    a,b=raster(original,"stereo")
    c,d=raster(merged,"stereo")
    changes=(b^d)|(b&d&(a!=c))
    stats=new_reports["merged"]["rematch_delta"]["stereo"]
    assert np.count_nonzero(changes&~core)==stats["changed_outside"]
    assert np.count_nonzero(d&~b)==stats["gained"] and np.count_nonzero(b&~d)==stats["lost"]
    weights1=gdal.Open(str(original["weights"])).ReadAsArray()
    weights2=gdal.Open(str(merged["weights"])).ReadAsArray()
    changed_weights=np.any(weights1!=weights2,axis=0)
    before=old_reports["merged"]["fusion"]
    current=new_reports["merged"]["fusion"]
    if [r["correction_m"] for r in before["registration"]]==[r["correction_m"] for r in current["registration"]]:
        near=distance_transform_edt(~chosen)<=settings["edge_pixels"] if chosen.any() else chosen
        assert not np.any(changes&~core&~near)
        assert not np.any(changes&~core&~changed_weights)
    risks,_=raster(merged,"risks")
    print(name,"core",core.sum(),"chosen",chosen.sum(),"valid",int((chosen&ok).sum()),
          "lost flags",np.unique(risks[b&~d],return_counts=True),
          "changed outside",stats["changed_outside"],"weights",int((changes&~core&changed_weights).sum()),
          "before",b.sum(),"after",d.sum(),"direct",current["direct"],flush=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root",type=Path)
    parser.add_argument("fixtures",nargs="+")
    args=parser.parse_args()
    for fixture in args.fixtures:
        check(args.root,fixture)
