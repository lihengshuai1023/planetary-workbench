"""Immutable, paged remeasurement diagnostics. Never a production camera input."""
from collections import Counter
import csv
import io
import json
import math

from . import control_network as control, joint_diagnostics as diag, joint_fine_source as fine
from . import joint_orthos, joint_transfer as transfer
from .auditstate import fingerprint
from .domain import ConflictError, ValidationError
from .joint_remeasure import METHODS, VARIANTS
from .production import digest, document

require=transfer.require


def group(rows):
    paired=[r for r in rows if r["change"]!="missing"]
    return dict(total=len(rows),points=len({r["track"] for r in rows}),
                paired=len(paired),paired_tracks=len({r["track"] for r in paired}),
                comparisons=dict(Counter(r["change"] for r in rows)),
                errors={key:diag.stats([r[key] for r in paired]) for key in METHODS})


def write(scratch,plan,rows,poll):
    path=scratch/"remeasure.jsonl"
    with path.open("xb") as f:
        for i,row in enumerate(rows):
            if i%256==0:
                poll()
            f.write(json.dumps(row,ensure_ascii=False,separators=(",",":"),allow_nan=False).encode()+b"\n")
        require(0<f.tell()<=transfer.MAX_CSV,"窗口重测逐点表超出 256 MiB，请按区复核")
    groups=dict(all=group(rows),supported=group([r for r in rows if r["support"]=="supported"]))
    pending=[r for r in rows if r["support"]!="supported"]
    if pending:
        groups["attention"]=group(pending)
    for sensor in ("nac","shadowcam","cross"):
        subset=[r for r in rows if r["sensor"]==sensor]
        if subset:
            groups[sensor]=group(subset)
    located=all(set(r.get("positions",{}))==set(METHODS) for r in rows if r["status"]=="common")
    return dict(sha256=digest(path,poll),groups=groups,absolute_accuracy="not_evaluated",
                locations="corrected_per_method" if located and groups["all"]["paired"] else None,
                support=dict(Counter(r["support"] for r in rows)),
                status=dict(Counter(r["status"] for r in rows)))


def records(work,token):
    from .joint_transfer_jobs import detail
    data=detail(work)
    require(isinstance(token,str) and token and data["state"].get("result_sha256")==token
            and "remeasure" in data.get("result",{}),
            "该版没有重测结果或版本已变，请重新打开复核记录")
    summary=data["result"]["remeasure"]
    raw=control.checked_bytes(work/"remeasure.jsonl",summary["sha256"],transfer.MAX_CSV)
    lines=raw.splitlines()
    require(len(lines)==summary["groups"]["all"]["total"],"重测逐点记录不完整，请重新核对")
    return data,lines


def length(v):
    return None if v is None else math.hypot(*v)


def selected(data,lines,body):
    """One filter for the complete map and the paginated list."""
    g=body["group"]
    require(isinstance(g,str) and g in data["result"]["remeasure"]["groups"],"该复核版本没有所选分组")
    require(isinstance(body["search"],str) and len(body["search"])<=128
            and body["change"] in ("all","better","worse","mixed","unchanged","missing"),
            "请检查地物、影像或重测变化筛选条件")
    products=[r["product"] for r in data["plan"]["scene_map"]]
    needle=body["search"].strip().casefold()
    for i,line in enumerate(lines):
        row=json.loads(line)
        if (g=="supported" and row["support"]!="supported" or g=="attention" and row["support"]=="supported"
                or g not in ("all","supported","attention") and row["sensor"]!=g
                or body["change"] not in ("all",row["change"])):
            continue
        if needle and not any(needle in s.casefold() for s in [row["track"],*(products[j] for j in row["edge"])]):
            continue
        yield i,row


def item(index,row):
    public={k:row.get(k) for k in ("track","edge","change","status","support","sensor","first","second")}
    return dict(public,index=index,available=list(row.get("native",{})),errors={k:length(row.get(k)) for k in METHODS})


def spatial(service,work,body,*,export_local=False):
    """Spatial change from the same camera solution at independently observed positions."""
    from . import joint_contrast, joint_support, joint_neighborhood as local
    require(isinstance(body,dict) and set(body)=={"token","group","change","search","variant","location","options"}
            and body["variant"] in VARIANTS and body["location"] in ("A","B"),"请选择有效的重测方向和定位版本")
    token=body["token"]
    data,lines=records(work,token)
    plan=data["plan"]
    require(data["result"]["remeasure"].get("locations")=="corrected_per_method",
            "本版没有逐方向的相机回读坐标，请沿用参数重新复核")
    scenes=[s["product"] for s in plan["scene_map"]]
    require(isinstance(body["options"],dict),"请检查分布地图的筛选条件")
    options=dict(body["options"])
    settings=local.options(options.pop("nearby")) if "nearby" in options else None
    require(not export_local or settings,"请先设置局部支撑半径再导出")
    opts=joint_support.choices(options,token,len(scenes))
    require(opts["purpose"]=="tune" and opts["group"]=="all" and opts["scope"]=="common",
            "重测分布只支持同一组共同可比的调参量测")
    region=data["result"]["region"]
    if opts["area"]=="current":
        task=service.store.get_task(plan["task_id"])
        if task["revision"]!=body["options"]["revision"]:
            raise ConflictError("当前任务已变化，请重新打开量测分布")
        region=task.get("region")
        require(region,"请先保存当前研究区")
    variant=body["variant"]
    indices={}
    def pairs():
        for i,r in selected(data,lines,body):
            if r["status"]!="common":
                continue
            key=r["track"],tuple(r["edge"])
            require(key not in indices,"同一地物的直接量测重复，请重新核对记录")
            indices[key]=i
            yield dict(track=key[0],edge=key[1],sensor=r["sensor"],first=r["original"],second=r[variant],
                       delta=length(r[variant])-length(r["original"]),coords=r["positions"][variant],
                       original_coords=r["positions"]["original"],window_support=r["support"],
                       measured_pixels=[p[:2] for p in r.get("native",{}).get(variant,[])] if settings else None)
    rows=pairs()
    if settings:
        ctx=local.load(service.control.root,data,settings)
        raw=control.checked_bytes(work/"tune.csv",data["result"]["csv_sha256"],transfer.MAX_CSV)
        rows,info=local.compare_positions(raw,scenes,opts,rows,ctx)
        if export_local:
            located=[dict(r,coords=r["original_coords"] if body["location"]=="A" else r["coords"]) for r in rows]
            cell=opts["cell"]
            joint_support._localize(located,region,opts["divisions"],cell)
            for r,pos in zip(rows,located,strict=True):
                r.update(block=pos["block"],zone=pos["zone"])
            selected_rows=(r for r in rows if cell is None or r["block"]==cell)
            return local.export(selected_rows,opts,ctx,data,comparison=body)
    view=joint_contrast.spatial(rows,scenes,opts,region,body["location"])
    if settings:
        view["nearby"]=info
        details={(r["track"],r["edge"]):r["nearby"] for r in rows}
        for mark in view["markers"]:
            mark["nearby"]=details[mark["track"],mark["edge"]]
    for mark in view["markers"]:
        idx=indices[mark["track"],mark["edge"]]
        mark["measurement"]=item(idx,json.loads(lines[idx]))
    view["origin"]={key:plan[key] for key in ("run_id","version","network_sha256")}
    return view


def page(work,body):
    require(isinstance(body,dict) and set(body)=={"token","group","change","page","search"}
            and type(body["page"]) is int and body["page"]>=0,"请选择有效的重测分组和页码")
    data,lines=records(work,body["token"])
    items=[item(i,r) for i,r in selected(data,lines,body)]
    def rank(entry):
        vals=entry["errors"]
        if entry["change"]=="missing":
            return 0.
        return -max(abs(vals[k]-vals["original"]) for k in ("forward","reverse"))
    items.sort(key=rank)
    size=20
    pages=max(1,(len(items)+size-1)//size)
    index=min(body["page"],pages-1)
    return dict(page=index,pages=pages,items=items[size*index:size*(index+1)],total=len(items),
                paired=sum(x["status"]=="common" for x in items))


def export(work,token):
    data,lines=records(work,token)
    plan=data["plan"]
    cfg=plan["remeasure"]
    products=[r["product"] for r in plan["scene_map"]]
    stream=io.StringIO(newline="")
    w=csv.writer(stream)
    def safe(v):
        return "'"+v if v.lstrip().startswith(("+","-","=","@")) else v
    w.writerow(["track","product_a","product_b","purpose","status","optical_support","change",
                "original_run","fine_run","camera_sha256","network_sha256","absolute_accuracy",
                "pixel_m","radius_px","second_px","search_px",
                *[f"initial_{side}_{axis}_m" for side in "ab" for axis in "xy"],
                *[f"{key}_{axis}_m" for key in METHODS for axis in ("dx","dy","length")],
                *[f"{key}_{side}_{axis}_deg" for key in METHODS for side in "ab" for axis in ("lon","lat")],
                *[f"{scale}_{metric}" for scale in ("first","second") for metric in
                  ("minimum_score","minimum_peak_gap","closure_m","forward_dx_m","forward_dy_m","reverse_dx_m","reverse_dy_m")],
                *[f"{key}_{side}_{part}" for key in VARIANTS for side in "ab"
                  for part in ("sample_1based","line_1based","roundtrip_m","roundtrip_px")]])
    for line in lines:
        r=json.loads(line)
        values=[safe(r["track"]),*(safe(products[i]) for i in r["edge"]),"tune",r["status"],r["support"],r["change"],
                cfg["base_run"],cfg["request"]["run"],plan["source"]["solution_sha256"],plan["network_sha256"],
                "not_evaluated",cfg["grid"]["resolution_m"],
                *[cfg["settings"][k] for k in ("radius_px","second_px","reach_px")]]
        values.extend(v for xy in (r.get("xy") or [[None,None]]*2) for v in xy)
        for k in METHODS:
            values.extend([*(r.get(k) or [None,None]),length(r.get(k))])
        for k in METHODS:
            coords=r.get("positions",{}).get(k)
            values.extend(q for pt in (coords or [[None,None]]*2) for q in pt)
        for k in ("first","second"):
            peak=r.get(k)
            values.extend([peak["score"],peak["gap"],peak["closure"],*peak["delta"],*peak["reverse"]] if peak else [None]*7)
        for k in VARIANTS:
            pair=r.get("native",{}).get(k)
            if not pair:
                values.extend([None]*8)
                continue
            for x,y,metres,px in pair:
                values.extend([x+1,y+1,metres,px])
        w.writerow(values)
    out=stream.getvalue().encode("utf-8-sig")
    require(len(out)<=transfer.MAX_CSV,"重测表超过可导出范围")
    return out


def windows(service,work,body):
    """The client selects a row number only. All coordinates come from signed records."""
    require(isinstance(body,dict) and set(body)=={"token","index","variant","space","side"}
            and type(body["index"]) is int and body["variant"] in VARIANTS
            and body["space"] in ("native","centered","ground")
            and type(body["side"]) is int and body["side"] in (33,65,129,257,513),
            "请选择重测序号、方向、图像类型和窗口尺寸")
    data,lines=records(work,body["token"])
    i=body["index"]
    require(0<=i<len(lines),"该点不在当前重测记录中")
    plan=data["plan"]
    row=json.loads(lines[i])
    key=body["variant"]
    require(key in row.get("native",{}),"此方向没有通过相机反投检查的量测")
    edge=row["edge"]
    tid=plan["task_id"]
    run=control._run(service.control.root,tid,plan["run_id"])
    state=control._state(run)
    net,sha=control._version(run,state,plan["version"],header=True)
    cfg=plan["remeasure"]
    spec=document(run/"plan.json")
    require(sha==plan["network_sha256"] and fingerprint(spec)==state["plan_sha256"],
            "原量测版本已变化，请重新打开结果")
    source,_=fine.views(service.control.root,tid,cfg["request"]["run"],spec["guided"],plan["scene_map"])
    require(fingerprint(source)==cfg["binding"],"重测正射与存档不一致，请重新核对")
    info=dict(track=row["track"],network_sha256=sha,version=plan["version"],purpose="tune",
              space=body["space"],ground_available=True)
    if body["space"]=="native":
        req=[(j,pt[0],pt[1]) for j,pt in zip(edge,row["native"][key],strict=True)]
        patches=control._windows(run,service.results.prefix(),net["images"],req,body["side"])
        info["frames"]=[dict(index=j,x=x,y=y,sensor=source["sensors"][j],unit=source["units"][j],patch=patch)
                        for (j,x,y),patch in zip(req,patches,strict=True)]
    else:
        xy=[list(p) for p in row["xy"]]
        if key!="same":
            j=int(key=="forward")
            offset=row["first"]["delta" if j else "reverse"]
            xy[j]=[v+d for v,d in zip(xy[j],offset,strict=True)]
        g=source["grid"]
        r=g["resolution_m"]
        pts=[[(x-g["extent"][0])/r-.5,(g["extent"][3]-y)/r-.5] for x,y in xy]
        ev=dict(a=pts[0],b=pts[1],xy=xy,method="gradient")
        info.update(joint_orthos.map_frames(service,tid,source["camera"],edge,ev,body["space"],body["side"],source))
    fine.unchanged(source)
    return info
