"""Test re-measuring development tracks on a second, verified ortho grid.

Use workbench Python. The isolated ASP interpreter reads the map windows.
This script never edits a network. It writes a
new diagnostic in the isolated trial library only, not a production solution.
An unchanged map measurement is reprojected as a control for interpolation.
"""
from argparse import ArgumentParser
from collections import Counter, defaultdict
from contextlib import ExitStack
import json
import math
import re
from pathlib import Path
import sys
import tempfile

import numpy as np
from osgeo import gdal
from pyproj import Proj

root=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(root),str(root/'tests')]
from lunar_camera_transfer import (Library, correspondence, require, lattice, native, joint, joint_replay,
                                   version_spacing, document, fingerprint, atomic_json)
from lunar_scale_check import open_ortho, orthos, artifact
from planetary_workbench import control_ground


def reference(lib):
    import ground_match as core
    step,=[s for s in lib.state["completed"] if s["kind"]=="reference"]
    f,=[item for item in step["files"] if item["role"]=="product"]
    path=artifact(lib.run/"results"/step["id"],f,full=True)
    return core.raster(dict(path=str(path)),lib.run.name,"reference")


def classify(first,second,res,opts):
    if not first:
        return "missing_peak"
    if not second:
        return "missing_other_scale"
    if first["score"]<opts["correlation"] or second["score"]<.9*opts["correlation"]:
        return "weak"
    if first["gap"]<opts["peak_gap"]:
        return "ambiguous"
    if first["closure"]>opts["consistency"]*res:
        return "reciprocal"
    if math.dist(first["delta"],second["delta"])>1.5*opts["consistency"]*res:
        return "unstable"
    return "supported"


def candidates(old,new,net,tracks,options):
    import cv2 as cv
    from lunar_tie_patches import diagnose,resolve
    import ground_match as core
    cv.setNumThreads(1)
    original=orthos(old)
    ready=orthos(new)
    old_keys={str(old.camera(p,False)[0]):p for p in old.cameras}
    names=[old_keys[i["path"]] for i in net["images"]]
    new_keys={name:new.camera(name,False)[0] for name in names if name in ready}
    images={}
    for i,name in enumerate(names):
        if name in ready:
            require(original[name]["result"]["unit"]==ready[name]["result"]["unit"],"正射单位不符")
            st,=[f for f in new.cameras[name]["files"] if f["role"]=="product"]
            info=new.scenes[name]
            images[i]=dict(path=str(new_keys[name]),sha256=st["sha256"],attrs=st["attrs"],
                           width=info["samples"],height=info["lines"])
    opts=net["schedule"]["guided"]["options"]
    res=new.grid["resolution_m"]
    plan=defaultdict(lambda:dict(points=[]))
    rows={}
    with ExitStack() as stack:
        terrain=stack.enter_context(reference(new))
        opened={}
        for code,t in net["overrides"].items():
            if t.get("purpose")!="tune" or t.get("status")!="tune" or options.track and code not in options.track:
                continue
            for edge in t["links"]:
                a,b=edge
                if not (options.first<=b+1<=options.last and a in images and b in images):
                    continue
                xy=resolve(net,old,code,edge)
                for i in edge:
                    if i not in opened:
                        opened[i]=stack.enter_context(open_ortho(new,ready[names[i]],names[i]))
                        require(opened[i].GetSpatialRef().IsSame(terrain.GetSpatialRef()),"正射与地形的投影不一致")
                surface=core.Height(terrain,opened[a].GetSpatialRef())
                key=f"{code}:{a}:{b}"
                require(key not in rows and a<b,"重复连接或方向异常")
                start={m["index"]:(m["sample"],m["line"]) for m in t["measures"] if m["active"]}
                tracks[key+":original"]=dict(purpose="tune",sl={i:start[i] for i in edge},edges=[(a,b)])
                record=rows[key]=dict(track=code,edge=edge,pair=[names[i] for i in edge],xy=xy)
                loc=diagnose([opened[i] for i in edge],new.grid,xy,[options.radius,options.secondary],options.distance,full_support=False)
                f,g=loc[options.radius],loc[options.secondary]
                record.update(local=loc,support=classify(f,g,res,opts))
                for variant in ("same","forward","reverse"):
                    if not f and variant!="same":
                        continue
                    measured=[list(pt) for pt in xy]
                    # Directional checks keep the template fixed. Never set
                    # the other location from a calculated camera residual.
                    if variant!="same":
                        j=int(variant=="forward")
                        shift=f["delta" if j else "reverse"]
                        measured[j]=[x+dx for x,dx in zip(xy[j],shift)]
                    xyz=[surface.at(p) for p in measured]
                    if all(pt is not None for pt in xyz):
                        plan[a,b]["points"].append(dict(id=key,variant=variant,xy=measured,xyz=xyz))
    require(rows and (not options.track or {r["track"] for r in rows.values()}==set(options.track)),
            "只有指定区域内已保存的调参量测可以比较")
    return rows,images,plan


def read_proposals(runtime,opt,new,token):
    # Use the same division of labour as the workbench. OpenCV is in
    # the ASP environment, spatial classification in the project venv.
    args=[str(runtime.prefix/"bin/python"),"-I","-B",str(Path(__file__).resolve()),
          str(opt.reference.resolve()),str(opt.trial.resolve()),"--prior",opt.prior,
          "--first",str(opt.first),"--last",str(opt.last),"--radius",str(opt.radius),
          "--secondary",str(opt.secondary),"--distance",str(opt.distance),"--optics"]
    if opt.track:
        args.extend(["--track",*opt.track])
    payload=json.loads(runtime.run(args,"optical",timeout=1200,limit=96*1024**2))
    require(payload["version"]==token and payload["trial"]==new.run.name,"运行或量测版本不符")
    tracks=payload["tracks"]
    for item in tracks.values():
        item["sl"]={int(i):xy for i,xy in item["sl"].items()}
    rows=payload["rows"]
    images={int(i):v for i,v in payload["images"].items()}
    proposals={tuple(edge):pair for edge,pair in payload["plan"]}
    print("held-out pairs",len(rows),"support",dict(Counter(r["support"] for r in rows.values())))
    return tracks,rows,images,proposals


def metrics(rows):
    def error(records,variant,mode):
        d=[math.hypot(*r[variant][mode]) for r in records]
        return None if not d else dict(rmse=math.sqrt(np.mean(np.square(d))),median=float(np.median(d)),
                                        p90=float(np.percentile(d,90)),maximum=max(d))
    variables=("original","same","forward","reverse")
    common=[r for r in rows if all((e:=r.get(k)) and e["eligibility"]=="used"
            and "adjusted" in e and "before" in e for k in variables)]
    return dict(total=len(rows),points=len({r["track"] for r in rows}),common=len(common),
                common_tracks=len({r["track"] for r in common}),
                before={k:error(common,k,"before") for k in variables},
                adjusted={k:error(common,k,"adjusted") for k in variables})


def main():
    ap=ArgumentParser(description=__doc__)
    ap.add_argument("reference",type=Path)
    ap.add_argument("trial",type=Path)
    ap.add_argument("--prior",default="gradient-dense")
    ap.add_argument("--track",nargs="+")
    ap.add_argument("--radius",type=int,default=112)
    ap.add_argument("--secondary",type=int,default=160)
    ap.add_argument("--distance",type=int,default=64)
    ap.add_argument("--first",type=int,default=1)
    ap.add_argument("--last",type=int,default=100)
    ap.add_argument("--isolate-windows",action="store_true",
                    help="Use production window masks and whole tracks in a completed prefix")
    ap.add_argument("--optics",action="store_true")
    ap.add_argument("--save")
    ap.add_argument("--full",action="store_true")
    opt=ap.parse_args()
    require(opt.radius>0 and opt.secondary>opt.radius and opt.distance>0,"请检查窗口和搜索半径")
    gdal.UseExceptions()
    gdal.SetConfigOption("GDAL_PAM_ENABLED","NO")
    gdal.SetCacheMax(192*1024**2)
    old,new=Library(opt.reference),Library(opt.trial)
    if opt.save:
        require(re.fullmatch(r"[a-z0-9_-]{1,55}",opt.save),"记录名不合规")
        path=new.root/("patches-"+opt.save+".json")
        require(not path.exists() and not path.is_symlink(),"不覆盖原有结果，请换记录名")
    require(not new.plan.get("camera_solution") and not old.plan.get("camera_solution"),
            "此试验需要未重复改正过的正射")
    job,net,token=old.network(opt.prior)
    if opt.optics:
        require(not opt.isolate_windows,"严格复核由主程序调用工作台窗口，不可单独调用旧版光学子程序")
        tracks={}
        rows,images,proposals=candidates(old,new,net,tracks,opt)
        print(json.dumps(dict(tracks=tracks,rows=rows,images=images,plan=list(proposals.items()),
                              version=token,trial=new.run.name),allow_nan=False))
        return
    original=lattice.describe(old.grid,net["schedule"]["guided"]["options"])
    split=lattice.rescale(original,new.grid)["grid"]
    frozen=correspondence(old,new,job,opt.full)
    require(token==frozen["network_sha256"],"原控制网版本不符")
    prior=joint._run(old.root/"app",old.task,job["run"])
    work=joint._work(prior,frozen["binding"]["id"])
    state,solution=joint._read(work)
    plan=document(work/"plan.json")
    require(state["solution_sha256"]==frozen["binding"]["solution_sha256"] and
            fingerprint(plan)==solution["plan_sha256"],"相机解版本异常")
    cameras={r["index"]:r for r in frozen["updated"]}
    require(set(cameras)==set(range(len(net["images"]))) and all(
        cameras[i]["input_sha256"]==img["sha256"] for i,img in enumerate(net["images"])), "相机次序不一致")
    project=Proj(original["proj"])
    training=joint_replay.FitLocations(version_spacing(old,job))
    training.read(joint.checked_bytes(work/"output"/"rays.csv",solution["exports"]["rays.csv"],256*1024**2),project)
    if opt.isolate_windows:
        from lunar_tie_isolation import run
        from planetary_workbench import joint_transfer
        verified,match,source=joint_transfer.network(prior,job["version"])
        require(match==token and lattice.describe(source["grid"],source["options"])==original,
                "原网摘要或空间留出分区变化")
        return run(opt,old,new,verified,source,original,training,project,plan["runtime"],cameras,solution,frozen,
                   token,path if opt.save else None)
    src=dict(options=net["schedule"]["guided"]["options"],grid=new.grid)
    limit=solution["options"]["roundtrip_px"]
    with tempfile.TemporaryDirectory(dir=new.root,prefix="tie-diagnostic-") as tmp:
        runtime=native.Runtime(Path(tmp),plan["runtime"])
        runtime.verify()
        tracks,rows,images,proposals=read_proposals(runtime,opt,new,token)
        runtime.build()
        control_ground._points(runtime,src,images,proposals,lambda i:print("back-project",i+1))
        for edge,pair in proposals.items():
            for p in pair["points"]:
                key=p["id"]
                if None in p["native"]:
                    continue
                sl={i:tuple(v[:2]) for i,v in zip(edge,p["native"])}
                tracks[key+":"+p["variant"]]=dict(purpose="tune",sl=sl,edges=[edge])
                rows[key].setdefault("measurements",{})[p["variant"]]=p["native"]
        before,after=joint_replay.reproject(runtime,tracks,net["images"],cameras,frozen["surface"],limit,
                                           lambda i,_,n:print("camera readback",i+1,n))
        runtime.verify()
    result=joint_replay.assess(tracks,cameras,solution,before,after,[original,split],training,project,
                               2*max(original["resolution_m"],split["resolution_m"]))
    rejected=defaultdict(set)
    for entry in result["pairs"]:
        key,variant=entry["point"].rsplit(":",1)
        row=rows[key]
        row[variant]={k:entry[k] for k in ("eligibility","adjusted","before","zone","sensor") if k in entry}
        if entry["eligibility"]!="used":
            rejected[row["track"],variant].add(entry["eligibility"])
    # Points spanning more than one link remain in the same development group.
    for row in rows.values():
        for variant in ("original","same","forward","reverse"):
            if variant in row and rejected[row["track"],variant]:
                row[variant]["eligibility"]="+".join(sorted(rejected[row["track"],variant]))
    summary={}
    for label,group in [("paired",list(rows.values())),("supported",[r for r in rows.values() if r["support"]=="supported"])]:
        stat=summary[label]=metrics(group)
        print(label,"RMSE",stat["total"],stat["common"],
              {key:round(v["rmse"],5) if v else None for key,v in stat["adjusted"].items()})
    report=dict(source=old.run.name,trial=new.run.name,network=token,solution=state["solution_sha256"],
                spacing=[old.grid["resolution_m"],new.grid["resolution_m"]],radius_m=opt.radius,
                secondary_m=opt.secondary,distance_m=opt.distance,track_status=result["track_status"],
                summary=summary,scope="relative_tune_only",accuracy="not_evaluated",pairs=list(rows.values()))
    if opt.save:
        atomic_json(path,report)
    if opt.track:
        for row in rows.values():
            print(row["track"],row["support"],[row.get(v,{}).get("adjusted") for v in ("original","same","forward","reverse")])


if __name__=="__main__":
    main()
