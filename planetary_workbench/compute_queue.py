"""Durable compute queue. Enqueue never authorizes a launch by itself."""
from contextlib import contextmanager
import json
import uuid

from . import compute_engine as engine,compute_resources as resources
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


def public(job):
    result={k:v for k,v in job.items() if k not in ("payload","allocation","resume")}
    if job.get("allocation") and job["status"]!="ready":
        result["assigned"]=job["allocation"]["resources"]
        if job["allocation"].get("guard"):
            result["guard"]=job["allocation"]["guard"]
    if job.get("remote"):
        from .node_stream import stamp
        result["node_approval"]=stamp([job["id"],job["remote"]])
    return result


def approved(job, token):
    if public(job).get("node_approval")!=token:
        raise ConflictError("计算位置已变化，请刷新并确认本次传输清单")


def entry(db,key,with_payload=False):
    if not isinstance(key,str):
        raise ValidationError("请从列表中选择队列项")
    fields="*" if with_payload else "id,task_id,status,priority,meta"
    return full(db.execute("SELECT "+fields+" FROM compute_orders WHERE id=?",(key,)).fetchone())


def save(db,job,**changes):
    job.update(changes,updated_at=now())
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
        return dict(count=sum(totals.get(s,0) for s in (*PENDING,"held")),active=self.needs_start(totals))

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
            active=[public(job) for job in active_jobs(db)]
        if self.needs_start(totals):
            self.ensure()
        return dict(host=host,config=config,items=jobs,active=active,totals=totals)

    def quote(self,tid,body):
        engine.validate_keys(body,"engine payload")
        host=resources.capacity(self.root)
        info=engine.preview(self.svc,tid,body["engine"],body["payload"],host)
        with self.store.connection() as db:
            cfg=settings(db,host)
            active=active_jobs(db)
        actual,wait,_=resources.assessment(info["minimum"],info,host,cfg,active)
        return dict(info=info,host=host,config=cfg,wait=wait,available=actual)

    def add(self,tid,body):
        engine.validate_keys(body,"engine payload resources priority")
        info=engine.preview(self.svc,tid,body["engine"],body["payload"],resources.capacity(self.root),reserve=True)
        with self.write() as db:
            if self.store._active_task(db,tid)["revision"]!=info["revision"]:
                raise ConflictError("任务版本有变化，请重新检查")
            job=create(db,tid,info,body["payload"],body["resources"],body["priority"])
        return public(job)

    def detail(self,tid,body):
        engine.validate_keys(body,"id")
        with self.store.connection() as db:
            self.store._active_task(db,tid)
            job=checked(db,entry(db,body["id"],True),tid)
        return dict(job=public(job),settings={k:v for k,v in job["payload"].items() if k not in ("hash","token")})

    def configure(self,tid,body):
        config=resources.configure(body,resources.capacity(self.root))
        with self.write() as db:
            self.store._active_task(db,tid)
            db.execute("INSERT OR REPLACE INTO compute_limits VALUES (1,?)",(pack(config),))
        self.ensure()
        return config

    def batch(self,tid,body):
        engine.validate_keys(body,"action ids nodes" if isinstance(body,dict) and "nodes" in body else "action ids")
        nodes=body.get("nodes",{})
        if not isinstance(nodes,dict):
            raise ValidationError("请核对计算位置")
        action=body["action"]
        ids=body["ids"]
        if (action not in ("start","hold") or not isinstance(ids,list) or not 1<=len(ids)<=MAX_OPEN
                or not all(isinstance(x,str) for x in ids) or len(set(ids))!=len(ids)):
            raise ValidationError("请选择要调度或暂缓的待运行项目")
        with self.write() as db:
            task=self.store._active_task(db,tid)
            jobs=[checked(db,entry(db,key),tid) for key in ids]
            for job in jobs:
                if job["status"]!=("held" if action=="start" else "ready"):
                    raise ConflictError("部分队列项状态已变化，请刷新后再选择")
                if action=="start":
                    approved(job,nodes.get(job["id"]))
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
        if op in ("start","retry") and "node_approval" in body:
            fields+=" node_approval"
        engine.validate_keys(body,fields)
        with self.write() as db:
            task=self.store._active_task(db,tid)
            job=checked(db,entry(db,body["id"]),tid)
            status=job["status"]
            if op=="cancel" and status=="linking":
                save(db,job,status="succeeded",message="本阶段已完成，已取消后续接续",request=None)
            elif op=="continue" and status=="blocked":
                save(db,job,status="linking",message="重新核对上游成果",request=None)
            elif op=="edit" and status in ("ready","held","paused",*FAILED):
                spec=resources.reservation(body["resources"],job["info"]["minimum"],job["info"].get("auto_gpu"))
                save(db,job,priority=priority(body["priority"]),resources=spec)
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
                approved(job,body.get("node_approval"))
                if job["info"]["revision"]!=task["revision"]:
                    raise ConflictError("旧任务版本不能沿用，请重新检查方案")
                if db.execute("""SELECT 1 FROM compute_orders WHERE task_id=? AND token=? AND id!=?
                          AND status IN ('ready','held','starting','running','linking','paused')""",
                          (tid,job["info"]["token"],job["id"])).fetchone():
                    raise ConflictError("相同版本已在队列中，请查看当前记录")
                resumable=bool(job.get("run_id") and job["engine"]!="command")
                save(db,job,status="ready",message="等待分配资源",request=None,resume=resumable)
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
        if action not in ("quote","add","configure","batch","update","detail"):
            raise ValidationError("未知队列操作")
        return getattr(self,action)(tid,body)

