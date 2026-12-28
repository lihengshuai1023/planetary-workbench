"""Spatial support of measured *relative* offsets for one frozen camera solution.

This is a read-only diagnostic, deliberately outside adjustment and selection.
A test in one cell says nothing about accuracy elsewhere in that cell. The
statistics always keep the purposes separate. No score is returned to a solver.
"""
from collections import defaultdict
import csv
import io
import math

from . import coverage_grid, joint_diagnostics
from .domain import ConflictError, ValidationError
from .stereo_pairs import dependencies


SHOW_LIMIT=5000
PURPOSES=("fit","tune","check")


def choices(body,solution,n):
    if not isinstance(body,dict) or set(body)-{
            "purpose","group","scope","divisions","focus","solution_sha256","area","revision","cell"}:
        raise ValidationError("请选择检验用途、样本范围和研究区")
    if body.get("solution_sha256")!=solution:
        raise ConflictError("相机解版本已变化，请重新打开该版本的诊断")
    purpose=body.get("purpose")
    group=body.get("group","all")
    scope=body.get("scope","common")
    divisions=body.get("divisions",16)
    area=body.get("area","frozen")
    selected=body.get("focus",[])
    cell=body.get("cell")
    if (purpose not in PURPOSES or scope not in ("all","common") or
            area not in ("current","frozen") or area=="current" and type(body.get("revision")) is not int or
            not isinstance(group,str) or type(divisions) is not int or divisions not in (8,16,32) or
            cell is not None and (type(cell) is not int or not 0<=cell<divisions**2) or
            not isinstance(selected,list) or len(selected)>2 or
            any(type(i) is not int or i<0 or i>=n for i in selected) or len(set(selected))!=len(selected)):
        raise ValidationError("请重新选择同一版本的影像、分区和检验用途")
    return dict(purpose=purpose,group=group,scope=scope,divisions=divisions,focus=sorted(selected),area=area,cell=cell)


def _vector(row,method,sign):
    x,y=(row[method+"_"+k+"_m"] for k in ("dx","dy"))
    if not x and not y:
        return None
    total=(sign*float(x),sign*float(y))
    if not math.isfinite(math.hypot(*total)):
        raise ValueError("invalid residual")
    return total


def _point(row,side):
    lon,lat=float(row["lon_"+side+"_deg"]),float(row["lat_"+side+"_deg"])
    if not (-360<=lon<=360 and -90<=lat<=90):
        raise ValueError("invalid position")
    return ((lon+180)%360-180,lat)


def _records(raw,cameras,opts,*,replay=False,original_pixels=False,submitted_fit=False):
    indices={cam["product_id"]:i for i,cam in enumerate(cameras)}
    if len(indices)!=len(cameras):
        raise ValidationError("这个版本的产品编号不唯一，不能按编号归属量测")
    group=opts["group"]
    with io.TextIOWrapper(io.BytesIO(raw),encoding="utf-8-sig",newline="") as source:
        for r in csv.DictReader(source):
            if submitted_fit and (r["purpose"]!="fit" or r.get("fit_submitted")!="True" or r.get("rejected")!="False"):
                continue
            labels = ("all",r["sensor"],r["zone"],r["sensor"]+"_"+r["zone"])
            if replay and r.get("envelope"):
                labels += (r["envelope"],r["sensor"]+"_"+r["envelope"])
            if r["purpose"]!=opts["purpose"] or group not in labels:
                continue
            if replay:
                if r["status"] != "used":
                    continue
                a,b=indices[r["product_a"]],indices[r["product_b"]]
                if (a+1,b+1)!=(int(r["scene_a"]),int(r["scene_b"])):
                    raise ValueError("replay frame order mismatch")
            else:
                a,b=indices[r["scene_a"]],indices[r["scene_b"]]
            if a==b:
                raise ValueError("invalid edge")
            sign=1 if a<b else -1
            edge=(a,b) if a<b else (b,a)
            if not all(i in edge for i in opts["focus"]):
                continue
            row=dict(track=r["track" if replay else "point_id"],edge=edge,sensor=r["sensor"],
                     rejected=not replay and r["rejected"]=="True",
                     common=True,zone="unknown",block=None,coords=None)
            if original_pixels:
                row["original_pixels"] = [tuple(float(r[field+"_"+side+"_1based"])-1.
                                                 for field in ("sample","line"))
                                          for side in ("ab" if sign==1 else "ba")]
            if replay and r.get("envelope"):
                extents=[]
                for side in ("ab" if sign==1 else "ba"):
                    where=r["position_"+side]
                    if where not in ("within","line_end","lateral","unknown"):
                        raise ValueError("invalid support code")
                    values = [float(r[k+"_"+side]) if r[k+"_"+side] else None
                              for k in ("outside_px","line_gap_px")]
                    if any(x is not None and (not math.isfinite(x) or x<0) for x in values):
                        raise ValueError("invalid support distance")
                    extents.append(dict(position=where,outside_px=values[0],line_gap_px=values[1]))
                row["extents"]=extents
            for m in joint_diagnostics.METHODS:
                row[m]=_vector(r,m,sign)
                if row[m] is None:
                    row["common"]=False
            row["used"]=not row["rejected"] and row["adjusted"] is not None and (
                    opts["scope"]=="all" or row["common"])
            if row["adjusted"] is not None:
                row["coords"]=tuple(_point(r,k) for k in ("ab" if sign==1 else "ba"))
            yield row


def _grid_lines(grid, step):
    """Runs along shared grid edges, clipped to the same sampled AOI mask."""
    import numpy as np
    mask=grid.expand(grid.inside)
    lines=[]
    for vertical,image in ((False,mask),(True,mask.T)):
        for y in range(step,len(image),step):
            common=image[y-1]&image[y]
            boundaries=np.flatnonzero(np.diff(np.pad(common,(1,1)))).tolist()
            for a,b in zip(boundaries[::2],boundaries[1::2]):
                lines.append([y,a,y,b] if vertical else [a,y,b,y])
    return lines


def _cell_stats(key,values):
    """Keep track and pair counts apart. A multiview point is one feature."""
    entry=dict(id=key,used=len(values))
    if not values:
        return entry
    offsets=joint_diagnostics.stats([r["adjusted"] for r in values])
    entry.update(points=len({r["track"] for r in values}),edges=len({r["edge"] for r in values}),
                 scenes=len({i for r in values for i in r["edge"]}),
                 rmse=offsets["rmse"],p90=offsets["p90"])
    if "previous" in values[0]:
        previous=joint_diagnostics.stats([r["previous"] for r in values])
        entry.update(previous=previous["rmse"],delta=offsets["rmse"]-previous["rmse"],
                     shorter=sum(r["delta"] < -1.e-6 for r in values),
                     longer=sum(r["delta"] > 1.e-6 for r in values))
    return entry


def _localize(rows,region,divisions,cell=None):
    if not region:
        if cell is not None:
            raise ValidationError("请先选择有研究区的量测版本")
        return None
    np,sh,*_=dependencies()
    grid=coverage_grid.Grid(region)
    step=coverage_grid.SIDE//divisions
    w,h=grid.w,grid.h
    x0,_,_,y1=grid.extent
    located=[r for r in rows if r["coords"]]
    if located:
        pos=np.array([p for r in located for p in r["coords"]])
        x,y=grid.forward.transform(pos[:,0],pos[:,1])
        good=np.isfinite(x)&np.isfinite(y)
        inside=good.copy()
        inside[good]=sh.intersects_xy(grid.area,x[good],y[good])
        col=np.floor((np.where(good,x,x0)-x0)/grid.scale).clip(0,w-1).astype(int)
        line=np.floor((y1-np.where(good,y,y1))/grid.scale).clip(0,h-1).astype(int)
        blocks=col//step+divisions*(line//step)
        for k,row in enumerate(located):
            i=2*k
            if not good[i] or not good[i+1]:
                continue
            if inside[i]!=inside[i+1]:
                row["zone"]="boundary"
            elif not inside[i]:
                row["zone"]="outside"
            else:
                row["zone"]="inside"
                if blocks[i]==blocks[i+1]:
                    row["block"]=int(blocks[i])
    # Use the same area mask as the survey including holes and parts. Clip
    # to represented blocks rather than treating every bounding-box cell as AOI.
    rr,cc=divmod(grid.indices,w)
    keys=rr//step*divisions+cc//step
    groups=defaultdict(list)
    for row in located:
        if row["used"] and row["block"] is not None:
            groups[row["block"]].append(row)
    cells=np.unique(keys).tolist()
    if cell is not None and cell not in cells:
        raise ValidationError("该网格不在当前研究区内，请返回网格列表重新选择")
    # Grid membership is derived from the untruncated measurements. Only the
    # map's marker list is paged down, after narrowing it to a selected cell.
    metrics=[_cell_stats(k,groups.get(k,())) for k in cells]
    selected=np.zeros(w*h,bool)
    selected[grid.indices]=np.isin(keys,list(groups))
    covered=coverage_grid.pack(selected)
    selected_mask=None
    if cell is not None:
        selected[grid.indices]=keys==cell
        selected_mask=coverage_grid.overlay(grid,coverage_grid.pack(selected),[64,135,255,100])
    return dict(grid=grid.description(),cell_m=step*grid.scale,cells=len(cells),
                metrics=metrics,step=step,selection=selected_mask,lines=_grid_lines(grid,step),
                unrepresented=sum(len(groups[k]) for k in groups.keys()-set(cells)),
                tested=sum(e["used"]>0 for e in metrics),sampled=coverage_grid.overlay(grid,covered,[25,179,142,87]),
                untested=coverage_grid.overlay(grid,grid.inside & ~covered,[239,163,58,100]))


def _summary(rows):
    good=[r for r in rows if r["used"]]
    joint=[r for r in good if r["common"]]
    return dict(total=len(rows),used=len(good),points=len({r["track"] for r in good}),
                rejected=sum(r["rejected"] for r in rows),missing=sum(r["adjusted"] is None for r in rows),
                inside=sum(r["zone"]=="inside" for r in good),outside=sum(r["zone"]=="outside" for r in good),
                boundary=sum(r["zone"]=="boundary" for r in good),unknown=sum(r["zone"]=="unknown" for r in good),
                straddling=sum(r["zone"]=="inside" and r["block"] is None for r in good),
                adjusted=joint_diagnostics.stats([r["adjusted"] for r in good]),
                common={m:joint_diagnostics.stats([r[m] for r in joint]) for m in joint_diagnostics.METHODS})


def summarize(raw,cameras,region,opts,counts,*,replay=False,nearby=None,export=None):
    if nearby is not None and (not replay or opts["purpose"] != "tune"):
        raise ValidationError("仅支持对已通过空间隔离的调参组查看局部支撑")
    try:
        rows=list(_records(raw,cameras,opts,replay=replay,original_pixels=nearby is not None))
    except (ValueError,IndexError,KeyError,TypeError,csv.Error) as exc:
        raise ValidationError("无法核对量测坐标和影像序号，请打开同版的逐点平面差报告") from exc
    if not opts["focus"] and (len(rows)!=counts["total"] or sum(r["common"] for r in rows)!=counts["complete"]):
        raise ValidationError("逐点平面差的样本数与相机版本不一致，请核实原始结果")
    if nearby is not None:
        from . import joint_neighborhood
        rows,local=joint_neighborhood.analyze(rows,nearby)
    cell=opts.get("cell")
    spatial=_localize(rows,region,opts["divisions"],cell)
    if export is not None:
        if nearby is None:
            raise ValidationError("请先设置局部支撑半径再导出")
        selected=(r for r in rows if r["used"] and (cell is None or r["block"]==cell))
        return joint_neighborhood.export(selected,opts,nearby,export)
    groups=defaultdict(list)
    scenes=defaultdict(list)
    for r in rows:
        groups[r["edge"]].append(r)
        for i in r["edge"]:
            scenes[i].append(r)
    # Reverse vectors when this camera was the second endpoint. The bias is
    # consistently "peer minus this scene" for each scene, regardless of order.
    by_scene=[]
    for i in range(len(cameras)):
        values=scenes[i]
        offsets=[r["adjusted"] if r["edge"][0]==i else tuple(-v for v in r["adjusted"])
                 for r in values if r["used"]]
        by_scene.append(dict(index=i,total=len(values),used=len(offsets),
                             inside=sum(r["used"] and r["zone"]=="inside" for r in values),
                             adjusted=joint_diagnostics.stats(offsets)))
    edges=[dict(edge=edge,sensor=values[0]["sensor"],**_summary(values)) for edge,values in sorted(groups.items())]
    active=[r for r in rows if r["used"] and (cell is None or r["block"]==cell)]
    active.sort(key=lambda r:(-math.hypot(*r["adjusted"]),r["track"],r["edge"]))
    markers=[{k:r[k] for k in ("track","edge","sensor","coords","zone","block","adjusted","extents","nearby") if k in r}
             for r in active[:SHOW_LIMIT]]
    result=dict(summary=_summary(rows),edges=edges,by_scene=by_scene,spatial=spatial,region=region,markers=markers,
                scenes=[c["product_id"] for c in cameras],options=opts)
    if nearby is not None:
        result["nearby"]=local
    return result


def inspect(owner,task,run,solution,body):
    from .joint_adjustment import _work,_read
    from .production import document
    from .auditstate import fingerprint
    work=_work(owner._network(task,run),solution)
    state,data=_read(work)
    plan=document(work/"plan.json")
    if fingerprint(plan)!=data["plan_sha256"]:
        raise ValidationError("相机方案已变化，无法还原原来的影像顺序")
    opts=choices(body,state["solution_sha256"],len(plan["cameras"]))
    groups=data["diagnostics"]["relative"][opts["purpose"]]["groups"]
    if opts["group"] not in groups:
        raise ValidationError("当前样本组没有平面差记录")
    region=data["region"]
    if opts["area"]=="current":
        current=owner.service.store.get_task(task)
        if current["revision"]!=body["revision"]:
            raise ConflictError("当前研究区已变更，请重新打开任务后核查")
        region=current["region"]
        if not region:
            raise ValidationError("当前任务未保存研究区")
    raw=owner.export(task,run,solution,"residuals.csv")
    result=summarize(raw,plan["cameras"],region,opts,groups[opts["group"]])
    result["origin"]={key:state[key] for key in ("run_id","version","network_sha256")}
    return result
