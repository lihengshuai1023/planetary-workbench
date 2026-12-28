"""任务内按观测和研究区复用的有效成像估算。失败、未分析和真实零值分别存储。"""
import base64
from contextlib import nullcontext
import json
import threading
import time
import tempfile
import uuid
import zlib
from itertools import islice
from pathlib import Path

from . import coverage_grid as cg
from .coverage_grid import Stopped
from .domain import ConflictError, ValidationError
from .store import now

STATUSES = ("all","known","unknown","pending","failed","zero","local","unlocated","partial",
            "scene_known","scene_unknown")
PALETTE = {
    "valid":[23,205,143,150], "invalid":[250,99,66,167], "unknown":[171,161,194,148],
    "common":[255,220,58,217], "signal":[65,178,255,150], "texture":[41,232,235,167],
    "noisy":[247,138,50,190], "directional":[235,118,207,169], "boundary":[255,213,37,198],
    "left":[64,168,255,156], "right":[249,150,50,158]
}


def ensure_schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS effective_masks (
        task_id TEXT NOT NULL, region TEXT NOT NULL, scene TEXT NOT NULL,
        metadata TEXT NOT NULL, mask BLOB, signal BLOB, texture BLOB, png BLOB, updated REAL,
        PRIMARY KEY(task_id, region, scene))""")
    columns={row[1] for row in db.execute("PRAGMA table_info(effective_masks)")}
    for name in ("noisy","directional","examined","samples"):
        if name not in columns:
            db.execute("ALTER TABLE effective_masks ADD COLUMN "+name+" BLOB")
    db.execute("CREATE INDEX IF NOT EXISTS effective_age ON effective_masks(updated)")
    db.execute("CREATE INDEX IF NOT EXISTS effective_by_scene ON effective_masks(task_id,scene,updated DESC)")
    db.execute("""CREATE TABLE IF NOT EXISTS effective_settings (
        task_id TEXT NOT NULL, area TEXT NOT NULL, options TEXT NOT NULL,
        PRIMARY KEY(task_id,area))""")
    # 每份检索只保留最近一次中断的强制重算。断点不复制位图，也不自动启动联网。
    db.execute("""CREATE TABLE IF NOT EXISTS effective_checkpoints (
        task_id TEXT NOT NULL, search_id TEXT NOT NULL, token TEXT NOT NULL,
        signature TEXT NOT NULL, candidates TEXT NOT NULL, config TEXT NOT NULL,
        total INTEGER NOT NULL, position INTEGER NOT NULL,
        PRIMARY KEY(task_id,search_id))""")
    db.execute("""CREATE TABLE IF NOT EXISTS smart_plans (
        task_id TEXT PRIMARY KEY, search_id TEXT NOT NULL, document TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS selection_history (
        task_id TEXT NOT NULL, version INTEGER NOT NULL, search_id TEXT NOT NULL,
        document TEXT NOT NULL, PRIMARY KEY(task_id, version))""")


def study(document, task):
    return document.get("region_snapshot") or task.get("region")


def area_key(document, task):
    """核对界面展示的检索范围和当前任务区域，不受分区与采样参数编辑影响。"""
    return cg.fingerprint([cg.key(study(document, task)), cg.key(task.get("region"))])


def settings(searches, task_id, region, *, db=None):
    if not region:
        return None
    with (searches.connection() if db is None else nullcontext(db)) as conn:
        for area in cg.geometry_keys(region):
            row=conn.execute("SELECT options FROM effective_settings WHERE task_id=? AND area=?",
                             (task_id,area)).fetchone()
            if row:
                return json.loads(row[0])
    return None


def active_key(searches, task_id, region, *, db=None):
    return cg.key(region, (settings(searches,task_id,region,db=db) or {}).get("sample_m",0))


def active_grid(searches, task_id, region):
    return cg.Grid(region, (settings(searches,task_id,region) or {}).get("sample_m",0))


def validate_filter(minimum, status, min_scene_rate=None):
    if minimum is not None and (type(minimum) not in (float,int) or not 0<=minimum<=100):
        raise ValidationError("最低有效覆盖率应在 0 至 100 之间")
    if min_scene_rate is not None and (type(min_scene_rate) not in (float,int) or not 0<=min_scene_rate<=100):
        raise ValidationError("最低整景有效成像率应在 0 至 100 之间")
    if status not in STATUSES:
        raise ValidationError("请选择支持的有效区分析状态")


def threshold_reason(geometry, meta, min_geometry, min_effective, min_rate):
    """每景只计一次，未知优先，已知的 0% 可以通过零门槛。"""
    metrics = ((geometry, min_geometry), (meta.get("coverage"), min_effective),
               (meta.get("scene_rate"), min_rate))
    if any(value is None and limit is not None for value, limit in metrics):
        return "unknown"
    if any(limit is not None and value < limit for value, limit in metrics):
        return "below"
    return None


def matches(meta, minimum, status, min_scene_rate=None):
    coverage = meta.get("coverage")
    if minimum is not None and (coverage is None or coverage<minimum):
        return False
    rate=meta.get("scene_rate")
    if min_scene_rate is not None and (rate is None or rate<min_scene_rate):
        return False
    if status=="scene_known":
        return rate is not None
    if status=="scene_unknown":
        return rate is None
    if status == "all":
        return True
    if status == "known":
        return coverage is not None
    if status == "unknown":
        return coverage is None
    if status == "unlocated":
        return meta.get("status")=="unknown"
    if status == "zero":
        return coverage==0
    if status == "local":
        return bool(meta.get("native_check"))
    return meta.get("status","pending")==status


def scene_id(value):
    from .stereo_pairs import identity
    return identity(value.rsplit(":",1)[-1]) or value


def _fresh(meta):
    if "local_path" not in meta:
        return True
    try:
        from .archive_files import attrs
        path = Path(meta["local_path"])
        return path.resolve()==path and attrs(path.stat())==meta["local_attrs"] and not cg.external_mask(path)
    except (OSError,RuntimeError,KeyError,ValueError,TypeError):
        return False


def _pair_cache(searches, task_id, region_key, scenes):
    """只查掩膜是否存在，不解压每景位图。已分析的零覆盖也是有效结果。"""
    with searches.connection() as db:
        for row in db.execute("""SELECT scene, metadata, mask IS NOT NULL, signal IS NOT NULL, texture IS NOT NULL
                FROM effective_masks WHERE task_id=? AND region=?
                AND scene IN (SELECT value FROM json_each(?))""",
                (task_id,region_key,json.dumps(scenes))):
            meta = json.loads(row[1])
            if not _fresh(meta):
                continue
            ready = set()
            if row[2] and meta.get("coverage") is not None and meta.get("status") != "partial":
                ready = {name for name, present in zip(("mask","signal","texture"),row[2:]) if present}
            yield row[0], meta, ready


def pending_counts(searches, task_id, region_key, ids, visible=None):
    pending = dict.fromkeys(("mask","signal","texture"),len(ids))
    for scene, meta, ready in _pair_cache(searches,task_id,region_key,[scene_id(k) for k in ids]):
        if visible is not None and scene in visible:
            visible[scene]=dict(status=meta.get("status","unknown"),ready=sorted(ready),
                                reason=str(meta.get("reason") or "")[:240])
        for key in ready:
            pending[key] -= 1
    return pending


def read(searches, task_id, region_key, *, masks=False, ids=None, preview=False,
         mask_fields=("mask","signal","texture"), quality=None):
    if not region_key or ids is not None and not ids:
        return {}
    cols = "scene,metadata"
    if masks:
        if not set(mask_fields)<={"mask","signal","texture"}:
            raise ValueError("无效的覆盖图层")
        names=tuple(mask_fields)
        if quality is not None:
            from .selection_quality import FIELDS
            names+=tuple(k for k in FIELDS if k not in names)
        cols += "".join(","+name for name in names)
    if preview:
        cols += ",png,noisy,directional,examined"
    query = "SELECT "+cols+" FROM effective_masks WHERE task_id=? AND region=?"
    params = [task_id,region_key]
    if ids is not None:
        query += " AND scene IN (SELECT value FROM json_each(?))"
        params.append(json.dumps(list(ids)))
    results = {}
    with searches.connection() as db:
        for row in db.execute(query,params):
            meta = json.loads(row["metadata"])
            if not _fresh(meta):
                continue
            if not (masks or preview):
                results[row["scene"]] = meta
                continue
            item = {"meta":meta}
            if masks:
                for name in names + (("noisy","directional","examined") if preview else ()):
                    # 未完成的位掩膜只能用于查看和继续。不得作为整景交给选片或立体分析。
                    blob=None if meta.get("status")=="partial" and not preview else row[name]
                    item[name]=int.from_bytes(zlib.decompress(blob),"little") if blob is not None else None
                if quality is not None:
                    quality.record(row["scene"],item)
                    for field in set(names)-set(mask_fields):
                        item.pop(field,None)
            if preview:
                item["png"]=row["png"]
            results[row["scene"]]=item
    return results


def previous_rates(searches, task_id, scenes):
    """只查询同任务每景最近的独立整景采样。文件版本与足迹在采样端再次核对。"""
    rates={}
    with searches.connection() as db:
        for scene in scenes:
            row=db.execute("""SELECT metadata FROM effective_masks WHERE task_id=? AND scene=?
                              AND json_extract(metadata,'$.scene_rate') IS NOT NULL
                              AND json_extract(metadata,'$.scene_source_token') IS NOT NULL
                              ORDER BY updated DESC LIMIT 1""",(task_id,scene)).fetchone()
            if row:
                meta=json.loads(row[0])
                if _fresh(meta):
                    rates[scene]=meta
    return rates


def save(searches, task_id, grid, scene, meta, mask=None, image=None, planes=None, *, checkpoint=None):
    def encode(bits):
        return zlib.compress((bits & grid.inside).to_bytes(grid.bytes,"little"),3) if bits is not None else None
    planes = planes or {}
    if mask is not None and meta.get("status")!="partial":
        meta = dict(meta, coverage=grid.percent(mask), cells=(mask & grid.inside).bit_count())
    meta.update(checked_at=now(), grid_cells=grid.n, sample_m=round(grid.scale,5))
    with searches.connection() as db:
        if checkpoint:
            # 掩膜及所属轮次必须原子写入。断点位置只作提示，不能据此跳过失败或被替换的结果。
            search_id,token,position=checkpoint
            meta["refresh_token"]=token
            if not db.execute("""UPDATE effective_checkpoints SET position=?
                    WHERE task_id=? AND search_id=? AND token=?""",
                    (position,task_id,search_id,token)).rowcount:
                raise ConflictError("重算断点已变化，请重开检索后再试")
        db.execute("""INSERT OR REPLACE INTO effective_masks
            (task_id,region,scene,metadata,mask,signal,texture,png,updated,noisy,directional,examined,samples)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                   (task_id,grid.key,scene,json.dumps(meta,ensure_ascii=False,allow_nan=False),
                    encode(mask),encode(planes.get("signal")),encode(planes.get("texture")),image,time.time(),
                    encode(planes.get("noisy")),encode(planes.get("directional")),
                    encode(planes.get("examined")),planes.get("samples")))


def trim(searches, task_id, grid_key):
    # 先回收旧研究区和大预览。保留当前研究区筛选依赖的小型位掩膜。
    with searches.connection() as db:
        db.execute("DELETE FROM effective_masks WHERE updated<? AND NOT (task_id=? AND region=?)",
                   (time.time()-30*86400,task_id,grid_key))
        limit=512*1024**2
        if (db.execute("SELECT sum(length(png)) FROM effective_masks").fetchone()[0] or 0)>limit:
            db.execute("""UPDATE effective_masks SET png=NULL WHERE rowid IN
                (SELECT rid FROM (SELECT rowid AS rid, sum(length(png)) OVER (ORDER BY updated DESC) size
                    FROM effective_masks WHERE png IS NOT NULL) WHERE size>?)""",(limit,))


def local_rasters(service,task_id,prefix=None,scenes=None,poll=lambda:None):
    """仅查活动任务登记的栅格。按元数据认领，文件改名后仍可找到同景投影。"""
    import collections
    from .production_inputs import reference
    from .selection_local import registered
    from .stereo_pairs import identity
    result=collections.defaultdict(list)
    pending=[]
    for item in registered(service.store,task_id):
        path=Path(item["path"])
        if path.suffix.lower() not in (".tif",".tiff"):
            continue
        poll()
        try:
            pending.append(dict(reference(item),current=bool(item["current"]),
                                conflict=bool(item["conflicts"]) or str(item["target"] or "moon").lower()!="moon",
                                label_scene=identity(str(item["label_product"] or ""))))
        except (ValidationError,OSError,RuntimeError):
            continue
    if not pending:
        return result
    clips={}
    with tempfile.TemporaryDirectory(prefix="pwb-sources-") as folder:
        for start in range(0,len(pending),64):
            poll()
            batch=pending[start:start+64]
            sources=cg._gdal(Path(folder),prefix,identify=[item["path"] for item in batch])
            for item,(product,kind,run_id) in zip(batch,sources,strict=True):
                scene=identity(str(product or ""))
                if kind=="asp_ortho" and (item["conflict"] or item["label_scene"] not in (None,scene)):
                    continue
                if scene and kind in cg.LOCAL_PROJECTIONS and (scenes is None or scene in scenes):
                    if run_id and run_id not in clips:
                        # 工作台会按当时的研究区裁切，栅格外接框内也可能包含裁掉的孔洞。
                        from .production import document, snapshot_for
                        clips[run_id]=None
                        try:
                            path=Path(item["path"])
                            root=service.store.data_dir/"production"
                            owner=path.relative_to(root).parts[0] if path.is_relative_to(root) else task_id
                            run=service.production._run(owner,run_id)
                            clips[run_id]=snapshot_for(run,document(run/"state.json"))["grids"]["output"]
                        except (ValueError,KeyError,OSError,TypeError):
                            pass
                    result[scene].append(dict(item,kind=kind,clip_grid=clips.get(run_id)))
    priority={kind:i for i,kind in enumerate(cg.LOCAL_PROJECTIONS)}
    for group in result.values():
        group.sort(key=lambda r:(priority[r["kind"]],not r["current"],-r["attrs"][3]))
    return result


def analyze(grid, row, local, prefix, poll, local_only=False):
    scene=scene_id(row["product_id"])
    reason=""
    planes={}
    for item in local.get(scene,()):
        poll()
        try:
            from .production_inputs import check_source
            path=check_source(item)
            with tempfile.TemporaryDirectory(prefix="pwb-mask-") as temp:
                meta,mask,png=cg.sample(grid,path,Path(temp),prefix,planes=planes,expected=scene,
                                        outline=row.get("footprint"),poll=poll,clip_grid=item.get("clip_grid"))
            check_source(item)
            meta.update(local_path=str(path),local_attrs=item["attrs"],local_id=item["id"])
            return meta,mask,png,planes
        except (ValidationError,OSError) as exc:
            planes.clear()
            reason=str(exc)[:300]
    if local_only:
        return dict(status="unknown",source="本地复核",reason=reason or "未找到能确认来源的同景投影。请登记有来源标记的单景正射或球体粗投影，只有文件名无法核验。"),None,None,{}
    poll()
    from . import download_manifest as archive
    files=archive.discover(row)["files"]
    suffixes=("_map_raw.tif","_map_stretched.tif") if row["instrument"]=="ShadowCam" else ("_pyr.tif",)
    for suffix in suffixes:
        url=next((f["url"] for f in files if f["filename"].lower().endswith(suffix)),None)
        if url:
            meta,bits,image=cg.remote_sample(grid,row,url,prefix,poll,planes=planes)
            if reason:
                meta["local_note"]=reason
            return meta,bits,image,planes
    return dict(status="unknown",source="官方产品页",reason="未列可安全读取的定位产品或预览，请用本地正射影像复核"),None,None,{}


class EffectiveAnalysis:
    def __init__(self,service):
        self.service=service
        self.lock=threading.Lock()
        self.job={}
        self.cancel=threading.Event()

    def _checkpoint(self, task_id, search_id):
        with self.service.searches.connection() as db:
            return db.execute("SELECT * FROM effective_checkpoints WHERE task_id=? AND search_id=?",
                              (task_id,search_id)).fetchone()

    def _clear_checkpoint(self, task_id, search_id, token):
        with self.service.searches.connection() as db:
            return db.execute("""DELETE FROM effective_checkpoints
                    WHERE task_id=? AND search_id=? AND token=?""",(task_id,search_id,token)).rowcount

    def status(self, task_id, search_id):
        with self.lock:
            result={"running":False}
            if self.job.get("task_id")==task_id and self.job.get("search_id")==search_id:
                result=self.job.copy()
            if not result["running"]:
                saved=self._checkpoint(task_id,search_id)
                if saved:
                    config=json.loads(saved["config"])
                    result["checkpoint"]=dict(token=saved["token"],scope=config["scope"],
                        local_only=config["local_only"],ids=config["ids"],tiles=len(config["tile_ids"]),
                        tile_ids=config["tile_ids"],
                        sample_m=config["options"]["sample_m"],position=saved["position"],total=saved["total"])
            return result

    def request(self, task_id, search_id, body):
        if not isinstance(body,dict):
            raise ValidationError("请指定影像分析范围")
        if set(body)=={"stop"}:
            with self.lock:
                if (self.job.get("task_id"),self.job.get("search_id"),self.job.get("id"))!=(task_id,search_id,body["stop"]):
                    raise ConflictError("这次分析已结束或切换，请刷新")
                self.cancel.set()
                return self.job.copy()
        if set(body)=={"discard"}:
            with self.lock:
                if self.job.get("running"):
                    raise ConflictError("请先暂停正在进行的分析")
                if not isinstance(body["discard"],str) or not self._clear_checkpoint(task_id,search_id,body["discard"]):
                    raise ConflictError("断点已变化，请重开检索")
                if (self.job.get("task_id"),self.job.get("search_id"),self.job.get("force"))==(task_id,search_id,True):
                    self.job={}
                return {"running":False}
        expected_area = body.get("expected_area_key")
        if "expected_area_key" in body:
            if not isinstance(expected_area, str) or not expected_area:
                raise ValidationError("请核对有效区分析所用的研究区")
            body = body.copy()
            body.pop("expected_area_key")
        token=None
        if set(body)=={"resume"}:
            token=body["resume"]
            saved=self._checkpoint(task_id,search_id)
            if not saved or token!=saved["token"]:
                raise ConflictError("断点已变化，请重开检索")
            body=json.loads(saved["config"])
        scope,ids=body.get("scope"),body.get("ids",[])
        allowed = {"scope","ids","local_only","force","options","tile_ids","replace_checkpoint"}
        if scope in ("selected","retry_selected"):
            allowed.add("expected_selection_key")
        if scope=="pairs":
            allowed={"scope","token","mask","index","ids"}
        if scope=="smart":
            allowed={"scope","token","limit"}
        if (set(body)-allowed or scope not in ("page","selected","all","retry","retry_selected","pairs","smart")
                or type(body.get("local_only",False)) is not bool or type(body.get("force",False)) is not bool
                or not isinstance(ids,list) or len(ids)>50 or any(not isinstance(k,str) or len(k)>240 for k in ids)
                or (scope=="page" or scope=="pairs" and "ids" in body)!=bool(ids)):
            raise ValidationError("请选择当前页、已勾选、全部候选或重试失败项")
        searches=self.service.searches
        _,doc,selected=searches._record(task_id,search_id)
        task=self.service.store.get_task(task_id)
        if expected_area and expected_area != area_key(doc, task):
            raise ConflictError("研究区已变化，未开始分析。请重新打开检索并核对范围。")
        region=study(doc,task)
        if not region:
            raise ValidationError("请先画出研究区并保存，或按研究区重新检索")
        if scope in ("selected","retry_selected"):
            from .online_search import canonical_selection

            # 页面确认到收到提交之间，另一窗口可能换景而不改变总数。
            selected = canonical_selection(doc, selected)
            if "expected_selection_key" in body and body["expected_selection_key"] != cg.fingerprint(sorted(selected)):
                raise ConflictError("勾选范围已变化，未开始分析。请核对最新勾选后重试。")
            if not selected:
                raise ValidationError("请先勾选待分析的影像")
        from . import partitions
        from .effective_partitions import validate_ids
        tile_ids=validate_ids(body.get("tile_ids",[]))
        options=partitions.validate(body["options"] if "options" in body else settings(searches,task_id,region))
        if scope=="pairs":
            if body.get("mask") not in ("mask","signal","texture"):
                raise ValidationError("请选择像对成像要求")
            candidates,visible=self.service.pairs.verification(task_id,search_id,body.get("token"),
                                cg.key(region,options["sample_m"]),selected,body.get("index"))
            if ids and ("index" in body or not set(ids)<=visible or len(set(ids))!=len(ids)):
                raise ValidationError("请重新预览组合，只核验本次列表内的缺项")
            ids=ids or candidates
            body=dict(body,ids=ids,visible=visible)
        if scope=="smart":
            ids,mask,need_rate,partition=self.service.smart.verification(task_id,search_id,body.get("token"),
                                cg.key(region,options["sample_m"]),selected,body.get("limit"),include_scope=True)
            if partition:
                options,tile_ids=partition["options"],partition["tile_ids"]
            body=dict(body,ids=ids,mask=mask,need_rate=need_rate,visible=set(ids))
        # 分区准备可能耗时。普通、重试与强制分析都核对提交时的完整勾选编号。
        selection=sorted(selected) if scope in ("selected","retry_selected") else []
        body=dict(body,options=options,tile_ids=tile_ids,selection=selection)
        with self.lock:
            if self.job.get("running"):
                raise ConflictError("已有有效区分析正在进行，请先完成或停止上一次分析")
            self.service.store.get_task(task_id)
            force = body.get("force",False)
            local_only = body.get("local_only",False)
            resume=False
            if force:
                config=dict(scope=scope,force=True,local_only=local_only,ids=sorted(ids),
                            options=options,tile_ids=sorted(tile_ids))
                # 检索可绑定旧区域快照。保存范围变化后也要防止无提示沿用上次重算。
                signature=cg.fingerprint([cg.key(region,options["sample_m"]),cg.key(task.get("region")),
                                          config,selection])
                saved=self._checkpoint(task_id,search_id)
                resume=bool(saved and saved["signature"]==signature)
                # 强制重算只可替换用户刚核对过的断点，不能覆盖另一窗口的新进度。
                expected=body.get("replace_checkpoint")
                if expected is not None and (not saved or saved["token"]!=expected):
                    raise ConflictError("重算断点已变化，请重新打开检索并核对范围")
                if saved and not resume and not token and expected!=saved["token"]:
                    raise ConflictError("已有其他范围的重算断点，请重新打开检索并确认是否替换")
                if token and (not resume or saved["token"]!=token):
                    raise ConflictError("研究区、勾选范围或分区参数已改变，请核对后重新分析")
                body["checkpoint"]=dict(token=saved["token"] if resume else uuid.uuid4().hex,
                                        signature=signature,config=config,replace=expected,
                                        previous=json.loads(saved["candidates"]) if resume else None)
            previous=self.job
            self.job=dict(force=force,local_only=local_only,resuming=resume,task_id=task_id,search_id=search_id,id=uuid.uuid4().hex,running=True,
                          scope=scope,page_ids=ids if scope=="page" else [],selected_tiles=len(tile_ids),
                          completed=0,total=0,cached=0,unknown=0,failed=0,known=0,scene_known=0,
                          stage="准备等面积网格",bytes=0,region=cg.key(region,options["sample_m"]),stopped=False,
                          partial=0,retained=0,fallback=0,tile_count=0,tiles_done=0,tile_status={},tile_id="")
            self.cancel.clear()
            try:
                threading.Thread(target=self._run,args=(task_id,search_id,region,body),daemon=True,
                                 name="effective-coverage").start()
            except (RuntimeError,OSError) as exc:
                self.job=previous
                raise ValidationError("无法启动有效区分析，请稍后重试") from exc
            return self.job.copy()

    def _update(self,**data):
        with self.lock:
            self.job.update(data)

    def _poll(self):
        if self.cancel.is_set():
            raise Stopped()

    def _run(self,task_id,search_id,region,body):
        from . import download_manifest as archive
        from . import effective_partitions as ep
        from .stereo_pairs import search_rows
        from .search_spatial import preview_outline
        searches=self.service.searches
        try:
            plan=ep.make(region,body["options"])
            grid=plan.grid
            session=ep.Session(plan,body["tile_ids"],self._poll,self._update)
            if len(plan.tiles)>1 or grid.n>2**20:
                grid.partition=session
            scope=body["scope"]
            states={t["id"]:"pending" for t in session.tiles}
            self._update(stage="核对本地影像和缓存",tile_count=session.total,tile_status=states,
                         workers=plan.workers,options=plan.options)
            ids=set(body.get("ids",[]))
            prefix=self.service.environment().get("selected_prefix")
            items={}
            if scope in ("pairs","smart"):
                _,doc,_=searches._record(task_id,search_id)
                rows=searches._selected(doc,ids)
            else:
                rows=search_rows(self.service,task_id,search_id,scope in ("selected","retry_selected"))
            for row in rows:
                self._poll()
                if ids and row["id"] not in ids:
                    continue
                scene=scene_id(row["product_id"])
                items[scene]={k:row.get(k) for k in ("id","product_id","instrument","source_url")}
                items[scene]["footprint"]=preview_outline(row,estimates=False)
            if ids and {v["id"] for v in items.values()}!=ids:
                raise ValidationError("待分析的影像不属于本次检索")
            if scope=="smart":
                rank={key:n for n,key in enumerate(body["ids"])}
                items=dict(sorted(items.items(),key=lambda p:rank[p[1]["id"]]))
            if scope in ("selected","retry_selected") and sorted(r["id"] for r in items.values())!=body["selection"]:
                raise ConflictError("勾选范围已变化，请核对后重新分析")
            checkpoint=body.get("checkpoint")
            if checkpoint:
                original=dict(digest=cg.fingerprint(sorted(r["id"] for r in items.values())))
                if self.job["resuming"] and original["digest"]!=checkpoint["previous"]["digest"]:
                    raise ConflictError("候选影像已变化，请清除断点后重新分析")
            size=plan.options["batch_size"]
            if scope in ("retry","retry_selected") and self.job["resuming"]:
                # 不把暂停期间新增的其他异常项混入原有重试范围。
                scope="retry"
                items={scene:items[scene] for scene in checkpoint["previous"]["retry"]}
            elif scope in ("retry","retry_selected"):
                scope="retry"
                candidates=iter(items)
                retry={}
                while group:=list(islice(candidates,size)):
                    self._poll()
                    cached=read(searches,task_id,grid.key,ids=group)
                    for scene in group:
                        old=cached.get(scene,{})
                        if (old.get("status") in ("failed","unknown","partial")
                                or old.get("scene_rate_info",{}).get("retryable")
                                or old and old.get("scene_footprint_key")!=cg.fingerprint(items[scene]["footprint"])):
                            retry[scene]=items[scene]
                items=retry
                if checkpoint:
                    original["retry"]=list(items)
            self._update(total=len(items),batch_count=(len(items)+size-1)//size)
            self._poll()
            if items:
                with searches.connection() as db:
                    db.execute("INSERT OR REPLACE INTO effective_settings VALUES(?,?,?)",
                               (task_id,cg.key(region),json.dumps(plan.options)))
                    if checkpoint:
                        if self.job["resuming"]:
                            if not db.execute("""SELECT 1 FROM effective_checkpoints
                                    WHERE task_id=? AND search_id=? AND token=?""",
                                    (task_id,search_id,checkpoint["token"])).fetchone():
                                raise ConflictError("断点已变化，请重开检索")
                        else:
                            row=db.execute("""SELECT token FROM effective_checkpoints
                                WHERE task_id=? AND search_id=?""",(task_id,search_id)).fetchone()
                            if (row[0] if row else None)!=checkpoint["replace"]:
                                raise ConflictError("重算断点已变化，请重新打开检索并核对范围")
                            db.execute("INSERT OR REPLACE INTO effective_checkpoints VALUES(?,?,?,?,?,?,?,0)",
                                       (task_id,search_id,checkpoint["token"],checkpoint["signature"],
                                        json.dumps(original),json.dumps(checkpoint["config"]),len(items)))
            local=local_rasters(self.service,task_id,prefix,items,self._poll) if items else {}
            candidates=iter(items)
            for i,(scene,row) in enumerate(items.items(),1):
                self._poll()
                if (i-1)%size==0:
                    batch=list(islice(candidates,size))
                    if scope in ("pairs","smart"):
                        cached,complete={},set()
                        for key,info,ready in _pair_cache(searches,task_id,grid.key,batch):
                            cached[key]=info
                            if body["mask"] in ready and (not body.get("need_rate") or info.get("scene_rate") is not None):
                                complete.add(key)
                    else:
                        cached=read(searches,task_id,grid.key,ids=batch)
                    rates={} if body.get("force") or scope=="retry" else previous_rates(
                        searches,task_id,[s for s in batch if s not in cached])
                grid.prior_scene_rate=rates.get(scene)
                self._update(stage="提取有效区域",product=row["product_id"],active_id=row["id"],batch=(i-1)//size+1,
                             tile_id="",tiles_done=0,tile_status={k:"running" for k in states})
                meta=cached.get(scene)
                signature=cg.fingerprint(row["footprint"])
                best=next(iter(local.get(scene,())),None)
                same_source=bool(meta and best and meta.get("local_id")==best["id"]
                                 and meta.get("local_attrs")==best["attrs"])
                # 只复用本轮写入且仍匹配的结果。旧掩膜即便有效也不能冒充本轮重算。
                refreshed=bool(meta and self.job["resuming"] and meta.get("refresh_token")==checkpoint["token"]
                               and meta.get("scene_footprint_key")==signature
                               and meta.get("status") not in ("unknown","failed"))
                reuse=bool(meta and meta.get("status")!="failed" and (scope!="retry" or refreshed)
                           and (not checkpoint or refreshed and not meta.get("scene_rate_info",{}).get("retryable"))
                           and meta.get("scene_footprint_key")==signature
                           and (same_source or (not meta.get("local_path") and not best and not body.get("local_only"))))
                if scope in ("pairs","smart"):
                    reuse=bool(scene in complete and meta.get("coverage") is not None
                               and meta.get("scene_footprint_key",signature)==signature)
                # 旧全区结果未保留逐点原值，不能将新块与其拼在一起重算全景纹理。
                # 保护旧结果，并提示本次未完成重测。不要为随后会丢弃的块请求影像。
                if (not reuse and session.target!=grid.inside and meta and meta.get("coverage") is not None):
                    reuse=True
                    self._update(retained=self.job["retained"]+1)
                prior=None
                if meta and meta.get("status")=="partial":
                    prior=ep.restore(searches,task_id,grid,scene)
                    reuse=bool(reuse and prior and not meta.get("quality_pending")
                               and not session.target & ~prior["checked"])
                    grid.partition=session
                session.begin(prior,body.get("force",False) and not refreshed)
                busy=None
                if not reuse:
                    try:
                        result=analyze(grid,row,local,prefix,self._poll,body.get("local_only",False))
                        meta=result[0]
                        busy=meta.pop("_stop_after_save",None)
                        meta["scene_footprint_key"]=signature
                        if result[1] is not None and meta["status"]!="partial":
                            meta["missing_planes"]=[k for k in ("signal","texture") if result[3].get(k) is None]
                        if meta.get("scene_rate") is None:
                            meta.setdefault("scene_rate_info",dict(reason=meta.get("reason") or "缺少可核验的整景影像"))
                        if (meta["status"] in ("unknown","partial") and
                                (cached.get(scene,{}).get("coverage") is not None or
                                 meta["status"]=="unknown" and prior)):
                            self._update(fallback=self.job["fallback"]+1)
                            meta=cached[scene]
                            reuse=True
                        else:
                            save(searches,task_id,grid,scene,*result,
                                 checkpoint=(search_id,checkpoint["token"],i) if checkpoint else None)
                        if meta.get("status")=="partial":
                            self._poll()
                    except (archive.SourceBusy,ConflictError):
                        raise
                    except Stopped:
                        raise
                    except Exception as exc:
                        meta=dict(status="failed",reason=str(exc)[:360] or "分段预览失败，请重试")
                        if cached.get(scene,{}).get("coverage") is None and not prior:
                            save(searches,task_id,grid,scene,meta)
                        else:
                            # 概览仍从缓存读取旧结果，不能因此隐藏这一轮的读取失败。
                            self._update(fallback=self.job["fallback"]+1)
                key="known" if meta.get("coverage") is not None else meta["status"]
                if key=="known" and scope in ("pairs","smart") and (
                        body["mask"] in meta.get("missing_planes",()) or
                        body.get("need_rate") and meta.get("scene_rate") is None or
                        reuse and scene not in complete):
                    key="unknown"
                    meta=dict(meta,reason=meta.get("scene_rate_info",{}).get("reason")
                              if body.get("need_rate") and meta.get("scene_rate") is None
                              else "已保留有效区，尚缺本次要求的信号或纹理数据")
                if key in ("unknown","failed"):
                    self._update(last_failure=f"{row['product_id']} · {meta.get('reason','请重试')}")
                # 只回传列表中可见的景，避免每次轮询都带上整批上万条记录。
                if row["id"] in body.get("visible",()):
                    self._update(checked={**self.job.get("checked",{}),row["id"]:key})
                self._update(completed=i,active_id="",cached=self.job["cached"]+int(reuse),tiles_done=session.total,
                             scene_known=self.job["scene_known"]+int(meta.get("scene_rate") is not None),
                             bytes=self.job["bytes"]+(0 if reuse else meta.get("bytes",0)),
                             **{key:self.job[key]+1})
                if busy:
                    raise archive.SourceBusy(busy)
                self._poll()
                if i%max(100,size)==0 and i<len(items):
                    trim(searches,task_id,grid.key)
            trim(searches,task_id,grid.key)
            # 单景短读等错误会隔离后继续下一景。保留断点，便于仅复核本轮失败项。
            if checkpoint and not self.job["failed"]:
                self._clear_checkpoint(task_id,search_id,checkpoint["token"])
            self._update(stage="分析结束" if items else
                         "当前范围没有可重试的异常项" if scope=="retry" else "没有符合范围的待分析影像")
        except Stopped:
            self._update(stopped=True,stage="已停止，已完成的结果已保留")
        except Exception as exc:
            self._update(error=str(exc)[:400],stage="分析中断，可继续")
        finally:
            job=self.job
            state="pending"
            if job["completed"]:
                if job["completed"]!=job["total"] or job["failed"] or job["unknown"]:
                    state="failed" if job["failed"]==job["total"] else (
                        "unknown" if job["unknown"]==job["total"] else "partial")
                else:
                    state="done"
            self._update(running=False,product="",active_id="",tile_id="",tile_status={k:state for k in job["tile_status"]})

    def prepare_projection(self,task_id,search_id,body):
        """由用户指定的检索观测找到本地相机。只载入处理面板，不启动生产。"""
        from . import selection_local as local
        from .online_search import canonical_selection, check_selection
        from .production_plan import MAX_BATCH_IMAGES
        if (not isinstance(body,dict) or "ids" not in body
                or body.keys()-{"ids","expected_area_key","expected_selection_key"}):
            raise ValidationError("请在影像预览中选择本地投影，或从检索勾选影像")
        ids=body["ids"]
        if (not isinstance(ids,list) or len(ids)>2 or any(not isinstance(v,str) for v in ids)
                or len(set(ids))!=len(ids) or (ids and "expected_selection_key" in body)):
            raise ValidationError("请从预览打开一景或两景")
        task=self.service.store.get_task(task_id)
        searches=self.service.searches
        _,doc,selected=searches._record(task_id,search_id)
        if "expected_area_key" in body and body["expected_area_key"]!=area_key(doc,task):
            raise ConflictError("研究区已变化，未载入本地影像。请核对后重试。")
        region=study(doc,task)
        if not region or cg.key(region)!=cg.key(task.get("region")):
            raise ValidationError("请先保存与检索一致的研究区，再准备投影")
        changed="勾选范围已变化，未载入本地影像。请核对后重试。"
        if not ids:
            selected=canonical_selection(doc,selected)
            selection_key=cg.fingerprint(sorted(selected))
            if body.get("expected_selection_key",selection_key)!=selection_key:
                raise ConflictError(changed)
        rows={}
        for row in searches._selected(doc,ids or selected):
            rows[row["id"]]=row
            if len(rows)>MAX_BATCH_IMAGES:
                raise ValidationError(f"勾选超过 {MAX_BATCH_IMAGES} 景，请分批载入本地影像")
        if not rows or set(ids or selected)!=set(rows):
            raise ValidationError("请先勾选本次检索中已登记到本地的影像")
        by_scene={scene_id(i):rows[i] for i in (ids or rows)}
        if len(by_scene)!=len(rows):
            raise ValidationError("请勿重复载入同一景")
        found=local.reconcile(self.service,task_id,by_scene,{},"joint")
        missing=[s for s,v in found.items() if not v["available"]]
        if missing:
            scene=missing[0]
            raise ValidationError(f"{len(missing)} 景缺少可用于投影的原片或相机文件。{scene} · "+found[scene]["reason"]+
                                  "。请先下载并登记，或仅勾选已备好原片或相机的影像")
        inputs=list(found.values())
        grid=active_grid(searches,task_id,region)
        # 核对本地文件可能耗时。关联前在同一写事务内再次确认，避免勾选被等量换景。
        with searches.connection() as db:
            db.execute("ATTACH DATABASE ? AS workspace",(str(self.service.store.path),))
            db.execute("BEGIN IMMEDIATE")
            if self.service.store._active_task(db,task_id)["revision"]!=task["revision"]:
                raise ConflictError("任务已更新，请重新核对本地影像。")
            if not ids:
                try:
                    check_selection(db,task_id,doc,selection_key)
                except ConflictError as exc:
                    raise ConflictError(changed) from exc
            local.link_db(db,task_id,inputs,select=False)
        return dict(ids=[v["id"] for v in inputs],mode="ortho" if task.get("reference_dem") else "geometry",
                    resolution_m=min(1000,max(.1,round(grid.scale,4))))

    def view(self,task_id,search_id,body):
        if isinstance(body, dict) and "overview" in body:
            from .effective_overview import overview
            return overview(self.service, task_id, search_id, body)
        from .stereo_pairs import compact
        ids=body.get("ids") if isinstance(body,dict) else None
        if (not isinstance(ids,list) or not 1<=len(ids)<=2 or any(not isinstance(k,str) for k in ids)
                or len({scene_id(k) for k in ids})!=len(ids)):
            raise ValidationError("请选择一景或一个像对")
        searches=self.service.searches
        _,doc,_=searches._record(task_id,search_id)
        region=study(doc,self.service.store.get_task(task_id))
        grid=active_grid(searches,task_id,region)
        records=read(searches,task_id,grid.key,masks=True,preview=True,ids=[scene_id(k) for k in ids])
        items=[]
        masks=[]
        layers={}
        for i,k in enumerate(ids):
            row=searches.detail(task_id,search_id,k)
            outline=(compact(row) or {}).get("footprint")
            key=scene_id(row["product_id"])
            record=records.get(key,{})
            bits=record.get("mask")
            meta=record.get("meta",{"status":"pending"})
            image=record.get("png")
            items.append(dict(id=k,scene=key,footprint=outline,meta=meta,
                              image=base64.b64encode(image).decode() if image else None))
            masks.append(bits)
            footprint=grid.footprint(outline)
            if bits is not None:
                label="valid" if len(ids)==1 else ("left","right")[i]
                layers[label]=cg.overlay(grid,bits,PALETTE[label])
                checked=record.get("examined")
                if checked is not None:
                    layers["unknown"+str(i)]=cg.overlay(grid,grid.inside&~checked,PALETTE["unknown"])
                if footprint is not None:
                    available=grid.inside if checked is None else checked
                    layers["invalid"+str(i)]=cg.overlay(grid,footprint&available&~bits,PALETTE["invalid"])
                if meta.get("missing_boundary"):
                    layers["boundary"+str(i)]=cg.overlay(grid,grid.boundary() & ~bits,PALETTE["boundary"])
                for label in ("signal","texture","noisy","directional"):
                    if record.get(label) is not None:
                        layers[label+str(i)]=cg.overlay(grid,record[label],PALETTE[label])
            else:
                layers["unknown"+str(i)]=cg.overlay(grid,footprint if footprint is not None else grid.inside,PALETTE["unknown"])
        common=None
        if len(ids)==2 and None not in masks and not any(i["meta"]["status"]=="partial" for i in items):
            bits=masks[0]&masks[1]
            common=grid.percent(bits)
            layers["common"]=cg.overlay(grid,bits,PALETTE["common"])
        return dict(items=items,layers=layers,grid=grid.description(),common=common,region=region)
