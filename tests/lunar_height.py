"""Opt-in native ShadowCam replay in a private task and optional ODE acquisition.

Requires explicit input folders. Only the anonymous Moon bbox and official
catalog requests are sent to NASA when --fetch is specified.
"""
from argparse import ArgumentParser
import csv
import hashlib
import io
import os
from pathlib import Path
import time

from lunar_joint import wait
from planetary_workbench.service import WorkbenchService
from planetary_workbench.auditstate import atomic_json
from planetary_workbench.production import digest,document
from planetary_workbench.polar_rectangle import rectangle


def setup(root):
    root.mkdir(parents=True,exist_ok=False)
    app=WorkbenchService(root/"app")
    app.dependencies.configure(dict(prefix=os.environ["PLANETARY_TEST_ISIS_PREFIX"],
                                    isisdata=os.environ["PLANETARY_TEST_ISISDATA"]))
    t=app.store.create_task(dict(name="三景 · 高程约束局部复算"))
    task=app.store.update_task(t["id"],dict(task=dict(name=t["name"]),revision=1,
        region=rectangle("south",[19850,-21800,25300,-16300])))
    atomic_json(root/"binding.json",dict(task=task["id"]))


def network(root,data,inputs):
    import numpy as np
    app=WorkbenchService(root/"app")
    ref=document(root/"binding.json")
    tid=ref["task"]
    manifest=document(data/"current_nominal_cube_label_inventory.json")
    paths=[inputs/Path(k).name for k in sorted(manifest)]
    obs=np.load(data/"fresh_nominal_rays_and_triangulation.npz",allow_pickle=False)
    assert len(paths)==3 and obs["held"].sum()==208
    ids=[];hashes=[]
    for p,v in zip(paths,map(manifest.get,sorted(manifest))):
        with p.open("rb") as f:
            assert hashlib.sha256(f.read(v["label_bytes_read"]).rstrip(b"\r\n")).hexdigest()==v["label_sha256"]
        assert p.stat().st_size==v["file_bytes"]
        app.catalog.import_path(tid,str(p),imported_ids=ids)
        hashes.append(digest(p))
    assert len(set(ids))==3
    text=io.StringIO(newline="")
    w=csv.writer(text)
    w.writerow(["point_id","image_id","sample_1based","line_1based","purpose","source","image_sha256"])
    for i,track in enumerate(obs["observations"]):
        for j,(x,y) in enumerate(track):
            w.writerow([f"k{i:04d}",ids[j],x+1,y+1,"check" if obs["held"][i] else "fit","native",hashes[j]])
    (root/"measurements.csv").write_text(text.getvalue())
    run=app.control.start_import(tid,dict(ids=ids,csv=text.getvalue()))
    state=wait(lambda:next(s for s in app.control.history(tid) if s["id"]==run["id"]))
    version=state["versions"][0]["id"]
    net=app.control.detail(tid,run["id"],version)
    assert not net["stale"] and net["summary"]["connected"]
    print("tracks",net["summary"]["reviewed"],flush=True)
    assert len(net["points"])==546 and net["summary"]["reviewed"]["check"]==208
    atomic_json(root/"network.json",dict(run=run["id"],version=version,ids=ids,sha256=hashes))


def synthetic(root,archive):
    """Artificial track numbers sampling the old grid. Plumbing test only."""
    import numpy as np
    from pyproj import Proj
    from planetary_workbench.laser_geometry import Area
    grid=np.load(archive/"local_LOLA_80m_height.npz",allow_pickle=False)
    a=Area(rectangle("south",[19850,-21800,25300,-16300]),350)
    p=Proj(a.grid["proj"])
    x,res,_,y,_,neg=grid["geotransform"]
    dest=root/"synthetic.csv"
    with dest.open("w") as f:
        w=csv.writer(f)
        w.writerow(["point_id","longitude","latitude","height_m","orbit","quality"])
        for j,i in zip(*np.where(grid["valid"])):
            lon,lat=p(x+(i+.5)*res,y+(j+.5)*neg,inverse=True)
            w.writerow([f"sample_{j}_{i}",lon,lat,grid["height_m"][j,i],100+int(i),0])
    return dest


def acquire(root,indices,simulation=None,budget=128000000):
    app=WorkbenchService(root/"app")
    tid=document(root/"binding.json")["task"]
    api=app.laser
    def run(name,body):
        s=api.submit(tid,name,body)
        stage=""
        while s["running"]:
            if s["stage"]!=stage:
                stage=s["stage"]
                print(stage,flush=True)
            time.sleep(.5)
            s=api.status(tid)
        assert s.get("result"),s.get("error")
        return s["result"]
    # A bounded test of the public archive; never fetch a global XYZ table.
    cfg=dict(revision=2,kind="ode",buffer_m=350,margin_m=120,online_orbits=True,max_bytes=budget)
    if indices:
        cfg.update(online_orbits=False,nrb=str((indices/'orbits.nrb').resolve()),index=str((indices/'rdrindex.tab').resolve()))
    if simulation:
        cfg.update(kind="csv",online_orbits=False,frame="MOON_ME_DE421",path=str(synthetic(root,simulation)))
    p=run("estimate",cfg)
    print(p)
    assert p["budget_ok"] and p["total"]<=32
    item=run("acquire",dict(reviewed=p["reviewed"]))
    print("point status",item["stats"])
    body=dict(collection=item["id"],options=dict(tune=10,check=20,seed=4242))
    split=run("partition",body)
    for k,v in split["summary"].items():print(k,v["orbits"],v["core"])
    held=run("freeze",dict(body,reviewed=split["reviewed"]))
    atomic_json(root/"laser.json",dict(collection=item["id"],reviewed=held["reviewed"]))


def adjust(root,solve,sim):
    app=WorkbenchService(root/"app")
    tid=document(root/"binding.json")["task"]
    api=app.adjustments
    net=document(root/"network.json")
    ident=net["run"]
    cfg=dict(**document(root/"laser.json"),frame_confirmed=True)
    if sim:
        cfg.update(radius_m=300.,floor_m=30.)
    if solve:
        body=dict(version=net["version"],options=dict(height=cfg,anchors=[0]))
        plan=api.preview(tid,ident,body)
        print(plan["laser"]["control"]["points"],"shots",flush=True)
        job=api.start(tid,ident,dict(body,reviewed=plan["reviewed"]))
        state=wait(lambda:next(s for s in api.history(tid,ident) if s["id"]==job["id"]))
    else:
        state=next(s for s in api.history(tid,ident) if s["status"]=="succeeded")
    detail=api.detail(tid,ident,state["id"])
    assert not detail["stale"]
    print("cameras",[r["adjustment"]["error_px"] for r in detail["cameras"]])
    g=detail["groups"][0]["height"]
    for c in ("unconstrained","constrained"):
        print(c,g[c]["status"],g[c]["fit_pixel"]["rmse"],g[c]["height"],g[c]["translation_m"])
    print("support",g["supported"])
    print("common height",g["common"])
    print("held",[(t["pair"],t["common"],t["degrees"]["median"],t["constrained"]["shared"].get("rmse")) for t in g["third_view"]])
    assert all(item["common"]==208 for item in g["third_view"])
    assert g["constrained"]["status"]=="converged"
    from planetary_workbench.joint_adjustment import frozen
    refs=frozen(app.store.data_dir,tid,detail["binding"],net["ids"],full=True)
    assert len(refs["updated"])==3 and all(r["adjust_path"] for r in refs["updated"])
    for name in detail["exports"]:
        assert api.export(tid,ident,state["id"],name).startswith(bytes.fromhex("efbbbf"))
    atomic_json(root/"verified.json",detail["binding"])


def production(root,mode):
    from planetary_workbench.production import ACTIVE
    app=WorkbenchService(root/"app")
    tid=document(root/"binding.json")["task"]
    ids=document(root/"network.json")["ids"]
    body=dict(mode=mode,image_ids=ids[:2],resolution_m=4.,camera_solution=document(root/"verified.json"),
              confirm_calibrated=True)
    if mode=="stereo_dom":
        body.update(dem_resolution_m=10.,auto_margin=192)
    p=app.production.plan(tid,body)
    assert p["runnable"],p["blockers"]
    item=app.production.start(tid,dict(options=body,hash=p["hash"]))
    print("run",item["id"],flush=True)
    stage=""
    while True:
        state=app.production.detail(tid,item["id"])
        if state["activity"]!=stage:
            stage=state["activity"]
            print(stage,flush=True)
        if state["status"] not in ACTIVE:break
        time.sleep(.75)
    assert state["status"]=="succeeded" and not state["invalid_steps"],state.get("error")
    for step in state["completed"]:
        print(step["kind"],[(item["role"],item["size"]) for item in step["files"]],flush=True)
        if step["kind"]=="camera":
            assert step["result"]["camera_method"]=="asp_translation"
            assert any(item["role"]=="camera_adjustment" for item in step["files"])
        if step["kind"]=="stereo":
            assert all(r["corrected_count"]>=3 for r in step["result"]["locations"])


def main():
    p=ArgumentParser(description=__doc__)
    p.add_argument("root",type=Path)
    p.add_argument("--data",type=Path)
    p.add_argument("--inputs",type=Path)
    p.add_argument("--fetch",action="store_true")
    p.add_argument("--indices",type=Path)
    p.add_argument("--budget",type=int,default=128000000,help="Download limit in bytes")
    p.add_argument("--init",action="store_true")
    p.add_argument("--simulate",type=Path)
    p.add_argument("--solve",action="store_true")
    p.add_argument("--produce",choices=("geometry","stereo_dom"))
    p.add_argument("--verify",action="store_true")
    args=p.parse_args()
    root=args.root.resolve()
    if args.init:setup(root)
    if args.data:network(root,args.data,args.inputs)
    if args.fetch or args.simulate:acquire(root,args.indices,args.simulate,args.budget)
    if args.solve or args.verify:adjust(root,args.solve,(root/"synthetic.csv").exists())
    if args.produce:production(root,args.produce)


if __name__=="__main__":
    main()
