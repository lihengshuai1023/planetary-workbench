"""Small, read-only breakdown of registered LOLA samples by orbit."""
from collections import Counter
import csv
import hashlib
import io
import math

from .auditstate import fingerprint
from .height_sampling import sampling
from .laser_points import _frame_key

MAX_ROWS = 4096
MAX_BYTES = 2 * 1024 * 1024
MAX_ORBITS = 64


def _summarize(values):
    n = len(values)
    if not n:
        return dict(valid=0, bias_m=None, rmse_m=None, peak_m=None)
    return dict(valid=n, bias_m=math.fsum(values)/n,
                rmse_m=math.sqrt(math.fsum(x*x for x in values)/n),
                peak_m=max(map(abs,values)))


def _parse(data, main, laser, min_tracks):
    tracks = laser["orbits"]
    reader = csv.DictReader(io.StringIO(data.decode("utf-8-sig"), newline=""), strict=True)
    names = reader.fieldnames
    if not names or len(set(names)) != len(names):
        return None
    values, counts, seen, states = {}, Counter(), set(), Counter()
    all_values = []
    for row in reader:
        ident, group = row["id"], int(row["orbit"])
        if (None in row or len(seen) >= main["count"] or not 0 < group < 2**53 or
                ident in seen or not row["utc"] or ident != _frame_key(row["utc"],int(row["channel"])) or
                int(row["quality"]) != 0 or not 1 <= int(row["channel"]) <= 5):
            return None
        seen.add(ident)
        counts[group] += 1
        bucket = values.setdefault(group, [])
        state = row["product_status"]
        states[state] += 1
        dem, error = row["product_height_m"], row["product_dem_minus_lola_m"]
        if state == "valid":
            z = float(error)
            if not (math.isfinite(z) and math.isclose(float(dem)-float(row["height"]),z,
                                                       rel_tol=0,abs_tol=1.e-6)):
                return None
            bucket.append(z)
            all_values.append(z)
        elif state not in ("outside","edge","missing_cell","missing_neighbour") or error or dem:
            return None
    # Frozen split order is ascending, including orbits with zero valid samples.
    if "orbit_version" in laser and laser["orbit_version"] != fingerprint(sorted(counts)):
        return None
    total = _summarize(all_values)
    stats = main["stats"]
    used = sum(bool(v) for v in values.values())
    checks = dict(bias=total["bias_m"], rmse=total["rmse_m"],
                  minimum=min(all_values), maximum=max(all_values))
    if (len(seen) != main["count"] or total["valid"] != main["valid"] or
            total["valid"] != stats["n"] or used != stats["orbits"] or
            len(counts) != tracks or used < min_tracks or
            any(states[k] != main["reasons"][k] for k in ("valid","outside","edge","missing_cell","missing_neighbour")) or
            any(type(stats[k]) not in (float,int) or not math.isclose(v,stats[k],rel_tol=1.e-9,abs_tol=1.e-6)
                for k,v in checks.items())):
        return None
    rows = [dict(orbit=k, count=counts[k], **_summarize(values[k])) for k in sorted(values)]
    rows.sort(key=lambda r:(-r["valid"],r["orbit"]))
    biases = [row["bias_m"] for row in rows if row["valid"]]
    low = sum(x < 0 for x in biases)
    high = sum(x > 0 for x in biases)
    single = sum(row["valid"]==1 for row in rows)
    parts = []
    if max(low,high) == used:
        parts.append(f"{used} 条轨道上的 DEM 平均高差均为" + ("负" if low == used else "正"))
    elif low and high:
        parts.append(f"分轨平均高差 · {low} 轨为负，{high} 轨为正")
    top = rows[0]["valid"]
    if 2*top > total["valid"]:
        parts.append(f"{rows[0]['orbit']} 轨提供了 {top}/{total['valid']} 个有效点")
    elif used >= 4 and (top + rows[1]["valid"])*5 >= total["valid"]*4:
        parts.append(f"两条轨道提供了 {top+rows[1]['valid']}/{total['valid']} 个有效点")
    if single:
        parts.append(f"有 {single} 条轨道仅 1 个有效点")
    return dict(count=main["count"],valid=total["valid"],used=used,
                note="。".join(parts)+("。" if parts else ""),rows=rows)


def breakdown(run, snapshot, step, *, single=False):
    """Return only a bounded and internally consistent summary. Never change a verdict."""
    from .production import artifact, directory
    from .result_report import height_count_conflict

    try:
        min_tracks = 1 if single else 2
        opts, laser = snapshot["options"], snapshot["laser"]
        report = step["result"]["validation"]
        main = report["layers"][0]
        tracks = laser["orbits"]
        if (opts["mode"] != "height_check" or step["kind"] != "height_check" or
                laser["kind"] not in ("csv","ode") or opts.get("external") or "external" in report or
                main["role"] != "product" or type(tracks) is not int or not min_tracks <= tracks <= MAX_ORBITS or
                type(laser["n"]) is not int or laser["n"] != main["count"] or not 2 <= main["count"] <= MAX_ROWS or
                opts["purpose"] != laser["purpose"] or opts["purpose"] != report["purpose"] or
                opts["collection"] != laser["collection"] or
                height_count_conflict(main,candidates=(tracks,)) or main["valid"] < 2 or
                sampling(opts, report)["sampling_source"] not in ("matched","snapshot")):
            return None
        frozen = snapshot.get("validation", {})
        if "assessment" in frozen and (not frozen["assessment"] or report["assessment"] != frozen["assessment"]):
            return None
        if "layers" in snapshot:
            source = snapshot["layers"][0]
            if source.get("role") != main["role"] or not source.get("sha256") or source["sha256"] != main["sha256"]:
                return None
        file, = [f for f in step["files"] if f["role"] == "spots"]
        size = file["size"]
        if (file["name"] != "spot-residuals.csv" or type(size) is not int or
                not 0 < size <= MAX_BYTES or file["attrs"][2] != size):
            return None
        folder = directory(directory(run,"results"),step["id"])
        with artifact(folder,file).open("rb") as fp:
            raw = fp.read(size + 1)
        if len(raw) != size or hashlib.sha256(raw).hexdigest() != file["sha256"]:
            return None
        return _parse(raw,main,laser,min_tracks)
    except (OSError,AttributeError,TypeError,IndexError,KeyError,ValueError,OverflowError,csv.Error):
        return None

