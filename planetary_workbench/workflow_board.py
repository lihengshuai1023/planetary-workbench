"""按任务和指定运行整理处理依据。只读，不启动生产或把历史记录当作新任务的验收。"""
from collections import Counter
import re
import sqlite3

from . import production, production_derived, production_pairs, production_targets, selection_apply
from .domain import GOALS as GOAL_LABELS, ValidationError
from .raster_metadata import reference_status
from .workflow import plan

ROUTES = {
    "mosaic": ("已有正射影像镶嵌 DOM", "mosaic", ("mosaic",)),
    "catalog": (GOAL_LABELS["catalog"], "input_audit", ()),
    "reference": ("参考 DEM 正射", "reference_ortho", ("ortho",)),
    "dom": ("参考 DEM 正射与 DOM", "external_dom", ("dom", "mosaic", "dom_fusion")),
    "dem": ("立体 DEM", "dem", ("dem", "terrain_fusion")),
    "stereo_dom": ("新建 DEM 与 DOM", "dom", ("stereo_dom", "dom_fusion")),
}
GOALS = {"catalog": "catalog", "reference_ortho": "reference", "dom": "dom", "stereo_dem": "dem"}
PURPOSE = {"calibrate": "定标与转换", "camera": "相机准备", "geometry": "球体校正",
           "ortho": "参考 DEM 正射", "dom": "参考 DEM 与 DOM", "mosaic": "已有正射镶嵌",
           "dem": "立体 DEM", "stereo_dom": "立体 DEM 与 DOM", "terrain_fusion": "地形融合",
           "final_ortho": "最终正射", "dom_fusion": "DOM 融合", "height_check": "高程检验"}
ID = re.compile("[a-f0-9]{32}")
READ_ERRORS = (ValueError, OSError, KeyError, AttributeError, TypeError, IndexError, RecursionError, sqlite3.Error)
LAYERS = {"dem", "ortho", "geometry", "mosaic", "terrain_pair", "dom_fusion", "height_check"}


def _acquisition(service, tid):
    saved = selection_apply.saved(service, tid)
    selection = None
    if saved:
        selection = {key: saved.get(key) for key in ("version", "coverage", "satisfied", "stale", "revision")}
        selection.update(count=len(saved["items"]), groups=len(saved.get("groups", [])),
                         local=len(saved.get("input_ids", [])), pending=len(saved.get("pending", [])),
                         targets=(saved.get("targets") or {}).get("version"))
        from .transfers import _registered, plan_links
        ids = saved.get("input_ids", [])
        stereo = saved.get("options", {}).get("mode") in ("stereo", "precision")
        # The latest run may have used a different download directory. Match
        # the exact local paths and file attributes, never product names.
        links = plan_links(saved if stereo else dict(saved, groups=[]), _registered(service.store, tid, [], ids))
        selection.update(manifest_id=saved.get("manifest_id"), search_id=saved.get("search_id"), input_ids=ids,
                         linked=links["linked"], local_changed=links["linked"] != len(ids))
        selection["manifest_errors"]=len(saved.get("manifest_errors",[]))
        selection["blocks"]=saved.get("options",{}).get("partition_scope",{}).get("tile_ids",[])
        if stereo:
            selection["stereo"] = links
            selection["layout"]=dict(items=[dict(scene=i["scene"],roles=i.get("roles",[])) for i in saved["items"]],
                groups=[dict(key=g.get("key") or "+".join(g["scenes"]),scenes=g["scenes"]) for g in saved["groups"]],
                backups=[dict(primary=g["primary"],scenes=g["scenes"],below=g["below"]) for g in saved.get("backups",[])])
    with service.searches.connection() as db:
        found = db.execute("SELECT count(*) FROM searches WHERE task_id=?", (tid,)).fetchone()[0]
        manifests = db.execute("SELECT count(*) FROM download_manifests WHERE task_id=?", (tid,)).fetchone()[0]
    with service.transfers.store.connection() as db:
        transfers = dict(db.execute("SELECT status,count(*) FROM download_jobs WHERE task_id=? GROUP BY status", (tid,)))
        if selection and selection["manifest_id"]:
            # No TransferManager.get/list here: both reconcile background
            # processes. Opening the board is strictly read-only.
            batches={}
            for row in db.execute("""SELECT id,status,created_at,plan_sha256,attempts,manifest_id
                        FROM download_jobs WHERE task_id=? AND search_id=?
                        ORDER BY status IN ('queued','running') DESC,created_at DESC,rowid DESC""",
                        (tid,saved["search_id"])):
                batches.setdefault(row["manifest_id"],dict(row))
            pending=set(saved.get("pending",[]))
            receipts=saved.get("manifests") or [dict(id=selection["manifest_id"])]
            parts=selection["parts"]=[]
            for number,part in enumerate(receipts,1):
                parts.append(dict(id=part["id"],number=number,files=part.get("files"),
                                  missing=len(pending.intersection(part.get("scenes",[]))),
                                  batch=batches.get(part["id"])))
            # A follow-up ticket authorizes just one batch, even for a split plan.
            todo=next((p for p in parts if p["missing"]),parts[0])
            selection["manifest_id"]=todo["id"]
            if todo["batch"]:
                selection["batch"]=todo["batch"]
    return dict(searches=found, manifests=manifests, transfers=transfers, selection=selection)


def _counts(service, tid):
    with service.store.connection() as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='compute_orders'").fetchone():
            return {}
        return dict(db.execute("SELECT status,count(*) FROM compute_orders WHERE task_id=? GROUP BY status", (tid,)))


def _order(service, state):
    """Follow only the exact dispatch, never a job with similar inputs.

    Do not call queue.status() from the board. This would wake the worker.
    A direct resume can invalidate an earlier queue ticket for the same run.
    """
    from .compute_queue import entry
    slot = state.get("compute") or {}
    if not slot.get("id") or not slot.get("ticket"):
        return None
    with service.store.connection() as db:
        item = entry(db, slot["id"])
        if (item["task_id"] != state["task_id"] or item["engine"] != "production"
                or item["run_id"] != state["id"] or item["info"]["token"] != state["hash"]
                or (item.get("allocation") or {}).get("ticket") != slot["ticket"]):
            raise ValidationError("队列与运行绑定已变化")
        if item.get("successor"):
            child = entry(db, item["successor"], with_payload=True)
            if (child["task_id"] != state["task_id"] or child["engine"] != "production"
                    or child.get("precursor") != item["id"]
                    or child["payload"]["hash"] != child["info"]["token"]
                    or child["payload"]["options"].get("parent_id") != state["id"]):
                raise ValidationError("接续作业与当前上游不匹配")
            item = child
        return dict(id=item["id"], run_id=item["run_id"], status=item["status"],
                    manual_review=bool(item.get("manual_review")),
                    title=item["info"]["title"], message=item["message"][:320],
                    successor=item["id"] != slot["id"],
                    remaining=[PURPOSE.get(s["mode"],s["mode"]) for s in (item.get("chain") or {}).get("stages",[])])


def _camera_inputs(run, snap, state, invalid, refs):
    """Match registered products by original camera output, not by a basename."""
    count = len(snap.get("images",[]))
    if not 2<=count<=64 or invalid or state["status"]!="succeeded" or snap.get("camera_solution"):
        return None
    steps = [s for s in state["completed"] if s["kind"]=="camera"]
    if len(steps)!=count:
        return None
    catalogue = {(r["path"],r["size"],r["mtime_ns"]):r["id"] for r in refs}
    ids = []
    for step in steps:
        product = next((f for f in step["files"] if f["role"]=="product"),None)
        if product:
            path = run/"results"/step["id"]/product["name"]
            key = str(path), *product["attrs"][2:4]
            if key in catalogue:
                ids.append(catalogue[key])
    return dict(registered=len(set(ids)), total=count, ids=ids if len(set(ids))==count else [],
                guided=snap["options"]["mode"] in ("ortho","dom") and
                       sum(s["kind"]=="ortho" for s in state["completed"])==count)


def _controls(service, task, selected, bound):
    tid = task["id"]
    histories = service.control.history(tid, refresh=False)
    chosen = None
    if bound:
        chosen = next((row for row in histories if row["id"] == bound["run_id"]), None)
        if not chosen:
            raise ValidationError("本次使用的控制网记录不可用")
    elif selected:
        chosen = next((row for row in histories if {f["id"] for f in row.get("inputs", [])} == selected), None)
    result = dict(total=len(histories), linked=bool(bound), matches=False)
    if not chosen:
        return result
    versions = chosen.get("versions", [])
    version = (next((v for v in versions if v["id"] == bound["version"]), None) if bound
               else versions[0] if versions else None)
    result.update(id=chosen["id"], status=chosen["status"], count=len(chosen.get("inputs", [])),
                  current=chosen.get("revision") == task["revision"], matches=True)
    if not version:
        if bound:
            raise ValidationError("未找到本次使用的控制网版本")
        return result
    stats = version["summary"]
    result.update(version=version["id"], points=stats.get("points"), measures=stats.get("measures"),
                  components=len(stats.get("components", [])), warnings=len(stats.get("warnings", [])))
    solutions = [s for s in service.adjustments.history(tid, chosen["id"], refresh=False)
                 if s["version"] == version["id"]]
    solution = next((s for s in solutions if not bound or s["id"] == bound["id"]), None)
    if solution and (not version.get("sha256") or solution.get("network_sha256") != version["sha256"]):
        raise ValidationError("相机解引用的控制网摘要与记录不符")
    if bound and (not solution or solution["status"] != "succeeded"
                  or solution.get("solution_sha256") != bound["solution_sha256"]):
        raise ValidationError("未能核对冻结相机解的版本或摘要")
    if solution:
        result.update(solution=solution["id"], solution_state=solution["status"],
                      solution_sha256=solution.get("solution_sha256"))
    return result


def _layers(snapshot, state, invalid):
    targets = production_targets.check(snapshot, state["completed"], invalid)
    reviewed = {item["id"]: item for item in targets["results"]} if targets else {}
    layers = []
    for record in state["completed"]:
        key, kind = record["id"], record["kind"]
        if kind not in LAYERS or key in invalid or record["result"].get("candidate"):
            continue
        data = record["result"]
        stats = data.get("raster", {})
        basis = "actual"
        if data.get("fusion"):
            stats = data["fusion"]["stereo"]
            basis = "stereo"
        elif data.get("display"):
            stats = data["display"]["eligible"]
            basis = "usable"
        row = dict(id=key, label=record["label"], kind=kind, basis=basis, target=reviewed.get(key),
                   valid=stats.get("valid_pixels"), area=stats.get("area_pixels"),
                   final=data.get("raster", {}).get("valid_pixels"), spacing=stats.get("resolution_m"))
        layers.append(row)
    return layers


def _mode(snap):
    opts = snap["options"]
    return "trial" if "trial" in opts else "pairs" if "pairs" in opts else opts["mode"]


def _shared_inputs(members):
    """Compare frozen identities in current groups without opening camera files."""
    from collections import defaultdict
    covers=defaultdict(Counter)
    for _,images in members:
        for key,identity in images.items():
            covers[key][identity]+=1
    for group,images in members:
        same=other=0
        for key,identity in images.items():
            if len(covers[key])>1:
                other+=1
            elif covers[key][identity]>1 and identity[2]:
                same+=1
        group.update(same_camera=same,review_camera=other)


def _runs(service, task, route, focus, targets, warnings, refs,versions=None):
    """沿不可变上游引用追溯。不同运行间相同的步骤名不作为关联依据。"""
    from .dom_groups import cohort
    tid = task["id"]
    root = service.store.data_dir / "production" / tid
    choices = []
    source_targets = {}
    members = []
    ortho_strips = {}
    dem = (task.get("reference_dem") or {}).get("product_id")
    selected = {r["id"] for r in refs if r["selected"] and r["id"] != dem}
    if root.exists():
        folder = service.production._task_folder(tid)
        for run in folder.iterdir():
            if not ID.fullmatch(run.name) or run.is_symlink() or not run.is_dir():
                continue
            try:
                state = production.document(run / "state.json")
                snap = production.snapshot_for(run, state)
                mode = _mode(snap)
                source_targets[run.name]=snap.get("targets")
                active = state["status"] in production.ACTIVE
                preparation = (route in ("dem","stereo_dom") and mode in ("camera","ortho","dom")
                               and 2<=len(selected)<=64 and not snap.get("camera_solution")
                               and {r.get("id") for r in snap.get("images",[])}==selected)
                entry=dict(id=run.name, title={"pairs": "多像对立体", "trial": "试匹配"}.get(
                    mode, PURPOSE.get(mode, snap.get("title", mode))), mode=mode, active=active,
                    preparation=preparation,
                    revision=state["revision"], status=state["status"], created=str(state["created_at"]),
                    current=state["revision"] == task["revision"] and production_derived.matches_region(snap,task),
                    reference=snap.get("upstream", {}).get("id"))
                if snap.get("output_scope")=="images":
                    entry.update(output_scope="images",title=entry["title"]+" · 影像范围")
                if mode=="pairs" and snap.get("camera_solution") and snap.get("grids",{}).get("output"):
                    from .terrain_groups import overview
                    group=entry["group"]=overview(snap,state)
                    group["selected_version"]=snap["options"].get("selection_version") or group.get("compared")
                    if group["selected_version"]:
                        group["members"]=production_pairs.membership(snap["images"],snap["options"])
                        rows=production_pairs.status(snap,state,{})
                        for member,row in zip(group["members"],rows):
                            member.update(id=row["id"],status=row["status"])
                    if entry["current"]:
                        images={(i["sensor"],i["observation"],i["instrument"]):
                                (group["solution"],i["id"],i.get("camera_sha256"))
                                for i in snap["images"] if i.get("instrument") and i.get("observation") and i.get("sensor")}
                        members.append((group,images))
                if mode=="terrain_fusion" and snap.get("upstream"):
                    entry["parents"]=[link["id"] for link in [snap["upstream"],*snap.get("additional_parents",[])]]
                    entry["adopted"]=[[g.get("source_run",entry["reference"]),g.get("source_pair",g["id"])]
                                      for g in snap.get("groups",[])]
                    entry["hash"]=state["hash"]
                    merged=next((v["result"] for v in state["completed"] if v["id"]=="merged"),{})
                    entry["pure"]=merged.get("fusion",{}).get("stereo",{}).get("coverage_percent")
                if mode=="final_ortho" and entry["current"] and not active:
                    try:
                        key,strips=cohort(snap,state)
                        ortho_strips.setdefault(key,set()).update(strips)
                    except READ_ERRORS:
                        # Legacy records without frozen camera and terrain
                        # digests still have their original single-run route.
                        pass
                choices.append(entry)
            except READ_ERRORS:
                warnings.append(f"有一条运行记录无法核对，已跳过 · {run.name[:8]}")
    _shared_inputs(members)
    choices.sort(key=lambda item: (item["created"], item["id"]), reverse=True)
    by_id = {s["id"]: s for s in choices}

    def source(item):
        seen = set()
        while item and item["reference"] and item["id"] not in seen:
            seen.add(item["id"])
            item = by_id.get(item["reference"])
        return item["mode"] if item else None

    def relevant(item):
        mode = item["mode"]
        if mode == "dom_fusion":
            return source(item) in (("dom", "ortho") if route == "dom" else
                                    ("dem", "stereo_dom", "pairs") if route == "stereo_dom" else ())
        if route == "dem" and mode in {"pairs", "stereo_dom"}:
            return True
        if route == "stereo_dom" and mode in {"pairs", "terrain_fusion", "final_ortho"}:
            return True
        if route == "dom" and mode == "ortho":
            return True
        return mode in ROUTES[route][2] or item["preparation"]

    for item in choices:
        item["related"] = relevant(item)
    chosen=(versions or {}).get("product")
    if chosen and chosen["id"] in by_id and versions.get("ready"):
        by_id[chosen["id"]]["product_version"]=versions["version"]
    if focus == "auto":
        linked=[r["id"] for r in [chosen,*chosen["sources"]] if r["id"] in by_id and
                by_id[r["id"]]["related"]] if chosen else []
        if linked:
            focus=linked[0] if versions["ready"] else None
        elif chosen and not versions["ready"] and chosen["id"] not in by_id:
            focus=None
        else:
            focus = next((s["id"] for s in choices if s["current"] and s["related"] and not s["preparation"]), None)
            if not focus:
                focus = next((s["id"] for s in choices if s["current"] and s["preparation"]), None)
    if focus and focus not in by_id:
        raise ValidationError("所选运行缺失或已变化，请切回当前输入后重新查看")
    history = []
    bound = None
    expected = None
    seen = set()
    while focus:
        if focus in seen or focus not in by_id:
            warnings.append("上游记录已缺失或连接异常，无法继续追溯")
            break
        seen.add(focus)
        try:
            run = service.production._run(tid, focus)
            state = production.document(run / "state.json")
            snap = production.snapshot_for(run, state)
            if expected and (expected.get("hash") != state["hash"] or expected.get("revision") != state["revision"]):
                warnings.append("上游方案与当前成果引用不一致，已停止追溯")
                break
            invalid = production.invalid_steps(run, state, snap)
            rec = dict(by_id[focus], status=state["status"], hash=state["hash"],attempt=state.get("attempt"),
                       invalid=len(invalid), reason=next(iter(invalid.values()), ""),
                       completed=len(state["completed"]), total=len(snap["steps"]),
                       targets=(snap.get("targets") or {}).get("version"), region=production_derived.matches_region(snap,task),
                       scene_ids=[im["id"] for im in snap.get("images", []) if im.get("id")],
                       layers=_layers(snap, state, invalid))
            rec["target_match"] = snap.get("targets") == (targets if targets.get("settings") else None)
            origin=snap.get("upstream")
            if (rec["mode"]=="terrain_fusion" and rec["current"] and rec["target_match"] and rec["region"]
                    and rec["status"]=="succeeded" and not invalid and targets.get("settings")
                    and snap["options"].get("target_version")==targets["version"]):
                # The new DEM was explicitly assessed under this target.
                # A source batch retains its historical target, whichever
                # camera group happens to be first in the parent list.
                rec["retargeted_inputs"]=[p["id"] for p in [origin,*snap.get("additional_parents",[])]
                    if p and p["id"] in source_targets and source_targets[p["id"]]!=targets
                    and by_id.get(p["id"],{}).get("current")]
            if rec["mode"]=="final_ortho" and rec["current"] and not rec["active"] and not invalid:
                try:
                    key,strips=cohort(snap,state)
                    if strips:
                        rec["other_orthos"]=len(ortho_strips.get(key,set())-strips)
                except READ_ERRORS:
                    pass
            # DOM 融合直接使用上游正射成果，数量不能取自原片列表或当前勾选。
            if origin and rec["mode"] == "dom_fusion":
                orthos = snap["options"].get("ortho_ids")
                if isinstance(orthos, list) and orthos and all(isinstance(k, str) and k for k in orthos):
                    rec["ortho_inputs"] = len(set(orthos))
            if snap.get("additional_parents"):
                links=[origin,*snap["additional_parents"]]
                # When tracing an ortho back through a composite DEM, follow
                # the camera actually used by this ortho, not always group 1.
                if bound and snap.get("groups"):
                    match=next((g for g in snap["groups"] if g["camera_id"]==bound["id"]),None)
                    if match:
                        origin=next(link for link in links if link["id"]==match["source_run"])
                rec["sources"]=[dict(id=link["id"],hash=link["hash"],number=i)
                                for i,link in enumerate(links,1) if link!=origin]
                rec["components"]=(len({v["id"] for v in snap["ortho_bindings"]}) if snap.get("ortho_bindings") else
                                   len(snap["camera_solution"].get("components",[])))
            if rec["preparation"]:
                from .catalog import removed_paths
                rec["camera_inputs"] = _camera_inputs(run,snap,state,invalid,refs)
                with service.store.connection() as db:
                    missing = production.removed_steps(run, state, removed_paths(db, tid), kind="camera")
                if missing:
                    rec["removed_cameras"] = len(missing)
            if state.get("compute"):
                try:
                    rec["order"] = _order(service,state)
                except READ_ERRORS:
                    warnings.append(f"运行 {focus[:8]} 的队列关联已变化或已移除，请以运行记录为准")
            if "pairs" in snap["options"]:
                rec["pairs"] = dict(Counter(i["status"] for i in production_pairs.status(snap, state, invalid)))
                if snap["options"].get("pair_mode") == "local":
                    rec["pair_mode"] = "local"
            binding = (snap.get("camera_solution") or {}).get("binding")
            if binding and bound and bound != binding:
                warnings.append("检测到相机解版本不同，不能按同一组相机接续")
                rec["camera_conflict"] = True
            if binding:
                rec["solution"] = binding["id"]
                bound = binding
            history.append(rec)
            expected = origin
            focus = expected.get("id") if expected else None
        except READ_ERRORS:
            warnings.append(f"无法核实运行 {focus[:8]} 的步骤或文件，请在运行与成果中复查")
            break
    return choices, history, bound, bool(focus)


def board(service, tid, body):
    if not isinstance(body, dict) or set(body) - {"route", "focus"}:
        raise ValidationError("请按任务、目标和运行编号查看处理规划")
    task = service.store.get_task(tid)
    route, focus = body.get("route", GOALS[task["goal"]]), body.get("focus", "auto")
    if not isinstance(route, str) or route not in ROUTES or (
            focus is not None and (not isinstance(focus, str) or focus != "auto" and not ID.fullmatch(focus))):
        raise ValidationError("无效的处理规划目标或运行编号")
    warnings = []
    targets = production_targets.get(service.store, tid)
    refs = service.catalog.references(tid)
    dem = (task.get("reference_dem") or {}).get("product_id")
    image_ids = {p["id"] for p in refs if p["id"] != dem}
    selected = {p["id"] for p in refs if p["selected"] and p["id"] != dem}
    product = None
    if dem:
        try:
            product = service.catalog.detail(tid, dem)
        except KeyError:
            warnings.append("参考 DEM 已不在本地目录，请重新指定")
    label, target, _ = ROUTES[route]
    reference = reference_status(task, product)
    environment = service.environment()
    graph = plan(task, refs, environment, target, reference)
    if route=="mosaic":
        graph["selected_tiffs"] = sum(p["id"] in selected and p["path"].lower().endswith((".tif",".tiff"))
                                      for p in refs)
        graph["selected_non_ortho"] = 0
        if graph["selected_tiffs"]:
            from .production_catalog import inputs
            graph["selected_non_ortho"] = sum(
                1 for item in inputs(service.store, tid, selected_tiffs_only=True)
                if item["id"] in selected and item.get("non_ortho"))
    tools = {tool["name"]: tool for tool in environment["tools"]}
    for node in graph["nodes"]:
        if node["tool"]:
            tool = tools.get(node["tool"], {})
            node["tool_status"] = ("missing" if not tool.get("path") else
                                   "checked" if tool.get("runtime_status") == "passed" else "unchecked")
    from .jobs import equivalent_snapshot, snapshot_for
    import json
    graph["audit"] = None
    with service.store.connection() as db:
        row = db.execute("SELECT status,snapshot,ended_at,checked_count,total_count FROM runs WHERE task_id=? ORDER BY created_at DESC,rowid DESC LIMIT 1",(tid,)).fetchone()
    if row:
        try:
            frozen = json.loads(row["snapshot"])
            graph["audit"] = dict(status=row["status"], ended=row["ended_at"], count=row["checked_count"],
                                  total=row["total_count"], current=equivalent_snapshot(frozen,snapshot_for(task,refs)))
        except READ_ERRORS:
            warnings.append("审计记录无法核对，请重新审计")
    graph["task_id"] = tid
    graph.update(route=route, goal_route=GOALS[task["goal"]], route_name=label, routes={k: v[0] for k, v in ROUTES.items()},
                 revision=task["revision"], has_region=bool(task.get("region")), targets=targets,
                 catalog_count=len(image_ids), selected_ids=sorted(selected) if len(selected) <= 240 else [], warnings=warnings)
    for name, read, text in (
        ("acquisition", _acquisition, "在线选片或下载历史无法读取，请在原页面核对"),
        ("queue", _counts, "暂时无法核对本任务的计算队列"),
    ):
        try:
            graph[name] = read(service, tid)
        except READ_ERRORS:
            warnings.append(text)
    try:
        from .workflow_product import describe
        versions=describe(service.production,task,targets)
        if versions["version"]:
            graph["versions"]=versions
        if versions["product"] and not versions["ready"]:
            warnings.append("已采用成果需复核 · "+versions["reason"])
        choices, history, solution, unresolved = _runs(service, task, route, focus, targets, warnings, refs,versions)
    except READ_ERRORS as exc:
        if isinstance(exc, ValidationError) and str(exc).startswith("所选运行"):
            raise
        warnings.append("本任务的运行目录无法核对，请检查位置与访问权限")
        choices, history, solution, unresolved = [], [], None, True
    graph.update(runs=choices, lineage=history, unverified_chain=unresolved)
    for row in history:
        ids = set(row.pop("scene_ids"))
        row.update(inputs=len(ids), matches_selection=ids == selected if ids and selected else None)
    try:
        camera_ids = set((history[0].get("camera_inputs") or {}).pop("ids",[])) if history else set()
        graph["network"] = _controls(service, task, camera_ids or selected, solution)
        graph["network"]["via_camera"] = bool(camera_ids)
    except READ_ERRORS:
        if solution:
            graph["unverified_chain"] = True
        warnings.append("控制网或相机解记录无法核对，请打开控制网检查原始版本")
    try:
        records = service.laser.history(tid)
        groups = [r for r in records["collections"] if not r.get("previous")]
        frozen = [r for r in groups if r.get("frozen")]
        graph["laser"] = dict(count=len(groups), frozen=len(frozen),
                              latest=frozen[0]["core_by_role"] if frozen else None)
        warnings.extend(records["issues"][:3])
    except READ_ERRORS:
        warnings.append("无法核对 LOLA 分组，请打开激光点页面检查")
    if (service.store.get_task(tid)["revision"] != task["revision"]
            or production_targets.get(service.store, tid) != targets):
        raise ValidationError("检查期间任务或生产目标发生变化，请刷新处理规划")
    from .workflow_path import describe
    from .production_registration import attach
    attach(service.store, tid, [item for item in graph["lineage"] if "attempt" in item and "hash" in item])
    graph["path"]=describe(graph,refs)
    from .workflow_follow import current
    graph["follow"]=current(service,tid)
    return graph

