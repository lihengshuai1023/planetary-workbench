"""成图范围以外的连接候选。只有经核实的同名点才计入已连通网络。"""
from collections import defaultdict
from heapq import heappush,heappop
from itertools import combinations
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
    from .control_connectivity import direct_links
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
            if "points" in network:
                # The automatic attempt can fail before manual ties are added.
                # Use exactly the fit links shown in the frozen network.
                links,_=direct_links(network)
            else:
                links={(p["left"],p["right"]):{m[6] for m in p["matches"] if m[6] and not m[7]}
                       for p in network["pairs"] if not p.get("failed") and not network.get("overrides")}
            for (i,j),tracks in links.items():
                a,b=ids[i],ids[j]
                if a and b and a!=b:
                    count=len(tracks)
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


def compact_anchors(groups,links,measured=(),*,membership=None):
    """各分网取最近的可参与边，跨网所需外扩取这些距离的最大值。"""
    if membership is None:
        membership={v:i for i,g in enumerate(groups) for v in g}
    best={}
    for v,d in links.items():
        if v not in membership:
            continue
        key=membership[v]
        candidate=(v not in measured,d,v)
        if key not in best or candidate<best[key]:
            best[key]=candidate
    nearest=sorted(v[1:] for v in best.values())
    return ([v for d,v in nearest],max((d for d,v in nearest),default=0))


def _bypasses(graph,edges):
    """Pairs separated by dropping one measured vertex or edge, within one component."""
    ret={}
    def record(nodes,links,kind,cut):
        sides=topology(nodes,links)["components"]
        for left,right in combinations(sides,2):
            for a in left:
                for b in right:
                    key=tuple(sorted((a,b)))
                    ret.setdefault(key,dict(cuts=[],edges=[]))[kind].append(cut)
    for component in graph["components"]:
        if len(component)<2:
            continue
        nodes=set(component)
        links={tuple(sorted((x,y))) for x,y in edges if x in nodes and y in nodes}
        for key in graph["articulations"]:
            if key in nodes:
                record(nodes-{key},links,"cuts",key)
        for a,b in graph["weak_edges"]:
            if a in nodes:
                edge=tuple(sorted((a,b)))
                record(nodes,links-{edge},"edges",list(edge))
    return ret


def _chains(area, geometries, rows, hits, edges, parts, attachments, rim_m, locks, costs, poll):
    """Bounded multi-source search. Only measured edges can certify a connection."""
    import shapely as sh
    if len(parts)<2 or len(attachments)<2:
        return [],False
    component={s:i for i,group in enumerate(parts) for s in group}
    if len({component[s] for values in attachments.values() for s in values})<2:
        return [],False
    # Build only the portion of the graph reached from an existing component.
    # Retain measured links even when a footprint is unavailable.
    neighbours=defaultdict(set)
    for a,b in edges:
        if a in rows and b in rows and a not in component and b not in component:
            neighbours[a].add(b)
            neighbours[b].add(a)
    unselected=sorted(geometries.keys()-component.keys())
    tree=sh.STRtree([geometries[k] for k in unselected])
    queue,visited,found=[],{},{}
    limited=False
    comparisons=0
    def offer(path,required,missing):
        subset=path[1:]
        new=[k for k in subset if k not in locks and not hits[k]["available"]]
        priority=(missing,len(new),len(subset),sum(costs.get(k) or float("inf") for k in new),required,path)
        heappush(queue,priority)
    for scene,links in attachments.items():
        for selected,d in links.items():
            offer((selected,scene),d,int(tuple(sorted((selected,scene))) not in edges))
    while queue:
        missing,_,_,_,required,path=heappop(queue)
        scene=path[-1]
        if scene in visited:
            continue
        visited[scene]=path,required,missing
        if len(visited)%64==0:
            poll()
        links=dict.fromkeys(neighbours[scene],0.)
        if scene in geometries and comparisons<30000:
            footprint=geometries[scene]
            for idx in tree.query(footprint):
                k=unselected[idx]
                if k==scene or k in links:
                    continue
                if comparisons>=30000:
                    limited=True
                    break
                comparisons+=1
                if comparisons%256==0:
                    poll()
                overlap=footprint.intersection(geometries[k])
                if overlap.area>0 and (d:=overlap.distance(area))<=rim_m:
                    links[k]=round(d,2)
        elif scene in geometries:
            limited=True
        for k,dist in sorted(links.items()):
            required_m=max(required,dist)
            missing_links=missing+int(k not in neighbours[scene])
            if k not in visited:
                if len(path)<9:
                    offer(path+(k,),required_m,missing_links)
                else:
                    limited=True
                continue
            reverse,other_distance,other_missing=visited[k]
            if component[reverse[0]]==component[path[0]]:
                continue
            route=path+reverse[::-1]
            route=min(route,route[::-1])
            scenes=route[1:-1]
            if len(scenes)>8:
                limited=True
                continue
            new=[s for s in scenes if not hits[s]["available"]]
            size=None if any(costs.get(s) is None for s in new) else sum(costs[s] for s in new)
            found[route]=dict(path=list(route),scenes=list(scenes),ids=[rows[s]["id"] for s in scenes],
                              confirmed=not (missing_links or other_missing),unverified=missing_links+other_missing,
                              downloads=len(new),bytes=size,required_m=max(required_m,other_distance),
                              locked=all(s in locks for s in scenes))
    ranked=sorted(found.values(),key=lambda c:(not c["locked"],not c["confirmed"],c["downloads"],
                    len(c["scenes"]),c["unverified"],c["required_m"],c["path"]))
    # Keep routes to different subnets before filling the shortlist with
    # variants of one link. Dense overlap at one rim must not hide another.
    first={}
    for item in ranked:
        endpoints=tuple(sorted(component[v] for v in (item["path"][0],item["path"][-1])))
        first.setdefault(endpoints,item)
    keep=list(first.values())[:max(16,min(len(parts)-1,64))]
    if len(keep)<16:
        keep.extend(item for item in ranked[:16] if item not in keep)
        keep=keep[:16]
    return keep,limited or len(ranked)>len(keep)


def recommend(analysis,chosen,anchors,existing,sizes,budget):
    """Compatibility wrapper for callers that need only the added scene IDs."""
    return connect(analysis,chosen,anchors,existing,sizes,budget)["recommended"]


def _portfolios(variants,terminals,observed,existing,sizes,budget,capacity,poll):
    """Check small competing route sets before a cheap first edge consumes
    the budget for the only route capable of reaching a remote component.
    """
    if budget is None or not 1<len(variants)<=8 or len(terminals)>64 or len(observed)>128:
        return set(),0
    all_scenes={s for _,scenes,_,_ in variants for s in scenes}
    if sum(sizes.get(s) or float("inf") for s in (all_scenes|terminals)-existing)<=budget:
        return set(),0
    winner=set()
    best=None
    count=0
    for size in range(1,len(variants)+1):
        for indices in combinations(range(len(variants)),size):
            count+=1
            if not count%32:
                poll()
            included=terminals.union(*(variants[i][1] for i in indices))
            if capacity is not None and len(included-terminals)>capacity:
                continue
            missing=included-existing
            amount=sum(sizes.get(s) or float("inf") for s in missing)
            if amount>budget:
                continue
            links={edge for i in indices for edge in variants[i][2]}
            estimated=topology(included,links|observed.keys())
            measured=topology(included,observed)
            rank=(estimated["count"],sum(bool(terminals.intersection(g)) for g in measured["components"]),
                  len(missing),amount,len(links-observed.keys()),len(included),size)
            if best is None or rank<best:
                winner,best=set(indices),rank
    return winner,count


def connect(analysis,chosen,anchors,existing,sizes,budget,*,poll=lambda:None,capacity=None):
    """Join subnetworks using whole routes and a single ledger for shared inputs.

    Only the frozen measurements can change the surveyed graph. A second
    graph assumes the requested matches succeed and measures the remaining
    work. Newly proposed, isolated vertices are never evidence of a tie.
    """
    terminals=set(chosen)|set(anchors)
    observed={(a,b):n for a,b,n in analysis.get("measured_pairs",())}
    base=topology(terminals,observed)
    variants=[]
    for a,b,d in analysis.get("direct",()):
        variants.append(("direct",[],[(a,b)],d))
    for item in analysis["possibilities"]:
        if item["components"]>=2 or item.get("bypass"):
            s=item["scene"]
            variants.append(("bypass" if item.get("bypass") else "bridge",[s],
                             [tuple(sorted((s,t))) for t in item["links"]],item["required_m"]))
    for chain in analysis.get("chains",()):
        path=chain["path"]
        variants.append(("chain",chain["scenes"],[tuple(sorted(pair)) for pair in zip(path,path[1:])],
                         chain["required_m"]))

    def cost(missing):
        unknown=sum(not sizes.get(s) for s in missing)
        return len(missing),unknown,sum(sizes.get(s) or 0 for s in missing)
    include=set(terminals)
    routes=[]
    recommended=[]
    expected=base
    planned=set()
    limited=False
    blocked=set()
    checks=0
    preferred,compared=(_portfolios(variants,terminals,observed,existing,sizes,budget,capacity,poll)
                        if base["count"]>1 else (set(),0))
    while variants:
        poll()
        membership={s:i for i,group in enumerate(expected["components"]) for s in group}
        best=None
        choice=None
        blocked.clear()
        _,unknown,spent=cost(include-existing)
        for index,(kind,scenes,links,required) in enumerate(variants):
            checks+=1
            if not checks%512:
                poll()
            if checks>250000:
                limited=True
                break
            # A path, including a star-shaped single bridge, is internally
            # connected. Reuse an earlier middle vertex as an endpoint too.
            groups={membership[s] for link in links for s in link if s in membership}
            gain=len(groups)-1
            bypass=kind=="bypass" and base["count"]==1 and not routes
            if gain<=0 and not bypass:
                continue
            additional=set(scenes)-include
            downloads,missing,amount=cost(additional-existing)
            if capacity is not None and len(recommended)+len(additional)>capacity:
                blocked.add("capacity")
                continue
            if budget is not None and (unknown or missing or spent+amount>budget):
                blocked.add("unknown_size" if unknown or missing else "budget")
                continue
            pending=len(set(links)-observed.keys()-planned)
            support=sum(observed.get(edge,0) for edge in links)
            # Prefer a surveyed route to an overlap-only shortcut. With a
            # finite budget, compare useful joins per additional byte first.
            unit=max(1,gain)
            rank=(index not in preferred,bool(pending),bool(downloads),amount/unit if budget is not None else downloads/unit,
                  pending/unit,len(additional)/unit,-gain,downloads,missing,amount,-support,required,scenes,links)
            if best is None or rank<best:
                best=rank
                choice=kind,scenes,links,required,downloads,missing,amount
        if not choice or limited:
            break
        kind,scenes,links,required,downloads,missing,amount=choice
        added=[s for s in scenes if s not in include]
        recommended.extend(added)
        include.update(added)
        before=expected["count"]
        planned.update(links)
        expected=topology(include,planned|observed.keys())
        routes.append(dict(kind=kind,scenes=scenes,added=added,required_m=required,
                           links=[[a,b,observed.get((a,b))] for a,b in links],
                           before=before,after=expected["count"],downloads=downloads,
                           bytes=amount,unknown_sizes=missing))
        if expected["count"]<=1:
            blocked.clear()
            break
    measured=topology(include,observed)
    actual=sum(bool(terminals.intersection(group)) for group in measured["components"])
    downloads,unknown,amount=cost(include-existing)
    return dict(recommended=recommended,with_controls=measured,
                connection=dict(routes=routes,before=base["count"],measured=actual,compared=compared,
                                predicted=expected,remaining=max(0,expected["count"]-1),
                                pending=len(planned-observed.keys()),blocked=sorted(blocked),
                                limited=limited or bool(analysis.get("chains_limited") or analysis.get("direct_limited")),
                                required_m=max((p["required_m"] for p in routes),default=0),
                                downloads=downloads,bytes=amount,unknown_sizes=unknown))


def footprints(grid,outlines,ready,poll):
    """Complete the optional geometry index in place on this search's grid."""
    import shapely as sh
    for i,(scene,outline) in enumerate(outlines):
        if i%64==0:
            poll()
        try:
            if outline and scene not in ready:
                ready[scene]=projected(outline,grid.forward)
        except (ValueError,TypeError,sh.errors.GEOSException):
            pass
    return ready


def propose(grid,rows,selected,hits,edges,rim_m,*,locks=(),costs=None,poll=lambda:None,geometries=None,automatic=False):
    import shapely as sh
    measured=topology(selected,edges)
    report=dict(measured=measured,possibilities=[],chains=[],rim_m=rim_m,
                measured_pairs=[[a,b,n] for (a,b),n in sorted(edges.items())])
    # An already paid anchor is a required terminal, even when it contributes
    # zero core pixels and has no direct link to the primary observations.
    if automatic and locks:
        selected=set(selected)|set(locks)
    if len(selected)<2 or not automatic and len(selected)==len(rows):
        return report
    base=topology(selected,edges) if automatic and locks else measured
    components=base["components"]
    membership={v:i for i,g in enumerate(components) for v in g}
    bypasses=_bypasses(base,edges)
    if geometries is None:
        outlines=((k,(compact(r) or {}).get("footprint")) for k,r in rows.items())
        geometries=footprints(grid,outlines,{},poll)
    chosen=sorted(k for k in selected if k in geometries)
    tree=sh.STRtree([geometries[k] for k in chosen])
    if automatic and len(components)>1:
        # Existing main/anchor images may already overlap. Keep the nearest
        # direct contact per pair of components as a free *unverified* option.
        direct={}
        checks=0
        for i,scene in enumerate(chosen):
            for j in sorted(tree.query(geometries[scene])):
                if j<=i:
                    continue
                other=chosen[j]
                if membership[scene]==membership[other]:
                    continue
                checks+=1
                if not checks%256:
                    poll()
                if checks>30000:
                    report["direct_limited"]=True
                    break
                overlap=geometries[scene].intersection(geometries[other])
                if overlap.area>0 and (d:=overlap.distance(grid.area))<=rim_m:
                    group=tuple(sorted((membership[scene],membership[other])))
                    option=(round(d,2),scene,other)
                    if group not in direct or option<direct[group]:
                        direct[group]=option
            if checks>30000:
                break
        report["direct"]=[[a,b,d] for d,a,b in sorted(direct.values())]
    suggestions=[]
    attachments={}
    by_selected=defaultdict(set)
    selected_set=set(selected)
    for a,b in edges:
        if a in selected_set:
            by_selected[b].add(a)
        if b in selected_set:
            by_selected[a].add(b)
    for idx,scene in enumerate(rows):
        if idx%100==0:
            poll()
        if scene in selected_set:
            continue
        evidence=by_selected[scene]
        links=dict.fromkeys(evidence,0)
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
        if links:
            attachments[scene]=links
        nearest,required=compact_anchors(components,links,evidence,membership=membership)
        joined=len(nearest)
        if not nearest:
            continue
        bypass=None
        if joined==1:
            # Two contacts on the same side of a cut are not a detour.
            def rank(edge):
                item=bypasses[edge]
                return (not evidence.issuperset(edge),-len(item["cuts"]),-len(item["edges"]),
                        max(links[k] for k in edge),edge)
            edge=min((e for e in combinations(sorted(links),2) if e in bypasses),key=rank,default=None)
            if edge:
                bypass=bypasses[edge]
                nearest=list(edge)
                required=max(links[k] for k in edge)
            elif scene not in locks:
                continue
        available=hits[scene]["available"]
        suggestions.append(dict(scene=scene,id=rows[scene]["id"],links=nearest,components=joined,bypass=bypass,
            measured_links=sorted(evidence),confirmed=evidence.issuperset(nearest),
            required_m=required,local=available,bytes=0 if available else (costs or {}).get(scene),locked=scene in locks))
    suggestions.sort(key=lambda r:(not r["locked"],r["components"]<2,not r["confirmed"],-r["components"],not r["local"],r["required_m"],
                                    r["bytes"] or float("inf"),r["scene"]))
    chains,limited=_chains(grid.area,geometries,rows,hits,edges,components,attachments,rim_m,locks,costs or {},poll)
    return dict(report,possibilities=suggestions,chains=chains,chains_limited=limited)
