"""Re-run a QA reference ortho with local camera / Sun diagnostics.

Use only on the isolated scratch library. Never mutate the parent version.
"""
from argparse import ArgumentParser
from pathlib import Path
from lunar_pairs import follow
from planetary_workbench.auditstate import atomic_json
from planetary_workbench.production import document
from planetary_workbench.service import WorkbenchService


def run(base,args):
    link=document(base/(args.name+".json"))
    tid=link["task"]
    rid=args.run_id or link.get("parent",link["id"])
    app=WorkbenchService(base/"app")
    before=app.production.detail(tid,rid)
    original=before["snapshot"]
    assert before["status"]=="succeeded" and original["options"]["mode"] in ("ortho","dom")
    opts=dict(original["options"],sun_m=args.sun,trace_m=args.trace)
    plan=app.production.plan(tid,opts)
    assert plan["runnable"],plan["blockers"]
    snap=plan["snapshot"]
    for key in ("region","reference","camera_solution"):
        assert snap.get(key)==original.get(key),key
    for key in ("width","height","extent","proj","resolution_m"):
        assert snap["grids"]["output"][key]==original["grids"]["output"][key],key
    print("plan",plan["hash"],snap["budget"],snap["grids"]["output"]["reference_padding"])
    if not args.start:
        return
    child=app.production.start(tid,dict(options=opts,hash=plan["hash"]))
    print("run",child["id"])
    final=follow(app,tid,child["id"])
    assert final["status"]=="succeeded" and not final["invalid_steps"],final.get("error")
    done=final["completed"]
    reference=next(v for v in done if v["kind"]=="reference")
    sha=next(v["sha256"] for v in reference["files"] if v["role"]=="product")
    for item in done:
        if item["kind"]!="ortho":
            continue
        info=item["result"]
        h=info["terrain_support"]
        assert info["terrain_sha256"]==sha and info["surface"]=="reference_dem"
        assert h["terrain_source"]=="reference" and h["fill_history"]=="unknown"
        assert h["available"]==info["raster"]["valid_pixels"]
        if args.trace:
            assert h["trace"]["usable"]>0
        if args.sun:
            s=h["solar"]
            assert sum(s["counts"].values())==h["available"] and s["checked"]>=2
        if original.get("camera_solution"):
            assert info["camera_binding"]==original["camera_solution"]["binding"]
        print(item["id"],h)
    assert app.production.detail(tid,rid)["completed"]==before["completed"]
    atomic_json(base/(args.output+".json"),dict(task=tid,id=child["id"],hash=plan["hash"],baseline=rid))


if __name__=="__main__":
    p=ArgumentParser(description=__doc__)
    p.add_argument("base",type=Path)
    p.add_argument("--name",default="adaptive-3")
    p.add_argument("--run-id")
    p.add_argument("--sun",type=float,default=240.)
    p.add_argument("--trace",type=float,default=120.)
    p.add_argument("--start",action="store_true")
    p.add_argument("--output",default="reference-sun")
    opts=p.parse_args()
    run(opts.base.resolve(),opts)
