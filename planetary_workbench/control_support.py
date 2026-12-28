"""Where are the actual fit measurements on each original image?

The scene is counted once per track. Only direct measured edges contribute
to a selected pair. Camera residuals are joined to the immutable network
by track and scene, with a separate check of the original pixel centre.
"""
from collections import Counter, defaultdict, deque
import csv
import io
import math

from .domain import ConflictError, ValidationError
from .joint_diagnostics import stats

PAGE = 80
REVIEW_PAGE = 50
MARKERS = 6000


def options(body, size):
    if not isinstance(body, dict) or set(body)-{
            "index", "peer", "divisions", "cell", "offset", "base_version", "binding"}:
        raise ValidationError("请选择已保存的控制网和原图")
    scene = body.get("index")
    peer = body.get("peer")
    divisions = body.get("divisions", 16)
    cell = body.get("cell")
    offset = body.get("offset", 0)
    if (type(scene) is not int or not 0 <= scene < size or
            peer is not None and (type(peer) is not int or not 0 <= peer < size or peer == scene) or
            type(divisions) is not int or divisions not in (8, 16, 32) or
            cell is not None and (type(cell) is not int or not 0 <= cell < divisions**2) or
            type(offset) is not int or offset < 0 or offset % PAGE):
        raise ValidationError("请检查影像编号、对端影像、网格和页码")
    return dict(index=scene, peer=peer, divisions=divisions, cell=cell, offset=offset)


def hull(points):
    """Convex hull of zero-based pixel centres. Do not expand a line to an area."""
    def turn(a, b, c):
        return (b[0]-a[0])*(c[1]-a[1])-(b[1]-a[1])*(c[0]-a[0])

    def side(values):
        out = []
        for p in values:
            while len(out) > 1 and turn(out[-2], out[-1], p) <= 0:
                out.pop()
            out.append(p)
        return out[:-1]

    points = sorted(set(points))
    if len(points) < 3:
        return points, 0.
    ring = side(points) + side(reversed(points))
    area = math.fsum(turn(ring[0], a, b) for a, b in zip(ring[1:], ring[2:]))*.5
    return ring, max(area, 0.)


def gap(positions, size):
    """Longest run of whole pixels without a centre, incl. margins."""
    occupied = sorted({math.floor(p+.5) for p in positions})
    n, start = max((b-a-1, -(a+1)) for a, b in zip([-1, *occupied], [*occupied, size]))
    if not n:
        return None
    start = -start
    return dict(start=start, end=start+n-1, count=n, pct=100*n/size,
                edge=start == 0 or start+n == size)


def interior_gap(ring, bins, width, height, d, candidates=None):
    """Find an empty bin centre strictly inside the hull, farthest from data.

    Grid distances refer to normalized image coordinates, not map metres.
    Scan a convex section per row, then use an eight-neighbour distance
    transform. Neither a selected cell nor preview thinning affects this.
    """
    if len(ring) < 3:
        return None
    distance = [0 if n else None for n in bins]
    queue = deque(i for i,n in enumerate(bins) if n)
    while queue:
        i = queue.popleft()
        y,x = divmod(i,d)
        for v in range(max(0,y-1),min(y+2,d)):
            for u in range(max(0,x-1),min(x+2,d)):
                k = v*d+u
                if distance[k] is None:
                    distance[k] = distance[i]+1
                    queue.append(k)
    best, rank = None, None
    count = 0
    bottom = min(y for _,y in ring)
    for j in range(d):
        y = (j+.5)*height/d-.5
        if y <= bottom:
            continue
        section = []
        for i,(x0,y0) in enumerate(ring):
            x1,y1 = ring[i-1]
            if min(y0,y1) <= y < max(y0,y1):
                section.append(x0+(x1-x0)*(y-y0)/(y1-y0))
        if len(section) != 2:
            continue
        start,end = sorted(section)
        for col in range(d):
            cell = j*d+col
            if not bins[cell] and start < (col+.5)*width/d-.5 < end:
                count += 1
                # Break ties away from image margins for a useful edit window.
                score = distance[cell], min(col,j,d-1-col,d-1-j)
                if candidates is not None:
                    candidates[cell]=score
                if rank is None or score > rank:
                    rank = score
                    best = dict(cell=cell, distance=distance[cell])
    return dict(best, count=count) if best else None


def profile(rows, width, height, divisions, candidates=None):
    points = [(r["sample"], r["line"]) for r in rows]
    ring, area = hull(points)
    bins = [0]*(divisions**2)
    for r in rows:
        bins[r["cell"]] += 1
    return dict(total=len(rows), bins=bins, occupied=sum(bool(n) for n in bins),
                hull=ring, outside_pct=100*(1-area/(width*height)),
                interior=interior_gap(ring,bins,width,height,divisions,candidates) if area else None,
                column_gap=gap((x for x, _ in points), width),
                line_gap=gap((y for _, y in points), height))


def _transfer_windows(positions, gaps, width, height, d):
    """Interpolate corresponding *window centres* strictly inside a direct tie hull.

    Intersect each scan line with the hull and interpolate the observed peer
    coordinates along its two boundary edges, then across. No camera model
    or correspondence at the new location is implied.
    """
    ring, area = hull(positions)
    if not area:
        return
    for row in range(d):
        y = (row+.5)*height/d-.5
        section = []
        for j, b in enumerate(ring):
            a = ring[j-1]
            if min(a[1], b[1]) <= y < max(a[1], b[1]):
                t = (y-a[1])/(b[1]-a[1])
                xy = [u+t*(v-u) for u, v in zip(positions[a], positions[b])]
                section.append((a[0]+t*(b[0]-a[0]), xy))
        if len(section) != 2:
            continue
        (lo, left), (hi, right) = sorted(section)
        for col in range(d):
            cell = row*d+col
            x = (col+.5)*width/d-.5
            if cell in gaps and lo < x < hi:
                t = (x-lo)/(hi-lo)
                yield cell, [u+t*(v-u) for u,v in zip(left, right)]


def suggestions(gaps, rows, d, peer, net, index):
    """Rank review windows by direct local support, then pair evidence and spacing."""
    if not gaps:
        return []
    schedule = net.get("schedule") or {}
    evidence = {p["left"]+p["right"]-index: p for p in schedule.get("pairs", [])
                if index in (p["left"], p["right"])}
    original = {p["id"]: p["measures"] for p in net["points"]}
    img = net["images"][index]
    positions = defaultdict(dict)
    neighbours = defaultdict(set)
    lost=Counter()
    for r in rows:
        if r["status"] not in ("fit","retained"):
            lost[r["cell"]]+=1
            continue
        if r["kind"]=="tie":
            used = r.get("used",r["direct"])
            for i,x,y in original[r["id"]]:
                if i in used and (peer is None or i == peer):
                    neighbours[r["cell"]].add(i)
                    positions[i][r["sample"],r["line"]] = (x,y)
    centres = {i: dict(_transfer_windows(pts, gaps, img["width"], img["height"], d))
               for i, pts in positions.items()}
    def distance(a,b):
        return max(abs(a%d-b%d),abs(a//d-b//d))
    choices = {}
    for cell, (gap, _) in gaps.items():
        votes = Counter()
        for near, ids in neighbours.items():
            if distance(cell,near)<=gap+1:
                votes.update(ids)  # one vote per occupied cell, even for dense clusters
        # No common_samples here. In terrain-guided schedules that layer
        # includes held observations. All evidence below is pair-wide.
        def rank(i):
            edge = evidence.get(i, {})
            return (cell in centres[i], bool(votes[i]), edge.get("overlap") != 0,
                    bool(edge.get("common_texture")), bool(edge.get("nearby")),
                    bool(edge.get("common_interior")), bool(edge.get("overlap")),
                    votes[i], edge.get("common_texture") or 0, edge.get("overlap") or 0, -i)
        camera = max((i for i in centres if votes[i] or cell in centres[i]), key=rank, default=None)
        edge = evidence.get(camera, {})
        centre = centres.get(camera, {}).get(cell)
        choices[cell] = dict(cell=cell, distance=gap, lost=lost[cell], peer=camera,
                             nearby=votes[camera], peer_center=centre, overlap=edge.get("overlap"),
                             common_texture=edge.get("common_texture"), interior=edge.get("common_interior"),
                             evidence="bracketed" if centre else "nearby" if camera is not None else "unknown")
    def priority(i):
        v = choices[i]
        return (v["peer"] is not None, v["overlap"] != 0, v["peer_center"] is not None,
                bool(v["common_texture"]), bool(v["interior"]), bool(v["overlap"]),
                remaining[i][0], bool(lost[i]), v["nearby"], remaining[i][1], -i)
    result=[]
    remaining=dict(gaps)
    while remaining and len(result)<5:
        cell=max(remaining,key=priority)
        result.append(choices[cell])
        remaining={k:(min(score[0],distance(cell,k)),score[1]) for k,score in remaining.items()
                   if distance(cell,k)>=max(2,d//5)}
    return result


def _verify_windows(owner, run, net, report):
    """Bounded, opt-in check of values only. Never use a blind split to rank windows."""
    from .control_network import _windows
    if not report["can_probe"]:
        raise ValidationError("缺少可估位的直接连接，或本版本含空间留出区。请仅按已有拟合证据复核。")
    scene = report["options"]["index"]
    d = report["options"]["divisions"]
    candidates = [v for v in report["suggestions"] if v["peer_center"]]
    requests = []
    for v in candidates:
        x = (v["cell"]%d+.5)*report["width"]/d-.5
        y = (v["cell"]//d+.5)*report["height"]/d-.5
        requests.extend([(scene,x,y), (v["peer"],*v["peer_center"])])
    patches = _windows(run, owner.service.environment().get("selected_prefix"), net["images"], requests, 65)
    for v,a,b in zip(candidates, patches[::2], patches[1::2], strict=True):
        v["centres_valid"] = a["raw"] is not None and b["raw"] is not None
        v["min_valid_pct"] = min(100*p["valid_pixels"]/(p["width"]*p["height"]) for p in (a,b))
    report["suggestions"].sort(key=lambda v:({True:0, None:1, False:2}[v.get("centres_valid")],
                                               -v.get("min_valid_pct",0)))


def residuals(net, cameras, raw, accepted):
    """Use individual residuals, not an edge's aggregated rejection flag."""
    products = {c["product_id"]: i for i, c in enumerate(cameras)}
    if len(products) != len(cameras) or len(cameras) != len(net["images"]) or any(
            (c["image_id"], c["samples"], c["lines"]) != (f["id"], f["width"], f["height"])
            for f, c in zip(net["images"], cameras)):
        raise ValidationError("求解时的原图编号或尺寸与量测版本不符")
    edits = net.get("overrides", {})
    fit = {(p["id"], i): (x, y) for p in net["points"]
           if edits.get(p["id"], {}).get("status", "fit") == "fit"
           for i, x, y in p["measures"]}
    result = {}
    try:
        with io.TextIOWrapper(io.BytesIO(raw), encoding="utf-8-sig", newline="") as inp:
            for r in csv.DictReader(inp):
                key = r["point_id"], products[r["product_id"]]
                xy = tuple(float(r[k+"_1based"])-1 for k in ("sample", "line"))
                delta = tuple(float(r[k+"_residual_px"]) for k in ("sample", "line"))
                if (key in result or r["rejected"] not in ("True", "False") or
                        not math.dist(xy, fit[key]) <= 1.e-5 or not math.isfinite(math.hypot(*delta))):
                    raise ValueError("inconsistent residual")
                result[key] = (r["rejected"] == "True", delta)
    except (KeyError, TypeError, ValueError, csv.Error) as exc:
        raise ValidationError("无法逐条核对平差量测与原像位置，请检查同版本的残差表") from exc
    if sum(not rejected for rejected, _ in result.values()) != accepted:
        raise ValidationError("平差采纳数与逐量测残差表不一致")
    return result


def review_residuals(net, solved, index=None, *, state="all", minimum=0, query="", offset=0):
    """Filter all native fit measurements before paging, on the frozen solve."""
    if index is not None and (type(index) is not int or not 0 <= index < len(net["images"])):
        raise ValidationError("请选择当前控制网中的影像")
    if (state not in ("all", "rejected", "retained") or
            type(minimum) not in (float, int) or not 0 <= minimum < math.inf or
            type(offset) is not int or offset < 0 or offset % REVIEW_PAGE or
            not isinstance(query, str) or len(query) > 128):
        raise ValidationError("请检查复核状态、最小残差长度、地物编号和页码")
    query = query.strip().casefold()
    groups = {i:g["anchor"] for g in solved["groups"] for i in g["ids"]}
    direct = defaultdict(set)
    for p in net["pairs"]:
        a,b=p["left"],p["right"]
        for m in p["matches"]:
            if m[6] and not m[7] and a in groups and groups[a]==groups.get(b):
                direct[m[6],a].add(b)
                direct[m[6],b].add(a)
    rows = {True:[],False:[]}
    samples = solved["residuals"]
    counts = Counter()
    for (code,i),(rejected,delta) in samples.items():
        if index is not None and i != index:
            continue
        counts[rejected] += 1
        length = math.hypot(*delta)
        if ((state != "all" and rejected != (state == "rejected")) or
                length < minimum or query not in code.casefold()):
            continue
        peers = sorted((j for j in direct[code,i] if (code,j) in samples),
                       key=lambda j:(samples[code,j][0],j))
        rows[rejected].append(dict(track=code,index=i,peer=peers[0] if peers else None,
                                   anchor=groups.get(i)==i,dx=delta[0],dy=delta[1],
                                   length=length,rejected=rejected))
    for subset in rows.values():
        subset.sort(key=lambda r:(-r["length"],r["index"],r["track"]))
    ordered = rows[True]+rows[False]
    return dict(rejected=counts[True], retained=counts[False], total=len(ordered),
                offset=offset, page_size=REVIEW_PAGE, rows=ordered[offset:offset+REVIEW_PAGE])


def spread(net, before, after, original, active, solved):
    """Attach compact all-scene profiles. Count every fit observation only once."""
    grouped = [[] for _ in before["scenes"]]
    eligible = [set() for _ in grouped]
    for (a, b), ids in active.items():
        eligible[a].update(ids)
        eligible[b].update(ids)
    edits = net.get("overrides", {})
    observations = solved["residuals"] if solved is not None else {}
    for point in net["points"]:
        key = point["id"]
        edit = edits.get(key, {})
        if edit.get("status", "fit") != "fit":
            continue
        single = len(point["measures"]) == 1 and (edit.get("ground") or {}).get("kind") == "xyz"
        for i, x, y in point["measures"]:
            img = net["images"][i]
            cell = math.floor((y+.5)*16/img["height"])*16+math.floor((x+.5)*16/img["width"])
            row = dict(sample=x, line=y, cell=cell, track=key)
            if after is not None:
                residual = observations.get((key, i))
                if residual is None:
                    row["status"] = "unused"
                elif residual[0]:
                    row["status"] = "rejected"
                elif single or key in eligible[i]:
                    row.update(status="retained", delta=residual[1])
                else:
                    row["status"] = "unpaired"
            grouped[i].append(row)
    for i, rows in enumerate(grouped):
        img = net["images"][i]
        cells = {row["track"]:row["cell"] for row in rows}
        for stage, direct in ((before,original),(after,active)):
            if stage is None:
                continue
            for link in stage["links"]:
                edge = link["left"],link["right"]
                if i not in edge:
                    continue
                # Keep the stronger concentration of the two ends. Count
                # distinct retained tracks per *direct* connection only.
                bins = Counter(cells[k] for k in direct[edge])
                cell = max(bins,key=bins.get)
                count = bins[cell]
                if count >= 2 and 2*count >= link["points"] and count > link.get("cluster",{}).get("count",0):
                    link["cluster"] = dict(index=i, cell=cell, count=count)
        def summary(samples):
            data = profile(samples, img["width"], img["height"], 16)
            return {k: data[k] for k in ("total", "occupied", "line_gap", "column_gap", "outside_pct","interior")}
        before["scenes"][i]["support"] = summary(rows)
        if after is not None:
            keep = [r for r in rows if r["status"] == "retained"]
            after["scenes"][i]["support"] = dict(
                summary(keep), counts=dict(Counter(r["status"] for r in rows)),
                residuals=stats([r["delta"] for r in keep]))


def summarize(net, opts, solved=None):
    index, peer, d = (opts[k] for k in ("index", "peer", "divisions"))
    img = net["images"][index]
    w, h = img["width"], img["height"]
    from .control_connectivity import direct_links, critical_links
    links = defaultdict(set)
    partners = Counter()
    original, retained = direct_links(net, solved)
    for (a, b), codes in original.items():
        if index in (a, b):
            for code in codes:
                links[code].add(b if index == a else a)
    critical = critical_links(len(net["images"]), retained if solved is not None else original)
    single = {k for edge, k in critical.items() if index in edge and (peer is None or peer in edge)}
    groups = {}
    if solved is not None:
        for group in solved["groups"]:
            for i in group["ids"]:
                groups[i] = group["anchor"]
    rows = []
    edits = net.get("overrides", {})
    for p in net["points"]:
        key = p["id"]
        item = edits.get(key, {})
        if item.get("status", "fit") != "fit":
            continue
        for i, x, y in p["measures"]:
            if i != index:
                continue
            peers = links[key]
            partners.update(peers)
            if peer is not None and peer not in peers:
                continue
            kind = (item.get("ground") or {}).get("kind", "tie")
            row = dict(id=key, sample=x, line=y, direct=sorted(peers), single=key in single, kind=kind,
                       cell=math.floor((y+.5)*d/h)*d+math.floor((x+.5)*d/w), status="fit")
            if solved is not None:
                values = solved["residuals"]
                observed = values.get((key, i))
                if observed is None:
                    row["status"] = "unused"
                else:
                    removed, row["delta"] = observed
                    eligible = peers if peer is None else {peer}
                    used = sorted(j for j in eligible if (key,j) in values and not values[key,j][0]
                                  and i in groups and groups.get(j) == groups[i])
                    single_xyz = kind == "xyz" and len(p["measures"]) == 1 and peer is None
                    row["status"] = "rejected" if removed else "retained" if used or single_xyz else "unpaired"
                    row["used"] = [] if removed else used
            rows.append(row)
    supported = [r for r in rows if r["status"] in ("fit", "retained")]
    rows.sort(key=lambda r: (not r["single"], r["status"] != "rejected",
                             -math.hypot(*r.get("delta", ())), r["id"]))
    cell = opts["cell"]
    subset = rows if cell is None else [r for r in rows if r["cell"] == cell]
    offset = opts["offset"]
    # Always report totals on the full image, even with a cell or page selected.
    # Scarce single-track connections must remain visible on large images.
    special = sum(r["single"] for r in rows)
    stride = max(1, math.ceil((len(rows)-special)/(MARKERS-special)))
    visible = rows[:special] + rows[special::stride]
    gaps={}
    support=profile(supported, w, h, d, gaps)
    candidates = suggestions(gaps, rows, d, peer, net, index)
    can_probe = (any(v["peer_center"] for v in candidates) and not (net.get("schedule") or {}).get("guided")
                 and not any(t.get("purpose") in ("check","tune") for t in edits.values()))
    return dict(options=opts, width=w, height=h, anchor=groups.get(index),
                partners=sorted(partners.items()), counts=dict(Counter(r["status"] for r in rows)),
                unique_links=sum(r["single"] for r in rows),
                original=profile(rows, w, h, d) if solved is not None else None,
                support=support, suggestions=candidates, can_probe=can_probe,
                residuals=stats([r["delta"] for r in supported]) if solved is not None else None,
                markers=[[r["sample"], r["line"], r["status"], r["single"]] for r in visible],
                page_size=PAGE, total=len(subset), rows=subset[offset:offset+PAGE])


def inspect(owner, task, ident, body):
    from .control_network import _version, _state, _stale
    if not isinstance(body, dict) or "base_version" not in body:
        raise ValidationError("请选择已保存的量测版本与原图")
    run = owner._folder(task, ident)
    net, digest = _version(run, _state(run, refresh=False), body["base_version"])
    if body.get("view") == "impact":
        if set(body) != {"base_version","view"}:
            raise ValidationError("变更范围仅按已保存量测版本与其父版比较")
        from .control_impact import inspect as impact
        return impact(owner, task, run, net)
    graph = body.get("view") == "network"
    review = body.get("view") == "residuals"
    if review:
        filters = {k: body[k] for k in ("index","state","minimum","query","offset") if k in body}
        if set(body)-{"view","base_version","binding"}-filters.keys() or "binding" not in body:
            raise ValidationError("请选择已核验的相机解和原像量测版本")
    elif graph:
        if set(body) - {"view", "base_version", "binding"}:
            raise ValidationError("连接图只接受已保存的完整量测版本")
    else:
        if type(body.get("probe",False)) is not bool:
            raise ValidationError("请确认是否核对原图窗口")
        opts = options({k:v for k,v in body.items() if k!="probe"}, len(net["images"]))
    solved = None
    if "binding" in body:
        from .joint_adjustment import _read, _work
        from .auditstate import fingerprint
        from .production import document
        binding = body["binding"]
        if not isinstance(binding, dict) or "id" not in binding:
            raise ValidationError("需要核对相机解版本")
        work = _work(run, binding["id"])
        state, data = _read(work)
        if (binding != {k: state[k] for k in ("id", "solution_sha256", "run_id", "version")} or
                state["version"] != net["version"] or data["network_sha256"] != digest):
            raise ConflictError("相机解与原像量测版本不同，请重新选择")
        plan = document(work/"plan.json")
        if fingerprint(plan) != data["plan_sha256"]:
            raise ValidationError("无法核对平差方案与原图顺序")
        raw = owner.service.adjustments.export(task, ident, state["id"], "measurements.csv")
        retained = data["diagnostics"]["fit_residuals_px"]["n"]
        solved = dict(residuals=residuals(net, plan["cameras"], raw, retained),
                      groups=data["groups"], cameras=plan["cameras"])
    if review:
        report = review_residuals(net, solved, **filters)
    elif graph:
        from .control_connectivity import compare
        report = compare(net, solved)
    else:
        report = summarize(net, opts, solved)
        if body.get("probe"):
            _verify_windows(owner, run, net, report)
    return dict(report, version=net["version"], stale=_stale(net["images"]))
