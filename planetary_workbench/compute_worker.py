"""Single detached dispatcher per data store. Existing workers own the runs."""
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import traceback
import uuid

from . import compute_queue as cq,compute_engine as engine,compute_resources as resources
from .domain import ConflictError,ValidationError
from .production import locked,ACTIVE
from .store import now


def wake(root,bins):
    """Serialize shutdown and launch so the last acknowledgement is never lost."""
    with locked(root/"dispatch-start.lock",wait=True):
        try:
            with locked(root/"dispatch.lock") as slot:
                log=os.open(root/"dispatch.log",os.O_NOFOLLOW|os.O_CREAT|os.O_APPEND|os.O_WRONLY,0o600)
                try:
                    proc=subprocess.Popen([sys.executable,"-B","-m","planetary_workbench.compute_worker",str(root),
                                           str(slot),json.dumps([str(s) for s in bins])],
                                 cwd=Path(__file__).resolve().parents[1],pass_fds=(slot,),
                                 start_new_session=True,stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT)
                    threading.Thread(target=proc.wait,daemon=True).start()
                finally:
                    os.close(log)
        except BlockingIOError:
            return
        except OSError as exc:
            raise ValidationError("无法启动调度进程，作业仍在队列，请检查存储目录") from exc


class Dispatcher:
    def __init__(self,queue):
        self.q=queue
        self.svc=queue.svc
        self.sent={}
        self.reported={}
        self.watch={}

    def active(self):
        with self.q.store.connection() as db:
            return cq.active_jobs(db)

    def protect(self,host):
        """Pause one consenting local run at a time after sustained low headroom."""
        active=self.active()
        stamp=time.monotonic()
        watch={}
        candidates=[]
        if not any(j.get("request") for j in active):
            for job in active:
                slot=job["allocation"]
                if job["status"]!="running" or job["engine"]!="production" or job.get("remote"):
                    continue
                report=resources.shortage(host,slot.get("guard"))
                sustained={}
                for kind,values in report.items():
                    key=slot["ticket"],kind
                    start,last,count=self.watch.get(key,(stamp,stamp,0))
                    # A long dispatch or transfer gap is not continuous evidence.
                    if stamp-last>3:
                        start,count=stamp,0
                    watch[key]=start,stamp,count+1
                    if stamp-start>=5 and count+1>=3:
                        sustained[kind]=values
                if sustained:
                    candidates.append((job,sustained))
        self.watch=watch
        if not candidates:
            return
        job,report=min(candidates,key=lambda item:(item[0]["priority"],-item[0]["rss_mib"],item[0]["id"]))
        with self.q.write() as db:
            current=cq.entry(db,job["id"])
            if (current["status"]=="running" and not current.get("request") and
                    current["allocation"]["ticket"]==job["allocation"]["ticket"]):
                cq.save(db,current,request="pause",pressure=dict(at=now(),shortage=report),
                        message="资源保护 · "+resources.pressure_text(report)+"。正在请求暂停")
        self.watch.clear()

    def inspect(self,job):
        key=job["id"]
        try:
            status,msg,count,slot=engine.inspect(self.svc,job)
        except (ValueError,KeyError,OSError) as exc:
            # A claim is durably stored before spawn. Never start a second
            # copy when recovery cannot determine the original outcome.
            with self.q.write() as db:
                current=cq.entry(db,key)
                if current["status"] in cq.RUNNING:
                    cq.save(db,current,status="interrupted",message=f"无法核实本次运行，请检查原记录 · {exc}"[:900],
                            request=None,cores=[],rss_mib=0,run_id=None if job["status"]=="starting" else job["run_id"])
            return
        request=job.get("request")
        if status in ACTIVE and request:
            action="正在请求暂停" if request=="pause" else "正在请求取消"
            if self.sent.get(key)!=(request,slot["ticket"]):
                try:
                    engine.stop(self.svc,job,request)
                    self.sent[key]=(request,slot["ticket"])
                except (OSError,KeyError,ValueError) as exc:
                    action="后台尚未确认操作 · "+str(exc)[:300]
            if request=="pause" and self.sent.get(key)==(request,slot["ticket"]):
                action="已请求暂停，等待当前子步骤完成并保存进度" if job["engine"]=="production" else "已请求暂停，正在停止当前命令并保留已完成步骤"
            if job.get("pressure") and request=="pause":
                action="资源保护 · "+action
            msg=(action+" · "+msg if msg else action)[:900]
        running=status in ACTIVE
        rss=resources.memory(slot) if running else 0
        state="running" if running else status
        changed=(state,msg,count,rss)
        if self.reported.get(key)==changed and running:
            return
        with self.q.write() as db:
            current=cq.entry(db,key)
            if current["status"] not in cq.RUNNING:
                return
            if state=="succeeded" and current.get("chain") and not current.get("successor"):
                if not current.get("request"):
                    state,msg="linking","本阶段完成，正在核验上游成果"
                elif current["request"]=="pause":
                    state,msg="blocked","暂停前本阶段已完成。后续尚未启动，可以核对并接续。"
                else:
                    msg="本阶段已完成，已停止后续接续"
            cq.save(db,current,status=state,message=msg,completed=count,rss_mib=rss,
                    peak_mib=max(current["peak_mib"],rss),
                    cores=job["cores"] if running else [],request=current.get("request") if running else None)
        self.reported[key]=changed
        if not running:
            self.reported.pop(key,None)
            self.sent.pop(key,None)

    def admit(self,host):
        with self.q.write() as db:
            config=cq.settings(db,host)
            active=cq.active_jobs(db)
            rows=db.execute("""SELECT id,task_id,status,priority,meta FROM compute_orders WHERE status='ready'
                               ORDER BY priority DESC,rowid ASC""").fetchall()
            denied=set()
            for record in rows:
                job=cq.full(record)
                kind=job["engine"]
                actual,reason,cores=resources.assessment(job["resources"],job["info"],host,config,active)
                if not reason and kind in denied:
                    reason="等待同类作业释放计算通道"
                if not reason and job.get("not_before",0)>time.time():
                    denied.add(kind)
                    continue
                if reason:
                    if job["message"]!=reason:
                        cq.save(db,job,message=reason)
                    continue
                job=cq.entry(db,job["id"],True)
                rid=job["run_id"] if job.get("resume") else uuid.uuid4().hex
                allocation=dict(id=job["id"],run=rid,ticket=uuid.uuid4().hex,cores=cores,
                                resources=actual,shared=job["info"]["shared"])
                if guard:=resources.protection(job,config):
                    allocation["guard"]=guard
                if actual["gpu"]:
                    allocation["gpu_index"]=host["gpu"].get("index","0")
                if job.get("remote"):
                    allocation["remote"]=job["remote"]
                return cq.save(db,job,status="starting",message="核对原方案和输入",allocation=allocation,
                               cores=cores,run_id=rid,started_at=now(),attempts=job["attempts"]+1,not_before=0,pressure=None)

    def launch(self,job):
        try:
            started=engine.launch(self.svc,job)
            if started["id"]!=job["run_id"]:
                raise ValidationError("启动记录与分配的运行号不一致")
        except Exception as exc:
            try:
                engine.inspect(self.svc,job)
            except (ValueError,KeyError,OSError):
                retry=isinstance(exc,ConflictError) and isinstance(exc.__cause__,BlockingIOError)
                status="ready" if retry else "stale" if isinstance(exc,ConflictError) else "failed"
                msg="其他运行占用计算通道，稍后自动再试" if retry else str(exc)[:750]
                with self.q.write() as db:
                    current=cq.entry(db,job["id"])
                    if current.get("request"):
                        status="cancelled" if current["request"]=="cancel" else "held"
                        msg="已停止调度，本轮未启动"
                    cq.save(db,current,status=status,message=msg,cores=[],request=None,
                        attempts=max(0,current["attempts"]-int(retry)),not_before=time.time()+2 if retry else 0,
                        run_id=job["run_id"] if job.get("resume") else None)
                return
        self.inspect(job)

    def tick(self):
        for job in self.active():
            self.inspect(job)
        if not self.pending():
            return False
        from .compute_chain import advance
        with self.q.store.connection() as db:
            ready=[cq.full(r) for r in db.execute("SELECT * FROM compute_orders WHERE status='linking'")]
        for anchor in ready:
            advance(self.q,anchor)
        host=resources.capacity(self.q.root)
        self.protect(host)
        for _ in range(resources.MAX_WORKERS):
            job=self.admit(host)
            if not job:
                break
            self.launch(job)
        return True

    def pending(self):
        with self.q.store.connection() as db:
            return db.execute("SELECT 1 FROM compute_orders WHERE status IN ('starting','running','ready','linking')").fetchone() is not None


def main():
    from .service import WorkbenchService
    root=Path(sys.argv[1])
    slot=int(sys.argv[2])
    if root.resolve()!=root or not os.path.samestat(os.fstat(slot),(root/"dispatch.lock").stat()):
        raise ValidationError("未继承本次任务库的调度锁")
    fcntl.flock(slot,fcntl.LOCK_EX|fcntl.LOCK_NB)
    os.umask(0o077)
    svc=WorkbenchService(root,tuple(json.loads(sys.argv[3])))
    loop=Dispatcher(svc.compute)
    errors=0
    while True:
        try:
            if not loop.tick():
                with locked(root/"dispatch-start.lock",wait=True):
                    if not loop.pending():
                        os.close(slot)
                        return
            errors=0
        except Exception:
            traceback.print_exc()
            errors+=1
            if errors>=3:
                return
        time.sleep(.75 if not errors else 2.)


if __name__=="__main__":
    main()
