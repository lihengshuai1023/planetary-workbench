"""Durable compute queue. Enqueue never authorizes a launch by itself."""
from contextlib import contextmanager
import json
import statistics
import uuid

from . import compute_engine as engine,compute_resources as resources
from .auditstate import fingerprint
from .domain import ConflictError,ValidationError
from .store import now

RUNNING=("starting","running")
PENDING=("ready","linking",*RUNNING)
HELD=("held","paused")
FAILED=("failed","partial","interrupted")
OPEN=(*PENDING,*HELD)
MAX_OPEN=2000

def schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS compute_orders (
        id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id), status TEXT NOT NULL,
        priority INTEGER NOT NULL, token TEXT NOT NULL, meta TEXT NOT NULL, payload TEXT NOT NULL)""")
    db.execute("CREATE INDEX IF NOT EXISTS compute_pending ON compute_orders(status,priority)")
    db.execute("""CREATE TABLE IF NOT EXISTS compute_inputs(
        order_id TEXT NOT NULL REFERENCES compute_orders(id) ON DELETE CASCADE,
        file_id TEXT NOT NULL, PRIMARY KEY(order_id,file_id)) WITHOUT ROWID""")
    db.execute("CREATE TABLE IF NOT EXISTS compute_limits(id INTEGER PRIMARY KEY, settings TEXT NOT NULL)")


def pending(db,tid):
    return db.execute("""SELECT 1 FROM compute_orders WHERE task_id=? AND
                       status IN ('ready','starting','running','linking') LIMIT 1""",(tid,)).fetchone() is not None


def pack(data):
    return json.dumps(data,ensure_ascii=False,allow_nan=False,separators=(",",":"))


def full(row):
    if not row:
        raise ValidationError("此队列项已移除，请刷新")
    job=dict(json.loads(row["meta"]),id=row["id"],task_id=row["task_id"],status=row["status"],priority=row["priority"])
    if "payload" in row.keys():
        job["payload"]=json.loads(row["payload"])
    return job


def meta(job):
    return pack({k:v for k,v in job.items() if k not in ("id","task_id","status","priority","payload")})


def trial_finished(job):
    return (job.get("engine")=="production" and bool(job.get("run_id")) and
            job.get("status") in ("failed","partial") and job["info"].get("trial") is True and
            job["info"].get("steps",0)>0 and job.get("completed")==job["info"]["steps"])


def order_stamp(job):
    # Progress updates must not expire a stop dialog. A replacement claim
    # can reuse the attempt count when paused before launch.
    # A confirmation opened during the last step can arrive while the
    # dispatcher is still validating its automatic successor. A manual
    # "continue" starts a separate confirmation window.
    if job.get("status") in RUNNING or (job.get("status")=="linking" and job.get("automatic_link")):
        return fingerprint([job["id"],(job.get("allocation") or {}).get("ticket")])
    return job.get("updated_at")


def require_current(job,body):
    if "order_stamp" in body and order_stamp(job)!=body["order_stamp"]:
        raise ConflictError("作业状态或计算位置已变化，请刷新队列后重新确认")


def public(job):
    result={k:v for k,v in job.items() if k not in ("payload","allocation","prior_allocation","resume")}
    result["order_stamp"]=order_stamp(job)
    if trial_finished(job):
        result["trial_finished"]=True
    if job.get("allocation") and job["status"]!="ready":
        result["assigned"]=job["allocation"]["resources"]
        if "gpu_index" in job["allocation"]:
            result["gpu_index"]=job["allocation"]["gpu_index"]
        if job["allocation"].get("guard"):
            result["guard"]=job["allocation"]["guard"]
    if job.get("remote"):
        from .node_stream import stamp
        from .node_contract import PROTOCOL
        result["node_review"]=job["remote"].get("protocol")!=PROTOCOL
        result["node_approval"]=stamp([job["id"],job["remote"]])
    if job.get("chain") or job.get("manual_review"):
        result["chain_approval"]=fingerprint([job["id"],job.get("chain"),bool(job.get("manual_review")),
                                              job.get("review_source")])
    return result


def approved(job, token, chain_token=None):
    expected=public(job)
    if expected.get("chain_approval")!=chain_token:
        raise ConflictError("接续步骤或复核设置已变化，请刷新队列，核对后重新启动")
    if expected.get("node_approval")!=token:
        raise ConflictError("计算位置已变化，请刷新并确认本次传输清单")
    if job.get("remote"):
        from .node_contract import PROTOCOL
        if job["remote"].get("protocol")!=PROTOCOL:
            raise ConflictError("节点传输协议已更新，请在「计算位置」重新检查并确认传输范围")


def entry(db,key,with_payload=False):
    if not isinstance(key,str):
        raise ValidationError("请从列表中选择队列项")
    fields="*" if with_payload else "id,task_id,status,priority,meta"
    return full(db.execute("SELECT "+fields+" FROM compute_orders WHERE id=?",(key,)).fetchone())


def save(db,job,**changes):
    job.update(changes,updated_at=now())
    if job["status"]=="held" and job.get("review_source"):
        # A deferred dispatch returns to the original review gate, including
        # when the worker releases its reservation before spawning.
        job["manual_review"]=True
    db.execute("UPDATE compute_orders SET status=?,priority=?,meta=? WHERE id=?",
               (job["status"],job["priority"],meta(job),job["id"]))
    return job


def settings(db,host):
    row=db.execute("SELECT settings FROM compute_limits WHERE id=1").fetchone()
    defaults=resources.defaults(host)
    return defaults|json.loads(row[0]) if row else defaults


def active_jobs(db):
    return [full(row) for row in db.execute("""SELECT id,task_id,status,priority,meta FROM compute_orders
                         WHERE status IN ('running','starting')""")]


def priority(data):
    if type(data) is not int or not 0<=data<=2:
        raise ValidationError("请选择高、普通或低优先级")
    return data


def history(db,info,spec):
    """Bounded local sample. Exclude old, resumed and offloaded work."""
    if not info.get("profile"):
        return None
    times,peaks=[],[]
    for row in db.execute("""SELECT meta FROM compute_orders WHERE status='succeeded'
                             ORDER BY rowid DESC LIMIT 250"""):
        item=json.loads(row[0])
        if (item.get("attempts")!=1 or item.get("remote") or item.get("resume") or
                item.get("info",{}).get("profile")!=info["profile"] or not item.get("elapsed_s")):
            continue
        slot=item.get("allocation") or {}
        actual=slot.get("resources") or {}
        if (actual.get("cpu")!=spec["cpu"] or actual.get("gpu")!=spec["gpu"] or
                ("gpu_index" in spec and slot.get("gpu_index")!=spec["gpu_index"])):
            continue
        times.append(item["elapsed_s"])
        if item.get("peak_mib"):
            peaks.append(item["peak_mib"])
        if len(times)==30:
            break
    if times:
        return dict(count=len(times),elapsed_s=statistics.median(times),min_s=min(times),max_s=max(times),
                    peak_count=len(peaks),peak_mib=sorted(peaks)[(9*len(peaks)-1)//10] if peaks else None,
                    cpu=spec["cpu"],gpu=spec["gpu"],gpu_index=spec.get("gpu_index"))


def create(db,tid,info,payload,spec,level,*,extra=None):
    if db.execute("SELECT count(1) FROM compute_orders WHERE status IN ('ready','held','starting','running','linking','paused')").fetchone()[0]>=MAX_OPEN:
        raise ValidationError("待处理队列已满，先完成或移除部分等待项")
    if db.execute("""SELECT 1 FROM compute_orders WHERE task_id=? AND token=? AND
                     status IN ('ready','held','starting','running','linking','paused')""",(tid,info["token"])).fetchone():
        raise ConflictError("相同版本和参数已在队列中，可直接调整优先级")
    info=dict(info)
    keys=info.pop("_input_keys",())
    raw=pack(payload)
    if len(raw.encode())>8*1024**2:
        raise ValidationError("单项参数过大，请分批检查")
    stamp=now()
    job=dict(id=uuid.uuid4().hex,task_id=tid,engine=info["engine"],status="held",info=info,
             priority=priority(level),resources=resources.reservation(spec,info["minimum"],info.get("auto_gpu")),created_at=stamp,
             updated_at=stamp,message="等待确认调度",run_id=None,completed=0,cores=[],rss_mib=0,peak_mib=0,
             attempts=0,request=None)
    if extra:
        job.update(extra)
    job["estimate"]=history(db,info,job["resources"])
    db.execute("INSERT INTO compute_orders VALUES(?,?,?,?,?,?,?)",
            (job["id"],tid,job["status"],level,info["token"],meta(job),raw))
    db.executemany("INSERT INTO compute_inputs(order_id,file_id) VALUES(?,?)",((job["id"],f) for f in keys))
    return job


def checked(db,job,tid):
    if job["task_id"]!=tid:
        raise ValidationError("只能调整当前任务的队列项")
    return job


class ComputeQueue:
    def __init__(self,service):
        self.svc=service
        self.store=service.store
        self.root=self.store.data_dir
        with self.store.connection() as db:
            schema(db)

    @contextmanager
    def write(self):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    def badge(self,tid):
        with self.store.connection() as db:
            self.store._active_task(db,tid)
            totals={row[0]:row[1] for row in db.execute(
                "SELECT status,count(*) FROM compute_orders WHERE task_id=? GROUP BY status",(tid,))}
        if self.needs_start(totals):
            self.ensure()
        return dict(count=sum(totals.get(s,0) for s in (*PENDING,"held")),active=self.needs_start(totals),
                    attention=sum(totals.get(s,0) for s in ("paused","blocked","stale",*FAILED)))

    def status(self,tid):
        host=resources.capacity(self.root)
        with self.store.connection() as db:
            self.store._active_task(db,tid)
            config=settings(db,host)
            rows=db.execute("""SELECT id,task_id,priority,status,meta FROM compute_orders WHERE task_id=?
               ORDER BY CASE WHEN status IN ('starting','running','linking') THEN 0 WHEN status='ready' THEN 1
                             WHEN status IN ('held','paused') THEN 2 ELSE 3 END,
                   CASE WHEN status IN ('ready','held','paused') THEN priority END DESC,
                   CASE WHEN status IN ('ready','held','paused') THEN rowid ELSE -rowid END
                   LIMIT ?""",(tid,MAX_OPEN+100))
            jobs=[public(full(row)) for row in rows]
            totals={row[0]:row[1] for row in db.execute("SELECT status,count(1) FROM compute_orders GROUP BY status")}
            running=active_jobs(db)
            active=[public(job) for job in running]
        # Show the present admission check separately from the historical
        # failure. No files are opened or jobs resumed by this check.
        for job in jobs:
            if job["status"] in ("paused",*FAILED):
                _,wait,_=resources.assessment(job["resources"],job["info"],host,config,running)
                deficit=resources.disk_deficit(job["resources"],host,config,active)
                job["recovery"]=dict(wait=wait,disk_deficit_mib=deficit,check_disk=bool(
                    (job.get("pressure") or {}).get("shortage",{}).get("disk") or deficit))
        if self.needs_start(totals):
            self.ensure()
        resources.card_status(host,config,running)
        return dict(host=host,config=config,items=jobs,active=active,totals=totals)

    def _preview(self,tid,body,*,reserve):
        fused=isinstance(body,dict) and body.get("fuse_dem") is True
        fields="engine payload"+(" resources priority" if reserve else "")
        if fused:
            fields+=" fuse_dem"+(" fusion_hash" if reserve else "")
        engine.validate_keys(body,fields)
        if fused and body["engine"]!="production":
            raise ValidationError("只有批量 DEM 可接续地形融合")
        host=resources.capacity(self.root)
        info=engine.preview(self.svc,tid,body["engine"],body["payload"],host,reserve=reserve,fuse_dem=fused)
        if not fused:
            return info,host,None
        fusion=info.pop("_fusion")
        token=fingerprint([tid,info["token"],fusion])
        if reserve and body["fusion_hash"]!=token:
            raise ConflictError("融合设置或计算环境已变化，请重新预览批量 DEM 与融合")
        return info,host,dict(hash=token,chain=fusion)

    def quote(self,tid,body):
        info,host,fusion=self._preview(tid,body,reserve=False)
        with self.store.connection() as db:
            cfg=settings(db,host)
            active=active_jobs(db)
            actual,wait,_=resources.assessment(info["minimum"],info,host,cfg,active)
            estimate=history(db,info,actual)
            if estimate and active and not wait and cfg.get("adaptive"):
                _,wait,_=resources.assessment(actual,info,host,cfg,active,estimate)
        resources.card_status(host,cfg,active)
        result=dict(info=info,host=host,config=cfg,wait=wait,available=actual,estimate=estimate)
        if fusion:
            result["fusion"]=fusion
        return result

    def add(self,tid,body):
        info,_,fusion=self._preview(tid,body,reserve=True)
        with self.write() as db:
            if self.store._active_task(db,tid)["revision"]!=info["revision"]:
                raise ConflictError("任务版本有变化，请重新检查")
            # Never leave a plain batch behind if the requested link failed.
            job=create(db,tid,info,body["payload"],body["resources"],body["priority"],
                       extra=dict(chain=fusion["chain"]) if fusion else None)
        return public(job)

    def detail(self,tid,body):
        engine.validate_keys(body,"id")
        with self.store.connection() as db:
            self.store._active_task(db,tid)
            job=checked(db,entry(db,body["id"],True),tid)
        data=dict(job=public(job),settings={k:v for k,v in job["payload"].items() if k not in ("hash","token")})
        if job["status"] in ("paused",*FAILED) and job.get("run_id") and job["engine"]!="command":
            try:
                data["saved_steps"]=engine.saved_steps(self.svc,job)
            except (OSError,KeyError,TypeError,ValueError,ConflictError,ValidationError):
                data["step_warning"]="无法确认原断点，请先打开运行记录核对。"
        return data

    def limits(self,tid,body):
        """Read the machine-wide limits without listing jobs or waking a worker."""
        engine.validate_keys(body,"")
        host=resources.capacity(self.root)
        with self.store.connection() as db:
            self.store._active_task(db,tid)
            return dict(host=host,config=settings(db,host))

    def configure(self,tid,body):
        host=resources.capacity(self.root)
        values=body.copy() if isinstance(body,dict) else body
        guarded=isinstance(values,dict) and "expected" in values
        expected=values.pop("expected") if guarded else None
        config=resources.configure(values,host)
        with self.write() as db:
            self.store._active_task(db,tid)
            # Old clients omit expected. For an editor, compare and replace in the
            # same write transaction, including updates made from another task.
            if guarded and settings(db,host)!=expected:
                raise ConflictError("本机资源设置已变化，请重新读取并核对")
            db.execute("INSERT OR REPLACE INTO compute_limits VALUES (1,?)",(pack(config),))
        self.ensure()
        return config

    def batch(self,tid,body):
        keys="action ids"
        if isinstance(body,dict):
            keys+="".join(" "+name for name in ("nodes","chains","orders") if name in body)
        engine.validate_keys(body,keys)
        nodes=body.get("nodes",{})
        chains=body.get("chains",{})
        orders=body.get("orders",{})
        if not isinstance(nodes,dict) or not isinstance(chains,dict) or not isinstance(orders,dict):
            raise ValidationError("请核对计算位置和接续设置")
        action=body["action"]
        ids=body["ids"]
        if (action not in ("start","hold") or not isinstance(ids,list) or not 1<=len(ids)<=MAX_OPEN
                or not all(isinstance(x,str) for x in ids) or len(set(ids))!=len(ids)):
            raise ValidationError("请选择要调度或暂缓的待运行项目")
        with self.write() as db:
            task=self.store._active_task(db,tid)
            jobs=[checked(db,entry(db,key),tid) for key in ids]
            for job in jobs:
                if "orders" in body:
                    require_current(job,dict(order_stamp=orders.get(job["id"])))
                if job["status"]!=("held" if action=="start" else "ready"):
                    raise ConflictError("部分队列项状态已变化，请刷新后再选择")
                if action=="start":
                    if job.get("manual_review"):
                        raise ConflictError("包含需要复核上游成果的作业，请在队列中逐项确认")
                    approved(job,nodes.get(job["id"]),chains.get(job["id"]))
                    if job["info"]["revision"]!=task["revision"]:
                        raise ConflictError("包含旧任务版本，请移除对应等待项，按当前任务重新检查")
                    save(db,job,status="ready",message="等待分配资源")
                else:
                    save(db,job,status="held",message="已暂缓调度")
        if action=="start":
            self.ensure()
        return dict(changed=len(jobs))

    def update(self,tid,body):
        op=body.get("action") if isinstance(body,dict) else None
        fields="id action resources priority" if op=="edit" else "id action"
        if isinstance(body,dict) and "order_stamp" in body:
            fields+=" order_stamp"
        if op in ("pause","cancel") and "attempt" in body:
            fields+=" attempt"
        if op in ("start","retry") and "node_approval" in body:
            fields+=" node_approval"
        if op in ("start","retry") and "chain_approval" in body:
            fields+=" chain_approval"
        engine.validate_keys(body,fields)
        with self.write() as db:
            task=self.store._active_task(db,tid)
            job=checked(db,entry(db,body["id"]),tid)
            if op in ("cancel","pause") and job.get("successor"):
                raise ConflictError("下一阶段已加入队列。请刷新后点「转到下一步」，在对应作业中核对和操作。")
            require_current(job,body)
            status=job["status"]
            if "attempt" in body and (type(body["attempt"]) is not int or body["attempt"]!=job["attempts"]):
                raise ConflictError("作业已进入新一轮运行，请刷新队列后重新确认")
            if op=="cancel" and status in ("linking","blocked"):
                save(db,job,status="succeeded",message="本阶段已完成，已取消后续接续",request=None)
            elif op=="pause" and status=="linking":
                save(db,job,status="blocked",message="本阶段已完成，后续已暂停。核对成果后可接续。",request=None)
            elif op=="continue" and status=="blocked":
                save(db,job,status="linking",message="重新核对上游成果",request=None,automatic_link=False)
            elif op=="edit" and status in ("ready","held","paused",*FAILED):
                spec=resources.reservation(body["resources"],job["info"]["minimum"],job["info"].get("auto_gpu"))
                save(db,job,priority=priority(body["priority"]),resources=spec,estimate=history(db,job["info"],spec))
            elif op=="remove" and status not in PENDING:
                db.execute("DELETE FROM compute_inputs WHERE order_id=?",(job["id"],))
                db.execute("DELETE FROM compute_orders WHERE id=?",(job["id"],))
                return dict(removed=job["id"])
            elif op=="cancel" and status in (*HELD,"ready"):
                save(db,job,status="cancelled",message="已取消排队，已有运行文件保留")
            elif op=="hold" and status=="ready":
                save(db,job,status="held",message="已暂缓调度")
            elif op in ("pause","cancel") and status in RUNNING:
                if op=="pause" and job["engine"]=="command":
                    raise ValidationError("单条命令可取消，只有影像处理和自定义流程可从检查点继续")
                if job.get("request")=="cancel":
                    raise ConflictError("已在取消本次运行")
                save(db,job,request=op,message="正在等待后台确认操作")
            elif (op=="start" and status=="held") or (op=="retry" and status in ("paused",*FAILED)):
                if trial_finished(job):
                    raise ConflictError("试匹配方法均已执行。请在运行记录中更换试验窗口或方法。")
                approved(job,body.get("node_approval"),body.get("chain_approval"))
                if job["info"]["revision"]!=task["revision"]:
                    raise ConflictError("旧任务版本不能沿用，请重新检查方案")
                if db.execute("""SELECT 1 FROM compute_orders WHERE task_id=? AND token=? AND id!=?
                          AND status IN ('ready','held','starting','running','linking','paused')""",
                          (tid,job["info"]["token"],job["id"])).fetchone():
                    raise ConflictError("相同版本已在队列中，请查看当前记录")
                resumable=bool(job.get("run_id") and job["engine"]!="command")
                save(db,job,status="ready",message="等待分配资源",request=None,resume=resumable,
                     manual_review=False)
            else:
                raise ConflictError("当前状态不支持此操作，请刷新队列")
        if job["status"] in PENDING:
            self.ensure()
        return public(job)

    @staticmethod
    def needs_start(totals):
        return any(totals.get(k) for k in PENDING)

    def ensure(self):
        from .compute_worker import wake
        with self.store.connection() as db:
            if not db.execute("SELECT 1 FROM compute_orders WHERE status IN ('ready','starting','running','linking')").fetchone():
                return
        wake(self.root,self.svc.tool_bins)

    def request(self,tid,action,body):
        if action=="badge":
            engine.validate_keys(body,"")
            return self.badge(tid)
        if action in ("node_check","node_set","node_clear"):
            from .node_client import configure
            return configure(self,tid,action,body)
        if action in ("chain_defaults","chain_check","chain_save","chain_clear"):
            from .compute_chain import configure
            return configure(self,tid,action,body)
        if action not in ("quote","add","limits","configure","batch","update","detail"):
            raise ValidationError("未知队列操作")
        return getattr(self,action)(tid,body)

