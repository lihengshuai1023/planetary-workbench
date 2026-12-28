"""Read-only lineage review after editing or rescreening native measurements."""
from collections import defaultdict, deque

from .control_network import HEX, _state, _version
from .domain import ValidationError
from .production import directory, document, snapshot_for


def _observations(net):
    """Only the parameters that describe active measurements, never edit locks."""
    edits = net.get("overrides", {})
    counts = defaultdict(dict)
    for point in net["points"]:
        code = point["id"]
        item = edits.get(code, {})
        if item.get("status", "fit") != "fit":
            continue
        sigmas = {m["index"]: (m["sigma_x"],m["sigma_y"],m["rho"]) for m in item.get("measures", [])}
        for i,x,y in point["measures"]:
            counts[code][i] = (x,y,*sigmas.get(i,(1.,1.,0.)))
    held = {}
    for code, item in edits.items():
        if item.get("status") in ("tune","check"):
            held[code] = (item["status"], item.get("ground"),
                          {m["index"]: (m["sample"],m["line"],m["sigma_x"],m["sigma_y"],m["rho"])
                           for m in item["measures"] if m["active"]})
    return counts, held


def _pairs(net, fit):
    return {(p["left"],p["right"]): {m[6]: tuple(m[:4]) for m in p["matches"]
                                     if m[6] and not m[7] and m[6] in fit}
            for p in net["pairs"]}


def changes(before, after):
    """Versions share the same immutable source list; comparing ordinals is safe only then."""
    def sources(net):
        return [(r["id"],r.get("sha256"),r["width"],r["height"]) for r in net["images"]]
    if before["run_id"] != after["run_id"] or sources(before) != sources(after):
        raise ValidationError("父版原图或顺序不一致，不能推断变更范围")
    old, a = _observations(before)
    new, b = _observations(after)
    held = sum(a.get(k) != b.get(k) for k in a.keys() | b.keys())
    touched, tracks, edges = set(), set(), set()
    for code in old.keys() | new.keys():
        x, y = old.get(code, {}), new.get(code, {})
        ground = [net.get("overrides", {}).get(code, {}).get("ground") for net in (before,after)]
        if x == y and ground[0] == ground[1]:
            continue
        tracks.add(code)
        if x.keys() != y.keys() or ground[0] != ground[1]:
            touched.update(x.keys() | y.keys())
        else:
            touched.update(i for i in x if x[i] != y[i])
    p, q = _pairs(before,old), _pairs(after,new)
    for edge in p.keys() | q.keys():
        x, y = p.get(edge, {}), q.get(edge, {})
        if x != y:
            edges.add(edge)
        if x.keys() != y.keys():
            tracks.update(x.keys() ^ y.keys())
            touched.update(edge)
    return dict(direct=sorted(touched), fit_tracks=len(tracks), held_tracks=held,
                pairs=[list(e) for e in sorted(edges)])


def _solutions(owner, task, run, version, digest, direct, issues):
    from .joint_adjustment import _read, _work
    solutions = {}
    for item in owner.service.adjustments.history(task, run.name, refresh=False, issues=issues):
        if item.get("version") != version or item.get("status") != "succeeded":
            continue
        ident = item["id"]
        try:
            state, data = _read(_work(run, ident))
            if (state["version"] != version or state["network_sha256"] != digest
                    or state["solution_sha256"] != item["solution_sha256"]):
                raise ValidationError("来源版本不一致")
            # Even unchanged observations within a jointly adjusted group can
            # see a change in their solved camera. Anchors remain listed for review.
            groups = [g["ids"] for g in data["groups"] if direct.intersection(g["ids"])]
            if groups:
                solutions[ident] = dict(id=ident, sha256=state["solution_sha256"], groups=groups,
                                        indices=sorted({i for group in groups for i in group}))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            issues.append("相机解 "+ident[:8]+" 的来源或分组无法核验")
    return solutions


def _direct(snap, parent, digest, pairs, solutions):
    ids = {r["id"]: i for i,r in enumerate(parent["images"])}
    def same(ref):
        return ref.get("run_id") == parent["run_id"] and ref.get("version") == parent["version"]
    pair = snap.get("control_network") or {}
    if same(pair):
        if pair["sha256"] != digest:
            raise ValidationError("双景量测版本摘要不同")
        used = sorted(ids[r["id"]] for r in pair["images"])
        if used in pairs:
            return "pair", used
    sol = snap.get("camera_solution") or {}
    touched = set()
    for comp in sol.get("components", [sol]):
        binding = comp.get("binding") or {}
        if not same(binding):
            continue
        known = solutions.get(binding["id"])
        if not known:
            continue
        if comp["network_sha256"] != digest or binding["solution_sha256"] != known["sha256"]:
            raise ValidationError("相机版本摘要不同")
        # Component indices refer to slots in this production run, not
        # ordinals in the source network. Resolve by the registered image id.
        for slot in comp.get("indices", range(len(sol["updated"]))):
            camera = sol["updated"][slot]
            i = ids[camera["image_id"]]
            if i != camera["index"]:
                raise ValidationError("相机序号与影像不一致")
            if i in known["indices"]:
                touched.add(i)
    if touched:
        return "camera", sorted(touched)
    return None, []


def _production(root, task, parent, digest, pairs, solutions, issues):
    try:
        folder = directory(directory(root,"production"),task)
    except KeyError:
        return []
    records, hashes, downstream = {}, {}, defaultdict(list)
    hits = {}
    for item in sorted(folder.iterdir()):
        if not HEX.fullmatch(item.name):
            continue
        try:
            path = directory(folder, item.name)
            state = document(path/"state.json")
            snap = snapshot_for(path,state)
            kind, indices = _direct(snap,parent,digest,pairs,solutions)
            links = [snap.get("upstream"), *snap.get("additional_parents", [])]
            for op in ("rework","refresh","rematch"):
                if op in snap:
                    links.append(snap[op].get("source"))
            links = [(v["id"],v["hash"]) for v in links if v]
            record = dict(id=item.name, hash=state["hash"], status=state["status"],
                          title=snap.get("title") or snap["options"]["mode"])
            hashes[item.name] = state["hash"]
            records[item.name] = record
            if kind:
                hits[item.name] = dict(record, kind=kind, indices=indices)
            for key in links:
                downstream[key].append(item.name)
        except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError):
            issues.append("运行 "+item.name[:8]+" 的快照或版本关系无法核验")
    queue = deque(hits)
    while queue:
        ident = queue.popleft()
        for child in downstream[ident,hashes[ident]]:
            if child not in hits:
                hits[child] = dict(records[child], kind="derived", via=ident)
                queue.append(child)
    for ident, token in downstream:
        if ident in hits and hashes[ident] != token:
            issues.append("有下游引用 "+ident[:8]+" 的其他摘要，未计入该引用")
    return list(hits.values())


def inspect(owner, task, run, net):
    if not net.get("base_version") or net["base_version"] == net["version"]:
        raise ValidationError("此量测版本没有可对比的父版")
    parent, digest = _version(run, _state(run, refresh=False), net["base_version"])
    report = changes(parent,net)
    issues, runs, solutions = [], [], {}
    if report["direct"]:
        solutions = _solutions(owner, task, run, parent["version"], digest, set(report["direct"]), issues)
        runs = _production(owner.service.store.data_dir,task,parent,digest,report["pairs"],solutions,issues)
    return dict(report, version=net["version"], parent=parent["version"],
                solutions=list(solutions.values()), runs=runs, issues=issues)
