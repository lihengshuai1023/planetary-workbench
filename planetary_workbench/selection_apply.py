"""原子保存推荐关系与本次缺项清单。无需启动下载，保留用户手动选择的其他文件。"""
from contextlib import contextmanager
import json
import re
import uuid

from . import effective_coverage as ec, selection_local as local
from .selection_bridges import verify_binding
from .domain import ConflictError,ValidationError
from .download_manifest import VARIANTS, SourceBusy
from .selection_budget import Budget, missing_primary_notice
from .online_search import check_selection, require_selection
from .store import now


MAX_FILES = 1000


def _require_label_base(item, current):
    if item["local"].get("state")=="label" and not current["available"] and current.get("state")!="label":
        raise ConflictError(missing_primary_notice([item["scene"]]))


def _context(service,tid,sid,items,mode,*,pin=False,poll=lambda:None,digest_cache=None):
    ids={v["id"]:v["scene"] for v in items}
    _,doc,_=service.searches._record(tid,sid)
    rows={ids[v["id"]]:v for v in service.searches._selected(doc,ids) if v["id"] in ids}
    if set(rows)!=set(ids.values()):
        raise ConflictError("检索候选已变化，请重新选片")
    region=service.store.get_task(tid).get("region")
    records=ec.read(service.searches,tid,ec.active_key(service.searches,tid,region),
                    masks=True,ids=rows,mask_fields=())
    preferred={i["scene"]:i["local"]["id"] for i in items if i["local"]["available"]} if pin else {}
    return rows,records,local.reconcile(service,tid,rows,records,mode,poll=poll,preferred=preferred,
                                        digest_cache=digest_cache)


def _manifest(service,tid,sid,doc,db,cart,revision,groups,*,manual=False,independent=False):
    if not groups:
        return None
    scope={"checks":cart["checks"],"groups":groups}
    files=service.downloads._files(db,tid,sid,scope)
    data=dict(id=str(uuid.uuid4()),created_at=now(),task_id=tid,search_id=sid,revision=revision,
              files=files,groups=groups,file_count=len(files),known_bytes=sum(f["bytes"] or 0 for f in files),
              unknown_size_count=sum(f["bytes"] is None for f in files),local_status="not_checked",
              schema_version=1,purpose="lunar_download_manifest",target="Moon",task_revision=doc["revision"],
              query_url=doc["query_url"],target_directory=None,search_response_sha256=doc["response_sha256"],
              criteria=doc["criteria"],region_snapshot=doc.get("region_snapshot"),region_source=doc.get("region_source"),
              execution_status="not_started",smart_selection=True,scene_count=len(groups))
    if independent:
        data["independent"]=True
    if manual:
        data["manual_pairs"]=True
    if "query_batches" in doc:
        data.update(query_batches=doc["query_batches"],search_incomplete=doc["truncated"])
    db.execute("INSERT INTO download_manifests VALUES (?,?,?,?,?)",(data["id"],tid,sid,data["created_at"],json.dumps(data)))
    return data["id"]


def _products(service,tid,sid,rows,hits,variant,progress=None,errors=None,*,retry=False):
    """仅获取已缺项的来源页，复用清单中的快照，保持已有文件选择。"""
    downloads=service.downloads
    pending={}
    with service.searches.connection() as db:
        revision,cart=downloads._cart(db,tid,sid)
        existing={ec.scene_id(k):downloads._catalog(db,tid,sid,v["catalog_id"]) for k,v in cart["groups"].items()}
    total = sum(not hits[s]["available"] for s in rows)
    blocked=None
    for s,row in rows.items():
        if hits[s]["available"]:
            continue
        label_only=hits[s]["state"]=="label"
        role="calibrated" if label_only else variant
        cached=s in existing and not retry
        if progress:
            progress(completed=len(pending)+len(errors or []), total=total, scene=s, cached=cached)
        try:
            if blocked and not cached:
                raise ValidationError("来源繁忙，尚未读取。"+blocked)
            catalog=existing[s] if cached else downloads._discover(row)
            found=[f for f in catalog["files"] if f["role"]==role and re.fullmatch(VARIANTS[role],f["filename"],re.I)]
            if len(found)!=1:
                raise ValidationError("请逐景核对来源页，未能唯一确定"+("定标" if role=="calibrated" else "原始")+"产品")
            file=found[0]
            wanted=set() if label_only else {file["id"]}
            if file["label_id"]:
                wanted.add(file["label_id"])
            if not wanted:
                raise ValidationError("来源页未列对应定标 XML，请手动核实")
            pending[s]=(catalog,wanted,not cached)
        except ValidationError as exc:
            if errors is None:
                raise ValidationError(f"{s} 产品页读取失败，未写入方案。可重新点击保存重试。{exc}") from exc
            if isinstance(exc, SourceBusy):
                blocked=str(exc)
            errors.append(dict(scene=s,message=str(exc)[:300]))
    return revision,pending


def _batches(groups):
    """一景的产品及标签不可拆到不同清单。跨景共享的同 URL 只计一次。"""
    batch={}
    seen=set()
    count=0
    for product,group in groups.items():
        ids=set(group["file_ids"])-seen
        if not ids:
            continue
        if len(ids)>MAX_FILES:
            raise ValidationError("单景产品超过每份清单容量，请手工选择")
        if count+len(ids)>MAX_FILES:
            yield batch
            batch={}
            count=0
        batch[product]=dict(group,file_ids=sorted(ids))
        count+=len(ids)
        seen.update(ids)
    if batch:
        yield batch


def _save(service,tid,sid,doc,revision,pending,plan,files,selection_key,*,previous=None):
    downloads=service.downloads
    with service.searches.connection() as db:
        # 两个数据库同一事务提交。版本、清单与本地勾选必须同时生效。
        db.execute("ATTACH DATABASE ? AS workspace",(str(service.store.path),))
        db.execute("BEGIN IMMEDIATE")
        if service.store._active_task(db,tid)["revision"]!=plan["revision"]:
            raise ConflictError("任务已变化，请重新计算推荐")
        if plan.get("targets"):
            from .production_targets import _record
            if _record(db,tid)["version"] != plan["targets"]["version"]:
                raise ConflictError("生产目标已更新，请按最新目标重新计算方案")
        latest,cart=downloads._cart(db,tid,sid)
        if latest!=revision:
            raise ConflictError("下载清单已变化，请核对后重新应用")
        manual=plan["strategy"]=="manual"
        if previous is not None:
            row=db.execute("SELECT document FROM smart_plans WHERE task_id=? AND search_id=?",(tid,sid)).fetchone()
            if not row or row[0]!=previous:
                raise ConflictError("方案或登记状态已变化，请重新打开并核对")
        elif not manual:
            chosen=check_selection(db,tid,doc,selection_key)
        scoped={}
        combined=cart["groups"].copy()
        for catalog,wanted,new in pending.values():
            if new:
                db.execute("INSERT INTO file_catalogs VALUES (?,?,?,?)",(catalog["id"],tid,sid,json.dumps(catalog)))
            k=catalog["product_id"]
            scoped[k]=dict(catalog_id=catalog["id"],file_ids=sorted(wanted))
            old=combined.get(k,{}).get("file_ids",[])
            combined[k]=dict(scoped[k],file_ids=sorted(set(old)|wanted))
        batches=list(_batches(scoped))
        # 小方案沿用原来的普通待选操作。超量、异常补单和手动像对独立保存，不截断普通待选。
        independent=(previous is not None or len(batches)>1 or
                     sum(len(v["file_ids"]) for v in combined.values())>MAX_FILES)
        receipts=plan.setdefault("manifests",[])
        for group in batches:
            ids={fid for g in group.values() for fid in g["file_ids"]}
            cart["checks"].update(downloads._checks(db,tid,sid,ids,cart))
            if not manual and not independent:
                revision+=1
                cart["groups"]=combined
                db.execute("INSERT OR REPLACE INTO download_carts VALUES (?,?,?,?)",(tid,sid,revision,json.dumps(cart)))
            mid=_manifest(service,tid,sid,doc,db,cart,revision,group,manual=manual,independent=independent)
            receipts.append(dict(id=mid,scenes=[ec.scene_id(k) for k in group],files=len(ids)))
        plan["manifest_ids"]=[part["id"] for part in receipts]
        plan["manifest_id"]=receipts[0]["id"] if receipts else None
        plan["manifest_files"]=sum(part["files"] for part in receipts)
        if not manual and previous is None:
            chosen.update(item["id"] for item in plan["items"])
            db.execute("UPDATE searches SET selection=? WHERE task_id=? AND id=?",(json.dumps(sorted(chosen)),tid,sid))
        plan["version"]=db.execute("SELECT COALESCE(MAX(version),0)+1 FROM selection_history WHERE task_id=?",(tid,)).fetchone()[0]
        budget=Budget(db,tid,sid,plan)
        budget.require_primary()
        plan["download_budget"]=budget.summary
        snapshot=json.dumps(plan,allow_nan=False)
        db.execute("INSERT INTO selection_history VALUES(?,?,?,?)",(tid,plan["version"],sid,snapshot))
        db.execute("INSERT OR REPLACE INTO smart_plans VALUES(?,?,?)",(tid,sid,snapshot))
        if previous is None:
            local.link_db(db,tid,files)
    return plan


def apply(service,tid,sid,result,strategy,*,progress=None,isolate=False):
    task=service.store.get_task(tid)
    if ec.active_key(service.searches,tid,task.get("region"))!=result["grid"]["key"] or task["revision"]!=result["task_revision"]:
        raise ConflictError("请先保存与检索一致的研究区，并按当前任务重新选片")
    verify_binding(service,tid,strategy.get("bridges",{}).get("source"))
    opts=result["options"]
    if "repair" in opts:
        from .selection_repair import source
        _,entry=source(service,tid,task["region"],opts["repair"])
        if result["grid"].get("repair",{}).get("file_sha256")!=entry["layer"]["sha256"]:
            raise ConflictError("待补测成果已经变化，请重新选片")
    items=strategy["items"]
    mode="joint" if opts.get("anchors") or opts.get("auto_bridge") else opts["mode"]
    rows,records,hits=_context(service,tid,sid,items,mode)
    for item in items:
        s=item["scene"]
        _require_label_base(item,hits[s])
        if (hits[s].get("attrs")!=item["local"].get("attrs") or hits[s]["available"]!=item["local"]["available"]
             or records.get(s,{}).get("meta",{}).get("checked_at")!=item["effective"].get("checked_at")):
            raise ConflictError(s+" 的本地文件或分析状态已变化，请重新计算方案")
    if not service.downloads.batch_lock.acquire(blocking=False):
        raise ConflictError("其他文件清单正在更新，请稍后操作")
    try:
        _,doc,selected=service.searches._record(tid,sid)
        if strategy["strategy"]!="manual":
            require_selection(doc,selected,result["selection_key"])
        errors=[] if isolate and strategy["strategy"]!="manual" else None
        revision,pending=_products(service,tid,sid,rows,hits,opts["variant"],progress,errors)
        if service.store.get_task(tid)["revision"]!=task["revision"]:
            raise ConflictError("应用过程中任务已变化，请重新计算")
        plan=dict(task_id=tid,search_id=sid,revision=task["revision"],region_key=result["grid"]["key"],
                  targets=result.get("targets"),options=opts,created_at=now(),strategy=strategy["strategy"],groups=strategy["groups"],
                  alternatives=strategy.get("alternatives",[]),backups=strategy.get("backups",[]),workload=strategy.get("workload"),
                  items=items,coverage=strategy["coverage"],satisfied=strategy["satisfied"],
                  snapshot={"gap":strategy.get("gap"),**{k:result[k] for k in ("grid","region","precision","reasons","unknown","truncated","label")},
                            **({"exchange":strategy["exchange"]} if strategy.get("exchange") else {}),
                            **({"repair_outlook":strategy["repair_outlook"]} if "repair_outlook" in strategy else {}),
                            **{k:strategy[k] for k in ("areas","layers","reachable","local_potential","bridges","bytes",
                                                     "unknown_sizes","downloads","locally_checked")}},
                  input_ids=[hits[s]["id"] for s in rows if hits[s]["available"]],pending=[s for s in rows if not hits[s]["available"]],
                  manifest_errors=errors or [])
        if progress:
            progress(committing=True, completed=len(plan["pending"]), total=len(plan["pending"]), scene=None)
        return _save(service,tid,sid,doc,revision,pending,plan,[v for v in hits.values() if v["available"]],
                     result.get("selection_key"))
    finally:
        service.downloads.batch_lock.release()


def history(service,tid):
    service.store.get_task(tid)
    with service.searches.connection() as db:
        return [dict(row) for row in db.execute("""SELECT version,search_id,
            json_extract(document,'$.created_at') created_at,json_extract(document,'$.coverage') coverage,
            json_extract(document,'$.options.mode') mode,json_array_length(document,'$.items') count
            FROM selection_history WHERE task_id=? ORDER BY version DESC""",(tid,))]


def saved(service,tid,sid=None,*,refresh=False,version=None,manifest_id=None,pin=None,poll=lambda:None,digest_cache=None):
    task=service.store.get_task(tid)
    with service.searches.connection() as db:
        if version is not None:
            if type(version) is not int or not 0<version<2**63 or refresh:
                raise ValidationError("历史方案为只读，请先重新计算并应用")
            row=db.execute("SELECT * FROM selection_history WHERE task_id=? AND version=?",(tid,version)).fetchone()
        else:
            row=db.execute("SELECT * FROM smart_plans WHERE task_id=?",(tid,)).fetchone()
    if not row or (sid and row["search_id"]!=sid):
        return {}
    data=json.loads(row["document"])
    if manifest_id and manifest_id not in data.get("manifest_ids",[data.get("manifest_id")]):
        return {}
    if pin is not None and (pin!=(task["revision"],data.get("version")) or data.get("revision")!=task["revision"]):
        raise ConflictError("任务或选片版本已变化，请复核已登记的文件，不会调整新方案。")
    data["stale"]=data["region_key"]!=ec.active_key(service.searches,tid,task.get("region"))
    data["historical"]=version is not None
    if not refresh:
        # 历史方案保留保存时的核算。当前方案还会随远端大小核对、登记和传输而变。
        if not data["historical"] and data.get("download_budget"):
            with service.searches.connection() as db:
                db.execute("BEGIN")
                data["download_budget"]=Budget(db,tid,data["search_id"],data).summary
        return data
    if data["stale"]:
        raise ConflictError("研究区已经变化，请重新计算智能选片")
    verify_binding(service,tid,data.get("snapshot",{}).get("bridges",{}).get("source"))
    opts=data["options"]
    mode="joint" if opts.get("anchors") or opts.get("auto_bridge") else opts["mode"]
    rows,records,hits=_context(service,tid,data["search_id"],data["items"],mode,pin=True,poll=poll,
                               digest_cache=digest_cache)
    missing=[]
    files=[]
    changes=[]
    for item in data["items"]:
        scene=item["scene"]
        current=hits[scene]
        _require_label_base(item,current)
        if item["local"]["available"] and item["local"].get("attrs")!=current.get("attrs"):
            raise ConflictError(scene+" 原本选定的本地影像已变化，请重新计算选片")
        if item["effective"].get("checked_at")!=records.get(scene,{}).get("meta",{}).get("checked_at"):
            changes.append(scene)
        if not current["available"]:
            missing.append(scene)
        else:
            files.append(current)
        item["local"]=current
    if changes:
        raise ConflictError("以下影像的有效区分析已变化，请重新计算推荐 · "+"、".join(changes[:6]))
    data.update(pending=missing,input_ids=[v["id"] for v in files],checked_at=now())
    poll()
    with service.searches.connection() as db:
        db.execute("ATTACH DATABASE ? AS workspace",(str(service.store.path),))
        db.execute("BEGIN IMMEDIATE")
        if (service.store._active_task(db,tid)["revision"]!=task["revision"] or
                ec.active_key(service.searches,tid,task.get("region"),db=db)!=data["region_key"]):
            raise ConflictError("任务或分析网格已变化，请重新核对影像")
        budget=Budget(db,tid,data["search_id"],data)
        budget.require_primary()
        data["download_budget"]=budget.summary
        update=db.execute("UPDATE smart_plans SET document=? WHERE task_id=? AND document=?",
                          (json.dumps(data,allow_nan=False),tid,row["document"]))
        if update.rowcount!=1:
            raise ConflictError("已有新选片方案，请刷新后再试")
        local.link_db(db,tid,files,select=manifest_id is None)
    return data

def retry_manifests(service,tid,sid,version,progress=None):
    """按当前版本只补未能确定产品的景。保留所有成功清单及其传输批次。"""
    if type(version) is not int or version<=0:
        raise ValidationError("请选择当前方案")
    if not service.downloads.batch_lock.acquire(blocking=False):
        raise ConflictError("正在准备其他文件清单，请稍后重试")
    try:
        with service.searches.connection() as db:
            row=db.execute("SELECT document FROM smart_plans WHERE task_id=? AND search_id=?",(tid,sid)).fetchone()
        plan=json.loads(row[0]) if row else {}
        if version!=plan.get("version") or not plan.get("manifest_errors"):
            raise ConflictError("方案已变更或已无异常项，请重新打开核对")
        task=service.store.get_task(tid)
        if (task["revision"]!=plan["revision"] or
                ec.active_key(service.searches,tid,task.get("region"))!=plan["region_key"]):
            raise ConflictError("任务或研究区已变化，请重新计算方案")
        opts=plan["options"]
        verify_binding(service,tid,plan["snapshot"].get("bridges",{}).get("source"))
        missing={r["scene"] for r in plan["manifest_errors"]}.intersection(plan["pending"])
        items=[i for i in plan["items"] if i["scene"] in missing]
        if not items:
            raise ValidationError("异常项已在本地关联，无需补单")
        mode="joint" if opts.get("anchors") or opts.get("auto_bridge") else opts["mode"]
        rows,records,hits=_context(service,tid,sid,items,mode)
        for item in items:
            scene=item["scene"]
            _require_label_base(item,hits[scene])
            if item["effective"].get("checked_at")!=records.get(scene,{}).get("meta",{}).get("checked_at"):
                raise ConflictError(scene+" 的分析结果已变化，请重新计算")
            if hits[scene]["available"] or hits[scene]["state"]!=item["local"]["state"]:
                raise ConflictError(scene+" 本地状态已变化，请先复核本地文件")
        _,doc,_=service.searches._record(tid,sid)
        errors=[]
        revision,pending=_products(service,tid,sid,rows,hits,opts["variant"],progress,errors,retry=True)
        if progress:
            progress(committing=True,completed=len(rows),total=len(rows),scene=None)
        if not pending:
            raise ValidationError("未补到新文件，原方案保留。"+errors[0]["message"])
        plan.update(created_at=now(),manifest_errors=errors)
        return _save(service,tid,sid,doc,revision,pending,plan,[],None,previous=row[0])
    finally:
        service.downloads.batch_lock.release()
