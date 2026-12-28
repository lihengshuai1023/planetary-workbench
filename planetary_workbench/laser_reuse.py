"""Reuse a local frozen acquisition on a contained AOI without changing orbit roles."""
from contextlib import closing
from pathlib import Path
import tempfile

from . import laser,laser_points,laser_split,laser_sources
from .auditstate import atomic_json,fingerprint
from .domain import ConflictError,ValidationError
from .laser_geometry import Area
from .production import digest,directory,document,locked
from .store import now


def _area(task,body):
    if type(body.get("revision"))!=int or task["revision"]!=body["revision"]:
        raise ConflictError("任务已变化，请保存研究区后重新查找已冻结点集")
    buf=body.get("buffer_m")
    if type(buf)!=int or not 0<=buf<=100000:
        raise ValidationError("使用缓冲应为 0–100000 米")
    if not task.get("region"):
        raise ValidationError("请保存研究区后再复用点集")
    return Area(task["region"],buf)


def contains(meta,desired):
    """Include holes and the acquisition buffer. Never infer coverage from a bbox."""
    past=Area(meta["region"],meta["area"]["buffer_m"])
    if (past.grid["proj"]!=meta["area"]["proj"] or meta["area"]["radius_m"]!=1737400
            or past.grid["name"]!=desired.grid["name"]):
        return False
    shape=desired.outer
    if past.grid["proj"]!=desired.grid["proj"]:
        # The two equidistant cylindrical projections differ in scale/offset
        # only within a common longitude branch. Reject a wrap across the map.
        if "+proj=eqc" not in past.grid["proj"] or "+proj=eqc" not in desired.grid["proj"]:
            return False
        from shapely.ops import transform
        def project(x,y):
            return past.project(*desired.project(x,y,inverse=True))
        shape=transform(project,shape)
        if shape.is_empty or not shape.is_valid:
            return False
    return bool(past.outer.covers(shape))


def locate(api,task,body,job):
    from .height_check import previous_check
    if not isinstance(body,dict) or set(body)!={"revision","buffer_m"}:
        raise ValidationError("请按当前研究区及缓冲区查找已有点集")
    area=_area(task,body)
    tasks=api.store.list_tasks()
    rows=[]
    skipped=0
    for step,other in enumerate(tasks):
        job.check()
        job.update(stage="核对本机冻结点集的投影与边界",done=step,total=len(tasks))
        origin=other["id"]
        try:
            base=api._root(origin)
            paths=list(directory(base,"datasets").iterdir())
        except KeyError:
            continue
        except (OSError,ValidationError):
            skipped+=1
            continue
        for path in paths:
            job.check()
            if not laser.HEX.fullmatch(path.name) or path.is_symlink() or not (path/"frozen.json").is_file():
                continue
            try:
                stamp=document(path/"frozen.json")["reviewed"]
                _,meta,split=laser.partition(base,path.name,stamp)
                if not contains(meta,area):
                    continue
                compare=laser_split.comparison_only(split)
                checked=bool(previous_check(api.store.data_dir,path,meta["source_hash"],poll=job.check))
            except InterruptedError:
                raise
            except (KeyError,OSError,TypeError,ValueError,RecursionError):
                skipped+=1
                continue
            existing=(origin==task["id"] and fingerprint(task["region"])==meta["region_hash"]
                      and area.buffer==meta["area"]["buffer_m"])
            rows.append(dict(origin=origin,task_name=other["name"],collection=path.name,reviewed=stamp,
                             name=meta["name"],created=meta["created"],points=meta["stats"]["points"],
                             frame=meta["frame"],orbits=meta["stats"]["orbits"],bytes=meta["bytes"],
                             existing=existing,checked=checked,comparison_only=compare,
                             source=meta["source_hash"],frozen=split["created"]))
    rows.sort(key=lambda r:(not r["existing"],r["bytes"],r["collection"]))
    return dict(items=rows,skipped=skipped,revision=task["revision"],buffer_m=area.buffer)


def crop(task,root,source,body,job,check=lambda:None):
    """Read the immutable, quality-screened parent. Save a self-contained child."""
    if not isinstance(body,dict) or set(body)!={"revision","buffer_m","collection","reviewed","origin"}:
        raise ValidationError("请选择一个已冻结的本机点集")
    if source.name!=body["origin"] or root.name!=task["id"]:
        raise ValidationError("点集与来源任务不匹配")
    area=_area(task,body)
    job.update(stage="核对原始点集、轨道划分和光斑摘要")
    folder,meta,split=laser.partition(source,body["collection"],body["reviewed"],job.check)
    if not contains(meta,area):
        raise ValidationError("已有点集的投影或取点范围不含完整研究区与缓冲，请缩小缓冲或重新获取")
    from .height_check import inherit_check
    inherit_check(root.parents[1],source.parents[1],folder,meta["source_hash"])
    region=fingerprint(task["region"])
    if source==root and meta["region_hash"]==region and area.buffer==meta["area"]["buffer_m"]:
        check()
        return laser._summary(meta)
    parent=dict(task=meta["task"],collection=meta["id"],region=meta["region_hash"],sha256=meta["sha256"],
                reviewed=split["reviewed"],frozen=split["created"],source=meta["source_hash"])
    if laser_split.comparison_only(split):
        parent["comparison_only"]=True
    key=fingerprint([region,area.buffer,parent,"laser_subset_v1"])[:32]
    target=directory(root,"datasets",True)
    dest=target/key
    if dest.exists():
        prev=document(dest/"frozen.json")
        _,existing,_=laser.partition(root,key,prev.get("reviewed"),job.check)
        if existing.get("parent")!=parent:
            raise ValidationError("本机点集的上游记录不一致，请核对原始获取记录")
        check()
        return laser._summary(existing)
    laser_sources.space(root,meta["bytes"]*2)
    job.update(stage="按新范围逐光斑裁剪，保持原整轨分组")
    with tempfile.TemporaryDirectory(dir=target,prefix="subset-") as tmp:
        work=directory(Path(tmp),"data",True)
        db=work/"spots.db"
        stats=laser_points.subset(folder/"spots.db",db,area,job,meta["stats"]["points"])
        job.update(stage="复核裁剪后的轨号、用途和点数")
        notes=laser._warnings(stats,meta["options"],None)
        notes.insert(0,"按已冻结点集裁剪，逐轨继承原用途。只使用原有合格光斑，不重新查询或调整组别。")
        evidence=document(folder/"sources.json")
        if fingerprint(evidence)!=meta["source_hash"] or digest(folder/"spots.db",job.check)!=meta["sha256"]:
            raise ValidationError("复用期间已有点集发生变化，请重新核验")
        child=dict(meta,id=key,task=task["id"],created=now(),name=laser.KINDS[meta["kind"]]+" · 本地复用",
                   region=task["region"],region_hash=region,area=area.describe(),stats=stats,
                   options=dict(meta["options"],buffer_m=area.buffer,revision=task["revision"]),
                   parent=parent,warnings=notes,bytes=db.stat().st_size,sha256=digest(db,job.check),
                   query=dict(total=1,estimated=meta["stats"]["points"],download=0))
        with closing(laser_points.readonly(db)) as conn:
            conn.set_progress_handler(lambda:int(job.stop.is_set()),100000)
            frozen=laser_split.group(conn,child,split["options"],inherit=split)
        child["orbit_roles"]=fingerprint([r[:2] for r in frozen["groups"]])
        atomic_json(work/"index.json",dict(child,meta_hash=fingerprint(child)))
        atomic_json(work/"sources.json",evidence)
        atomic_json(work/"frozen.json",dict(frozen,created=now()))
        job.check()
        check()
        work.rename(dest)
    return laser._summary(child)


def apply(api,task,root,body,job):
    if not isinstance(body,dict) or not isinstance(body.get("origin"),str):
        raise ValidationError("请指定本机来源任务")
    source_id=api.store.get_task(body["origin"])["id"]
    source=api._root(source_id)
    def current():
        if task["revision"]!=api.store.get_task(task["id"])["revision"]:
            raise ConflictError("裁剪期间研究区版本已变化，请重新核对范围")
        api.store.get_task(source_id)
    if source==root:
        return crop(task,root,source,body,job,current)
    # Never wait in an A→B / B→A lock cycle. Only read already published data.
    try:
        with locked(source/"laser.lock"):
            return crop(task,root,source,body,job,current)
    except BlockingIOError as exc:
        raise ConflictError("来源任务正在处理激光点，请稍后复用") from exc
