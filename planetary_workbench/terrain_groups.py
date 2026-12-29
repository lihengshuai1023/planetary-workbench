"""Join frozen stereo branches from the same task. Never merge patched DEMs as measurements."""
import re

from .auditstate import fingerprint
from .domain import ValidationError
from . import production_derived as derived


def validate(raw):
    runs=raw["additional_runs"]
    if not isinstance(runs,list) or not 1<=len(runs)<=31:
        raise ValidationError("跨组融合请追加 1–31 个已结束或暂停的多像对运行")
    used={raw["parent_id"]}
    count=len(raw["pair_ids"])
    for r in runs:
        if (not isinstance(r,dict) or set(r)!={"id","pair_ids","hash"} or
                not isinstance(r["id"],str) or not re.fullmatch("[0-9a-f]{32}",r["id"]) or r["id"] in used or
                not isinstance(r["hash"],str) or not re.fullmatch("[0-9a-f]{64}",r["hash"])):
            raise ValidationError("运行重复或引用不完整，请重新选择其他组")
        ids=r["pair_ids"]
        if (not isinstance(ids,list) or not 1<=len(ids)<=128 or
                any(not isinstance(s,str) or not re.fullmatch("[0-9a-f]{16}",s) for s in ids) or len(set(ids))!=len(ids)):
            raise ValidationError("每组至少选择一对可用影像，同组内请勿重复")
        used.add(r["id"])
        count+=len(ids)
    if count>256:
        raise ValidationError("一次跨组最多复核 256 对，请取消重复组或按分区合并")


def offset(grid,src):
    if (grid["radius_m"]!=1737400 or any(src[k]!=grid[k] for k in ("radius_m","proj","resolution_m"))):
        raise ValidationError("各组月球基准、投影和格距需一致，请使用同一任务格网重新生成")
    dx=(src["extent"][0]-grid["extent"][0])/grid["resolution_m"]
    dy=(grid["extent"][3]-src["extent"][3])/grid["resolution_m"]
    if any(abs(d-round(d))>1e-6 or round(d)<0 or round(d)+src[k]>grid[k] for d,k in ((dx,"width"),(dy,"height"))):
        raise ValidationError("组间格网错位或越界，不会对原始点数和质量层插值，请核对分区和格网原点")
    return [round(dx),round(dy)]


def union_grid(region,grids):
    from .production_grid import make_grid
    base=grids[0]
    scopes=[g.get("partition_scope") for g in grids]
    if all(g==base for g in grids):
        offset(base,base)
        return base
    scope=None
    if all(scopes):
        if any(s["grid_key"]!=scopes[0]["grid_key"] or s["options"]!=scopes[0]["options"] for s in scopes):
            raise ValidationError("分区版本不同，请选同一套分区，或返回原检索恢复分区设置")
        scope=dict(scopes[0],tile_ids=sorted({t for s in scopes for t in s["tile_ids"]}))
    edge=min((g["tiling"]["edge"] for g in grids if "tiling" in g),default=2048)
    grid=make_grid(region,base["resolution_m"],kind="output",tile_size=edge,partition_scope=scope)
    for g in grids:
        offset(grid,g)
    return grid


def cameras(root,tid,parts):
    """Keep the actual camera for each image. A common terrain does not imply a common adjustment."""
    images=[]
    lookup={}
    exposures={}
    updated=[]
    components={}
    maps=[]
    surface=parts[0]["camera_solution"]["surface"]
    for part in parts:
        sol=part["camera_solution"]
        if sol["surface"]!=surface:
            raise ValidationError("各组平差使用的地形依据不同，请先统一形状面再复核相机")
        key=sol["binding"]["id"]
        comp=components.setdefault(key,dict(indices=[],binding=sol["binding"],network_sha256=sol["network_sha256"]))
        if comp["binding"]!=sol["binding"] or comp["network_sha256"]!=sol["network_sha256"]:
            raise ValidationError("同一相机解编号的版本或摘要不一致")
        local=[]
        for image,camera in zip(part["images"],sol["updated"],strict=True):
            # One observation can contain two distinct NAC strips. A different
            # registration or processing level of the same strip is not a new view.
            exposure=(image.get("sensor"),image.get("observation"),image.get("instrument"))
            if not all(exposure):
                raise ValidationError(f"{image['product_id']} 缺少观测或相机身份，请复核原片后再跨组使用")
            if exposures.setdefault(exposure,image["id"])!=image["id"]:
                raise ValidationError(f"{image['product_id']} 同一相机曝光登记了不同输入，请在各组使用同一份原片和改正")
            i=lookup.get(image["id"])
            if i is None:
                i=lookup[image["id"]]=len(images)
                images.append(image)
                updated.append(camera)
                comp["indices"].append(i)
            elif i not in comp["indices"] or images[i]!=image or updated[i]!=camera:
                raise ValidationError(f"共用影像 {image['product_id']} 在各组使用不同的相机或改正。请统一相机版本，或只选择其中一版")
            local.append(i)
        maps.append(local)
    members=list(components.values())
    solution=dict(components=members,updated=updated,surface=surface)
    verify(root,tid,images,solution,record_splits=True)
    if len(members)==1:
        solution=dict(binding=members[0]["binding"],network_sha256=members[0]["network_sha256"],updated=updated,surface=surface)
    return images,solution,maps


def verify(root,tid,images,solution,*,record_splits=False,**checks):
    from .joint_adjustment import frozen
    seen=[]
    for comp in solution["components"]:
        ids=comp["indices"]
        proof=frozen(root,tid,comp["binding"],[images[i]["id"] for i in ids],with_split=True,**checks)
        if record_splits and proof.get("laser_split"):
            comp["laser_split"]=proof["laser_split"]
        elif "laser_split" in comp and proof.get("laser_split")!=comp["laser_split"]:
            raise ValidationError("该组的 LOLA 控制点或整轨划分已变化，请重新检查融合方案")
        if (proof["network_sha256"]!=comp["network_sha256"] or proof["surface"]!=solution["surface"] or
                proof["updated"]!=[solution["updated"][i] for i in ids]):
            raise ValidationError("跨组相机解、地形或控制网已改变，请返回对应的像对组重新核对")
        seen.extend(ids)
    if sorted(seen)!=list(range(len(images))):
        raise ValidationError("各组相机与输入影像不一一对应")


def check_splits(solution, tuned=None):
    """Check frozen provenance only. Never read withheld spots in a production plan."""
    used=[(c["binding"]["id"],c["laser_split"]) for c in solution.get("components",[solution]) if c.get("laser_split")]
    if tuned:
        used.append(("调权基线",{k:tuned[k] for k in ("collection","reviewed","source","sha256")}))
    if not used:
        return None
    split=used[0][1]
    compatible=all(s==split for _,s in used)
    if compatible:
        message=f"LOLA 检验须使用点集 {split['collection'][:8]}、分组 {split['reviewed'][:8]} 的留出轨道。"
    else:
        ids="、".join(k[:8] for k,_ in used)
        message=(f"相机解 {ids} 的 LOLA 点集或冻结分组不同。可融合地形，但不能用任一组的留出点检验整体。"
                 "如需整轨检验，请先统一各组控制点版本再重建，或准备独立的外部检核点 CSV。")
    return dict(compatible=compatible,message=message,collection=split["collection"] if compatible else None,
                reviewed=split["reviewed"] if compatible else None)


def prepare(catalog,task,report,opts,path,state,source,invalid):
    from . import terrain_fusion
    root=catalog.store.data_dir
    tid=task["id"]
    # Each input goes through exactly the same checks as the original single-parent path.
    # No single branch may resolve a prior. Only the complete set of pairs,
    # camera versions and registered files can be compared with a baseline.
    local={k:v for k,v in opts.items() if k not in ("additional_runs","weighting","weight_base","tune_run")}
    parts=[terrain_fusion.prepare(catalog,task,report,local,path,state,source,invalid)]
    parents=[(source,state,invalid)]
    for r in opts["additional_runs"]:
        branch=derived.parent(root,tid,r["id"])
        _,other,snap,_=branch
        if (other["hash"]!=r["hash"] or snap.get("region")!=task.get("region")
                or not derived.same_extent(source,snap)):
            raise ValidationError("追加的运行已变更或出图范围不一致，请刷新后选择同一范围的像对")
        if source.get("targets")!=snap.get("targets") and "target_version" not in opts:
            raise ValidationError("组间目标版本不同，请在融合时明确选用当前生产目标")
        sub=dict(local,parent_id=r["id"],pair_ids=r["pair_ids"])
        parts.append(terrain_fusion.prepare(catalog,task,report,sub,*branch))
        parents.append((snap,other,branch[3]))
    grids=[p["grids"]["output"] for p in parts]
    grid=union_grid(task["region"],grids)
    images,solution,maps=cameras(root,tid,parts)
    groups=[]
    seen={}
    for part,src,mapping in zip(parts,grids,maps,strict=True):
        rid=part["upstream"]["id"]
        tiles=set(src.get("partition_scope",{}).get("tile_ids",[]))
        for p in part["groups"]:
            key=tuple(sorted(mapping[i] for i in p["indices"]))
            if key in seen and (not tiles or not seen[key] or tiles & seen[key]):
                raise ValidationError(f"第 {p['number']} 对与其他组重复使用同一观测组合，请在重叠区域保留一份")
            seen.setdefault(key,set()).update(tiles)
            group=dict(p,indices=[mapping[i] for i in p["indices"]],number=len(groups)+1,
                       id=fingerprint([rid,p["id"]])[:16],source_pair=p["id"],source_run=rid,
                       source_number=p["number"],camera_id=part["camera_solution"]["binding"]["id"])
            if part is not parts[0]:
                group["files"]={role:rid+"/"+fid for role,fid in p["files"].items()}
            groups.append(group)
    if len({g["id"] for g in groups})!=len(groups):
        raise ValidationError("跨组像对编号冲突，请重新选择")
    data=parts[0]
    from .pair_evidence import freeze
    batches=[]
    for part,(snapshot,history,bad),native in zip(parts,parents,grids,strict=True):
        entry=dict(run=part["upstream"]["id"],camera=part["camera_solution"]["binding"]["id"],
                   blocks=(native.get("partition_scope") or {}).get("tile_ids",[]),
                   selected=[p["id"] for p in part["groups"]])
        if snapshot.get("camera_review"):
            entry["forecast"]=freeze(snapshot,history,bad,part["groups"])
        batches.append(entry)
    data["selection_forecast"]=dict(batches=batches)
    n=grid["width"]*grid["height"]
    # Every pair keeps its own quality layers on the union grid. The merge
    # layers exist once and the original camera/cloud workspaces are serial.
    def outputs(area,pairs):
        size=terrain_fusion.raster_bytes(area,len(pairs))
        if opts.get("point_fusion"):
            size+=terrain_fusion.point_bytes(area,[p["cloud_pixels"] for p in pairs],
                                            [p.get("inside_points",p["cloud_pixels"]) for p in pairs])
        return size
    workspace=max(p["estimate"]-outputs(src,p["groups"])
                  for src,p in zip(grids,parts,strict=True))
    estimate=outputs(grid,groups)+workspace
    estimate+=sum(g["width"]*g["height"] for g in grids if g!=grid)
    data.update(title=f"跨组 DEM 质检与融合 · {len(parts)} 组 · {len(groups)} 对",images=images,
                camera_solution=solution,groups=groups,grids=dict(output=grid),estimate=estimate,
                additional_parents=[p["upstream"] for p in parts[1:]],
                source_grids={p["upstream"]["id"]:g for p,g in zip(parts,grids)},
                cell_pixels=max(p["cell_pixels"] for p in parts))
    if opts.get("point_fusion"):
        data["title"]+=" · 逐点联合"
    data["warnings"].append(f"按 {len(parts)} 个运行的核心区并集统计，{len(images)} 景、{len(groups)} 对。共享观测限权，补缺不计立体支撑。")
    if "components" in solution:
        prior=data.pop("laser_preflight",None)
        if prior and prior["message"] in data["warnings"]:
            data["warnings"].remove(prior["message"])
        if preflight:=check_splits(solution):
            data["laser_preflight"]=preflight
            data["warnings"].insert(0,preflight["message"])
        data["warnings"].append("包含不同相机解。各对必须通过共同基准的重叠及偏移检查，证据不足会停止。仅报告偏差或留出区未改善时保留原高程，仍可能有残余错位。后续按相机解分别正射。")
    from .production import digest
    from pathlib import Path
    data["algorithm"]["terrain_groups.py"]=digest(Path(__file__))
    if "weighting" in opts:
        if {g["sensor"] for g in groups}!={"nac","shadowcam"}:
            raise ValidationError("局部跨源调权要求两种传感器都有像对")
        for name in ("terrain_weighting.py","terrain_prior.py"):
            data["algorithm"][name]=digest(Path(__file__).with_name(name))
        data["estimate"]+=n*24
        data["title"]+=" · 局部调权试验"
        data["warnings"].append("仅在两源一致区调整贡献，冲突候选保留待复核，不写入高程。")
        if "weight_base" in opts:
            from .terrain_prior import freeze as freeze_prior
            weight=freeze_prior(root,tid,opts,data)
            data["weight_source"]=weight
            data["estimate"]+=sum(f["size"] for f in weight["source"]["files"])
            data["warnings"].append(f"核对全部 {len(parts)} 组相机和像对，复用基线 {opts['weight_base'][:8]} 的逐对质检文件，运行前重新校验摘要。")
            if "tune" in weight:
                fit=weight["tune"]
                preflight=check_splits(solution,fit["laser"])
                if not preflight["compatible"]:
                    raise ValidationError(preflight["message"])
                if not data.get("laser_preflight"):
                    data["laser_preflight"]=preflight
                    data["warnings"].insert(0,preflight["message"])
                data["warnings"].append(f"仅用调参组 {fit['orbits']} 轨、{fit['points']} 个共同光斑。"
                                        +("支撑不足，回退对称先验 0.5。" if fit["fallback"] else
                                          f"按轨等权，NAC 先验 {fit['prior']:.4f}。")
                                        +"这些光斑已参与调参，以后只能作同点对照。")
                if "rematch" in opts:
                    data["warnings"].append("重匹配后沿用先前拟合的先验，需重新验证。")
    return data


def overview(snap,state,*,details=False):
    """A summary of recorded steps, not approval to reuse them. No worker reconciliation."""
    from .production_pairs import status
    from .production import ACTIVE
    from collections import Counter
    grid=snap["grids"]["output"]
    rows=status(snap,state,{})
    progress=Counter(r["status"] for r in rows)
    summary=dict(hash=state["hash"],spacing=grid["resolution_m"],scene_count=len(snap["images"]),
                 blocks=grid.get("partition_scope",{}).get("tile_ids",[]),
                 solution=snap["camera_solution"]["binding"]["id"],
                 targets=(snap.get("targets") or {}).get("version"),counts=dict(progress),
                 compared=(snap.get("camera_review") or {}).get("previous",{}).get("version"),
                 completed=len(state["completed"]),total=len(snap["steps"]),
                 backup_count=sum("backup_for" in p for p in rows),pair_count=len(rows),
                 problem=str(state.get("error") or next((p["message"] for p in rows if p["message"]),""))[:250])
    if details:
        # Retry can replace a single pair while keeping the same run and plan.
        # Only include the two report digests needed by each selected branch.
        reports={s["id"]:fingerprint(s) for s in state["completed"] if s["kind"] in ("stereo","dem")}
        summary.update(id=state["id"],created=state["created_at"],active=state["status"] in ACTIVE,
                       binding=snap["camera_solution"]["binding"],
                       network_sha256=snap["camera_solution"].get("network_sha256"),
                       pairs=[dict(id=p["id"],number=p["number"],sensor=p["sensor"],status=p["status"],
                                   primary=p.get("primary"),
                                   reports={k:reports[k] for k in (p["stereo"],p["dem"]) if k in reports},
                                   name=" ＋ ".join(snap["images"][i]["product_id"] for i in p["indices"]),
                                   coverage=p.get("coverage")) for p in rows])
    return summary


def catalog(service,tid,rid=None):
    from . import production
    task=service.store.get_task(tid)
    source=None
    if rid is not None:
        run=service.production._run(tid,rid)
        source=production.snapshot_for(run,production.document(run/"state.json"))
        if not derived.matches_region(source,task):
            raise ValidationError("任务研究区已变化，请核对原运行的出图范围")
    root=service.store.data_dir/"production"/tid
    if not root.exists():
        return []
    rows=[]
    for path in service.production._task_folder(tid).iterdir():
        if not re.fullmatch("[a-f0-9]{32}",path.name) or path.is_symlink() or not path.is_dir():
            continue
        try:
            state=production.document(path/"state.json")
            snap=production.snapshot_for(path,state)
            if (snap["options"].get("pairs") and snap.get("camera_solution") and "trial" not in snap["options"]
                    and derived.matches_region(snap,task)
                    and (derived.same_extent(source,snap) if source is not None else "output_scope" not in snap)):
                rows.append(overview(snap,state,details=True))
        except (ValueError,OSError,TypeError,KeyError,IndexError,AttributeError):
            continue  # Unreadable runs remain visible in the production history's issue list.
    return sorted(rows,key=lambda r:r["created"],reverse=True)
