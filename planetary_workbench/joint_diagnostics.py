"""Image-only relative checks on common reference terrain, kept separate from accuracy claims."""
from collections import Counter,defaultdict
import csv
import math
from statistics import median

from .domain import ValidationError
from .production_grid import RADIUS

METHODS=("before","shift","balanced","adjusted")


def stats(vectors):
    values=sorted(math.hypot(*v) for v in vectors)
    n=len(values)
    if not n:
        return dict(n=0)
    def q(frac):
        k=frac*(n-1)
        i=math.floor(k)
        return values[i]+(k-i)*(values[min(i+1,n-1)]-values[i])
    return dict(n=n,rmse=math.sqrt(math.fsum(v*v for v in values)/n),median=q(.5),p90=q(.9),p95=q(.95),
                maximum=values[-1],bias=[math.fsum(c)/n for c in zip(*vectors)])


def translation(rows,ids,anchor,huber_m):
    """HNP refit.py's anchored IRLS graph Laplacian, generalized to each component."""
    index={v:j for j,v in enumerate(i for i in ids if i!=anchor)}
    n=len(index)
    previous={i:(0.,0.) for i in ids}
    for iteration in range(100):
        mat=[[0.]*(n+2) for _ in index]
        for a,b,(x,y) in rows:
            r=math.hypot(previous[b][0]-previous[a][0]-x,previous[b][1]-previous[a][1]-y)
            w=min(1.,huber_m/max(r,1.e-9)) if iteration else 1.
            for node,other,sign in ((a,b,-1),(b,a,1)):
                if node==anchor:
                    continue
                row=mat[index[node]]
                row[index[node]]+=w
                if other!=anchor:
                    row[index[other]]-=w
                row[-2]+=w*sign*x
                row[-1]+=w*sign*y
        for k in range(n):
            p=max(range(k,n),key=lambda i:abs(mat[i][k]))
            mat[k],mat[p]=mat[p],mat[k]
            pivot=mat[k][k]
            if abs(pivot)<1e-10:
                raise ValidationError("平移基线缺少可用的连接，无法定基准")
            for j in range(k,n+2):
                mat[k][j]/=pivot
            for i,row in enumerate(mat):
                if i!=k and row[k]:
                    factor=row[k]
                    for j in range(k,n+2):
                        row[j]-=factor*mat[k][j]
        current={i:tuple(mat[j][-2:]) for i,j in index.items()}
        current[anchor]=(0.,0.)
        if max(abs(current[i][k]-previous[i][k]) for k in (0,1) for i in ids)<1.e-6:
            return dict(steps=iteration+1,offsets=current)
        previous=current
    raise ValidationError("平移基线未收敛")


def _median(samples):
    return tuple(map(median,zip(*samples)))


def _minus(a,b):
    return a[0]-b[0],a[1]-b[1]


def baseline(group,tracks,projected,huber_m):
    rows=[]
    windows=defaultdict(list)
    pairs=defaultdict(list)
    for k,ids in group["tracks"].items():
        t=tracks[k]
        for a,b in t["edges"]:
            if a in ids and b in ids:
                vector=_minus(projected[k,a],projected[k,b])
                rows.append((a,b,vector))
                windows[a,b,t.get("window") or k].append(vector)
    for (a,b,window),samples in windows.items():
        pairs[a,b].append(_median(samples))
    balanced=[(a,b,_median(v)) for (a,b),v in pairs.items()]
    result={"windows":len(windows),"pairs":len(pairs),"edges":len(rows)}
    for method,observations in (("shift",rows),("balanced",balanced)):
        try:
            result[method]=translation(observations,group["ids"],group["anchor"],huber_m)
        except ValidationError as e:
            result[method]=dict(error=str(e),offsets={})
    return result


def projection(rays,mode="auto"):
    """Spherical oblique or polar stereographic. Derive origin solely from fit rays."""
    if not rays:
        raise ValidationError("没有可确定投影的拟合射线")
    x,y,z=(math.fsum(row[i] for row in rays) for i in (2,3,4))
    lon=math.atan2(y,x)
    lat=math.atan2(z,math.hypot(x,y))
    if mode=="auto":
        mode=("north" if lat>0 else "south") if abs(lat)>math.pi/3 else "local"
    if mode in ("south","north"):
        lon,lat=0,math.pi/2*(1 if mode=="north" else -1)
    cl,sl,cp,sp=math.cos(lon),math.sin(lon),math.cos(lat),math.sin(lat)
    def project(ray):
        x,y,z=ray[2:5]
        r=math.hypot(x,y,z)
        u=x*cl+y*sl
        scale=r+cp*u+sp*z
        if scale<1.5*r or not .95*RADIUS<r<1.05*RADIUS:
            raise ValidationError("观测超出局部投影或月球半径范围，请核对共同地形、投影及分区")
        k=2*RADIUS/scale
        return k*(cl*y-sl*x),k*(cp*z-sp*u)
    return dict(mode=mode,lon=math.degrees(lon),lat=math.degrees(lat),radius=RADIUS),project


def unproject(origin,xy,radius):
    """Inverse of projection() at a supplied radius, including both poles."""
    if (origin["radius"]!=RADIUS or not abs(radius-RADIUS)<25000
            or not math.isfinite(math.hypot(*xy))):
        raise ValidationError("初始化时的月面半径或地图位置无效，请核对形状面和投影")
    lon,lat=map(math.radians,(origin["lon"],origin["lat"]))
    s,c=math.sin(lon),math.cos(lon)
    p,q=math.sin(lat),math.cos(lat)
    x,y=xy[0]/(2*RADIUS),xy[1]/(2*RADIUS)
    a=x*x+y*y
    n=1-a
    w=radius/(1+a)
    return w*((q*n-2*p*y)*c-2*s*x),w*((q*n-2*p*y)*s+2*c*x),w*(p*n+2*q*y)


def shape_seeds(group,raw,projected,projection_info,baseline):
    """Fit-only starting positions from individual, pre-adjustment intersections.

    The existing equal-window edge model places the intersections in
    the anchor frame. No fixed XY, ground observation or new image
    measurements are derived from the resulting starting positions.
    """
    offsets=baseline["balanced"]["offsets"]
    if set(offsets)!=set(group["ids"]):
        raise ValidationError("各景平移对照不完整，无法按形状面初始化。请检查连接边或改用射线交会")
    result={}
    for k,ids in group["tracks"].items():
        xy=_median([tuple(u+v for u,v in zip(projected[k,i],offsets[i])) for i in ids])
        r=median(math.hypot(*raw[k,i][2:5]) for i in ids)
        result[k]=unproject(projection_info,xy,r)
    return result


def check_region(region, *, diagnostics=None):
    if not region:
        return lambda r:"unknown"
    from .coverage_grid import Grid
    # Area buckets only describe where the measured residuals lie. A valid
    # narrow AOI can be too thin for the coverage grid even after a full solve.
    try:
        grid=Grid(region)
    except ValidationError as exc:
        if diagnostics is not None:
            diagnostics["region_issue"]=str(exc)
        return lambda r:"unknown"
    from shapely import intersects_xy
    def classify(row):
        x,y=grid.forward.transform(*row[9:11])
        return "inside" if intersects_xy(grid.area,x,y) else "outside"
    return classify


def _sensor(a,b,cameras):
    s1,s2=(cameras[i]["sensor"] for i in (a,b))
    return s1 if s1==s2 else "cross"


def _group(rows):
    n=len(rows)
    matched=[r for r in rows if all(r.get(key) is not None for key in METHODS)]
    def evaluate(subset):
        return {key:stats([r[key] for r in subset if r.get(key) is not None]) for key in METHODS}
    indices={i for r in rows for i in (r["a"],r["b"])}
    tested=sorted({i for r in rows if r.get("adjusted") is not None for i in (r["a"],r["b"])})
    return dict(total=n,complete=len(matched),scenes=sorted(indices),tested=tested,pairs=len({(r["a"],r["b"]) for r in rows}),
                points=len({r["point"] for r in rows}),all=evaluate(rows),common=evaluate(matched))


def summarize(rows,n):
    """Never pool tune, check or in-sample residuals into a single number."""
    result={}
    for purpose in ("check","tune","fit"):
        selected=[r for r in rows if r["purpose"]==purpose]
        buckets=defaultdict(list)
        for r in selected:
            buckets["all"].append(r)
            buckets[r["sensor"]].append(r)
            buckets[r["zone"]].append(r)
            buckets[r["sensor"]+"_"+r["zone"]].append(r)
        info={k:_group(v) for k,v in buckets.items()}
        by_scene=defaultdict(list)
        for r in selected:
            if r.get("adjusted") is not None:
                by_scene[r["a"]].append(r["adjusted"])
                by_scene[r["b"]].append(tuple(-v for v in r["adjusted"]))
        result[purpose]=dict(groups=info,scene={i:stats(v) for i,v in by_scene.items()},
                             untested=sorted(set(range(n))-set(by_scene)))
    return result


def fit_statistics(measurements):
    """Retain the pooled result and expose per-camera fits, including fixed anchors."""
    retained=[]
    by_scene=defaultdict(list)
    for m in measurements:
        if m["rejected"]:
            continue
        vector=(m["dx"],m["dy"])
        retained.append(vector)
        by_scene[m["index"]].append(vector)
    return dict(fit_residuals_px=stats(retained),
                fit_by_scene_px={str(i):stats(rows) for i,rows in sorted(by_scene.items())})


def _ray_intersection(left,right):
    """Closest points on two forward camera rays in lunar body-fixed metres."""
    def cross(a,b):
        return (a[1]*b[2]-a[2]*b[1],a[2]*b[0]-a[0]*b[2],a[0]*b[1]-a[1]*b[0])

    def dot(a,b):
        return math.fsum(x*y for x,y in zip(a,b))

    origins=[]
    directions=[]
    for ray in (left,right):
        surface,origin=ray[2:5],ray[5:8]
        length=math.dist(surface,origin)
        if not (0<length<math.inf and math.hypot(*origin)>math.hypot(*surface)):
            return None
        origins.append(origin)
        directions.append(tuple((x-c)/length for x,c in zip(surface,origin)))
    a,b=origins
    u,v=directions
    # Same conditioning and lunar range guards as height_solver.triangulate.
    # The two-ray normal matrix has condition number 2 / (1 - |u · v|).
    if 1-abs(dot(u,v))<=2.e-10:
        return None
    normal=cross(u,v)
    denom=dot(normal,normal)
    delta=tuple(y-x for x,y in zip(a,b))
    t=dot(cross(delta,v),normal)/denom
    s=dot(cross(delta,u),normal)/denom
    if not (0<t<math.inf and 0<s<math.inf):
        return None
    p=tuple(x+t*d for x,d in zip(a,u))
    q=tuple(x+s*d for x,d in zip(b,v))
    height=math.hypot(*((x+y)/2 for x,y in zip(p,q)))-RADIUS
    gap=math.dist(p,q)
    if abs(height)<25000 and math.isfinite(gap):
        return height,gap
    return None


def fit_geometry(plan,tracks,groups,before,after,measurements):
    """Paired Jigsaw fit diagnostics only. Never use held-out or projected XY."""
    return _paired_geometry(plan,tracks,groups,before,after,measurements,"fit")


def _paired_geometry(plan,tracks,groups,before,after,measurements,purpose):
    """Two-view Jigsaw only. Keep fit and unused tuning rays strictly separate."""
    if purpose not in ("fit","tune"):
        return None
    fit=purpose=="fit"
    opts=plan.get("options")
    cameras=plan["cameras"]
    if (not isinstance(opts,dict) or "height" in opts or len(cameras)!=2 or
            len(groups)!=1 or sorted(groups[0]["ids"])!=[0,1]):
        return None
    limit=opts.get("roundtrip_px")
    if type(limit) not in (int,float) or not 0<limit<math.inf:
        return None
    products=[c.get("product_id") for c in cameras]
    if not all(products) or products[0]==products[1]:
        return None

    # validate_solution and read_rays both bind to the original zero-based
    # pixel, independently, with this tolerance. Missing is never retained.
    def same_pixel(xy,expected):
        return (len(xy)==len(expected)==2 and all(type(x) in (int,float) for x in xy)
                and math.dist(xy,expected)<=1.e-5)

    def valid(ray,expected):
        return (ray and len(ray)==12 and all(type(v) in (int,float) and math.isfinite(v) for v in ray)
                and 0<=ray[-1]<=limit and same_pixel(ray[:2],expected)
                and .95*RADIUS<math.hypot(*ray[2:5])<1.05*RADIUS)

    rows={}
    for m in measurements:
        key=m["id"],m["index"]
        rows[key]=m if key not in rows else None
    old_gaps,new_gaps,changes=[],[],[]
    rejected=unmatched=degenerate=0
    submitted=groups[0]["tracks"]
    for key in (submitted if fit else tracks):
        track=tracks[key]
        ids=submitted[key] if fit else track["sl"]
        if (track["purpose"]!=purpose or sorted(ids)!=[0,1] or
                not any({a,b}=={0,1} for a,b in track["edges"])):
            continue
        pair=[rows.get((key,i)) for i in (0,1)]
        if fit and any(m and m.get("rejected") for m in pair):
            rejected+=1
            continue
        if not fit and (key in submitted or any((key,i) in rows for i in (0,1))):
            unmatched+=1
            continue
        xy=track["sl"]
        rays=[[stage.get((key,i)) for i in (0,1)] for stage in (before,after)]
        if (any(i not in xy or not all(valid(epoch[i],xy[i]) for epoch in rays) for i in (0,1)) or
                fit and any(not m or m.get("rejected") is not False or
                            not same_pixel((m.get("sample"),m.get("line")),xy[i]) for i,m in enumerate(pair))):
            unmatched+=1
            continue
        old,new=(_ray_intersection(*epoch) for epoch in rays)
        if old is None or new is None:
            degenerate+=1
            continue
        old_gaps.append(old[1])
        new_gaps.append(new[1])
        changes.append(new[0]-old[0])
    total=len(changes)+rejected+unmatched+degenerate
    if not total:
        return None
    result=dict(products=products,total=total,n=len(changes),rejected=rejected,
                unmatched=unmatched,degenerate=degenerate)
    if changes:
        result.update(before_gap_median_m=median(old_gaps),after_gap_median_m=median(new_gaps),
                      height_change_median_m=median(changes),abs_height_change_median_m=median(map(abs,changes)))
    return result


def evaluate(folder,plan,tracks,groups,before,after,measurements,projection_info,project,baselines):
    scenes=plan["cameras"]
    offsets={name:{k:v for base in baselines for k,v in base[name]["offsets"].items()} for name in ("shift","balanced")}
    included={(k,a,b) for g in groups for k,ids in g["tracks"].items() for a,b in tracks[k]["edges"] if a in ids and b in ids}
    rejected={(m["id"],m["index"]) for m in measurements if m["rejected"]}
    rows=[]
    endpoints=Counter()
    area_info={}
    classify=check_region(plan["region"],diagnostics=area_info)
    with (folder/"residuals.csv").open("w",encoding="utf-8-sig",newline="") as f:
        writer=csv.writer(f)
        writer.writerow(["point_id","purpose","scene_a","scene_b","sensor","zone","fit_submitted","rejected",
                         "lon_a_deg","lat_a_deg","lon_b_deg","lat_b_deg","intersection_deg",
                         *(method+"_"+k+"_m" for method in METHODS for k in ("dx","dy","length"))])
        for key,t in tracks.items():
            for a,b in t["edges"]:
                old=[before.get((key,i)) for i in (a,b)]
                new=[after.get((key,i)) for i in (a,b)]
                sensor=_sensor(a,b,scenes)
                if t["purpose"]!="fit":
                    endpoints.update((t["purpose"],i,t["sl"][i]) for i in (a,b))
                record=dict(point=key,purpose=t["purpose"],a=a,b=b,sensor=sensor,zone="unknown")
                coords=[""]*4
                angle=None
                if all(old):
                    record["before"]=pre=_minus(project(old[1]),project(old[0]))
                    for name,shift in offsets.items():
                        if a in shift and b in shift:
                            record[name]=_minus(pre,_minus(shift[a],shift[b]))
                if all(new):
                    record["adjusted"]=_minus(project(new[1]),project(new[0]))
                    coords=[*new[0][9:11],*new[1][9:11]]
                    zones=set(map(classify,new))
                    record["zone"]=next(iter(zones)) if len(zones)==1 else "boundary"
                    v,w=([u-v for u,v in zip(row[5:8],row[2:5])] for row in new)
                    if min(math.hypot(*v),math.hypot(*w))>0:
                        angle=math.degrees(math.acos(max(-1,min(1,math.fsum(x*y for x,y in zip(v,w))/(math.hypot(*v)*math.hypot(*w))))))
                used=(key,a,b) in included
                if t["purpose"]=="fit" and not used:
                    record["purpose"]="unused"
                rows.append(record)
                writer.writerow([key,record["purpose"],scenes[a]["product_id"],scenes[b]["product_id"],sensor,
                    record["zone"],used,any((key,i) in rejected for i in (a,b)),*coords,angle,
                    *(v for name in METHODS for v in ((*record[name],math.hypot(*record[name])) if name in record else ("","","")))])
    with (folder/"measurements.csv").open("w",encoding="utf-8-sig",newline="") as f:
        writer=csv.writer(f)
        writer.writerow(["point_id","product_id","sample_1based","line_1based","sample_residual_px","line_residual_px","rejected"])
        for m in measurements:
            writer.writerow([m["id"],scenes[m["index"]]["product_id"],m["sample"]+1,m["line"]+1,m["dx"],m["dy"],m["rejected"]])
    missing=Counter()
    with (folder/"rays.csv").open("w",encoding="utf-8-sig",newline="") as f:
        writer=csv.writer(f)
        writer.writerow(["point_id","purpose","product_id","stage","sample_zero","line_zero","x_m","y_m","z_m",
                         "sensor_x_m","sensor_y_m","sensor_z_m","et_s","lon_deg","lat_deg","roundtrip_px","valid"])
        for key,t in tracks.items():
            for i,xy in t["sl"].items():
                for label,mapping in (("before",before),("adjusted",after)):
                    ray=mapping.get((key,i))
                    if not ray:
                        missing[label]+=1
                    writer.writerow([key,t["purpose"],scenes[i]["product_id"],label,*(ray or [*xy]+[""]*10),bool(ray)])
    result=dict(relative=summarize(rows,len(scenes)),projection=projection_info,**area_info,
               shared_holdout_endpoints=sum(n>1 for n in endpoints.values()),missing_rays=dict(missing),
               unused_edges=sum(r["purpose"]=="unused" for r in rows),absolute_accuracy="not_evaluated",
               **fit_statistics(measurements))
    geometry=fit_geometry(plan,tracks,groups,before,after,measurements)
    if geometry is not None:
        result["fit_geometry"]=geometry
        if any(t["purpose"]=="tune" for t in tracks.values()):
            tune=_paired_geometry(plan,tracks,groups,before,after,measurements,"tune")
            if tune is not None:
                result["tune_geometry"]=tune
    return result


def sensitivity(samples):
    """Rescore paired tune errors with equal weight per landmark.

    Drop all tracks touching one scene at a time, including their other
    edges. Cameras stay fixed. This probes the composition of the sample,
    not the effect of removing observations from the normal equations.
    """
    tracks = defaultdict(list)
    seen = defaultdict(set)
    for key, edge, a, b in samples:
        tracks[key].append((math.hypot(*a)**2, math.hypot(*b)**2))
        for image in edge:
            seen[image].add(key)
    if not tracks:
        return None
    squares = {key: tuple(math.fsum(component)/len(rows) for component in zip(*rows))
               for key,rows in tracks.items()}

    def score(values):
        first, second = (math.sqrt(math.fsum(v[i] for v in values)/len(values)) for i in (0,1))
        return dict(first=first,second=second,delta=second-first,tracks=len(values))

    result = score(squares.values())
    available, absent = [], []
    for image, lost in sorted(seen.items()):
        left = [v for k,v in squares.items() if k not in lost]
        if not left:
            absent.append(image)
            continue
        available.append(dict(scene=image, **score(left)))
    return dict(result, without=available, no_sample=absent,
                reversed=[v["scene"] for v in available
                          if min(abs(v["delta"]),abs(result["delta"]))>1.e-6 and v["delta"]*result["delta"]<0])


def compare(first,second,sources):
    """Re-score exactly the shared held pairs of two saved solutions."""
    import io
    if (any(first[key]!=second[key] for key in ("task_id","version","network_sha256","run_id"))
            or first["id"]==second["id"]):
        raise ValidationError("请选择同一控制网版本下的两个不同相机解")
    if (first["surface"].get("sha256")!=second["surface"].get("sha256")
            or first["diagnostics"]["projection"]!=second["diagnostics"]["projection"]):
        raise ValidationError("投影或形状面版本有差异，请统一地形和检验投影后再比较")
    def collect(raw):
        rows={}
        for r in csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))):
            if r["purpose"] not in ("check","tune"):
                continue
            key=tuple(r[k] for k in ("purpose","sensor","point_id","scene_a","scene_b"))
            if key in rows:
                raise ValidationError("留出对编号重复，无法可靠配对")
            try:
                values={m:(float(r[m+"_dx_m"]),float(r[m+"_dy_m"])) if r[m+"_dx_m"] else None for m in METHODS}
                if any(not math.isfinite(math.hypot(*v)) for v in values.values() if v):
                    raise ValueError()
            except (KeyError, TypeError, ValueError) as exc:
                raise ValidationError("无法核对留出对的平面差，请检查两个版本的逐点表") from exc
            rows[key]=values
        return rows
    a,b=map(collect,sources)
    if set(a)!=set(b):
        raise ValidationError("两版的留出点与对应景不一致，请核对量测分组")
    result=[]
    for purpose in ("check","tune"):
        for sensor in ("all","cross","nac","shadowcam"):
            keys=[k for k in a if k[0]==purpose and (sensor=="all" or k[1]==sensor)]
            if not keys:
                continue
            common=[k for k in keys if a[k]["adjusted"] and b[k]["adjusted"]]
            result.append(dict(purpose=purpose,sensor=sensor,total=len(keys),common=len(common),
                absent=[sum(v[k]["adjusted"] is None for k in keys) for v in (a,b)],
                scenes=len({i for k in common for i in k[3:]}),pairs=len({k[3:] for k in common}),
                first=stats([a[k]["adjusted"] for k in common]),second=stats([b[k]["adjusted"] for k in common]),
                baseline=stats([a[k]["balanced"] for k in common if a[k]["balanced"]])))
            if purpose=="tune":
                result[-1]["sensitivity"]=sensitivity((k[2], k[3:], a[k]["adjusted"], b[k]["adjusted"])
                                                       for k in common)
    return result
