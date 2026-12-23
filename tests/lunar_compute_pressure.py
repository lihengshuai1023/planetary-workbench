"""Opt-in real queue pause/restart on a small synthetic lunar mosaic.

Only the dispatcher reads simulated low resource measurements. No attempt is made
to fill a disk or consume the workstation's free memory. Run in a scratch folder.
"""
import argparse
from pathlib import Path
import shutil
import tempfile
import time
from unittest.mock import patch

from planetary_workbench import compute_queue as queue, compute_resources as res
from planetary_workbench.compute_worker import Dispatcher
from planetary_workbench.service import WorkbenchService
from test_production_rasters import prepare,PREFIX


def exercise(root,kind):
    svc,tid,ids=prepare(root,PREFIX)
    for n in range(6):
        f=root/f"input-{n}.tif"
        shutil.copyfile(root/("left.tif" if n%2 else "right.tif"),f)
        svc.catalog.import_path(tid,str(f),imported_ids=ids)
    q=svc.compute
    options=dict(mode="mosaic",resolution_m=.1,blend="mean",image_ids=ids,confirm_ortho=True)
    plan=svc.production.plan(tid,options)
    assert plan["runnable"],plan["blockers"]
    body=dict(engine="production",payload=dict(options=options,hash=plan["hash"]))
    spec=q.quote(tid,body)["info"]["minimum"]
    host=res.capacity(q.root)
    config=res.configure(dict(res.defaults(host),protect=True,ram_keep_mib=1024),host)
    with patch.object(q,"ensure"):
        q.configure(tid,config)
        order=q.add(tid,dict(body,resources=spec,priority=1))
        q.update(tid,dict(id=order["id"],action="start"))
    key=order["id"]
    # Use a real worker process. Keep dispatch in this process so the altered
    # counters are only ever visible here, never in a child or another task.
    loop=Dispatcher(q)
    def read():
        with q.store.connection() as db:
            return queue.entry(db,key)
    def run(low):
        wall=time.monotonic()
        active=loop.admit(host)
        assert active,read()["message"]
        loop.launch(active)
        print("started",active["run_id"],active["attempts"],spec,flush=True)
        report=host.copy()
        if low:
            report.update({"available_mib":924} if kind=="memory" else {"free_mib":1840})
        old=""
        while time.monotonic()-wall<240:
            live=read()
            if live["message"]!=old:
                print(round(time.monotonic()-wall,1),live["status"],live["message"],flush=True)
                old=live["message"]
            if live["status"] not in queue.RUNNING:
                return live
            loop.inspect(live)
            loop.protect(report)
            time.sleep(.22)
        raise AssertionError("pressure trial timed out")
    paused=run(True)
    assert paused["status"]=="paused",paused
    rid=paused["run_id"]
    assert list(paused["pressure"]["shortage"])==[kind]
    state=svc.production.detail(tid,rid)
    assert not state["invalid_steps"]
    done=state["checkpoint"]["completed"]
    assert done and done<state["checkpoint"]["total"]
    print("blocks saved",done,"of",state["checkpoint"]["total"])
    svc.results.close()
    svc=WorkbenchService(q.root)
    q=svc.compute
    loop=Dispatcher(q)
    assert read()["status"]=="paused"
    with patch.object(q,"ensure"):
        q.update(tid,dict(id=key,action="retry"))
    host=res.capacity(q.root)
    end=run(False)
    assert end["status"]=="succeeded" and end["run_id"]==rid and not end.get("pressure"),end
    state=svc.production.detail(tid,rid)
    assert not state["invalid_steps"] and state["attempt"]==2
    result=state["completed"][0]["result"]["raster"]
    assert result["reused_tiles"]==done and result["coverage_percent"]==100,result
    print("verified",kind,"reused",done,"total",result["tile_count"],"sampled peak MiB",end["peak_mib"])
    svc.results.close()


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("scratch",type=Path)
    p.add_argument("--resource",choices=("memory","disk"),default="memory")
    args=p.parse_args()
    assert args.scratch.resolve().is_relative_to(Path(__file__).resolve().parents[1]/"tmp")
    with tempfile.TemporaryDirectory(dir=args.scratch) as sandbox:
        exercise(Path(sandbox),args.resource)
