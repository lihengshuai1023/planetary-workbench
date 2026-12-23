"""Downstream evidence checks in the isolated GDAL interpreter."""
import json
from pathlib import Path
import sys
import numpy as np
from osgeo import gdal

if __package__:
    from . import rework_raster as patch
else:
    sys.path.insert(0,str(Path(__file__).resolve().parent))
    import rework_raster as patch


def retain_transfer(req,inputs):
    """Use the original transfer consistently outside AND inside the edit.
    Measure reciprocal displacement again, without estimating any new offset.
    """
    from collections import defaultdict
    groups=defaultdict(list)
    for n,(im,row) in enumerate(zip(inputs,req["refresh"]["statistics"]["sources"],strict=True)):
        if (row["step"]!=im.meta["step"] or row["series"]!=im.meta["series"] or row["product"]!=im.meta["product"]):
            raise ValueError("原版匀光参数与新正射不匹配")
        groups[row["series"]].append(n)
        im.stats={k:row[k] for k in ("low","median","high","noise","samples","sample_step_px")}
        im.tone={k:row[k] for k in ("zero","range")}
        im.offset=row["offset"]
        if (im.tone["range"]<=0 or im.stats["noise"]<0 or
                not np.isfinite([*im.tone.values(),*im.stats.values(),im.offset]).all()):
            raise ValueError("原版灰度参数不完整，需重新计算")
        im.options=dict(im.options,balance=False)
    return groups


def check_display(req,inputs,registration,block):
    """Decide locality after the global sparse statistics and reciprocal
    registration have been re-evaluated on the new terrain projections.
    """
    op=req["refresh"]
    if op["full_replay"]:
        return
    reason=None
    for im,old in zip(inputs,op["statistics"]["sources"],strict=True):
        # Statistics used for the actual render are compared exactly.
        for k,v in {**im.tone,**im.stats,"offset":im.offset}.items():
            if k not in ("samples","sample_step_px") and v!=old.get(k):
                reason="全局辐射或噪声参数有变"
                break
    if "registration_grid" not in op["files"] or op["statistics"]["registration"]["block_px"]!=block:
        reason="配准网格或检查方法改变"
    else:
        old=np.loadtxt(op["files"]["registration_grid"],delimiter=",",dtype="u1",ndmin=2)
        if old.shape!=registration.shape:
            reason="配准网格范围已变化"
        elif not reason:
            rows,cols=np.nonzero(registration!=old)
            if any(not patch.overlaps([int(c)*block,int(r)*block,block,block],op["window"])
                   for r,c in zip(rows,cols)):
                reason="改动区以外也出现配准状态变化"
    if reason:
        g=req["grid"]
        op.update(full_replay=True,affected=[0,0,g["width"],g["height"]],recompute=op["blocks"])
        op["reasons"].append(reason)


def scope(req):
    return dict(grid=req["grid"],rework=req["refresh"],options=req.get("options",{}))


def audit(req,files):
    op=req["refresh"]
    result=patch.audit(scope(req),files)
    result.update(reasons=op["reasons"],full_replay=op["full_replay"],affected=op["affected"],
                  retained_transfer=bool(op.get("retain")))
    return result


if __name__=="__main__":
    gdal.UseExceptions()
    data=json.loads(Path("audit-input.json").read_text(encoding="utf-8"))
    result=audit(data,data["files"])
    Path("refresh.json").write_text(json.dumps(result,ensure_ascii=False,allow_nan=False),encoding="utf-8")

