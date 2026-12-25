"""原子保存推荐关系与本次缺项清单。无需启动下载，保留用户手动选择的其他文件。"""
from contextlib import contextmanager
import json
import re
import uuid

from . import effective_coverage as ec, stereo_pairs as sp, selection_local as local
from .selection_bridges import verify_binding
from .domain import ConflictError,ValidationError
from .download_manifest import VARIANTS
from .store import now


def _context(service,tid,sid,items,mode,*,pin=False):
    ids={v["id"]:v["scene"] for v in items}
    rows={ids[v["id"]]:v for v in sp.search_rows(service,tid,sid,False) if v["id"] in ids}
    if set(rows)!=set(ids.values()):
        raise ConflictError("检索候选已变化，请重新选片")
    region=service.store.get_task(tid).get("region")
    records=ec.read(service.searches,tid,ec.active_key(service.searches,tid,region),
                    masks=True,ids=rows,mask_fields=())
    preferred={i["scene"]:i["local"]["id"] for i in items if i["local"]["available"]} if pin else {}
    return rows,records,local.reconcile(service,tid,rows,records,mode,preferred=preferred)


def _manifest(service,tid,sid,doc,db,cart,revision,groups):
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
              execution_status="not_started",smart_selection=True)
    if "query_batches" in doc:
        data.update(query_batches=doc["query_batches"],search_incomplete=doc["truncated"])
    db.execute("INSERT INTO download_manifests VALUES (?,?,?,?,?)",(data["id"],tid,sid,data["created_at"],json.dumps(data)))
    return data["id"]


def _products(service,tid,sid,rows,hits,variant,progress=None):
    """仅获取已缺项的来源页，复用清单中的快照，保持已有文件选择。"""
    downloads=service.downloads
    pending={}
    with service.searches.connection() as db:
        revision,cart=downloads._cart(db,tid,sid)
        existing={ec.scene_id(k):downloads._catalog(db,tid,sid,v["catalog_id"]) for k,v in cart["groups"].items()}
    total = sum(not hits[s]["available"] for s in rows)
    for s,row in rows.items():
        if hits[s]["available"]:
            continue
        label_only=hits[s]["state"]=="label"
        role="calibrated" if label_only else variant
        if progress:
            progress(completed=len(pending), total=total, scene=s, cached=s in existing)
        try:
            catalog=existing.get(s) or downloads._discover(row)
        except ValidationError as exc:
            raise ValidationError(f"{s} 产品页读取失败，未写入方案。可重新点击保存重试。{exc}") from exc
        found=[f for f in catalog["files"] if f["role"]==role and re.fullmatch(VARIANTS[role],f["filename"],re.I)]
        if len(found)!=1:
            raise ValidationError("未能唯一确定 "+s+" 的"+("定标" if role=="calibrated" else "原始")+"产品，请换用其他产品级别或逐景核对")
        file=found[0]
        wanted=set() if label_only else {file["id"]}
        if file["label_id"]:
            wanted.add(file["label_id"])
        if not wanted:
            raise ValidationError(s+" 缺少可核验的定标标签，来源页未列对应 XML，请手动核实")
        pending[s]=(catalog,wanted,s not in existing)
    return revision,pending


def _save(service,tid,sid,doc,revision,pending,plan,files):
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
        scoped={}
        for catalog,wanted,new in pending.values():
            if new:
                db.execute("INSERT INTO file_catalogs VALUES (?,?,?,?)",(catalog["id"],tid,sid,json.dumps(catalog)))
            k=catalog["product_id"]
            scoped[k]=dict(catalog_id=catalog["id"],file_ids=sorted(wanted))
            old=cart["groups"].get(k,{}).get("file_ids",[])
            cart["groups"][k]=dict(scoped[k],file_ids=sorted(set(old)|wanted))
        if sum(len(v["file_ids"]) for v in cart["groups"].values())>1000:
            raise ValidationError("合并后超过当前文件清单上限，请先分批保存已有待选文件")
        if pending:
            revision+=1
            wanted={k for c,ids,_ in pending.values() for k in ids}
            checks=downloads._checks(db,tid,sid,wanted,cart)
            cart["checks"].update(checks)
            db.execute("INSERT OR REPLACE INTO download_carts VALUES (?,?,?,?)",(tid,sid,revision,json.dumps(cart)))
        plan["manifest_id"]=_manifest(service,tid,sid,doc,db,cart,revision,scoped)
        plan["manifest_files"]=sum(len(g["file_ids"]) for g in scoped.values())
        chosen=set(json.loads(db.execute("SELECT selection FROM searches WHERE task_id=? AND id=?",(tid,sid)).fetchone()[0]))
        chosen.update(item["id"] for item in plan["items"])
        db.execute("UPDATE searches SET selection=? WHERE task_id=? AND id=?",(json.dumps(sorted(chosen)),tid,sid))
        plan["version"]=db.execute("SELECT COALESCE(MAX(version),0)+1 FROM selection_history WHERE task_id=?",(tid,)).fetchone()[0]
        snapshot=json.dumps(plan,allow_nan=False)
        db.execute("INSERT INTO selection_history VALUES(?,?,?,?)",(tid,plan["version"],sid,snapshot))
        db.execute("INSERT OR REPLACE INTO smart_plans VALUES(?,?,?)",(tid,sid,snapshot))
        local.link_db(db,tid,files)
    return plan


def apply(service,tid,sid,result,strategy,*,progress=None):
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
        if (hits[s].get("attrs")!=item["local"].get("attrs") or hits[s]["available"]!=item["local"]["available"]
             or records.get(s,{}).get("meta",{}).get("checked_at")!=item["effective"].get("checked_at")):
            raise ConflictError(s+" 的本地文件或分析状态已变化，请重新计算方案")
    if not service.downloads.batch_lock.acquire(blocking=False):
        raise ConflictError("其他文件清单正在更新，请稍后操作")
    try:
        _,doc,_=service.searches._record(tid,sid)
        revision,pending=_products(service,tid,sid,rows,hits,opts["variant"],progress)
        if service.store.get_task(tid)["revision"]!=task["revision"]:
            raise ConflictError("应用过程中任务已变化，请重新计算")
        plan=dict(task_id=tid,search_id=sid,revision=task["revision"],region_key=result["grid"]["key"],
                  targets=result.get("targets"),options=opts,created_at=now(),strategy=strategy["strategy"],groups=strategy["groups"],
                  alternatives=strategy.get("alternatives",[]),backups=strategy.get("backups",[]),workload=strategy.get("workload"),
                  items=items,coverage=strategy["coverage"],satisfied=strategy["satisfied"],
                  snapshot={"gap":strategy.get("gap"),**{k:result[k] for k in ("grid","region","precision","reasons","unknown","truncated","label")},
                            **{k:strategy[k] for k in ("areas","layers","reachable","local_potential","bridges","bytes",
                                                     "unknown_sizes","downloads","locally_checked")}},
                  input_ids=[hits[s]["id"] for s in rows if hits[s]["available"]],pending=list(pending))
        if progress:
            progress(committing=True, completed=len(pending), total=len(pending), scene=None)
        return _save(service,tid,sid,doc,revision,pending,plan,[v for v in hits.values() if v["available"]])
    finally:
        service.downloads.batch_lock.release()


def history(service,tid):
    service.store.get_task(tid)
    with service.searches.connection() as db:
        return [dict(row) for row in db.execute("""SELECT version,search_id,
            json_extract(document,'$.created_at') created_at,json_extract(document,'$.coverage') coverage,
            json_extract(document,'$.options.mode') mode,json_array_length(document,'$.items') count
            FROM selection_history WHERE task_id=? ORDER BY version DESC""",(tid,))]


def saved(service,tid,sid=None,*,refresh=False,version=None,manifest_id=None):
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
    if manifest_id and data.get("manifest_id")!=manifest_id:
        return {}
    data["stale"]=data["region_key"]!=ec.active_key(service.searches,tid,task.get("region"))
    data["historical"]=version is not None
    if not refresh:
        return data
    if data["stale"]:
        raise ConflictError("研究区已经变化，请重新计算智能选片")
    verify_binding(service,tid,data.get("snapshot",{}).get("bridges",{}).get("source"))
    opts=data["options"]
    mode="joint" if opts.get("anchors") or opts.get("auto_bridge") else opts["mode"]
    rows,records,hits=_context(service,tid,data["search_id"],data["items"],mode,pin=True)
    missing=[]
    files=[]
    changes=[]
    for item in data["items"]:
        scene=item["scene"]
        current=hits[scene]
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
    with service.searches.connection() as db:
        db.execute("ATTACH DATABASE ? AS workspace",(str(service.store.path),))
        db.execute("BEGIN IMMEDIATE")
        if service.store._active_task(db,tid)["revision"]!=task["revision"]:
            raise ConflictError("任务已变化，请重新核对影像")
        update=db.execute("UPDATE smart_plans SET document=? WHERE task_id=? AND document=?",
                          (json.dumps(data,allow_nan=False),tid,row["document"]))
        if update.rowcount!=1:
            raise ConflictError("已有新选片方案，请刷新后再试")
        local.link_db(db,tid,files,select=manifest_id is None)
    return data
