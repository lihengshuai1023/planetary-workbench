"""Revisit a lunar_height or lunar_joint scratch run, without downloading or starting production."""
import argparse
from collections import Counter
import json
from pathlib import Path
from time import monotonic

from planetary_workbench.domain import ConflictError, ValidationError
from planetary_workbench.production import document
from planetary_workbench.service import WorkbenchService


def setup(root, target=None):
    ref=document(root/"binding.json")
    app=WorkbenchService(root/"app")
    tid=ref["task"]
    task=app.store.get_task(tid)
    if (root/"verified.json").is_file():
        ids=document(root/"network.json")["ids"]
        binding=document(root/"verified.json")
    else:
        ids=ref["ids"]
        job=next(j for run in app.control.history(tid) for j in app.adjustments.history(tid,run["id"])
                 if j["status"]=="succeeded" and j["options"]["mode"]=="joint")
        detail=app.adjustments.detail(tid,job["run_id"],job["id"])
        assert {x["image_id"] for x in detail["cameras"]}==set(ids)
        binding=detail["binding"]
    if not task["region"] and target:
        from shapely import wkt
        from planetary_workbench.meridian_regions import polar_polygon
        area=wkt.loads(document(target)["target_wkt"])
        assert area.geom_type=="Polygon" and not area.interiors
        exact=area.simplify(0)
        assert exact.equals(area)
        region=polar_polygon("south",[dict(vertices=[list(p) for p in exact.exterior.coords],holes=[])])
        assert len(ids)==35 and task["revision"]==1 and task["name"]=="跨源 35 景复算"
        task=app.store.update_task(tid,dict(task=dict(name=task["name"]),revision=task["revision"],region=region))
    assert task["region"]
    return app,tid,dict(ids=ids,binding=binding,revision=task["revision"])


def run(root,args):
    app,tid,body=setup(root,args.target)
    engine=app.smart.cameras
    beginning=monotonic()
    def progress(**kw):
        if kw.get("stage"):
            print(round(monotonic()-beginning,1),kw["stage"],kw.get("completed",""),flush=True)
        monitor(**kw)
    monitor=engine._progress
    engine._progress=progress
    opts=dict(step=args.step,surface=args.surface,visibility_m=args.visibility,rmse=10.,pixel_sigma=.5,position_sigma=.5)
    before=len(app.production.list(tid)["items"])
    result=engine.run(tid,dict(body,settings=opts))
    json.dumps(result,allow_nan=False)
    print("surface",result["surface"],result["cells"])
    n=Counter(i["sensor"] for i in result["images"])
    print("sensors",n,"eligible",result["eligible"],"coverage",result["coverage"],"layers",result["areas"])
    print("status",Counter((row["sensor"],row["status"]) for row in result["candidates"]))
    for sensor in n:
        supported=[r for r in result["candidates"] if r["angle"] and r["sensor"]==sensor]
        if supported:
            print(sensor,"pairs with texture",len(supported),"maximum angle",max(r["angle"]["max"] for r in supported))
            for r in sorted(supported,key=lambda r:-r["texture"])[:4]:
                print(r["key"],"texture",r["texture"],"angle",r["angle"]["median"],"sigma",r["sigma"] and r["sigma"]["median"])
    row=max(result["candidates"],key=lambda r:r["texture"])
    view=engine.view(tid,dict(token=result["token"],key=row["key"]))
    assert view["layers"]["expected"] and view["layers"]["texture"]
    if (root/"verified.json").is_file():
        assert len(result["candidates"])==3 and result["eligible"]==2
        assert len(result["groups"])==2 and result["unique"]==3
        weak=next(r for r in result["candidates"] if r["status"]=="geometry")
        assert weak["angle"]["median"]<1 and weak["texture"]>20 and weak["expected"]==0
        assert 30<result["coverage"]<50
        assert all(20<x["angle"]<25 and x["shared"] for x in result["groups"])
        old=engine.run(tid,dict(body,settings=dict(opts,position_sigma=None)))
        assert old["reused"]==3 and old["missing_assumptions"] and not old["groups"] and old["areas"]["unknown"]>0
        try:
            engine.apply(tid,dict(token=result["token"]))
            raise AssertionError("stale ticket accepted")
        except ConflictError:
            pass
        partial=engine.run(tid,dict(body,settings=dict(opts,excluded=[result["groups"][0]["key"]])))
        assert len(partial["groups"])==1 and partial["reused"]==3
        again=engine.run(tid,dict(body,settings=opts))
        assert again["reused"]==3 and result["groups"]==again["groups"]
        receipt=engine.apply(tid,dict(token=again["token"]))
        options=dict(camera_solution=body["binding"],confirm_calibrated=True,mode="dem",
                     image_ids=body["ids"],auto_margin=192,resolution_m=10.,tile_size=256,
                     pairs=receipt["pairs"],camera_review=receipt["hash"])
        plan=app.production.plan(tid,options)
        assert plan["runnable"],plan["blockers"]
        assert plan["snapshot"]["camera_review"]["coverage"]==result["coverage"]
        reopened=WorkbenchService(root/"app")
        assert reopened.production.plan(tid,options)["hash"]==plan["hash"]
        history=reopened.smart.cameras.saved(tid,body)
        assert any(i["current"] and i["hash"]==receipt["hash"] and i["settings"]==result["options"]
                   for i in history["items"])
        for stale in (dict(pairs=list(reversed(receipt["pairs"]))),dict(resolution_m=20.)):
            try:
                app.production.plan(tid,dict(options,**stale))
                raise AssertionError("stale evidence accepted")
            except (ValidationError,ConflictError) as exc:
                assert "复核" in str(exc),exc
        print("runnable plan",plan["hash"],receipt)
    assert len(app.production.list(tid)["items"])==before
    print("survey OK")


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root",type=Path,help="isolated scratch run only")
    parser.add_argument("--target",type=Path,help="Set HNP target.json on a new 35-scene scratch run only")
    parser.add_argument("--step",type=int,choices=(4,8,16),default=16)
    parser.add_argument("--visibility",type=float,default=0.)
    parser.add_argument("--surface",choices=("camera","reference"),default="camera")
    args=parser.parse_args()
    run(args.root.resolve(),args)
