"""Start at an existing two-pair batch and independently observe the detached queue."""
import argparse
from pathlib import Path
import time
from planetary_workbench import compute_queue as queue,production
from planetary_workbench.auditstate import atomic_json
from planetary_workbench.service import WorkbenchService


def run(args):
    root=args.root.resolve()
    assert root.is_relative_to((Path(__file__).resolve().parents[1]/"tmp/v025-check").resolve())
    path=root/"app"
    svc=WorkbenchService(path)
    q=svc.compute
    binding=production.document(root/"fusion-baseline.json")
    tid=binding["task"]
    opts=svc.production.detail(tid,binding["id"])["snapshot"]["options"]
    plan=svc.production.plan(tid,opts)
    assert plan["hash"]==binding["hash"]
    data=dict(engine="production",payload=dict(options=opts,hash=plan["hash"]))
    offered=q.quote(tid,data)["info"]
    store=root/(args.name+".json")
    if args.watch:
        key=production.document(store)["order"]
    else:
        assert not store.exists()
        item=q.add(tid,dict(data,priority=1,resources=offered["minimum"]))
        key=item["id"]
        try:
            default=q.request(tid,"chain_defaults",dict(id=key))["defaults"]
            default["stages"][0]["settings"].update(surface="stereo",resolution_m=4,trace_m=120,tile_size=1024)
            default["coverage"]=args.minimum
            review=q.request(tid,"chain_check",dict(id=key,recipe=default))
            print(review)
            approved=q.request(tid,"chain_save",dict(id=key,recipe=default,hash=review["hash"]))
            if not args.start:
                return
            atomic_json(store,dict(order=key,task=tid))
        finally:
            if not store.is_file():
                q.update(tid,dict(id=key,action="remove"))
        q.update(tid,dict(id=key,action="start",chain_approval=approved["chain_approval"]))
    svc.results.close()
    svc=WorkbenchService(path)
    q=svc.compute
    q.ensure()
    last=""
    steps=0
    source=opts["parent_id"]
    deadline=time.monotonic()+1800
    while time.monotonic()<deadline:
        with q.store.connection() as db:
            rec=queue.entry(db,key)
        if rec["message"]!=last:
            print(rec["status"],rec["message"],rec["run_id"],flush=True)
            last=rec["message"]
        if rec["status"] in queue.PENDING:
            time.sleep(1)
            continue
        if args.minimum>56.02:
            assert rec["status"]=="blocked" and not rec.get("successor"),rec["message"]
            return
        assert rec["status"]=="succeeded",rec["message"]
        rid=rec["run_id"]
        native=svc.production.detail(tid,rid)
        assert not native["invalid_steps"] and native["status"]=="succeeded"
        snap=native["snapshot"]
        assert snap["upstream"]["id"]==source
        stage=snap["options"]["mode"]
        assert stage==["terrain_fusion","final_ortho","dom_fusion"][steps]
        verify=(snap.get("camera_solution") or {}).get("binding") or snap.get("binding")
        if not steps:
            camera=verify
            assert camera and native["hash"]==binding["hash"]
        assert camera==verify
        steps+=1
        source=rid
        atomic_json(root/(args.name+"-"+stage+".json"),dict(id=rid,hash=native["hash"],task=tid))
        if not rec.get("successor"):
            break
        key=rec["successor"]
    assert steps==3
    svc.results.close()


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("root",type=Path)
    p.add_argument("name")
    p.add_argument("--minimum",type=float,default=50.)
    p.add_argument("--start",action="store_true")
    p.add_argument("--watch",action="store_true")
    run(p.parse_args())
