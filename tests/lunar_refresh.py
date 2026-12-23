"""Explicit downstream replay in an isolated, pre-existing development project."""
import argparse
from pathlib import Path

from lunar_pairs import follow
from planetary_workbench.auditstate import atomic_json
from planetary_workbench.production import document
from planetary_workbench.service import WorkbenchService


def run(base,args):
    app=WorkbenchService(base/"app")
    root=document(base/(args.edited+".json"))
    old=document(base/(args.previous+".json"))
    tid=root["task"]
    data=app.results.request(tid,root["id"],"downstream",dict(hash=root["hash"]))
    assert old["task"]==tid
    print("choices",[s["id"] for s in data["items"]])
    item=next(c for c in data["items"] if c["id"]==old["id"])
    opts=dict(item["options"],refresh=dict(id=old["id"],hash=old["hash"],policy=args.policy))
    plan=app.production.plan(tid,opts)
    assert plan["runnable"],plan["blockers"]
    q=plan["snapshot"]["refresh"]
    print("plan",plan["hash"],{k:v for k,v in q.items() if k not in ("source","statistics")})
    print(plan["snapshot"]["warnings"])
    if not args.start:
        return
    target=base/(args.output+".json")
    assert not target.exists(),target
    state=app.production.start(tid,dict(options=opts,hash=plan["hash"]))
    print("run",state["id"])
    state=follow(app,tid,state["id"])
    if state["status"]!="succeeded":
        print(state["log_tail"][-1800:])
    assert state["status"]=="succeeded" and not state["invalid_steps"],state.get("error")
    for rec in state["completed"]:
        if rec["kind"] in ("ortho","dom_fusion"):
            info=rec["result"]["refresh"]
            print(rec["id"],info)
            assert info["blocks"]==info["verified"]
    atomic_json(target,dict(task=tid,id=state["id"],hash=plan["hash"]))


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root",type=Path)
    cli.add_argument("edited")
    cli.add_argument("previous")
    cli.add_argument("output")
    cli.add_argument("--policy",choices=("auto","whole","retain"),default="auto")
    cli.add_argument("--start",action="store_true")
    opts=cli.parse_args()
    run(opts.root.resolve(),opts)

