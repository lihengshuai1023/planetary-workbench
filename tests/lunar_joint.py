"""Opt-in, isolated HNP native network and ISIS replay. No paths are inferred."""
import argparse
import csv
import gzip
import io
import json
import os
from pathlib import Path
import time

from planetary_workbench.service import WorkbenchService
from planetary_workbench.production import ACTIVE

SMOKE=["M103505054RC","M046936127S","M047452032S"]


def observations(folder, names, files):
    stream=io.StringIO(newline="")
    writer=csv.writer(stream)
    writer.writerow(["point_id","product_id","sample_1based","line_1based","purpose","window","source","image_sha256"])
    with open(folder/"shift_observations.csv",encoding="utf-8-sig") as f:
        lookup={row["mark"]:row for row in csv.DictReader(f)}
    training=set()
    with gzip.open(folder/"runs/joint35.csv.gz","rt",encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            if not {row["a"],row["b"]}<=set(names):
                continue
            entry=lookup[row["index"]]
            training.add(int(row["index"]))
            for q in "AB":
                sid=row[q.lower()]
                writer.writerow([row["id"],sid,row["S_"+q],row["L_"+q],"fit",entry["core"],entry["role"],
                                 files[sid]["camera"]["sha256"]])
    primary=set(json.loads((folder/"design.json").read_text())["primary"])
    with gzip.open(folder/"checks.gz","rt") as f:
        for row in json.load(f):
            if not {row["a"],row["b"]}<=set(names) or row["mark"] not in primary or row["role"]!="primary":
                continue
            assert row["mark"] not in training
            for q in "AB":
                sid=row[q.lower()]
                writer.writerow(["HOLD_"+str(row["mark"]),sid,*row["sl_"+q],"check",row["core"],row["role"],
                                 files[sid]["camera"]["sha256"]])
    return stream.getvalue()


def wait(job):
    previous=None
    while True:
        item=job()
        if previous!=item["message"]:
            print(item["message"],flush=True)
            previous=item["message"]
        if item["status"] not in ACTIVE:
            assert item["status"]=="succeeded",item["message"]
            return item
        time.sleep(.7)


def prepare(data,root,large):
    folder=data/"00_本批40景联合平差/09_换机复算"
    case=json.loads((folder/"runs/joint35.json").read_text())
    names=case["ids"] if large else SMOKE
    files=json.loads((folder/"files.json").read_text())
    table=observations(folder,names,files)
    root.mkdir(parents=True,exist_ok=False)
    app=WorkbenchService(root/"app")
    app.dependencies.configure({"prefix":os.environ["PLANETARY_TEST_ISIS_PREFIX"],
                                "isisdata":os.environ["PLANETARY_TEST_ISISDATA"]})
    tid=app.store.create_task({"name":f"跨源 {len(names)} 景复算"})["id"]
    ids=[]
    for sid in names:
        item=files[sid]["camera"]
        image=(data/item["file"]).resolve()
        assert image.is_relative_to(data) and image.stat().st_size==item["bytes"]
        stats=app.catalog.import_path(tid,str(image),imported_ids=ids)
        assert stats["added"]==1,stats
    app.catalog.select(tid,ids)
    (root/"measurements.csv").write_text(table)
    run=app.control.start_import(tid,{"ids":ids,"csv":table})
    state=wait(lambda:app.control.history(tid)[0])
    version=state["versions"][0]["id"]
    net=app.control.detail(tid,run["id"],version)
    assert not net["stale"] and net["summary"]["connected"]
    expected=(2518,117,4167) if large else (80,3,49)
    actual=(len(net["points"]),len(net["pairs"]),net["summary"]["reviewed"]["check"])
    print("training, edges, held",actual)
    assert actual==expected
    binding=dict(task=tid,run=run["id"],version=version,anchor=names.index(case["anchor"]),names=names,ids=ids)
    (root/"binding.json").write_text(json.dumps(binding))
    return binding


def verified_solution(api,task,run,version,mode,started=None):
    """Match one successful solution to the requested network, including its version."""
    states=[started] if started is not None else api.history(task,run,refresh=False)
    item=next((s for s in states if s["status"]=="succeeded" and s["task_id"]==task
               and s["run_id"]==run and s["version"]==version and s["options"]["mode"]==mode),None)
    if not item:
        raise ValueError(f"控制网 {run} 的版本 {version} 没有匹配的 {mode} 成功解")
    result=api.detail(task,run,item["id"])
    binding={k:item[k] for k in ("run_id","version","id","solution_sha256")}
    if (result["stale"] or result["binding"]!=binding or result["options"]["mode"]!=mode
            or result["network_sha256"]!=item["network_sha256"]):
        raise ValueError("相机解已失效，或与指定控制网版本、求解方式不一致")
    return item,result


def validate(data,root,solve=False):
    """Recheck an existing isolated run or run fresh solutions. Do not touch archived files."""
    from math import radians, tan, sin, cos
    from shapely import wkt
    from shapely.geometry import Point
    ref=json.loads((root/"binding.json").read_text())
    app=WorkbenchService(root/"app")
    api=app.adjustments
    task=ref["task"]
    run,version=ref["run"],ref["version"]
    large=len(ref["ids"])==35
    cases={}
    for mode in ["joint","sensor"] if large else ["joint"]:
        started=None
        if solve:
            body=dict(version=version,options=dict(surface_index=ref["anchor"],anchors=[ref["anchor"]],mode=mode))
            plan=api.preview(task,run,body)
            state=api.start(task,run,dict(body,reviewed=plan["reviewed"]))
            started=wait(lambda:next(j for j in api.history(task,run) if j["id"]==state["id"]))
        item,detail=verified_solution(api,task,run,version,mode,started)
        cases[mode]=item["id"]
        expected=(35 if mode=="joint" else 30) if large else 3
        assert len(detail["cameras"])==expected
        if mode=="joint":
            group=detail["diagnostics"]["relative"]["check"]["groups"]["cross"]
            assert group["complete"]==(224 if large else 49)
            rmse=group["common"]["adjusted"]["rmse"]
            assert abs(rmse-(1.464092 if large else 1.135661))<.002,rmse
            print("joint held cross-source, n & relative RMSE",group["complete"],rmse)
    if large:
        common=api.compare(task,run,cases["joint"],{"other":cases["sensor"]})
        subset=next(r for r in common if r["purpose"]=="check" and r["sensor"]=="cross")
        assert (subset["total"],subset["common"],subset["scenes"],subset["pairs"])==(224,191,11,10)
        for key,expected in [("first",1.453406),("second",48.714157),("baseline",1.024101)]:
            assert abs(subset[key]["rmse"]-expected)<.002,subset
        print("common held cross-source",subset)
    # Measured positions on each camera, never used to set the adjustment or its weights.
    region=json.loads((data/"00_本批40景联合平差/09_换机复算/target.json").read_text())
    area=wkt.loads(region["target_wkt"])
    assert abs(area.area-region["area_m2"])<1.
    text=api.export(task,run,cases["joint"],"residuals.csv").decode("utf-8-sig")
    distances=[]
    for row in csv.DictReader(io.StringIO(text)):
        if row["purpose"]!="check" or row["sensor"]!="cross":
            continue
        for side in ("a","b"):
            lon=radians(float(row["lon_"+side+"_deg"]))
            rho=2*1737400*tan(radians(90+float(row["lat_"+side+"_deg"]))/2)
            distances.append(area.distance(Point(rho*sin(lon),rho*cos(lon))))
    print("inside core",distances.count(0),"of",len(distances),"nearest metres",min(distances))
    if large:
        assert len(distances)==448 and min(distances)>0


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data",type=Path)
    parser.add_argument("output",type=Path)
    parser.add_argument("--large",action="store_true")
    parser.add_argument("--solve",action="store_true",help="also run Jigsaw on private copies")
    parser.add_argument("--verify",action="store_true",help="reuse a previously prepared directory")
    args=parser.parse_args()
    if not args.verify:
        prepare(args.data.resolve(),args.output.resolve(),args.large)
    if args.solve or args.verify:
        validate(args.data.resolve(),args.output.resolve(),args.solve)
