"""Locate measured control edges near a defect using only frozen fit observations."""
import csv
import heapq
import math

from . import control_connectivity, control_network as network
from . import joint_adjustment, joint_envelope, joint_orthos, joint_support
from .auditstate import fingerprint
from .domain import ValidationError
from .production import directory, document
from .stereo_pairs import dependencies


def scope(snap, group, steps):
    """Resolve a pair or a seam against its own pinned camera/network."""
    camera=snap.get("camera_solution") or {}
    old=snap.get("control_network") or {}
    ref=camera.get("binding") or snap.get("binding") or old
    digest=camera.get("network_sha256") or old.get("sha256")
    images=snap.get("images") or []
    ids=[]
    products=[]
    if group is not None:
        matches=[g for g in snap.get("groups",[]) if g["id"]==group]
        if len(matches)!=1 or steps:
            raise ValidationError("请选择原成果中的像对")
        indices=matches[0]["indices"]
        if camera.get("components"):
            components=[c for c in camera["components"] if set(indices)<=set(c["indices"])]
            if len(components)!=1:
                raise ValidationError("像对对应的相机分组不唯一，请核对来源")
            ref=components[0]["binding"]
            digest=components[0]["network_sha256"]
        if matches[0].get("camera_id") and ref.get("id")!=matches[0]["camera_id"]:
            raise ValidationError("像对的相机版本已变化")
        ids=[images[i]["id"] for i in indices]
    elif steps:
        scenes={s["step"]:s for s in snap.get("scenes",[])}
        if (len(steps)>2 or any(not isinstance(k,str) or k not in scenes for k in steps)
                or len(steps)!=len(set(steps))):
            raise ValidationError("请在原版 DOM 选择接缝两侧的影像")
        products=[scenes[k]["product"] for k in steps]
        if snap.get("ortho_bindings"):
            keys={scenes[k]["camera_id"] for k in steps}
            bindings=[b for b in snap["ortho_bindings"] if b["id"] in keys]
            if len(keys)!=1 or not bindings or any(b!=bindings[0] for b in bindings):
                raise ValidationError("接缝两侧使用不同相机版本，请分开查看各自的控制网")
            ref=bindings[0]
    elif old:
        ids=[im["id"] for im in old["images"]]
    if not ref or not ref.get("run_id") or not ref.get("version"):
        raise ValidationError("该成果没有唯一的控制网引用，请选择具体像对或接缝")
    return ref,digest,ids,products


def nearest(rows,links,grid,window,focus):
    """Rank by the more distant endpoint, not a synthetic midpoint between marks."""
    from .result_view import _lunar_frame
    if not _lunar_frame(grid):
        raise ValidationError("无法核对成果的月球坐标系，保留原控制网供手动查看")
    dependencies()
    from .result_alignment import _projection
    project=_projection(grid["proj"])
    x,y,w,h=window
    step=grid["resolution_m"]
    left=grid["extent"][0]+x*step
    top=grid["extent"][3]-y*step
    right,bottom=left+w*step,top-h*step
    cx,cy=(left+right)/2,(bottom+top)/2
    expected={(edge,track) for edge,tracks in links.items() if focus.issubset(edge) for track in tracks}
    seen=set()
    scored=[]
    inside=0
    for row in rows:
        key=(tuple(row["edge"]),row["track"])
        if key not in expected or not row.get("used") or not row.get("coords"):
            continue
        if key in seen:
            raise ValidationError("同一拟合连接出现重复位置，无法唯一定位")
        seen.add(key)
        xy=[project(*ll) for ll in row["coords"]]
        if not all(math.isfinite(v) for p in xy for v in p):
            continue
        contained=all(left<=u<right and bottom<v<=top for u,v in xy)
        distance=max(math.hypot(max(left-u,u-right,0),max(bottom-v,v-top,0)) for u,v in xy)
        center=max(math.hypot(u-cx,v-cy) for u,v in xy)
        inside+=int(contained)
        scored.append(((not contained,distance,center,key),
                       dict(track=row["track"],edge=row["edge"],coords=row["coords"],inside=contained,
                            distance=distance,adjusted=row.get("adjusted"))))
    return dict(markers=[m for _,m in heapq.nsmallest(8,scored,key=lambda q:q[0])],
                inside=inside,located=len(scored),total=len(expected))


def guided_rows(run,state,net,links):
    """For an older unadjusted pair, use its own unchanged proposal coordinates only."""
    guided=net.get("schedule",{}).get("guided") or {}
    if not guided.get("source"):
        return
    plan=document(run/"plan.json")
    source=plan.get("guided")
    if (not source or fingerprint(plan)!=state["plan_sha256"] or source["run_sha256"]!=guided["source"]
            or source["run"]!=guided["run"] or source["terrain"]["sha256"]!=guided["terrain"]):
        raise ValidationError("构网正射的版本或地形已变化，不能据此定位")
    grid=source["grid"]
    dependencies()
    from .result_alignment import _projection
    project=_projection(grid["proj"])
    for edge,tracks in links.items():
        for code in tracks:
            track=net.get("overrides",{}).get(code)
            if not track or track.get("purpose")!="fit":
                continue
            active=[m for m in track.get("measures",[]) if m.get("active")]
            points={m["index"]:m for m in active}
            if len(points)!=len(active) or not set(edge)<=points.keys():
                continue
            try:
                ev=joint_orthos.observation(net,track,list(edge),points)
                joint_orthos.locations(ev,grid,False,129)
            except ValidationError:
                continue
            yield dict(track=code,edge=edge,used=True,coords=[project(*xy,inverse=True) for xy in ev["xy"]])


def locate(book,layer,window,group,steps):
    ref,expected,ids,products=scope(book.snap,group,steps)
    run=network._run(book.path.parents[2],book.tid,ref["run_id"])
    state=network._state(run,refresh=False)
    net,sha=network._version(run,state,ref["version"])
    if (expected and sha!=expected) or network._stale(net["images"]):
        raise ValidationError("控制网或原图已变化，请核对原始版本")
    image_ids=[q["id"] for q in net["images"]]
    names=[q.get("product") or q.get("name") or q["id"] for q in net["images"]]
    if "solution_sha256" in ref:
        work=joint_adjustment._work(run,ref["id"])
        status,solution=joint_adjustment._read(work)
        if (status["solution_sha256"]!=ref["solution_sha256"] or status["network_sha256"]!=sha
                or status["id"]!=ref["id"] or status["version"]!=ref["version"]):
            raise ValidationError("相机解与成果引用不符，请回到原版检查")
        accepted=joint_envelope.verified_fit(net,solution,work)
        # A component solve may legitimately omit isolated cameras. The
        # original ordinals from the frozen plan still index every measure.
        cameras=accepted["cameras"]
        solved=sorted(i for group in solution["groups"] for i in group["ids"])
        if (sorted(solved+solution.get("excluded",[]))!=list(range(len(image_ids))) or
                sorted(c["index"] for c in solution["cameras"])!=solved or
                any(c["image_id"]!=image_ids[i] or c["product_id"]!=cameras[i]["product_id"] or
                    c["input_sha256"]!=net["images"][i]["sha256"]
                    for c in solution["cameras"] for i in (c["index"],))):
            raise ValidationError("相机解与控制网的底片不一致")
        names=[c["product_id"] for c in cameras]
        _,links=control_connectivity.direct_links(net,accepted)
        raw=network.checked_bytes(directory(work,"output")/"residuals.csv",
                                  solution["exports"]["residuals.csv"],256*1024**2)
        rows=joint_support._records(raw,cameras,dict(group="all",scope="all",purpose="fit",focus=[]),
                                    submitted_fit=True)
        basis="adjusted"
    else:
        links,_=control_connectivity.direct_links(net)
        rows=guided_rows(run,state,net,links)
        basis="guided"
    if (any(image_ids.count(i)!=1 for i in ids) or any(names.count(k)!=1 for k in products)):
        raise ValidationError("原控制网中找不到唯一对应的影像")
    focus={image_ids.index(i) for i in ids}|{names.index(k) for k in products}
    if len(focus)!=len(ids)+len(products):
        raise ValidationError("所选边的两个影像编号重复")
    result=nearest(rows,links,book.grids[layer["grid"]],window,focus)
    book.verify()
    return dict(result,origin=dict(run_id=ref["run_id"],version=ref["version"],network_sha256=sha),
                scenes=names,options=dict(purpose="fit"),basis=basis)


def request(view,tid,rid,data):
    from .result_view import check_keys
    check_keys(data,("version","layer","window","group","steps"))
    if (not isinstance(data["version"],str) or not data["version"] or not isinstance(data["steps"],list)
            or not (data["group"] is None or isinstance(data["group"],str))):
        raise ValidationError("请从原版成果选择像对或接缝")
    book=view.books.get(tid,rid,data["version"])
    layer=book.layer(data["layer"])
    grid=book.grids[layer["grid"]]
    win=data["window"]
    if (not isinstance(win,list) or len(win)!=4 or any(type(v) is not int or v<0 for v in win) or
            not min(win[2:]) or win[0]+win[2]>grid["width"] or win[1]+win[3]>grid["height"]):
        raise ValidationError("请在原版图幅内选择问题位置")
    try:
        return locate(book,layer,win,data["group"],data["steps"])
    except ValidationError:
        raise
    except (OSError,ValueError,KeyError,IndexError,TypeError,csv.Error) as exc:
        raise ValidationError("当前版本缺少可核验的控制点位置，仍可手动核对原像") from exc
