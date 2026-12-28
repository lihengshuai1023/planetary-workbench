"""Compare two frozen camera replays on exactly the same target measurements.

Missing measurements count towards availability, never towards precision. The
statistics here are differences of two-dimensional *relative* residuals, not
absolute checks or a way to select a production camera automatically.
"""
from collections import Counter, defaultdict
import csv
import io
import math

from . import joint_diagnostics as diagnostics, joint_support
from .domain import ValidationError
from .joint_transfer import require


def compatible(first, second):
    a, b = first["plan"], second["plan"]
    require(a["source"]["id"] != b["source"]["id"], "请选用两个不同的联合解。重复回读同一相机不构成版本对比")
    require(all(a[k] == b[k] for k in ("task_id","run_id","version","network_sha256","target_grid")),
            "两份复核没有使用同一个调参量测版本，请在当前网分别回读两个联合解")
    def camera_ids(plan):
        return [(s["target"],s["product"],s["raw"],s["current"]) for s in plan["scene_map"]]
    require(camera_ids(a) == camera_ids(b), "两版的底片、原相机或顺序不同，无法对照原像量测")
    require(first["surface"] == second["surface"], "两次回读使用的形状面不同，请先统一地形版本")
    r, s = first["result"], second["result"]
    require(all(r.get(k) == s.get(k) and r.get(k) for k in ("projection","region")),
            "两版的检验投影或研究区不同，请使用相同的投影和范围")
    require(all(t.get("scope") == "relative_tune_only" and
                t.get("locations") == "adjusted_endpoints" for t in (r,s)),
            "仅支持已保存两端位置的调参组复核，请重新回读相机")


def read(raw, data):
    records = {}
    products = [m["product"] for m in data["plan"]["scene_map"]]
    try:
        with io.TextIOWrapper(io.BytesIO(raw),encoding="utf-8-sig",newline="") as stream:
            for row in csv.DictReader(stream):
                a,b = (int(row["scene_"+k])-1 for k in "ab")
                if (row["purpose"] != "tune" or not 0 <= a < b < len(products)
                        or (row["product_a"],row["product_b"]) != (products[a],products[b])):
                    raise ValueError("inconsistent group")
                key = (row["track"],a,b)
                if key in records or not key[0] or row["sensor"] not in ("nac","shadowcam","cross"):
                    raise ValueError("duplicate or invalid identity")
                positions = tuple(float(row[t+"_"+i+"_1based"]) for i in "ab" for t in ("sample","line"))
                if not all(math.isfinite(v) and v >= 1 for v in positions):
                    raise ValueError("invalid observation")
                record = dict(status=row["status"],sensor=row["sensor"],positions=positions,
                              zone=row["zone"],envelope=row.get("envelope",""))
                if record["status"] == "used":
                    record["before"] = joint_support._vector(row,"before",1)
                    record["adjusted"] = joint_support._vector(row,"adjusted",1)
                    if record["before"] is None:
                        raise ValueError("missing original")
                    if record["adjusted"] is not None:
                        record["coords"] = [joint_support._point(row,k) for k in "ab"]
                records[key] = record
    except (ValueError, TypeError, KeyError, IndexError, csv.Error) as exc:
        raise ValidationError("逐点表的用途、影像顺序、坐标或地物编号不一致，无法可靠配对") from exc
    count = data["result"]["screened"]["groups"].get("all",{}).get("total",0)
    require(sum(r["status"]=="used" for r in records.values()) == count,
            "调参表与复核报告中的样本数量不符")
    return records


def reason(row):
    if row is None:
        return "omitted"
    if row["status"] != "used":
        return row["status"]
    return "used" if row.get("adjusted") is not None else "missing_adjusted"


def match(a, b):
    for key in sorted(a.keys() | b.keys()):
        first, second = a.get(key), b.get(key)
        if first and second:
            require(first["sensor"] == second["sensor"] and first["positions"] == second["positions"],
                    "同编号的原图量测或传感器不一致，请核对控制网版本")
            if first.get("before") is not None and second.get("before") is not None:
                require(math.dist(first["before"],second["before"]) <= 1.e-5,
                        "同一量测的原相机回读不一致，无法区分基准变化与解算变化")
        state = (reason(first),reason(second))
        row = first or second
        item = dict(track=key[0],edge=key[1:],sensor=row["sensor"],positions=row["positions"],
                    state=state,first=(first or {}).get("adjusted"),second=(second or {}).get("adjusted"),
                    envelopes=[(r or {}).get("envelope","") for r in (first,second)])
        if state == ("used","used"):
            zone = first["zone"] if first["zone"] == second["zone"] else "changed"
            item.update(coords=second["coords"],original_coords=first["coords"],zone=zone,nominal=first["before"],
                        delta=math.hypot(*item["second"])-math.hypot(*item["first"]))
        yield item


def summary(rows):
    shared = [r for r in rows if "delta" in r]
    first,second = (diagnostics.stats([r[k] for r in shared]) for k in ("first","second"))
    shorter = sum(r["delta"] < -1.e-6 for r in shared)
    longer = sum(r["delta"] > 1.e-6 for r in shared)
    n = len(shared)
    return dict(total=len(rows),common=n,tracks=len({r["track"] for r in shared}),
                scenes=len({i for r in shared for i in r["edge"]}),pairs=len({r["edge"] for r in shared}),
                only_first=sum(r["state"][0]=="used" for r in rows)-n,
                only_second=sum(r["state"][1]=="used" for r in rows)-n,
                neither=sum("used" not in r["state"] for r in rows),
                first=first,second=second,nominal=diagnostics.stats([r["nominal"] for r in shared]),
                delta_rmse=second["rmse"]-first["rmse"] if n else None,
                shorter=shorter,longer=longer,unchanged=n-shorter-longer)


def report(rows, n):
    sensors,scenes,zones = defaultdict(list),defaultdict(list),defaultdict(list)
    envelopes = defaultdict(list)
    for row in rows:
        sensors[row["sensor"]].append(row)
        for i in row["edge"]:
            scenes[i].append(row)
        if "delta" in row:
            zones[row["zone"]].append(row)
            first, second = row["envelopes"]
            if first not in ("both_within","one_beyond","both_beyond") or second not in (
                    "both_within","one_beyond","both_beyond"):
                group = "unknown"
            else:
                group = ("inside" if first == "both_within" else "outside") + "_" + (
                    "inside" if second == "both_within" else "outside")
            envelopes[group].append(row)

    def examples(sign):
        matches = [r for r in rows if sign*r.get("delta",0.)>1.e-6]
        matches.sort(key=lambda v:-sign*v["delta"])
        return [dict(track=r["track"],edge=r["edge"],coords=r["coords"],adjusted=r["second"],
                     previous=r["first"],sensor=r["sensor"],delta=r["delta"],location="B") for r in matches[:12]]

    return dict(groups={"all":summary(rows),**{k:summary(v) for k,v in sensors.items()}},
                sensitivity=diagnostics.sensitivity((r["track"],r["edge"],r["first"],r["second"])
                                                    for r in rows if "delta" in r),
                envelopes={k:summary(v) for k,v in envelopes.items()},
                scenes=[summary(scenes[i]) for i in range(n)],
                zones={k:summary(v) for k,v in zones.items()},
                shorter=examples(-1),longer=examples(1),
                exclusions=[dict(Counter(r["state"][i] for r in rows if r["state"][i]!="used"))
                            for i in (0,1)],absolute_accuracy="not_evaluated")


def export(rows, a, b):
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow(["network_sha256","solution_A","solution_B","purpose","track","sensor","product_a",
                     "product_b","sample_a_1based","line_a_1based","sample_b_1based","line_b_1based",
                     "A_status","B_status","A_envelope","B_envelope","A_dx_m","A_dy_m","B_dx_m","B_dy_m",
                     "common_delta_length_B_minus_A_m","common_zone","absolute_accuracy"])
    products = [m["product"] for m in b["scene_map"]]
    for r in rows:
        # Track strings have already passed the spreadsheet-safety escape on input.
        writer.writerow([b["network_sha256"],a["source"]["id"],b["source"]["id"],"tune",r["track"],r["sensor"],
                         *[products[i] for i in r["edge"]],*r["positions"],*r["state"],*r["envelopes"],
                         *(r["first"] or ("","")),*(r["second"] or ("","")),
                         r.get("delta",""),r.get("zone",""),"not_evaluated"])
    return stream.getvalue().encode("utf-8-sig")


def spatial(rows, scenes, opts, region, location):
    """Localize the same set of paired observations using either solution.

    Switching A/B changes the positions and their AOI classification only.
    The x/y vectors remain in frozen solution order, B minus A for changes.
    """
    active = []
    by_edge = defaultdict(list)
    by_scene = defaultdict(list)
    for r in rows:
        if ("delta" not in r or opts["group"] not in ("all",r["sensor"])
                or not all(i in r["edge"] for i in opts["focus"])):
            continue
        item = dict(track=r["track"],edge=r["edge"],sensor=r["sensor"],adjusted=r["second"],previous=r["first"],
                    delta=r["delta"],coords=r["coords"] if location=="B" else r["original_coords"],
                    block=None,zone="unknown",used=True,location=location)
        active.append(item)
        by_edge[item["edge"]].append(item)
        for i in item["edge"]:
            by_scene[i].append(item)
    cell = opts.get("cell")
    layout = joint_support._localize(active,region,opts["divisions"],cell)

    def statistics(group):
        zones = Counter(x["zone"] for x in group)
        return dict(used=len(group),total=len(group),points=len({x["track"] for x in group}),
                    inside=zones["inside"],outside=zones["outside"],boundary=zones["boundary"],unknown=zones["unknown"],
                    straddling=sum(x["zone"]=="inside" and x["block"] is None for x in group),
                    previous=diagnostics.stats([x["previous"] for x in group]),
                    adjusted=diagnostics.stats([x["adjusted"] for x in group]),
                    longer=sum(x["delta"] > 1.e-6 for x in group),shorter=sum(x["delta"] < -1.e-6 for x in group))
    markers = [r for r in active if cell is None or r["block"]==cell]
    markers.sort(key=lambda x:(-abs(x["delta"]),x["edge"],x["track"]))
    return dict(summary=statistics(active),options=opts,spatial=layout,region=region,scenes=scenes,
                contrast=location,markers=markers[:joint_support.SHOW_LIMIT],
                edges=[dict(edge=e,**statistics(v)) for e,v in sorted(by_edge.items())],
                by_scene=[dict(index=i,**statistics(by_scene[i])) for i in range(len(scenes))])
