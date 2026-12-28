"""An explicit, reversible task product reference, separate from run order.

Only inspect registered jobs. Selecting a product does not edit a snapshot,
replace files, activate a queue entry or confer an accuracy verdict.
"""
import json
import re
from collections import deque

from . import production, production_derived, production_targets
from .auditstate import fingerprint
from .domain import ConflictError, ValidationError
from .store import now


RUN=re.compile("[0-9a-f]{32}")
SHA=re.compile("[0-9a-f]{64}")
KINDS={"dem","ortho","geometry","mosaic","dom_fusion"}
ERRORS=(KeyError,TypeError,AttributeError,OSError,ValueError,IndexError,RecursionError)
CHANGE="采用记录、任务或成果已变化，请刷新后重新核对"


def _latest(db,tid):
    return db.execute("SELECT COALESCE(MAX(version),0) FROM product_versions WHERE task_id=?",(tid,)).fetchone()[0]


def _identity(value,pattern):
    return isinstance(value,str) and bool(pattern.fullmatch(value))


def _valid_rows(rows,key,pattern=None):
    return (isinstance(rows,list) and all(isinstance(row,dict) and isinstance(row.get(key),str)
            and row[key] and (not pattern or pattern.fullmatch(row[key])) for row in rows)
            and len({row[key] for row in rows})==len(rows))


def _read_product(raw):
    if raw is None:
        return None
    item=json.loads(raw)
    if (not isinstance(item,dict) or not _identity(item.get("id"),RUN) or not _identity(item.get("hash"),SHA)
            or not _identity(item.get("signature"),SHA) or not isinstance(item.get("title"),str)
            or not isinstance(item.get("mode"),str) or type(item.get("revision"))!=int
            or not _valid_rows(item.get("sources"),"id",RUN)
            or any(not isinstance(row.get("mode"),str) or not _identity(row.get("hash"),SHA)
                   or not _valid_rows(row.get("previous",[]),"id",RUN) for row in item["sources"])
            or not _valid_rows(item.get("previous",[]),"id",RUN)
            or not item.get("outputs") or not _valid_rows(item["outputs"],"id")
            or any(type(row.get("size"))!=int or row["size"]<=0 or not _identity(row.get("sha256"),SHA)
                   for row in item["outputs"])):
        raise ValidationError("采用记录缺少有效的版本或来源信息")
    return item


def _record(db,tid,number):
    row=db.execute("SELECT * FROM product_versions WHERE task_id=? AND version=?",(tid,number)).fetchone()
    if not row:
        raise ValidationError("当前任务没有该采用记录")
    try:
        item=_read_product(row["product"])
        affected=json.loads(row["affected"])
        if not _valid_rows(affected,"id",RUN):
            raise ValidationError("关联运行不完整")
    except ERRORS as exc:
        raise ValidationError(f"采用记录 v{number} 无法核对，请检查原始记录或备份。历史运行仍可查看") from exc
    return dict(version=number,saved_at=row["saved_at"],restored_from=row["restored_from"],product=item,
                affected=affected)


def _references(snap):
    """The first two references are actual inputs, not siblings or old previews."""
    if snap.get("upstream"):
        yield snap["upstream"]
    yield from snap.get("additional_parents",[])


def _previous(jobs,tid,snap):
    """Follow frozen rework sources back to their initial production run."""
    out=[]
    seen=set()
    while True:
        links=[(k,snap[k]["source"]) for k in ("rework","rematch","refresh") if snap.get(k,{}).get("source")]
        if not links:
            return out
        if len(links)!=1:
            raise ValidationError("无法识别返工来源，请核对原始版本")
        kind,link=links[0]
        rid=link["id"]
        if rid in seen:
            raise ValidationError("返工版本存在循环，不能采用")
        seen.add(rid)
        path=jobs._run(tid,rid)
        state=production.document(path/"state.json")
        original=production.snapshot_for(path,state)
        if (state["hash"]!=link["hash"] or state["status"]!="succeeded" or
                ("revision" in link and state["revision"]!=link["revision"]) or
                original["options"]["mode"]!=snap["options"]["mode"] or not production_derived.same_extent(original,snap)):
            raise ValidationError("原返工依据已变化，请重新核对原始成果")
        out.append(dict(kind=kind,id=rid))
        snap=original


def _lineage(jobs,tid,snap):
    # The generating snapshot already binds the hashes of all its sources.
    # Keep a compact summary for navigation, including repeated shared DEMs.
    queue=deque(_references(snap))
    seen={}
    while queue:
        link=queue.popleft()
        rid=link["id"]
        if rid in seen:
            if seen[rid]["hash"]!=link["hash"]:
                raise ValidationError("同一上游运行存在不同来源摘要")
            continue
        path=jobs._run(tid,rid)
        state=production.document(path/"state.json")
        source=production.snapshot_for(path,state)
        if (state["hash"]!=link["hash"] or state["status"] in production.ACTIVE or
                state["revision"]!=link["revision"]):
            raise ValidationError("所用上游版本已变，请返回成果记录复核")
        seen[rid]=dict(id=rid,hash=link["hash"],mode=source["options"]["mode"],title=state.get("title") or rid[:8])
        if previous:=_previous(jobs,tid,source):
            seen[rid]["previous"]=previous
        queue.extend(_references(source))
    return list(seen.values())


def _product(jobs,task,targets,rid,*,full=False):
    run=jobs._run(task["id"],rid)
    state=production.document(run/"state.json")
    snap=production.snapshot_for(run,state)
    if (state["revision"]!=task["revision"] or not production_derived.matches_region(snap,task)
            or snap.get("targets")!=(targets if targets.get("settings") else None)):
        raise ValidationError("当前任务、研究区或验收目标与成果不一致，保留为历史版本")
    opts=snap["options"]
    done=state["completed"]
    if (state["status"]!="succeeded" or not done or len(done)!=len(snap["steps"])
            or any(k in opts for k in ("trial","trial_pairs","pairs"))):
        raise ValidationError("请选择已完成的正式成果。试匹配和中间像对请先完成生产或融合")
    final=done[-1]
    if final["kind"] not in KINDS or final["result"].get("candidate"):
        raise ValidationError("请选择已生成 DEM、正射、校正影像或镶嵌的运行")
    if bad:=production.invalid_steps(run,state,snap):
        raise ValidationError("成果或上游依据已失效，请先复核 · "+str(next(iter(bad.values()))))
    products=[]
    kinds={final["kind"]}
    if opts["mode"]=="stereo_dom":
        kinds.add("dem")
    for item in done:
        if item["kind"] not in kinds or item["result"].get("candidate"):
            continue
        files=[f for f in item["files"] if f.get("role")=="product"]
        raster=item["result"].get("raster") or {}
        valid=raster.get("valid_pixels")
        if (len(files)!=1 or not str(files[0].get("name") or "").endswith(".tif")
                or type(valid)!=int or valid<=0 or not _identity(files[0].get("sha256"),SHA)
                or ("area_pixels" in raster and (type(raster["area_pixels"])!=int or valid>raster["area_pixels"]))
                or type(files[0].get("size"))!=int or files[0]["size"]<=0):
            raise ValidationError("主成果缺少有值格或登记的投影栅格，不能采用")
        spec=files[0]
        if ("attrs" in spec and (not isinstance(spec["attrs"],list) or len(spec["attrs"])!=5
                                or spec["attrs"][2]!=spec["size"])):
            raise ValidationError("主成果登记大小与实际文件不符，请重新核对")
        if full:
            production.artifact(production.directory(production.directory(run,"results"),item["id"]),spec,full=True)
        products.append(dict(id=item["id"],sha256=spec["sha256"],size=spec["size"]))
    if opts["mode"]=="stereo_dom" and not any(s["kind"]=="dem" and not s["result"].get("candidate") for s in done):
        raise ValidationError("组合成果缺少正式 DEM，请先核对立体生产步骤")
    versions=_previous(jobs,task["id"],snap)
    title=state.get("title") or snap.get("title") or rid[:8]
    if snap.get("output_scope")=="images":
        title+=" · 影像范围"
    return dict(id=rid,revision=state["revision"],hash=state["hash"],attempt=state.get("attempt"),
                targets=targets["version"] if targets.get("settings") else None,
                title=title,mode=opts["mode"],
                sources=_lineage(jobs,task["id"],snap),previous=versions,outputs=products,
                signature=fingerprint(done))


def _stereo_family(terrain):
    """Height edits preserve measured stereo and its risk layer, rematches may not."""
    family={terrain["id"]}
    for link in terrain.get("previous",[]):
        if link.get("kind")!="rework":
            break
        family.add(link["id"])
    return family


def _stereo_evidence(files):
    """The two immutable rasters actually used by a stereo-only final ortho."""
    if not isinstance(files,list):
        return None
    values={}
    for item in files:
        if not isinstance(item,dict):
            return None
        role=item.get("role")
        if role not in ("stereo","risks") or item.get("step","merged")!="merged":
            continue
        sha=item.get("sha256")
        if role in values or not isinstance(sha,str) or not SHA.fullmatch(sha):
            return None
        values[role]=sha
    return (values["stereo"],values["risks"]) if len(values)==2 else None


def _main_dem(item):
    # Preserve the original adoption records. _product stores the formal
    # outputs in step order, with the final mosaic last for stereo_dom.
    rows=item.get("outputs",[])
    if item["mode"]=="stereo_dom":
        rows=rows[:-1]
    return rows[0] if len(rows)==1 else None


def _height_changed(old,new,step,files,extra):
    before,after=_main_dem(old),_main_dem(new)
    if before and step and step!=before["id"]:
        return False  # The check was for another step, not the adopted DEM.
    if not after:
        return True
    if files is None or files==[]:
        # Older checks can lack a frozen file list. Compare the pinned DEMs.
        return not before or before["sha256"]!=after["sha256"]
    if not isinstance(files,list):
        return True
    # Prefer the actual inputs to the check. Fusion checks can additionally
    # use the fill mask, stereo surface and sensor-specific DEMs.
    expected={"product":after["sha256"],**extra}
    seen=set()
    for f in files:
        if not isinstance(f,dict) or not isinstance(f.get("role"),str):
            return True
        role=f["role"]
        if role in seen or role not in expected or f.get("sha256")!=expected[role]:
            return True
        seen.add(role)
    return "product" not in seen


def _affected(jobs,tid,old,new):
    """List older descendants for review. Never relabel their measured results."""
    affected=[]
    if not new:
        return affected
    # When switching a DOM or a final ortho, the old terrain may have
    # other consumers. Only mark stages replaced by a new stage of that type.
    before=[old,*old["sources"]] if old else []
    after=[new,*new["sources"]]
    retained={s["id"] for s in after}
    by_mode={s["mode"] for s in after}
    changed={s["id"] for s in before if s["mode"] in by_mode and s["id"] not in retained}
    # A correction may be adopted before anyone explicitly picked its parent.
    changed.update(p["id"] for s in after for p in s.get("previous",[]) if p["id"] not in retained)
    dem_modes=production_derived.PARENTS[production_derived.HEIGHT]
    replace_dem=old and old["id"] not in retained and old["mode"] in dem_modes and new["mode"] in dem_modes
    if not changed and not replace_dem:
        return affected
    # DOM fusion references the orthos of a stereo_dom run, never its DEM.
    ortho_only={s["id"] for s in before if s["mode"]=="stereo_dom" and (s is not old or not replace_dem)}
    terrain={s["id"]:s for s in after if s["mode"]=="terrain_fusion"}
    unchanged=set()
    for item in terrain.values():
        unchanged.update(_stereo_family(item))
    # Reverting or switching between edits of the same version works in
    # either direction. Missing ancestry is not evidence of an unchanged DEM.
    for item in before:
        if item["mode"]=="terrain_fusion":
            family=_stereo_family(item)
            if family & unchanged:
                unchanged.update(family)
    evidence=set()
    height_files={}
    checks={}
    children={}
    records={}
    for folder in jobs._task_folder(tid).iterdir():
        rid=folder.name
        if not RUN.fullmatch(rid) or (rid in retained and rid not in terrain) or folder.is_symlink():
            continue
        try:
            status=production.document(folder/"state.json")
            snap=production.snapshot_for(folder,status)
            if rid in terrain:
                if status.get("status")=="succeeded" and status.get("hash")==terrain[rid].get("hash"):
                    for step in status.get("completed",[]):
                        if step["id"]=="merged" and step["kind"]=="dem":
                            if key:=_stereo_evidence(step["files"]):
                                evidence.add(key)
                            if rid==new["id"]:
                                height_files={f["role"]:f["sha256"] for f in step["files"]
                                              if f.get("role") in ("fill","stereo","nac","shadowcam")
                                              and _identity(f.get("sha256"),SHA)}
                continue
            records[rid]=dict(id=rid,title=status.get("title") or rid[:8],status=status.get("status"))
            opts=snap.get("options",{})
            height=opts.get("mode")==production_derived.HEIGHT
            if height:
                records[rid]["mode"]=production_derived.HEIGHT
            for p in _references(snap):
                if height and p["id"] in ortho_only:
                    continue
                if height and replace_dem and p["id"]==old["id"]:
                    # Only this height dependency changes across production
                    # modes. Other children can use the orthos independently.
                    checks[rid]=(opts.get("step_id"),p.get("files"))
                    continue
                pure=opts.get("mode")=="final_ortho" and opts.get("surface")=="stereo"
                key=_stereo_evidence(p.get("files",[])) if pure else None
                children.setdefault(p["id"],[]).append((rid,False,pure,key))
            # A frozen calibration is an indirect dependency. It does not
            # supply the new terrain, nor should it become a preferred input.
            weights=snap.get("weight_source",{})
            for link in (weights.get("source"),weights.get("tune",{}).get("source")):
                if link:
                    children.setdefault(link["id"],[]).append((rid,True,False,None))
        except ERRORS:
            continue
    direct={rid for rid,(step,files) in checks.items() if _height_changed(old,new,step,files,height_files)}
    queue=deque(changed|direct)
    indirect=dict.fromkeys(queue,False)
    while queue:
        parent=queue.popleft()
        for rid,calibration,pure,key in children.get(parent,[]):
            if pure and parent in changed:
                # Prefer the actual frozen file evidence if both ends have it.
                same=key in evidence if key is not None and evidence else parent in unchanged
                if same:
                    continue
            via=indirect[parent] or calibration
            if rid in indirect and (not indirect[rid] or via):
                continue
            # A second, direct route supersedes the indirect warning, even
            # for descendants already visited through a tuning relationship.
            indirect[rid]=via
            queue.append(rid)
    for rid in sorted(indirect.keys()-changed):
        row=records[rid]
        if indirect[rid]:
            row["indirect"]="calibration"
        affected.append(row)
    return affected


def describe(jobs,task,targets=None):
    """Fast recheck on reopening. A stale pin must not silently become a new run."""
    tid=task["id"]
    with jobs.store.connection() as db:
        version=_latest(db,tid)
        out=dict(task_id=tid,version=version,product=None,history=[],ready=False)
        if not version:
            return out
        try:
            out.update(_record(db,tid,version))
        except ValidationError as exc:
            out.update(reason=str(exc),unreadable=True)
        current=out["product"]
        seen=set()
        for row in db.execute("SELECT version,saved_at,product FROM product_versions WHERE task_id=? "
                              "AND product IS NOT NULL ORDER BY version DESC",(tid,)):
            try:
                product=_read_product(row["product"])
            except ERRORS:
                out.setdefault("unreadable_history",[]).append(row["version"])
                continue
            key=product["id"],product["signature"]
            if key in seen:
                continue
            seen.add(key)
            out["history"].append(dict(version=row["version"],saved_at=row["saved_at"],title=product["title"],
                id=product["id"],revision=product["revision"],targets=product.get("targets"),
                hash=product["hash"],attempt=product.get("attempt"),signature=product["signature"]))
    if current:
        try:
            latest=_product(jobs,task,targets or production_targets.get(jobs.store,tid),current["id"])
            if latest!=current:
                raise ValidationError(CHANGE)
            out["ready"]=True
        except ERRORS as exc:
            out["reason"]=str(exc) if isinstance(exc,ValidationError) else "未能核对采用版本的文件，请检查原运行"
    return out


def change(jobs,tid,body):
    if not isinstance(body,dict):
        raise ValidationError("请选择本任务的成果版本")
    action=body.get("action")
    required={"action","revision","version","id","hash","attempt","restore"}
    confirm=action=="confirm"
    if (action not in ("preview","confirm") or set(body)!=required|({"receipt"} if confirm else set())
            or any(type(body[k])!=int or not 0<=body[k]<2**63 for k in ("revision","version"))
            or body["id"] is not None and not _identity(body["hash"],SHA)
            or body["attempt"] is not None and (type(body["attempt"])!=int or body["attempt"]<=0)
            or body["restore"] is not None and (type(body["restore"])!=int or not 0<body["restore"]<=body["version"])
            or confirm and (not isinstance(body["receipt"],str) or not SHA.fullmatch(body["receipt"]))):
        raise ValidationError("采用或恢复版本前，请重新预览并确认")
    store=jobs.store
    with store.connection() as db:
        task=store._active_task(db,tid)
        latest=_latest(db,tid)
        if body["revision"]!=task["revision"] or latest!=body["version"]:
            raise ConflictError(CHANGE)
        old=_record(db,tid,latest)["product"] if latest else None
        source=_record(db,tid,body["restore"])["product"] if body["restore"] else None
        targets=production_targets._record(db,tid)
    rid=body["id"]
    if rid is None:
        if any(body[k] is not None for k in ("hash","attempt","restore")) or old is None:
            raise ValidationError("没有可取消的当前成果")
        product=None
    else:
        if not isinstance(rid,str) or not RUN.fullmatch(rid):
            raise ValidationError("请选择本任务已登记的运行")
        product=_product(jobs,task,targets,rid,full=confirm)
        if (product["hash"]!=body["hash"] or product["attempt"]!=body["attempt"]
                or body["restore"] and source!=product):
            raise ConflictError(CHANGE)
        if product==old:
            raise ValidationError("该版本已是当前成果，无需再次采用")
    affected=_affected(jobs,tid,old,product)
    proof=fingerprint([tid,task["revision"],targets,latest,old,product,body["restore"],affected])
    result=dict(task_id=tid,revision=task["revision"],base_version=latest,restore=body["restore"],
                receipt=proof,product=product,affected=affected)
    if not confirm:
        return dict(result,old=old)
    if body["receipt"]!=proof:
        raise ConflictError(CHANGE)
    # A shared input or an earlier output can change during the full hash pass.
    # Recheck registered attributes and dependencies before the short DB lock.
    if product and _product(jobs,task,targets,rid)!=product:
        raise ConflictError(CHANGE)
    # CAS after the potentially expensive read. Do not lock the project while hashing.
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        active=store._active_task(db,tid)
        if (active["revision"]!=task["revision"] or _latest(db,tid)!=latest or
                production_targets._record(db,tid)!=targets or latest and _record(db,tid,latest)["product"]!=old):
            raise ConflictError(CHANGE)
        if product:
            state=production.document(jobs.store.data_dir/"production"/tid/rid/"state.json")
            if (state.get("task_id")!=tid or state.get("id")!=rid or state.get("revision")!=task["revision"] or
                    state["status"]!="succeeded" or state["hash"]!=product["hash"] or
                    state.get("attempt")!=product["attempt"] or fingerprint(state["completed"])!=product["signature"]):
                raise ConflictError(CHANGE)
        db.execute("INSERT INTO product_versions(task_id,version,saved_at,restored_from,product,affected) VALUES(?,?,?,?,?,?)",
                   (tid,latest+1,now(),body["restore"],json.dumps(product,allow_nan=False) if product else None,
                    json.dumps(affected,allow_nan=False)))
    return dict(result,version=latest+1)
