"""Opt-in real orthophoto scheduling and native-measurement replay in a test workspace.

The only observations admitted here are newly measured optical correspondences.
No control coordinates, joint cameras or manual ties from the HNP archive.
"""
from argparse import ArgumentParser
from collections import Counter
from pathlib import Path
import re

from lunar_joint import wait
from planetary_workbench.auditstate import atomic_json
from planetary_workbench.service import WorkbenchService
from planetary_workbench.production import ACTIVE,document,read_status


def preview(app,tid,rid,args):
    folder=app.production._run(tid,rid)
    state=read_status(folder)
    if state["status"] in ACTIVE:
        raise ValueError("尚未完成全部参考正射 · "+state["activity"])
    state=app.production.detail(tid,rid)
    assert state["status"]=="succeeded" and not state["invalid_steps"]
    ids=[app.production.register(tid,rid,s["id"])["product_id"]
         for s in state["completed"] if s["kind"]=="camera"]
    opts=dict(search=args.search,block=args.block,maximum=args.maximum,minimum=args.minimum,
              methods=args.methods,holdout="tune",stride=args.stride)
    if "gradient" in args.methods:
        opts["gradient_search"]=args.gradient_search
    body=dict(ids=ids,connections=dict(mode="auto",neighbors=args.neighbors),
              guided=dict(run=rid,options=opts,parallel=args.parallel))
    if args.initial:
        body["connections"]=dict(mode="manual",links=args.initial)
    plan=app.control.preview(tid,body)
    sch=plan["schedule"]
    info=sch["guided"]["support"]
    assert len(info["frames"])==len(ids)
    print("ortho support",info["width"],info["height"],Counter(f["sensor"] for f in info["frames"]))
    print("attempts / all / cross / textured",sch["count"],sch["total"],info["cross"],info["textured"])
    print("planned",sch["statistics"],"components",sch["possible"]["components"])
    assert sch["count"]==sum(x["planned"] for x in sch["pairs"])
    return body,plan


def review(app,tid,job):
    run=job["run"]
    state=wait(lambda:next(s for s in app.control.history(tid) if s["id"]==run))
    version=job.get("version") or state["versions"][-1]["id"]
    net=app.control.detail(tid,run,version)
    assert not net["stale"]
    sch=net["schedule"]
    summary=sch["guided"]
    assert all(t["purpose"] in ("fit","tune") for t in net["overrides"].values())
    assert not summary["check"] and not summary["spatial_counts"]["check"]
    edges={(p["left"],p["right"]):p for p in net["pairs"]}
    measured=[]
    counts=Counter()
    for edge in sch["pairs"]:
        a,b=edge["left"],edge["right"]
        p=edges.get((a,b),{})
        n=p.get("kept",0)
        if n:
            assert edge["planned"]
            counts.update(["cross" if edge["cross"] else "same"])
            measured.append([a,b,n,p.get("tune_tracks",0)])
        if edge["planned"]:
            counts.update(["textured" if edge["common_texture"] else "thin"])
            if n:
                counts.update(["measured_texture" if edge["common_texture"] else "measured_thin"])
    print("measured",counts,"fit / tune / multi",summary["fit"],summary["tune"],summary["multi_view"])
    print("components",net["support"]["components"],"cut images",net["support"]["articulations"],
          "weak",net["support"]["weak_edges"],"failed",state.get("failed_pairs"))
    print("minimum only",net["support"]["at_minimum"],"peak scheduled pairs",state.get("peak_pairs"))
    job.update(version=version,summary=net["summary"],support=net["support"],
               measured=measured,counts=dict(counts),failed=state.get("failed_pairs"))
    return net


def solve(app,tid,job,path,anchor):
    run=job["run"]
    api=app.adjustments
    if not job.get("adjustment"):
        assert job["summary"]["connected"],"先补充分量间实测连接"
        body=dict(version=job["version"],options=dict(mode="joint",anchors=[] if anchor==-1 else [anchor],surface_index=0))
        plan=api.preview(tid,run,body)
        receipt=api.start(tid,run,dict(body,reviewed=plan["reviewed"]))
        job.update(adjustment=receipt["id"],anchor=anchor)
        atomic_json(path,job)
    state=wait(lambda:next(s for s in api.history(tid,run) if s["id"]==job["adjustment"]))
    result=api.detail(tid,run,state["id"])
    assert not result["stale"]
    print("joint",state["id"],str(result["tracks"])[:380])
    tune=result["diagnostics"]["relative"]["tune"]["groups"]
    print("tune",tune.get("cross",{}).get("common"))
    job.update(solution=result["binding"],tune=tune)
    atomic_json(path,job)


def main():
    p=ArgumentParser(description=__doc__)
    p.add_argument("root",type=Path)
    p.add_argument("--name",default="automatic")
    p.add_argument("--initial",action="append",nargs=2,type=int,help="explicit zero-based starting links")
    p.add_argument("--parent",help="extend an earlier automatic network from its measured graph")
    p.add_argument("--add",action="append",nargs=2,type=int,help="override suggested links")
    p.add_argument("--densify",action="append",nargs=2,type=int,help="retry rejected links with denser fitting nominations")
    p.add_argument("--backups",type=int,choices=range(5),default=0,help="extra fallback batches to request together")
    p.add_argument("--methods",nargs="+",choices=["rootsift","kaze","phase","gradient"],default=["rootsift","phase"])
    p.add_argument("--gradient-search",type=int,default=32)
    p.add_argument("--parallel",type=int,choices=range(1,5),default=1)
    for name,default in [("neighbors",6),("search",96),("block",384),("minimum",5),
                         ("maximum",80),("anchor",-1),("stride",4)]:
        p.add_argument("--"+name,type=int,default=default)
    p.add_argument("--start",action="store_true")
    p.add_argument("--solve",action="store_true")
    args=p.parse_args()
    root=args.root.resolve()
    assert root.is_relative_to(Path(__file__).resolve().parents[1]/"tmp")
    assert re.fullmatch(r"[A-Za-z0-9_-]{1,40}",args.name)
    ref=document(root/"binding.json")
    tid,rid=ref["task"],ref["production"]
    app=WorkbenchService(root/"app")
    path=root/("network-"+args.name+".json")
    if path.exists():
        assert not args.start,"请选择新的测试名，去掉 --start 可继续查看原运行"
        job=document(path)
        assert job["task"]==tid and job["production"]==rid
    elif args.parent:
        assert re.fullmatch(r"[A-Za-z0-9_-]{1,40}",args.parent)
        parent=document(root/("network-"+args.parent+".json"))
        pid=parent["run"]
        body={"version":parent["version"]}
        assessment=app.control.supplement(tid,pid,body)
        print("alternatives",len(assessment["candidates"]),"recommended",assessment["suggested"])
        extras=[pair for batch in assessment["backups"][:args.backups] for pair in batch]
        print("backup group sizes",[len(b) for b in assessment["backups"]],"reuse limit",assessment["reuse_capacity"])
        if args.densify:
            body.update(links=args.add or [],densify=args.densify)
        else:
            body.update(links=args.add or assessment["suggested"]+extras)
        if not body["links"] and not args.densify:
            return
        plan=app.control.supplement(tid,pid,body)
        print("preview",plan["summary"])
        if not args.start:
            return
        run=app.control.supplement(tid,pid,dict(body,reviewed=plan["reviewed"]))["id"]
        job=dict(task=tid,production=rid,run=run,request=parent["request"],supplement=plan)
        atomic_json(path,job)
        print("run",run)
    else:
        body,plan=preview(app,tid,rid,args)
        if not args.start:
            return
        run=app.control.start(tid,dict(body,reviewed=plan["reviewed"]))["id"]
        job=dict(task=tid,production=rid,run=run,request=body,plan=plan)
        atomic_json(path,job)
        print("run",run)
    review(app,tid,job)
    atomic_json(path,job)
    if args.solve:
        solve(app,tid,job,path,args.anchor)


if __name__=="__main__":
    main()
