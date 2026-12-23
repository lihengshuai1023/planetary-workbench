"""成图范围以外的连接候选。只有经核实的同名点才计入已连通网络。"""
from collections import defaultdict
from .domain import ValidationError
from .stereo_pairs import projected, compact


def topology(nodes,edges):
    graph={k:set() for k in nodes}
    for a,b in edges:
        if a!=b and a in graph and b in graph:
            graph[a].add(b)
            graph[b].add(a)
    components=[]
    cuts=set()
    weak=[]
    counter=0
    visited,low,parent={},{},{}
    # 非递归的割点和割边检查，报告单锚薄弱处。
    for start in sorted(graph):
        if start in visited:
            continue
        component=[]
        counter+=1
        visited[start]=low[start]=counter
        stack=[(start,iter(sorted(graph[start])))]
        roots=0
        component.append(start)
        while stack:
            k,neighbors=stack[-1]
            v=next(neighbors,None)
            if v is None:
                stack.pop()
                if k!=start:
                    p=parent[k]
                    low[p]=min(low[p],low[k])
                    if low[k]>visited[p]:
                        weak.append([p,k])
                    if p!=start and low[k]>=visited[p]:
                        cuts.add(p)
                continue
            if v not in visited:
                parent[v]=k
                roots+=int(k==start)
                counter+=1
                low[v]=visited[v]=counter
                stack.append((v,iter(sorted(graph[v]))))
                component.append(v)
            elif v!=parent.get(k):
                low[k]=min(low[k],visited[v])
        if roots>1:
            cuts.add(start)
        components.append(sorted(component))
    return dict(components=components,count=len(components),articulations=sorted(cuts),
                weak_edges=weak,edges=sum(map(len,graph.values()))//2)


def measured_edges(service,task_id,hits,selected=None):
    """One surveyed network per solution, never a union of incompatible revisions."""
    by_id={v["id"]:k for k,v in hits.items() if v["available"] and v.get("id")}
    if selected=="none" or not selected and len(by_id)<2:
        return {},None
    best=None
    for state in service.control.history(task_id):
        if not state.get("versions"):
            continue
        if selected:
            if state["id"]!=selected["run_id"]:
                continue
            version=next((v for v in state["versions"] if v["id"]==selected["version"]),None)
            if not version:
                continue
        else:
            version=state["versions"][0]
        if len({i["id"] for i in state["inputs"]}&by_id.keys())<2:
            continue
        try:
            network=service.control.detail(task_id,state["id"],version["id"])
            if network["stale"]:
                continue
            ids=[by_id.get(i["id"]) for i in network["images"]]
            edges={}
            for p in network["pairs"]:
                a,b=ids[p["left"]],ids[p["right"]]
                if a and b and a!=b and not p.get("failed"):
                    count=len({m[6] for m in p["matches"] if m[6] and not m[7]})
                    if count>=network["filters"]["min_pair"]:
                        edges[tuple(sorted((a,b)))]=count
            source=dict(run_id=state["id"],version=version["id"],sha256=version["sha256"],
                        created_at=version["created_at"],matched=sum(bool(i) for i in ids),
                        min_pair=network["filters"]["min_pair"],counts=[[a,b,n] for (a,b),n in sorted(edges.items())])
            rank=(len({s for e in edges for s in e}), len(edges),source["matched"],version["created_at"])
            if best is None or rank>best[0]:
                best=rank,edges,source
        except (OSError,ValidationError,KeyError,ValueError):
            continue
    if selected and not best:
        raise ValidationError("所选控制网已失效或与本地可用候选不足两景相同，请核对输入与版本")
    return best[1:] if best else ({},None)


def verify_binding(service,tid,record):
    if not record:
        return
    from .control_network import _run,_state,_version,_stale
    run=_run(service.store.data_dir,tid,record["run_id"])
    data,sha=_version(run,_state(run),record["version"])
    if sha!=record["sha256"] or _stale(data["images"]):
        raise ValidationError("选片时采用的控制网或原始影像已更改，请复核并重新选片")


def compact_anchors(groups,links):
    """各分网取最近的可参与边，跨网所需外扩取这些距离的最大值。"""
    nearest=[]
    for g in groups:
        match=min(((links[v],v) for v in g if v in links),default=None)
        if match:
            nearest.append(match)
    nearest.sort()
    return ([v for d,v in nearest],max((d for d,v in nearest),default=0))


def propose(grid,rows,selected,hits,edges,rim_m,*,locks=(),costs=None,poll=lambda:None):
    import shapely as sh
    measured=topology(selected,edges)
    components=measured["components"]
    if len(selected)<2:
        return dict(measured=measured,possibilities=[],rim_m=rim_m)
    geometries={}
    for scene,row in rows.items():
        try:
            outline=(compact(row) or {}).get("footprint")
            if outline:
                geometries[scene]=projected(outline,grid.forward)
        except (ValueError,TypeError,sh.errors.GEOSException):
            pass
    chosen=[k for k in selected if k in geometries]
    tree=sh.STRtree([geometries[k] for k in chosen])
    suggestions=[]
    for idx,scene in enumerate(rows):
        if idx%100==0:
            poll()
        if scene in selected:
            continue
        links={}
        evidence=set()
        for k in selected:
            if tuple(sorted((scene,k))) in edges:
                links[k]=0
                evidence.add(k)
        if scene in geometries:
            polygon=geometries[scene]
            for i in tree.query(polygon):
                other=chosen[i]
                if other in evidence:
                    continue
                intersection=polygon.intersection(geometries[other])
                if intersection.area<=0:
                    continue
                d=intersection.distance(grid.area)
                if d<=rim_m:
                    links[other]=round(d,2)
        nearest,required=compact_anchors(components,links)
        if len(nearest)<2 and scene not in locks and not (measured["articulations"] and len(links)>=2):
            continue
        if len(nearest)<2:
            nearest=sorted(links,key=links.get)[:2]
            required=max((links[k] for k in nearest),default=0)
        if not nearest:
            continue
        available=hits[scene]["available"]
        suggestions.append(dict(scene=scene,id=rows[scene]["id"],links=nearest,components=len(nearest),
            measured_links=sorted(evidence),confirmed=len(compact_anchors(components,{k:0 for k in evidence})[0])>=2,
            required_m=required,local=available,bytes=0 if available else (costs or {}).get(scene),locked=scene in locks))
    suggestions.sort(key=lambda r:(not r["locked"],not r["confirmed"],-r["components"],not r["local"],r["required_m"],
                                    r["bytes"] or float("inf"),r["scene"]))
    return dict(measured=measured,possibilities=suggestions,rim_m=rim_m)
