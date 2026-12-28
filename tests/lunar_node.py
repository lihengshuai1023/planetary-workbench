"""Run a lab raster stage on a second isolated process. No SSH or external data."""
import argparse
from pathlib import Path
import time

from planetary_workbench import compute_queue,production
from planetary_workbench.auditstate import atomic_json
from planetary_workbench.service import WorkbenchService


def execute(root,fixture,name,pause=False,retry_run=None):
    root=root.resolve()
    assert root.is_relative_to((Path(__file__).resolve().parents[1]/"tmp/v025-check").resolve())
    assert Path(name).name==name and Path(fixture).name==fixture
    out=root/(name+".json")
    assert not out.exists()
    run=production.document(root/(fixture+".json"))
    svc=WorkbenchService(root/"app")
    q=svc.compute
    tid=run["task"]
    ref=svc.production.detail(tid,run["id"])
    opts=ref["snapshot"]["options"]
    job=dict(engine="production",payload=dict(options=opts,hash=ref["hash"]))
    info=q.quote(tid,job)["info"]
    assert info["node"]
    previous_steps=[]
    if retry_run:
        item=next(v for v in q.status(tid)["items"] if v["run_id"]==retry_run and v["status"] in ("failed","interrupted"))
        assert item["info"]["token"]==ref["hash"]
        previous_steps=svc.production.detail(tid,retry_run)["completed"]
    else:
        item=q.add(tid,dict(job,priority=1,resources=info["minimum"]))
    key=item["id"]
    fields=dict(id=key,transport="isolated",alias="")
    try:
        review=q.request(tid,"node_check",fields)
        print(review["names"],review["route"],flush=True)
        bound=q.request(tid,"node_set",dict(fields,approval=review["approval"]))
        assert bound["status"]==item["status"] and bound["remote"]==review["route"]
    except Exception:
        if not retry_run:
            q.update(tid,dict(id=key,action="remove"))
        raise
    q.update(tid,dict(id=key,action="retry" if retry_run else "start",node_approval=bound["node_approval"]))
    previous=None
    stopped=False
    resumed=False
    deadline=time.monotonic()+1800
    while time.monotonic()<deadline:
        with q.store.connection() as db:
            record=compute_queue.entry(db,key)
        if record["status"] in compute_queue.PENDING:
            q.ensure()
        if record["message"]!=previous:
            previous=record["message"]
            print(record["status"],previous,record["run_id"],flush=True)
        if not stopped and pause and record["status"]=="running" and "节点" in previous and "秒" in previous:
            q.update(tid,dict(id=key,action="pause"))
            stopped=True
        if record["status"]=="paused" and not resumed and pause:
            paused=svc.production.detail(tid,record["run_id"])
            assert len(paused["completed"])==info["steps"]-1
            q.update(tid,dict(id=key,action="retry",node_approval=bound["node_approval"]))
            resumed=True
        elif record["status"] not in compute_queue.PENDING:
            break
        time.sleep(.4)
    assert record["status"]=="succeeded",record["message"]
    if pause:
        assert stopped and resumed
    result=svc.production.detail(tid,record["run_id"])
    assert not result["invalid_steps"] and result["hash"]==ref["hash"]
    if pause:
        assert result["completed"][:-1]==paused["completed"]
    if retry_run:
        assert result["id"]==retry_run and result["completed"][:-1]==previous_steps
    assert all("node" not in s for s in result["completed"][:-1])
    report=result["completed"][-1]["node"]
    assert report["checked"] and report["input_files"]==review["route"]["files"]
    assert report["sent_files"]<=report["input_files"] and report["sent_bytes"]<=report["input_bytes"]
    print(report,flush=True)
    atomic_json(out,dict(id=result["id"],task=tid,hash=result["hash"]))
    svc.results.close()


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("root",type=Path)
    cli.add_argument("fixture")
    cli.add_argument("name")
    cli.add_argument("--pause",action="store_true")
    cli.add_argument("--retry-run")
    a=cli.parse_args()
    execute(a.root,a.fixture,a.name,a.pause,a.retry_run)
