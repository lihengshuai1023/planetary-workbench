"""Compare the evidence for all registered stereo pairs on one original grid window."""

CONFLICTS = ("cross", "nac", "shadowcam")
DECISION_CLASSES = ("unknown","unresolved","review_nac","review_shadowcam","candidate_nac","candidate_shadowcam")
RISK_FIELDS = ("no_raster", "angle", "sigma", "unknown_geometry", "isolated_spike",
               "dispersion", "ray_or_lr")


def classify(raw,valid,codes):
    """Index frozen classes without guessing missing or ambiguous codes."""
    import numpy as np
    out=np.zeros(valid.shape,dtype="u1")
    for i,name in enumerate(DECISION_CLASSES[1:],1):
        code=codes.get(name)
        if type(code) is int and 0<code<2**31 and list(codes.values()).count(code)==1:
            out[valid&(raw==code)]=i
    return out


def request(view, tid, rid, data):
    from .domain import ValidationError
    from .result_view import check_keys
    from .production_rematch import _target

    check_keys(data, ("version", "layer", "window", "region"))
    region = data["region"]
    if not isinstance(data["version"], str) or not data["version"] or region not in ("area", *CONFLICTS):
        raise ValidationError("请重新选择要核对的融合范围")
    book = view.books.get(tid, rid, data["version"])
    selected = book.layer(data["layer"])
    groups = book.snap.get("groups")
    if (selected["role"] != "product" or selected["kind"] not in ("dem", "terrain_pair")
            or book.snap["options"]["mode"] != "terrain_fusion" or "rework" in book.snap
            or "merged" not in book.steps or not groups):
        raise ValidationError("请在保留了逐对质检图的融合成果中选择窗口")
    key = selected["grid"]
    grid = book.grids[key]
    win = data["window"]
    if (not isinstance(win, list) or len(win) != 4 or any(type(v) is not int or v < 0 for v in win)
            or not min(win[2:]) or win[0]+win[2] > grid["width"] or win[1]+win[3] > grid["height"]):
        raise ValidationError("请在原图范围内选择非空的整格窗口")
    cells = win[2]*win[3]
    if cells > 1024**2 or cells*len(groups) > 16*1024**2:
        raise ValidationError("对比范围较大，请从「定位风险区域」选择局部窗口，或缩小框选范围")

    files = []
    def fetch(step, role):
        link = step+"/"+role
        rec = book.entry(link)
        if rec["layer"]["grid"] != key:
            raise ValidationError("像对和融合成果网格不一致，请重新核对原图")
        files.append(link)
        return rec

    pairs = []
    for group in groups:
        step = "review-"+group["id"]
        if step not in book.steps or step+"/product" not in book.layers:
            raise ValidationError("部分像对的原始质检图已不可用，请重新核对父版本")
        item = dict(id=group["id"], product=fetch(step, "product"))
        if step+"/accepted" in book.layers:
            item["points"] = fetch(step, "accepted")
        flags = book.steps[step]["result"].get("screening", {}).get("flags", {})
        fields = [flags.get(k) for k in RISK_FIELDS]
        if (step+"/risks" in book.layers and
                all(type(n) is int and 0 < n < 2**32 and not n & (n-1) for n in fields)
                and len(set(fields)) == len(fields)):
            item.update(risks=fetch(step, "risks"), flags={k: flags[k] for k in RISK_FIELDS})
        pairs.append(item)
    req = dict(action="pair_window", grid=grid, window=win, region=region, pairs=pairs)
    if region != "area":
        flag = _target(book.steps.values(), dict(pair=groups[0]["id"], strategy=region))
        req.update(mask=fetch("merged", "risks"), bit=flag["include"])
    if region == "cross":
        req["evidence"] = {name: fetch("merged", name) for name in
                           ("difference","decision","nac_reason","shadowcam_reason")
                           if "merged/"+name in book.layers}
        fusion = book.steps["merged"]["result"].get("fusion", {})
        req["decisions"] = (fusion.get("weighting") or {}).get("decisions", {})
    result = view.analysis.run(view.prefix(), req, seconds=60)
    book.verify()
    book.file(data["layer"])
    for ref in files:
        book.file(ref)
    return result


def evaluate(req):
    """Run only in the isolated GDAL reader. Never infer support from the DEM alone."""
    import numpy as np
    import result_raster as rr

    win = req["window"]
    active = rr.area_for(req["grid"], win)
    area = int(active.sum())
    if req["region"] != "area":
        risk, ok = rr.read(req["mask"], win)
        active &= (np.where(ok, risk, 0).astype("u4") & req["bit"]) != 0
    n = int(active.sum())
    if not n:
        raise ValueError("范围中没有目标格，请切换到当前框全部格，或重新选区")
    rows = []
    for pair in req["pairs"]:
        inside = rr.read(pair["product"], win)[1] & active
        kept = int(inside.sum())
        row = dict(id=pair["id"], valid=kept, missing=n-kept, direct=None, indirect=None,
                   points_unknown=kept, weak=None, abnormal=None, no_raster=None,
                   unknown_geometry=None, evidence_unknown=n)
        if "points" in pair:
            points, known = rr.read(pair["points"], win)
            known &= inside & (points >= 0)
            row.update(direct=int((known & (points > 0)).sum()), indirect=int((known & (points == 0)).sum()),
                       points_unknown=kept-int(known.sum()))
        if "risks" in pair:
            values, known = rr.read(pair["risks"], win)
            flags = np.where(known, values, 0).astype("u4")
            def has(*keys):
                return (flags & sum(pair["flags"][k] for k in keys)) != 0
            missing = has("no_raster") & active
            orig = active & known & ~missing
            row.update(no_raster=int(missing.sum()), evidence_unknown=n-int((known & active).sum()),
                       unknown_geometry=int((orig & has("unknown_geometry")).sum()),
                       weak=int((orig & has("angle", "sigma")).sum()),
                       abnormal=int((orig & has("isolated_spike", "dispersion", "ray_or_lr")).sum()))
        rows.append(row)
    result = dict(region=req["region"], window=win, area=area, total=n, pairs=rows)
    if req["region"] == "cross" and req.get("evidence"):
        result["conflicts"] = _conflicts(req, active)
    return result


def _conflicts(req, active):
    """Describe only frozen cross-source conflicts, including those lacking a decision."""
    import numpy as np
    import result_raster as rr

    evidence, win = req["evidence"], req["window"]
    count = int(active.sum())
    out = dict(decisions=[], reasons={}, unknown=count)
    delta = np.full(active.shape, np.nan)
    if "difference" in evidence:
        values, ok = rr.read(evidence["difference"], win)
        keep = ok & active
        delta[keep] = values[keep]
        z = delta[keep]
        if z.size:
            out["difference"] = dict(count=len(z), median=float(np.median(z)),
                                     p90_abs=float(np.percentile(np.abs(z),90)))
    def describe(mask):
        # Fall back to the first cell only when no signed differences were recorded.
        eligible = mask & np.isfinite(delta)
        idx = np.argmax(np.where(eligible, np.abs(delta), -1)) if eligible.any() else np.argmax(mask)
        y, x = np.unravel_index(idx, active.shape)
        return dict(cells=int(mask.sum()), row=win[1]+int(y), column=win[0]+int(x),
                    delta=float(delta[y,x]) if eligible[y,x] else None)

    if "decision" in evidence:
        decisions, ok = rr.read(evidence["decision"], win)
        classes=classify(decisions,ok&active,req.get("decisions", {}))
        for i,name in enumerate(DECISION_CLASSES[1:],1):
            mask = classes==i
            if mask.any():
                out["decisions"].append(dict(kind=name, **describe(mask)))
        out["unknown"] = int((active&(classes==0)).sum())
    for sensor in ("nac","shadowcam"):
        item = evidence.get(sensor+"_reason")
        if item is None:
            continue
        raw, ok = rr.read(item, win)
        measured = active & ok & (raw >= 0) & (raw <= 2**32-1) & (raw == np.floor(raw))
        flags = np.where(measured,raw,0).astype("u4")
        reasons = []
        for key, title in item["layer"]["bits"].items():
            bit = int(key)
            if not 0 < bit < 2**32 or bit & (bit-1):
                continue
            mask = (flags & bit) != 0
            if mask.any():
                reasons.append(dict(title=title, **describe(mask)))
        out["reasons"][sensor] = dict(unknown=count-int(measured.sum()),
                                     items=sorted(reasons,key=lambda r:-r["cells"]))
    return out
