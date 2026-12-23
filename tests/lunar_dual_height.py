"""Exercise the laser-only height constraint on an isolated lunar_dual project.

Use the same unmodified calibrated cameras, fit tracks and fit-selected anchor as
the nominal joint solution. Never open any final laser residuals or alter its
binding.json. A successful solution gets its own version reference.
"""
from argparse import ArgumentParser
from pathlib import Path
import re

from lunar_joint import wait
from planetary_workbench.auditstate import atomic_json
from planetary_workbench.production import document,digest
from planetary_workbench.joint_adjustment import frozen
from planetary_workbench.service import WorkbenchService


def verify_source(root,b):
    assert len(b["originals"])==len(b["ids"])>=4
    for name,stamp in b["originals"].items():
        path=Path(name)
        assert digest(path)==stamp
        with path.open("rb") as cube:
            text=cube.read(128*1024).split(b"\nEnd\n")[0].decode("latin1")
        label=re.sub(r"-\s*\n\s*","",text.lower())
        for kernel in ("moon_080317.tf","moon_assoc_me.tf","moon_pa_de421_1900-2050.bpc"):
            assert kernel in label,(path.name,kernel)
    print("source digests and lunar orientation verified")
    ref=document(root/"laser.json")
    folder=root/"app"/"laser"/b["task"]/"datasets"/ref["collection"]
    meta=document(folder/"index.json")
    assert meta["kind"]=="ode" and meta["frame"]=="RDR_product"
    assert meta["area"]["radius_m"]==1737400
    split=document(folder/"frozen.json")
    assert split["reviewed"]==ref["reviewed"]
    return ref,split


def run(args):
    root=args.root.resolve()
    assert root.is_relative_to((Path(__file__).parents[1]/"tmp/v025-check").resolve())
    app=WorkbenchService(root/"app")
    b=document(root/"binding.json")
    tid,ident=b["task"],b["run"]
    api=app.adjustments
    split,frozen_data=verify_source(root,b)
    cfg=dict(**split,frame_confirmed=True,motion=args.motion,seed=args.seed)
    if args.floor is not None:
        cfg.update(floor_m=args.floor)
    if args.radius is not None:
        cfg.update(radius_m=args.radius)
    opts=dict(mode="joint",anchors=[],surface_index=0,height=cfg)
    if args.iterations is not None:
        opts["max_iterations"]=args.iterations
    body=dict(version=b["version"],options=opts)
    plan=api.preview(tid,ident,body)
    fit=plan["laser"]["control"]
    assert fit==frozen_data["summary"]["control"]
    print("control-only orbit and spot counts",fit["orbits"],fit["points"])
    path=root/(args.name+".json")
    assert path.parent==root and re.fullmatch("[a-zA-Z0-9-]+",args.name)
    if args.start:
        assert not path.exists()
        job=api.start(tid,ident,dict(body,reviewed=plan["reviewed"]))
        atomic_json(path,dict(task=tid,run=ident,id=job["id"],version=b["version"]))
    if not path.exists():
        return
    saved=document(path)
    wait(lambda:next(s for s in api.history(tid,ident) if s["id"]==saved["id"]))
    detail=api.detail(tid,ident,saved["id"])
    assert not detail["stale"]
    group=detail["groups"][0]
    height=group["height"]
    base=api.detail(tid,ident,b["solution"]["id"])
    assert group["anchor"]==base["groups"][0]["anchor"]
    print("anchor",group["anchor"],"supported",height["supported"])
    for key in ("unconstrained","constrained"):
        g=height[key]
        print(key,g["status"],g["fit_pixel"]["rmse"],g["height"],g["translation_m"])
    print("common",height["common"])
    print("camera readback errors",[c["adjustment"]["error_px"] for c in detail["cameras"]])
    assert height["constrained"]["status"]=="converged"
    verified=frozen(app.store.data_dir,tid,detail["binding"],b["ids"],full=True)
    assert len(verified["updated"])==len(b["ids"]) and all(c["adjust_path"] for c in verified["updated"])
    assert detail["binding"]!=b["solution"]
    for key in ("tune",):
        row=detail["diagnostics"]["relative"].get(key,{})
        print(key,str(row.get("groups",{}).get("cross"))[:600])
    assert document(root/"binding.json")==b
    atomic_json(path,dict(saved,solution=detail["binding"]))


if __name__=="__main__":
    p=ArgumentParser(description=__doc__)
    p.add_argument("root",type=Path)
    p.add_argument("--start",action="store_true")
    p.add_argument("--motion",choices=["xyz","transverse"],default="xyz")
    p.add_argument("--seed",choices=["rays","shape"],default="rays")
    p.add_argument("--floor",type=float)
    p.add_argument("--radius",type=float)
    p.add_argument("--iterations",type=int)
    p.add_argument("--name",default="laser-solution")
    run(p.parse_args())
