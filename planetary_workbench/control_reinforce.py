"""Propose and replay missing terrain-guided links on a new automatic network.

Use the measured graph for the baseline. Planned or held-out pairs never become
observations by virtue of their rank. A hypothetical edge is useful if it joins
two groups or supplies an alternate route after a measured bridge fails.
"""
from collections import Counter

from . import camera_native,control_edges,control_ground
from .auditstate import fingerprint
from .domain import ValidationError
from .production import digest
from .selection_bridges import topology


def _groups(vertices,links):
    return {i:k for k,g in enumerate(topology(vertices,links)["components"]) for i in g}


def _cuts(vertices,links,actual):
    """Removing a sensor or one measured edge partitions its original component."""
    edges=[_groups(vertices,links-{tuple(sorted(edge))}) for edge in actual["weak_edges"]]
    nodes=[_groups(vertices-{i},links) for i in actual["articulations"]]
    return edges,nodes


def _relief(partitions,a,b):
    return {i for i,c in enumerate(partitions) if a in c and b in c and c[a]!=c[b]}


def _rank(item):
    return (-int(bool(item["texture"])),-int(bool(item["nearby"])),-item["texture"],-item["nearby"],
            -item["interior"],item["left"],item["right"])


def _recommend(vertices,measured,choices,capacity):
    """First connect components, then add routes that avoid single points of failure."""
    ranked=sorted([p for p in choices if p["nearby"]],key=_rank)
    return augment(vertices, measured, [(p["left"], p["right"]) for p in ranked], capacity)


def augment(vertices, measured, available, capacity):
    """Connect the components, then bypass weak links in input priority order.

    A cut may split a component into more than two pieces. After each
    proposed bypass, update each affected partition, not just a flag.
    """
    links=set(measured)
    groups=_groups(vertices,links)
    selected=[]
    for a,b in available:
        if len(selected) >= capacity:
            return selected
        if groups[a]!=groups[b]:
            selected.append((a,b))
            links.add((a,b))
            groups=_groups(vertices,links)
    bridges, cuts = _cuts(vertices,links,topology(vertices,links))
    partitions = bridges + cuts
    choices = {(a,b): _relief(partitions,a,b) for a,b in available
               if (a,b) not in links and groups[a]==groups[b]}
    while choices and len(selected)<capacity:
        best = max(choices, key=lambda k: len(choices[k]))
        need = choices.pop(best)
        if not need:
            break
        selected.append(best)
        a, b = best
        for k in need:
            part = partitions[k]
            first, second = part[a], part[b]
            for i in part:
                if part[i] == second:
                    part[i] = first
        for (u,v), remaining in choices.items():
            for k in need & remaining:
                if partitions[k][u] == partitions[k][v]:
                    remaining.remove(k)
    return selected


def _backups(vertices, measured, choices, first, capacity):
    """Each fallback assumes all earlier *proposals* failed, never inventing ties."""
    taken = set(first)
    backups = []
    for _ in range(4):
        if not taken or len(taken) >= capacity:
            break
        unused = [p for p in choices if (p["left"], p["right"]) not in taken]
        batch = _recommend(vertices, measured, unused, capacity - len(taken))
        if not batch:
            break
        backups.append([list(pair) for pair in batch])
        taken.update(batch)
    return backups


def assess(plan,net, *, backups=True):
    vertices=set(range(len(plan["images"])))
    measured={(p["left"],p["right"]) for p in net["pairs"] if p["kept"]}
    actual=topology(vertices,measured)
    groups=_groups(vertices,measured)
    bridges,cuts=_cuts(vertices,measured,actual)
    candidates=[]
    revisit=[]
    schedule=plan["schedule"]
    src=plan["guided"]
    tables=src.get("catalogues",{}).get("rows",{})
    capacity=min(control_edges.MAX_EDGES,25000//src["options"]["minimum"])-schedule["count"]
    for edge in schedule["pairs"]:
        a,b=edge["left"],edge["right"]
        dense=edge["planned"]
        if dense and ("gradient" not in src["options"].get("methods",()) or (a,b) in measured
                      or edge.get("denser") or not (edge["nearby"] or edge["common_interior"])):
            continue
        if not src["options"]["methods"] and (str(a) not in tables or str(b) not in tables):
            continue
        join=groups[a]!=groups[b]
        group = revisit if dense else candidates
        group.append(dict(left=a,right=b,cross=edge.get("cross"),joins=join,
                         bridges=0 if join else len(_relief(bridges,a,b)),
                         cuts=0 if join else len(_relief(cuts,a,b)),
                         texture=edge["common_texture"],nearby=edge["nearby"],interior=edge["common_interior"]))
    # Revisit only unmeasured links. Keep this choice separate from new
    # candidates, particularly when every combination has been attempted.
    priority=set(_recommend(vertices,measured,revisit,len(revisit)))
    for item in revisit:
        item.update(dense=True, priority=(item["left"],item["right"]) in priority)
    revisit.sort(key=lambda q:(not q["priority"],not q["joins"],-q["bridges"],-q["cuts"],_rank(q)))
    suggested=_recommend(vertices,measured,candidates,capacity)
    reserves=_backups(vertices,measured,candidates,suggested,capacity) if backups else []
    ranks={tuple(link):i for i,batch in enumerate([suggested,*reserves]) for link in batch}
    for item in candidates:
        rank=ranks.get((item["left"],item["right"]))
        item.update(suggested=rank==0,backup=rank if rank else None)
    candidates.sort(key=lambda q:(not q["suggested"],q["backup"] or 5,not q["joins"],-q["bridges"],-q["cuts"],_rank(q)))
    return dict(current=actual,candidates=candidates,revisit=revisit,capacity=capacity,
                suggested=[list(p) for p in suggested],backups=reserves,planned=schedule["count"],
                reuse_capacity=max(0,min(capacity,25000//src["options"]["maximum"]-schedule["count"])))


def extend(plan,net,sha,requested,*,densify=None):
    """Update a private copy of the original plan, never its on-disk parent."""
    source=plan["guided"]
    schedule=plan["schedule"]
    guided=schedule["guided"]
    info=assess(plan,net,backups=False)
    def checked(rows):
        return control_edges.rules(dict(mode="manual",links=rows),len(plan["images"]))["links"]
    retry=checked(densify) if densify is not None else []
    links=[] if retry and requested==[] else checked(requested)
    dense=set(map(tuple,retry))
    if not dense.issubset((p["left"],p["right"]) for p in info["revisit"]):
        raise ValidationError("仅可加密曾用方向梯度、存在共同区域且未通过的连接。已通过和已加密的像对保留。")
    if len(links)>info["capacity"]:
        raise ValidationError(f"当前最多还能补试 {info['capacity']} 对，请减少勾选或重新规划匹配范围")
    added=set(map(tuple,links))
    if not added.issubset((p["left"],p["right"]) for p in info["candidates"]):
        raise ValidationError("仅可补试这次未安排且具备提名条件的像对，失败的连接请使用重试")
    if retry:
        source["revisit_algorithm"]=digest(control_ground.REVISIT)
    before=schedule["count"]
    old_max=source["options"]["maximum"]
    for p in schedule["pairs"]:
        if (p["left"],p["right"]) in dense:
            p.update(denser=True)
        if (p["left"],p["right"]) in added:
            p.update(planned=True,additional=True,reason="manual")
    chosen=[p for p in schedule["pairs"] if p["planned"]]
    maximum=min(old_max,25000//len(chosen))
    source["options"]["maximum"]=guided["options"]["maximum"]=maximum
    vertices=range(len(plan["images"]))
    schedule.update(count=len(chosen),max_matches=maximum,
                    statistics=dict(Counter(p["reason"] for p in chosen)),
                    possible=topology(vertices,control_edges.planned(schedule)))
    guided["support"].update(cross=sum(bool(p["cross"]) for p in chosen),
                             textured=sum(bool(p["common_texture"]) for p in chosen))
    if "craters" in guided:
        tab=source["catalogues"]["rows"]
        guided["craters"]["pairs"]=sum(all(str(i) in tab for i in pair)
                                       for pair in control_edges.planned(schedule))
    measured={(p["left"],p["right"]) for p in net["pairs"] if p["kept"]}
    summary=dict(parent=plan["id"],version=net["version"],sha256=sha,links=links,current=info["current"],
                 possible=topology(vertices,measured|added|dense),previous=before,count=len(chosen),
                 previous_max=old_max,maximum=maximum,reuse_possible=old_max==maximum)
    if retry:
        summary.update(densify=retry,spacing=source["options"]["spacing"])
    plan["resume_from"]=plan["id"]
    schedule["supplement"]=summary
    return summary


def validate_source(service,plan):
    from .control_craters import LINKER
    src=plan["guided"]
    if (src["algorithm"]!=control_ground.signature(src["options"]) or
            src.get("revisit_algorithm") and src["revisit_algorithm"]!=digest(control_ground.REVISIT) or
            src.get("catalogues") and src["catalogues"]["algorithm"]!=digest(LINKER)):
        raise ValidationError("提名或量测方法已更新，请重新构建控制网")
    runtime=camera_native.describe_runtime(service.environment(),tools=())
    if fingerprint(runtime)!=fingerprint(src["runtime"]):
        raise ValidationError("处理环境或相机接口已变化，请重新预览地形辅助构网")
    for ref in [src["terrain"],*src["ortho"],*src.get("catalogues",{}).get("previous",[])]:
        control_ground.check_source(ref)
