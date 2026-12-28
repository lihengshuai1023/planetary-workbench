"""Relate tune positions to the support of the *fitted* pushbroom cameras.

Coordinate system: each original, full-sized image, zero-based pixel centres.
A hull is a diagnostic of extrapolation. Neither a precision mask nor evidence
of an observation at every pixel in the polygon is implied.
"""
from collections import Counter, defaultdict
from pathlib import Path

from . import control_support, joint_diagnostics
from .auditstate import fingerprint
from .control_connectivity import direct_links
from .control_network import checked_bytes
from .domain import ValidationError
from .production import directory, document
from .stereo_pairs import dependencies


def retained(net, solved):
    """Only accepted direct links. A surviving singleton gives no tie support."""
    _, edges = direct_links(net, solved)
    referenced = {(code,i) for edge,codes in edges.items() for i in edge for code in codes}
    locations = [[] for _ in net["images"]]
    for point in net["points"]:
        for i,x,y in point["measures"]:
            if (point["id"],i) in referenced:
                locations[i].append((x,y))
    return locations


def locate(support, samples):
    """Classify against each scene's own support, preserving fractional pixels."""
    np,sh,*_ = dependencies()
    ring,area = control_support.hull(support)
    xys = np.asarray(list(samples.values()), dtype=float).reshape(-1,2)
    if not np.isfinite(xys).all():
        raise ValidationError("待核对的原图位置不是有效坐标")
    if not area:
        return {code:dict(position="unknown",outside_px=None,line_gap_px=None)
                for code in samples}
    polygon = sh.Polygon(ring)
    # Distance to the closed polygon is zero in the interior and on its boundary.
    distance = sh.distance(polygon, sh.points(xys))
    lines = np.sort(np.array([p[1] for p in support], dtype=float))
    at = np.searchsorted(lines,xys[:,1])
    nearest = np.minimum(np.abs(xys[:,1]-lines[np.clip(at-1,0,len(lines)-1)]),
                         np.abs(xys[:,1]-lines[np.clip(at,0,len(lines)-1)]))
    result = {}
    for i,key in enumerate(samples):
        if distance[i] <= 1e-6:
            reason = "within"
        elif xys[i,1] < lines[0]-1e-6 or xys[i,1] > lines[-1]+1e-6:
            reason = "line_end"
        else:
            reason = "lateral"
        result[key] = dict(position=reason,outside_px=float(distance[i]) if reason!="within" else 0.,
                           line_gap_px=float(nearest[i]))
    return result


def classify(first, second):
    if "unknown" in (first,second):
        return "no_envelope"
    count = (first!="within") + (second!="within")
    return ("both_within","one_beyond","both_beyond")[count]


def annotate(report, tracks, cameras, support):
    """Break down the common-sample diagnostic without changing any eligibility."""
    if (len(support) != len(cameras) or {c["index"] for c in cameras.values()} != set(range(len(support)))):
        raise ValidationError("控制支撑与相机顺序不对应")
    samples = defaultdict(dict)
    for row in report["pairs"]:
        if row["purpose"]!="tune":
            raise ValidationError("跨网外推诊断仅用于调参量测")
        if row["eligibility"] == "used":
            key = row["point"]
            for i in (row["a"], row["b"]):
                samples[i][key] = tracks[key]["sl"][i]
    positions,scenes = {},[]
    for i in range(len(cameras)):
        points = support[cameras[i]["index"]]
        available = locate(points,samples[i])
        positions[i] = available
        counts = Counter(item["position"] for item in available.values())
        scenes.append(dict(retained=len(points),tune=len(available),positions=dict(counts)))
    buckets = defaultdict(list)
    for row in report["pairs"]:
        if row["eligibility"] != "used":
            continue
        a,b = [positions[i][row["point"]] for i in (row["a"],row["b"])]
        code = classify(a["position"],b["position"])
        row.update(envelope=code,extent_a=a,extent_b=b)
        buckets[code].append(row)
        buckets[row["sensor"]+"_"+code].append(row)
    total = sum(len(buckets.get(k,())) for k in ("no_envelope","both_within","one_beyond","both_beyond"))
    groups = report["screened"]["groups"]
    if total != groups.get("all",{}).get("total",0):
        raise ValidationError("原像支撑分层与复核总数不符")
    for key, rows in buckets.items():
        groups[key] = joint_diagnostics._group(rows)
    report["envelopes"] = scenes


def verified_fit(prior,solution,work):
    """Only the solved version and its own checked residuals may describe support."""
    plan = document(Path(work)/"plan.json")
    if (fingerprint(plan) != solution["plan_sha256"] or plan["id"] != work.name
            or prior["version"] != solution["version"] or prior["run_id"] != solution["run_id"]
            or prior["task_id"] != solution["task_id"]):
        raise ValidationError("原平差、拟合量测或相机记录不一致")
    raw = checked_bytes(directory(work,"output")/"measurements.csv",
                        solution["exports"]["measurements.csv"],256*1024**2)
    accepted = solution["diagnostics"]["fit_residuals_px"]["n"]
    residuals = control_support.residuals(prior,plan["cameras"],raw,accepted)
    return dict(groups=solution["groups"],residuals=residuals,cameras=plan["cameras"])


def attach(report,tracks,cameras,prior,solution,work):
    """Bind support to the exact original solution, independent of trial fit tracks."""
    positions = retained(prior,verified_fit(prior,solution,work))
    annotate(report,tracks,cameras,positions)
