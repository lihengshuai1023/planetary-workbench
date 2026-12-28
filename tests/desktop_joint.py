"""Native WebKit replay on a scratch database prepared by lunar_joint, never a user's database."""
import argparse
import json
import os
from pathlib import Path
import tempfile
from unittest.mock import patch

from desktop_archive import WorkbenchService, run_window


def main():
    import gi
    from desktop_appearance import snapshots
    gi.require_version("Gtk","3.0")
    gi.require_version("WebKit2","4.1")
    from gi.repository import Gtk
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("scratch",type=Path)
    p.add_argument("--run",action="store_true")
    p.add_argument("--ground",action="store_true")
    p.add_argument("--contrast",action="store_true",help="exercise paired comparison on two previously reviewed cameras")
    p.add_argument("--remeasure",action="store_true",help="reopen a fine-grid tune review and compare both directions")
    p.add_argument("--readback-live",action="store_true",help="cancel, reopen and retry an isolated three-scene replay")
    p.add_argument("--readback",action="store_true",help="review an existing second-network camera replay")
    p.add_argument("--layout-only",action="store_true",help="check an earlier spatial split and stop before matching")
    p.add_argument("--gradient",action="store_true",help="also exercise the optional directional matcher with --ground")
    p.add_argument("--supplement",metavar="PARENT_FIXTURE")
    p.add_argument("--craters",action="store_true")
    p.add_argument("--original",action="store_true")
    p.add_argument("--height-fit",action="store_true")
    p.add_argument("--transverse",action="store_true")
    p.add_argument("--replace-camera",action="store_true")
    p.add_argument("--solar",action="store_true")
    p.add_argument("--reference-light",action="store_true")
    p.add_argument("--reference-case",default="reference-sun",choices=["reference-sun","reference-trace"])
    p.add_argument("--transition",action="store_true")
    p.add_argument("--source-review",help="inspect a DOM source review result")
    p.add_argument("--source-site",type=int,nargs=5,metavar=("ROW","COLUMN","SIDE","LOSS","RETAINED"),
                   help="exercise exact coordinates, a partial alternate and a reversible crop with --source-review")
    p.add_argument("--weights",action="store_true")
    p.add_argument("--pairs",action="store_true")
    p.add_argument("--adaptive",metavar="DOM_FIXTURE")
    p.add_argument("--pair-review",action="store_true")
    p.add_argument("--preflight",action="store_true")
    p.add_argument("--evidence",action="store_true")
    p.add_argument("--support",action="store_true")
    p.add_argument("--stale-sources",action="store_true",help="inspect a saved solution with changed original images")
    p.add_argument("--connectivity",action="store_true",help="inspect fit connections without final check tracks")
    p.add_argument("--survey",action="store_true")
    p.add_argument("--capture",type=Path)
    p.add_argument("--width",type=int,default=1250)
    p.add_argument("--height",type=int,default=840)
    p.add_argument("--dark",action="store_true")
    args=p.parse_args()
    if args.remeasure:
        assert not args.contrast
        args.readback=True
    if args.readback_live or args.contrast:
        assert not (args.readback_live and args.contrast)
        args.readback=True
    if not Gtk.init_check()[0]:
        raise RuntimeError("需要本机图形会话")
    root=args.scratch.resolve()
    fixture=json.loads((root/"binding.json").read_text())
    app=WorkbenchService(root/"app")
    app.basemaps.save_preferences({"source":"2k","opacity":1.0,"show_grid":True})
    if args.preflight or args.evidence:
        tid=fixture["task"]
        if args.preflight:
            assert (root/"app").is_relative_to(Path(__file__).resolve().parents[1]/"tmp")
            fixture["coarse"]=(root/"verified.json").exists()
            if fixture["coarse"]:
                fixture["ids"]=json.loads((root/"network.json").read_text())["ids"]
            previous=[p["id"] for p in app.catalog.references(tid) if p["selected"]]
            app.catalog.select(tid,fixture["ids"])
        else:
            fixture["pairs"]=json.loads((root/"review-batch.json").read_text())["id"]
            fixture["fusion"]=json.loads((root/"review-fusion.json").read_text())["id"]
        before=app.production.list(tid)
    elif args.pair_review:
        from lunar_pair_survey import setup
        _,tid,body=setup(root)
        fixture.update(body)
        binding=body["binding"]
        solution=app.adjustments.detail(tid,binding["run_id"],binding["id"])
        lookup={i["image_id"]:i for i in solution["cameras"]}
        fixture["cameras"]=[lookup[i] for i in body["ids"]]
        fixture["height3"]=(root/"verified.json").is_file()
        before=app.production.list(tid)
    elif args.reference_light:
        assert root.is_relative_to(Path(__file__).resolve().parents[1]/"tmp/v025-check")
        ref=json.loads((root/(args.reference_case+".json")).read_text())
        snap=app.production.detail(ref["task"],ref["id"])["snapshot"]
        fixture.update(solar=ref["id"],opts=snap["options"],ids=snap["options"]["image_ids"])
    elif args.solar:
        assert root.is_relative_to(Path(__file__).resolve().parents[1]/"tmp/v025-check")
        for label in ("height-fusion","height-ortho","height-sun","sun-guided","sun-control"):
            fixture[label]=json.loads((root/(label+".json")).read_text())["id"]
    elif args.source_site:
        assert root.is_relative_to(Path(__file__).resolve().parents[1]/"tmp/v025-check")
        location=root/(args.source_review+".json")
        assert location.resolve().parent==root
        record=json.loads(location.read_text())
        assert record["task"]==fixture["task"]
        fixture.update(sourceReview=record["id"],sourceSite=args.source_site)
    elif args.transition:
        assert root.is_relative_to(Path(__file__).resolve().parents[1]/"tmp/v025-check")
        for label in ("review-ortho","transition-1","height-pair-transition"):
            fixture[label]=json.loads((root/(label+".json")).read_text())["id"]
        if args.source_review:
            location=root/(args.source_review+".json")
            assert location.resolve().parent==root
            fixture["sourceReview"]=json.loads(location.read_text())["id"]
        if (root/"sun-guided3.json").exists():
            fixture["guided"]=json.loads((root/"sun-guided3.json").read_text())["id"]
        if (root/"sun-profile.json").exists():
            fixture["profile"]=json.loads((root/"sun-profile.json").read_text())["id"]
    elif args.weights:
        assert root.is_relative_to(Path(__file__).resolve().parents[1]/"tmp/v025-check")
        for label in ("review-batch","review-aligned","inspection-review-aligned-tune","review-tune"):
            fixture[label]=json.loads((root/(label+".json")).read_text())["id"]
    elif args.replace_camera:
        assert root.is_relative_to(Path(__file__).resolve().parents[1]/"tmp/v025-check")
        fixture["source"]=json.loads((root/"review-dom.json").read_text())["id"]
        fixture["batch"]=json.loads((root/"review-batch.json").read_text())["id"]
        fixture["updated"]=json.loads((root/"laser-transverse.json").read_text())["id"]
    elif args.transverse:
        assert root.is_relative_to(Path(__file__).resolve().parents[1]/"tmp/v025-check")
        data=json.loads((root/"laser-transverse.json").read_text())
        failure=json.loads((root/"laser-solution.json").read_text())
        assert data["version"]==failure["version"]==fixture["version"]
        fixture.update(height=data["id"],failure=failure["id"],transverse=True)
    elif args.height_fit or args.survey or args.pairs:
        if args.pairs:
            fixture["pairs"]=json.loads((root/"pair-batch.json").read_text())["id"]
            if (root/"fusion-strict.json").is_file():
                fixture["fusion"]=json.loads((root/"fusion-strict.json").read_text())["id"]
                projection=root/"final-ortho.json"
                if projection.is_file():
                    fixture["projection"]=json.loads(projection.read_text())["id"]
                    dom=root/((args.adaptive or "dom")+".json")
                    if args.adaptive or dom.is_file():
                        fixture["dom"]=json.loads(dom.read_text())["id"]
                        fixture["adaptive"]=bool(args.adaptive)
                inspection=root/"inspection-fusion-strict-tune.json"
                if inspection.is_file():
                    fixture["inspection"]=json.loads(inspection.read_text())["id"]
                    fixture["collection"]=json.loads((root/"laser.json").read_text())["collection"]
        fixture["survey"]=args.survey
        fixture.update(json.loads((root/"network.json").read_text()))
        fixture["height"]=json.loads((root/"verified.json").read_text())["id"]
    elif args.supplement:
        assert root.is_relative_to(Path(__file__).resolve().parents[1]/"tmp")
        path=root/("network-"+args.supplement+".json")
        assert path.resolve().parent==root
        parent=json.loads(path.read_text())
        fixture.update(run=parent["run"],version=parent["version"],dense=args.gradient)
    elif args.craters:
        assert root.is_relative_to(Path(__file__).resolve().parents[1]/"tmp")
        tables=root/"crater-tables"
        proof=json.loads((tables/"proof.json").read_text())
        fixture["tables"]=[]
        for f in proof["items"]:
            filename=f["scene"]+"-original.csv" if args.original else f["csv"]
            item=dict(name=filename,sha=f["view"]["sha256"],text=(tables/filename).read_text())
            if args.original:
                item["old"]=next(r["id"] for r in app.catalog.references(fixture["task"])
                                 if Path(r["path"]).name.startswith(f["scene"]+"_LOLA"))
            fixture["tables"].append(item)
    elif args.readback:
        from planetary_workbench import joint_transfer_jobs as jobs
        assert root.is_relative_to(Path(__file__).resolve().parents[1]/"tmp/v025-check")
        task=fixture["task"]
        for item in app.control.history(task):
            folder=app.control._folder(task,item["id"])
            previous=next((r for r in jobs.history(folder) if r["status"]=="succeeded"
                           and (bool(r.get("remeasure"))==args.remeasure)
                           and (args.remeasure or args.contrast or r["source"]["run_id"]!=item["id"])),None)
            if previous:
                detail=jobs.detail(jobs.work_for(folder,previous["id"]))
                stats=detail["result"]["screened"]["groups"]["all"]
                if args.readback_live:
                    assert len(detail["plan"]["scene_map"])==3
                if args.remeasure:
                    cfg=detail["plan"]["remeasure"]
                    report=detail["result"]["remeasure"]
                    fixture["fine"]=dict(cfg["request"],positions=bool(report.get("locations")),total=report["groups"]["all"]["total"],
                            paired=report["groups"]["all"]["paired"],count=cfg["count"],res=cfg["grid"]["resolution_m"])
                fixture.update(run=item["id"],version=previous["version"],expected=previous["id"],live=args.readback_live,
                        gridClick=len(detail["plan"]["scene_map"])==3,sameVersion=detail["plan"]["same_version"],
                        camera=previous["source"]["id"],n=stats["complete"],rms=stats["common"]["adjusted"]["rmse"])
                other=next((r for r in jobs.history(folder) if r["status"]=="succeeded"
                    and r["network_sha256"]==previous["network_sha256"] and r["version"]==previous["version"]
                    and r["source"]["id"]!=previous["source"]["id"]),None)
                if args.contrast and not other:
                    continue
                if args.contrast:
                    diff=jobs.compare(folder,previous["id"],dict(baseline=other["id"],
                        a_sha256=other["result_sha256"],b_sha256=previous["result_sha256"]))
                    fixture.update(contrast=other["id"],comparison=diff["groups"]["all"],cameras=diff["cameras"])
                break
        else:
            raise RuntimeError("需要已完成的跨网复核样例")
    elif args.ground:
        fixture["ground"]=True
        fixture["gradient"]=args.gradient
        fixture["layoutOnly"]=args.layout_only
    elif args.run:
        assert len(fixture["ids"])==3
        fixture["csv"]=(root/"measurements.csv").read_text()
    else:
        jobs=[s for r in app.control.history(fixture["task"])
              for s in app.adjustments.history(fixture["task"],r["id"])
              if s["status"]=="succeeded" and s["options"]["mode"]=="joint"]
        fixture.update(run=jobs[0]["run_id"],version=jobs[0]["version"])
        if args.stale_sources:
            record=app.control.detail(fixture["task"],fixture["run"],fixture["version"])
            assert record["stale"] and record["stale_images"]
            fixture["changed"]=[record["images"][i]["name"] for i in record["stale_images"]]
            fixture["solution"]=jobs[0]["id"]
        elif args.connectivity:
            chosen=jobs[0]
            record=app.adjustments.detail(fixture["task"],chosen["run_id"],chosen["id"])
            fixture.update(solution=chosen["id"],nscenes=len(record["cameras"]),connectivity=True)
        elif args.support:
            chosen=jobs[0]
            fixture["separate"]=next((s["id"] for s in app.adjustments.history(fixture["task"],chosen["run_id"])
                                       if s["status"]=="succeeded" and s["options"]["mode"]=="sensor"
                                       and s["version"]==chosen["version"]),None)
            result=app.adjustments.detail(fixture["task"],chosen["run_id"],chosen["id"])
            group="cross" if "cross" in result["diagnostics"]["relative"]["check"]["groups"] else "all"
            counts=result["diagnostics"]["relative"]["check"]["groups"][group]
            fixture.update(solution=chosen["id"],group=group,n=counts["complete"],nscenes=len(result["cameras"]),
                           adjusted=round(counts["common"]["adjusted"]["rmse"],3),
                           compare=bool(not result["region"] and app.store.get_task(fixture["task"])["region"]))
    size=Gtk.Window.set_default_size
    Gtk.Settings.get_default().set_property("gtk-application-prefer-dark-theme",args.dark)
    capture,failed=snapshots(args.capture) if args.capture else (None,[])
    with (tempfile.TemporaryDirectory() as temp,patch.dict(os.environ,HOME=temp,WORKBENCH_RENDERER="software"),
          patch.object(Gtk.Window,"set_default_size",lambda win,w,h:size(win,args.width,args.height))):
        if args.pair_review or args.preflight or args.evidence:
            with (patch.object(app.production,"start") as production,patch.object(app.transfers,"start") as download):
                try:
                    script=("desktop_preflight.js" if args.preflight else
                            "desktop_evidence.js" if args.evidence else "desktop_pair_survey.js")
                    print(run_window(app,fixture,capture,script_name=script,timeout=750))
                    if args.preflight:
                        assert {p["id"] for p in app.catalog.references(tid) if p["selected"]}==set(fixture["ids"])
                finally:
                    if args.preflight:
                        app.catalog.select(tid,previous)
                production.assert_not_called()
                download.assert_not_called()
                assert app.production.list(tid)==before
        elif args.supplement:
            with patch.object(app.control,"_launch") as start:
                print(run_window(app,fixture,capture,script_name="desktop_supplement.js",timeout=200))
                start.assert_not_called()
        elif args.craters:
            with (patch.object(app.control,"start") as build,patch.object(app.commands,"start") as detect,
                  patch.object(app.production,"start") as production):
                print(run_window(app,fixture,capture,script_name="desktop_craters.js",timeout=200))
                detect.assert_not_called()
                build.assert_not_called()
                production.assert_not_called()
        elif args.source_site:
            with patch.object(app.production,"start") as production,patch.object(app.compute,"add") as queue:
                print(run_window(app,fixture,capture,script_name="desktop_source_site.js",timeout=130))
                production.assert_not_called()
                queue.assert_not_called()
        elif args.weights or args.transition or args.solar or args.reference_light:
            with patch.object(app.production,"start") as production,patch.object(app.compute,"add") as queue:
                print(run_window(app,fixture,capture,script_name="desktop_reference_light.js" if args.reference_light else "desktop_solar.js" if args.solar else "desktop_weights.js" if args.weights else "desktop_transition.js",timeout=240))
                production.assert_not_called()
                queue.assert_not_called()
        elif args.replace_camera:
            with (patch.object(app.adjustments,"start") as solve,patch.object(app.production,"start") as production,
                  patch.object(app.smart.cameras,"apply") as apply):
                print(run_window(app,fixture,capture,script_name="desktop_camera_change.js",timeout=340))
                solve.assert_not_called()
                production.assert_not_called()
                apply.assert_not_called()
        elif args.transverse:
            with (patch.object(app.adjustments,"start") as solve,patch.object(app.production,"start") as production):
                print(run_window(app,fixture,capture,script_name="desktop_joint.js",timeout=340))
                solve.assert_not_called()
                production.assert_not_called()
        elif args.readback:
            with (patch.object(app.adjustments,"start") as solve,patch.object(app.production,"start") as production,
                  patch.object(jobs,"start",wraps=jobs.start) as submit):
                print(run_window(app,fixture,capture,script_name="desktop_readback.js",
                                 timeout=270 if args.readback_live else 110))
                solve.assert_not_called()
                production.assert_not_called()
                assert submit.call_count==(2 if args.readback_live else 0)
        elif args.support or args.connectivity:
            with (patch.object(app.adjustments,"start") as solve,patch.object(app.production,"start") as production):
                print(run_window(app,fixture,capture,script_name="desktop_support.js",timeout=200))
                solve.assert_not_called()
                production.assert_not_called()
        else:
            print(run_window(app,fixture,capture,script_name="desktop_ground.js" if args.ground else "desktop_joint.js",timeout=420))
    assert not failed,failed


if __name__=="__main__":
    main()
