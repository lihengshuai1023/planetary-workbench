"""Opt-in co-located NAC and ShadowCam replay. All generated data live under a new scratch project."""
import argparse
from pathlib import Path
import os

from lunar_joint import wait
from lunar_pairs import follow
from planetary_workbench.production import document, digest
from planetary_workbench.auditstate import atomic_json
from planetary_workbench.polar_rectangle import rectangle
from planetary_workbench.service import WorkbenchService

# Historical *test* region. No image paths or production thresholds are inferred.
CORE = [21580.,-20048.,23580.,-18048.]


def prepare(root,files,dem,extent):
    assert len(files)>=4 and all(f.is_file() for f in [*files,dem])
    root.mkdir(parents=True,exist_ok=False)
    app=WorkbenchService(root/"app")
    prefix=os.environ["PLANETARY_TEST_ISIS_PREFIX"]
    app.dependencies.configure(dict(prefix=prefix,isisdata=os.environ["PLANETARY_TEST_ISISDATA"]))
    tid=app.store.create_task(dict(name="双源同区 · 独立测试"))["id"]
    ids=[]
    for file in files:
        result=app.catalog.import_path(tid,str(file),imported_ids=ids)
        assert result["added"]==1,result
    dems=[]
    app.catalog.import_path(tid,str(dem),imported_ids=dems)
    app.catalog.inspect_raster(tid,dems[0],prefix)
    cfg=dict(product_id=dems[0],height_units="m",height_reference="sphere_1737400")
    task=app.store.update_task(tid,dict(revision=1,region=rectangle("south",extent),
                               task=dict(name="双源同区 · 独立测试",goal="dom",reference_dem=cfg)))
    ref=dict(task=tid,source_ids=ids,revision=task["revision"],extent=extent,
             originals={str(f):digest(f) for f in files})
    atomic_json(root/"binding.json",ref)
    app.catalog.select(tid,ids)
    return app,ref


def project(root,app,ref,spacing):
    tid=ref["task"]
    opts=dict(image_ids=ref["source_ids"],mode="ortho",resolution_m=spacing,confirm_calibrated=True)
    plan=app.production.plan(tid,opts)
    assert plan["runnable"],plan["blockers"]
    print("coarse orthos",plan["hash"],plan["snapshot"]["budget"])
    job=app.production.start(tid,dict(options=opts,hash=plan["hash"]))
    ref.update(production=job["id"])
    atomic_json(root/"binding.json",ref)
    state=follow(app,tid,job["id"])
    assert state["status"]=="succeeded" and not state["invalid_steps"],state["error"]


def network(root,app,ref):
    tid,rid=ref["task"],ref["production"]
    state=app.production.detail(tid,rid)
    assert state["status"]=="succeeded" and not state["invalid_steps"],state["error"]
    ids=[app.production.register(tid,rid,row["id"])["product_id"]
         for row in state["completed"] if row["kind"]=="camera"]
    assert len(ids)==len(ref["source_ids"])
    body=dict(ids=ids,guided=dict(run=rid,options=dict(methods=["rootsift","kaze","phase"],block=256)))
    plan=app.control.preview(tid,body)
    print("scheduled",plan["schedule"]["count"])
    run=app.control.start(tid,dict(body,reviewed=plan["reviewed"]))["id"]
    state=wait(lambda:next(s for s in app.control.history(tid) if s["id"]==run))
    version=state["versions"][0]["id"]
    ref.update(ids=ids,run=run,version=version)
    atomic_json(root/"binding.json",ref)
    net=app.control.detail(tid,run,version)
    print("fit / test",net["summary"]["reviewed"])
    for pair in net["schedule"]["pairs"]:
        print(pair["left"],pair["right"],pair.get("measured"),pair.get("held"),pair.get("failure"))
    assert net["summary"]["connected"] and not net["stale"]


def solve(root,app,ref,anchor):
    tid,run=ref["task"],ref["run"]
    api=app.adjustments
    body=dict(version=ref["version"],options=dict(mode="joint",anchors=[] if anchor<0 else [anchor],surface_index=0))
    plan=api.preview(tid,run,body)
    print("joint adjustment",plan["warnings"])
    job=api.start(tid,run,dict(body,reviewed=plan["reviewed"]))
    wait(lambda:next(s for s in api.history(tid,run) if s["id"]==job["id"]))
    detail=api.detail(tid,run,job["id"])
    assert not detail["stale"]
    print("check",detail["diagnostics"]["relative"]["check"]["groups"]["cross"])
    if previous:=ref.get("solution"):
        ref.setdefault("compared",[]).append(previous)
    ref.update(solution=detail["binding"])
    atomic_json(root/"binding.json",ref)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("root",type=Path)
    p.add_argument("--files",type=Path,nargs="+",help="calibrated camera cubes, NAC with 5 m shape first")
    p.add_argument("--dem",type=Path,help="verified LOLA 5 m south polar GeoTIFF")
    p.add_argument("--extent",type=float,nargs=4,default=CORE)
    p.add_argument("--spacing",type=float,default=2.)
    p.add_argument("--anchor",type=int,default=-1,help="zero-based anchor or -1 for automatic fit-only selection")
    p.add_argument("--steps",nargs="+",choices=["project","network","solve"],default=["project"])
    args=p.parse_args()
    root=args.root.resolve()
    if args.files:
        app,ref=prepare(root,[f.resolve() for f in args.files],args.dem.resolve(),args.extent)
    else:
        ref=document(root/"binding.json")
        assert ref["originals"]
        app=WorkbenchService(root/"app")
    if "project" in args.steps:
        project(root,app,ref,args.spacing)
    if "network" in args.steps:
        network(root,app,ref)
    if "solve" in args.steps:
        solve(root,app,ref,args.anchor)
    assert all(digest(Path(f))==d for f,d in ref["originals"].items())
    print("source hashes unchanged")
