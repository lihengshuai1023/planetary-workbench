"""Opt-in local production through the saved post-adjustment review, including excluded cameras."""
import argparse
from pathlib import Path

from lunar_pairs import follow
from planetary_workbench.auditstate import atomic_json
from planetary_workbench.production import document
from planetary_workbench.service import WorkbenchService


def reviewed(root,app,ref,args):
    tid=ref["task"]
    if args.camera:
        selected=document(root/(args.camera+".json"))
        assert selected["task"]==tid and selected["run"]==ref["run"]
        binding=selected["solution"]
        inputs=ref["ids"]
    elif (root/"verified.json").is_file():
        binding=document(root/"verified.json")
        inputs=document(root/"network.json")["ids"]
    else:
        binding=ref["solution"]
        inputs=ref["ids"]
    settings=dict(step=args.step,pixel_sigma=.5,position_sigma=.5,spacing=args.spacing,rmse=10.,
                  visibility_m=args.visibility,surface=args.surface)
    request=dict(ids=inputs,binding=binding,revision=app.store.get_task(tid)["revision"],settings=settings)
    engine=app.smart.cameras
    result=engine.run(tid,request)
    print("expected",result["coverage"],result["areas"])
    for row in result["candidates"]:
        print("pair",row["key"],row["status"],row["expected"],(row["angle"] or {}).get("median"))
    assert result["groups"]
    receipt=engine.apply(tid,dict(token=result["token"]))
    used={v for p in receipt["pairs"] for v in p.values()}
    opts=dict(mode="dem",camera_solution=binding,camera_review=receipt["hash"],confirm_calibrated=True,
              image_ids=[i for i in inputs if i in used],auto_margin=192,resolution_m=receipt["spacing"],
              tile_size=256,pairs=receipt["pairs"])
    return execute(root,app,tid,opts,args.label,args.start)


def execute(root,app,tid,opts,label,start):
    plan=app.production.plan(tid,opts)
    assert plan["runnable"],plan["blockers"]
    print(plan["hash"],plan["snapshot"]["budget"])
    if not start:
        return
    assert not (root/(label+".json")).exists()
    job=app.production.start(tid,dict(options=opts,hash=plan["hash"]))
    atomic_json(root/(label+".json"),dict(task=tid,id=job["id"],hash=plan["hash"]))
    print("run",label,job["id"])
    state=follow(app,tid,job["id"])
    print("status",state["status"],state.get("branch_errors"),state.get("error"))
    evidence=state["selection_evidence"]
    print("evidence",evidence)
    assert state["status"]=="succeeded" and not state["invalid_steps"]
    assert all(r["status"]=="succeeded" and r["dem"] is not None for r in evidence["pairs"])
    return state


def retry(root,app,tid,args):
    rid=document(root/(args.label+".json"))["id"]
    state=app.production.detail(tid,rid)
    assert state["status"] in ("partial","failed") and not state["invalid_steps"]
    entry=next(p for p in state["pair_results"] if p["number"]==args.retry)
    assert entry["status"]=="failed",entry
    print("before",entry)
    keep={r["id"]:r for r in state["completed"]}
    if not args.start:
        return
    app.production.control(tid,rid,"retry-"+entry["id"])
    updated=follow(app,tid,rid)
    done={r["id"]:r for r in updated["completed"]}
    assert all(done.get(k)==v for k,v in keep.items())
    print("reused",list(keep),"new",sorted(done.keys()-keep.keys()))
    print("status",updated["status"],updated["branch_errors"])
    assert updated["status"]=="succeeded" and not updated["invalid_steps"]
    print(updated["selection_evidence"])


def fuse(root,app,tid,args):
    rid=document(root/(args.label+".json"))["id"]
    batch=app.production.detail(tid,rid)
    evidence=batch["selection_evidence"]
    pairs=[p["id"] for p in batch["pair_results"] if p["status"]=="succeeded"]
    assert len(evidence["pairs"])==len(pairs)
    o=evidence["settings"]
    opts=dict(mode="terrain_fusion",parent_id=rid,pair_ids=pairs,min_angle=o["min_angle"],maximum_sigma=o["rmse"],
              pixel_sigma=o["pixel_sigma"],position_sigma=o["position_sigma"],conflict_m=10,cell_pixels=16)
    if args.vertical:
        opts["align"]="vertical"
    if args.strict:
        opts.update(maximum_lr=1,maximum_ray_error=3,min_points=2,align="vertical",interpolate_m=35.)
    if args.weighting:
        opts["weighting"]=args.weighting
        if args.base:
            opts["weight_base"]=document(root/(args.base+".json"))["id"]
            if args.weighting=="tune":
                opts["tune_run"]=document(root/("inspection-"+args.base+"-tune.json"))["id"]
    state=execute(root,app,tid,opts,args.output,args.start)
    if not state:
        return
    observed=state["selection_evidence"]["observed"]
    assert not state["selection_evidence"]["subset"]
    assert 0<=observed["disjoint_percent"]<=observed["repeat_percent"]<=observed["stereo_percent"]<=observed["complete_percent"]
    metrics=state["completed"][-1]["result"]["fusion"]
    if args.weighting:
        print("weights",metrics["weighting"])
        if args.base:
            assert all(step["result"]["reused_from"]==opts["weight_base"] for step in state["completed"][:-1])
    print("pure",metrics["stereo"])
    print("sensors",metrics["by_sensor"])
    print("contributions",metrics["pairs"])
    print("registration",metrics["registration"])
    print("conflicts",metrics["conflicts"],"disjoint_multiple",metrics["disjoint_multiple"])


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("root",type=Path)
    p.add_argument("--start",action="store_true")
    p.add_argument("--retry",type=int,help="Retry just this failed pair in the existing batch")
    p.add_argument("--camera",help="确认使用另一冻结相机解，重新核验所有候选")
    p.add_argument("--label",default="review-batch")
    p.add_argument("--output",default="review-fusion")
    p.add_argument("--step",type=int,choices=(4,8,16),default=8)
    p.add_argument("--spacing",type=float,default=10.)
    p.add_argument("--visibility",type=float,default=600.)
    p.add_argument("--surface",choices=("camera","reference"),default="camera")
    p.add_argument("--vertical",action="store_true",help="只打开通过内部留出检查的垂直改正，不改变筛选与补洞")
    p.add_argument("--strict",action="store_true")
    p.add_argument("--weighting",choices=("tune","local"))
    p.add_argument("--base",help="复用的双源基线标记，拟合仅可带入配套调参组")
    p.add_argument("--steps",nargs="+",choices=("stereo","fuse"),default=["stereo"])
    args=p.parse_args()
    root=args.root.resolve()
    ref=document(root/"binding.json")
    app=WorkbenchService(root/"app")
    if args.retry is not None:
        retry(root,app,ref["task"],args)
    elif "stereo" in args.steps:
        reviewed(root,app,ref,args)
    if "fuse" in args.steps:
        fuse(root,app,ref["task"],args)
