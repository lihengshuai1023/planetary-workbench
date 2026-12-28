"""任务级同名点控制网。原始匹配与每个筛选版本独立保存。"""
import csv
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import uuid
from pathlib import Path

from . import control_graph as graph, control_measurements as measurements, control_edges as edges
from .dependencies import child_environment
from .auditstate import atomic_json, fingerprint
from .domain import ConflictError, ValidationError
from .filechecks import inspect_reference
from .production import ACTIVE, directory, document, locked
from .production_inputs import check_source, reference
from .store import now

HEX = re.compile(r"[0-9a-f]{32}")
MAX_DATA = 128 * 1024**2
MAX_PREVIEW = 8 * 1024**2
RESERVE = 512 * 1024**2
WINDOWS = threading.BoundedSemaphore(3)
PUBLIC_INPUT = ("id", "name", "product", "path")


def _id(value):
    if not isinstance(value, str) or not HEX.fullmatch(value):
        raise ValidationError("无效的控制网或版本编号")
    return value


def _run(root, task, ident):
    return directory(directory(directory(Path(root), "control"), task), _id(ident))


def _state(run, *, refresh=True):
    def load():
        result = document(run / "state.json")
        if result["id"] != run.name or result["task_id"] != run.parent.name:
            raise ValidationError("控制网与所属任务不符")
        return result
    state = load()
    if refresh and state["status"] in ACTIVE:
        try:
            with locked(run / "worker.lock"):
                state = load()
                if state["status"] in ACTIVE:
                    from .control_cache import restart_note
                    help_text=restart_note(run,state) or ("，可点击“断点续算”" if state.get("resumable") else "，请重新构建")
                    state.update(status="interrupted", message="后台匹配中断"+help_text, finished_at=now())
                    atomic_json(run / "state.json", state)
        except BlockingIOError:
            pass
    return state


def checked_bytes(path, sha=None, limit=MAX_DATA):
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= limit:
        raise ValidationError("控制网文件缺失或大小异常，请检查记录")
    data = path.read_bytes()
    if sha is not None and hashlib.sha256(data).hexdigest() != sha:
        raise ValidationError("控制网文件内容已变化，请重新构建")
    return data


def load_data(path, sha=None):
    try:
        return json.loads(checked_bytes(path, sha))
    except (json.JSONDecodeError, UnicodeError, RecursionError) as exc:
        raise ValidationError("控制网文件格式错误") from exc


def write_data(path, data):
    """大数组以紧凑格式写入。文件所在的临时目录只在全部检查完成后发布。"""
    blob = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    if len(blob) > MAX_DATA:
        raise ValidationError("控制网数据过大，请降低每景特征数或减少输入")
    with path.open("xb") as stream:
        stream.write(blob)
        stream.flush()
        os.fsync(stream.fileno())
    return hashlib.sha256(blob).hexdigest()


def write_network(path, data):
    """Commit each edge separately for large runs, hash the entire index."""
    if len(data["images"]) <= 12 and sum(len(p["matches"]) for p in data["pairs"]) <= 24000:
        return write_data(path, data)
    folder = directory(path.parent, "edges", True)
    index = dict(data, storage="edges_v2", pairs=[])
    for p in data["pairs"]:
        name = f'{p["left"]}-{p["right"]}.json'
        sha = write_data(folder/name, p["matches"])
        index["pairs"].append({k:v for k,v in p.items() if k!="matches"} | {"matches_sha256":sha})
    for key in ("points","overrides","excluded_measures"):
        if key in data:
            index[key+"_sha256"] = write_data(path.parent/(key+".json"),index.pop(key))
    return write_data(path,index)


def read_network(path, sha, header=False):
    index = load_data(path, sha)
    if index.get("storage")!="edges_v2" or header:
        return index
    folder = directory(path.parent,"edges")
    for p in index["pairs"]:
        name = f'{p["left"]}-{p["right"]}.json'
        p["matches"] = load_data(folder/name,p.pop("matches_sha256"))
    for key in ("points","overrides","excluded_measures"):
        if key+"_sha256" in index:
            index[key] = load_data(path.parent/(key+".json"),index.pop(key+"_sha256"))
    del index["storage"]
    return index


def _version(run, state, version, *, header=False):
    _id(version)
    item = next((v for v in state["versions"] if v["id"] == version), None)
    if state["status"] != "succeeded" or not item:
        raise ValidationError("本次控制网没有此筛选版本")
    folder = directory(directory(run, "versions"), version)
    data = read_network(folder / "network.json", item["sha256"], header)
    if (data.get("task_id"), data.get("run_id"), data.get("version")) != (state["task_id"], run.name, version):
        raise ValidationError("控制网版本归属不符")
    return data, item["sha256"]


def _stale(images):
    try:
        for image in images:
            check_source(image)
            if inspect_reference(image, include_metadata=True)["status"] != "attributes_match":
                return True
    except (ValidationError, OSError):
        return True
    return False


def _source_review(data):
    """逐景标明需要核对的原片，不更改已保存的控制网或核验条件。"""
    changed = [i for i, image in enumerate(data["images"]) if _stale([image])]
    data["stale"] = bool(changed)
    if changed:
        data["stale_images"] = changed
    return data


def frozen_pair(root, task_id, binding, image_ids):
    """供双景平差使用。只返回直接匹配且保留下来的边，按指定左右片方向排序。"""
    run = _run(root, task_id, binding["run_id"])
    data, sha = _version(run, _state(run), binding["version"])
    measurements.verify_pixel_roles(data.get("overrides", {}), data["points"])
    if data.get("summary",{}).get("ground",{}).get("fit"):
        raise ValidationError("该版本含外部地控。请到联合平差选择外部地控求解，再将相机版本带入处理")
    ids = [image["id"] for image in data["images"]]
    if len(image_ids) != 2 or len(set(image_ids)) != 2 or not set(image_ids).issubset(ids):
        raise ValidationError("控制网不含指定的两幅输入影像")
    i, j = (ids.index(key) for key in image_ids)
    images = [data["images"][k] for k in (i, j)]
    if _stale(images):
        raise ValidationError("控制网对应的影像或伴随标签已变化，请重新构建")
    pair = next((p for p in data["pairs"] if (p["left"], p["right"]) == (min(i, j), max(i, j))), None)
    if pair is None:
        raise ValidationError("这两景没有直接量测，请在控制网中检查对应像对")
    matches = [m[:4] if i < j else m[2:4]+m[:2] for m in pair["matches"] if m[6] and not m[7]]
    return {**binding, "sha256": sha, "matches": matches, "images": [
        {k: img[k] for k in ("id", "path", "sha256", "width", "height")} for img in images
    ]}


def save_version(run, state, network):
    """由运行控制锁保护，先原子发布内容，再更新历史。"""
    if shutil.disk_usage(run).free < RESERVE + MAX_DATA:
        raise ValidationError("工作台空间不足，无法保存控制网版本")
    versions = directory(run, "versions", True)
    version = uuid.uuid4().hex
    network.update(version=version, created_at=now())
    if "dem_recipe_sha256" in state:
        # Bind the ordered DEM pairs into the version hash used by joint adjustment.
        network["dem_recipe_sha256"] = state["dem_recipe_sha256"]
    with tempfile.TemporaryDirectory(dir=versions) as temp:
        sha = write_network(Path(temp) / "network.json", network)
        Path(temp).rename(versions / version)
    item = {k: network[k] for k in ("created_at", "base_version", "summary", "filters")}
    state["versions"].insert(0, dict(item, id=version, sha256=sha))
    atomic_json(run / "state.json", state)


def network_data(state, raw, limits, base=None, excluded=(), poll=lambda: None):
    result = measurements.build(raw, limits, base, excluded, poll)
    if raw.get("schedule"):
        result["schedule"] = raw["schedule"]
    if raw.get("supplement_conflicts"):
        result["supplement_conflicts"] = raw["supplement_conflicts"]
        result["summary"]["warnings"].append(
            f"补试有 {len(raw['supplement_conflicts'])} 条冲突提名已隔离。请在控制网质量中复核原量测")
    result.update(schema=1, run_id=state["id"], task_id=state["task_id"], revision=state["revision"],
                  options=state["options"], created_at=now(), version=None, grid_size=graph.GRID)
    return result


def _windows(run, prefix, images, requests, side):
    if not prefix or not (Path(prefix) / "bin/python").is_file():
        raise ValidationError("请在基础配置选择提供 GDAL、OpenCV 和 NumPy 的科研环境")
    selected, windows = [], []
    for i, x, y in requests:
        if type(i) is not int or not 0 <= i < len(images):
            raise ValidationError("请选择控制网中的原图")
        image = images[i]
        measurements.validate_xy(image, x, y)
        selected.append(image)
        windows.append(dict(path=image["path"], width=image["width"], height=image["height"],
                            sample=x, line=y))
    if _stale(selected):
        raise ValidationError("来源影像或标签已变化，请刷新本地输入并重新构网")
    with WINDOWS, tempfile.TemporaryDirectory(dir=run) as tmp:
        work = Path(tmp)
        env = child_environment(prefix)
        env.update(HOME=tmp, TMPDIR=tmp, XDG_CACHE_HOME=tmp, GDAL_PAM_ENABLED="NO",
                   GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR", GDAL_NUM_THREADS="1", PROJ_NETWORK="OFF")
        atomic_json(work / "request.json", dict(windows=windows, side=side))
        try:
            proc = subprocess.run([str(Path(prefix)/"bin/python"), "-I", "-B",
                                   str(Path(__file__).with_name("control_match.py"))],
                                  cwd=work, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.PIPE, timeout=30)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ValidationError("读取原图超时或工具不可用，请检查影像及基础配置") from exc
        if proc.returncode:
            raise ValidationError(proc.stderr[-1000:].decode("utf8","replace").strip() or "无法读取原图")
        result = load_data(work/"windows.json")
        if not isinstance(result, list) or len(result)!=len(requests) or _stale(selected):
            raise ValidationError("读取过程中来源发生变化或返回值不完整，请重新检查")
        return result


PAGE_SIZE = 6000


def _excluded_labels(data, run, parent=None):
    """Only the review response may name a rejected candidate by its former track."""
    version = data.get("base_version")
    excluded = data.get("excluded")
    if not version or not excluded or not isinstance(excluded, list):
        return data
    try:
        if parent is None:
            parent, digest = _version(run, _state(run, refresh=False), version, header=True)
            if not digest:
                return data
        if (parent["version"] != version or parent["run_id"] != data["run_id"]
                or parent["task_id"] != data["task_id"]
                or [measurements.frame(i) for i in parent["images"]] !=
                   [measurements.frame(i) for i in data["images"]]):
            return data
        removed = {code for code in excluded if isinstance(code, str) and code}
        removed.difference_update(p["id"] for p in data["points"])
        pairs = {(p["left"], p["right"]): p for p in parent["pairs"]}
        if not removed or len(pairs) != len(parent["pairs"]):
            return data
        labels = {}
        offset = 0
        for pair in data["pairs"]:
            # Exclusions can also mask nearby candidates on later regrades.
            # Require a unique, exact match of both observations and both scores.
            targets = {}
            for j, row in enumerate(pair["matches"], 1):
                if not row[6] and row[7] == "手动排除":
                    key = tuple(row[:6])
                    targets[key] = offset+j if key not in targets else None
            offset += len(pair["matches"])
            a, b = pair["left"], pair["right"]
            if not targets or (a, b) not in pairs:
                continue
            old = pairs[a, b]
            if parent.get("storage") == "edges_v2":
                # Never materialize a second large network to label a few points.
                folder = directory(run/"versions"/version, "edges")
                rows = load_data(folder/f"{a:d}-{b:d}.json", old["matches_sha256"])
            else:
                rows = old["matches"]
            prior = {}
            for row in rows:
                if row[6] and not row[7]:
                    key = tuple(row[:6])
                    if key in targets:
                        prior[key] = row[6] if key not in prior else None
            for key, code in prior.items():
                if targets[key] and code in removed:
                    labels[str(targets[key])] = code
        return dict(data, excluded_labels=labels) if labels else data
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError):
        # A missing or damaged parent must not block a verified child version.
        return data


def page(data, query=None, *, run=None):
    """Paginate the review, never the filter, quality report or exported network."""
    if "supplement_conflicts" in data:
        data = {k:v for k,v in data.items() if k!="supplement_conflicts"}
    if query is None:
        query = {}
    if not isinstance(query,dict) or set(query)-{"pair","state","text","offset"}:
        raise ValidationError("控制网浏览条件无效")
    pair = query.get("pair")
    offset = query.get("offset",0)
    term = query.get("text","")
    state = query.get("state","kept" if data["points"] else "")
    if (type(offset) is not int or offset<0 or offset%PAGE_SIZE or state not in ("","kept","rejected") or
            not isinstance(term,str) or len(term)>80 or
            pair is not None and (type(pair) is not int or not 0<=pair<len(data["pairs"]))):
        raise ValidationError("请核对像对、筛选状态和页码")
    local = data["summary"]["candidates"] <= 24000 and len(data.get("overrides",{}))<=3000
    if run is not None and (local or state != "kept"):
        data = _excluded_labels(data, run)
    if local:
        return data
    pairs=[]
    chosen=set()
    count=0
    source_index=0
    text=term.strip().lower()
    labels=data.get("excluded_labels",{})
    visible={}
    for i,p in enumerate(data["pairs"]):
        subset=[]
        if pair is None or i==pair:
            for j,row in enumerate(p["matches"]):
                code=row[6]
                if state and (state=="kept")!=bool(code):
                    continue
                number=source_index+j+1
                old=labels.get(str(number)) if labels and not code else None
                if text and text not in (code or "候选 "+str(number)).lower() and text not in (old or "").lower():
                    continue
                if offset<=count<offset+PAGE_SIZE:
                    subset.append(row if code else [*row[:8],number])
                    if code:
                        chosen.add(code)
                    elif old:
                        visible[str(number)]=old
                count+=1
        source_index+=len(p["matches"])
        pairs.append(dict(p,matches=subset))
    points=[p for p in data["points"] if p["id"] in chosen]
    if labels:
        data=dict(data,excluded_labels=visible)
    records={code:dict(track_id=code,status=t["status"],kind=t["kind"]) for code,t in data.get("overrides",{}).items()}
    return dict(data,pairs=pairs,points=points,overrides=records,window=dict(pair=pair,text=term,state=state,
                total=count,offset=offset,limit=PAGE_SIZE))


def _csv(data):
    from collections import defaultdict
    def safe(value):
        return "'"+value if value.lstrip().startswith(("=", "@", "+", "-")) else value
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    from . import control_reference as ref
    records=data.get("overrides",{})
    ground_fields=ref.FIELDS if any(t.get("ground") for t in records.values()) else ()
    extra=["purpose","sigma_x","sigma_y","rho","window","source","image_sha256"] if records else []
    if ground_fields:
        extra.extend(ref.COLUMNS)
    # A multiview track is not necessarily a star centred on the first row.
    # Image IDs keep the actual links intact after a spreadsheet sort.
    multiview=any(len(p["measures"])>2 for p in data["points"]) or any(
        t["status"] in ("tune","check") and len(t["measures"])>2 for t in records.values())
    links=defaultdict(list)
    if multiview:
        extra.extend(["direct_image_ids","reference_image_id"])
        for pair in data["pairs"]:
            for row in pair["matches"]:
                if row[6] and not row[7] and row[6] not in records:
                    links[row[6]].append((pair["left"],pair["right"]))
    writer.writerow(["point_id", "image_id", "product_id", "file", "sample_1based", "line_1based",
                     "view_count", "task_id", "run_id", "version",*extra])
    def write(key,values):
        track=records.get(key,{})
        ground=track.get("ground",{})
        cov={m["index"]:[m[k] for k in ("sigma_x","sigma_y","rho")] for m in track.get("measures",())}
        primary=track.get("reference")
        if multiview:
            neighbors={i:[] for i,x,y in values}
            for a,b in track.get("links",links.get(key,())):
                if a in neighbors and b in neighbors:
                    neighbors[a].append(data["images"][b]["id"])
                    neighbors[b].append(data["images"][a]["id"])
            if primary not in neighbors:
                primary=values[0][0]
        for index,x,y in sorted(values,key=lambda row:row[0]!=primary):
            image=data["images"][index]
            info=[track.get("purpose","fit"),*cov.get(index,[1.,1.,0.]),safe(track.get("window","")),
                  safe(track.get("method") or "csv"),image.get("sha256",""),
                  *(ground.get(k,"") for k in ground_fields)] if records else []
            if multiview:
                info.extend([";".join(sorted(neighbors[index])),data["images"][primary]["id"]])
            writer.writerow([key,image["id"],safe(image["product"]),safe(image["name"]),
                             x+1,y+1,len(values),data["task_id"],data["run_id"],data["version"],*info])
    for point in data["points"]:
        write(point["id"],point["measures"])
    for key,track in records.items():
        if track["status"] in ("tune","check"):
            write(key,[(m["index"],m["sample"],m["line"]) for m in track["measures"] if m["active"]])
    return stream.getvalue().encode("utf-8-sig")


def _sources(ref):
    source=ref["metadata"].get("production_source") or ref.get("inferred_source") or {}
    return source.get("inputs",[])


def _input(task, ref):
    metadata = ref["metadata"]
    path = Path(ref["path"])
    reason = ""
    if ref["id"] == (task.get("reference_dem") or {}).get("product_id"):
        reason = "任务参考地形"
    elif path.suffix.lower() not in (".cub", ".img", ".tif", ".tiff"):
        reason = "仅支持单波段 CUB、IMG 或 TIFF"
    elif metadata.get("raster_failure",{}).get("read_error"):
        reason = "上次读取栅格失败，请在本地输入重新检查栅格空间信息或更换文件"
    elif metadata.get("label_conflicts"):
        reason = "标签与元数据存在冲突"
    elif str(metadata.get("target") or "").upper() not in ("", "MOON", "LUNA", "月球"):
        reason = "元数据声明的目标非月球"
    return dict(id=ref["id"], path=str(path), name=path.name, product=str(metadata.get("product_id") or path.stem),
                source_ids=_sources(ref), eligible=not reason, reason=reason, size=ref["size"],
                mtime_ns=str(ref["mtime_ns"]), selected=bool(ref["selected"]))


class ControlNetworks:
    def __init__(self, service):
        self.service = service
        self.store = service.store
        self.root = self.store.data_dir

    def _folder(self, task_id, ident):
        self.store.get_task(task_id)
        return _run(self.root, task_id, ident)

    def overview(self, task_id):
        task = self.store.get_task(task_id)
        from .production import identify_products
        inputs=self.service.catalog.list(task_id)
        identify_products(self.service.store.data_dir,task_id,inputs)
        return {"inputs": [_input(task, ref) for ref in inputs], "max_edges": edges.MAX_EDGES,
                "prefix": self.service.environment().get("selected_prefix"), "runs": self.history(task_id, issues=[])}

    def history(self, task_id, *, refresh=True, issues=None):
        self.store.get_task(task_id)
        if not (self.root / "control" / task_id).exists():
            return []
        folder = directory(directory(self.root, "control"), task_id)
        runs = []
        skipped = 0
        for run in folder.iterdir():
            if HEX.fullmatch(run.name) and not run.is_symlink() and (run / "state.json").is_file():
                try:
                    state = _state(run, refresh=refresh)
                    if issues is not None and (
                            not all(isinstance(state[k], str) and state[k] for k in ("created_at", "status"))
                            or not isinstance(state["inputs"], list) or not isinstance(state["versions"], list)
                            or any(not isinstance(v["summary"], dict) for v in state["versions"])):
                        raise ValidationError("控制网记录不完整")
                    if state["status"] in ACTIVE and (run / "cancel.json").is_file():
                        state["message"] = "正在停止…"
                    runs.append(state)
                except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
                    if issues is None:  # 构网与生产校验不能依据不完整的记录。
                        raise
                    skipped += 1
        if skipped:
            issues.append(f"有 {skipped} 条控制网记录无法读取，已跳过")
        return sorted(runs, key=lambda s: s["created_at"], reverse=True)

    def _plan(self, task_id, body, *, csv_text=None):
        task = self.store.get_task(task_id)
        if not isinstance(body, dict) or set(body) - {"ids", "options", "filters", "connections", "reviewed","guided","dem_recipe"}:
            raise ValidationError("无效的控制网构建参数")
        ids = body.get("ids")
        if (not isinstance(ids, list) or not 2 <= len(ids) <= graph.MAX_IMAGES
                or not all(isinstance(key, str) and 0 < len(key) <= 128 for key in ids) or len(set(ids)) != len(ids)):
            raise ValidationError("请选择 2–64 幅不同的本地影像")
        opts = graph.options(body.get("options", {}))
        limits = graph.filters(body.get("filters", {}), len(ids), guided="guided" in body)
        images, refs, seen = [], [], set()
        connections = body.get("connections", {})
        edges.rules(connections,len(ids))
        for key in ids:
            try:
                ref = self.service.catalog.detail(task_id, key)
            except KeyError as exc:
                raise ValidationError("找不到当前任务的输入，请刷新本地目录") from exc
            info = _input(task, ref)
            if not info["eligible"]:
                raise ValidationError(info["name"] + " · " + info["reason"])
            image = reference(ref)
            inode = tuple(image["attrs"][:2])
            if inode in seen:
                raise ValidationError("多个输入指向同一个文件，请移除重复影像")
            seen.add(inode)
            image.update(product=info["product"], mtime_ns=ref["mtime_ns"], metadata_signature=ref["metadata_signature"])
            images.append(image)
            refs.append(ref)
        recipe = None
        if "dem_recipe" in body:
            from .control_recipe import for_network
            recipe = for_network(body["dem_recipe"], images)
        prefix = self.service.environment().get("selected_prefix")
        if not prefix or not (Path(prefix) / "bin/python").is_file():
            raise ValidationError("请在「基础配置」中选择包含 OpenCV、GDAL 和 NumPy 的科研环境")
        guided=None
        if "guided" in body:
            from .control_ground import plan as ground_plan
            schedule,guided=ground_plan(self.service,task,body["guided"],images,connections)
            limits["min_pair"]=guided["options"]["minimum"]
        elif csv_text is not None:
            from .control_import import parse
            schedule,_ = parse(csv_text,images)
        else:
            schedule=edges.schedule(len(ids),connections,*edges.evidence(self.service,task,refs,prefix))
        plan = dict(images=images, revision=task["revision"], task_id=task_id, options=opts, filters=limits,
                    prefix=prefix,schedule=schedule)
        if recipe:
            plan["dem_recipe"] = recipe
        ancestry = [{r["id"], *_sources(r)} for r in refs]
        related = [(i+1,j+1) for i in range(len(refs)) for j in range(i+1,len(refs)) if ancestry[i] & ancestry[j]]
        if related:
            plan["lineage_warning"] = ("所选影像含同源派生成果 · " +
                "、".join(f"{a} 与 {b}" for a,b in related[:6]) +
                f" 等共 {len(related)} 对。可用于配准或流程验证，不能作为独立精度检查。")
        if guided:
            from .production import MAX_DOCUMENT
            plan["guided"]=guided
            if len(json.dumps(plan,ensure_ascii=False,allow_nan=False,indent=2).encode())>MAX_DOCUMENT-2048:
                raise ValidationError("冻结后的检测表与正射方案超过 16 MiB，请提高最低置信度、减小直径范围或分批构网")
        if "reviewed" in body and body["reviewed"]!=fingerprint(plan):
            raise ValidationError("输入影像、匹配设置或候选连接已有变化，请重新预览像对")
        return plan

    def preview(self, task_id, body):
        plan=self._plan(task_id,body)
        return {"reviewed":fingerprint(plan),"schedule":plan["schedule"],"lineage_warning":plan.get("lineage_warning")}

    def supplement(self,task_id,ident,body):
        """Inspect alternatives, preview a branch, then run only a confirmed plan."""
        from . import control_reinforce, control_inheritance
        from .production import MAX_DOCUMENT
        if (not isinstance(body,dict) or set(body) not in (
                {"version"},{"version","conflict_page"},{"version","links"},{"version","links","reviewed"},
                {"version","links","densify"},{"version","links","densify","reviewed"})
                or "densify" in body and not isinstance(body["densify"],list)):
            raise ValidationError("请选择已保存的地形辅助构网版本和要补试的像对")
        run=self._folder(task_id,ident)
        state=_state(run)
        if "conflict_page" in body:
            net,_ = _version(run,state,body["version"])
            return control_inheritance.review(net,body["conflict_page"])
        data,sha=_version(run,state,body["version"],header=True)
        inherit = bool(data.get("base_version") or
                       data.get("schedule",{}).get("supplement",{}).get("inherit"))
        if not inherit and state["versions"][-1]["id"]!=body["version"]:
            raise ValidationError("父版本不明确，请先切换到初始自动构网版本")
        plan=document(run/"plan.json")
        if (plan.get("id")!=ident or plan.get("task_id")!=task_id or
                fingerprint(plan)!=state["plan_sha256"] or "guided" not in plan or
                not plan["schedule"]["guided"].get("support")):
            raise ValidationError("原方案缺少纹理采样或已变化，请重新预览并构建地形辅助控制网")
        if _stale(plan["images"]):
            raise ValidationError("相机影像已变化，请重新构建")
        control_reinforce.validate_source(self.service,plan)
        if inherit:
            data,sha = _version(run,state,body["version"])
        if "links" not in body:
            result = control_reinforce.assess(plan,data)
            if inherit:
                result["inherit"] = control_inheritance.describe(data)
            return result
        info=control_reinforce.extend(plan,data,sha,body["links"],densify=body.get("densify"))
        if inherit:
            control_inheritance.prepare(plan,data,info)
        from . import control_cache
        recalculating={f"pair-{a}-{b}.json" for a,b in info.get("densify",())}
        info["cached"]=len(set(control_cache.available(run,state))-recalculating) if info["reuse_possible"] and not inherit else 0
        if len(json.dumps(plan,ensure_ascii=False,allow_nan=False,indent=2).encode())>MAX_DOCUMENT-2048:
            raise ValidationError("补试方案超过存储上限，请减少连接或分批构网")
        review=fingerprint(plan)
        if "reviewed" not in body:
            return dict(reviewed=review,summary=info)
        if body["reviewed"]!=review:
            raise ValidationError("补试范围或来源变化，请重新预览")
        return self._launch(task_id,plan)

    def retry(self, task_id, ident, body=...):
        from .production import RETRYABLE, MAX_DOCUMENT
        from . import control_inheritance, control_reinforce
        if body is ...:
            body = {}
        if not isinstance(body,dict) or set(body) not in (set(),{"version","sha256"}):
            raise ValidationError("请刷新控制网记录并选择要重试的已保存版本")
        run=self._folder(task_id,ident)
        state=_state(run)
        if state["status"]=="succeeded":
            if not body:
                raise ValidationError("重试失败像对需要指定已保存的量测版本及摘要，请刷新控制网记录")
        elif state["status"] not in RETRYABLE or body or state.get("versions"):
            raise ConflictError("当前没有待恢复的构网作业")
        plan=document(run/"plan.json")
        if (plan.get("id")!=ident or plan.get("task_id")!=task_id or "schedule" not in plan or
                fingerprint(plan)!=state["plan_sha256"]):
            raise ValidationError("原构网计划不支持续算或已有变化，请重新构建")
        if _stale(plan["images"]):
            raise ValidationError("原始输入已更改，请重新选择影像并构建")
        if body:
            net,sha=_version(run,state,body["version"],header="guided" not in plan)
            if sha!=body["sha256"]:
                raise ValidationError("量测版本摘要已变化，请重新打开控制网核查")
            if "guided" in plan:
                control_reinforce.validate_source(self.service,plan)
                control_inheritance.retry(plan,net,sha)
            else:
                from .control_sift_retry import prepare
                prepare(run,state,plan,net,sha)
        prefix=self.service.environment().get("selected_prefix")
        if not prefix or not (Path(prefix)/"bin/python").is_file():
            raise ValidationError("请先配置科研环境")
        if "guided" in plan and plan["prefix"]!=prefix:
            raise ValidationError("处理环境已变化，请重新预览地形辅助构网")
        if "sift_retry" in plan["schedule"] and plan["prefix"]!=prefix:
            raise ValidationError("SIFT 特征环境已变，请恢复原环境或另行构建")
        plan.update(resume_from=ident,prefix=prefix)
        if len(json.dumps(plan,ensure_ascii=False,allow_nan=False,indent=2).encode())>MAX_DOCUMENT-2048:
            raise ValidationError("重试方案超过存储上限，请保留当前版本并分批构网")
        return self._launch(task_id,plan)

    def start(self, task_id, body):
        return self._launch(task_id,self._plan(task_id,body))

    def start_import(self, task_id, body):
        if (not isinstance(body,dict) or set(body)-{"dem_recipe"}!={"ids","csv"}
                or not isinstance(body["csv"],str)):
            raise ValidationError("请选择原始影像及其量测 CSV")
        plan=self._plan(task_id,{k:v for k,v in body.items() if k!="csv"},csv_text=body["csv"])
        plan["csv"]=body["csv"]
        return self._launch(task_id,plan)

    def _launch(self, task_id, plan):
        schedule=plan["schedule"]
        if not schedule["count"]:
            raise ValidationError("没有可匹配的连接，请核对重叠范围或手动指定像对")
        folder = directory(directory(self.root, "control", True), task_id, True)
        try:
            with locked(folder.parent / "slot.lock", grace=.35) as slot:
                estimate=RESERVE+2*MAX_DATA+len(plan["images"])*(MAX_PREVIEW+plan["options"]["features"]*550)
                if "guided" in plan:
                    estimate+=max(i["size"] for i in plan["images"])+len(plan["schedule"]["pairs"])*65536
                if shutil.disk_usage(folder).free < estimate:
                    raise ValidationError(f"工作台磁盘空间不足，请至少预留 {estimate/1024**3:.2f} GiB")
                run = directory(folder, uuid.uuid4().hex, True)
                plan["id"] = run.name
                sha = fingerprint(plan)
                atomic_json(run / "plan.json", plan)
                n = len(plan["images"])
                state = {key: plan[key] for key in ("id", "task_id", "revision", "options", "filters")}
                state.update(created_at=now(), status="queued", completed=0, total=2*n+schedule["count"]+1,
                             planned=schedule["count"], resume_from=plan.get("resume_from"), resumable=True,
                             message="正在准备控制网", versions=[], plan_sha256=sha,
                             inputs=[{k: img[k] for k in PUBLIC_INPUT} for img in plan["images"]])
                if "dem_recipe" in plan:
                    state.update(dem_pair_count=len(plan["dem_recipe"]["pairs"]),
                                 dem_recipe_sha256=fingerprint(plan["dem_recipe"]))
                if "guided" in plan:
                    from .control_inheritance import attempts
                    sub = schedule.get("supplement",{})
                    count = len(attempts(sub)) if sub.get("inherit") else schedule["count"]
                    state.update(guided=plan["guided"]["run"],total=3*n+count+1)
                elif retry:=schedule.get("sift_retry"):
                    state["total"]=2*n+len(retry["pairs"])+1
                if "csv" in plan:
                    state.update(imported=schedule["tracks"],total=2*n+1,message="正在核验量测与影像")
                with locked(run / "worker.lock") as worker, (run / "worker.log").open("xb") as log:
                    atomic_json(run / "state.json", state)
                    try:
                        proc = subprocess.Popen(
                            [sys.executable, "-B", "-m", "planetary_workbench.control_worker",
                             str(run), sha, str(slot), str(worker)],
                            cwd=Path(__file__).resolve().parent.parent, pass_fds=(slot, worker),
                            start_new_session=True, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
                    except OSError as exc:
                        state.update(status="failed", message="控制网进程启动失败", finished_at=now())
                        atomic_json(run / "state.json", state)
                        raise ValidationError(state["message"]) from exc
                    threading.Thread(target=proc.wait, daemon=True).start()
                return state
        except BlockingIOError as exc:
            raise ConflictError("当前有控制网构建或平差正在运行。请在控制网或平差记录查看进度，完成后再试。") from exc

    def cancel(self, task_id, ident):
        run = self._folder(task_id, ident)
        with locked(run / "control.lock", wait=True):
            state = _state(run)
            if state["status"] not in ACTIVE:
                raise ConflictError("该控制网已结束")
            atomic_json(run / "cancel.json", {"at": now()})
            return {**state, "message": "正在停止…"}

    def detail(self, task_id, ident, version):
        run = self._folder(task_id, ident)
        data, _ = _version(run, _state(run), version)
        return _source_review(data)

    def review(self,task_id,ident,body):
        if not isinstance(body,dict) or set(body)-{"version","window","filters"}:
            raise ValidationError("请指定控制网版本")
        if "filters" in body:
            data=self.filter(task_id,ident,dict(base_version=body.get("version"),filters=body["filters"],save=False))
            return page(data,body.get("window"))
        run = self._folder(task_id, ident)
        data, _ = _version(run, _state(run), body.get("version"))
        return page(_source_review(data), body.get("window"), run=run)

    def inspect_point(self, task_id, ident, body):
        if not isinstance(body,dict) or set(body)!={"base_version","track_id"}:
            raise ValidationError("请指定控制网版本和点号")
        run = self._folder(task_id, ident)
        data, _ = _version(run, _state(run), body["base_version"])
        return measurements.record(data, body["track_id"])

    def paired_windows(self, task_id, ident, body):
        """Read native or georeferenced observations of the same immutable edge."""
        from . import joint_orthos
        if (not isinstance(body,dict) or set(body)-{"space"}!={"version","network_sha256","purpose","track","edge","side"}
                or body.get("space","native") not in ("native","ground","centered")
                or body["purpose"] not in ("fit","tune","check") or not body["track"]
                or type(body["side"]) is not int or body["side"] not in (33,65,129,257,513)):
            raise ValidationError("请指定同一量测版本的点号、用途和原图窗口大小")
        edge = body["edge"]
        if (not isinstance(edge,list) or len(edge)!=2 or any(type(i) is not int for i in edge)
                or not 0 <= edge[0] < edge[1]):
            raise ValidationError("请选择同一条实测连接上的两景")
        run = self._folder(task_id, ident)
        state = _state(run)
        net, token = _version(run, state, body["version"])
        if token != body["network_sha256"]:
            raise ValidationError("量测版本已变化，不能用其他版本替代，请重新打开对应记录")
        track = measurements.record(net, body["track"])
        if (track.get("status",track["purpose"]) != body["purpose"]
                or not any(sorted(pair)==edge for pair in track["links"])):
            raise ValidationError("所选地物的分组或直接量测关系不符，请核对原控制网")
        points = {m["index"]:m for m in track["measures"] if m["active"]}
        if not all(i in points for i in edge):
            raise ValidationError("此连接有停用或缺失的量测，无法同时定位两端")
        space = body.get("space","native")
        result = dict(track=track["track_id"], purpose=track["purpose"], version=net["version"],
                      network_sha256=token, space=space, ground_available=True)
        try:
            ev = joint_orthos.observation(net,track,edge,points)
        except ValidationError as exc:
            if space!="native":
                raise
            result.update(ground_available=False, ground_reason=str(exc))
        if space!="native":
            return dict(result, **joint_orthos.windows(self.service,run,state,net,edge,ev,space,body["side"]))
        requests = [(i,points[i]["sample"],points[i]["line"]) for i in edge]
        patches = _windows(run,self.service.environment().get("selected_prefix"),net["images"],requests,body["side"])
        frames = []
        for (i,x,y),patch in zip(requests,patches,strict=True):
            image = net["images"][i]
            frame = dict(index=i,x=x,y=y,patch=patch,sensor=None,unit=None)
            if image.get("space") == "unprojected_cube":
                from .camera_native import camera
                try:
                    meta = camera(image)
                except ValidationError:
                    # A measured raster need not have a usable scientific camera.
                    # Missing evidence leaves the quantity explicitly unknown.
                    if _stale([image]):
                        raise
                else:
                    frame["sensor"] = meta["sensor"]
                    if meta.get("level") == "calibrated":
                        frame["unit"] = meta.get("unit")
            frames.append(frame)
        return dict(result, frames=frames)

    def patch(self, task_id, ident, body):
        if (not isinstance(body,dict) or set(body)!={"base_version","index","sample","line","side"}
                or type(body["side"]) is not int or body["side"] not in (33,65,129,257,513)):
            raise ValidationError("请指定原图编号、列、行和有效的小窗尺寸")
        run = self._folder(task_id, ident)
        data, _ = _version(run, _state(run), body["base_version"], header=True)
        prefix = self.service.environment().get("selected_prefix")
        return _windows(run, prefix, data["images"], [(body["index"],body["sample"],body["line"])], body["side"])[0]

    def edit(self, task_id, ident, body):
        if (not isinstance(body,dict) or set(body)-{"base_version","draft","save","preview"}
                or type(body.get("save")) is not bool):
            raise ValidationError("请先预览本次修改，再另存控制网")
        run = self._folder(task_id, ident)
        base, sha = _version(run, _state(run), body.get("base_version"))
        if _stale(base["images"]):
            raise ValidationError("来源影像或标签已变化，不能对旧影像量测，请重新构网")
        data = measurements.revise(base, body.get("draft"))
        track = data["overrides"][data["edit_track"]]
        moved = [m for m in track["measures"] if m["active"] and m["source"] != "auto"]
        if moved:
            checks = _windows(run, self.service.environment().get("selected_prefix"), data["images"],
                              [(m["index"],m["sample"],m["line"]) for m in moved],1)
            for m, item in zip(moved, checks):
                if item["raw"] is None:
                    raise ValidationError(f"第 {m['index']+1} 景量测落在无效像元，请移到有效位置或停用")
        token = fingerprint([sha,track,data["summary"]])
        metrics = []
        for p in data["pairs"]:
            for m in p["matches"][-p.get("manual_count",0):] if p.get("manual_count") else ():
                if m[6] == track["track_id"]:
                    metrics.append(dict(left=p["left"],right=p["right"],error=m[5]))
        if not body["save"]:
            return dict(preview=token, track=track, summary=data["summary"], support=data["support"], metrics=metrics)
        if body.get("preview") != token:
            raise ValidationError("量测内容与预览不符，请重新检查")
        with locked(run/"control.lock", wait=True):
            if _stale(data["images"]):
                raise ValidationError("来源已变化，未保存量测")
            save_version(run, _state(run), data)
        data["stale"] = False
        return data

    def filter(self, task_id, ident, body):
        run = self._folder(task_id, ident)
        if (not isinstance(body, dict) or set(body)-{"base_version", "filters", "save", "excluded"}
                or type(body.get("save")) is not bool):
            raise ValidationError("筛选请求应指定预览或另存版本")
        excluded = body.get("excluded", [])
        if (not isinstance(excluded, list) or len(excluded)>72000 or
                not all(isinstance(p, str) and len(p)<=32 for p in excluded)):
            raise ValidationError("排除列表格式无效")
        state = _state(run)
        if state["status"] != "succeeded":
            raise ValidationError("控制网未完成，暂时无法筛选")
        base = None
        if body.get("base_version") is not None:
            base, _ = _version(run, state, body["base_version"])
        limits = body.get("filters", base["filters"] if base else state["filters"])
        raw = read_network(directory(run, "source") / "matches.json", state["raw_sha256"])
        if base is None and raw.get("schedule",{}).get("sift_retry"):
            # A reset must never bypass the inherited manual overlay or exclusions.
            base,_ = _version(run,state,state["versions"][-1]["id"])
        data = network_data(state, raw, limits, base, excluded)
        if body["save"]:
            with locked(run / "control.lock", wait=True):
                save_version(run, _state(run), data)
        return _excluded_labels(_source_review(data), run, base)

    def image(self, task_id, ident, index):
        run = self._folder(task_id, ident)
        state = _state(run)
        if (state["status"] != "succeeded" or not re.fullmatch(r"[0-9]{1,2}", index)
                or int(index) >= len(state["inputs"])):
            raise ValidationError("无效的控制网预览编号")
        path = directory(run, "source") / f"{int(index)}.png"
        return checked_bytes(path, state["previews"][int(index)], MAX_PREVIEW)

    def export(self, task_id, ident, version, kind):
        data = self.detail(task_id, ident, version)
        if kind == "export.csv":
            return _csv(data), "text/csv; charset=utf-8"
        if kind == "export.json":
            return json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode(), "application/json"
        raise ValidationError("不支持的控制网导出格式")
