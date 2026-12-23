"""Read embedded cameras in the isolated scratch library and save a pre-adjustment comparison."""
import argparse
from pathlib import Path

from planetary_workbench import pair_initial
from planetary_workbench.domain import ValidationError
from planetary_workbench.production import document
from planetary_workbench.service import WorkbenchService


def run(root,step=8):
    ref=document(root/"binding.json")
    app=WorkbenchService(root/"app")
    tid=ref["task"]
    ids=document(root/"network.json")["ids"] if (root/"verified.json").exists() else ref["ids"]
    task=app.store.get_task(tid)
    lookup=dict(ids=ids,revision=task["revision"])
    info=pair_initial.inspect(app,tid,lookup)
    assert not info["issues"] and len(info["cameras"])==len(ids),info
    print("original inputs",[(c["product_id"],c["sensor"]) for c in info["cameras"]])
    engine=app.smart.cameras
    settings=dict(step=step,pixel_sigma=.5,position_sigma=.5,spacing=10,rmse=10.,visibility_m=600.,surface="camera")
    request=dict(lookup,initial=True,confirm_calibrated=True,settings=settings)
    attempts=app.production.list(tid)
    if info["confirm"]:
        try:
            engine.run(tid,dict(request,confirm_calibrated=False))
            raise AssertionError("undeclared radiometry accepted")
        except ValidationError as e:
            assert "定标" in str(e),e
    result=engine.run(tid,request)
    assert result["initial"] and not result["binding"]
    print("initial",result["coverage"],result["areas"])
    print("groups",[(p["key"],p["status"],p["expected"]) for p in result["candidates"]])
    receipt=engine.apply(tid,dict(token=result["token"]))
    print("received",receipt)
    assert receipt["ids"]==ids and receipt["initial"]
    assert len(receipt["pairs"])==len(result["groups"])
    changed=engine.run(tid,dict(request,settings=dict(settings,repeat=2)))
    assert changed["reused"]==len(ids) and changed["coverage"]<=result["coverage"]
    reopened=WorkbenchService(root/"app")
    saved=reopened.smart.cameras.saved(tid,dict(lookup,initial=True))
    assert any(i["current"] and i["hash"]==receipt["hash"] and i["coverage"]==result["coverage"]
               for i in saved["items"])
    assert reopened.production.list(tid)==attempts
    print("preflight OK")


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("root",type=Path)
    p.add_argument("--step",type=int,choices=(4,8,16),default=8)
    args=p.parse_args()
    run(args.root.resolve(),args.step)
