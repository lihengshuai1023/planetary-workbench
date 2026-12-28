"""Same-shot height evidence for a verified stereo pair. No new tests or adjustments."""
import csv
import math

from .auditstate import fingerprint
from .height_orbits import MAX_BYTES, MAX_ROWS, MAX_ORBITS, breakdown
from .result_view import spot_limit

_ERRORS = (OSError, ValueError, IndexError, TypeError, KeyError, AttributeError,
           OverflowError, RecursionError, csv.Error)


def _entry(proof, step):
    # Never choose among competing checks on the user's behalf.
    items = [r for r in proof["vertical"] if r["step"] == step]
    if len(items) != 1 or step in proof["incomplete"]:
        return None
    r = items[0]
    if (r.get("comparison_only") is not True or r["status"] != "tuning" or
            r["purpose"] != "tune" or r.get("sampling_source") not in ("matched", "snapshot") or
            r.get("stats_conflict") or r.get("external") or not 1 <= r["orbits"] <= MAX_ORBITS or
            not 2 <= r["n"] <= r["total"] <= MAX_ROWS):
        return None
    return r


def eligible(proof, step):
    """Do not look up more runs when the current check is absent or ambiguous."""
    try:
        return bool(proof and _entry(proof, step))
    except _ERRORS:
        return False


def first_pair(views, current, peers, step, proof, adjusted):
    """Discover checks once for the bounded set of verified geometries."""
    from .delivery_plan import checks
    by_parent = {p.rid: [] for p in peers}
    for info in checks(views, peers):
        if info["step"] == step and info["parent"] in by_parent:
            by_parent[info["parent"]].append(info)
    for peer in peers:
        entries = by_parent[peer.rid]
        if len(entries) != 1:
            continue
        values = paired(views, current, peer, step, proof, adjusted, discovered=entries)
        if values:
            return peer.rid, values
    return None


def _load(views, parent, info):
    from .delivery_plan import _check_book

    book = _check_book(views, parent.tid, info)
    snap = book.snap
    step = book.steps["residuals"]
    source = parent.steps[info["step"]]
    valid = source["result"]["raster"].get("valid_pixels")
    if type(valid) is not int or valid < 1:
        return None
    ref = snap["upstream"]
    opts = snap["options"]
    layer = step["result"]["validation"]["layers"][0]
    laser = snap["laser"]
    table, = [r for r in step["files"] if r["role"] == "spots"]
    if (info["parent"] != parent.rid or opts["parent_id"] != parent.rid or opts["step_id"] != source["id"] or
            ref["id"] != parent.rid or ref["hash"] != parent.state["hash"] or
            ref["reports"][source["id"]] != fingerprint(source) or
            layer["sha256"] != parent.layer(source["id"]+"/product")["sha256"] or
            laser.get("comparison_only") is not True or not 0 < table["size"] <= MAX_BYTES):
        return None
    return book


def paired(views, current, peer, step, proof, adjusted, *, discovered=None):
    """Only small, unique comparison-only checks. Always unadjusted → adjusted."""
    from . import result_review
    try:
        first = _entry(proof, step)
        if first is None:
            return None
        evidence = (result_review.quality(views, peer, {step}) if discovered is None else
                    result_review.quality(views, peer, {step}, discovered=discovered))
        second = _entry(evidence, step)
        if not second or first["id"] == second["id"] or first["total"] != second["total"]:
            return None
        a, b = _load(views, current, first), _load(views, peer, second)
        if not a or not b or spot_limit(a.snap, b.snap, "product"):
            return None
        # Only read the two bounded CSVs after both snapshots agree.
        if not all(breakdown(book.path, book.snap, book.steps["residuals"], single=True) for book in (a,b)):
            return None
        if adjusted:
            a,b,first,second = b,a,second,first
        laser = a.snap["laser"]
        # Use the same identity, row, missing-value and tolerance rules as the map.
        # This path never opens DEMs or requires the scientific runtime on startup.
        from .result_spots import compare
        data = compare(dict(n=laser["n"], orbits=laser["orbits"], purpose="tune",
                            comparison_only=True, external=False, diameter=first["diameter_m"],
                            tables=[a.spot_table("residuals"), b.spot_table("residuals")]), brief=True)
        row = data["layers"][0]
        n = row["common"]
        if (n < 2 or row["role"] != "product" or row["lost"]+n != first["n"] or
                row["gained"]+n != second["n"] or n+row["lost"]+row["gained"]+row["neither"] != laser["n"]):
            return None
        for book, info, key in ((a,first,"a"),(b,second,"b")):
            value = row[key]["rmse"]
            if (not math.isfinite(value) or n == info["n"] and
                    not math.isclose(value, info["rmse"], rel_tol=1e-9, abs_tol=1e-6)):
                return None
            book.verify()
        peer.verify()
        def origin(book):
            file, = [f for f in book.steps["residuals"]["files"] if f["role"] == "spots"]
            return dict(id=book.rid, version=book.version, plan=book.state["hash"], table=file["sha256"])
        return dict(before=origin(a), after=origin(b),
                    count=laser["n"], common=n, orbits=row["orbits"], diameter_m=first["diameter_m"],
                    before_m=row["a"]["rmse"], after_m=row["b"]["rmse"],
                    better=row["better"], worse=row["worse"])
    except _ERRORS:
        return None
