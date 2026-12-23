"""Opt-in HNP detector-table replay on the lunar_terrain_network scratch run.

Only historical fit boxes are used as search priors. Their source is a different
cut of the same stereographic lattice. No detector is invoked or ground truth assumed.
"""
from argparse import ArgumentParser
from collections import Counter
import csv
import io
import math
import os
from pathlib import Path

from lunar_joint import SMOKE,wait
from planetary_workbench import control_craters
from planetary_workbench.auditstate import atomic_json
from planetary_workbench.production import document,digest
from planetary_workbench.service import WorkbenchService


def historical_role(x,y):
    """Reproduce optical.group in the HNP archive to exclude test and gap cells."""
    i,j=math.floor(x/1000),math.floor(y/1000)
    a,b=x-i*1000,y-j*1000
    if (i+2*j)%4==0:
        return "test" if min(a,b,1000-a,1000-b)>=160 else "gap"
    for u in (-1,0,1):
        for v in (-1,0,1):
            if (i+u+2*(j+v))%4==0 and math.hypot(max(0,1000*u-a,a-1000*(u+1)),
                                                  max(0,1000*v-b,b-1000*(v+1)))<140:
                return "gap"
    return "fit"


def rebase(archive,name,ortho):
    os.environ["GDAL_PAM_ENABLED"]="NO"
    os.environ["PROJ_NETWORK"]="OFF"
    import numpy as np
    from osgeo import gdal
    gdal.UseExceptions()
    folder=archive/"craters"/"regional"/name
    raw=document(folder/"nodes.json")
    counts=Counter(historical_role(r["x_m"],r["y_m"]) for r in raw["nodes"])
    assert counts==document(folder/"summary.json")["holdout_roles"]
    assert raw["scene"]==name and ortho.name.startswith(name) and Path(raw["source"]).name.startswith(name)
    old,new=gdal.Open(raw["source"]),gdal.Open(str(ortho))
    a,b=old.GetSpatialRef(),new.GetSpatialRef()
    assert a.ExportToProj4()==b.ExportToProj4() and a.GetSemiMajor()==a.GetSemiMinor()==1737400.
    t,v=old.GetGeoTransform(),new.GetGeoTransform()
    assert tuple(raw["gt"])==t and t[1:3]==v[1:3]==(2,0) and t[4:]==v[4:]==(0,-2)
    dx,dy=(v[0]-t[0])/2,(t[3]-v[3])/2
    assert dx==int(dx) and dy==int(dy) and dx>=0 and dy>=0
    w,h=min(old.RasterXSize-int(dx),new.RasterXSize),min(old.RasterYSize-int(dy),new.RasterYSize)
    data=[]
    valid=np.ones((h,w),bool)
    for raster,x,y in ((old,int(dx),int(dy)),(new,0,0)):
        band=raster.GetRasterBand(1)
        arr=band.ReadAsArray(x,y,w,h)
        valid&=np.isfinite(arr)&(band.GetMaskBand().ReadAsArray(x,y,w,h)>0)
        data.append(arr)
    assert valid.sum()>100
    corr=float(np.corrcoef(*(arr[valid][::11] for arr in data))[0,1])
    print(name,"overlap",valid.sum(),"intensity correlation",round(corr,5))
    stream=io.StringIO(newline="")
    writer=csv.DictWriter(stream,fieldnames=control_craters.ARCHIVE,extrasaction="ignore")
    writer.writeheader()
    n=0
    for row in raw["nodes"]:
        xm,ym=row["x_m"],row["y_m"]
        if historical_role(xm,ym)!="fit":
            continue
        x,y=(xm-v[0])/2,(v[3]-ym)/2
        assert abs(x-row["x_px"]+dx)<.001 and abs(y-row["y_px"]+dy)<.001
        if 0<=x<w and 0<=y<h:
            writer.writerow(dict(row,image_id=name,x_px=x,y_px=y,saturation_proxy_fraction="",
                                 location_definition="archived edge-based box centre / search hint"))
            n+=1
    print(name,"fit priors",n)
    return stream.getvalue(),dict(scene=name,historical=digest(folder/"nodes.json"),projection=a.ExportToProj4(),
        shift=[dx,dy],overlap=int(valid.sum()),intensity_correlation=corr,roles=dict(counts),priors=n)


def original_tables(app,tid,folder,archive,proof):
    """Register only the source reference. The TIFF and detector archive stay read-only."""
    scene=proof["scene"]
    prior=archive/"craters"/"regional"/scene/"nodes.json"
    assert digest(prior)==proof["historical"]
    raw=document(prior)
    path=Path(raw["source"]).resolve()
    ids=[]
    app.catalog.import_path(tid,str(path),imported_ids=ids)
    source=next(f["id"] for f in app.catalog.references(tid) if f["path"]==str(path))
    file=folder/(scene+"-original.csv")
    with file.open("w",newline="") as stream:
        writer=csv.DictWriter(stream,fieldnames=control_craters.ARCHIVE,extrasaction="ignore")
        writer.writeheader()
        for row in raw["nodes"]:
            if historical_role(row["x_m"],row["y_m"])=="fit":
                writer.writerow(dict(row,image_id=scene,saturation_proxy_fraction="",
                                     location_definition="archived edge-based box centre / source grid"))
    return dict(text=file.read_text(),original=source)


def setup(root,args):
    info=document(root/"binding.json")
    tid,rid=info["task"],info["production"]
    app=WorkbenchService(root/"app")
    parent=app.production.detail(tid,rid)
    assert parent["status"]=="succeeded" and not parent["invalid_steps"]
    ids=[app.production.register(tid,rid,s["id"])["product_id"] for s in parent["completed"] if s["kind"]=="camera"]
    tabledir=root/"crater-tables"
    source=control_craters.available(app,tid,dict(ids=ids,run=rid))
    if args.prepare:
        tabledir.mkdir(exist_ok=True)
        details=[]
        for view,name in zip(source["items"],SMOKE,strict=True):
            ortho=root/"app"/"production"/tid/rid/"results"/view["step"]/view["name"]
            assert digest(ortho)==view["sha256"]
            text,proof=rebase(args.archive,name,ortho)
            f=tabledir/(name+".csv")
            f.write_text(text)
            details.append(dict(proof,csv=f.name,sha256=digest(f),view=view))
        atomic_json(tabledir/"proof.json",dict(run=rid,items=details))
    tables={}
    for view,proof in zip(source["items"],document(tabledir/"proof.json")["items"],strict=True):
        table=tabledir/proof["csv"]
        assert view["sha256"]==proof["view"]["sha256"] and proof["sha256"]==digest(table)
        tables[view["camera"]]=dict(image_sha256=view["sha256"],text=table.read_text())
        if args.original:
            tables[view["camera"]].update(original_tables(app,tid,tabledir,args.archive,proof))
    opts=dict(methods=["rootsift","phase"] if args.combined else [],holdout="tune",stride=4,block=512,search=args.search)
    return app,tid,dict(ids=ids,connections=dict(mode="auto"),guided=dict(run=rid,options=opts,
        detections=dict(catalogues=tables,params=dict(signal="directional"),confirmed=True)))


def review(app,tid,run):
    state=wait(lambda:next(s for s in app.control.history(tid) if s["id"]==run))
    result=app.control.detail(tid,run,state["versions"][0]["id"])
    assert not result["stale"]
    print("reviewed",result["summary"]["reviewed"],"connected",result["summary"]["connected"])
    for edge in result["schedule"]["pairs"]:
        print(edge["left"],edge["right"],edge.get("accepted_methods"),edge.get("rejected"),
              edge.get("craters"),edge.get("failure"))
    landmarks=Counter()
    worst=[0.,0.]
    for row in result["overrides"].values():
        assert row["purpose"] in ("fit","tune")
        for entry in [row["evidence"],*row.get("edge_evidence",[])]:
            if entry["method"]=="landmark":
                assert entry.get("crater")
                landmarks[row["purpose"]]+=1
                for value in entry["native"]:
                    for dim in range(2):
                        worst[dim]=max(worst[dim],value[dim+2])
    print("measured crater features",landmarks,"worst round trip m / px",worst)
    return result


def solve(app,tid,run,net):
    import numpy as np
    api=app.adjustments
    assert net["summary"]["connected"] and not net["stale"]
    done=api.history(tid,run)
    if not done:
        body=dict(version=net["version"],options=dict(mode="joint",anchors=[0],surface_index=0))
        plan=api.preview(tid,run,body)
        receipt=api.start(tid,run,dict(body,reviewed=plan["reviewed"]))
        done=[wait(lambda:next(i for i in api.history(tid,run) if i["id"]==receipt["id"]))]
    result=api.detail(tid,run,done[0]["id"])
    assert not result["stale"]
    print("joint",done[0]["id"],result["tracks"])
    print("tune",result["diagnostics"]["relative"]["tune"]["groups"])
    for edge in net["schedule"]["pairs"]:
        a,b=edge["left"],edge["right"]
        for mode in ("fit","tune"):
            points=[m for t in net["overrides"].values() if t["purpose"]==mode
                for m in (t["evidence"],*t.get("edge_evidence",[]))
                if m["scenes"]==[a,b] and m.get("crater")]
            if points:
                dist=np.array([np.subtract(*p["xy"]) for p in points])
                print(a,b,mode,len(points),"ΔXY q10/50/90 m",np.percentile(dist,(10,50,90),axis=0).round(3).tolist())


if __name__=="__main__":
    p=ArgumentParser(description=__doc__)
    p.add_argument("root",type=Path)
    p.add_argument("archive",type=Path)
    p.add_argument("--prepare",action="store_true")
    p.add_argument("--start",action="store_true")
    p.add_argument("--combined",action="store_true")
    p.add_argument("--original",action="store_true")
    p.add_argument("--search",type=int,default=120)
    p.add_argument("--run")
    p.add_argument("--solve",action="store_true")
    args=p.parse_args()
    root=args.root.resolve()
    assert root.is_relative_to(Path(__file__).resolve().parents[1]/"tmp")
    app,tid,body=setup(root,args)
    if args.start:
        plan=app.control.preview(tid,body)
        print("eligible",[x["eligible"] for x in plan["schedule"]["guided"]["craters"]["inputs"]])
        if args.original:
            for r in plan["schedule"]["guided"]["craters"]["inputs"]:
                tx=r["transfer"]
                print("transfer",tx["name"],tx["kept"],tx["median_px"],tx["rejected"])
                assert tx["kept"]+sum(tx["rejected"].values())==r["eligible"]
        args.run=app.control.start(tid,dict(body,reviewed=plan["reviewed"]))["id"]
        print("run",args.run)
    if args.run:
        net=review(app,tid,args.run)
        if args.solve:
            solve(app,tid,args.run,net)
