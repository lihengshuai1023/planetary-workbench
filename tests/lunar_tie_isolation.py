"""Replay the workbench's strict remeasurement on a frozen, complete prefix.

The old and new HNP runs live in two isolated test libraries. No cross-task
path is added to the application. Only complete tracks in the requested
prefix are evaluated, including all their direct edges. A partially ready
track is deferred even if two of its scenes can already be read.
"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from lunar_camera_transfer import (atomic_json, fingerprint, joint_replay, lattice,
                                   native, require)
from lunar_scale_check import orthos
from planetary_workbench import (control_ground, joint_fine_source as fine,
                                  joint_remeasure as measure, joint_transfer as transfer)
from planetary_workbench.production import digest, invalid_steps
from planetary_workbench.production_inputs import check_source


def complete_tracks(tracks,first,last,only=None):
    selected={}
    deferred=[]
    for key,t in tracks.items():
        if only and key not in only:
            continue
        require(t["purpose"]=="tune" and all(i in t["sl"] for edge in t["edges"] for i in edge),
                "只接收原调参轨迹和对应的直接边")
        ready=[list(e) for e in t["edges"] if first<=1+max(e)<=last]
        if ready:
            if max(t["sl"])<last:
                selected[key]=t
            else:
                deferred.append(dict(track=key,ready=ready,awaiting=sorted(i+1 for i in t["sl"] if i>=last)))
    return selected,deferred


def bundle_for(old,new,net,count):
    ready,base=orthos(new),orthos(old)
    names_by_path={str(old.camera(p,False)[0]):p for p in old.cameras}
    products=[names_by_path[i["path"]] for i in net["images"][:count]]
    require(all(k in ready and k in base for k in products),"请缩小到两版都已完成的连续景号范围")
    require(not new.plan.get("upstream") and new.plan["options"]["mode"] in ("dom","ortho") and
            new.grid["resolution_m"]<old.grid["resolution_m"],"请选择更细的原相机逐景正射")
    images=[dict(path=str(new.camera(k,False)[0])) for k in products]
    bad=invalid_steps(new.run,new.state,new.plan)
    bundle=control_ground._bindings(new.run,new.state,new.plan,bad,images,only={ready[k]["id"] for k in products})
    bundle["products"]=products
    bundle["units"]=[ready[k]["result"]["unit"] for k in products]
    require(bundle["units"]==[base[k]["result"]["unit"] for k in products],"正射的定量单位已变化")
    for item in [bundle["terrain"],*bundle["ortho"]]:
        require(digest(check_source(item))==item["sha256"],"正射或地形摘要不符")
    return bundle


def run(opt,old,new,net,source,original,training,project,config,cameras,solution,frozen,token,path):
    count=min(len(net["images"]),opt.last)
    require(1<=opt.first<=count,"请核实试验的景号范围")
    mapping=[dict(prior=i) for i in range(len(net["images"]))]
    tune,omitted=transfer.tune_tracks(net,net,mapping)
    tested,deferred=complete_tracks(tune,opt.first,count,opt.track)
    require(tested and (not opt.track or set(tested)==set(opt.track)),"没有完整的指定调参轨迹")
    print("complete tracks",len(tested),"pairs",sum(len(t["edges"]) for t in tested.values()),
          "deferred tracks",len(deferred),"omitted",omitted)
    scale=lattice.reuse(original,new.grid)
    bundle=bundle_for(old,new,net,count)
    request=dict(run=new.run.name,radius_m=opt.radius,secondary_m=opt.secondary,search_m=opt.distance)
    detail=dict(grid=scale["grid"],settings=fine.settings(request,new.grid["resolution_m"]),
                algorithm=fine.fingerprint_method(),thresholds=source["options"])
    pad=2*original["resolution_m"]
    plan=dict(source_grid=original,target_grid=original,pad_m=pad,remeasure=detail)
    target=dict(net,images=net["images"][:count])
    with TemporaryDirectory(dir=new.root,prefix="isolated-optics-") as tmp:
        runtime=native.Runtime(Path(tmp),config)
        runtime.verify()
        runtime.build()
        prepared=measure._measure_verified(plan,runtime,bundle,target,tested,source,training,print)
        variants=prepared[2]
        before,after=joint_replay.reproject(runtime,tested|variants,net["images"],cameras,frozen["surface"],
                                            solution["options"]["roundtrip_px"],
                                            lambda i,_,n:print("camera readback",i+1,n))
        base=joint_replay.assess(tested,cameras,solution,before,after,[original],training,project,pad,
                                 include_raw=False)
        summary=measure.finish(plan,runtime,prepared,base,cameras,solution,before,after,training,project,print)
        runtime.verify()
        payload=runtime.work/"remeasure.jsonl"
        require(digest(payload)==summary["sha256"],"逐点结果校验失败")
        rows=[json.loads(line) for line in payload.read_bytes().splitlines()]
    print("optical support",summary["support"],"status",summary["status"])
    for label,group in summary["groups"].items():
        print(label,"pairs",group["paired"],"/",group["total"],"changes",group["comparisons"],
              "RMSE",{k:round(v["rmse"],5) if v.get("rmse") is not None else None
                      for k,v in group["errors"].items()})
    if opt.track:
        for row in rows:
            print(row["track"],row["status"],row["support"],[row.get(k) for k in measure.METHODS])
    if path:
        atomic_json(path,dict(scope="relative_tune_only",accuracy="not_evaluated",isolate_windows=True,
                             source=old.run.name,trial=new.run.name,network=token,solution=frozen["binding"],
                             method=detail["algorithm"],request=request,settings=detail["settings"],
                             subset=[opt.first,count],inputs=fingerprint(bundle),deferred=deferred,
                             omitted=omitted,summary=summary,pairs=rows))

