"""Check a frozen, same-task camera solution against other original-image tracks.

A replay is a relative diagnostic only. It never registers a camera, a new
production input or a control revision. Sampling coordinates are identified
by exposure, not by the positions of the two lists.
"""
from collections import Counter
import csv
from pathlib import Path
import shutil

from . import camera_native as native, control_partition, joint_adjustment as joint
from . import joint_model, joint_replay, joint_envelope
from .auditstate import fingerprint
from .control_network import _id, _run, _state, _version, _stale, checked_bytes
from .domain import ValidationError
from .production import digest, directory, document, read_status, snapshot_for
from .production_inputs import check_source

SCHEMA = 1
MAX_CSV = 256 * 1024 ** 2
SIGNATURE = ("product_id", "instrument", "sensor", "observation", "level", "unit",
             "samples", "lines", "start", "stop", "label_sha256")


def require(condition, reason):
    if not condition:
        raise ValidationError(reason)


def network(run, version):
    state = _state(run, refresh=False)
    require(state.get("guided"), "只支持由参考 DEM 正射构建的地形辅助控制网")
    data, sha = _version(run, state, _id(version))
    plan = document(run/"plan.json")
    require(plan["id"] == run.name and plan["task_id"] == run.parent.name
            and fingerprint(plan) == state["plan_sha256"], "控制网来源快照已变化，请刷新版本")
    guided = plan["guided"]
    stored = data.get("schedule", {}).get("guided") or {}
    # The optimizer stores derived row offsets only in the extraction request.
    options = dict(guided["options"])
    offsets = options.pop("row_offsets", None)
    compact = dict(stored.get("options") or {})
    stored_offsets = compact.pop("row_offsets", None)
    computed = control_partition.describe(guided["grid"], options)["offsets"]
    require(all(v is None or v == computed for v in (offsets,stored_offsets))
            and compact == options, "构网时的空间分组参数或偏移表已变化")
    require(stored.get("run") == guided["run"]
            and not stored.get("previous") and not guided.get("previous"),
            "请使用同一份已核验原相机正射生成的控制网，不能重复施加改正")
    require(not _stale(data["images"]), "控制网原像已变化，请先检查原片与相机文件")
    return data, sha, guided


def originals(root, task, guided, net):
    """Trace each network CUB to its own completed camera step and raw input."""
    folder = directory(directory(directory(root, "production"), task), _id(guided["run"]))
    state = read_status(folder)
    source = snapshot_for(folder, state)
    require(source["task_id"] == task and state["hash"] == guided["run_sha256"]
            and guided["region_sha256"] == fingerprint(source["region"])
            and not source.get("camera_solution"), "正射版本、研究区或相机改正记录不一致")
    require(all(source["grids"]["output"][k] == guided["grid"][k]
                for k in ("proj", "extent", "width", "height", "resolution_m")),
            "正射格网与构网的记录不符")
    steps = {s["id"]:s for s in source["steps"] if s["kind"] == "camera"}
    done = {s["id"]:s for s in state["completed"] if s["kind"] == "camera"}
    hashes = state.get("input_hashes", {})
    require(len(guided["camera"]) == len(net["images"]), "历史正射与原幅影像的景数不符")
    items = {}
    for i,(bound, image) in enumerate(zip(guided["camera"], net["images"], strict=True)):
        key = bound["step"]
        require(key in done and key in steps and not bound.get("adjustment_sha256"),
                "缺少完整的未改正相机记录，请检查来源正射")
        files = [f for f in done[key]["files"] if f["role"] == "product"]
        require(len(files) == 1 and files[0]["sha256"] == bound["sha256"] == image["sha256"]
                and bound["path"] == image["path"], "相机文件与正射来源摘要不一致")
        raw = source["images"][steps[key]["index"]]
        product = raw["product_id"]
        require(product and product not in items and hashes.get(raw["id"]),
                "原始影像摘要缺失或曝光重复，不能逐景对应")
        items[product] = dict(index=i, signature=[raw[k] for k in SIGNATURE], raw=hashes[raw["id"]],
                              method=done[key]["result"].get("camera_method"), sha256=image["sha256"])
    return items, Counter(hashes.values()), fingerprint(source["environment"])


def correspond(old, trial, cameras, *, excluded=()):
    prior, raw1, env1 = old
    current, raw2, env2 = trial
    require(raw1 == raw2 and env1 == env2, "两次正射的原片、参考地形或处理环境不同，请选同批资料")
    records = {item["product_id"]:item for item in cameras}
    missing={k for k,v in prior.items() if v["index"] in excluded}
    require(len(cameras) == len(records) and prior.keys() == current.keys() == records.keys()|missing
            and not missing.intersection(records) and len(missing)==len(excluded),
            "请选用来自同一批影像的相机解，缺少的景须先接入原控制网")
    pairs = []
    for product, t in current.items():
        p, cam = prior[product], records.get(product)
        require(all(p[k] == t[k] for k in ("signature","raw","method")),
                f"{product} 的产品级别、来源、相机或处理版本不一致")
        if cam:
            require(p["sha256"] == cam["input_sha256"] and p["index"] == cam["index"],
                    f"{product} 的原相机摘要或顺序不一致")
            joint_replay.correction(cam)
        extra = t["sha256"] != p["sha256"]
        require(not extra or (p["method"] == "scaled_cdr" and (cam["sensor"] if cam else p["signature"][2]) == "nac"),
                f"{product} 的原像摘要不同，不能直接复用")
        pairs.append(dict(product=product, prior=p["index"], target=t["index"], raw=t["raw"],
                          original=p["sha256"], current=t["sha256"], check_history=extra))
    return sorted(pairs, key=lambda item:item["target"])


def components(solution,n):
    """Check an exact partition. Missing images are only allowed as recorded isolates."""
    opts=solution["options"]
    groups=solution.get("groups",[])
    excluded=solution.get("excluded",[])
    require(opts["mode"] in ("joint","components","sensor") and groups and
            (opts["mode"]!="joint" or len(groups)==1) and
            (not solution.get("laser") or opts.get("height")), "相机解的分组或高程约束记录不完整")
    ids=[i for g in groups for i in g["ids"]]
    require(sorted(ids+excluded)==list(range(n)) and
            sorted(c["index"] for c in solution["cameras"])==sorted(ids)
            and len(solution["benchmark"])==len(groups), "相机解的分网、孤立景或平移对照不完整")
    method="asp_translation" if opts.get("height") else "embedded_jigsaw"
    lookup={i:k for k,g in enumerate(groups) for i in g["ids"]}
    for c in solution["cameras"]:
        require(c["correction"]==method and c["group"]==lookup[c["index"]],
                "改正方式混用或分网对应错误，请核查原求解版本")
    return dict(mode=opts["mode"],method=method,groups=len(groups),isolated=len(excluded)),lookup


def independent_edges(tracks,mapping,lookup,summary):
    # A track with an unprojectable isolated observation cannot pass the
    # whole-track spatial exclusion. Do not infer a link via a third sensor.
    groups={r["target"]:lookup.get(r["prior"]) for r in mapping}
    kept={}
    summary.update(isolated_tracks=0,cross_edges=0)
    for key,t in tracks.items():
        if any(groups[i] is None for i in t["sl"]):
            summary["isolated_tracks"]+=1
            continue
        edges=[(a,b) for a,b in t["edges"] if groups[a]==groups[b]]
        summary["cross_edges"]+=len(t["edges"])-len(edges)
        if edges:
            kept[key]=dict(t,edges=edges)
    require(kept,"本次没有同一分网内可回读的调参量测。请补充分网内调参点，跨组比较需选择联合解")
    return kept


def tune_tracks(old, trial, mapping):
    """Disallow relabelled fit/check samples even on a manually edited revision."""
    from .control_measurements import native_pixel, observed_pixels

    def pixels(net, key, track):
        for i, xy in track["sl"].items():
            yield native_pixel(i, *xy)
        record = net.get("overrides", {}).get(key)
        if record:
            yield from observed_pixels(record)

    protected = {cell for key,t in joint_model.tracks(old).items() if t["purpose"] != "tune"
                 for cell in pixels(old, key, t)}
    tracks = {}
    omitted = 0
    for key,t in joint_model.tracks(trial).items():
        if t["purpose"] != "tune" or not t["edges"]:
            continue
        if any((mapping[i]["prior"],x,y) in protected for i,x,y in pixels(trial, key, t)):
            omitted += 1
            continue
        tracks[key] = t
    require(tracks, "本版本没有可复核的调参轨迹。请保留单独的调参格，避开原拟合与终检量测")
    return tracks, omitted


def prepare(root, task, run_id, request):
    require(isinstance(request,dict) and set(request)-{"remeasure"} == {"version","source"}
            and isinstance(request["source"],dict)
            and set(request["source"]) == {"run_id","version","id","solution_sha256"},
            "请选择调参量测版本和一份已完成的联合相机解")
    binding = request["source"]
    source_run = _run(root, task, binding["run_id"])
    work = joint._work(source_run, binding["id"])
    state, solution = joint._read(work)
    require(all(state[k] == v for k,v in binding.items()), "所选联合解的指纹已变化，请重新选择")
    original_plan = document(work/"plan.json")
    require(fingerprint(original_plan) == solution["plan_sha256"], "原求解参数或工具版本已变化")
    prior, token, first = network(source_run, state["version"])
    require(token == state["network_sha256"] and first["region_sha256"] == fingerprint(solution["region"]),
            "原网与平差时的研究区或量测版本不一致")
    target_run = _run(root, task, run_id)
    version = _id(request["version"])
    target, sha, second = network(target_run, version)
    g1, g2, shift = control_partition.compatible(first,second)
    origin = originals(root, task, first, prior)
    summary,lookup=components(solution,len(prior["images"]))
    mapping = correspond(origin, originals(root, task, second, target),solution["cameras"],
                         excluded=solution.get("excluded",[]))
    tracks, omitted = tune_tracks(prior, target, mapping)
    tracks=independent_edges(tracks,mapping,lookup,summary)
    for item in mapping:
        item["component"]=lookup.get(item["prior"])
    counts = Counter(i for t in tracks.values() for i in t["sl"])
    spacing = max(g["options"]["spacing"] * g["grid"]["resolution_m"] for g in (first,second))
    surface = solution["surface"]
    require("rays.csv" in solution["exports"] and (not surface["path"] or surface.get("sha256")),
            "旧解缺少完整的形状面或拟合位置记录，不能核对空间隔离")
    estimate = max(im["size"] for im in target["images"]) + 512*1024**2 + sum(counts.values())*2048
    plan = dict(schema=SCHEMA,task_id=task,run_id=run_id,version=version,source=binding,
                network_sha256=sha,prior_sha256=token,source_plan=solution["plan_sha256"],
                source_grid=g1,target_grid=g2,shift_m=shift,scene_map=mapping,readback=summary,
                tracks=len(tracks),omitted=omitted,measurements=sum(counts.values()),
                tested_scenes=len(counts),spacing_m=spacing,pad_m=max(g1["resolution_m"],g2["resolution_m"])*2,
                tolerance=solution["options"]["roundtrip_px"],estimate_bytes=estimate,
                same_version=run_id == source_run.name and version == state["version"])
    if "remeasure" in request:
        from . import joint_fine_source
        plan["remeasure"] = joint_fine_source.prepare(root,task,request["remeasure"],second,target,tracks,
                                                     mapping,origin,solution["cameras"])
        plan["estimate_bytes"] += plan["remeasure"]["count"]*16384
    return plan, prior, target, tracks, solution, original_plan["runtime"]


def preview(root, task, run_id, request):
    from .stereo_pairs import dependencies
    dependencies()
    plan = prepare(root,task,run_id,request)[0]
    require(shutil.disk_usage(root).free >= plan["estimate_bytes"], "临时空间不足，请先到数据管理腾出空间")
    extra = {}
    if "remeasure" in plan:
        v=plan["remeasure"]
        extra=dict(remeasure=dict(resolution_m=v["grid"]["resolution_m"],count=v["count"],**v["settings"]))
    return extra | {k:plan[k] for k in ("readback","tested_scenes","tracks","omitted","measurements","spacing_m",
                              "pad_m","estimate_bytes","shift_m","same_version")} | dict(
        scenes=len(plan["scene_map"]), reviewed=fingerprint(plan),
        history_checks=sum(item["check_history"] for item in plan["scene_map"]),
        block_m=plan["source_grid"]["block"]*plan["source_grid"]["resolution_m"])


def verify_pair(original, target, record, pair, poll, *, prior_verified=False):
    """Read complete inputs. Comparing prior labels alone is not sufficient."""
    product = pair["product"]
    first, second = check_source(original), check_source(target)
    require(digest(second,poll) == pair["current"], f"{product} 当前原相机内容已变化")
    if first != second and not prior_verified:
        require(digest(first,poll) == pair["original"], f"{product} 原平差输入内容已变化")
    if pair["check_history"]:
        require(joint_replay.without_history(first,poll) == joint_replay.without_history(second,poll),
                f"{product} 两次 CDR 转换除末尾 ISIS 历史外的内容有差异，请分别核对原片和相机")
    if record.get("excluded"):
        require(pair.get("component","missing") is None and record["index"]==pair["prior"],
                "未求解的相机不能作为改正相机")
        check_source(target)
        check_source(original)
        return
    require(record["image_id"] == original["id"] and record["input_sha256"] == original["sha256"]
            and native.pointing_hash(second) == record["prior_pointing"]
            and native.pointing_hash(check_source(record)) == record["updated_pointing"],
            f"{product} 改正前后姿态表与记录不符")
    check_source(target)
    check_source(original)


def export_rows(path, rows, tracks, mapping, poll):
    """One row per directly measured edge, with no coordinates invented at run time."""
    methods = ("before","shift","balanced","adjusted")
    def safe(value):
        text = str(value)
        return "'"+text if text.lstrip().startswith(("=","-","+","@")) else text
    with path.open("x",encoding="utf-8-sig",newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["track","purpose","status","zone","sensor","scene_a","scene_b",
                         "product_a","product_b","sample_a_1based","line_a_1based",
                         "sample_b_1based","line_b_1based","lon_a_deg","lat_a_deg","lon_b_deg","lat_b_deg",
                         *[name+"_"+axis+"_m" for name in methods for axis in ("dx","dy")],
                         "envelope",*[field+"_"+side for side in ("a","b")
                                     for field in ("position","outside_px","line_gap_px")],"component_1based"])
        for k,row in enumerate(rows):
            if not k%1000:
                poll()
            a,b = row["a"],row["b"]
            sl = tracks[row["point"]]["sl"]
            coords = [v+1 for i in (a,b) for v in sl[i]]
            writer.writerow([safe(row["point"]),"tune",row["eligibility"],row["zone"],row["sensor"],
                             a+1,b+1,safe(mapping[a]["product"]),safe(mapping[b]["product"]),*coords,
                             *[v for point in row.get("coords",(("",""),("",""))) for v in point],
                             *[v for name in methods for v in row.get(name,("",""))],
                             row.get("envelope",""),*[row.get("extent_"+side,{}).get(field)
                             for side in ("a","b") for field in ("position","outside_px","line_gap_px")],
                             mapping[a].get("component",0)+1])
        require(stream.tell() <= MAX_CSV, "复核逐点表超过 256 MiB，请先按研究范围分组")


def evaluate(root, plan, scratch, poll, advance):
    """Worker-side full verification. No mutable path is received from the UI."""
    task, run_id, source = plan["task_id"], plan["run_id"], plan["source"]
    args = dict(version=plan["version"],source=source)
    if "remeasure" in plan:
        args["remeasure"]=plan["remeasure"]["request"]
    check, prior, target, tracks, solution, runtime_config = prepare(root,task,run_id,args)
    require(check == {k:v for k,v in plan.items() if k != "id"}, "网络、输入或分区已变化，请重新检查")
    advance("核验原联合解、改正相机及形状面的完整摘要")
    by_index={}
    for g in solution["groups"]:
        ids=[prior["images"][i]["id"] for i in g["ids"]]
        frozen=joint.frozen(root,task,source,ids,full=True,verify_control=True,poll=poll)
        require(frozen["network_sha256"]==plan["prior_sha256"] and frozen["surface"]==solution["surface"],
                "来源网络或形状面版本已变化")
        by_index.update(zip(g["ids"],frozen["updated"],strict=True))
    runtime = native.Runtime(scratch,runtime_config,poll)
    runtime.verify()
    mapping = plan["scene_map"]
    cameras = {}
    for pair in mapping:
        i,j = pair["target"],pair["prior"]
        advance(f"核对第 {i+1}/{len(mapping)} 景原片及姿态表 · {pair['product']}")
        record = by_index.get(j,dict(index=j,excluded=True))
        verify_pair(prior["images"][j], target["images"][i], record, pair, poll)
        cameras[i] = record
    from pyproj import Proj
    project = Proj(plan["source_grid"]["proj"])
    training = joint_replay.FitLocations(plan["spacing_m"])
    work = joint._work(_run(root,task,source["run_id"]), source["id"])
    rays = checked_bytes(directory(work,"output")/"rays.csv", solution["exports"]["rays.csv"], MAX_CSV)
    training.read(rays, project)
    del rays
    advance("准备只读相机接口，拟合位置仅用于空间隔离")
    runtime.build()
    variants={}
    if "remeasure" in plan:
        from . import joint_remeasure
        guided=document(_run(root,task,run_id)/"plan.json")["guided"]
        prepared=joint_remeasure.propose(root,plan,runtime,prior,target,tracks,cameras,guided,training,advance)
        variants=prepared[2]
    def scene(i,c,n):
        advance(f"回读第 {i+1} 景 · {c['product_id']} · {n} 处原幅量测")
    before,after = joint_replay.reproject(runtime, tracks | variants, target["images"], cameras, solution["surface"],
                                         plan["tolerance"], scene)
    advance("核对整条轨迹的空间分区和四种方法的共同样本")
    result = joint_replay.assess(tracks, cameras, solution, before, after,
        [plan["source_grid"],plan["target_grid"]], training, project, plan["pad_m"], include_raw=False)
    result.pop("all_tune")
    if "remeasure" in plan:
        result["remeasure"]=joint_remeasure.finish(plan,runtime,prepared,result,cameras,solution,before,after,
                                                  training,project,advance)
    joint_envelope.attach(result,tracks,cameras,prior,solution,work)
    export = scratch/"tune.csv"
    export_rows(export,result.pop("pairs"),tracks,mapping,poll)
    result["screened"]["scene"] = {str(k):v for k,v in result["screened"]["scene"].items()}
    result.update(csv_sha256=digest(export,poll),absolute_accuracy="not_evaluated",
                  locations="adjusted_endpoints",region=solution["region"],revision=solution["revision"],
                  projection=solution["diagnostics"]["projection"],
                  nominal_valid=sum(k in tracks for k,i in before),
                  corrected_valid=sum(k in tracks for k,i in after))
    runtime.verify()
    joint.verify_terrain(solution["surface"])
    for images in (prior["images"], target["images"], cameras.values()):
        for image in images:
            if image.get("excluded"):
                continue
            check_source(image)
            if "adjust_path" in image:
                joint_replay.correction(image,verify=True)
    require(joint._read(work)[0]["solution_sha256"] == source["solution_sha256"]
            and _version(_run(root,task,run_id),_state(_run(root,task,run_id)),plan["version"])[1]
            == plan["network_sha256"], "输入版本已变化，不保存比较结果")
    return result

