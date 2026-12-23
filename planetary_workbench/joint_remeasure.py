"""Two-way optical diagnostic for tune observations on a finer ortho.

The raw reference edge, its unchanged XY control and both directional
remeasurements are distinct records. They are never submitted to Jigsaw or
allowed to replace an original measurement.
"""
from collections import defaultdict
import json
import math

from . import control_ground, control_partition, joint_fine_source as fine, joint_replay
from .domain import ValidationError

VARIANTS=("same","forward","reverse")
METHODS=("original",*VARIANTS)


def quality(item,scale,threshold):
    """Optical support must be decided before reading any corrected residual."""
    if item.get("outside"):
        return "outside"
    f,g=item["first"],item["second"]
    if item.get("missing"):
        return item["missing"][0]
    if not f or not g:
        return "no_peak" if not f else "second_scale"
    if f["score"]<threshold["correlation"] or g["score"]<.9*threshold["correlation"]:
        return "weak"
    if f["gap"]<threshold["peak_gap"]:
        return "ambiguous"
    limit=scale*threshold["consistency"]
    if f["closure"]>limit:
        return "reciprocal"
    if (g["closure"]>1.5*limit or
            any(math.dist(f[k],g[k])>1.5*limit for k in ("delta","reverse"))):
        return "unstable"
    return "supported"


def bounds(xy,grids):
    """Intersect the original and fine tune cells, in fine pixel centres.

    Both the search and the patch normalisation have to stay within the
    selected cells. Endpoints alone are insufficient near a split boundary.
    Coordinates are increasing to the right and down for this calculation.
    """
    target=grids[-1]
    r=target["resolution_m"]
    lo=[0,0]
    hi=[target["width"],target["height"]]
    origin=[target["extent"][0]+.5*r,-target["extent"][3]+.5*r]
    for g in grids:
        if control_partition.locate(g,xy)!="tune":
            raise ValidationError("正射重测位置必须在各版调参分区内")
        size=g["resolution_m"]
        span=g["block"]*size
        for j,(v,edge,n) in enumerate(((xy[0],g["extent"][0],g["width"]),
                                       (-xy[1],-g["extent"][3],g["height"]))):
            cell=math.floor(max(0.,v-edge-.5*size)/span)
            begin=edge+.5*size+cell*span if cell else edge
            end=min(edge+size*n,edge+.5*size+(cell+1)*span)
            # Only centres in [begin,end) are available to this observation.
            lo[j]=max(lo[j],math.ceil((begin-origin[j])/r))
            hi[j]=min(hi[j],math.ceil((end-origin[j])/r))
    return [*lo,*hi]


def optical(runtime,bundle,detail,points,advance,grids):
    """Bound memory and allow cancellation between windows and inside workers."""
    opts=detail["settings"]
    grid=bundle["grid"]
    for start in range(0,len(points),256):
        runtime.poll()
        batch=points[start:start+256]
        ids={i for row in batch for i in row["edge"]}
        views={str(i):dict(bundle["ortho"][i],product=bundle["products"][i],unit=bundle["units"][i])
               for i in ids}
        request=dict(run=bundle["run"],grid=grid,terrain=bundle["terrain"],ortho=views,**opts,
                     items=[dict(xy=r["xy"],edge=r["edge"],bounds=[bounds(p,grids) for p in r["xy"]])
                            for r in batch])
        advance(f"两种窗口往返重测调参点 · {start+1}–{start+len(batch)} / {len(points)} 对")
        with (runtime.work/"windows.json").open("w+b") as f:
            f.write(json.dumps(request,allow_nan=False).encode())
            f.seek(0)
            reply=runtime.run([str(runtime.prefix/"bin/python"),"-I","-B",str(fine.WORKER)],
                              "windows",stdin=f,limit=4*1024**2,timeout=600)
        samples=json.loads(reply)
        if len(samples)!=len(batch):
            raise ValidationError("正射窗口数量与要求不符，请重新核对重测影像")
        for row,sample in zip(batch,samples,strict=True):
            row["support"]=quality(sample,grid["resolution_m"],detail["thresholds"])
            row["first"],row["second"]=sample["first"],sample["second"]
            yield row,sample["positions"]


def propose(root,plan,runtime,prior,target,tracks,cameras,source,training,advance):
    """Read only the map coordinates on genuine, active, reserved direct edges."""
    bundle=fine.verify(root,plan,source,prior,cameras,runtime.poll,advance)
    return _measure_verified(plan,runtime,bundle,target,tracks,source,training,advance)


def _measure_verified(plan,runtime,bundle,target,tracks,source,training,advance):
    """Measure frozen edges after checking all input cameras and raster versions."""
    detail=plan["remeasure"]
    domain=[plan["source_grid"],plan["target_grid"],detail["grid"]]
    rows={}
    seeds=[]
    excluded={}
    for key,xy in fine.anchors(target,tracks,source):
        code,a,b=key
        row=dict(track=code,edge=[a,b],xy=xy,support="missing_source")
        rows[key]=row
        if xy:
            status=joint_replay.eligible(xy,domain,training,plan["pad_m"])
            if status!="used":
                excluded[code]=status
    for row in rows.values():
        if row["track"] in excluded:
            row["support"]=excluded[row["track"]]
        elif row["xy"]:
            seeds.append(row)
    if fine.fingerprint_method()!=detail["algorithm"]:
        raise ValidationError("重测方法已变化，请再次核对两网")
    data=defaultdict(lambda:dict(points=[]))
    for row,places in optical(runtime,bundle,detail,seeds,advance,domain):
        edge=tuple(row["edge"])
        for variant,info in places.items():
            if variant not in VARIANTS:
                raise ValidationError("光学重测返回未知分组")
            status=joint_replay.eligible(info["xy"],domain,training,plan["pad_m"])
            if status!="used":
                excluded[row["track"]]=status
            data[edge]["points"].append(dict(id=(row["track"],*edge,variant),xyz=info["xyz"]))
    if excluded:
        for row in rows.values():
            if row["track"] in excluded:
                row["support"]=row["isolation"]=excluded[row["track"]]
        for group in data.values():
            group["points"]=[p for p in group["points"] if p["id"][0] not in excluded]
    # Nominal camera positions are identical to target, verified separately.
    # Backproject onto the actual fine-run copies; never edit them.
    images=[dict(cam,width=im["width"],height=im["height"])
            for cam,im in zip(bundle["camera"],target["images"],strict=True)]
    control_ground._points(runtime,dict(bundle,options=detail["thresholds"]),images,data,
                           lambda i:advance(f"重测位置反投原相机并核对往返 · 第 {i+1} 景"))
    variants={}
    for edge,items in data.items():
        for candidate in items["points"]:
            uid=candidate["id"]
            record=rows[uid[:3]]
            if None in candidate["native"]:
                record["failure"]="camera"
                continue
            sl={i:tuple(pt[:2]) for i,pt in zip(edge,candidate["native"],strict=True)}
            variants[uid]=dict(purpose="tune",sl=sl,edges=[edge])
            record.setdefault("native",{})[uid[-1]]=candidate["native"]
    fine.unchanged(bundle)
    return bundle,rows,variants


def combine(rows,base,extra):
    """No failed edge can inflate the common support or turn into zero error."""
    blocked={r["track"]:r["isolation"] for r in rows.values() if "isolation" in r}
    def eligible(item):
        group=item["eligibility"]
        if group!="used":
            blocked[item["point"] if isinstance(item["point"],str) else item["point"][0]]=group
        return item.get("adjusted")
    def add(row,method,item):
        row[method]=eligible(item)
        if item.get("coords") and row[method] is not None:
            row.setdefault("positions",{})[method]=item["coords"]
    for item in base:
        key=item["point"],item["a"],item["b"]
        add(rows[key],"original",item)
        rows[key]["sensor"]=item["sensor"]
    for item in extra:
        *edge,variant=item["point"]
        add(rows[tuple(edge)],variant,item)
    for row in rows.values():
        if row["track"] in blocked:
            # No coordinates or offsets from unqualified groups are released.
            row["status"]=blocked[row["track"]]
            row["xy"]=None
            for k in (*METHODS,"first","second","native","positions"):
                row.pop(k,None)
        elif not row.get("original"):
            row["status"]="unlocated"
        elif not row.get("first"):
            row["status"]=row["support"]
        elif not all(row.get(k) for k in VARIANTS):
            row["status"]=row.get("failure") or ("terrain" if len(row.get("native",{}))<3 else "unlocated")
        else:
            row["status"]="common"
        if row["status"]=="common":
            raw=math.hypot(*row["original"])
            diff=[math.hypot(*row[name])-raw for name in ("forward","reverse")]
            row["change"]=("better" if max(diff)<-1.e-6 else "worse" if min(diff)>1.e-6 else
                           "unchanged" if max(map(abs,diff))<=1.e-6 else "mixed")
        else:
            row["change"]="missing"
    return list(rows.values())


def finish(plan,runtime,prepared,report,cameras,solution,before,after,training,project,advance):
    from . import joint_fine_report
    bundle,rows,variants=prepared
    advance("逐组比较原量测、原位置反投与两种重测方向")
    extra=joint_replay.assess(variants,cameras,solution,before,after,
            [plan["source_grid"],plan["target_grid"],plan["remeasure"]["grid"]],
            training,project,plan["pad_m"],include_raw=False)["pairs"] if variants else []
    records=combine(rows,report["pairs"],extra)
    fine.unchanged(bundle)
    if fine.fingerprint_method()!=plan["remeasure"]["algorithm"]:
        raise ValidationError("重测方法已变化，未保存重测结果")
    return joint_fine_report.write(runtime.work,plan,records,runtime.poll)
