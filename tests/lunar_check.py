"""Opt-in, isolated assay of a frozen lunar_fusion.py result with withheld orbits."""
import argparse
from pathlib import Path

from lunar_pairs import follow
from planetary_workbench.auditstate import atomic_json
from planetary_workbench.production import document
from planetary_workbench.service import WorkbenchService


def run(root,args):
    link=document(root/(args.name+".json"))
    split=document(root/"laser.json")
    app=WorkbenchService(root/"app")
    tid=link["task"]
    parent=app.production.detail(tid,link["id"])
    assert parent["status"]=="succeeded"
    steps=[r["id"] for r in parent["completed"] if r["kind"]=="dem"]
    opts=dict(mode="height_check",parent_id=link["id"],step_id=steps[args.dem],**split,
              purpose="check" if args.final else "tune",confirm_final=args.final,
              alert_m=args.alert,diameter_m=args.diameter)
    plan=app.production.plan(tid,opts)
    print(plan["hash"],plan["snapshot"]["budget"],plan["snapshot"]["validation"])
    assert plan["runnable"],plan["blockers"]
    if not args.start:
        return
    started=app.production.start(tid,dict(options=opts,hash=plan["hash"]))
    state=follow(app,tid,started["id"])
    print(state["status"],state.get("error"),started["id"])
    assert state["status"]=="succeeded" and not state["invalid_steps"]
    product=state["completed"][-1]["result"]
    result=product["validation"]
    print(result["status"],result["layers"][0])
    print("common",result["n_common"],"groups",result["groups"])
    assert result["absolute"]=="not_evaluated"
    assert result["layers"][0]["valid"]>0
    assert result["layers"][0]["count"]==plan["snapshot"]["laser"]["n"]
    assert sum(r[2] for r in result["cells"])==result["layers"][0]["valid"]
    name="inspection-"+args.name+("-final" if args.final else "-tune")
    atomic_json(root/(name+".json"),dict(task=tid,id=started["id"],hash=plan["hash"]))


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root",type=Path)
    parser.add_argument("--start",action="store_true")
    parser.add_argument("--final",action="store_true",help="明确确认使用已冻结的终检轨道")
    parser.add_argument("--diameter",type=float,default=0)
    parser.add_argument("--alert",type=float,default=10)
    parser.add_argument("--name",default="fusion-strict")
    parser.add_argument("--dem",type=int,default=0)
    args=parser.parse_args()
    run(args.root.resolve(),args)

