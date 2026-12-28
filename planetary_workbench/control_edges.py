"""Plan a reproducible, sparse set of image links without cropping to the AOI."""
from collections import defaultdict, Counter
from itertools import combinations
import json
import math
from pathlib import Path
import subprocess
import tempfile

from . import coverage_grid, effective_coverage, stereo_pairs
from .auditstate import atomic_json, fingerprint
from .dependencies import child_environment
from .domain import ValidationError
from .selection_bridges import topology

MAX_EDGES = 768
MAX_ROWS = 480_000
MAX_SINGLE = 6000


def rules(value, size):
    if not isinstance(value, dict) or set(value)-{"mode","links","neighbors"}:
        raise ValidationError("像对规划参数无效")
    opts = {"mode":"auto","links":[],"neighbors":6,**value}
    if opts["mode"] not in ("auto","bypass","overlap","manual","all"):
        raise ValidationError("请选择重叠优先、自动绕行、仅共区、手动或全部组合")
    if type(opts["neighbors"]) is not int or not 1 <= opts["neighbors"] <= 32:
        raise ValidationError("每景优先邻景数应为 1–32")
    links = opts["links"]
    if not isinstance(links,list) or len(links)>MAX_EDGES:
        raise ValidationError(f"手动像对最多 {MAX_EDGES} 条")
    direct = set()
    for row in links:
        if (not isinstance(row,list) or len(row)!=2 or row[0]==row[1]
                or any(type(i) is not int or not 0<=i<size for i in row)):
            raise ValidationError("每条手动连接应指定本次输入中两景不同的影像")
        direct.add(tuple(sorted(row)))
    if opts["mode"]=="manual" and not direct:
        raise ValidationError("手动模式请先指定至少一条连接")
    if opts["mode"]=="all" and math.comb(size,2)>MAX_EDGES:
        raise ValidationError(f"全部组合超过 {MAX_EDGES} 对，请选重叠优先或手动像对")
    return dict(opts, links=[list(k) for k in sorted(direct)])


def _map_outlines(refs, prefix):
    """One isolated GDAL header pass. An unverified frame remains unknown."""
    candidates = {}
    for i,ref in enumerate(refs):
        path=Path(ref["path"])
        if path.suffix.lower() in (".tif",".tiff",".cub"):
            with path.open("rb") as f:
                head=f.read(40)
            if head.startswith((b"II",b"MM")) or b"IsisCube" in head:
                candidates[i]=str(path)
    if not candidates:
        return {}
    from .shapefiles import validate_crs
    try:
        from pyproj import CRS,Transformer
    except ImportError:
        return {}
    with tempfile.TemporaryDirectory(prefix="control-headers-") as tmp:
        env=child_environment(prefix)
        env.update(HOME=tmp,TMPDIR=tmp,GDAL_PAM_ENABLED="NO",PROJ_NETWORK="OFF",GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR")
        atomic_json(Path(tmp)/"request.json",dict(headers=candidates))
        try:
            run=subprocess.run([str(Path(prefix)/"bin/python"),"-I","-B",str(Path(__file__).with_name("control_match.py"))],
                               cwd=tmp,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                               env=env,timeout=30)
            path=Path(tmp)/"headers.json"
            if run.returncode or path.stat().st_size>4*1024**2:
                return {}
            records=json.loads(path.read_text())
        except (OSError,ValueError,subprocess.TimeoutExpired):
            return {}
    result={}
    for i,record in records.items():
        try:
            _,crs=validate_crs(record["wkt"].encode(),CRS)
            proj=Transformer.from_crs(crs,stereo_pairs.GEO,always_xy=True)
            gt=record["gt"]
            w,h=record["size"]
            ring=[]
            corners=[(0,0),(w,0),(w,h),(0,h),(0,0)]
            for (x,y),(u,v) in zip(corners,corners[1:]):
                for j in range(16):
                    a,b=x+(u-x)*j/16,y+(v-y)*j/16
                    lon,lat=proj.transform(gt[0]+gt[1]*a+gt[2]*b,gt[3]+gt[4]*a+gt[5]*b)
                    if not (math.isfinite(lon) and -90<=lat<=90):
                        raise ValueError()
                    ring.append([(lon+180)%360-180,lat])
            result[int(i)]=dict(type="Polygon",coordinates=[ring+[ring[0]]])
        except (ValueError,ValidationError,TypeError,KeyError,RuntimeError):
            continue
    return result


def evidence(service,task,refs,prefix):
    pending=defaultdict(list)
    shapes=_map_outlines(refs,prefix)
    origins={k:"grid" for k in shapes}
    by_id={ref["id"]:i for i,ref in enumerate(refs)}
    scenes={}
    for i,ref in enumerate(refs):
        m=ref["metadata"]
        if i not in shapes and m.get("footprint"):
            shapes[i]=m["footprint"]
            origins[i]="local"
        row=dict(ref,**{k:m.get(k) for k in ("product_id","observed_at","target","instrument")},
                 conflicts=bool(m.get("label_conflicts")))
        if row["product_id"] and not m.get("label_metadata",{}).get("alpha_window") and (scene:=stereo_pairs.local_scene(row)):
            scenes[i]=scene
            if i not in shapes:
                pending[scene].append(row)
    if pending:
        for row in stereo_pairs.supplement_outlines(service.searches,task["id"],None,pending,len(refs)):
            i=by_id[row["id"]]
            shapes[i]=row["metadata"]["footprint"]
            origins[i]="search"
    key=effective_coverage.active_key(service.searches,task["id"],task.get("region"))
    masks=effective_coverage.read(service.searches,task["id"],key,masks=True,ids=set(scenes.values()),
                                  mask_fields=("texture",))
    textures={i:masks[k]["texture"] for i,k in scenes.items() if masks.get(k,{}).get("texture") is not None}
    return shapes,origins,textures


def _project(shapes):
    if not shapes:
        return {},{}
    try:
        np,sh,Transformer,shape,_=stereo_pairs.dependencies()
    except ValidationError:
        return {},{}
    from .production_grid import RADIUS
    forward=None
    valid={}
    for i,outline in sorted(shapes.items()):
        try:
            if forward is None:
                xy=sh.get_coordinates(shape(outline))
                if not len(xy):
                    continue
                lon,lat=xy[0]
                forward=Transformer.from_crs(stereo_pairs.GEO,
                    f"+proj=laea +lat_0={lat} +lon_0={lon} +R={RADIUS} +units=m",always_xy=True)
            valid[i]=stereo_pairs.projected(outline,forward)
        except (ValueError,KeyError,IndexError,TypeError,ValidationError,RuntimeError,sh.errors.ShapelyError):
            continue
    if not valid:
        return valid,{}
    keys=list(valid)
    geometries=list(valid.values())
    tree=sh.STRtree(geometries)
    overlap={}
    for a,geom in valid.items():
        for k in tree.query(geom):
            b=keys[k]
            if a>=b:
                continue
            try:
                common=geom.intersection(valid[b]).area
                if common>0:
                    overlap[a,b]=min(1,common/min(geom.area,valid[b].area))
            except sh.errors.ShapelyError:
                overlap[a,b]=None
    return valid,overlap


def _priorities(group,by_key,limit):
    """Reserve supported cross-instrument links, preserving the best local edge."""
    ranked=sorted(group)
    if limit<2 or len(group)<=limit:
        return ranked
    # Keep the strongest edge overall. In addition, avoid using up a local
    # quota on a single instrument when other fitting texture is available.
    supported=[item for item in ranked if by_key[item[-2:]].get("nearby")]
    if not supported:
        return ranked
    keep=[ranked[0]]
    for cross,quota in ((False,1),(True,1 if limit<5 else 2)):
        choices=[item for item in supported if by_key[item[-2:]].get("cross") is cross]
        for item in choices[:quota]:
            if item not in keep and len(keep)<limit:
                keep.append(item)
    return keep+[item for item in ranked if item not in keep]


def _bypass(size, chosen, scores, pairs, capacity, guided, eligible):
    """Augment the evidence-backed subgraph without inferring any measured edge.

    Treat an unlocated fallback or a manual request with no supporting data
    as an attempt only. Otherwise it could hide a real cut.
    """
    from .control_reinforce import augment
    vertices = set(range(size))
    def supported(p):
        if eligible is not None and (p["left"],p["right"]) not in eligible:
            return False
        if guided:
            # common_samples includes the held-out mask. Never use it here.
            return p["common_texture"] or p["nearby"]
        return p["common_texture"] or p["overlap"]

    links = {k for k in chosen if supported(pairs[k])}
    before = topology(vertices, links)
    available = [score[-2:] for score in scores
                 if score[-2:] not in chosen and supported(pairs[score[-2:]])]
    extra = augment(vertices, links, available, capacity)
    links.update(extra)
    chosen.update(extra)
    for edge in extra:
        pairs[edge]["bypass"] = True
    return dict(before=before, after=topology(vertices, links),
                added=len(extra), capacity=capacity)


def schedule(size, options, shapes, origins=None, textures=None, *, support=None, sensors=None,
             edge_limit=MAX_EDGES, eligible=None):
    """Prefer measured texture and overlap, keep a forest before thinning.

    Core-only texture is for ranking. In particular, a zero core intersection
    must not veto a connection along a crater rim outside the study polygon.
    """
    opts=rules(options,size)
    direct={tuple(p) for p in opts["links"]}
    origins=origins or {}
    textures=textures or {}
    valid,overlap=_project(shapes)
    candidates=[]
    pool=defaultdict(list)
    mode=opts["mode"]
    for a,b in combinations(range(size),2):
        f=overlap.get((a,b),0 if a in valid and b in valid else None)
        common=(textures[a]&textures[b]).bit_count() if a in textures and b in textures else None
        requested=(a,b) in direct
        reason=("manual" if requested else "all" if mode=="all" else "not_requested" if mode=="manual"
                else "texture" if common else "disjoint" if f==0 else "overlap" if f else "unknown")
        edge=dict(left=a,right=b,reason=reason,overlap=None if f is None else round(f*100,4),
                  common_texture=common,planned=requested or mode=="all")
        candidates.append(edge)
        if support is not None:
            evidence=support[a,b]
            cross=sensors[a]!=sensors[b] if sensors[a] and sensors[b] else None
            t,n,k=evidence["texture"],evidence["nearby"],evidence["interior"]
            edge.update(cross=cross,common_texture=t,nearby=n,
                        common_interior=k,common_samples=evidence["samples"])
            if requested or mode in ("manual","all"):
                continue
            edge["reason"]="texture" if t else "nearby" if n else "interior" if k else "unknown"
            if mode=="overlap":
                # As before, this explicit mode means *all* sampled overlaps.
                # Keep the number visible even when larger than the run limit.
                edge["planned"]=bool(evidence["samples"])
                continue
            # Footprint coverage on the full image is display-only in auto
            # mode. Neither holdout intensity nor its mask influences ranking.
            score=(0 if t else 1 if n else 2 if k else 3,-t,-n,-k,min(b-a,size-b+a),a,b)
            pool[a].append(score)
            pool[b].append(score)
            continue
        if requested or mode in ("manual","all") or reason=="disjoint" or reason=="unknown" and mode=="overlap":
            continue
        score=(0 if common else 1 if f else 2,-(common or 0),-(f or 0),min(b-a,size-b+a),a,b)
        pool[a].append(score)
        pool[b].append(score)
    by_key={(p["left"],p["right"]):p for p in candidates}
    chosen={k for k,p in by_key.items() if p["planned"]}
    if len(chosen)>MAX_EDGES:
        raise ValidationError(f"共同采样区与手动指定合计 {len(chosen)} 对，超过 {MAX_EDGES} 对，请改为重叠优先或手动指定")
    bypass = {}
    if mode in ("auto","overlap","bypass"):
        # A spanning forest avoids losing the only measured overlap to a local quota.
        parent=list(range(size))
        def root(i):
            while parent[i]!=i:
                parent[i]=parent[parent[i]]
                i=parent[i]
            return i
        for a,b in sorted(chosen):
            parent[root(a)]=root(b)
        scored=sorted({e for group in pool.values() for e in group})
        for score in scored:
            a,b=score[-2:]
            if root(a)!=root(b) and len(chosen)<MAX_EDGES:
                parent[root(a)]=root(b)
                chosen.add((a,b))
        # Symmetric local choices, round-robin priority across images.
        limit=size if size<=12 and options.get("neighbors") is None else opts["neighbors"]
        ranked=[_priorities(g,by_key,limit) if support is not None else sorted(g)
                for _,g in sorted(pool.items())]
        for rank in range(limit):
            for group in ranked:
                if rank<len(group) and len(chosen)<MAX_EDGES:
                    chosen.add(group[rank][-2:])
        if mode == "bypass":
            capacity = max(0, min(size, min(edge_limit, MAX_EDGES)-len(chosen)))
            bypass["bypass"] = _bypass(size, chosen, scored, by_key, capacity, support is not None, eligible)
        for edge in chosen:
            by_key[edge]["planned"]=True
    detail=topology(range(size),chosen)
    totals=Counter(p["reason"] for p in candidates if p["planned"])
    return dict(schema=2,mode=mode,neighbors=opts["neighbors"],count=len(chosen),total=len(candidates),
                pairs=candidates,statistics=dict(totals),possible=detail,
                unlocated=[i for i in range(size) if i not in valid],
                frames=[dict(origin=origins.get(i,"local") if i in valid else "unknown",
                             footprint_sha256=fingerprint(shapes[i]) if i in valid else None) for i in range(size)],
                max_matches=min(MAX_SINGLE,MAX_ROWS//max(1,len(chosen))), **bypass)


def planned(schedule):
    return [[p["left"],p["right"]] for p in schedule["pairs"] if p["planned"]]

