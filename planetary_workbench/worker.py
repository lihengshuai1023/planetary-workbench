"""文件属性审计的独立进程；检查点仅用于此轻量任务。"""

import argparse
import fcntl
import json
import os
import signal
import time

from .auditstate import atomic_json,fingerprint,read_checkpoint
from .filechecks import inspect_reference
from .jobs import process_identity
from .store import TaskStore,now


def execute(store,run_id):
    try:os.nice(10)
    except OSError:pass
    cancelled=False
    def request_cancel(*_):
        nonlocal cancelled
        cancelled=True
    signal.signal(signal.SIGTERM,request_cancel);signal.signal(signal.SIGINT,request_cancel)
    directory=store.data_dir/"runs"/run_id
    with (store.data_dir/"audit-worker.lock").open("a") as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            with store.connection() as db:
                db.execute("UPDATE runs SET status='failed',ended_at=?,error=? WHERE id=? AND status='queued'",
                           (now(),"另一个后台持有审计执行锁",run_id))
            return 1
        with store.connection() as db:
            row=db.execute("SELECT * FROM runs WHERE id=?",(run_id,)).fetchone()
            if row is None or row["status"]!="queued":return 1
            snapshot=json.loads(row["snapshot"])
            digest=fingerprint(snapshot)
            db.execute("UPDATE runs SET status='running',pid=?,process_start=?,started_at=?,heartbeat_at=?,total_count=? WHERE id=?",
                       (os.getpid(),process_identity(os.getpid()),now(),now(),len(snapshot["inputs"]),run_id))
        print(now(),"开始输入文件及伴随元数据属性审计；不读取影像像元",flush=True)
        previous=[]
        if row["resumed_from"]:
            previous,message=read_checkpoint(store.data_dir/"runs"/row["resumed_from"],snapshot,row["resumed_from"])
            print(now(),"恢复来源",row["resumed_from"],message,flush=True)
        results=[];status="completed";error=None;pending=[];last_saved=time.monotonic()
        def save_progress():
            nonlocal last_saved
            atomic_json(directory/"checkpoint.json",{"schema":1,"run_id":run_id,
                "snapshot_sha256":digest,"saved_at":now(),"results":results})
            with store.connection() as db:
                db.executemany("""UPDATE products SET availability=?,availability_checked_at=?,availability_detail=?
                    WHERE id=? AND size=? AND mtime_ns=? AND metadata_signature=?
                    AND json_extract(metadata,'$.raster_metadata.file_version') IS ?""",pending)
                db.execute("UPDATE runs SET checked_count=?,heartbeat_at=? WHERE id=? AND status='running'",(len(results),now(),run_id))
            pending.clear();last_saved=time.monotonic()
        try:
            if snapshot["target"]!="input_file_audit":raise ValueError("不支持的执行目标")
            for index,product in enumerate(snapshot["inputs"]):
                with store.connection() as db:
                    requested=db.execute("SELECT cancel_requested FROM runs WHERE id=?",(run_id,)).fetchone()[0]
                if cancelled or requested:status="cancelled";break
                check=inspect_reference(product,include_metadata=product.get("metadata_signature") is not None)
                valid=check["status"]=="attributes_match"
                reused=index<len(previous) and previous[index]["valid"] and valid
                results.append({"id":product["id"],"path":product["path"],"valid":valid,
                    "reason":check["detail"],"file_status":check["status"],"checked_at":check["checked_at"],
                    "reused_after_recheck":bool(reused)})
                pending.append((check["status"],check["checked_at"],check["detail"],product["id"],product["size"],
                                product["mtime_ns"],product.get("metadata_signature"),product.get("raster_version")))
                print(now(),f"{index+1}/{len(snapshot['inputs'])}",product["path"],check["detail"],"复核旧检查点" if reused else "",flush=True)
                if len(results)==1 or len(results)%50==0 or time.monotonic()-last_saved>=1:save_progress()
            save_progress()
            if status=="completed" and any(not result["valid"] for result in results):
                status="failed";error="部分输入或伴随元数据缺失、不可访问或属性已变化"
            report={"target":"input_file_audit","run_id":run_id,"snapshot_sha256":digest,
                    "checked_at":now(),"inputs":results,"checked":len(results),"total":len(snapshot["inputs"]),
                    "scope":snapshot["scope"],"quality_status":"not_evaluated",
                    "resumed_from":row["resumed_from"],"reused_after_recheck":sum(result["reused_after_recheck"] for result in results)}
            atomic_json(directory/"report.json",report)
            with store.connection() as db:
                db.execute("UPDATE runs SET status=?,ended_at=?,error=?,report=? WHERE id=? AND status='running'",
                           (status,now(),error,json.dumps(report,ensure_ascii=False),run_id))
        except Exception as exc:
            status="failed";error=str(exc)
            with store.connection() as db:
                db.execute("UPDATE runs SET status='failed',ended_at=?,error=? WHERE id=?",(now(),error,run_id))
        print(now(),"审计结束",status,error or "",flush=True)
        return 0 if status=="completed" else 1


def main():
    parser=argparse.ArgumentParser();parser.add_argument("--data-dir",required=True);parser.add_argument("--run-id",required=True)
    args=parser.parse_args();return execute(TaskStore(args.data_dir),args.run_id)


if __name__=="__main__":raise SystemExit(main())
