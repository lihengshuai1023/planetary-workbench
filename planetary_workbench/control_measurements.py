"""Immutable point/measure edits over the initial matcher output.

Coordinates are sample, line with the first pixel centre at (0, 0).  A raster
measurement is not a camera observation until its image frame is verified.
Only fit tracks with independently observed endpoints reach the legacy pair API.
"""
from collections import Counter
from copy import deepcopy
import math
import re
import uuid

from . import control_graph as graph
from .auditstate import fingerprint
from . import control_reference as ref
from .domain import ValidationError
from .selection_bridges import topology

PURPOSES = {"fit": "拟合", "tune": "调参", "check": "终检"}
MUTABLE = ("sample", "line", "active", "locked", "sigma_x", "sigma_y", "rho")


def frame(image):
    return dict(scene_id=image["id"], image_sha256=image.get("sha256"),
                size=[image["width"], image["height"]], product=image.get("product"),
                coordinates=image.get("space", "unverified_raster"),
                camera_version=image.get("camera_version"), origin="pixel_center_zero_based")


def measure(network, code, i, x, y, source="auto"):
    scene = network["images"][i]
    return dict(measure_id="Q"+fingerprint([network["run_id"], code, scene["id"]])[:20],
                scene_id=scene["id"], index=i, sample=x, line=y, initial=[x, y], source=source,
                active=True, locked=False, sigma_x=1., sigma_y=1., rho=0.)


def record(network, code):
    """Read-only adapter for old, compact and edited versions."""
    if code is None:
        return dict(track_id="M"+uuid.uuid4().hex[:20], kind="tie", purpose="fit",
                    locked=False, measures=[], links=[], origin=None)
    if not isinstance(code, str) or len(code) > 32:
        raise ValidationError("请指定当前版本中的同名点")
    if code in network.get("overrides", {}):
        return deepcopy(network["overrides"][code])
    point = next((p for p in network["points"] if p["id"] == code), None)
    if not point:
        raise ValidationError("此点不属于当前控制网版本，请重新选择")
    links = [[p["left"], p["right"]] for p in network["pairs"] if
             any(m[6] == code and not m[7] for m in p["matches"])]
    return dict(track_id=code, kind="tie", purpose="fit", locked=False,
                measures=[measure(network, code, *m) for m in point["measures"]], links=links,
                origin=network["version"])


def validate_xy(img, x, y):
    if not (graph._number(x, 0, img["width"]-1) and graph._number(y, 0, img["height"]-1)):
        raise ValidationError(f"{img['name']} 的列、行须在 0–{img['width']-1}、0–{img['height']-1} 之间")


def _update(network, body):
    if not isinstance(body, dict) or set(body)-{"ground"} != {"track_id", "purpose", "locked", "measures", "links", "new"}:
        raise ValidationError("需要同名点编号、用途、编辑锁、量测和直接连接记录")
    code = body["track_id"]
    if type(body["new"]) is not bool or not isinstance(code, str):
        raise ValidationError("同名点编号无效")
    if body["new"]:
        if (not re.fullmatch("M[a-f0-9]{20}", code) or code in network.get("overrides", {})
                or any(p["id"] == code for p in network["points"])):
            raise ValidationError("新点编号无效或已使用，请重新新增")
        old = dict(record(network, None), track_id=code)
    else:
        old = record(network, code)
    n = len(network["images"])
    if not isinstance(body["purpose"], str) or body["purpose"] not in PURPOSES or type(body["locked"]) is not bool:
        raise ValidationError("同名点用途或编辑锁无效")
    if old.get("spatial_role") and old["spatial_role"]!=body["purpose"]:
        raise ValidationError("此轨迹按空间格固定用途，可停用错误量测。更改分组请在地形辅助构网中另建版本")
    ground=ref.normalize(body.get("ground",old.get("ground")))
    minimum=1 if ground and ground["kind"]=="xyz" else 2
    rows = body["measures"]
    if not isinstance(rows, list) or not minimum <= len(rows) <= n:
        raise ValidationError("同名点需要至少两幅影像的独立量测")
    previous = {m["index"]: m for m in old["measures"]}
    updated = {}
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"index", *MUTABLE}:
            raise ValidationError("量测字段不完整或包含未知来源字段")
        i = row["index"]
        if type(i) is not int or not 0 <= i < n or i in updated:
            raise ValidationError("同一地物在每景只能有一次量测，请检查影像序号")
        x, y = row["sample"], row["line"]
        validate_xy(network["images"][i], x, y)
        if not all(type(row[k]) is bool for k in ("active", "locked")):
            raise ValidationError("量测启用或编辑锁无效")
        if not all(graph._number(row[k], .001, 1000) for k in ("sigma_x", "sigma_y")) or not graph._number(row["rho"], -.999, .999):
            raise ValidationError("列、行标准差须为 0.001–1000 像素，相关系数须在 ±0.999 内")
        before = previous.get(i)
        if before and before["locked"] and any(row[k] != before[k] for k in MUTABLE if k != "locked"):
            raise ValidationError(f"第 {i+1} 景量测已锁定，请先单独解锁并另存")
        m = {**(before or measure(network, code, i, x, y, "manual")), **row}
        if before and (x, y) != (before["sample"], before["line"]):
            m["source"] = "edited"
        updated[i] = m
    if previous.keys() - updated.keys():
        raise ValidationError("请用停用保留量测历史，不能直接删除原记录")
    links = body["links"]
    if not isinstance(links, list) or len(links) > n*(n-1)//2:
        raise ValidationError("直接连接列表无效")
    edges = set()
    for link in links:
        if (not isinstance(link, list) or len(link) != 2 or
                any(type(i) is not int or i not in updated for i in link) or link[0] >= link[1]):
            raise ValidationError("仅可连接已逐景量测的不同影像")
        edges.add(tuple(link))
    if not edges.issuperset(map(tuple, old["links"])) or len(edges) != len(links):
        raise ValidationError("不能重复或删除已记录的直接连接，排除时请停用对应量测")
    if topology(updated, edges)["count"] > 1:
        raise ValidationError("新增量测需要指定经人工确认的对应景")
    result = dict(old, purpose=body["purpose"], locked=body["locked"],
                  measures=[updated[i] for i in sorted(updated)], links=[list(e) for e in sorted(edges)])
    if ground:
        result.update(kind=ground["kind"],ground=ground)
    else:
        result.pop("ground",None)
        result["kind"]="tie"
    if old["locked"] and dict(result, locked=True) != old:
        raise ValidationError("同名点已锁定，请先单独解锁并另存")
    if old == result:
        raise ValidationError("尚未更改量测、用途或编辑锁")
    if body["new"] and sum(m["active"] for m in updated.values()) < minimum:
        raise ValidationError("请启用足够的独立量测，只有外部三维地控可以使用单景")
    return result


def native_pixel(index, sample, line):
    """Index an observation by scene and native cell, without snapping coordinates."""
    return index, math.floor(sample + .5), math.floor(line + .5)


def observed_pixels(track):
    """An active edit reserves its original and its current measurement."""
    for m in track["measures"]:
        if m["active"]:
            yield native_pixel(m["index"], m["sample"], m["line"])
            if m.get("initial") is not None:
                yield native_pixel(m["index"], *m["initial"])


def verify_pixel_roles(records, points=()):
    """Keep held-out pixels separate, including automatic fit points in compact nets.

    Same-role subpixel measurements remain distinct. Exclude inactive tracks
    here so an old conflict can be repaired by disabling a measurement.
    """
    held = {}

    def check(pixel, code, role):
        other, use = held.get(pixel, (None, None))
        if other is not None and use != role:
            i, x, y = pixel
            raise ValidationError(f"第 {i+1} 景原像列 {x}、行 {y}（0 基）被 {other}（{PURPOSES[use]}）"
                                  f"与 {code}（{PURPOSES[role]}）跨用途复用。请核对初始与当前量测，整轨留出或停用重复量测")

    for code, t in records.items():
        role = t.get("status", t.get("purpose"))
        if role in ("tune", "check"):
            for pixel in observed_pixels(t):
                check(pixel, code, role)
                held.setdefault(pixel, (code, role))
    if not held:
        return
    for code, t in records.items():
        if t.get("status", t.get("purpose")) == "fit":
            for pixel in observed_pixels(t):
                check(pixel, code, "fit")
    for p in points:
        for m in p["measures"]:
            check(native_pixel(*m), p["id"], "fit")


def _reserved(records):
    ref.verify_unique(records)
    occupied = {}
    shared = {}
    for code, track in records.items():
        for m in track["measures"]:
            initial=tuple(m["initial"])
            for xy in (initial, (m["sample"], m["line"])):
                key = (m["index"], *xy)
                other = occupied.setdefault(key, code)
                # Only a shared original CSV observation in the same holdout
                # may be reused. Its source becomes "edited" after moving it.
                imported=(track["purpose"] in ("check","tune") and xy==initial
                          and (m["source"]=="csv" or m["source"]=="edited" and "reference" in track))
                if imported and other==code:
                    shared[key]=(track["origin"],track["purpose"])
                if other!=code and not (imported and shared.get(key)==(track["origin"],track["purpose"])):
                    raise ValidationError(f"第 {key[0]+1} 景的这个位置已由 {occupied[key]} 使用，请核对地物")
    return occupied


def _inverse(matrix):
    # 3 × 3 adjugate. The host process need not have NumPy.
    (a,b,c),(d,e,f),(g,h,i) = matrix
    inv = ((e*i-f*h,c*h-b*i,b*f-c*e), (f*g-d*i,a*i-c*g,c*d-a*f), (d*h-e*g,b*g-a*h,a*e-b*d))
    det = sum(v * inv[k][0] for k,v in enumerate(matrix[0]))
    if not det or not math.isfinite(det):
        return None
    return [[v/det for v in row] for row in inv]


def residual(matrix, left, right):
    """Maximum two-way error against the original model. No fresh camera claim."""
    if not matrix:
        return None
    inverse = _inverse(matrix)
    if inverse is None:
        return None
    errors = []
    for mat, (x,y), target in ((matrix, left, right), (inverse, right, left)):
        u, v, w = (a*x+b*y+c for a,b,c in mat)
        if abs(w) < 1e-10:
            return None
        errors.append(math.dist((u/w, v/w), target))
    return max(errors) if all(math.isfinite(v) for v in errors) else None


def _automatic(network, records):
    """Manual rows form a separate tail. Never feed those rows back into SIFT."""
    pairs = []
    for p in network["pairs"]:
        if p.get("only_manual"):
            continue
        rows = [m for m in p["matches"][:len(p["matches"])-p.get("manual_count", 0)] if m[6] not in records]
        pairs.append(dict(p, matches=rows, total=len(rows), manual_count=0))
    return dict(network, pairs=pairs, images=[dict(i) for i in network["images"]],
                points=[p for p in network["points"] if p["id"] not in records])


def _diagnostics(net):
    s, images, pairs = net["summary"], net["images"], net["pairs"]
    direct = topology(range(len(images)), ((p["left"], p["right"]) for p in pairs if p["kept"]))
    guided=(net.get("schedule") or {}).get("guided")
    minimum=guided["options"]["minimum"] if guided else net["filters"]["min_pair"]
    weak = [[p["left"], p["right"]] for p in pairs if 0 < p["kept"] < minimum]
    # A triangle closed by one physical point has no independent backup. Test
    # the incidence graph, separately from the graph of direct image links.
    counts = Counter()
    for p in pairs:
        for row in p["matches"]:
            if row[6]:
                counts[row[6]] += 1
    limits = [[math.inf, math.inf, -math.inf, -math.inf] for _ in images]
    incidence = []
    nodes = set(range(len(images)))
    for k, point in enumerate(net["points"], len(images)):
        for i, x, y in point["measures"]:
            minx,miny,maxx,maxy = limits[i]
            limits[i] = [min(x,minx),min(y,miny),max(x,maxx),max(y,maxy)]
            incidence.append((i, k))
        nodes.add(k)
    cuts = topology(nodes, incidence)["articulations"]
    cut_tracks = [net["points"][k-len(images)]["id"] for k in cuts if k >= len(images)]
    for img, box in zip(images, limits):
        img["support_box"] = None if not math.isfinite(box[0]) else box
        img["span_pct"] = [round(100*(box[j+2]-box[j])/max(img[key]-1,1),1)
                            for j,key in enumerate(("width","height"))] if img["support_box"] else [0,0]
    net["support"] = dict(**direct, below_minimum=weak, single_tracks=cut_tracks,
                          repeated_tracks=sum(n>1 for n in counts.values()))
    if guided:
        held,tuning=Counter(),Counter()
        for t in net.get("overrides",{}).values():
            if t.get("status") in ("check","tune"):
                active={m["index"] for m in t["measures"] if m["active"]}
                (held if t["status"]=="check" else tuning).update((a,b) for a,b in t["links"] if a in active and b in active)
        borderline,unchecked=[],[]
        for p in pairs:
            link=p["left"],p["right"]
            if p["kept"]==minimum:
                borderline.append(list(link))
            p["check_tracks"]=held[link]
            p["tune_tracks"]=tuning[link]
            if p["kept"] and not held[link]:
                unchecked.append(list(link))
        net["support"].update(at_minimum=borderline,without_checks=unchecked)
        if borderline:
            s["warnings"].append(f"{len(borderline)} 条连接恰好达到 {minimum} 点门槛，建议在其他位置增加连接点")
        if unchecked:
            s["warnings"].append(f"{len(unchecked)} 条连接没有可用终检留出点，无法单独检验其相对位置")
    if weak:
        s["warnings"].append(f"{len(weak)} 条人工参与的连接低于自动匹配点数门槛，请逐对复核")
    if cut_tracks:
        s["warnings"].append(f"{len(cut_tracks)} 个地物各自承担唯一连接，建议在其他位置增加独立同名点")
    # A two-image graph necessarily has a bridge. Keep that fact in support,
    # but distinguish it from missing holdouts and weak point support.
    if len(images) == 2 and direct["weak_edges"]:
        if not guided and not s.get("reviewed", {}).get("check"):
            s["warnings"].append("未留出终检点，不能仅凭拟合偏差判断两景的相对精度")
    elif direct["weak_edges"]:
        s["warnings"].append(f"{len(direct['weak_edges'])} 条连接缺少绕行路径，建议补选桥接影像")
    if direct["articulations"]:
        s["warnings"].append("移除单景可能分网，重点复核第 " +
                             "、".join(str(i+1) for i in direct["articulations"])+" 景")
    net["frames"] = [frame(image) for image in images]
    net["measurement_schema"] = 2
    return net


def _overlay(net, records, *, deactivating=False):
    pairs = {(p["left"],p["right"]):p for p in net["pairs"]}
    reviewed = Counter()
    for code, track in records.items():
        active = {m["index"]:[m["sample"],m["line"]] for m in track["measures"] if m["active"]}
        edges = [(a,b) for a,b in track["links"] if a in active and b in active]
        groups = topology(active, edges)["components"]
        track["groups"] = groups
        minimum=1 if track.get("ground",{}).get("kind")=="xyz" else 2
        track["status"] = status = ("inactive" if len(active) < minimum else "split" if len(groups) > 1 else track["purpose"])
        reviewed[status] += 1
        if status != "fit":
            continue
        net["points"].append(dict(id=code, measures=[[i,*xy] for i,xy in sorted(active.items())]))
        for a,b in edges:
            pair = pairs.get((a,b))
            if pair is None:
                pair = dict(left=a,right=b,model="manual",matrix=None,total=0,
                            note="地形辅助匹配" if track.get("evidence") else "导入原像量测" if track.get("method") else "仅人工量测",
                            only_manual=True,matches=[])
                pairs[a,b] = pair
            error = residual(pair["matrix"], active[a], active[b])
            pair["matches"].append([*active[a], *active[b], None, error, code, ""])
            pair["manual_count"] = pair.get("manual_count", 0)+1
            pair["total"] += 1
    remaining = None
    try:
        verify_pixel_roles(records, net["points"])
    except ValidationError as exc:
        if not deactivating:
            raise
        # Old versions may have several conflicts. Allow only removal of
        # active observations until every remaining conflict is resolved.
        remaining = str(exc)
    net["pairs"] = list(pairs.values())
    net["points"].sort(key=lambda p:p["id"])
    net["overrides"] = records
    net["summary"] = graph._summarize(net["images"], net["pairs"], net["points"], net["summary"]["excluded"])
    s = net["summary"]
    s["reviewed"] = dict(reviewed)
    if remaining:
        s["warnings"].append("旧网仍有跨用途冲突，暂不能平差或补试。"+remaining)
    if ground:=ref.summary(records):
        s["ground"]=ground
    if reviewed["inactive"] or reviewed["split"]:
        s["warnings"].append(f"人工记录中 {reviewed['inactive']} 个点量测不足、{reviewed['split']} 个点连接断开，已暂停使用")
    if s["modeled"] < s["kept"]:
        s["warnings"].append(f"{s['kept']-s['modeled']} 条直接连接无可用二维模型，未计入偏差")
    return _diagnostics(net)


def revise(base, draft):
    track = _update(base, draft)
    code = track["track_id"]
    records = deepcopy(base.get("overrides", {}))
    prior = records.get(code)
    def active(t):
        return {(m["index"],m["sample"],m["line"]) for m in t["measures"] if m["active"]}
    deactivating = bool(prior and prior.get("status")==track["purpose"] and active(track)<active(prior))
    records[code] = track
    reserved = _reserved(records)
    net = _automatic(base, records)
    for p in net["points"]:
        if any(tuple(m) in reserved for m in p["measures"]):
            raise ValidationError(f"此位置已有同名点 {p['id']}，请编辑原点或重新定位")
    if any(tuple(m) in reserved for m in base["excluded_measures"]):
        raise ValidationError("该位置已被人工剔除，请回到剔除前的版本复核")
    net.update(base_version=base["version"], version=None, excluded=[], edit_track=code)
    return _overlay(net, records, deactivating=deactivating)


def build(raw, limits, base, excluded, poll):
    if not base and raw.get("overrides"):
        net=graph.build(raw, limits, base, excluded, poll)
        if raw.get("schedule"):
            net["schedule"]=raw["schedule"]
        return _overlay(net, deepcopy(raw["overrides"]))
    if not base or not base.get("overrides"):
        return _diagnostics(graph.build(raw, limits, base, excluded, poll))
    records = deepcopy(base["overrides"])
    if set(excluded) & records.keys():
        raise ValidationError("人工复核点请在原图量测中停用，保留编辑记录")
    automatic = _automatic(base, records)
    net = graph.build(raw, limits, automatic, excluded, poll, reserved=_reserved(records))
    if raw.get("schedule"):
        net["schedule"]=raw["schedule"]
    return _overlay(net, records)

