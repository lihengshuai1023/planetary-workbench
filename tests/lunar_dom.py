"""Use registered original orthos in an isolated test project to test visual fusion."""
import argparse
from pathlib import Path
from lunar_pairs import follow
from planetary_workbench.auditstate import atomic_json
from planetary_workbench.production import document
from planetary_workbench.service import WorkbenchService


def run(root,args):
    if args.start and (Path(args.output).name!=args.output or (root/(args.output+".json")).exists()):
        raise ValueError("请为本次检查指定未使用的 --output，保留旧版测试引用")
    link=document(root/(args.name+".json"))
    app=WorkbenchService(root/"app")
    tid=link["task"]
    rid=args.run_id or link["id"]
    parent=app.production.detail(tid,rid)
    assert parent["status"]=="succeeded"
    ids=[s["id"] for s in parent["completed"] if s["kind"]=="ortho"]
    opts=dict(mode="dom_fusion",parent_id=rid,ortho_ids=ids,blend=args.blend,fallback=args.fallback)
    if args.source_review:
        opts["source_review"]=True
    if args.guard_edges:
        opts["guard_edges"]=True
    if args.sun:
        opts['sun_guided']=True
    if args.transition:
        opts["transition"]=True
    if args.halo_guard:
        opts.update(transition=True,halo_guard=True)
    if args.seam_tone:
        opts.update(transition=True,seam_tone=True)
    if args.protect_peaks:
        opts.update(transition=True,seam_tone=True,protect_peaks=True)
    if args.seam_pairs:
        opts["seam_pairs"]=True
    plan=app.production.plan(tid,opts)
    print("planned",plan["hash"],plan["snapshot"]["budget"])
    assert plan["runnable"],plan["blockers"]
    if not args.start:return
    started=app.production.start(tid,dict(options=opts,hash=plan["hash"]))
    print("run",started["id"])
    state=follow(app,tid,started["id"])
    print(state["status"],state.get("error"))
    assert state["status"]=="succeeded" and not state["invalid_steps"]
    final=state["completed"][-1]["result"]
    stats=final["display"]
    for k in ("registration","sources","counts","appearance","series"):
        print(k,stats[k])
    if args.source_review:print('source_review',stats['source_review'])
    if args.sun:print('solar',stats['solar'])
    if args.seam_pairs:print('seam_pairs',stats['seam_pairs'])
    if opts.get("transition"):print('transition',stats['transition'])
    assert len(stats["sources"])==len(ids)
    assert stats["eligible"]["valid_pixels"]+stats["counts"]["fallback"]==final["raster"]["valid_pixels"]
    atomic_json(root/(args.output+".json"),dict(task=tid,id=started["id"],hash=plan["hash"],parent=rid))


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root",type=Path)
    parser.add_argument("--start",action="store_true")
    parser.add_argument("--fallback",action="store_true")
    parser.add_argument("--seam-pairs",action="store_true")
    parser.add_argument("--sun",action="store_true")
    parser.add_argument("--source-review",action="store_true")
    parser.add_argument("--guard-edges",action="store_true")
    parser.add_argument("--transition",action="store_true")
    parser.add_argument("--halo-guard",action="store_true",help="also limit newly introduced bright or dark bands")
    parser.add_argument("--seam-tone",action="store_true",help="compute a single guarded offset from unadjusted")
    parser.add_argument("--protect-peaks",action="store_true",help="seam guidance with local limits on amplified peaks")
    parser.add_argument("--name",default="final-ortho")
    parser.add_argument("--run-id")
    parser.add_argument("--blend",choices=("multiscale","best","adaptive"),default="multiscale")
    parser.add_argument("--output",default="dom")
    args=parser.parse_args()
    run(args.root.resolve(),args)

