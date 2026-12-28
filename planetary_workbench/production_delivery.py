"""User-confirmed export of local, immutable results to a new portable folder."""
from collections import OrderedDict
import hashlib
import json
import os
import re
from pathlib import Path
import secrets
import stat
import subprocess
from tempfile import TemporaryDirectory
import threading

from . import archive_files as archive,delivery_plan as plans,delivery_present as present
from . import production,result_report as report
from .auditstate import atomic_json, fingerprint
from .dependencies import child_environment
from .domain import ValidationError
from .result_view import check_keys
from .store import now


class Stopped(Exception):
    pass


def verify(book,poll,*,full=True):
    """Always check the producing records, even when a map came from cache."""
    book.verify()
    state=production.read_status(book.path)
    snap=production.snapshot_for(book.path,state)
    if snap!=book.snap or state["completed"]!=book.state["completed"]:
        raise ValidationError("交付前运行记录发生变化，请重新预览")
    if production.invalid_steps(book.path,state,snap)!=book.invalid:
        raise ValidationError("交付来源有变，请重新核对成果")
    if not full:
        return
    stages={s['id']:s for s in snap['steps']}
    for idx,record in enumerate(state["completed"]):
        if record["id"] in book.invalid:
            continue
        poll()
        check=production.inspect_report(book.path,state,stages[record['id']],state["completed"][:idx],full=True,poll=poll)
        if check!=record:
            raise ValidationError("运行报告与成果不一致")


def extra(record,root,poll):
    path=Path(record["source"])
    dest=root/record["file"]
    dest.parent.mkdir(exist_ok=True)
    checksum=hashlib.sha256()
    with archive.directory(path.parent) as parent:
        fd=os.open(path.name,archive.READ_FLAGS,dir_fd=parent)
        with os.fdopen(fd,"rb") as src,dest.open("xb") as out:
            st=os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or archive.attrs(st)!=record["attrs"] or st.st_size!=record["size"]:
                raise ValidationError("输入附件已变化")
            while chunk:=src.read(4*1024**2):
                poll()
                checksum.update(chunk)
                out.write(chunk)
            if archive.attrs(os.fstat(fd))!=record["attrs"] or checksum.hexdigest()!=record["sha256"]:
                raise ValidationError("附件复核失败，请重新核实输入")
    return {k:v for k,v in record.items() if k not in ("attrs","source")}


def sync(path):
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def manifest(folder,doc,poll,stamps=None):
    registered={a["file"] for a in doc["files"]}
    if len(registered)!=len(doc["files"]):
        raise ValidationError("交付图层文件名重复，请重新检查")
    attachments={}
    digests=set()
    roles={role for role,_ in plans.ATTACHMENTS.values()}
    for item in doc["inputs_included"]:
        name=item["file"]
        if (name in registered or not name.startswith("inputs/") or item.get("role") not in roles
                or item["sha256"] in digests or not item.get("run") or not item.get("id")
                or type(item.get("size"))!=int or item["size"]<=0):
            raise ValidationError("交付附件重复或来源、类型、文件大小不完整，请重新检查")
        registered.add(name)
        attachments[name]=item
        digests.add(item["sha256"])
    registered.update(("report.json","report.html","quality/overview.png"))
    # Recompute the set from the report, independently of files found on disk.
    registered.update(present.csv_report(None,doc))
    if doc["output"]["gpkg"]:
        registered.add("quality/quality.gpkg")
    if doc["output"]["qgis"]:
        registered.add("Moon.qgz")
    if doc["output"]["pdf"]:
        registered.add("report.pdf")
    if doc["issues"]:
        registered.update(("quality/gaps.csv","quality/issues.png"))
        if doc["issues"].get("review"):
            registered.add("quality/review-sites.csv")
    dirs=[folder]
    entries=[]
    for path in sorted(folder.rglob("*")):
        poll()
        name=str(path.relative_to(folder))
        if path.is_symlink():
            raise ValidationError("临时交付目录中有意外链接")
        if path.is_dir():
            dirs.append(path)
            continue
        if not path.is_file() or name not in registered:
            raise ValidationError("交付期间发现未登记文件，已停止 · "+name)
        registered.remove(name)
        before=archive.attrs(path.stat())
        if not before[2]:
            raise ValidationError("导出文件为空 · "+name)
        checksum=production.digest(path,poll)
        if archive.attrs(path.stat())!=before:
            raise ValidationError("交付期间文件有变")
        item=attachments.get(name)
        if item and (item["sha256"]!=checksum or item["size"]!=before[2]):
            raise ValidationError("附件副本大小或摘要与来源不符")
        if stamps is not None:
            stamps[name]=before
        sync(path)
        entries.append(dict(file=name,bytes=before[2],sha256=checksum))
    if registered:
        raise ValidationError("交付缺少文件 · "+"、".join(sorted(registered)[:5]))
    path=folder/"manifest.json"
    atomic_json(path,dict(schema="lunar-delivery/1",run=doc["primary"]["run"],created_at=now(),files=entries))
    entries.append(dict(file=path.name,bytes=path.stat().st_size,sha256=production.digest(path,poll)))
    sums=folder/"SHA256SUMS"
    sums.write_text("".join(f"{item['sha256']}  {item['file']}\n" for item in entries),"utf8")
    sync(sums)
    if stamps is not None:
        for special in (path,sums):
            stamps[special.name]=archive.attrs(special.stat())
    for path in reversed(dirs):
        sync(path)
    return len(entries)+1,sum(a["bytes"] for a in entries)+sums.stat().st_size


def output_current(folder,stamps,count,total):
    """Compare attributes of known files only, without rehashing large rasters."""
    if not stamps or len(stamps)!=count or sum(a[2] for a in stamps.values())!=total:
        return False
    groups={}
    for name,expected in stamps.items():
        path=Path(name)
        groups.setdefault(path.parent,[]).append((path.name,expected))
    try:
        for parent,items in groups.items():
            with archive.directory(folder/parent) as fd:
                for name,expected in items:
                    info=archive.regular_stat(fd,name)
                    if info is None or archive.attrs(info)!=expected:
                        return False
    except (OSError,ValidationError):
        return False
    return True


def child(script,base,env,cmd,poll,update,begin,end):
    location=Path(__file__).with_name(script)
    log=base/(location.stem+".log")
    env.update(HOME=str(base),TMPDIR=str(base),GDAL_PAM_ENABLED="NO",PROJ_NETWORK="OFF",
               GDAL_NUM_THREADS="1",GDAL_CACHEMAX="160",OPENBLAS_NUM_THREADS="1",OMP_NUM_THREADS="1")
    error=""
    with log.open("wb") as output,log.open("rb") as reader:
        proc=subprocess.Popen([str(cmd),"-I","-B",str(location)],cwd=base,stdin=subprocess.DEVNULL,
                              stdout=output,stderr=subprocess.DEVNULL,env=env)
        waiting=b""
        try:
            while True:
                poll()
                try:
                    proc.wait(timeout=.20)
                except subprocess.TimeoutExpired:
                    pass
                finished=proc.returncode is not None
                chunks=(waiting+reader.read()).split(b"\n")
                waiting=chunks.pop()
                for line in chunks:
                    if not line.startswith(b"{"):
                        continue
                    message=json.loads(line)
                    if "error" in message:
                        error=message["error"]
                    elif "text" in message:
                        update(begin+(end-begin)*message["done"]/message["total"],message["text"])
                if finished:
                    break
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=2.)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
    if proc.returncode:
        hint="QGIS 工程检查失败，可先取消 QGIS 工程" if script.endswith("qgis.py") else "栅格回读失败，请核对 GDAL、SciPy 及磁盘空间"
        raise ValidationError(hint+(" · "+error if error else ""))


def paired_products(records,run,key):
    """Only switch between two final layers from the selected run."""
    roles={"dem/product":"DEM","mosaic/product":"DOM"}
    if key not in roles:
        return {}
    picked={name:roles[rec["id"]] for name,rec in records.items()
            if rec["run"]==run and rec["id"] in roles}
    return picked if len(picked)==2 and set(picked.values())=={"DEM","DOM"} else {}


def assemble(plan,base,poll,update):
    package=base/"product"
    package.mkdir(mode=0o700)
    books=plan.books
    for i,b in enumerate(books):
        update(2+16*i/len(books),"核验生产步骤与原始摘要 · "+b.rid[:8])
        verify(b,poll)
    if plan.series:
        update(18,"核验对照版本与权重摘要")
        plan.series.verify(poll,already_checked={b.rid for b in books})
    poll()
    update(18,"核对原格与坐标")
    atomic_json(base/"request.json",plan.request())
    env=child_environment(plan.prefix)
    env.update(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR")
    child("delivery_worker.py",base,env,Path(plan.prefix)/"bin"/"python",poll,update,18,70)
    quality=production.document(base/"proof.json")
    focus=None
    items=[]
    layers={}
    for name,proof in quality["rasters"].items():
        record=plan.records.get(name)
        if record is None:
            title={"quality/labels.tif":"缺口编号","quality/bits.tif":"问题位标记"}[name]
            record=dict(file=name,id=name,title=title,type="category",bands=1,unit="code",run=books[0].rid)
        rec=dict(record,proof=proof)
        items.append(rec)
        primary=rec["run"]==books[0].rid and rec["id"]==plan.key
        limits=quality["map"]["range"] if primary else plan.maps.get(name,{}).get("layer",{}).get("range")
        if not limits or None in limits or limits[0]>=limits[1]:
            limits=None
        if primary:
            focus=rec
        layers[name]=dict(title=rec["title"]+" · "+rec["run"][:8],primary=primary,range=limits,
                          samples=proof.pop("samples",None))
    if plan.opts["format"]!="none" and not focus:
        raise ValidationError("缺少主产品交付记录")
    if set(plan.records)-set(quality["rasters"]):
        raise ValidationError("部分勾选图层未回读")
    qgis=None
    if plan.opts["qgis"]:
        update(71,"移动至临时中文路径，重开 QGIS 工程并核对各层")
        products=paired_products(plan.records,books[0].rid,plan.key)
        atomic_json(base/"qgis.json",dict(items=layers,vectors=quality["vectors"],
                                          products=products,run=books[0].rid))
        env=dict(PATH="/usr/bin:/bin",LANG="C.UTF-8",QT_QPA_PLATFORM="offscreen",QGIS_DISABLE_MESSAGE_HOOKS="1",
            QGIS_CUSTOM_CONFIG_PATH=str(base/"qgis-data"),XDG_CONFIG_HOME=str(base/"configuration"),
            XDG_CACHE_HOME=str(base/"cache"),XDG_DATA_HOME=str(base/"data"))
        child("delivery_qgis.py",base,env,plans.QGIS_PYTHON,poll,update,71,78)
        qgis=production.document(base/"qgis-proof.json")
    assets=[]
    for i,item in enumerate(plan.assets):
        update(79+8*i/len(plan.assets),"复制并独立核验附件 · "+item["file"])
        assets.append(extra(item,package,poll))
    update(87,"生成可离线查看的质检报告和明细")
    doc=report.make(books,plan.key,plan.opts,items,quality,assets)
    if plan.series:
        doc["comparison"]=plan.series.report(quality["series"])
    if plan.planar:
        doc["planar"]=plan.planar
        doc["status"]["planar"]=plan.planar["evidence"]
    doc["proof"]=dict(qgis=qgis,vectors=quality["vectors"],gdal=quality["gdal"])
    poll()
    present.write(package,doc,plan.opts["pdf"])
    update(91,"复读文件与清单，核对父版")
    stamps={}
    count,total=manifest(package,doc,poll,stamps)
    for b in books:
        poll()
        verify(b,poll,full=False)
    if plan.series:
        plan.series.verify(poll)
    if not output_current(package,stamps,count,total):
        raise ValidationError("交付目录在核验后发生变化，已停止保存。请重新检查")
    return dict(count=count,bytes=total,assets=len(assets),asset_bytes=sum(r["size"] for r in assets),stamps=stamps,
                proof=doc["proof"],status_flags=doc["status"],facts=present.facts(doc))


# Only a finished batch survives a restart. Keep it with the run so a deleted
# or copied task cannot revive another task's batch or grant attachment consent.
RECEIPT = "last-delivery.json"


def _save_receipt(run, data, stamps):
    body = dict(schema=1, task_id=run.parent.name, receipt=data, stamps=stamps)
    atomic_json(run / RECEIPT, {**body, "digest": fingerprint(body)})


def _checked_status(data, stamps):
    if data["status"]=="succeeded" and not output_current(
            Path(data["path"]),stamps,data["count"],data["bytes"]):
        return dict(data,status="stale",activity="原批次已完成。交付目录不可读、文件缺失或属性已变，请核对原目录或重新导出。")
    return data


def _last_receipt(production_jobs, tid, rid):
    run = production_jobs._run(tid,rid)
    path = run / RECEIPT
    try:
        try:
            path.lstat()
        except FileNotFoundError:
            return {"status":"none"}
        saved = production.document(path)
        digest = saved.pop("digest")
        data, stamps = saved["receipt"], saved["stamps"]
        opts = data["choices"]
        if (saved["schema"]!=1 or saved["task_id"]!=tid or data["run"]!=rid or "task_id" in data
                or digest!=fingerprint(saved) or data["status"]!="succeeded"
                or not re.fullmatch("[a-f0-9]{32}",data["id"])
                or not re.fullmatch("[a-f0-9]{64}",data["plan_hash"])
                or not opts["groups"] or opts["groups"][0]["run"]!=rid
                or opts["groups"][0]["version"]!=opts["version"]
                or not isinstance(opts["options"],dict) or opts["options"].get("extras_ack") is not False
                or data["cancellable"] is not False or data["percent"]!=100
                or not isinstance(stamps,dict) or not {"manifest.json","SHA256SUMS","report.json"}<=stamps.keys()):
            raise ValueError
        parent = Path(archive.target_path(opts["directory"]))
        expected = parent / f"Moon-{rid[:8]}-{data['id'][:8]}"
        if data["path"]!=str(expected) or parent.is_relative_to(production_jobs.store.data_dir):
            raise ValueError
        for name, attrs in stamps.items():
            if (not re.fullmatch(r"[a-zA-Z0-9_.-]+(?:/[a-zA-Z0-9_.-]+)*",name)
                    or ".." in name.split("/") or str(Path(name))!=name
                    or not isinstance(attrs,list) or len(attrs)!=5 or not all(type(n) is int for n in attrs)):
                raise ValueError
        return _checked_status(data,stamps)
    except (OSError,ValueError,KeyError,AttributeError,IndexError,TypeError,RecursionError):
        # A damaged old receipt must not prevent a fresh user-confirmed export.
        return {"status":"none","history_unavailable":True}


class Job:
    def __init__(self,plan):
        self.plan=plan
        self.guard=threading.Lock()
        self.stop=threading.Event()
        self.stamps={}
        self.key=secrets.token_hex(16)
        self.data=dict(id=self.key,run=plan.books[0].rid,plan_hash=plan.sign,status="running",percent=0,
                       activity="准备本地交付目录",created_at=now(),cancellable=True,choices=plan.choices)
        self.thread=threading.Thread(target=self.run,name="local-delivery",daemon=True)

    def status(self,*,recheck=False):
        with self.guard:
            data=dict(self.data)
        return _checked_status(data,self.stamps) if recheck else data

    def cancel(self):
        with self.guard:
            if self.data["cancellable"]:
                self.stop.set()
                self.data.update(activity="正在停止并清理临时副本",cancellable=False)
            return dict(self.data)

    def finish(self,status,text,**extra):
        with self.guard:
            self.data.update(status=status,activity=text,cancellable=False,finished_at=now(),**extra)

    def poll(self):
        if self.stop.is_set():
            raise Stopped()

    def update(self,percent,text):
        self.poll()
        with self.guard:
            self.data.update(percent=round(percent),activity=text)

    def run(self):
        try:
            q=self.plan
            parent=q.directory
            target=f"Moon-{q.books[0].rid[:8]}-{self.key[:8]}"
            with production.locked(q.books[0].path.parents[1]/"delivery.lock"),archive.directory(parent) as fd:
                if archive.identity(os.fstat(fd))!=q.identity:
                    raise ValidationError("目标磁盘或目录有变，请重新检查")
                archive.free_space(fd,q.description["peak_bytes"])
                with TemporaryDirectory(prefix=".lunar-delivery-",dir=parent) as tmp:
                    base=Path(tmp)
                    result=assemble(q,base,self.poll,self.update)
                    self.stamps=result.pop("stamps")
                    with archive.directory(parent) as current:
                        if not os.path.samestat(os.fstat(fd),os.fstat(current)):
                            raise ValidationError("交付目录已变化，请重新选择")
                    with self.guard:
                        self.poll()
                        self.data.update(cancellable=False,activity="核验通过，正在保存",percent=99)
                    archive.rename_new(fd,base.name+"/product",target)
                    os.fsync(fd)
                # Publish the receipt under the same delivery lock, after the
                # folder is durable. A history write failure cannot undo it.
                finished = dict(self.data,status="succeeded",activity="已保存并核对，可离线查看",
                                finished_at=now(),path=str(parent/target),percent=100,**result)
                try:
                    _save_receipt(q.books[0].path,finished,self.stamps)
                except (OSError,ValueError,TypeError):
                    finished["history_unavailable"]=True
                with self.guard:
                    self.data=finished
        except Stopped:
            self.finish("cancelled","已取消，原运行未改变")
        except BlockingIOError:
            self.finish("failed","另一项交付或任务管理正在进行，请完成后重试")
        except (ValidationError,KeyError,ValueError,RuntimeError,OSError,ImportError) as exc:
            self.finish("failed",str(exc)[:450] or "未能完成交付，请检查磁盘与依赖")
        except Exception:
            import logging
            logging.exception("Local delivery failed")
            self.finish("failed","交付组件出现异常，请检查本地日志。原运行未更改")
        finally:
            self.plan=None


class Delivery:
    def __init__(self,views):
        self.views=views
        self.jobs=OrderedDict()
        self.lock=threading.Lock()

    def close(self):
        with self.lock:
            jobs=list(self.jobs.values())
            for job in jobs:
                job.cancel()
        for job in jobs:
            job.thread.join(timeout=5)

    def request(self,tid,rid,action,data):
        if action=="setup":
            check_keys(data,("version","layer"))
            return plans.setup(self.views,plans.current_book(self.views,tid,rid,data["version"]),data["layer"])
        if action=="plan":
            return plans.Plan(self.views,tid,rid,data).description
        if action=="start":
            check_keys(data,("hash","plan"))
            plan=plans.Plan(self.views,tid,rid,data["plan"])
            if plan.sign!=data["hash"]:
                raise ValidationError("选项、输出目录或来源已变化，请重新检查")
            with self.lock:
                if any(v.status()["status"]=="running" for v in self.jobs.values()):
                    raise ValidationError("已有交付正在进行，请稍后再试")
                job=Job(plan)
                try:
                    job.thread.start()
                except (RuntimeError,OSError) as exc:
                    raise ValidationError("无法启动成果交付，请稍后重试") from exc
                self.jobs[tid,rid]=job
                self.jobs.move_to_end((tid,rid))
                while len(self.jobs)>12:
                    self.jobs.popitem(last=False)
                return dict(job.status(),task_id=tid)
        if action in ("status","cancel"):
            check_keys(data,("id",) if action=="cancel" else ())
            self.views.production.store.get_task(tid)
            with self.lock:
                job=self.jobs.get((tid,rid))
                if action=="cancel":
                    if not job or data.get("id")!=job.key:
                        raise ValidationError("交付批次已变更，请刷新")
                    job.cancel()
            # A removable export disk can be slow. Never hold the task queue
            # lock while reviewing a previous export.
            receipt=job.status() if job else None
            if not receipt or (action=="status" and receipt["status"]=="succeeded" and not receipt.get("history_unavailable")):
                # Another local window may have published a newer batch.
                receipt=_last_receipt(self.views.production,tid,rid)
            elif receipt["status"]=="succeeded":
                receipt=_checked_status(receipt,job.stamps)
            with self.lock:
                if job is not self.jobs.get((tid,rid)):
                    raise ValidationError("交付批次已变更，请重新查询")
            return receipt if receipt["status"]=="none" else dict(receipt,task_id=tid)
        raise ValidationError("未知交付操作")
