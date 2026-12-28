"""Frozen terrain-guided observations carried across a supplemental run."""
from collections import Counter

from . import control_measurements as cm
from .auditstate import fingerprint
from .domain import ValidationError


def protected(track):
    """Do not extend reviewed, split, locked or reassigned points automatically."""
    return (track["locked"] or track.get("ground") is not None or
            track.get("evidence", {}).get("purpose") != track["purpose"] or
            len(track["links"]) != 1 + len(track.get("edge_evidence", ())) or
            track.get("status") != track["purpose"] or
            any(m["locked"] or not m["active"] or m["source"] != "guided" or
                (m["sigma_x"], m["sigma_y"], m["rho"]) != (1., 1., 0.)
                for m in track["measures"]))


def describe(net):
    tracks = net.get("overrides", {})
    if (net.get("measurement_schema") != 2 or not net.get("frames")
            or not net.get("schedule", {}).get("guided")
            or net.get("excluded_measures")
            or any(p["id"] not in tracks for p in net["points"])):
        raise ValidationError("原量测身份或排除依据不完整，请打开初始自动构网版本补试")
    cm.verify_pixel_roles(tracks, net["points"])
    identities = set()
    counts = Counter()
    for code, t in tracks.items():
        if t["track_id"] != code:
            raise ValidationError("同名点编号不一致，无法继承")
        for m in t["measures"]:
            key = m["measure_id"]
            if key in identities or m["scene_id"] != net["images"][m["index"]]["id"]:
                raise ValidationError("量测编号重复或所属影像不一致，无法继承")
            identities.add(key)
            counts["inactive"] += int(not m["active"])
        counts["locked"] += int(t["locked"] or any(m["locked"] for m in t["measures"]))
        counts["protected"] += int(protected(t))
        counts["fit_links"] += len(t["links"]) if t["purpose"] == "fit" else 0
    return dict(tracks=len(tracks), measures=len(identities), locked=counts["locked"],
                inactive=counts["inactive"], protected=counts["protected"],
                fit_links=counts["fit_links"], frames=fingerprint(net["frames"]))


def failures(schedule):
    """All unsuccessful scheduled pairs, including those outside the latest branch."""
    return [[p["left"],p["right"]] for p in schedule["pairs"]
            if p["planned"] and p.get("failure") is not None]


def attempts(summary):
    return summary["links"] + summary.get("densify", []) + summary.get("retry", [])


def retry(plan, net, sha):
    """Freeze the selected version as parent, never the branch it descended from."""
    from .selection_bridges import topology

    if not net.get("schedule", {}).get("guided") or "pairs" not in net["schedule"]:
        raise ValidationError("所选版本缺少地形辅助像对记录，无法确认重试范围，请保留原网并另行构建")
    pairs = failures(net["schedule"])
    if not pairs:
        raise ValidationError("所选版本没有待重试的失败像对，请在质量详情中核对连接")
    schedule = plan["schedule"]
    def planned(s):
        return [(p["left"], p["right"], bool(p.get("denser"))) for p in s["pairs"] if p["planned"]]
    if planned(schedule) != planned(net["schedule"]):
        raise ValidationError("所选版本与原方案的像对范围或加密设置不同，无法继承")
    measured = {(p["left"],p["right"]) for p in net["pairs"] if p["kept"]}
    current = topology(range(len(plan["images"])), measured)
    summary = dict(parent=plan["id"], version=net["version"], sha256=sha, links=[],
                   retry=pairs, current=current, previous_max=plan["guided"]["options"]["maximum"])
    prepare(plan, net, summary)
    schedule["supplement"] = summary


def prepare(plan, net, summary):
    """Only new, explicitly requested pairs need matching. Never trim frozen rows."""
    info = describe(net)
    remaining = (25000-info["fit_links"]) // len(attempts(summary))
    if remaining < plan["guided"]["options"]["minimum"]:
        raise ValidationError("保留原量测后拟合点预算不足，请减少补试像对")
    cap = min(remaining, summary["previous_max"])
    plan["schedule"]["max_matches"] = summary["maximum"] = cap
    plan["schedule"]["guided"]["options"]["maximum"] = plan["guided"]["options"]["maximum"] = cap
    plan["filters"] = dict(net["filters"])
    summary["inherit"] = info


def reopen(run, plan, images):
    """Verify both the on-disk parent and the actual newly opened native frames."""
    from .control_network import _run, _state, _version
    branch = plan["schedule"]["supplement"]
    parent = _run(run.parents[2], plan["task_id"], branch["parent"])
    old, sha = _version(parent, _state(parent, refresh=False), branch["version"])
    if sha != branch["sha256"] or describe(old) != branch["inherit"]:
        raise ValidationError("补试父版本或量测已变化，请重新核对并预览")
    if "retry" in branch and attempts(branch) != failures(old["schedule"]):
        raise ValidationError("重试范围与父版本失败像对不一致，未继承量测")
    if [cm.frame(i) for i in images] != old["frames"]:
        raise ValidationError("原像、相机或景序与父版本不一致，未继承量测")
    inherited = old["schedule"]["guided"]
    src = plan["guided"]
    if (inherited.get("source") != src["run_sha256"] or
            inherited.get("terrain") != src["terrain"]["sha256"] or
            inherited.get("ortho") != [o["sha256"] for o in src["ortho"]]):
        raise ValidationError("相机正射或地形版本不一致，未继承量测")
    original = {(p["left"],p["right"]):p for p in old["schedule"]["pairs"]}
    for edge in plan["schedule"]["pairs"]:
        previous = original[edge["left"],edge["right"]]
        if previous["planned"]:
            for key in ("measured","held","check","tune","proposed","accepted_methods",
                        "rejected","failure","revisit","craters"):
                if key in previous:
                    edge[key] = previous[key]
    return old["overrides"]


def conflict(rows, reason, codes, pair, proposal):
    rows.append(dict(reason=reason, tracks=sorted(codes), pair=list(pair),
                     purpose=proposal["purpose"], method=proposal["method"],
                     native=[m[:2] for m in proposal["native"]]))


def review(net, page):
    rows = net.get("supplement_conflicts", [])
    if type(page) is not int or page < 0 or page * 25 >= len(rows):
        raise ValidationError("请选择本次补试的冲突记录页")
    return dict(page=page, total=len(rows), items=rows[page*25:(page+1)*25])
