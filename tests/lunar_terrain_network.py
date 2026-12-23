"""Real pre-adjustment HNP orthos and independently matched native camera tracks."""
from argparse import ArgumentParser
import json
import os
from pathlib import Path
import time

from lunar_joint import SMOKE,wait
from planetary_workbench.service import WorkbenchService
from planetary_workbench.production import ACTIVE,document,digest
from planetary_workbench.auditstate import atomic_json
from planetary_workbench.polar_rectangle import rectangle


def prepare(root,data,dem,large=False,spacing=None):
    replay=data/"00_本批40景联合平差/09_换机复算"
    sources=document(replay/"files.json")
    names=document(replay/"runs/joint35.json")["ids"] if large else SMOKE
    assert len(set(names))==(35 if large else 3)
    root.mkdir(parents=True,exist_ok=False)
    app=WorkbenchService(root/"app")
    prefix=os.environ["PLANETARY_TEST_ISIS_PREFIX"]
    app.dependencies.configure(dict(prefix=prefix,isisdata=os.environ["PLANETARY_TEST_ISISDATA"]))
    tid=app.store.create_task({"name":f"{len(names)} 景 · 未平差影像与共同地形"})["id"]
    ids=[]
    for name in names:
        print("verified input",name,flush=True)
        info=sources[name]["camera"]
        file=(data/info["file"]).resolve()
        assert file.is_relative_to(data) and digest(file)==info["sha256"]
        app.catalog.import_path(tid,str(file),imported_ids=ids)
    assert len(ids)==len(names)
    keys=[]
    app.catalog.import_path(tid,str(dem),imported_ids=keys)
    app.catalog.inspect_raster(tid,keys[0],prefix)
    cfg=dict(product_id=keys[0],height_units="m",height_reference="sphere_1737400")
    extent=[-5240.,-20360.,22020.,6900.] if large else [17408,-5632,22528,-1024]
    app.store.update_task(tid,dict(task=dict(name=f"{len(names)} 景 · 坑缘试验",goal="dom",reference_dem=cfg),revision=1,
                                   region=rectangle("south",extent)))
    opts=dict(image_ids=ids,mode="ortho",resolution_m=spacing or (8. if large else 2.),confirm_calibrated=True)
    atomic_json(root/"inputs.json",dict(task=tid,ids=ids,names=names,extent=extent,options=opts))
    plan=app.production.plan(tid,opts)
    assert plan["runnable"],plan["blockers"]
    print("estimated workspace",plan["snapshot"]["budget"],"projection concurrency",plan.get("parallel_projections",1),flush=True)
    job=app.production.start(tid,dict(options=opts,hash=plan["hash"]))
    atomic_json(root/"binding.json",dict(task=tid,ids=ids,production=job["id"],names=names))
    print("run",job["id"],flush=True)


def check(root,mode):
    app=WorkbenchService(root/"app")
    ref=document(root/"binding.json")
    tid,rid=ref["task"],ref["production"]
    if mode=="resume":
        app.production.control(tid,rid,"resume")
    prev=None
    while True:
        from planetary_workbench.production import read_status
        state=read_status(app.production._run(tid,rid))
        if state["activity"]!=prev:
            prev=state["activity"]
            print(prev,flush=True)
        if state["status"]=="paused":
            print("pause checkpoint",len(state["completed"]),flush=True)
            return
        if state["status"] not in ACTIVE:
            state=app.production.detail(tid,rid)
            assert state["status"]=="succeeded" and not state["invalid_steps"],state["error"]
            break
        time.sleep(1)
    if mode=="project" or len(ref["ids"])>3:
        return
    ids=[]
    for step in state["completed"]:
        if step["kind"]=="camera":
            ids.append(app.production.register(tid,rid,step["id"])["product_id"])
    body=dict(ids=ids,guided=dict(run=rid))
    plan=app.control.preview(tid,body)
    assert plan["schedule"]["count"]==3
    run=app.control.start(tid,dict(body,reviewed=plan["reviewed"]))["id"]
    built=wait(lambda:next(s for s in app.control.history(tid) if s["id"]==run))
    version=built["versions"][0]["id"]
    ref.update(run=run,version=version)
    atomic_json(root/"binding.json",ref)
    net=app.control.detail(tid,run,version)
    print("fit / check",net["summary"]["reviewed"])
    for pair in net["schedule"]["pairs"]:
        print(pair["left"],pair["right"],pair.get("measured"),pair.get("held"),pair.get("failure"))
    assert net["summary"]["connected"] and not net["stale"] and not built["failed_pairs"]
    body=dict(version=version,options=dict(mode="joint",anchors=[0],surface_index=0))
    api=app.adjustments
    plan=api.preview(tid,run,body)
    job=api.start(tid,run,dict(body,reviewed=plan["reviewed"]))
    wait(lambda:next(s for s in api.history(tid,run) if s["id"]==job["id"]))
    result=api.detail(tid,run,job["id"])
    assert not result["stale"]
    print("relative",result["diagnostics"]["relative"]["check"]["groups"]["cross"]["common"])
    atomic_json(root/"binding.json",dict(ref,solution=result["binding"]))


if __name__=="__main__":
    p=ArgumentParser(description=__doc__)
    p.add_argument("root",type=Path)
    p.add_argument("--data",type=Path)
    p.add_argument("--dem",type=Path)
    p.add_argument("--large",action="store_true")
    p.add_argument("--spacing",type=float)
    p.add_argument("--mode",choices=["project","resume","match"],default="match")
    args=p.parse_args()
    root=args.root.resolve()
    if args.data:
        assert root.is_relative_to(Path(__file__).resolve().parents[1]/"tmp")
        prepare(root,args.data.resolve(),args.dem.resolve(),args.large,args.spacing)
    check(root,args.mode)
