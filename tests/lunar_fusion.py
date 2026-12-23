"""Opt-in integration on the independent scratch project populated by lunar_pairs.py."""
import argparse
from pathlib import Path

from lunar_pairs import follow
from planetary_workbench.auditstate import atomic_json
from planetary_workbench.production import document
from planetary_workbench.service import WorkbenchService


def run(root,args):
    link=document(root/"pair-batch.json")
    app=WorkbenchService(root/"app")
    parent=app.production.detail(link["task"],link["id"])
    assert parent["status"]=="succeeded"
    rows=[p["id"] for p in parent["pair_results"] if p["status"]=="succeeded"]
    opts=dict(mode="terrain_fusion",parent_id=link["id"],pair_ids=rows,min_angle=5,
              conflict_m=10,cell_pixels=16,pixel_sigma=.5)
    if args.strict:
        opts.update(maximum_lr=1,maximum_ray_error=3,min_points=2,align="vertical",interpolate_m=35.)
    if args.lola:
        opts.update(use_lola=True,fill_lola=True)
    result=app.production.plan(link["task"],opts)
    print(result["hash"],result["snapshot"]["budget"])
    assert result["runnable"],result["blockers"]
    if not args.start:
        return
    started=app.production.start(link["task"],dict(options=opts,hash=result["hash"]))
    state=follow(app,link["task"],started["id"])
    print(state["status"],state.get("error"),started["id"])
    assert state["status"]=="succeeded" and not state["invalid_steps"]
    steps=state["completed"]
    data=steps[-1]["result"]
    assert data["fusion"]["histogram"]["disjoint"][1]==data["fusion"]["stereo"]["valid_pixels"]
    assert data["fusion"]["histogram"]["pairs"][2]>0
    assert sum(s["result"]["screening"]["geometry"]["angle"]["n"] for s in steps[:-1])>0
    print(data["fusion"])
    print(data["raster"])
    label="fusion"+("-strict" if args.strict else "")+("-lola" if args.lola else "")
    atomic_json(root/((args.label or label)+".json"),dict(task=link["task"],id=started["id"],hash=result["hash"]))


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root",type=Path)
    parser.add_argument("--label")
    for key in ["start","strict","lola"]:
        parser.add_argument("--"+key,action="store_true")
    args=parser.parse_args()
    run(args.root.resolve(),args)

