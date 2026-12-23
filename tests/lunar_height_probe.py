"""Isolated fit-only diagnostic for a native bundle. Creates no solution binding."""
from argparse import ArgumentParser
import json
from pathlib import Path
import sys


def prepare(root,folder):
    from planetary_workbench import camera_native as native, joint_model as model, height_solution
    from planetary_workbench.production import document
    from planetary_workbench.auditstate import atomic_json
    from planetary_workbench.control_network import _version,_state
    from planetary_workbench.service import WorkbenchService
    app=WorkbenchService(root/"app")
    b=document(root/"binding.json")
    item=document(root/"laser-solution.json")
    tid,ident=b["task"],b["run"]
    run=app.control._folder(tid,ident)
    original=document(run/"solutions"/item["id"]/"plan.json")
    plan=app.adjustments.plan(tid,ident,dict(version=b["version"],options=original["options"]))
    net,digest=_version(run,_state(run),plan["version"])
    assert digest==plan["network_sha256"]==original["network_sha256"]
    groups,_=model.partition(model.tracks(net),plan["cameras"],plan["options"])
    assert len(groups)==1
    cfg=groups[0]
    folder.mkdir(exist_ok=False)
    runtime=native.Runtime(folder,plan["runtime"])
    runtime.build()
    height_solution.prepare(runtime,plan,root/"app")
    local=folder/"g"
    local.mkdir()
    for i in cfg["ids"]:
        path=local/f"scene-{i}.cub"
        native.private_copy(net["images"][i],path,runtime.poll)
        if plan["surface"]["label"]!=plan["cameras"][i]["shape"]:
            runtime.change_surface(path,plan["surface"])
    measurements,_=height_solution.group_request(cfg,model.tracks(net),plan)
    atomic_json(local/"measurements.json",measurements)
    atomic_json(local/"held.json",[])
    print(len(measurements["fit"]),"fitted tracks; omitted all holdouts")


def analyse(args):
    import numpy as np
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
    from planetary_workbench import height_solver as h
    controls=np.load("../control.npy",mmap_mode="r",allow_pickle=False)
    req=json.loads(Path("measurements.json").read_text())
    cfg=req["params"]
    cfg["motion"]=args.motion
    cfg["seed"]=args.seed
    if args.seed=="shape":
        seeds=json.loads(Path("fit-start.json").read_text())
        for row in req["fit"]:
            row["start_xyz"]=seeds[row["id"]]
    if args.radius:
        cfg.update(radius_m=args.radius)
    if args.iterations:
        cfg.update(max_iterations=args.iterations)
    fit=req["fit"]
    if args.exclude:
        omit=set(args.exclude)
        fit[:]=[p for p in fit if p["id"] not in omit]
    n=len(fit)
    members=[tuple(row[0] for row in p["measures"]) for p in fit]
    index=[(i,r) for i,p in enumerate(fit) for r in p["measures"]]
    t=np.array([i for i,_ in index])
    scenes=np.array([r[0] for i,r in index])
    xy=np.array([r[1:3] for i,r in index])
    with h.Cameras(Path("../height_camera").resolve(),req["names"]) as cam:
        rays=cam.evaluate("R",scenes,xy)
        xyz,k=h.triangulate(rays,t,n)
        lam=h.Layout(t,scenes,len(req["names"]),req["anchor"])
        if args.motion=="transverse":
            lam.use_transverse(rays)
        xyz,shift=h.initialization(fit,xyz,rays,lam,cfg)
        if shift is not None:
            print("starting translation",shift,"length",h.norm(shift))
        terrain=h.ControlSurface(xyz,req["proj"],controls,cfg)
        height=terrain.evaluate(xyz,strict=False)[0]
        print("shots",len(controls),terrain.counts,"anchor",req["anchor"])
        for g in sorted(set(members)):
            keep=[j for j in range(n) if members[j]==g]
            print(g,len(keep),"condition",np.median(k[keep]),"nominal height gap",h.stats(height[keep]))
        for j in np.argsort(-np.abs(np.nan_to_num(height)))[:6]:
            print("point",fit[j]["id"],members[j],k[j],height[j],terrain.clearance[j])
        if args.linear:
            w=np.array([r[3:] for i,r in index])
            b=h.Bundle(cam,lam,xy,w,terrain,cfg)
            norm=b.linearize(xyz,np.zeros((len(req["names"]),3)) if shift is None else shift,True,cfg["diff_m"])[1]
            print("diagnostics",lam.diagnostics(norm))
            for mu in (0.,1.e-6,1.e-4,1.e-3):
                dt,dp=lam.step(norm,mu)
                from planetary_workbench.height_surface import mapping
                pos=mapping(xyz+dp,req["proj"])[0]
                offsets=h.norm(pos-terrain.origin)
                print("probe",mu,"scenes",lam.free,"shift",h.norm(dt),"max xyz",max(h.norm(dp)),
                      "beyond",sum(offsets>terrain.clearance))
                if not mu:
                    for group in sorted(set(members)):
                        sel=np.array([g==group for g in members])
                        print(group,"xy",np.percentile(offsets[sel],[10,50,90]),"outside",
                              sum(offsets[sel]>terrain.clearance[sel]))
        if args.fit:
            solve=h.Bundle.solve
            def trace(self,init,enabled,progress):
                outcome=solve(self,init,enabled,progress)
                s=outcome["summary"]
                m=h.norm(outcome["xyz"]-init)
                i=int(np.argmax(m))
                print("constrained",enabled,s["status"],s["limits"],"xyz",m[i],members[i],fit[i]["id"],
                      "cam",h.norm(outcome["t"]),"outside",self.surface.outside.sum(),
                      "step",s["history"][-1].get("probe"),"end",s["history"][-1]["trials"][-1],flush=True)
                return outcome
            h.Bundle.solve=trace
            # Use the regular native code, including the convergence and
            # readback checks, but no stored validation shots or images.
            report=h.run(cam,req,controls)
            print("same ctrl",report["common"],report.get("supported"))


def prepare_starts(folder,root):
    # Use unmodified cameras and fit rows only. Recheck both image coordinates.
    import csv
    from planetary_workbench import joint_diagnostics as metrics
    from planetary_workbench.production import document
    from planetary_workbench.auditstate import atomic_json
    b=document(root/"binding.json")
    base=root/"app"/"control"/b["task"]/b["run"]/"solutions"/b["solution"]["id"]
    sol=document(base/"solution.json")
    req=document(folder/"g"/"measurements.json")
    ids=[im["product_id"] for im in sol["cameras"]]
    coords={(p["id"],m[0]):m[1:3] for p in req["fit"] for m in p["measures"]}
    rays={}
    with (base/"output"/"rays.csv").open(encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            if r["purpose"]!="fit" or r["stage"]!="before":
                continue
            key=r["point_id"],ids.index(r["product_id"])
            assert [float(r[c]) for c in ["sample_zero","line_zero"]]==coords[key]
            rays[key]=[0,0]+[float(r[c+"_m"]) for c in "xyz"]
    meta,project=metrics.projection(list(rays.values()))
    assert req["anchor"]==sol["groups"][0]["anchor"]
    group=dict(ids=list(range(len(ids))),tracks={p["id"]:[r[0] for r in p["measures"]] for p in req["fit"]})
    baseline=dict(balanced=dict(offsets={int(k):v for k,v in sol["benchmark"][0]["balanced"]["offsets"].items()}))
    positions=metrics.shape_seeds(group,rays,{k:project(v) for k,v in rays.items()},meta,baseline)
    atomic_json(folder/"g"/"fit-start.json",positions)


if __name__=="__main__":
    parser=ArgumentParser(description=__doc__)
    parser.add_argument("root",type=Path)
    parser.add_argument("--prepare",action="store_true")
    parser.add_argument("--native",action="store_true")
    parser.add_argument("--linear",action="store_true")
    parser.add_argument("--fit",action="store_true")
    parser.add_argument("--motion",choices=["xyz","transverse"],default="xyz")
    parser.add_argument("--seed",choices=["rays","shape"],default="rays")
    parser.add_argument("--radius",type=float)
    parser.add_argument("--iterations",type=int)
    parser.add_argument("--exclude",nargs="+")
    args=parser.parse_args()
    root=args.root.resolve()
    assert root.is_relative_to(Path(__file__).resolve().parents[1]/"tmp/v025-check")
    folder=root/"height-probe"
    if args.prepare:
        prepare(root,folder)
    if args.native:
        import os
        os.chdir(folder/"g")
        analyse(args)
    else:
        from planetary_workbench.camera_native import Runtime
        from planetary_workbench.height_native import describe
        from planetary_workbench.service import WorkbenchService
        if args.seed=="shape":
            assert not args.exclude
            prepare_starts(folder,root)
        env=WorkbenchService(root/"app").environment()
        runtime=Runtime(folder,describe(env))
        runtime.env.update(OPENBLAS_NUM_THREADS="1",OMP_NUM_THREADS="1")
        flags=[x for x in sys.argv[2:] if x!="--prepare"]
        print(runtime.run([str(runtime.prefix/"bin/python"),"-I","-B","-u",str(Path(__file__).resolve()),str(root),
                           "--native",*flags],"inspection",timeout=1800))
