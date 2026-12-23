"""任务内按观测和研究区复用的有效成像估算。失败、未分析和真实零值分别存储。"""
import base64
import json
import threading
import time
import tempfile
import uuid
import zlib
from pathlib import Path

from . import coverage_grid as cg
from .domain import ConflictError, ValidationError
from .store import now

STATUSES = ("all","known","unknown","pending","failed","zero","local","unlocated")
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
    for name in ("noisy","directional"):
        if name not in columns:
            db.execute("ALTER TABLE effective_masks ADD COLUMN "+name+" BLOB")
    db.execute("CREATE INDEX IF NOT EXISTS effective_age ON effective_masks(updated)")
    db.execute("""CREATE TABLE IF NOT EXISTS smart_plans (
        task_id TEXT PRIMARY KEY, search_id TEXT NOT NULL, document TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS selection_history (
        task_id TEXT NOT NULL, version INTEGER NOT NULL, search_id TEXT NOT NULL,
        document TEXT NOT NULL, PRIMARY KEY(task_id, version))""")


def study(document, task):
    return document.get("region_snapshot") or task.get("region")


def validate_filter(minimum, status):
    if minimum is not None and (type(minimum) not in (float,int) or not 0<=minimum<=100):
        raise ValidationError("最低有效覆盖率应在 0 至 100 之间")
    if status not in STATUSES:
        raise ValidationError("请选择支持的有效区分析状态")


def matches(meta, minimum, status):
    coverage = meta.get("coverage")
    if minimum is not None and (coverage is None or coverage<minimum):
        return False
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
        return path.resolve() == path and attrs(path.stat()) == meta["local_attrs"]
    except (OSError,RuntimeError):
        return False


def read(searches, task_id, region_key, *, masks=False, ids=None, preview=False):
    if not region_key or ids is not None and not ids:
        return {}
    cols = "scene,metadata"
    if masks:
        cols += ",mask,signal,texture"
    if preview:
        cols += ",png,noisy,directional"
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
                names=("mask","signal","texture") + (("noisy","directional") if preview else ())
                for name in names:
                    blob=row[name]
                    item[name]=int.from_bytes(zlib.decompress(blob),"little") if blob is not None else None
            if preview:
                item["png"]=row["png"]
            results[row["scene"]]=item
    return results


def save(searches, task_id, grid, scene, meta, mask=None, image=None, planes=None):
    def encode(bits):
        return zlib.compress((bits & grid.inside).to_bytes(grid.bytes,"little"),3) if bits is not None else None
    planes = planes or {}
    if mask is not None:
        meta = dict(meta, coverage=grid.percent(mask), cells=(mask & grid.inside).bit_count())
    meta.update(checked_at=now(), grid_cells=grid.n, sample_m=round(grid.scale,5))
    with searches.connection() as db:
        db.execute("""INSERT OR REPLACE INTO effective_masks
            (task_id,region,scene,metadata,mask,signal,texture,png,updated,noisy,directional)
            VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                   (task_id,grid.key,scene,json.dumps(meta,ensure_ascii=False,allow_nan=False),
                    encode(mask),encode(planes.get("signal")),encode(planes.get("texture")),image,time.time(),
                    encode(planes.get("noisy")),encode(planes.get("directional"))))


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
    from .selection_local import _registered
    from .stereo_pairs import identity
    result=collections.defaultdict(list)
    pending=[]
    for item in _registered(service,task_id):
        path=Path(item["path"])
        if path.suffix.lower() not in (".tif",".tiff"):
            continue
        poll()
        try:
            pending.append(dict(reference(item),current=bool(item["current"])))
        except (ValidationError,OSError,RuntimeError):
            continue
    if not pending:
        return result
    with tempfile.TemporaryDirectory(prefix="pwb-sources-") as folder:
        for start in range(0,len(pending),64):
            poll()
            batch=pending[start:start+64]
            sources=cg._gdal(Path(folder),prefix,identify=[item["path"] for item in batch])
            for item,(product,kind) in zip(batch,sources,strict=True):
                scene=identity(str(product or ""))
                if scene and kind in ("ortho","geometry") and (scenes is None or scene in scenes):
                    result[scene].append(dict(item,kind=kind))
    for group in result.values():
        group.sort(key=lambda r:(r["kind"]!="ortho",not r["current"],-r["attrs"][3]))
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
                meta,mask,png=cg.sample(grid,path,Path(temp),prefix,planes=planes,expected=scene)
            check_source(item)
            meta.update(local_path=str(path),local_attrs=item["attrs"],local_id=item["id"])
            return meta,mask,png,planes
        except (ValidationError,OSError) as exc:
            reason=str(exc)[:300]
    if local_only:
        return dict(status="unknown",source="本地复核",reason=reason or "未找到同景的正射或球体粗投影，请在影像处理生成单景投影后登记到本地输入"),None,None,{}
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


class Stopped(Exception):
    pass


class EffectiveAnalysis:
    def __init__(self,service):
        self.service=service
        self.lock=threading.Lock()
        self.job={}
        self.cancel=threading.Event()

    def status(self, task_id, search_id):
        with self.lock:
            if self.job.get("task_id")==task_id and self.job.get("search_id")==search_id:
                return self.job.copy()
            return {"running":False}

    def request(self, task_id, search_id, body):
        if not isinstance(body,dict):
            raise ValidationError("请指定影像分析范围")
        if set(body)=={"stop"}:
            with self.lock:
                if (self.job.get("task_id"),self.job.get("search_id"),self.job.get("id"))!=(task_id,search_id,body["stop"]):
                    raise ConflictError("这次分析已结束或切换，请刷新")
                self.cancel.set()
                return self.job.copy()
        scope,ids=body.get("scope"),body.get("ids",[])
        if (set(body)-{"scope","ids","local_only","force"} or scope not in ("page","selected","all","retry")
                or type(body.get("local_only",False)) is not bool or type(body.get("force",False)) is not bool
                or not isinstance(ids,list) or len(ids)>50 or any(not isinstance(k,str) or len(k)>240 for k in ids)
                or (scope=="page")!=bool(ids)):
            raise ValidationError("请选择当前页、已勾选、全部候选或重试失败项")
        searches=self.service.searches
        _,doc,selected=searches._record(task_id,search_id)
        region=study(doc,self.service.store.get_task(task_id))
        if not region:
            raise ValidationError("请先画出研究区并保存，或按研究区重新检索")
        if scope=="selected" and not selected:
            raise ValidationError("请先勾选待分析的影像")
        with self.lock:
            if self.job.get("running"):
                raise ConflictError("已有有效区分析正在进行，请先完成或停止上一次分析")
            self.service.store.get_task(task_id)
            self.job=dict(task_id=task_id,search_id=search_id,id=uuid.uuid4().hex,running=True,
                          scope=scope,completed=0,total=0,cached=0,unknown=0,failed=0,known=0,
                          stage="准备等面积网格",bytes=0,region=cg.key(region),stopped=False)
            self.cancel.clear()
            threading.Thread(target=self._run,args=(task_id,search_id,region,body),daemon=True,
                             name="effective-coverage").start()
            return self.job.copy()

    def _update(self,**data):
        with self.lock:
            self.job.update(data)

    def _poll(self):
        if self.cancel.is_set():
            raise Stopped()

    def _run(self,task_id,search_id,region,body):
        from . import download_manifest as archive
        from .stereo_pairs import search_rows
        searches=self.service.searches
        try:
            grid=cg.Grid(region)
            scope=body["scope"]
            self._update(stage="核对本地影像和缓存")
            cached=read(searches,task_id,grid.key)
            ids=set(body.get("ids",[]))
            prefix=self.service.environment().get("selected_prefix")
            items={}
            for row in search_rows(self.service,task_id,search_id,scope=="selected"):
                self._poll()
                if ids and row["id"] not in ids:
                    continue
                scene=scene_id(row["product_id"])
                if scope=="retry" and cached.get(scene,{}).get("status") not in ("failed","unknown"):
                    continue
                items[scene]={k:row.get(k) for k in ("id","product_id","instrument","source_url")}
            if ids and {v["id"] for v in items.values()}!=ids:
                raise ValidationError("待分析的影像不属于本次检索")
            self._update(total=len(items))
            local=local_rasters(self.service,task_id,prefix,items,self._poll)
            for i,(scene,row) in enumerate(items.items(),1):
                self._poll()
                self._update(stage="提取有效区域",product=row["product_id"])
                meta=cached.get(scene)
                best=next(iter(local.get(scene,())),None)
                same_source=bool(meta and best and meta.get("local_id")==best["id"]
                                 and meta.get("local_attrs")==best["attrs"])
                reuse=bool(meta and meta.get("status")!="failed" and not body.get("force") and scope!="retry"
                           and (same_source or (not meta.get("local_path") and not best and not body.get("local_only"))))
                if not reuse:
                    try:
                        result=analyze(grid,row,local,prefix,self._poll,body.get("local_only",False))
                        meta=result[0]
                        self._poll()
                        if meta["status"]=="unknown" and cached.get(scene,{}).get("coverage") is not None:
                            meta=cached[scene]
                            reuse=True
                        else:
                            save(searches,task_id,grid,scene,*result)
                    except archive.SourceBusy:
                        raise
                    except Stopped:
                        raise
                    except Exception as exc:
                        meta=dict(status="failed",reason=str(exc)[:360] or "分段预览失败，请重试")
                        if cached.get(scene,{}).get("coverage") is None:
                            save(searches,task_id,grid,scene,meta)
                key="known" if meta.get("coverage") is not None else meta["status"]
                self._update(completed=i,cached=self.job["cached"]+int(reuse),
                             bytes=self.job["bytes"]+(0 if reuse else meta.get("bytes",0)),
                             **{key:self.job[key]+1})
                if i%100==0:
                    trim(searches,task_id,grid.key)
            trim(searches,task_id,grid.key)
            self._update(stage="分析结束" if items else "没有符合范围的待分析影像")
        except Stopped:
            self._update(stopped=True,stage="已停止，已完成的结果已保留")
        except Exception as exc:
            self._update(error=str(exc)[:400],stage="分析中断，可继续")
        finally:
            self._update(running=False,product="")

    def prepare_projection(self,task_id,search_id,body):
        """由用户指定的检索观测找到本地相机。只载入处理面板，不启动生产。"""
        from . import selection_local as local
        from .stereo_pairs import search_rows
        from .production_plan import MAX_BATCH_IMAGES
        if not isinstance(body,dict) or set(body)!={"ids"}:
            raise ValidationError("请在影像预览中选择本地投影，或从检索勾选影像")
        ids=body["ids"]
        if (not isinstance(ids,list) or len(ids)>2 or any(not isinstance(v,str) for v in ids)
                or len(set(ids))!=len(ids)):
            raise ValidationError("请从预览打开一景或两景")
        task=self.service.store.get_task(task_id)
        _,doc,_=self.service.searches._record(task_id,search_id)
        region=study(doc,task)
        if not region or cg.key(region)!=cg.key(task.get("region")):
            raise ValidationError("请先保存与检索一致的研究区，再准备投影")
        rows={}
        for row in search_rows(self.service,task_id,search_id,not ids):
            if ids and row["id"] not in ids:
                continue
            rows[row["id"]]=row
            if len(rows)>MAX_BATCH_IMAGES:
                raise ValidationError(f"勾选超过 {MAX_BATCH_IMAGES} 景，请分批载入本地影像")
        if not rows or (ids and set(ids)!=set(rows)):
            raise ValidationError("请先勾选本次检索中已登记到本地的影像")
        by_scene={scene_id(i):rows[i] for i in (ids or rows)}
        if len(by_scene)!=len(rows):
            raise ValidationError("请勿重复载入同一景")
        found=local.reconcile(self.service,task_id,by_scene,{},"joint")
        missing=[s for s,v in found.items() if not v["available"]]
        if missing:
            scene=missing[0]
            raise ValidationError(f"{len(missing)} 景缺少可用的本地影像。{scene} · "+found[scene]["reason"]+
                                  "。请先下载并登记，或仅勾选已有原片的影像")
        inputs=list(found.values())
        grid=cg.Grid(region)
        local.link(self.service,task_id,inputs,select=False,revision=task["revision"])
        return dict(ids=[v["id"] for v in inputs],mode="ortho" if task.get("reference_dem") else "geometry",
                    resolution_m=min(1000,max(.1,round(grid.scale,4))))

    def view(self,task_id,search_id,body):
        from .stereo_pairs import compact
        ids=body.get("ids") if isinstance(body,dict) else None
        if (not isinstance(ids,list) or not 1<=len(ids)<=2 or any(not isinstance(k,str) for k in ids)
                or len({scene_id(k) for k in ids})!=len(ids)):
            raise ValidationError("请选择一景或一个像对")
        searches=self.service.searches
        _,doc,_=searches._record(task_id,search_id)
        region=study(doc,self.service.store.get_task(task_id))
        grid=cg.Grid(region)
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
                if footprint is not None:
                    layers["invalid"+str(i)]=cg.overlay(grid,footprint&~bits,PALETTE["invalid"])
                if meta.get("missing_boundary"):
                    layers["boundary"+str(i)]=cg.overlay(grid,grid.boundary() & ~bits,PALETTE["boundary"])
                for label in ("signal","texture","noisy","directional"):
                    if record.get(label) is not None:
                        layers[label+str(i)]=cg.overlay(grid,record[label],PALETTE[label])
            else:
                layers["unknown"+str(i)]=cg.overlay(grid,footprint if footprint is not None else grid.inside,PALETTE["unknown"])
        common=None
        if len(ids)==2 and None not in masks:
            bits=masks[0]&masks[1]
            common=grid.percent(bits)
            layers["common"]=cg.overlay(grid,bits,PALETTE["common"])
        return dict(items=items,layers=layers,grid=grid.description(),common=common,region=region)
