"""Check a derived local repair in a separate scratch library."""
import argparse
from pathlib import Path
from lunar_pairs import follow
from planetary_workbench.auditstate import atomic_json
from planetary_workbench.production import document,inspect_report
from planetary_workbench.service import WorkbenchService


def run(root,args):
    name=args.source
    link=document(root/(name+".json"))
    app=WorkbenchService(root/"app")
    original=app.production.detail(link["task"],link["id"])
    mode=original["snapshot"]["options"]["mode"]
    assert mode in ("terrain_fusion","dom_fusion")
    assert original["status"]=="succeeded" and not original["invalid_steps"]
    tid=link["task"]
    change=dict(id=link["id"],hash=original["hash"],action=args.action,window=args.window)
    if mode=="dom_fusion":
        change.update(step=args.step)
    elif args.action=="interpolate":
        change.update(diameter_m=args.diameter)
    opts=dict(original["snapshot"]["options"],rework=change)
    plan=app.production.plan(tid,opts)
    print("check",plan["hash"],plan["blockers"],plan["snapshot"]["budget"])
    print("impact",{k:v for k,v in plan["snapshot"]["rework"].items() if k not in ("source","statistics")})
    assert plan["runnable"]
    if not args.start:return
    child=app.production.start(tid,dict(options=opts,hash=plan["hash"]))
    print("start",child["id"])
    final=follow(app,tid,child["id"])
    print(final.get("error"))
    assert final["status"]=="succeeded" and not final["invalid_steps"]
    last=final["completed"][-1]["result"]
    delta=last["rework"]
    print("delta",delta)
    assert delta["verified"]==delta["blocks"]
    if mode=="terrain_fusion":
        assert last["fusion"]["stereo"]==original["completed"][-1]["result"]["fusion"]["stereo"]
    again=app.production.detail(tid,link["id"])
    assert again["completed"]==original["completed"] and not again["invalid_steps"]
    checked=[]
    for step in again["snapshot"]["steps"]:
        checked.append(inspect_report(Path(again["directory"]).parent,again,step,checked,full=True))
    assert checked==again["completed"]
    atomic_json(root/(args.output+".json"),dict(task=tid,id=child["id"],hash=plan["hash"],parent=link["id"]))


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("root",type=Path)
    p.add_argument("source")
    p.add_argument("action")
    p.add_argument("--output",default="reworked")
    p.add_argument("--window",type=int,nargs=4,required=True)
    p.add_argument("--step")
    p.add_argument("--diameter",type=float)
    p.add_argument("--start",action="store_true")
    args=p.parse_args()
    run(args.root.resolve(),args)
