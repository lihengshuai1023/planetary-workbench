"""User-confirmed export of local, immutable results to a new portable folder."""
from collections import OrderedDict
import hashlib
import json
import os
from pathlib import Path
import secrets
import stat
import subprocess
from tempfile import TemporaryDirectory
import threading

from . import archive_files as archive,delivery_plan as plans,delivery_present as present
from . import production,result_report as report
from .auditstate import atomic_json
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
            if not stat.S_ISREG(st.st_mode) or archive.attrs(st)!=record["attrs"]:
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


def manifest(folder,doc,poll):
    registered={a["file"] for a in doc["files"]}
    registered.update(a["file"] for a in doc["inputs_included"])
    registered.update(("report.json","report.html","layers.csv","coverage.csv","quality/overview.png"))
    if doc["output"]["gpkg"]:
        registered.add("quality/quality.gpkg")
    if doc["output"]["qgis"]:
        registered.add("Moon.qgz")
    if doc["output"]["pdf"]:
        registered.add("report.pdf")
    if doc["issues"]:
        registered.update(("quality/gaps.csv","quality/reasons.csv","quality/issues.png"))
        if doc["issues"].get("review"):
            registered.add("quality/review-sites.csv")
    if doc.get("planar"):
        registered.add("planar.csv")
        if doc["planar"].get("rows"):
            registered.add("quality/planar-points.csv")
    for run in doc["executions"]:
        if any(step["results"].get("display",{}).get("refinement") for step in run["history"]):
            registered.add("seams.csv")
        if review:=run.get("selection_evidence"):
            registered.add("selection.csv")
            if "original_count" not in review and review["pairs"]:
                registered.add("pair-estimates.csv")
    if any(s["mode"]=="height_check" for s in doc["executions"]):
        registered.add("height.csv")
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
        for item in doc["inputs_included"]:
            if item["file"]==name and item["sha256"]!=checksum:
                raise ValidationError("附件副本摘要与来源不符")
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
    for path in reversed(dirs):
        sync(path)
    return len(entries)+1,sum(a["bytes"] for a in entries)+sums.stat().st_size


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


def assemble(plan,base,poll,update):
    package=base/"product"
    package.mkdir(mode=0o700)
    books=plan.books
    for i,b in enumerate(books):
        update(2+16*i/len(books),"核验生产步骤与原始摘要 · "+b.rid[:8])
        verify(b,poll)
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
        layers[name]=dict(title=rec["title"]+" · "+rec["run"][:8],primary=primary,range=limits)
    if plan.opts["format"]!="none" and not focus:
        raise ValidationError("缺少主产品交付记录")
    if set(plan.records)-set(quality["rasters"]):
        raise ValidationError("部分勾选图层未回读")
    qgis=None
    if plan.opts["qgis"]:
        update(71,"移动至临时中文路径，重开 QGIS 工程并核对各层")
        atomic_json(base/"qgis.json",dict(items=layers,vectors=quality["vectors"]))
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
    if plan.planar:
        doc["planar"]=plan.planar
        doc["status"]["planar"]=plan.planar["evidence"]
    doc["proof"]=dict(qgis=qgis,vectors=quality["vectors"],gdal=quality["gdal"])
    poll()
    present.write(package,doc,plan.opts["pdf"])
    update(91,"复读文件与清单，核对父版")
    count,total=manifest(package,doc,poll)
    for b in books:
        poll()
        verify(b,poll,full=False)
    return dict(count=count,bytes=total,proof=doc["proof"],status_flags=doc["status"],facts=present.facts(doc))


class Job:
    def __init__(self,plan):
        self.plan=plan
        self.guard=threading.Lock()
        self.stop=threading.Event()
        self.key=secrets.token_hex(16)
        self.data=dict(id=self.key,run=plan.books[0].rid,status="running",percent=0,
                       activity="准备本地交付目录",created_at=now(),cancellable=True,choices=plan.choices)
        self.thread=threading.Thread(target=self.run,name="local-delivery",daemon=True)

    def status(self):
        with self.guard:
            return dict(self.data)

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
                    with archive.directory(parent) as current:
                        if not os.path.samestat(os.fstat(fd),os.fstat(current)):
                            raise ValidationError("交付目录已变化，请重新选择")
                    with self.guard:
                        self.poll()
                        self.data.update(cancellable=False,activity="核验通过，正在保存",percent=99)
                    archive.rename_new(fd,base.name+"/product",target)
                    os.fsync(fd)
            self.finish("succeeded","已保存并核对，可离线查看",path=str(parent/target),percent=100,**result)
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
            return plans.setup(self.views,self.views.books.get(tid,rid,data["version"]),data["layer"])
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
                self.jobs[tid,rid]=job
                self.jobs.move_to_end((tid,rid))
                while len(self.jobs)>12:
                    self.jobs.popitem(last=False)
                job.thread.start()
                return job.status()
        if action in ("status","cancel"):
            check_keys(data,("id",) if action=="cancel" else ())
            self.views.production.store.get_task(tid)
            with self.lock:
                job=self.jobs.get((tid,rid))
                if job and action=="status":
                    return job.status()
                if job and data.get("id")==job.key:
                    return job.cancel()
                if action=="status":
                    return {"status":"none"}
                raise ValidationError("交付批次已变更，请刷新")
        raise ValidationError("未知交付操作")
