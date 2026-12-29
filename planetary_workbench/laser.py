"""Task-scoped laser point acquisitions and immutable whole-orbit partitions."""
from contextlib import closing
import csv
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import threading
import uuid

from . import laser_sources as sources,laser_points,laser_split
from .archive_files import attrs
from .auditstate import atomic_json,fingerprint
from .domain import ConflictError,ValidationError
from .laser_geometry import Area
from .production import directory,locked,digest,document
from .production_inputs import check_source
from .store import now

KINDS=dict(ode="ODE 逐光斑",csv="本地光斑表",xyzi="本地 PGDA 点云",pgda80="PGDA 南纬 80° 以南",pgda60="PGDA 南纬 60° 以南")
HEX=re.compile(r"[0-9a-f]{32}")
SHA=re.compile(r"[0-9a-f]{64}")


class Job:
    def __init__(self,operation,task):
        self.lock=threading.Lock()
        self.stop=threading.Event()
        self.limit=None
        self.info=dict(id=uuid.uuid4().hex,operation=operation,task=task,stage="正在准备",running=True,
                       done=0,total=0,points=0,reused=0,received=0)
    def check(self):
        if self.stop.is_set():
            raise InterruptedError("已停止，完整分片和已核验的下载进度可复用")
    def update(self,**changes):
        with self.lock:
            self.info.update(changes)
    def add(self,**changes):
        with self.lock:
            for k,v in changes.items():
                self.info[k]+=v
    def status(self):
        with self.lock:
            return dict(self.info)


def _local(value,suffix,limit):
    if not isinstance(value,str) or not value or not Path(value).is_absolute() or "\x00" in value:
        raise ValidationError("请选择本机已有的 "+suffix+" 文件")
    p=Path(value).resolve()
    if not p.is_file() or p.suffix.lower()!=suffix:
        if p.name!=p.name.rstrip():
            raise ValidationError("文件名末尾含空白，请选择以 "+suffix+" 结尾的文件")
        raise ValidationError("请核对 "+suffix+" 格式、大小和读取权限")
    info=p.stat()
    if not 0<info.st_size<=limit:
        raise ValidationError("请核对 "+suffix+" 文件大小，不能使用空文件")
    if suffix==".xyzi" and info.st_size%32:
        raise ValidationError("PGDA XYZI 每点须有 32 字节，请检查文件是否完整")
    return dict(name=p.name,path=str(p),attrs=attrs(info),bytes=info.st_size)


def settings(payload):
    if not isinstance(payload,dict) or set(payload)-{"revision","kind","buffer_m","margin_m","frame","online_orbits",
                                                      "allow_unflagged","path","nrb","index","max_bytes"}:
        raise ValidationError("请核对光斑来源和查询参数")
    opts=dict(kind="ode",buffer_m=0,margin_m=150,online_orbits=False,allow_unflagged=False,frame="unverified",
              path="",nrb="",index="",max_bytes=0)
    opts.update(payload)
    if not isinstance(opts["kind"],str) or opts["kind"] not in KINDS:
        raise ValidationError("请选择 LOLA 光斑来源")
    for key,minimum,maximum in [("buffer_m",0,100000),("margin_m",25,3000),("max_bytes",0,128*1024**3)]:
        if type(opts[key])!=int or not minimum<=opts[key]<=maximum:
            raise ValidationError("使用缓冲区 0–100000 米，查询边界余量 25–3000 米，预算为非负整数")
    if (type(opts["online_orbits"])!=bool or type(opts["allow_unflagged"])!=bool or
            opts["frame"] not in ("MOON_ME_DE421","MOON_ME","unverified")):
        raise ValidationError("请确认月球坐标框架、轨道和光斑质量选项")
    local={}
    if opts["kind"] in ("csv","xyzi"):
        local["file"]=_local(opts["path"],".csv" if opts["kind"]=="csv" else ".xyzi",80*1024**3)
    elif opts["path"]:
        raise ValidationError("在线来源不能同时带入本地光斑文件")
    if opts["nrb"] or opts["index"]:
        if opts["online_orbits"]:
            raise ValidationError("请选择本地轨道表或在线核对其中一种")
        local["nrb"]=_local(opts["nrb"],".nrb",16*1024**2)
        if opts["index"]:
            local["index"]=_local(opts["index"],".tab",40*1024**2)
    if opts["kind"] in ("pgda80","pgda60","xyzi"):
        opts.update(frame="MOON_ME_DE421")
    elif opts["kind"]=="ode":
        opts.update(frame="RDR_product")
    return opts,local


def _dem_task(store,tid,scope):
    """Resolve the output boundary from an existing DEM, never from client geometry."""
    from . import production_derived as derived
    if (not isinstance(scope,dict) or set(scope)!={"run","hash","step","sha256"}
            or not all(isinstance(v,str) for v in scope.values())
            or not HEX.fullmatch(scope["run"]) or not SHA.fullmatch(scope["hash"])
            or not SHA.fullmatch(scope["sha256"])
            or not re.fullmatch(r"dem(?:-[a-f0-9]{16})?|merged",scope["step"])):
        raise ValidationError("缺少 DEM 版本或成果标识，请从对应成果重新打开高程检验")
    task=store.get_task(tid)
    try:
        path,state,snap,invalid=derived.parent(store.data_dir,tid,scope["run"],derived.HEIGHT)
    except KeyError as exc:
        raise ValidationError("找不到本任务的 DEM，请从原运行重新打开") from exc
    step=next((s for s in state["completed"] if s["id"]==scope["step"] and s["kind"]=="dem"),None)
    if (snap.get("output_scope")!="images" or state["hash"]!=scope["hash"]
            or not derived.matches_region(snap,task) or not step or step["id"] in invalid
            or step.get("result",{}).get("candidate")
            or derived.registered(path,step,"product")["sha256"]!=scope["sha256"]):
        raise ConflictError("DEM、出图范围或来源已变化，请核对原运行后重新打开高程检验")
    return dict(task,region=snap["region"],_dem_scope=dict(scope))


def _estimate_path(root,task):
    # DEM 检验与任务研究区各自保留上次预估，确认前仍需核对版本和范围。
    return root/("estimate-dem.json" if "_dem_scope" in task else "estimate.json")


def estimate(task,payload,root,job):
    opts,local=settings(payload)
    if type(opts.get("revision"))!=int or opts["revision"]!=task["revision"]:
        raise ConflictError("任务已更新，请刷新后重新估算")
    area=Area(task.get("region"),opts["buffer_m"])
    cache=directory(root,"cache",True)
    kind=opts["kind"]
    if kind=="ode":
        report=sources.plan_ode(cache,task["region"],opts,job)
    elif kind.startswith("pgda"):
        report=sources.plan_pgda(cache,task["region"],kind,job,area=area)
    else:
        if kind=="xyzi" and area.grid["name"]!="Moon_South_Polar":
            raise ValidationError("PGDA 南极点云仅用于南极投影区，请使用 ODE 检索其他位置")
        if kind=="csv":
            laser_points.check_csv(Path(local["file"]["path"]),opts,job)
        sources.space(cache,0)
        size=local["file"]["bytes"]
        report=dict(kind=kind,estimated=size//32 if kind=="xyzi" else None,download=0,cached=0,total=1)
    orbit_bytes=sources.INDEX_BYTES if opts["online_orbits"] else 0
    budget=opts["max_bytes"]
    expected=report["download"]+orbit_bytes
    report.update(orbit_bytes=orbit_bytes,budget_ok=not budget or expected<=budget)
    snap=dict(schema=1,task=task["id"],region=fingerprint(task["region"]),options=opts,files=local,report=report)
    if "_dem_scope" in task:
        snap["dem_scope"]=task["_dem_scope"]
    public=_estimate_summary(snap,now())
    atomic_json(_estimate_path(root,task),dict(public=public,snapshot=snap))
    return public


def _estimate_summary(snap,created):
    report,opts,local=snap["report"],snap["options"],snap["files"]
    return dict(**{k:report[k] for k in ("kind","estimated","download","cached","total","orbit_bytes","budget_ok")},
                name=KINDS[opts["kind"]],reviewed=fingerprint(snap),created=created,buffer_m=opts["buffer_m"],
                local_bytes=local["file"]["bytes"] if "file" in local else None,
                options=opts,region_hash=snap["region"])


def _snapshot(task,root,body):
    if not isinstance(body,dict) or set(body)-{"reviewed","whole"}:
        raise ValidationError("请先核对点表预估")
    data=document(_estimate_path(root,task))
    snap=data["snapshot"]
    if (snap["task"]!=task["id"] or snap.get("dem_scope")!=task.get("_dem_scope")
            or body.get("reviewed")!=fingerprint(snap)
            or snap["region"]!=fingerprint(task["region"]) or snap["options"]["revision"]!=task["revision"]):
        raise ConflictError("研究区或来源已更改，请重新估算")
    if not snap["report"]["budget_ok"]:
        raise ValidationError("预估下载量超过预算，请缩小查询范围或修改预算")
    if snap["options"]["kind"].startswith("pgda") and body.get("whole") is not True:
        raise ValidationError("PGDA 点云需要整包读取，请先明确确认整包大小")
    for local in snap["files"].values():
        check_source(local)
    return snap


def _orbits(cache,snap,job):
    files=snap["files"]
    if "nrb" not in files:
        return sources.indices(cache,job,online=snap["options"]["online_orbits"])
    from .laser_orbits import Orbits
    nrb=check_source(files["nrb"])
    index=check_source(files["index"]) if "index" in files else None
    result=Orbits(nrb,index)
    return result,dict(files={p.name:digest(p,job.check) for p in (nrb,index) if p},skipped=result.skipped)


def _warnings(stats,opts,orbits):
    notes=[]
    if stats["unassigned"]:
        notes.append(f"{stats['unassigned']} 个光斑缺可核对轨号，仅供查看，不参与控制、调参或终检")
    if stats["declared"]:
        notes.append("含本地表声明的轨号，尚未用官方时刻核对")
    if stats["unflagged"]:
        notes.append(f"{stats['unflagged']} 个光斑没有逐点质量标志，须另行核验")
    if opts["kind"] in ("xyzi","pgda60","pgda80"):
        notes.append("PGDA 点云经过共同改正，按 RDR 编号查产品时段，归轨仍有同源相关性")
    if opts["kind"]=="ode":
        notes.append("ODE 按帧检索，已加边界余量并逐光斑裁剪。轨道及产品时段的关联不替代框架核验")
    if opts["frame"]=="unverified":
        notes.append("坐标框架未核实，暂不能作为平差控制面")
    if stats["core"]==0:
        notes.append("研究区内没有通过质量检查的光斑，请检查坐标、范围和质量设置")
    if orbits and orbits.get("skipped"):
        notes.append(f"轨道目录中有 {orbits['skipped']} 个异常产品时段，未用于产品映射")
    notes.append("整轨留出不能排除同源地形、相机解、轨道改正等影响。独立绝对精度待核验")
    return notes


def _summary(meta):
    return {k:meta[k] for k in ("id","created","kind","name","area","stats","sha256","source_hash","region_hash",
                                "warnings","frame","bytes","query","parent") if k in meta}


def acquire(task,body,root,job):
    snap=_snapshot(task,root,body)
    opts,plan=snap["options"],snap["report"]
    job.limit=opts["max_bytes"] or None
    area=Area(task["region"],opts["buffer_m"])
    cache=directory(root,"cache",True)
    folder=directory(root,"datasets",True)
    kind=opts["kind"]
    sources.space(cache,min(plan["download"],sources.MAX_RESULT))
    job.update(stage="核对轨道索引与坐标框架",done=0)
    orbits,orbit_evidence=_orbits(cache,snap,job)
    data=[]
    if kind=="ode":
        job.update(total=plan["total"])
        for location,meta in sources.acquire_ode(cache,plan,job):
            data.append(dict(path=location/"spots.csv",count=meta["count"],evidence=meta))
    elif kind.startswith("pgda"):
        location,meta=sources.acquire_pgda(cache,plan,job)
        data.append(dict(path=location,count=plan["estimated"],evidence=meta))
    else:
        item=snap["files"]["file"]
        p=check_source(item)
        job.update(stage="核对本地光斑文件摘要")
        data.append(dict(path=p,count=plan["estimated"],evidence=dict(item,sha256=digest(p,job.check))))
    if orbit_evidence:
        orbit_evidence.pop("reused",None)
    evidence=dict(files=[a["evidence"] for a in data],orbits=orbit_evidence)
    source_hash=fingerprint(evidence)
    semantic={k:opts[k] for k in ("kind","buffer_m","frame","allow_unflagged")}
    key=fingerprint([snap["region"],semantic,source_hash,"laser_v1"])[:32]
    dest=folder/key
    if dest.exists():
        _,result=dataset(root,key,job.check)
        return _summary(result)
    with tempfile.TemporaryDirectory(dir=folder,prefix="building-") as tmp:
        # Keep final output in a newly created subdirectory, never rewrite a
        # collection or its partitions when importing again.
        work=directory(Path(tmp),"data",True)
        db=work/"spots.db"
        stats=laser_points.collect(db,data,area,orbits,opts,job)
        for item in snap["files"].values():
            check_source(item)
        job.update(stage="冻结点集与产品来源")
        meta=dict(id=key,task=task["id"],schema=1,created=now(),kind=kind,name=KINDS[kind],area=area.describe(),
                  region=task["region"],region_hash=snap["region"],options=opts,stats=stats,sha256=digest(db,job.check),
                  source_hash=source_hash,frame=opts["frame"],bytes=db.stat().st_size,
                  query={k:plan[k] for k in ("total","estimated","download")},
                  warnings=_warnings(stats,opts,orbit_evidence))
        atomic_json(work/"sources.json",evidence)
        atomic_json(work/"index.json",dict(meta,meta_hash=fingerprint(meta)))
        job.check()
        work.rename(dest)
    return _summary(meta)


def dataset(root,key,verify=None):
    if not isinstance(key,str) or not HEX.fullmatch(key):
        raise ValidationError("请指定当前任务已保存的光斑点集")
    folder=directory(directory(root,"datasets"),key)
    info=document(folder/"index.json")
    seal=info.pop("meta_hash",None)
    if (info["id"]!=key or info["task"]!=root.name or seal!=fingerprint(info)
            or info["region_hash"]!=fingerprint(info["region"])):
        raise ValidationError("光斑来源、区域或点集摘要发生变化，请重新核对数据")
    if verify:
        source=folder/"spots.db"
        if source.is_symlink() or not source.is_file() or digest(source,verify)!=info["sha256"]:
            raise ValidationError("光斑数据校验失败，请重新导入完整点集")
        if fingerprint(document(folder/"sources.json"))!=info["source_hash"]:
            raise ValidationError("光斑来源记录发生变化，已停止使用")
    return folder,info


def partition(root,key,stamp,verify=None):
    folder,meta=dataset(root,key,verify)
    if not isinstance(stamp,str) or not SHA.fullmatch(stamp):
        raise ValidationError("请选择已冻结的整轨分组版本")
    frozen=document(folder/"frozen.json")
    if not isinstance(frozen.get("created"),str) or not frozen["created"]:
        raise ValidationError("整轨分组缺少冻结时间，请核对原始分组")
    content={k:v for k,v in frozen.items() if k not in ("created","warnings","reviewed")}
    if (frozen.get("reviewed")!=stamp or fingerprint(content)!=stamp or frozen["collection"]!=key or
            frozen["content"]!=meta["sha256"] or frozen["source"]!=meta["source_hash"]
            or frozen["region"]!=meta["region_hash"]):
        raise ValidationError("整轨分组与当前点集不一致，请重新核验")
    compare=laser_split.comparison_only(frozen)
    if compare or frozen.get("rules")==laser_split.COMPARISON:
        rule="preserve-frozen-orbits-v1" if meta.get("parent") else laser_split.COMPARISON
        if (not compare or frozen["rules"]!=rule or frozen["options"]!={"comparison_only":True}
                or any(role!="tune" for _,role,_,_ in frozen["groups"])
                or any(frozen["summary"][k]["points"] for k in ("control","check","omit"))):
            raise ValidationError("高程对照点集的用途与冻结记录不符，请核对原分组")
    if meta.get("parent") and (frozen.get("inherited")!=meta["parent"]["reviewed"]
            or compare!=meta["parent"].get("comparison_only",False)
            or meta["orbit_roles"]!=fingerprint([row[:2] for row in frozen["groups"]])):
        raise ValidationError("裁剪点集的轨道用途已变化，请核对原始分组")
    return folder,meta,frozen


def _partition(root,task,body,job,freeze):
    if (not isinstance(body,dict) or set(body)-{"collection","options","reviewed"}
            or "collection" not in body or "options" not in body):
        raise ValidationError("请指定已保存的点集和分组参数")
    job.update(stage="检查光斑来源、点集和区域摘要")
    folder,meta=dataset(root,body["collection"],job.check)
    if meta["region_hash"]!=fingerprint(task["region"]):
        raise ValidationError("研究区已变更，旧点集仅供查看，请按当前范围重新获取")
    path=folder/"frozen.json"
    if path.exists() or meta.get("parent"):
        raise ConflictError("分组已冻结，请打开原版本核对，不能重新分配最终检查点")
    job.update(stage="核对区内可供高程对照的整轨光斑" if laser_split.comparison_only(body) else
               "整轨分配控制、调参和最终检查点")
    with closing(laser_points.readonly(folder/"spots.db")) as db:
        db.set_progress_handler(lambda:int(job.stop.is_set()),100000)
        result=laser_split.group(db,meta,body["options"])
    if freeze:
        if result["reviewed"]!=body.get("reviewed"):
            raise ConflictError("分组或参数已有变化，请重新预览，核对后再冻结")
        job.check()
        result["created"]=now()
        atomic_json(path,result)
    return result


def _problem(exc):
    if isinstance(exc,InterruptedError):
        return str(exc)
    if isinstance(exc,(ValidationError,ConflictError)):
        return str(exc)
    if isinstance(exc,sqlite3.IntegrityError):
        return "重复使用了光斑编号，请核对原表中的点号与时刻"
    if isinstance(exc,(csv.Error,UnicodeError)):
        return "点表格式无法识别，请使用 UTF-8 编码的逗号分隔表"
    if isinstance(exc,(KeyError,FileNotFoundError)):
        return "点表或所选版本缺失，请刷新历史并检查本地文件"
    return f"激光点处理失败，请检查文件格式、磁盘和来源后重试。{str(exc)[:340]}"


class Laser:
    def __init__(self,service):
        self.store=service.store
        self.lock=threading.Lock()
        self.jobs={}
        self.closed=False

    def _root(self,task,make=False):
        return directory(directory(self.store.data_dir,"laser",make),task,make)

    def status(self,tid):
        self.store.get_task(tid)
        with self.lock:
            job=self.jobs.get(tid)
            return job.status() if job else dict(running=False)

    def close(self):
        with self.lock:
            self.closed=True
            for job in self.jobs.values():
                job.stop.set()

    def history(self,tid,*,task=None):
        if task is None:
            task=self.store.get_task(tid)
        result=dict(collections=[],estimate=None,issues=[])
        if "_dem_scope" in task:
            result["dem_scope"]=task["_dem_scope"]
        try:
            root=self._root(tid)
        except KeyError:
            return result
        estimate_file=_estimate_path(root,task)
        if estimate_file.is_file():
            try:
                record=document(estimate_file)
                snap,public=record["snapshot"],record["public"]
                if snap["task"]!=tid or public!=_estimate_summary(snap,public["created"]):
                    raise ValidationError("估算记录与本任务或已核对参数不一致")
                if (snap["region"]==fingerprint(task["region"]) and snap["options"]["revision"]==task["revision"]
                        and snap.get("dem_scope")==task.get("_dem_scope")):
                    result["estimate"]=public
            except (KeyError,TypeError,ValueError,RecursionError):
                result["issues"].append("上次估算记录无法核对，请重新估算")
        if (root/"surveys").exists():
            from . import height_external
            result["surveys"]=[]
            for entry in directory(root,"surveys").iterdir():
                if HEX.fullmatch(entry.name):
                    try:
                        result["surveys"].append(height_external.summary(root,entry.name,task))
                    except (OSError,KeyError,ValueError,TypeError,ValidationError):
                        result["issues"].append(f"外部检核点表 {entry.name[:8]} 无法复核")
            result["surveys"].sort(key=lambda item:item["created"],reverse=True)
        if not (root/"datasets").exists():
            return result
        for item in directory(root,"datasets").iterdir():
            if not HEX.fullmatch(item.name):
                continue
            try:
                path,meta=dataset(root,item.name)
                planned=summary=core_orbits=None
                compare=False
                if meta.get("parent") or (path/"frozen.json").exists():
                    planned=document(path/"frozen.json")["reviewed"]
                    frozen=partition(root,item.name,planned)[2]
                    summary={k:frozen["summary"][k]["core"] for k in ("control","tune","check")}
                    core_orbits=laser_split.core_orbits(frozen)
                    compare=laser_split.comparison_only(frozen)
                result["collections"].append(dict(_summary(meta),frozen=planned,core_by_role=summary,
                        core_orbits_by_role=core_orbits,comparison_only=compare,
                        previous=meta["region_hash"]!=fingerprint(task["region"])))
            except (OSError,KeyError,ValueError,TypeError):
                result["issues"].append(f"点集 {item.name[:8]} 的来源或分组文件不完整，已暂停使用")
        result["collections"].sort(key=lambda r:r["created"],reverse=True)
        return result

    def view(self,tid,body,*,task=None):
        if task is None:
            task=self.store.get_task(tid)
        if not isinstance(body,dict) or set(body)-{"collection","orbit"}:
            raise ValidationError("请指定需要查看的点集")
        root=self._root(tid)
        p,meta=dataset(root,body.get("collection"),lambda:None)
        with closing(laser_points.readonly(p/"spots.db")) as db:
            data=laser_split.sample(db,meta["stats"],orbit=body.get("orbit"))
        if "orbit" in body:
            return data
        frozen=None
        if meta.get("parent") or (p/"frozen.json").exists():
            frozen=partition(root,meta["id"],document(p/"frozen.json")["reviewed"])[2]
        source=document(p/"sources.json")
        cells=Area(meta["region"],meta["area"]["buffer_m"]).polygons()
        orbits=source.get("orbits") or {}
        return dict(**data,meta=_summary(meta),region=meta["region"],cells=cells,frozen=frozen,
                    previous=meta["region_hash"]!=fingerprint(task["region"]),
                    orbit_sources=list(orbits.get("files",{}).keys()))

    def read(self,tid,body,verify=None):
        self.store.get_task(tid)
        if not isinstance(body,dict) or set(body)!={"collection","reviewed"}:
            raise ValidationError("请选择已冻结的激光点分组")
        return partition(self._root(tid),body["collection"],body["reviewed"],verify)

    def submit(self,tid,operation,body):
        if isinstance(body,dict) and "dem_scope" in body and operation!="stop":
            body=dict(body)
            task=_dem_task(self.store,tid,body.pop("dem_scope"))
            if operation=="history" and not body:
                return self.history(tid,task=task)
        else:
            task=self.store.get_task(tid)
        if operation=="external":
            from . import height_external
            return height_external.freeze(self._root(tid,True),task,body)
        if operation=="view":
            return self.view(tid,body,task=task)
        if operation not in ("estimate","acquire","partition","freeze","stop","find-local","reuse"):
            raise ValidationError("未知的激光点操作")
        with self.lock:
            other=self.jobs.get(tid)
            if operation=="stop":
                if not other or body!={"id":other.info["id"]}:
                    raise ConflictError("该激光点任务已结束，请刷新")
                other.stop.set()
                return other.status()
            if self.closed or (other and other.status()["running"]):
                raise ConflictError("激光点作业正在运行，请稍后再试")
            job=Job(operation,tid)
            if "_dem_scope" in task:
                job.update(dem_scope=task["_dem_scope"])
            if operation in ("partition","freeze") and isinstance(body,dict):
                job.update(collection=body.get("collection"))
            try:
                threading.Thread(target=self._run,args=(job,task,operation,body),daemon=True).start()
            except (RuntimeError,OSError) as exc:
                raise ValidationError("无法启动激光点作业，请稍后重试") from exc
            self.jobs[tid]=job
            return job.status()

    def _run(self,job,task,operation,body):
        try:
            root=self._root(task["id"],True)
            with locked(root/"laser.lock"):
                if operation=="estimate":
                    result=estimate(task,body,root,job)
                elif operation=="acquire":
                    result=acquire(task,body,root,job)
                elif operation in ("find-local","reuse"):
                    from . import laser_reuse
                    if operation=="find-local":
                        result=laser_reuse.locate(self,task,body,job)
                    else:
                        result=laser_reuse.apply(self,task,root,body,job)
                else:
                    result=_partition(root,task,body,job,operation=="freeze")
            job.update(running=False,result=result,stage="已完成")
        except Exception as exc:
            job.update(running=False,cancelled=job.stop.is_set(),error="已停止，完整分片可继续复用" if job.stop.is_set()
                       else _problem(exc),stage="已停止" if job.stop.is_set() else "需要处理")

