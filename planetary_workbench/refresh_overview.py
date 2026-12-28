"""Read-only, version-bound downstream review; never prepare or launch work.

Keep the index separate from the hashed refresh worker so browsing an old
snapshot does not invalidate a pending computation. Only the normal production
preflight may authorize a new plan. The scope below is a metadata estimate.
"""
from collections import Counter, defaultdict
from functools import cached_property
import json
import math
from pathlib import Path
import re
import sqlite3

from . import production_derived as derived, production_refresh as refresh
from .auditstate import fingerprint
from .domain import ValidationError
from .production import ACTIVE, RETRYABLE, digest, directory, document, inspect_report, snapshot_for

TERRAIN, ORTHO, DISPLAY = derived.TERRAIN, derived.ORTHO, derived.DISPLAY
ERRORS = (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError, RecursionError)
RUN = re.compile("[a-f0-9]{32}")


class Record:
    def __init__(self, folder, ident):
        if not isinstance(ident,str) or not RUN.fullmatch(ident):
            raise ValidationError("无效的关联运行编号")
        self.path = directory(folder,ident)
        self.state = document(self.path/"state.json")
        self.snap = snapshot_for(self.path,self.state)
        self.mode = self.snap["options"]["mode"]
        self.status = self.state["status"]
        self.id = ident
        self.hash = self.state["hash"]
        self.rev = self.state["revision"]
        self.time = self.state["updated_at"]
        self.parents = [self.snap["upstream"], *self.snap.get("additional_parents",[])] if "upstream" in self.snap else []

    def info(self):
        return dict(id=self.id,hash=self.hash,revision=self.rev,time=self.time,status=self.status,
                    title=self.snap["title"],mode=self.mode)

    @cached_property
    def reports(self):
        return {s["id"]:fingerprint(s) for s in self.state["completed"]}

    def matches(self, link):
        # A retry can keep the same id and plan hash while replacing a report.
        return (link["id"] == self.id and self.hash == link["hash"] and self.rev == link["revision"]
                and bool(link["reports"]) and all(self.reports.get(k)==v for k,v in link["reports"].items()))

    @cached_property
    def outputs(self):
        kind = {TERRAIN:"dem", ORTHO:"ortho", DISPLAY:"dom_fusion"}[self.mode]
        return [rec for rec in self.state["completed"] if rec["kind"]==kind]

    @cached_property
    def usable(self):
        """Check reports and output file attributes, not pixels or large file digests."""
        records = self.state["completed"]
        if self.status!="succeeded" or len(records)!=len(self.snap["steps"]) or not self.outputs:
            return False
        try:
            for i, rec in enumerate(records):
                if rec in self.outputs and inspect_report(self.path,self.state,self.snap["steps"][i],records[:i]) != rec:
                    return False
        except ERRORS:
            return False
        return True


def _union(windows):
    x = min(w[0] for w in windows)
    y = min(w[1] for w in windows)
    return [x,y,max(w[0]+w[2] for w in windows)-x,max(w[1]+w[3] for w in windows)-y]


def _ancestry(record, previous):
    """Most recent first. Require the recorded input reports, not just a matching id."""
    seen = {record.id}
    records = {}
    windows = []
    stereo = False
    while len(records) < refresh.HISTORY:
        op = record.snap.get("refresh" if record.mode==ORTHO else "rework") or record.snap.get("rematch")
        if not op:
            break
        link = op["source"]
        parent = previous(link["id"])
        if (parent.id in seen or parent.mode!=record.mode or not parent.matches(link) or not parent.usable
                or any(parent.snap.get(k)!=record.snap.get(k) for k in ("region","targets","grids","camera_solution"))):
            raise ValidationError("返工来源、相机、网格或成果记录已变化，请核对原版")
        windows.append(op["affected"])
        stereo |= bool(record.snap.get("rematch"))
        records[parent.id] = (parent,_union(windows),stereo)
        seen.add(parent.id)
        record = parent
    return records


def _camera(terrain, ortho):
    """Match both the selected camera group and every frozen per-image correction."""
    snap = ortho.snap
    source = terrain.snap
    full = source["camera_solution"]
    part = snap["camera_solution"]
    lookup = {v["id"]:i for i,v in enumerate(source["images"])}
    indices = [lookup[k] for k in snap["options"]["image_ids"]]
    groups = full.get("components", [full])
    return (len(set(indices))==len(indices) and bool(indices)
            and any(part["binding"]==g["binding"] and part["network_sha256"]==g["network_sha256"]
                    and ("indices" not in g or set(indices)<=set(g["indices"])) for g in groups)
            and part["surface"]==full["surface"]
            and part["updated"]==[full["updated"][i] for i in indices]
            and snap["images"]==[source["images"][i] for i in indices])


def _estimate(old, window, scripts, *, stereo=False, terrain=None):
    """Use the worker's actual support radius and smoothing rules with no raster I/O."""
    snap = old.snap
    op = dict(window=window,stereo_changed=stereo)
    plan = dict(snap,options=dict(snap["options"],refresh=dict(policy="auto")),warnings=[])
    reasons = []
    if any(snap.get("algorithm",{}).get(k)!=v for k,v in scripts.items() if k!="production_tiles.py"):
        reasons.append("数值算法版本有变")
    if old.mode==ORTHO:
        if stereo:
            op0 = terrain.snap.get("rematch")
            measured = None
            if op0 and op0["source"]["id"]==snap["upstream"]["id"]:
                merged = next(s for s in terrain.outputs if s["id"]=="merged")
                measured = refresh._changed_inputs(merged["result"],op0["source"]["id"],
                                                   snap["grids"]["dem"],snap["options"]["surface"])
            if measured:
                op["window"] = measured["window"] or op0["core"]
            else:
                reasons.append("重匹配缺少直接父版的逐格对照")
        refresh._projection(plan,op,snap,old.outputs,reasons)
    else:
        refresh._display(plan,op,snap,old.outputs,reasons)
    grid = snap["grids"]["output"]
    blocks = math.ceil(grid["width"]/op["edge"])*math.ceil(grid["height"]/op["edge"])
    _, count = refresh.edit._tiles(grid,op["project"],op["edge"])
    if count==blocks and not reasons:
        reasons.append("所需邻域已涉及全部分块")
    return dict(window=op["window"],affected=[0,0,grid["width"],grid["height"]] if reasons else op["affected"],
                full=bool(reasons), reasons=reasons, blocks=blocks, recompute=blocks if reasons else count,
                estimated=True)


def _finished_scope(record):
    op = record.snap["refresh"]
    reports = [r["result"].get("refresh",{}) for r in record.outputs]
    reasons = list(dict.fromkeys([*op["reasons"],*(reason for r in reports for reason in r.get("reasons",[]))]))
    full = op["full_replay"] or any(r.get("full_replay") for r in reports)
    grid = record.snap["grids"]["output"]
    return dict(window=op["window"],affected=[0,0,grid["width"],grid["height"]] if full else op["affected"],
                full=full,reasons=reasons,blocks=op["blocks"],recompute=op["blocks"] if full else op["recompute"],
                estimated=record.status!="succeeded")


def _queued(store, tid, issues):
    """Include approved and held orders which have no production folder yet."""
    from .compute_queue import OPEN
    result = {}
    try:
        with store.connection() as db:
            rows = db.execute("SELECT id,meta,payload,status FROM compute_orders WHERE task_id=? AND status IN ("+
                              ",".join("?" for _ in OPEN)+")",(tid,*OPEN))
            for order,meta,raw,status in rows:
                job = json.loads(meta)
                if job["engine"]!="production" or job.get("run_id"):
                    continue
                opts = json.loads(raw)["options"]
                ref = opts.get("refresh")
                if ref:
                    key = (ref["id"],ref["hash"],opts["parent_id"],
                           tuple((link["id"],link["hash"]) for link in opts.get("ortho_runs",[])))
                    result[key] = dict(id=order,status=status)
    except (sqlite3.Error,*ERRORS):
        issues.append("未能核对等待中的计算队列，提交前请检查已有记录")
    return result


def _attempt(row, old, attempts, parents, queue, preferred):
    """Prefer a verified existing output. A failed attempt never counts as done."""
    matches = []
    # A → B → C with C already on the selected terrain also covers A. Retain
    # all affected windows along that route for DOMs still referring to A.
    todo = [(old,[])]
    seen = {old.id}
    while todo:
        previous, windows = todo.pop()
        if len(windows)>=refresh.HISTORY:
            continue
        for attempt in attempts.get(previous.id, []):
            if attempt.id in seen or attempt.mode!=old.mode or len(attempt.parents)!=len(parents):
                continue
            same_ids = all(p.id==v["id"] for p,v in zip(parents,attempt.parents))
            if (not previous.matches(attempt.snap["refresh"]["source"])
                    or any(attempt.snap.get(k)!=old.snap.get(k) for k in
                           ("region","targets","grids","camera_solution","binding","ortho_bindings"))):
                if same_ids:
                    row["basis_changed"] = True
                continue
            seen.add(attempt.id)
            route = [*windows,attempt.snap["refresh"]["affected"]]
            if attempt.usable:
                todo.append((attempt,route))
            if not all(p.matches(v) for p,v in zip(parents,attempt.parents)):
                if same_ids:
                    row["basis_changed"] = True
                continue
            if attempt.usable or attempt.status in ACTIVE+RETRYABLE:
                matches.append((attempt,route))
            else:
                row["invalid"] = attempt.info()
    key = (old.id,old.hash,parents[0].id,tuple((p.id,p.hash) for p in parents[1:]))
    if matches:
        result, windows = max(matches,key=lambda x:(x[0].usable,x[0].id==preferred,
                                                    x[0].status in ACTIVE,x[0].time,x[0].id))
        row["result"] = result.info()
        row["generations"] = len(windows)
        row["scope"] = _finished_scope(result)
        row["state"] = "done" if result.usable else "running" if result.status in ACTIVE else "retry"
        if result.usable:
            return result,_union(windows)
    if key in queue and row["state"]!="running":
        row.update(order=queue[key],state="queued")
    return None


class Overview:
    def __init__(self, production, tid, rid, version):
        self.folder = directory(directory(production.store.data_dir,"production"),tid)
        self.task = production.store.get_task(tid)
        self.source = Record(self.folder,rid)
        self.records = {rid:self.source}
        self.rows, self.items, self.issues = [], [], []
        self.attempts = defaultdict(list)
        self.orthos, self.replacements = {}, {}
        self.signatures = {}
        if self.source.hash!=version or self.source.mode not in (TERRAIN,ORTHO) or not self.source.usable:
            raise ValidationError("上游版本或记录不完整，请重新打开返工地形或更新后的正射")
        self.terrain = self.source
        if self.source.mode==ORTHO:
            link = self.source.parents[0]
            self.terrain = self.read(link["id"])
            if (not self.source.snap.get("refresh") or self.terrain.mode!=TERRAIN
                    or not self.terrain.matches(link) or not self.terrain.usable
                    or not _camera(self.terrain,self.source)):
                raise ValidationError("该正射与上游地形、相机或版本不符，请核对来源")
        self.ancestors = _ancestry(self.terrain,self.read)
        self.queue = _queued(production.store,tid,self.issues)
        self.current = derived.matches_region(self.terrain.snap,self.task)

    def read(self, ident):
        if ident not in self.records:
            self.records[ident] = Record(self.folder,ident)
        return self.records[ident]

    def collect(self):
        old, dom = [], []
        for folder in sorted(self.folder.iterdir()):
            if not RUN.fullmatch(folder.name) or folder.is_symlink():
                continue
            try:
                r = self.read(folder.name)
                if r.mode==ORTHO:
                    parent = r.parents[0]["id"]
                    if parent in self.ancestors:
                        old.append(r)
                    elif parent!=self.terrain.id:
                        self.records.pop(r.id)
                        continue
                elif r.mode==DISPLAY:
                    dom.append(r)
                else:
                    if r.id!=self.terrain.id and r.id not in self.ancestors:
                        self.records.pop(r.id)
                    continue
                if "refresh" in r.snap:
                    source = r.snap["refresh"]["source"]["id"]
                    self.attempts[source].append(r)
            except ERRORS:
                self.issues.append("无法核对运行 "+folder.name[:8]+" 的快照，已跳过")
        for r in old:
            self.add(r,self.projection)
        for r in dom:
            if any(link.get("id") in self.orthos for link in r.parents):
                self.add(r,self.display)

    def add(self, r, build):
        row = dict(r.info(),state="pending",parents=[link["id"] for link in r.parents],cameras=[])
        self.rows.append(row)
        try:
            if not r.usable:
                row.update(state="blocked",reason="旧版未完成或成果文件已变化，先核查原记录")
            elif any(self.terrain.snap.get(k)!=r.snap.get(k) for k in ("region","targets")):
                row.update(state="blocked",reason="原版研究区或生产目标与新地形不同")
            else:
                build(r,row)
        except ERRORS:
            row.update(state="blocked",reason="原版参数、上游报告或相机无法核验，不能直接更新")
        if r.mode==ORTHO:
            self.orthos[r.id] = row

    def offer(self, row, old, parents, opts, window, stereo=False):
        row["anchor"] = next((p.info() for p in parents if p.id==self.source.id),parents[0].info())
        row["updates"] = [[link["id"],p.id] for link,p in zip(old.parents,parents)]
        done = _attempt(row,old,self.attempts,parents,self.queue,self.source.id)
        if not row.get("scope"):
            try:
                grouped = bool(old.snap.get("additional_parents"))
                key = (old.mode,grouped)
                if key not in self.signatures:
                    from . import final_ortho, dom_fusion
                    names = final_ortho.SCRIPTS if old.mode==ORTHO else dom_fusion.SCRIPTS
                    if grouped:
                        names = (*names,"dom_groups.py")
                    self.signatures[key] = {k:digest(Path(__file__).with_name(k)) for k in names}
                row["scope"] = _estimate(old,window,self.signatures[key],stereo=stereo,terrain=self.terrain)
            except (*ERRORS,ArithmeticError,StopIteration):
                row["scope_reason"] = "缺少完整邻域或分块依据，须在方案检查时确认范围"
        if row["state"]=="pending" and not self.current:
            row.update(state="blocked",reason="当前研究区已变化，请先恢复原范围")
        if row["state"] in ("pending","done","retry") and row["anchor"]["id"]==self.source.id and self.current:
            item = dict(old.info(),parent=old.parents[0]["id"],state=row["state"],options=opts)
            if len(parents)>1:
                item.update(updates=row["updates"],products=[s["product"] for s in old.snap["scenes"]])
            self.items.append(item)
        return done

    def projection(self, old, row):
        snap = old.snap
        parent, window, stereo = self.ancestors[old.parents[0]["id"]]
        row["cameras"] = [snap["camera_solution"]["binding"]["id"]]
        row["surface"] = snap["options"]["surface"]
        if not parent.matches(old.parents[0]) or snap["grids"]["dem"]!=parent.snap["grids"]["output"]:
            row.update(state="blocked",reason="原正射引用的地形、任务版本或报告已变化")
        elif not _camera(self.terrain,old):
            row.update(state="blocked",reason="相机版本或原图顺序不符，需另建完整正射方案")
        elif row["surface"]!="product" and not stereo:
            row.update(state="unaffected",reason="本次仅更改补缺，纯立体地形不受影响")
        else:
            opts = refresh._options(snap,self.terrain.id)
            done = self.offer(row,old,[self.terrain],opts,window,stereo)
            if done:
                self.replacements[old.id] = done

    def display(self, old, row):
        from .dom_groups import common
        refs = [link["id"] for link in old.parents]
        row["cameras"] = [camera for k in refs for camera in self.orthos.get(k,{}).get("cameras",[])]
        missing = [k for k in refs if k not in self.replacements]
        if any(k not in self.orthos or not self.read(k).matches(link) for k,link in zip(refs,old.parents)):
            row.update(state="blocked",reason="有原组缺失或引用了其他正射版本，请回看原 DOM",missing=missing)
            return
        prior = [self.read(k) for k in refs]
        bindings = [p.snap["camera_solution"]["binding"] for p in prior]
        if (old.snap.get("ortho_bindings",[old.snap.get("binding")])!=bindings
                or prior[0].snap["grids"]["output"]!=old.snap["grids"]["output"]):
            row.update(state="blocked",reason="原 DOM 的相机组或主格网与正射不符")
            return
        if missing:
            states = {self.orthos[k]["state"] for k in missing}
            if states=={"unaffected"}:
                row.update(state="unaffected",reason="所用正射均来自未改动的纯立体地形")
            elif "blocked" in states or "unaffected" in states:
                row.update(state="blocked",missing=missing,reason="存在无法更新至同一地形的正射组")
            else:
                row.update(state="waiting",missing=missing,reason="需先完成全部同版正射，才能核定融合范围")
            return
        parents = [self.replacements[k][0] for k in refs]
        if len(parents)>1:
            first = common(parents[0].snap)
            if any(common(p.snap)!=first for p in parents[1:]):
                row.update(state="blocked",reason="更新后的正射组未使用同版地形、单位格距或目标范围")
                return
            opts = refresh._group_options(old.snap,[p.info() for p in parents])
        else:
            opts = refresh._options(old.snap,parents[0].id)
        window = _union([self.replacements[k][1] for k in refs])
        self.offer(row,old,parents,opts,window)

    def report(self):
        self.collect()
        mode = refresh.NEXT[self.source.mode]
        self.items.sort(key=lambda item:(item["state"]=="pending",item["time"],item["id"]), reverse=True)
        self.rows.sort(key=lambda r:(r["mode"]==ORTHO,r["time"],r["id"]),reverse=True)
        counts = dict(Counter(r["state"] for r in self.rows))
        missing = []
        if not self.orthos:
            missing.append("未查到旧地形的关联正射，需从地形另建正射方案")
        elif not any(r["mode"]==DISPLAY for r in self.rows):
            missing.append("没有可追溯到这些正射的 DOM，完成正射后可手动创建融合方案")
        full = self.terrain.snap.get("camera_solution",{})
        groups = {g["binding"]["id"] for g in full.get("components",[full]) if g.get("binding")}
        for group in sorted(groups-{k for r in self.orthos.values() for k in r["cameras"]}):
            missing.append("相机组 "+group[:8]+" 没有对应的旧正射。如需使用，请从新地形另建正射方案")
        details = dict(source=self.source.info(),terrain=self.terrain.info(),revision=self.task["revision"],
                       target_version=(self.terrain.snap.get("targets") or {}).get("version"),
                       current=self.current,counts=counts,rows=self.rows,issues=self.issues,missing=missing)
        return dict(mode=mode,items=self.items,overview=details)


def choices(production, tid, rid, version):
    return Overview(production,tid,rid,version).report()
