"""独立进程中的轻量文件审计；没有任意命令或科学处理启动接口。"""

import json
import os
import signal
import shutil
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

from .domain import ValidationError
from .store import now

ACTIVE=("queued","running")


def process_identity(pid):
    try:
        # /proc/stat 中 comm 可包含空格和括号；从最后一个右括号之后取字段。
        text=Path(f"/proc/{int(pid)}/stat").read_text()
        fields=text[text.rfind(")")+2:].split()
        if fields[0]=="Z":
            return None
        return fields[19]  # starttime: 原始 stat 字段 22
    except (OSError,ValueError,IndexError,TypeError):
        return None


def is_our_worker(row):
    if not row["pid"] or not row["process_start"] or process_identity(row["pid"])!=row["process_start"]:
        return False
    try:
        args=Path(f"/proc/{row['pid']}/cmdline").read_bytes().split(b"\x00")
        return b"planetary_workbench.worker" in args and row["id"].encode() in args and os.getpgid(row["pid"])==row["pid"]
    except OSError:
        return False


def snapshot_for(task, products):
    from .filechecks import checked_raster_version
    return {"target":"input_file_audit","task":task,
            "inputs":[{"id":p["id"],"path":p["path"],"size":p["size"],"mtime_ns":p["mtime_ns"],
                       "metadata_signature":p.get("metadata_signature"),
                       **({"raster_version":version} if (version:=checked_raster_version(p)) is not None else {})}
                      for p in products if p["selected"]],
            "scope":"文件及伴随元数据属性一致性审计；不读取影像像元或计算全文件校验，不代表相机、科学质量或文件内容已验证。"}


def equivalent_snapshot(frozen,current):
    def normalized(snapshot):
        task=snapshot['task']
        return snapshot|{'task':{key:value for key,value in task.items() if key!='reference_dem' or value is not None}}
    # schema 5 的新增空参考地形不使旧的未绑定任务失效；原快照/摘要保持原样。
    return normalized(frozen)==normalized(current)


class JobManager:
    def __init__(self,store,catalog):
        self.store=store;self.catalog=catalog

    def reconcile(self):
        """不采信旧 PID 或 running 标记。失去 worker 的活动记录标记中断。"""
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            rows=db.execute("SELECT * FROM runs WHERE status IN ('queued','running')").fetchall()
            for row in rows:
                age=time.time()-datetime.fromisoformat(row["created_at"]).timestamp()
                if row["status"]=="queued" and not row["pid"] and age<10:
                    continue  # 父进程正在启动子进程，不能把合法的启动窗口误判为崩溃。
                if not is_our_worker(row):
                    db.execute("UPDATE runs SET status='interrupted',ended_at=?,error=? WHERE id=?",
                        (now(),"未找到身份匹配的后台进程；运行中断，不自动重跑",row["id"]))

    def start(self,task_id,resume_from=None):
        task=self.store.get_task(task_id);products=self.catalog.references(task_id)
        snapshot=snapshot_for(task,products)
        if not snapshot["inputs"]:
            raise ValidationError("请先导入并选择需要审计的输入文件")
        if shutil.disk_usage(self.store.data_dir).free<8*1024**2:
            raise ValidationError("工作台磁盘剩余不足 8 MiB，无法安全写入审计记录")
        self.reconcile()
        if resume_from is not None:
            if not isinstance(resume_from,str):raise ValidationError("无效的恢复来源")
            original=self.get(task_id,resume_from)
            if original["status"] not in ("failed","cancelled","interrupted"):
                raise ValidationError("只能恢复已失败、已取消或已中断的审计")
            if not original["configuration_current"]:
                raise ValidationError("配置或输入索引已变化，请按当前配置发起新的审计")
            snapshot=original["snapshot"]
        run_id=str(uuid.uuid4());directory=self.store.data_dir/"runs"/run_id
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM runs WHERE status IN ('queued','running')").fetchone():
                raise ValidationError("已有后台审计在运行；本版限制同时运行一个任务")
            directory.mkdir(parents=True)
            db.execute("INSERT INTO runs(id,task_id,snapshot,status,created_at,resumed_from,total_count) VALUES (?,?,?,?,?,?,?)",
                       (run_id,task_id,json.dumps(snapshot,ensure_ascii=False),"queued",now(),resume_from,len(snapshot["inputs"])))
        try:
            (directory/"manifest.json").write_text(json.dumps(snapshot,ensure_ascii=False,indent=2)+"\n")
            with (directory/"worker.log").open("ab") as log:
                process=subprocess.Popen([sys.executable,"-m","planetary_workbench.worker",
                    "--data-dir",str(self.store.data_dir),"--run-id",run_id],
                    cwd=Path(__file__).resolve().parents[1],stdin=subprocess.DEVNULL,
                    stdout=log,stderr=subprocess.STDOUT,start_new_session=True,close_fds=True)
            with self.store.connection() as db:
                db.execute("UPDATE runs SET pid=?,process_start=? WHERE id=? AND status='queued'",
                           (process.pid,process_identity(process.pid),run_id))
            # 窗口关闭后 worker 继续；父进程在仍运行时回收子进程，避免僵尸。
            threading.Thread(target=process.wait,daemon=True,name=f"reap-{run_id[:8]}").start()
        except OSError as exc:
            with self.store.connection() as db:
                db.execute("UPDATE runs SET status='failed',ended_at=?,error=? WHERE id=?",(now(),str(exc),run_id))
        return self.get(task_id,run_id)

    def get(self,task_id,run_id):
        with self.store.connection() as db:
            row=db.execute("SELECT * FROM runs WHERE task_id=? AND id=?",(task_id,run_id)).fetchone()
        if row is None:
            raise KeyError("运行记录不存在")
        item=dict(row);item["snapshot"]=json.loads(item["snapshot"])
        item["report"]=json.loads(item["report"]) if item["report"] else None
        item["quality_status"]="not_evaluated"
        current=snapshot_for(self.store.get_task(task_id),self.catalog.references(task_id))
        item["configuration_current"]=equivalent_snapshot(item["snapshot"],current)
        item["output_valid"]=None
        item["output_error"]=None
        if item["status"] in ("completed","failed","cancelled") and item["report"]:
            try:
                path=self.store.data_dir/"runs"/run_id/"report.json"
                if path.stat().st_size>=4*1024**2:
                    item["output_error"]="报告超过当前 4 MiB 完整性检查上限，尚未验证"
                else:
                    item["output_valid"]=json.loads(path.read_bytes())==item["report"]
                    if not item["output_valid"]:item["output_error"]="报告文件内容与数据库记录不一致"
            except (OSError,ValueError):
                item["output_valid"]=False
                item["output_error"]="报告文件缺失、不可访问或 JSON 无效"
        return item

    def list(self,task_id):
        self.store.get_task(task_id);self.reconcile()
        with self.store.connection() as db:
            rows=db.execute("SELECT * FROM runs WHERE task_id=? ORDER BY created_at DESC LIMIT 50",(task_id,)).fetchall()
        current=snapshot_for(self.store.get_task(task_id),self.catalog.references(task_id))
        result=[]
        for row in rows:
            item=dict(row);frozen=json.loads(item.pop("snapshot"));report=json.loads(item.pop("report")) if item["report"] else None
            item["configuration_current"]=equivalent_snapshot(frozen,current)
            item["quality_status"]="not_evaluated"
            item["progress"]={"checked":report["checked"],"total":report["total"]} if report else {"checked":item["checked_count"],"total":item["total_count"]}
            result.append(item)
        return result

    def cancel(self,task_id,run_id):
        self.get(task_id,run_id)
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row=db.execute("SELECT * FROM runs WHERE task_id=? AND id=?",(task_id,run_id)).fetchone()
            if row["status"] not in ACTIVE:
                return {"message":"任务已经结束，无需取消"}
            db.execute("UPDATE runs SET cancel_requested=1 WHERE id=?",(run_id,))
            # worker 在每个文件之间检查取消标记。仅给身份匹配的本程序进程组发信号。
            if row["status"]=="running" and is_our_worker(row):
                try:os.killpg(row["pid"],signal.SIGTERM)
                except ProcessLookupError:pass
        return {"message":"取消已请求；后台将保存状态与日志"}

    def log(self,task_id,run_id):
        self.get(task_id,run_id)
        path=self.store.data_dir/"runs"/run_id/"worker.log"
        if not path.is_file():return {"text":"日志尚未创建"}
        with path.open("rb") as f:
            f.seek(max(0,path.stat().st_size-32768))
            text=f.read(32768).decode("utf-8",errors="replace")
        return {"text":text,"note":"最多显示末尾 32 KiB"}
