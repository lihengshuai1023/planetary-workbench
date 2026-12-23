"""Local original-image tie support of frozen, withheld camera replay pairs.

A shared track is not necessarily a *direct* measurement on this edge.
All distances are in the original image pixels of the respective endpoints.
This diagnostic never adds matches, changes eligibility or judges accuracy.
"""
from collections import defaultdict
import csv
import io
import math
from statistics import median

from . import control_connectivity, joint_adjustment, joint_diagnostics, joint_envelope
from .control_network import _run, _state, _version, checked_bytes
from .production import directory
from .domain import ValidationError
from .stereo_pairs import dependencies

CLASSES = ("direct", "separate", "single", "empty")


def options(body):
    if (not isinstance(body, dict) or set(body) != {"radius", "group"}
            or type(body["radius"]) is not int or not 1 <= body["radius"] <= 65536
            or body["group"] not in ("all", *CLASSES)):
        raise ValidationError("请选择局部支撑分组和 1–65536 原图像素之间的整数半径")
    return dict(body)


def _fit_vectors(raw, images, links):
    """Orient the retained fit's on-terrain residuals in source index order."""
    indexes = {product:i for i, product in enumerate(images)}
    allowed = {(edge, code) for edge, ids in links.items() for code in ids}
    vectors = {}
    try:
        with io.TextIOWrapper(io.BytesIO(raw), encoding="utf-8-sig", newline="") as stream:
            for rec in csv.DictReader(stream):
                # Never derive a local reference from withheld tracks, including
                # tune rows that happen to share a product or track identifier.
                if rec["purpose"] != "fit" or rec["fit_submitted"] != "True" or rec["rejected"] != "False":
                    continue
                i,j = (indexes[rec["scene_"+side]] for side in "ab")
                key = (tuple(sorted((i,j))), rec["point_id"])
                if key not in allowed:
                    continue
                if key in vectors:
                    raise ValueError("duplicated fit")
                if not rec["adjusted_dx_m"] and not rec["adjusted_dy_m"]:
                    continue
                x,y = (float(rec["adjusted_d"+k+"_m"]) for k in "xy")
                magnitude = float(rec["adjusted_length_m"])
                if (not math.isfinite(magnitude) or not math.isclose(
                        math.hypot(x,y), magnitude, rel_tol=1.e-8, abs_tol=1.e-6)):
                    raise ValueError("invalid fit vector")
                vectors[key] = (x,y) if i < j else (-x,-y)
    except (ValueError, TypeError, KeyError, csv.Error) as exc:
        raise ValidationError("平差位置表与保留的拟合地物不符，请核对来源版本") from exc
    return vectors


def load(root, data, requested):
    """Load the historical fit, not the fit rows of the target network."""
    settings = options(requested)
    plan = data["plan"]
    source = plan["source"]
    run = _run(root, plan["task_id"], source["run_id"])
    work = joint_adjustment._work(run, source["id"])
    state, solution = joint_adjustment._read(work)
    if (not all(state[k] == v for k, v in source.items())
            or solution["plan_sha256"] != plan["source_plan"]
            or solution["network_sha256"] != plan["prior_sha256"]):
        raise ValidationError("原平差版本与复核依据不一致，不能确定局部支撑")
    net, sha = _version(run, _state(run, refresh=False), source["version"])
    n = len(net["images"])
    mapping = plan["scene_map"]
    cameras = {item["index"]:item for item in solution["cameras"]}
    if (sha != plan["prior_sha256"] or len(cameras) != n or len(mapping) != n
            or set(cameras) != set(range(n)) or {m["prior"] for m in mapping} != set(cameras)
            or any(m["target"] != i or cameras[m["prior"]]["product_id"] != m["product"]
                   or cameras[m["prior"]]["input_sha256"] != m["original"]
                   or net["images"][m["prior"]]["sha256"] != m["original"]
                   for i, m in enumerate(mapping))):
        raise ValidationError("平差来源、控制版本或原像编号无法逐景对应")
    accepted = joint_envelope.verified_fit(net, solution, work)
    _, links = control_connectivity.direct_links(net, accepted)
    origin = dict(run_id=source["run_id"], version=source["version"], network_sha256=sha)
    names = [cameras[i]["product_id"] for i in range(n)]
    vectors = {}
    sha = solution["exports"].get("residuals.csv")
    if sha:
        if solution["diagnostics"]["projection"] != data["result"]["projection"]:
            raise ValidationError("两组平面差的投影不一致，不能比较局部偏移")
        raw = checked_bytes(directory(work,"output")/"residuals.csv", sha, 256*1024**2)
        vectors = _fit_vectors(raw, names, links)
    return dict(settings=settings, origin=origin, images=names, vectors=vectors,
                index=[m["prior"] for m in mapping], net=net, links=links)


def _scene_distances(points, queries):
    """Nearest accepted tie in each frame, even when it has a different peer."""
    if not points:
        return [None] * len(queries)
    np, sh, *_ = dependencies()
    ref = sh.points(np.asarray(points, dtype=float))
    tree = sh.STRtree(ref)
    at = sh.points(np.asarray(queries, dtype=float))
    return sh.distance(at, ref[tree.nearest(at)]).tolist()


def _paired_distances(points, queries, radius):
    """Count ties inside *both* discs. Nearest minimizes the larger endpoint gap.

    Avoid a scene-wide N x M allocation. A link has at most 6000 direct
    matches. Work in small batches, and break ties in sorted track order.
    """
    if not points:
        for _ in queries:
            yield [], None, None
        return
    np, *_ = dependencies()
    fits = np.asarray(points, dtype=float)
    size = max(1, 131072 // len(points))
    for start in range(0, len(queries), size):
        samples = np.asarray(queries[start:start+size], dtype=float)
        def squared(side):
            x = samples[:, side, 0, None] - fits[None, :, side, 0]
            y = samples[:, side, 1, None] - fits[None, :, side, 1]
            return x*x + y*y
        first, second = squared(0), squared(1)
        gap = np.maximum(first, second)
        nearest = np.argmin(gap, axis=1)
        for i, j in enumerate(nearest):
            yield np.flatnonzero(gap[i] <= radius*radius).tolist(), int(j), [math.sqrt(first[i,j]), math.sqrt(second[i,j])]


def relative_offset(measured, nearby):
    """Descriptive, not an outlier gate. No center estimate with <3 ties."""
    result = dict(samples=len(nearby), center_m=None, dispersion_m=None, departure_m=None)
    if len(nearby) >= 3:
        center = tuple(median(values) for values in zip(*nearby))
        result.update(center_m=center, dispersion_m=median(math.dist(center,q) for q in nearby))
        if measured is not None:
            result["departure_m"] = math.dist(center, measured)
    return result


def _evidence(rows, ctx):
    """Index only original fits still supported by at least one accepted direct link."""
    mapping, links = ctx["index"], ctx["links"]
    positions = {p["id"]:{i:(x,y) for i,x,y in p["measures"]} for p in ctx["net"]["points"]}
    codes = defaultdict(set)
    for edge, ids in links.items():
        for i in edge:
            codes[i].update(ids)
    endpoints, observations = defaultdict(list), defaultdict(list)
    for row in rows:
        frame = tuple(mapping[i] for i in row["edge"])
        xy = row["original_pixels"]
        if (not all(math.isfinite(v) for point in xy for v in point)
                or any(not (0 <= p[0] < ctx["net"]["images"][i]["width"] and
                            0 <= p[1] < ctx["net"]["images"][i]["height"]) for p,i in zip(xy,frame))):
            raise ValidationError("局部支撑的调参位置超出对应原图")
        row["nearby"] = dict(scene_px=[None,None])
        for side, i in enumerate(frame):
            endpoints[i].append((xy[side],row,side))
        observations[frame].append((xy,row))
    for i, items in endpoints.items():
        points = [positions[k][i] for k in codes[i]]
        distances = _scene_distances(points, [item[0] for item in items])
        for (_,row,side), distance in zip(items,distances,strict=True):
            row["nearby"]["scene_px"][side] = distance
    radius = ctx["settings"]["radius"]
    for frame, items in observations.items():
        edge = tuple(sorted(frame))
        ids = sorted(links.get(edge, ()))
        points = [[positions[k][i] for i in frame] for k in ids]
        results = _paired_distances(points, [item[0] for item in items], radius)
        orientation = 1 if frame == edge else -1
        vectors = ctx.get("vectors", {})
        for (_,row), (members,nearest,gaps) in zip(items,results,strict=True):
            count = len(members)
            local = [(orientation*x,orientation*y) for i in members if (edge,ids[i]) in vectors
                     for x,y in (vectors[edge,ids[i]],)]
            detail = row["nearby"]
            detail.update(relative_offset(row["adjusted"], local))
            inside = sum(d is not None and d <= radius for d in detail["scene_px"])
            kind = "direct" if count else ("empty","single","separate")[inside]
            detail.update(group=kind, count=count, total=len(ids), nearest_px=gaps,
                          track=ids[nearest] if nearest is not None else None, edge=edge)


def analyze(rows, ctx):
    """Group all eligible rows before grid selection, sorting and display limits."""
    _evidence(rows, ctx)
    summary = {}
    for name in ("all", *CLASSES):
        sample = [r for r in rows if r["used"] and (name == "all" or r["nearby"]["group"] == name)]
        summary[name] = dict(pairs=len(sample), tracks=len({r["track"] for r in sample}),
                             links=len({r["edge"] for r in sample}),
                             no_link=sum(not r["nearby"]["total"] for r in sample),
                             inside_hulls=sum(all(e["position"]=="within" for e in r["extents"])
                                              for r in sample if r.get("extents")),
                             known_hulls=sum(bool(r.get("extents")) and
                                             all(e["position"]!="unknown" for e in r["extents"]) for r in sample),
                             adjusted=joint_diagnostics.stats([r["adjusted"] for r in sample]))
    group = ctx["settings"]["group"]
    selected = rows if group == "all" else [r for r in rows if r["nearby"]["group"] == group]
    return selected, dict(**ctx["settings"], summary=summary, origin=ctx["origin"], scenes=ctx["images"])


def compare_positions(raw,scenes,opts,pairs,ctx):
    """Freeze the neighborhood at A. Re-query B only as a sensitivity check.

    Keep the identity of the exposure pair within a multiview track. The
    displayed A/B location may move a point to another map cell, but it must
    never change the reference fits used for a paired comparison.
    """
    from . import joint_support
    source={}
    try:
        cameras=[dict(product_id=k) for k in scenes]
        for r in joint_support._records(raw,cameras,dict(opts,scope="all"),replay=True,original_pixels=True):
            key=r["track"],r["edge"]
            if key in source:
                raise ValidationError("原调参点直接量测重复，请重新核对复核记录")
            source[key]=r
    except (ValueError,IndexError,KeyError,TypeError,csv.Error) as exc:
        raise ValidationError("无法核对调参量测的原像位置，请检查该版逐点表") from exc
    candidates=[]
    for pair in pairs:
        edge=pair["edge"]
        if not all(i in edge for i in opts["focus"]):
            continue
        r=source.get((pair["track"],edge))
        if (not r or not r["used"] or r["sensor"]!=pair["sensor"]
                or tuple(pair["first"])!=r["adjusted"]):
            raise ValidationError("重测记录与原调参点、像对或平面差不符，请核对复核版本")
        points=pair.get("measured_pixels")
        if not points or len(points)!=2 or any(len(p)!=2 for p in points):
            raise ValidationError("缺少重测后的原像位置，请沿用参数重新复核")
        candidates.append(dict(r,**pair))
    filtered,info=analyze(candidates,ctx)
    moved=[dict(r,original_pixels=r["measured_pixels"],adjusted=r["second"]) for r in filtered]
    _evidence(moved,ctx)
    for a,b in zip(filtered,moved,strict=True):
        evidence=a["nearby"]
        center=evidence["center_m"]
        evidence["comparison"]=dict(
            group=b["nearby"]["group"],count=b["nearby"]["count"],
            displacement_px=[math.dist(p,q) for p,q in zip(a["original_pixels"],b["original_pixels"],strict=True)],
            departure_m=math.dist(center,b["second"]) if center is not None else None)
    info["fixed_at"]="original"
    info["changed_group"]=sum(r["nearby"]["group"]!=r["nearby"]["comparison"]["group"] for r in filtered)
    info["changed_count"]=sum(r["nearby"]["count"]!=r["nearby"]["comparison"]["count"] for r in filtered)
    return filtered,info


def export(rows, options, ctx, data, *, comparison=None):
    """CSV follows the exact filter and selected cell, not the rendering limit."""
    def safe(item):
        if isinstance(item, str) and item.lstrip().startswith(("=", "+", "-", "@")):
            return "'"+item
        return item
    plan, result = data["plan"], data["result"]
    projection = result["projection"]
    values = (data["state"]["result_sha256"], plan["network_sha256"], plan["prior_sha256"],
              plan["source"]["solution_sha256"], "relative_tune_only", "not_evaluated",
              projection["mode"], projection["radius"], options["area"], options["divisions"],
              options["group"], options["scope"], ctx["settings"]["radius"])
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    extra_names=[] if not comparison else [
        "reference_neighborhood","B_method","grid_location","optical_group","change_filter","window_support",
        "B_sample_a_1based","B_line_a_1based","B_sample_b_1based","B_line_b_1based",
        "B_lon_a_deg","B_lat_a_deg","B_lon_b_deg","B_lat_b_deg",
        "B_dx_m","B_dy_m","B_length_m","B_minus_A_m","B_distance_to_A_fit_center_m",
        "B_nearby_group","B_direct_within_radius","a_displacement_px","b_displacement_px"]
    writer.writerow(["review_sha256","tune_network_sha256","fit_network_sha256","solution_sha256",
                     "purpose","absolute_accuracy","projection","radius_m","area","grid_divisions",
                     "sample_group","scope","radius_px","row_1based","column_1based","zone","track",
                     "sensor","scene_a","scene_b","sample_a_1based","line_a_1based","sample_b_1based","line_b_1based",
                     "lon_a_deg","lat_a_deg","lon_b_deg","lat_b_deg","adjusted_dx_m","adjusted_dy_m",
                     "adjusted_length_m","nearby_group","scene_a_nearest_px","scene_b_nearest_px",
                     "direct_fit_count","direct_within_radius","nearest_direct_id","direct_a_px","direct_b_px",
                     "fit_offset_count","median_fit_dx_m","median_fit_dy_m","median_fit_distance_to_center_m",
                     "tune_distance_to_center_m",*extra_names])
    products = [item["product"] for item in plan["scene_map"]]
    for row in rows:
        info = row["nearby"]
        cell = row["block"]
        grid = (None, None) if cell is None else tuple(k+1 for k in divmod(cell,options["divisions"]))
        extra=[]
        if comparison:
            other=info["comparison"]
            extra=["original",comparison["variant"],comparison["location"],comparison["group"],
                   comparison["change"],row["window_support"],
                   *(v+1 for p in row["measured_pixels"] for v in p),
                   *(v for p in row["coords"] for v in p),*row["second"],math.hypot(*row["second"]),
                   row["delta"],other["departure_m"],other["group"],other["count"],*other["displacement_px"]]
        writer.writerow([*values, *grid, row["zone"],safe(row["track"]),row["sensor"],
                         *[safe(products[i]) for i in row["edge"]],
                         *[v+1 for xy in row["original_pixels"] for v in xy],
                         *[v for xy in (row["original_coords"] if comparison else row["coords"]) for v in xy],
                         *row["adjusted"],math.hypot(*row["adjusted"]),info["group"],*info["scene_px"],
                         info["total"],info["count"],safe(info["track"]),*(info["nearest_px"] or (None,None)),
                         info["samples"],*(info["center_m"] or (None,None)),
                         info["dispersion_m"],info["departure_m"],*extra])
        if stream.tell() > 128*1024**2:
            raise ValidationError("逐点表过大，请按影像或像对缩小范围后导出")
    blob = stream.getvalue().encode("utf-8-sig")
    if len(blob) > 128*1024**2:
        raise ValidationError("逐点表超过 128 MiB，请按影像或像对缩小范围后导出")
    return blob
