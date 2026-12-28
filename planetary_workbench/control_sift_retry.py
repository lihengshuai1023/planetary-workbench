"""Retry isolated SIFT failures against one frozen network, without rematching good edges."""
import re

from . import control_edges, control_graph as graph, control_measurements as cm
from .auditstate import fingerprint
from .domain import ValidationError
from .production import directory


def _features(folder, count):
    from .control_network import checked_bytes
    cache=directory(folder,"cache")
    tokens=[]
    for i in range(count):
        commit=checked_bytes(cache/f"image-{i}.commit",limit=512)
        data=cache/f"image-{i}.npz"
        if (not re.fullmatch(rb"[a-f0-9]{64} [a-f0-9]{64}",commit) or data.is_symlink()
                or not data.is_file() or not 0<data.stat().st_size<32*1024**2):
            raise ValidationError("原图特征断点不完整")
        tokens.append(commit.decode("ascii"))
    return fingerprint(tokens)


def _failed(data):
    return [[p["left"],p["right"]] for p in data["pairs"] if p.get("failed")]


def prepare(run,state,plan,net,sha):
    from .control_network import read_network
    if ("csv" in plan or not state.get("raw_sha256") or net.get("measurement_schema")!=2
            or not net.get("frames") or net.get("schedule",{}).get("guided")):
        raise ValidationError("普通构网缺少已核验的特征或量测版本，请保留原版并另行构建")
    raw=read_network(directory(run,"source")/"matches.json",state["raw_sha256"],header=True)
    pairs=_failed(raw)
    if (raw.get("identity")!="scene_feature" or not pairs or pairs!=_failed(net)
            or pairs!=state.get("failed_pairs") or
            [cm.frame(img) for img in raw["images"]]!=net["frames"] or
            any(not img.get("sha256") for img in raw["images"])):
        raise ValidationError("普通构网特征、原像或失败边与选定版本不一致，不能安全继承")
    try:
        features=_features(run,len(plan["images"]))
    except (OSError,ValidationError) as exc:
        raise ValidationError("普通构网特征断点不完整，请保留原版并另行构建") from exc
    if raw.get("feature_table",features)!=features:
        raise ValidationError("特征表摘要已变化，不能继承原量测")
    plan["filters"]=dict(net["filters"])
    plan["schedule"]["sift_retry"]=dict(parent=run.name,version=net["version"],sha256=sha,
        raw=state["raw_sha256"],features=features,pairs=pairs)


def merge(run,plan,raw,poll):
    """Check the matcher's actual feature-cache hits and cross-edge identities."""
    from .control_network import _run,_state,_version,network_data,read_network
    opt=plan["schedule"]["sift_retry"]
    parent=_run(run.parents[2],plan["task_id"],opt["parent"])
    state=_state(parent,refresh=False)
    base,sha=_version(parent,state,opt["version"])
    if (sha!=opt["sha256"] or state["raw_sha256"]!=opt["raw"] or
            _failed(base)!=opt["pairs"] or base["filters"]!=plan["filters"]):
        raise ValidationError("原构网版本或失败像对记录有变化，未采用重试结果")
    previous=read_network(directory(parent,"source")/"matches.json",opt["raw"])
    if (raw["reused"]["images"]!=len(raw["images"]) or
            _features(run,len(raw["images"]))!=opt["features"] or
            [cm.frame(img) for img in raw["images"]]!=base["frames"] or
            previous["algorithm"]!=raw["algorithm"] or _failed(previous)!=opt["pairs"]):
        raise ValidationError("原像、SIFT 特征断点或匹配环境已变，无法继承。原网仍可查看")
    # Preserve old automatic track identities as well as manual/held measures.
    # Reserve both positions of moved and disabled observations, including other
    # SIFT orientations in the same native pixel. Never snap or auto-merge them.
    blocked={cm.native_pixel(*m) for m in base["excluded_measures"]}
    blocked.update(cm.native_pixel(*m) for m in cm._reserved(base.get("overrides",{})))
    blocked.update(cm.native_pixel(*m) for p in base["points"] for m in p["measures"])
    def key(p):
        return p["left"],p["right"]
    fresh={key(p):p for p in raw["pairs"]}
    if list(fresh)!=list(map(tuple,opt["pairs"])):
        raise ValidationError("普通构网重试范围与已确认的失败边不一致")
    raw["pairs"]=[fresh.get(key(p),p) for p in previous["pairs"]]
    graph.validate(raw,len(raw["images"]),plan["options"],control_edges.planned(plan["schedule"]))
    previous.clear()
    isolated=0
    for (a,b),p in fresh.items():
        poll()
        rows=p["matches"]
        p["matches"]=[m for m in rows if cm.native_pixel(a,*m[2:4]) not in blocked
                      and cm.native_pixel(b,*m[4:6]) not in blocked]
        isolated+=len(rows)-len(p["matches"])
    opt["isolated"]=isolated
    raw["reused"]["pairs"]+=len(raw["pairs"])-len(fresh)
    # Only the new, disjoint edges are screened. Re-screening the old automatic
    # rows alone could drop a previously accepted edge after one manual edit.
    net=network_data(plan,dict(raw,pairs=list(fresh.values())),base["filters"],poll=poll)
    records=base.get("overrides",{})
    previous=cm._automatic(base,records)
    reserved=set(records)|{p["id"] for p in previous["points"]}
    if any(p["id"] in reserved for p in net["points"]):
        raise ValidationError("新旧 SIFT 地物编号冲突，未采用重试结果")
    recovered={key(p):p for p in net["pairs"]}
    net["pairs"]=[recovered.get(key(p),p) for p in previous["pairs"]]
    net["points"].extend(previous["points"])
    net["excluded_measures"]=base["excluded_measures"]
    net["summary"]["excluded"]=base["summary"]["excluded"]
    return cm._overlay(net,records)
