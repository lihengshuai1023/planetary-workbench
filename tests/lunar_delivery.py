"""Deliver a selected real QA fixture to a new local scratch folder only."""
from pathlib import Path
import argparse
import json
import subprocess
import tempfile
import time

from planetary_workbench.service import WorkbenchService


def run(args):
    base=args.scratch.resolve()
    if args.fixture:
        ref=json.loads((base/(args.fixture+".json")).read_text())
        task,rid=ref["task"],ref["id"]
        base=base/"app"
    else:
        file=next(p for p in base.glob("production/*/*/state.json") if json.loads(p.read_text())["status"]=="succeeded")
        task,rid=file.parent.parent.name,file.parent.name
    service=WorkbenchService(base)
    try:
        def call(cmd,payload):
            return service.results.request(task,rid,"delivery_"+cmd,payload)
        choice=service.results.request(task,rid,"layers",{})
        key=args.step+"/product"
        setup=call("setup",dict(version=choice["version"],layer=key))
        options=dict(qgis=args.qgis,inputs=args.inputs,clouds=args.clouds,extras_ack=args.inputs or args.clouds or args.spots,
                     spots=args.spots,contour_m=args.contour,format=args.format)
        if args.planar:
            options["xy"]=next(c["id"] for c in setup["planar"] if c["kind"]==args.planar)
            options["xy_points"]=options["extras_ack"]=True
        if args.inspection:
            options["check"]=next(c["id"] for c in setup["checks"] if c["purpose"]==args.inspection)
        groups=[]
        for i,group in enumerate(setup["runs"]):
            if i and not args.all:
                continue
            names=[a["id"] for a in group["items"] if args.all or a["step"]==args.step]
            groups.append(dict(run=group["run"],version=group["version"],layers=names))
        folder=args.dest.resolve()
        plan=dict(version=choice["version"],layer=key,directory=str(folder),groups=groups,options=options)
        info=call("plan",plan)
        print(args.step,"layers",info["files"],"attachments",info["assets"],"peak",info["peak_bytes"])
        if not args.start:
            return
        current=call("start",dict(hash=info["hash"],plan=plan))
        status=""
        while current["status"]=="running":
            if current["activity"]!=status:
                status=current["activity"]
                print(current["percent"],status)
            time.sleep(.25)
            current=call("status",{})
        if current["status"]!="succeeded":
            raise RuntimeError(current)
        print("Readback",current["proof"],current["count"],current["bytes"])
        path=Path(current["path"])
        assert path.parent==folder
        files=[f for f in path.rglob("*") if f.is_file()]
        assert len(files)==current["count"]
        for f in files:
            if f.suffix in (".json",".html",".csv") and f.parent.name!="inputs":
                content=f.read_bytes()
                for private in [str(base).encode(),str(path).encode(),b"/home/",b"/tmp/",b"stdout_tail",b"stderr_tail"]:
                    assert private not in content,(f,private)
        print("Verified",path)
        subprocess.run(["sha256sum","--check","--quiet","SHA256SUMS"],check=True,cwd=path)
        return path
    finally:
        service.results.close()


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("scratch",type=Path)
    p.add_argument("step")
    p.add_argument("dest",type=Path)
    p.add_argument("--fixture")
    p.add_argument("--planar",choices=("relative","dependent","tune","check"))
    p.add_argument("--format",choices=("tif","cog","none"),default="cog")
    p.add_argument("--contour",type=float)
    p.add_argument("--inspection",choices=("check","tune"))
    for key in ("qgis","inputs","clouds","spots","all","start"):
        p.add_argument("--"+key,action="store_true")
    run(p.parse_args())
