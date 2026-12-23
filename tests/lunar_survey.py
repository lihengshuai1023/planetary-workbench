"""Translation regression with measured images and explicitly synthetic GCPs.

The source study's FIT estimates are used as dummy controls. They are NOT
truth. The study's withheld measurements are not copied or read here.
"""
import argparse
import csv
import io
import math
from pathlib import Path
import numpy as np

from lunar_joint import wait
from lunar_height import setup
from planetary_workbench.service import WorkbenchService
from planetary_workbench.control_reference import COLUMNS,FRAME
from planetary_workbench.production import document
from planetary_workbench.auditstate import atomic_json


def fixture(root,source,inputs):
    setup(root)
    tid=document(root/"binding.json")["task"]
    app=WorkbenchService(root/"app")
    binding=document(source/"verified.json")
    work=source/"app/control"/document(source/"binding.json")["task"]/binding["run_id"]
    folder=work/"solutions"/binding["id"]/"output/g0"
    fit=document(folder/"measurements.json")["fit"]
    xyz=np.load(folder/"fitted.npz",allow_pickle=False)["height_xyz"]
    ids=[]
    for path in sorted(inputs.glob("*.cub")):
        app.catalog.import_path(tid,str(path.resolve()),imported_ids=ids)
    assert len(ids)==3
    sha=document(source/"network.json")["sha256"]
    stream=io.StringIO(newline="")
    w=csv.writer(stream)
    w.writerow(["point_id","image_id","sample_1based","line_1based","purpose","source","image_sha256",*COLUMNS])
    for i,(p,q) in enumerate(zip(fit,xyz,strict=True)):
        purpose="check" if i%11==0 else "tune" if i%17==0 else "fit"
        single=i%39==0
        kind="xyz" if single else ["xyz","height","horizontal",None,None][i%5]
        record=[""]*len(COLUMNS)
        if kind:
            a,b,c=q
            lon=math.degrees(math.atan2(b,a))
            lat=math.degrees(math.atan2(c,math.hypot(a,b)))
            record=[kind,p["id"],"synthetic control from test fit",FRAME,
                    *([lon,lat,2.] if kind!="height" else [""]*3),
                    *([math.hypot(*q)-1737400,2.] if kind!="horizontal" else [""]*2)]
        rows=p["measures"][1:2] if single else p["measures"]
        for j,x,y,*_ in rows:
            w.writerow([p["id"],ids[j],x+1,y+1,purpose,"native",sha[j],*record])
    (root/"measurements.csv").write_text(stream.getvalue())
    run=app.control.start_import(tid,dict(ids=ids,csv=stream.getvalue()))
    state=wait(lambda:next(s for s in app.control.history(tid) if s["id"]==run["id"]))
    version=state["versions"][0]["id"]
    net=app.control.detail(tid,run["id"],version)
    print("control",net["summary"]["ground"],flush=True)
    atomic_json(root/"network.json",dict(run=run["id"],version=version,ids=ids,sha256=sha))


def solve(root,combined=None):
    work=combined or root
    app=WorkbenchService(work/"app")
    tid=document(work/"binding.json")["task"]
    net=document(root/"network.json")
    opt=dict(controls="external",frame_confirmed=True)
    if combined:
        study=document(work/"network.json")
        assert study["sha256"]==net["sha256"]
        text=(root/"measurements.csv").read_text()
        for old,new in zip(net["ids"],study["ids"],strict=True):
            text=text.replace(old,new)
        run=app.control.start_import(tid,dict(ids=study["ids"],csv=text))
        state=wait(lambda:next(s for s in app.control.history(tid) if s["id"]==run["id"]))
        net=dict(run=run["id"],version=state["versions"][0]["id"],ids=study["ids"])
        opt.update(controls="combined",**document(work/"laser.json"))
    api=app.adjustments
    ident=net["run"]
    body=dict(version=net["version"],options=dict(anchors=[0],height=opt))
    plan=api.preview(tid,ident,body)
    assert bool(plan["laser"])==bool(combined) and len(plan["ground"])==3
    print(plan["tracks"],flush=True)
    job=api.start(tid,ident,dict(body,reviewed=plan["reviewed"]))
    state=wait(lambda:next(s for s in api.history(tid,ident) if s["id"]==job["id"]))
    detail=api.detail(tid,ident,state["id"])
    assert not detail["stale"]
    g=detail["groups"][0]["height"]
    print("translation",g["constrained"]["translation_m"],g["supported"])
    if combined:
        assert g["supported"]["external_height"]==195 and g["supported"]["used"]>0
    for report in g["survey"]:
        print(report["purpose"],report["count"],{k:v["shared"] for k,v in report["constrained"].items()})
    assert set(r["purpose"] for r in g["survey"])=={"fit","check","tune"}
    assert all(r["constrained"]["planar"]["shared"]["n"]>0 for r in g["survey"])
    assert g["constrained"]["status"]=="converged"
    from planetary_workbench.joint_adjustment import frozen
    refs=frozen(app.store.data_dir,tid,detail["binding"],net["ids"],full=True)
    assert len(refs["updated"])==3 and all(r["adjust_path"] for r in refs["updated"])
    assert api.export(tid,ident,state["id"],"ground.csv").startswith(bytes.fromhex("efbbbf"))
    atomic_json(root/("mixed.json" if combined else "verified.json"),detail["binding"])


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("root",type=Path)
    p.add_argument("--study",type=Path)
    p.add_argument("--inputs",type=Path)
    p.add_argument("--solve",action="store_true")
    p.add_argument("--combined",type=Path,help="Add a network to an existing isolated test study containing ODE groups")
    a=p.parse_args()
    if a.study:fixture(a.root.resolve(),a.study,a.inputs)
    if a.solve:solve(a.root.resolve(),a.combined.resolve() if a.combined else None)
