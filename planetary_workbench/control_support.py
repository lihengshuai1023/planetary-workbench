"""Where are the actual fit measurements on each original image?

The scene is counted once per track. Only direct measured edges contribute
to a selected pair. Camera residuals are joined to the immutable network
by track and scene, with a separate check of the original pixel centre.
"""
from collections import Counter, defaultdict
import csv
import io
import math

from .domain import ConflictError, ValidationError
from .joint_diagnostics import stats

PAGE = 80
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


def profile(rows, width, height, divisions):
    points = [(r["sample"], r["line"]) for r in rows]
    ring, area = hull(points)
    bins = [0]*(divisions**2)
    for r in rows:
        bins[r["cell"]] += 1
    return dict(total=len(rows), bins=bins, occupied=sum(bool(n) for n in bins),
                hull=ring, outside_pct=100*(1-area/(width*height)),
                column_gap=gap((x for x, _ in points), width),
                line_gap=gap((y for _, y in points), height))


def residuals(net, cameras, raw, accepted):
    """Use individual residuals, not an edge's aggregated rejection flag."""
    products = {c["product_id"]: i for i, c in enumerate(cameras)}
    if len(products) != len(cameras) or len(cameras) != len(net["images"]) or any(
            (c["image_id"], c["samples"], c["lines"]) != (f["id"], f["width"], f["height"])
            for f, c in zip(net["images"], cameras)):
        raise ValidationError("求解时的原图编号或尺寸与量测版本不符")
    fit = {(p["id"], i): (x, y) for p in net["points"] for i, x, y in p["measures"]}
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


def spread(net, before, after, active, solved):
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
            row = dict(sample=x, line=y, cell=cell)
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
        def summary(samples):
            data = profile(samples, img["width"], img["height"], 16)
            return {k: data[k] for k in ("total", "occupied", "line_gap", "column_gap", "outside_pct")}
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
    return dict(options=opts, width=w, height=h, anchor=groups.get(index),
                partners=sorted(partners.items()), counts=dict(Counter(r["status"] for r in rows)),
                unique_links=sum(r["single"] for r in rows),
                original=profile(rows, w, h, d) if solved is not None else None,
                support=profile(supported, w, h, d),
                residuals=stats([r["delta"] for r in supported]) if solved is not None else None,
                markers=[[r["sample"], r["line"], r["status"], r["single"]] for r in visible],
                page_size=PAGE, total=len(subset), rows=subset[offset:offset+PAGE])


def inspect(owner, task, ident, body):
    from .control_network import _version, _state, _stale
    if not isinstance(body, dict) or "base_version" not in body:
        raise ValidationError("请选择已保存的量测版本与原图")
    run = owner._folder(task, ident)
    net, digest = _version(run, _state(run), body["base_version"])
    graph = body.get("view") == "network"
    if graph:
        if set(body) - {"view", "base_version", "binding"}:
            raise ValidationError("连接图只接受已保存的完整量测版本")
    else:
        opts = options(body, len(net["images"]))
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
    if graph:
        from .control_connectivity import compare
        report = compare(net, solved)
    else:
        report = summarize(net, opts, solved)
    return dict(report, version=net["version"], stale=_stale(net["images"]))
