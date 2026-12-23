"""Reproject original same-version cameras on the frozen lunar_fusion.py terrain."""
import argparse
from pathlib import Path
from lunar_pairs import follow
from planetary_workbench.auditstate import atomic_json
from planetary_workbench.production import document
from planetary_workbench.service import WorkbenchService


def run(root,args):
    link=document(root/(args.name+".json"))
    app=WorkbenchService(root/"app")
    tid=link["task"]
    parent=app.production.detail(tid,link["id"])
    assert parent["status"]=="succeeded"
    ids=[i["id"] for i in parent["snapshot"]["images"]]
    opts=dict(mode="final_ortho",parent_id=link["id"],image_ids=ids,surface=args.surface,
              resolution_m=args.resolution,trace_m=args.trace)
    if args.sun:
        opts["sun_m"]=args.sun
    if args.tile:
        opts.update(tile_size=args.tile)
    plan=app.production.plan(tid,opts)
    print(plan["hash"],plan["snapshot"]["budget"])
    assert plan["runnable"],plan["blockers"]
    if not args.start:return
    started=app.production.start(tid,dict(options=opts,hash=plan["hash"]))
    print("run",started["id"])
    state=follow(app,tid,started["id"])
    print(state["status"],state.get("error"))
    assert state["status"]=="succeeded" and not state["invalid_steps"]
    completed=[r for r in state["completed"] if r["kind"]=="ortho"]
    assert len(completed)==len(ids)
    for r in completed:
        result=r["result"]
        print(result["terrain_support"])
        assert result["terrain_support"]["available"]==result["raster"]["valid_pixels"]
        if args.sun:
            light=result["terrain_support"]["solar"]
            assert light["positions"]>=2 and light["usable"]>0
            assert sum(light["counts"].values())==result["raster"]["valid_pixels"]
            assert {"illumination","sun_margin","sun_samples"}<={f["role"] for f in r["files"]}
        assert result["camera_binding"]==parent["snapshot"]["camera_solution"]["binding"]
        assert result["terrain_sha256"]==next(f["sha256"] for f in parent["completed"][-1]["files"]
                                                if f["role"]==args.surface)
    atomic_json(root/(args.output+".json"),dict(task=tid,id=started["id"],hash=plan["hash"]))


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root",type=Path)
    parser.add_argument("--start",action="store_true")
    parser.add_argument("--tile",type=int)
    parser.add_argument("--surface",default="product")
    parser.add_argument("--resolution",default=4,type=float)
    parser.add_argument("--trace",default=120,type=float)
    parser.add_argument("--sun",default=0.,type=float)
    parser.add_argument("--name",default="fusion-strict")
    parser.add_argument("--output",default="final-ortho")
    args=parser.parse_args()
    run(args.root.resolve(),args)

