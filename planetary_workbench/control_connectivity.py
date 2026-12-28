"""Direct image links before and after a solve.

Dropping a landmark can break several links at once, even in a triangle.
Retained tracks must not connect images solved in separate groups or imply
an unmeasured link between two surviving endpoints.
"""
from collections import Counter, defaultdict
import math
from statistics import median

from .selection_bridges import topology


def critical_links(size, links, bridges=None):
    """Map each non-redundant link to its sole supporting physical track.

    Only links with one distinct track can disappear. Remove all these
    links for each candidate together, including any disjoint pieces left
    by rejected measurements. Do not count a second group where that same
    track has another route. The scene graph has at most 64 vertices.
    """
    if bridges is None:
        bridges = {tuple(sorted(e)) for e in topology(range(size), links)["weak_edges"]}
    alone = defaultdict(set)
    for edge, ids in links.items():
        if len(ids) == 1:
            alone[ids[0]].add(edge)
    result = {}
    for code, removed in alone.items():
        if len(removed) == 1:
            edge = next(iter(removed))
            if edge in bridges:
                result[edge] = code
            continue
        parts = topology(range(size), links.keys() - removed)["components"]
        groups = {i: k for k, part in enumerate(parts) for i in part}
        for a, b in removed:
            if groups[a] != groups[b]:
                result[a, b] = code
    return result


def _stage(size, links, minimum, anchors=()):
    by_track = Counter()
    by_scene = [set() for _ in range(size)]
    direct = Counter()
    for (a, b), codes in links.items():
        by_scene[a].update(codes)
        by_scene[b].update(codes)
        direct.update((a, b))
        by_track.update(codes)
    graph = topology(range(size), links)
    bridges = {tuple(sorted(e)) for e in graph["weak_edges"]}
    graph["weak_edges"] = sorted(bridges)
    important = critical_links(size, links, bridges)
    rows = [dict(left=a, right=b, points=len(keys), bridge=(a, b) in bridges,
                 few=len(keys) <= minimum, critical=int((a, b) in important))
            for (a, b), keys in sorted(links.items())]
    index = {i: k for k, g in enumerate(graph["components"]) for i in g}
    # Count the split only in the affected component. One landmark can be
    # responsible for several edges at once, even with no individual bridge.
    sole = defaultdict(set)
    for edge, code in important.items():
        sole[code].add(edge)
    impacts = {}
    for row in rows:
        edge = row["left"], row["right"]
        code = important.get(edge)
        if not row["bridge"] and code is None:
            continue
        component = index[edge[0]]
        impact = component, code if code is not None else edge
        if impact not in impacts:
            removed = sole[code] if code is not None else {edge}
            pieces = topology(graph["components"][component], links.keys() - removed)["components"]
            impacts[impact] = sorted(map(len, pieces), reverse=True)
        row.update(sole_track=code, split_sizes=impacts[impact])
    scenes = [dict(index=i, component=index[i], anchor=i in anchors, cut=i in graph["articulations"],
                   points=len(pts), degree=direct[i]) for i, pts in enumerate(by_scene)]
    return dict(graph, scenes=scenes, links=rows, points=len(by_track), critical=len(set(important.values())),
                repeated=sum(n > 1 for n in by_track.values()), few=sum(r["few"] for r in rows))


def direct_links(net, solved=None):
    mapping = {}
    if solved is not None:
        mapping = {i: g["anchor"] for g in solved["groups"] for i in g["ids"]}
        observations = solved["residuals"]
    original, active = {}, {}
    edits = net.get("overrides", {})
    tracks = {p["id"] for p in net["points"] if edits.get(p["id"], {}).get("status", "fit") == "fit"}
    for p in net["pairs"]:
        a, b = p["left"], p["right"]
        # An automatic failure can still have subsequently reviewed manual ties.
        keys = sorted({m[6] for m in p["matches"] if m[6] and not m[7] and m[6] in tracks})
        if not keys:
            continue
        original[a, b] = keys
        if a in mapping and mapping[a] == mapping.get(b):
            used = [k for k in keys if all((k, i) in observations and not observations[k, i][0] for i in (a, b))]
            if used:
                active[a, b] = used
    return original, active


def _fit_evidence(original, active, adjusted, solved):
    """Only the larger of the two *fitted* residual lengths per direct tie.

    These are image coordinates, not position errors or independent checks.
    Separate losses due to the selected groups from actual rejection.
    """
    groups = {i: n for n, group in enumerate(solved["groups"]) for i in group["ids"]}
    values = solved["residuals"]
    retained = {(r["left"], r["right"]): r for r in adjusted["links"]}
    lost = []
    for (a, b), codes in original.items():
        link = retained.get((a, b))
        if link is None:
            link = dict(left=a, right=b, points=0, lost=True)
            lost.append(link)
        if a not in groups or b not in groups:
            link["absent"] = len(codes)
            continue
        if groups[a] != groups[b]:
            link["split_solve"] = len(codes)
            continue
        left = set(codes) - set(active.get((a, b), ()))
        rejected = sum(any(values.get((code, i), (False,))[0] for i in (a, b)) for code in left)
        link.update(rejected=rejected, unused=len(left)-rejected)
        if not link["points"]:
            continue
        samples = []
        for code in active[a, b]:
            delta, index = max((math.hypot(*values[code, i][1]), i) for i in (a, b))
            samples.append((delta, code, index))
        samples.sort()
        peak, code, scene = samples[-1]
        link["fit"] = dict(median_px=median(row[0] for row in samples),
                           p90_px=samples[math.ceil(.9 * len(samples))-1][0],
                           max_px=peak, track=code, index=scene)
    adjusted["lost"] = lost


def compare(net, solved=None):
    size = len(net["images"])
    guided = (net.get("schedule") or {}).get("guided") or {}
    minimum = guided["options"]["minimum"] if guided else net["filters"]["min_pair"]
    frames = (guided.get("support") or {}).get("frames", ())
    sensors = [c.get("sensor") for c in frames] if len(frames) == size else [None]*size
    original, active = direct_links(net, solved)
    adjusted = None
    if solved is not None:
        sensors = [c["sensor"] for c in solved["cameras"]]
        adjusted = _stage(size, active, minimum, {g["anchor"] for g in solved["groups"]})
        _fit_evidence(original, active, adjusted, solved)
    from .control_support import spread
    before = _stage(size, original, minimum)
    spread(net, before, adjusted, original, active, solved)
    return dict(original=before, adjusted=adjusted, sensors=sensors, minimum=minimum)
