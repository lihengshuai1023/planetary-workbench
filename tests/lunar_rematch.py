"""Constrained real-data rematch in a developer test library, never in the main store."""
import argparse
from pathlib import Path
from planetary_workbench.service import WorkbenchService
from planetary_workbench.auditstate import atomic_json
from planetary_workbench.production import document
from lunar_pairs import follow

def run(a):
    root=a.scratch.resolve()
    if not root.is_relative_to((Path(__file__).resolve().parents[1]/"tmp/v025-check").resolve()):
        raise ValueError("请选择测试项目")
    ref=document(root/(a.base+".json"))
    app=WorkbenchService(root/"app")
    tid=ref["task"]
    previous=app.production.detail(tid,ref["id"])
    old=previous["snapshot"]
    opts=dict(old["options"])
    opts["rematch"]=dict(id=ref["id"],hash=ref["hash"],window=a.window,method=a.method,
        strategy=a.strategy,pair=old["groups"][a.index]["id"],margin=a.margin)
    plan=app.production.plan(tid,opts)
    print(plan["snapshot"]["title"],plan["snapshot"]["budget"],plan["blockers"],flush=True)
    if not a.start and not a.resume:
        return
    link=root/(a.name+".json")
    if a.resume:
        new=document(link)
        assert new["hash"]==plan["hash"]
        state=app.production.control(tid,new["id"],"resume")
    else:
        assert not link.exists(),str(link)
        state=app.production.start(tid,dict(options=opts,hash=plan["hash"]))
        print("started",state["id"],flush=True)
        atomic_json(link,dict(id=state["id"],hash=plan["hash"],task=tid))
    if a.pause:
        import time
        from planetary_workbench.production import ACTIVE
        while True:
            item=app.production.detail(tid,state["id"])
            cp=item.get("checkpoint")
            if item["status"] not in ACTIVE:
                raise AssertionError((item["status"],item.get("error")))
            if cp and cp["kind"]=="stereo" and cp["completed"]>=1:
                print("暂停于",cp,flush=True)
                app.production.control(tid,state["id"],"pause")
                break
            time.sleep(0.75)
        item=follow(app,tid,state["id"])
        assert item["status"]=="paused",item.get("error")
        state=app.production.control(tid,state["id"],"resume")
        print("恢复局部匹配",state["status"],flush=True)
    state=follow(app,tid,state["id"])
    print(state["status"],state["error"],state["invalid_steps"],flush=True)
    assert state["status"]=="succeeded" and not state["invalid_steps"]
    for step in state["completed"]:
        out=step["result"]
        print(step["label"],out.get("rematched") or out.get("rematch_delta") or out.get("windows") or out.get("reused_from"))
    print("available",len(app.results.request(tid,state["id"],"layers",{})["layers"]))
    app.results.close()

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("scratch",type=Path)
    p.add_argument("base")
    p.add_argument("name")
    p.add_argument("--window",nargs=4,type=int,default=[210,190,85,86])
    p.add_argument("--index",type=int,default=0)
    p.add_argument("--margin",type=int,default=192)
    p.add_argument("--method",default="asp_bm")
    p.add_argument("--strategy",default="holes")
    p.add_argument("--start",action="store_true")
    p.add_argument("--pause",action="store_true")
    p.add_argument("--resume",action="store_true")
    run(p.parse_args())
