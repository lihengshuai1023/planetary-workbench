"""Opt-in two-pair reconstruction on an isolated lunar_height.py scratch project."""
import argparse
from pathlib import Path
import time

from planetary_workbench.auditstate import atomic_json
from planetary_workbench.production import ACTIVE,document
from planetary_workbench.service import WorkbenchService


def follow(app,tid,rid,pause=False):
    current=""
    while True:
        state=app.production.detail(tid,rid)
        if state["activity"]!=current:
            current=state["activity"]
            print(current,flush=True)
        if state["status"] not in ACTIVE:
            return state
        if (pause and state.get("checkpoint") and
                state["checkpoint"]["kind"]=="stereo" and state["checkpoint"]["completed"]>=1 and
                state["pair_results"][0]["status"]=="succeeded" and not state["request"]):
            print("request pause",flush=True)
            app.production.control(tid,rid,"pause")
            pause=False
        time.sleep(1.)


def run(root,args):
    tid=document(root/"binding.json")["task"]
    ids=document(root/"network.json")["ids"]
    app=WorkbenchService(root/"app")
    if not args.resume:
        opts=dict(camera_solution=document(root/"verified.json"),confirm_calibrated=True,
                  mode="dem",image_ids=ids,auto_margin=192,resolution_m=10.,tile_size=256,
                  pairs=[dict(left=ids[1],right=ids[2]),dict(left=ids[0],right=ids[1])])
        plan=app.production.plan(tid,opts)
        assert plan["runnable"],plan["blockers"]
        print(plan["hash"],plan["snapshot"]["budget"])
        print([s["label"] for s in plan["snapshot"]["steps"]])
        if not args.start:return
        rec=app.production.start(tid,dict(options=opts,hash=plan["hash"]))
        rid=rec["id"]
        atomic_json(root/"pair-batch.json",dict(id=rid,task=tid,hash=plan["hash"]))
        print("run",rid,flush=True)
        state=follow(app,tid,rid,args.pause)
        if args.pause:
            assert state["status"]=="paused",state.get("branch_errors") or state.get("error")
            assert len(state["completed"])==5 and state["branch_checkpoints"]
            before=state["completed"]
            app.production.control(tid,rid,"resume")
            state=follow(app,tid,rid)
            assert state["completed"][:len(before)]==before
            assert state["reused_steps"]==[s["id"] for s in before]
            assert state["completed"][5]["result"]["reused_stages"]>=1
    else:
        rid=document(root/"pair-batch.json")["id"]
        app.production.control(tid,rid,"resume")
        state=follow(app,tid,rid)
    print(state["status"],state["pair_results"],flush=True)
    assert state["status"]=="succeeded" and not state["invalid_steps"],state.get("branch_errors") or state.get("error")
    assert len([c for c in state["completed"] if c["kind"]=="camera"])==3
    assert all(r["status"]=="succeeded" and r["shared"] and r["inside"]>0 for r in state["pair_results"])


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("root",type=Path)
    p.add_argument("--start",action="store_true")
    p.add_argument("--resume",action="store_true")
    p.add_argument("--pause",action="store_true")
    a=p.parse_args()
    run(a.root.resolve(),a)
