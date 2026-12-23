"""Local crater nominations. No point from this module is an image measurement.

Adapted from the user's core.choose/match, baseline_common.fit_matrix,
graph_candidates and match_graph.triangles. Inputs are in detector **edge**
coordinates on a verified common orthographic grid. No camera is opened here.
"""
from collections import Counter, defaultdict
from itertools import combinations, product
import math
from statistics import median


def subtract(a,b):
    return a[0]-b[0],a[1]-b[1]


def cell(xy,width):
    return tuple(math.floor(v/width) for v in xy)


def choose(rows,options):
    """Rank only inside one spatial role. Redistribute unused capacity by rounds."""
    cells=defaultdict(list)
    ordered=sorted(rows,key=lambda r:-r["score"])
    for r in ordered:
        cells[cell(r["xy"],options["cell"])].append(r)
    if options["allocation"]=="cap":
        selected={r["id"] for group in cells.values() for r in group[:options["cap"]]}
        return [r for r in ordered if r["id"] in selected]
    # Reserve a slot for each nonempty cell before a dense patch can take a
    # second slot. Keep a per-window limit, never truncate an entire strip.
    keep=[]
    budget=len(cells)*options["cap"]
    for k in range(max(map(len,cells.values()),default=0)):
        batch=sorted((v[k] for v in cells.values() if len(v)>k),key=lambda r:-r["score"])
        keep.extend(batch[:budget-len(keep)])
        if len(keep)==budget:
            break
    return keep


def distinct(edges):
    left,right=set(),set()
    picked=[]
    for error,i,j in sorted(edges):
        if i not in left and j not in right:
            picked.append((i,j))
            left.add(i)
            right.add(j)
    return picked


def _fit(deltas,candidates,gate,minimum):
    if len(candidates)<minimum:
        return None
    # Each displacement votes for a translation. Look up neighbouring bins
    # so a true peak spanning a bin boundary is not split in two.
    bins=defaultdict(list)
    for p in candidates:
        bins[cell(deltas[p],gate)].append(p)
    if len(candidates)<=800:
        hypotheses=[deltas[p] for p in candidates]
    else:
        # Very dense windows use one robust proposal per occupied bin.
        hypotheses=[tuple(median(v) for v in zip(*(deltas[p] for p in pairs))) for pairs in bins.values()]
    best=None
    for shift in hypotheses:
        x,y=cell(shift,gate)
        near=[p for i in range(x-1,x+2) for j in range(y-1,y+2)
              for p in bins.get((i,j),()) if math.dist(deltas[p],shift)<=gate]
        if len(near)<minimum or best and len(near)<best[0][0]:
            continue
        picked=distinct((math.dist(shift,deltas[p]),*p) for p in near)
        if len(picked)<minimum:
            continue
        score=len(picked),-median(math.dist(shift,deltas[p]) for p in picked)
        if not best or score>best[0]:
            best=score,picked
    if not best:
        return None
    return tuple(median(v) for v in zip(*(deltas[p] for p in best[1])))


def _triangles(points,opts):
    """Nearest-neighbour triangles canonically oriented by opposite side."""
    seen=set()
    for i,p in enumerate(points):
        near=sorted((j for j in range(len(points)) if j!=i),key=lambda j:math.dist(p,points[j]))
        for j,k in combinations(near[:opts["neighbors"]],2):
            key=tuple(sorted((i,j,k)))
            if key in seen:
                continue
            seen.add(key)
            sides=sorted((math.dist(points[a],points[b]),v)
                         for a,b,v in ((i,j,k),(j,k,i),(k,i,j)))
            (lo,u),(mid,v),(hi,w)=sides
            if lo<opts["min_side"] or hi>opts["max_side"] or lo<.25*hi:
                continue
            ax,ay=subtract(points[v],points[u])
            bx,by=subtract(points[w],points[u])
            cross=ax*by-ay*bx
            if abs(cross)<.08*hi*hi:
                continue
            center=tuple(sum(v)/3 for v in zip(points[i],points[j],points[k]))
            yield (u,v,w),(lo/hi,mid/hi),hi,cross>0,center


def _graph(left,right,pool,opts):
    """Keep compatible vertices of shape-similar, co-located triangles."""
    scale=opts["shape"]
    shift=opts["search"]
    index=defaultdict(list)
    for ids,desc,size,hand,center in _triangles(left,opts):
        index[cell(desc,scale),hand].append((ids,desc,size,center))
    votes=Counter()
    for ir,dr,sr,hand,cr in _triangles(right,opts):
        x,y=cell(dr,scale)
        matches=[]
        for i,j in product(range(x-1,x+2),range(y-1,y+2)):
            for il,dl,sl,cl in index.get(((i,j),hand),()):
                if not .85<sl/sr<1.18:
                    continue
                diff=math.dist(dl,dr)
                delta=math.dist(cl,cr)
                if diff<=scale and delta<=shift:
                    matches.append((math.hypot(diff/scale,delta/shift),il,subtract(cl,cr)))
        for _,il,offset in sorted(matches)[:20]:
            links=list(zip(il,ir))
            if all(p in pool and math.dist(pool[p],offset)<=opts["distortion"] for p in links):
                votes.update(links)
    return [p for p,n in votes.most_common()]


def _tied(rows):
    """Find endpoints with indistinguishable best choices within a role.

    A point ID or file order is not a geometric tie-break. Discard the
    ambiguous endpoint, including any lower-ranked substitute for it.
    """
    winners=[{},{}]
    rejected=[set(),set()]
    for key,rank,error in rows:
        for idx,k in enumerate(key):
            best=winners[idx].get(k)
            if best and rank==best[0] and math.isclose(error,best[1],rel_tol=1.e-9,abs_tol=1.e-6):
                rejected[idx].add(k)
            elif not best or (-rank,error)<(-best[0],best[1]):
                winners[idx][k]=(rank,error)
                rejected[idx].discard(k)
    return rejected


def match(left,right,opts):
    """Two independent nomination routes, common robust refit, no automatic acceptance."""
    a=[r["xy"] for r in left]
    b=[r["xy"] for r in right]
    shift=opts["search"]
    gate=opts["gate"]
    minimum=opts["minimum"]
    pool={(i,j):subtract(p,q) for j,q in enumerate(b) for i,p in enumerate(a)
          if math.dist(p,q)<=shift+max(opts["distortion"],gate)
          and 1/opts["ratio"]<left[i]["diameter"]/right[j]["diameter"]<opts["ratio"]}
    def picked(offset):
        return distinct((math.dist(offset,delta),i,j) for (i,j),delta in pool.items()
                        if math.dist(offset,delta)<=gate)
    def run(kind):
        if min(len(a),len(b))<minimum:
            return dict(status="insufficient",pairs=[],proposals=0)
        if kind=="graph":
            links=_graph(a,b,pool,opts)
        else:
            links=[p for p,d in pool.items() if math.hypot(*d)<=shift]
            vote=_fit(pool,links,gate,minimum)
            links=picked(vote) if vote and math.hypot(*vote)<=shift else []
        total=len(links)
        for k in range(3):
            offset=_fit(pool,links,gate,minimum)
            if offset is None or math.hypot(*offset)>shift:
                return dict(status="no_model",pairs=[],proposals=total)
            if k!=2:
                links=picked(offset)
        ties=_tied((key,1,math.dist(delta,offset)) for key,delta in pool.items()
                   if math.dist(delta,offset)<=gate)
        ambiguous=sum(map(len,ties))
        rows=[]
        for i,j in links:
            if i in ties[0] or j in ties[1]:
                continue
            error=math.dist(pool[i,j],offset)
            if error<=gate:
                rows.append(dict(ids=[left[i]["id"],right[j]["id"]],error_px=error,
                                 a=a[i],b=b[j],diameters=[left[i]["diameter"],right[j]["diameter"]]))
                if "transfer" in left[i] or "transfer" in right[j]:
                    rows[-1]["transfer"]=[left[i].get("transfer"),right[j].get("transfer")]
        if len(rows)<minimum:
            return dict(status="weak",pairs=[],proposals=total,ambiguous=ambiguous)
        return dict(status="nominated",pairs=rows,proposals=total,offset_px=offset,ambiguous=ambiguous)
    return {k:run(k) for k in opts["methods"]}


def nominate(left,right,opts):
    """Overlapping local windows. Deduplicate by detection IDs, not by position."""
    width=max(opts["cell"]*2,2*opts["search"])
    # No full-strip top-k. Neighbourhoods bound both the search cost and bias
    # from non-rigid long-strip deformation. Each left crater has one owner.
    def split(rows):
        bins=defaultdict(list)
        for r in rows:
            bins[cell(r["xy"],width)].append(r)
        return bins
    sides=[split(choose(rows,opts)) for rows in (left,right)]
    counts=Counter()
    unique={}
    for x,y in sorted(sides[0]):
        halo=opts["search"]
        windows=[]
        for bins in sides:
            group=[r for i,j in product(range(x-1,x+2),range(y-1,y+2))
                   for r in bins.get((i,j),()) if -halo<=r["xy"][0]-x*width<width+halo
                   and -halo<=r["xy"][1]-y*width<width+halo]
            if len(group)>opts["window_limit"]:
                counts["oversized"]+=1
                group=choose(group,dict(opts,cell=max(1,(width+2*halo)//5),cap=6,allocation="balance"))
                group=group[:opts["window_limit"]]
            windows.append(group)
        results=match(*windows,opts)
        for method,data in results.items():
            counts[method+"_"+data["status"]]+=1
            if data.get("ambiguous"):
                counts["ties"]+=data["ambiguous"]
            for item in data["pairs"]:
                if cell(item["a"],width)!=(x,y):
                    continue
                entry=unique.setdefault(tuple(item["ids"]),dict(item,methods=[]))
                entry["methods"].append(method)
                entry["error_px"]=min(entry["error_px"],item["error_px"])
    used=[set(),set()]
    ties=_tied((k,len(v["methods"]),v["error_px"]) for k,v in unique.items())
    rows=[]
    for item in sorted(unique.values(),key=lambda e:(-len(e["methods"]),e["error_px"],e["ids"])):
        if any(k in side for k,side in zip(item["ids"],ties)):
            counts["ties"]+=1
            continue
        if any(k in side for k,side in zip(item["ids"],used)):
            counts["ambiguous"]+=1
            continue
        for side,k in zip(used,item["ids"]):
            side.add(k)
        rows.append(item)
    return rows,dict(counts)

