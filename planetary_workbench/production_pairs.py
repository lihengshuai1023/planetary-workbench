"""Shared scene preparation with isolated local or jointly adjusted stereo branches."""
from collections import Counter
from contextlib import contextmanager
import uuid

from .auditstate import fingerprint
from .domain import ValidationError

MAX_PAIRS=128
MAX_LOCAL_SCENES=64
BACKUP_LIMITS={"max_gap_m2":1e14,"min_direct":100,"max_p95_m":10000,"max_lr_px":1000}


def settings(raw,opts):
    rows=raw["pairs"]
    ids=opts["image_ids"]
    if "pair_mode" in raw:
        if raw["pair_mode"]!="local" or opts["mode"]!="dem":
            raise ValidationError("本地组片仅支持逐对 DEM 与试匹配")
        if any(k in raw for k in ("camera_solution","control_network","camera_review","selection_version","camera_change")):
            raise ValidationError("本地组片不能同时绑定联合平差、控制网或已保存的相机复核与选片版本")
        if not 2<=len(ids)<=MAX_LOCAL_SCENES:
            raise ValidationError(f"本地组片请选择 2–{MAX_LOCAL_SCENES} 景不同影像")
        if not opts.get("auto_margin") and opts.get("output_scope") != "images":
            raise ValidationError("本地组片需启用研究区自动裁窗")
        opts["pair_mode"]="local"
    elif opts["mode"] not in ("dem","stereo_dom") or not opts.get("camera_solution"):
        raise ValidationError("多像对生产需从控制网带入同一已核验相机版本并选择立体成果")
    if opts["mode"]!="dem":
        raise ValidationError("请先按多像对生成 DEM")
    if opts.get("windows") or "batch_size" in raw:
        raise ValidationError("多像对请按影像范围出图或启用研究区自动裁窗。手工裁窗需先选择单对")
    if not isinstance(rows,list) or not 1<=len(rows)<=MAX_PAIRS:
        raise ValidationError(f"请选择 1–{MAX_PAIRS} 个同源像对")
    if "trial" in opts:
        if opts["trial"]["zone"]=="area":
            raise ValidationError("多像对试匹配请选择区内小窗，如中心、低纹理或坡面")
        picks=raw.get("trial_pairs",list(range(len(rows))))
        if (not isinstance(picks,list) or not picks or
                any(type(i) is not int or not 0<=i<len(rows) for i in picks) or len(set(picks))!=len(picks)):
            raise ValidationError("请选择本组中的试验像对，不要重复选择")
        opts["trial_pairs"]=sorted(picks)
        trial=opts["trial"]
        if "zones" in trial or opts.get("bundle"):
            from .stereo_trial import METHODS
            # The production state document is bounded. Stay within the
            # previous maximum number of persisted trial step reports.
            per_pair=len(trial.get("zones",[trial["zone"]]))*(1+int(opts.get("bundle",False))+len(trial["methods"]))
            maximum=MAX_PAIRS*(1+len(METHODS))//per_pair
            if len(picks)>maximum:
                raise ValidationError(f"本次试窗和方法组合最多保留 {maximum} 对诊断，请分批填写试验像对序号")
    if "backup_limits" in raw:
        limits=raw["backup_limits"]
        if (not isinstance(limits,dict) or not limits or set(limits)-BACKUP_LIMITS.keys()
                or any(type(v) not in (float,int) or not 0<=v<=BACKUP_LIMITS[k] for k,v in limits.items())):
            raise ValidationError("请核对备用对的缺口、直接落点覆盖、交会误差或左右差门槛")
        opts["backup_limits"]=dict(limits)
    if opts.get("output_scope") != "images" and not opts.get("auto_margin") and ("map_spacing_m" not in opts or any(
            not (k or opts["matching"]).startswith("map_") for k in opts.get("pair_methods",[]))):
        raise ValidationError("多像对需启用研究区自动裁窗，或使用参考地形预投影")
    result=[]
    seen=set()
    for i,p in enumerate(rows):
        if (not isinstance(p,dict) or set(p)-{"left","right","backup_for","backup_below"}
                or p.get("left") not in ids or p.get("right") not in ids or p["left"]==p["right"]):
            raise ValidationError(f"第 {i+1} 对需要不同的左右片，且均在本次输入中")
        key=frozenset((p["left"],p["right"]))
        if key in seen:
            raise ValidationError(f"第 {i+1} 对与已有像对重复，交换左右片仍是同一对")
        seen.add(key)
        if "backup_for" in p:
            j=p["backup_for"]
            if type(j) is not int or not 0<=j<i or "backup_for" in rows[j]:
                raise ValidationError(f"请为第 {i+1} 对选择排在前面的主像对")
            threshold=p.get("backup_below",0.)
            if type(threshold) not in (float,int) or not 0<=threshold<=100:
                raise ValidationError("启用备用对的覆盖率门槛应为 0–100%")
            p=dict(p,backup_below=float(threshold))
        elif "backup_below" in p:
            raise ValidationError("仅备用对可指定启用门槛")
        result.append(dict(p))
    if set(ids)!=set().union(*seen):
        raise ValidationError("有影像没有分配到像对。桥接与锚定景可保留在相机解中，无需列入立体输入")
    if "backup_limits" in opts and not any("backup_for" in p for p in rows):
        raise ValidationError("请先指定备用像对，再设置备用门槛")
    opts["pairs"]=result
    if "selection_version" in raw:
        version=raw["selection_version"]
        if type(version) is not int or not 0<version<2**53:
            raise ValidationError("请重新导入已保存的组片版本")
        opts["selection_version"]=version


def camera_pairs(value, ids):
    """Preserve intended stereo branches through camera preparation, without running stereo."""
    from .control_recipe import validate_pairs
    if (not isinstance(value, dict) or value.keys() - {"pairs", "backup_limits", "inputs"}
            or not isinstance(value.get("pairs"), list) or len(value["pairs"]) > MAX_PAIRS
            or not isinstance(value.get("inputs"), list) or len(value["inputs"]) != len(ids)
            or any(not isinstance(v, list) or len(v) != 3 or v[0] != key
                   or type(v[1]) is not int or v[1] < 1 or not isinstance(v[2], str)
                   or not 1 <= len(v[2]) <= 24 or not v[2].removeprefix("-").isdigit()
                   for v, key in zip(value["inputs"], ids))):
        raise ValidationError("相机准备所用的像对或输入记录不完整，请重新带入组合")
    links = validate_pairs({k:v for k,v in value.items() if k != "inputs"}, ids)
    return dict(links, inputs=value["inputs"])


def membership(images,options):
    """Observation keys from validated camera labels, including the NAC head."""
    from .stereo_pairs import identity
    by_id={v["id"]:identity(v.get("product_id") or "") for v in images}
    result=[]
    for pair in options["pairs"]:
        scenes=[by_id.get(pair.get(k)) for k in ("left","right")]
        if not all(scenes):
            return []
        item=dict(scenes=scenes)
        if "backup_for" in pair:
            item.update(primary=result[pair["backup_for"]]["scenes"],below=pair["backup_below"])
        result.append(item)
    return result


def verify_selection(root,task_id,images,opts,region):
    """Accept only an explicitly imported version and its original main/backup links."""
    import json,sqlite3
    from contextlib import closing
    from .domain import ConflictError
    from .effective_coverage import active_key
    try:
        with closing(sqlite3.connect((root/"search.sqlite3").resolve().as_uri()+"?mode=ro",uri=True)) as db:
            row=db.execute("SELECT document FROM smart_plans WHERE task_id=?",(task_id,)).fetchone()
            current_key=active_key(None,task_id,region,db=db)
    except sqlite3.Error as exc:
        raise ConflictError("无法核对原选片方案，请检查任务记录后再导入") from exc
    doc=json.loads(row[0]) if row else {}
    if (doc.get("version")!=opts["selection_version"] or
            doc.get("region_key")!=current_key or
            doc.get("options",{}).get("partition_scope")!=opts.get("partition_scope")):
        raise ConflictError("已导入的选片版本、范围或分区已变化，请重新导入像对，或改为手动组片")
    primary={g.get("key") or "+".join(g["scenes"]):sorted(g["scenes"]) for g in doc["groups"]}
    reserves=[(sorted(g["scenes"]),primary[g["primary"]],g["below"]) for g in doc.get("backups",[])]
    links=membership(images,opts)
    if not links or any(
        (sorted(p["scenes"]),sorted(p["primary"]),p["below"]) not in reserves if "primary" in p else
        sorted(p["scenes"]) not in primary.values() for p in links
    ):
        raise ConflictError("当前相机或主备对与已选方案不一致，请重新导入或改为手动组片")


def observation(image):
    # describe_camera groups the L/R NAC heads and all levels of an exposure.
    return image["sensor"],image["observation"]


def identify(opts,images):
    lookup={img["id"]:i for i,img in enumerate(images)}
    if opts.get("pair_mode")=="local":
        from .stereo_pairs import identity
        seen=set()
        for image in images:
            scene=identity(image["product_id"]) or image["product_id"]
            key=(image["sensor"],scene)
            if key in seen:
                raise ValidationError(f"{scene} 含多个版本，请只保留一份原片、定标或相机影像并共用于各对")
            seen.add(key)
    pairs=[]
    for i,row in enumerate(opts["pairs"]):
        a,b=(lookup[row[k]] for k in ("left","right"))
        x,y=images[a],images[b]
        if x["sensor"]!=y["sensor"]:
            raise ValidationError(f"第 {i+1} 对跨传感器。可用于控制连接，密集立体须分别选择 NAC 或 ShadowCam 同源像对")
        if (not x.get("observation") or not y.get("observation") or observation(x)==observation(y)
                or not x.get("start") or not y.get("start") or x["start"]==y["start"]):
            raise ValidationError(f"第 {i+1} 对请使用两次不同观测。NAC 同次左右片和重复产品不能组成像对")
        ident=fingerprint(sorted([x["id"],y["id"]]))[:16]
        member=dict(id=ident,number=i+1,indices=[a,b],sensor=x["sensor"],
                    observations=[x["observation"],y["observation"]])
        if "pair_methods" in opts:
            member["matching"]=opts["pair_methods"][i] or opts["matching"]
        if "backup_for" in row:
            parent=pairs[row["backup_for"]]
            member.update(backup_for=parent["id"],primary=parent["number"],backup_below=row["backup_below"])
        pairs.append(member)
    if len({p["id"] for p in pairs})!=len(pairs):
        raise ValidationError("像对标识冲突，请重新核对影像")
    return pairs


def steps(opts,images):
    from .production_plan import build_steps
    from .stereo_trial import adapt
    pairs=identify(opts,images)
    if "trial" in opts:
        pairs=[pairs[i] for i in opts["trial_pairs"]]
    prepared=build_steps("camera",images)
    cameras={s["index"]:s["id"] for s in prepared if s["kind"]=="camera"}
    shared=Counter(i for p in pairs for i in p["indices"])
    prepared=[i for i in prepared if i["index"] in shared]
    for item in prepared:
        item["uses"]=shared[item["index"]]
    result=list(prepared)
    for p in pairs:
        name=("备用" if "backup_for" in p else "第")+str(p["number"])+" 对"
        a,b=p["indices"]
        members=[images[a],images[b]]
        method=p.get("matching",opts["matching"])
        pair=adapt(build_steps("dem",members,method,opts.get("bundle",False),bool(opts.get("auto_margin"))),opts)
        # Reuse the single-pair graph, including a separate adjustment for
        # every trial window. Only the two camera parents are shared.
        names={s["id"]:cameras[p["indices"][s["index"]]] if s["kind"]=="camera"
               else s["id"]+"-"+p["id"] for s in pair}
        for step in pair:
            if step["kind"] not in ("bundle","dem","stereo","trial","trial_site"):
                continue
            deps=[names[k] for k in step["dependencies"]]
            result.append(dict(step,id=names[step["id"]],pair=p,dependencies=deps,
                               label=f"{name} · {step['label']} · {images[a]['product_id']} ＋ {images[b]['product_id']}"))
    return result


def active_images(opts,images):
    """Keep all file identities frozen, prepare only the selected trial cameras."""
    if opts.get("pair_mode")!="local" or "trial_pairs" not in opts:
        return images
    selected={opts["pairs"][n][side] for n in opts["trial_pairs"] for side in ("left","right")}
    return [image for image in images if image["id"] in selected]


def estimate(images,opts,grids):
    """Budget persistent outputs plus the largest concurrent pair workspace."""
    from .production_plan import estimate,RESERVE
    single={k:v for k,v in opts.items() if k!="pairs"}
    pair_images=[[images[i] for i in p["indices"]] for p in identify(opts,images)]
    base=sum(im["size"]+im["samples"]*im["lines"]*16 for im in active_images(opts,images))
    if opts.get("pair_mode")=="local" and "trial_pairs" in opts:
        pair_images=[pair_images[i] for i in opts["trial_pairs"]]
    if "map_spacing_m" in opts:
        from .stereo_trial import resample
        grid=resample(grids.get("dem",grids["output"]),opts["map_spacing_m"],128)
        projected=grid["width"]*grid["height"]*2
    else:
        projected=0
    workspace=max(estimate(items,single,grids) for items in pair_images)
    if opts.get("bundle"):
        # Every successful adjustment keeps two independent camera crops.
        from .stereo_trial import LIMIT
        pixels=[sum(im["samples"]*im["lines"] for im in pair) for pair in pair_images]
        if "trial" in opts:
            pixels=[min(n,2*LIMIT**2)*len(opts["trial"].get("zones",[None])) for n in pixels]
        base+=sum(pixels)*4
    if "trial" in opts:
        # Each successful window retains the direct count and ray error rasters.
        from .stereo_trial import LIMIT
        zones=len(opts["trial"].get("zones",[None]))
        return max(RESERVE,workspace)+base+len(opts["trial_pairs"])*zones*len(opts["trial"]["methods"])*LIMIT**2*8
    area=sum(g["width"]*g["height"] for g in grids.values())
    kept=sum(32*max(projected,sum(i["samples"]*i["lines"] for i in pair))+area*64 for pair in pair_images)
    return max(RESERVE,workspace)+base+kept


@contextmanager
def view(ctx,step):
    """Give existing stereo operators the two local ordinals, in declared order."""
    pair=step.get("pair")
    if not pair:
        yield
        return
    base,options=ctx.plan,ctx.opts
    images=[base["images"][i] for i in pair["indices"]]
    plan=dict(base,images=images)
    if options.get("pair_mode")=="local":
        if "camera_solution" in base or "camera_solution" in options:
            raise ValidationError("本地组片不能混用已绑定的联合平差相机")
    else:
        solution=base["camera_solution"]
        updated=[solution["updated"][i] for i in pair["indices"]]
        if [v["image_id"] for v in updated]!=[i["id"] for i in images]:
            raise ValidationError("像对相机绑定次序不一致，请重新检查方案")
        plan["camera_solution"]=dict(solution,updated=updated)
    ctx.opts=dict(options,image_ids=[i["id"] for i in images])
    if "matching" in pair:
        ctx.opts["matching"]=pair["matching"]
    ctx.plan=dict(plan,options=ctx.opts)
    try:
        yield
    finally:
        ctx.plan,ctx.opts=base,options


def backup_forecast(snapshot,pair):
    """Only a registered camera review can estimate replacement of the primary's support."""
    if not pair.get("primary"):
        return None
    report=snapshot.get("camera_review") or {}
    rows=report.get("details",[])
    if len(rows)<pair["number"]:
        return None
    a,b=rows[pair["primary"]-1],rows[pair["number"]-1]
    entry=next((v for v in report.get("backups",[]) if v["primary"]==a["key"] and v["key"]==b["key"]),None)
    source=next((v for v in report.get("alternatives",[]) if v["key"]==a["key"]),None)
    if not entry or not source:
        return None
    return dict(critical=source["critical_percent"],replacement=entry["replace_percent"],
                remaining=entry["remaining_loss"],shared=bool(entry["shared"]))


def status(snapshot,state,invalid):
    """Expose only results backed by a valid pair, never infer coverage from a count."""
    reports={s["id"]:s["result"] for s in state["completed"] if s["id"] not in invalid}
    rows=[]
    failures=dict(state.get("branch_errors",{}))
    active=state.get("active_step")
    if state.get("status") in ("failed","interrupted") and active:
        failures.setdefault(active,state.get("error") or "上次执行中断，请核对后继续")
    if state.get("status") not in ("running","queued"):
        active=None
    steps={item["id"]:item for item in snapshot["steps"]}
    stale_families={p.get("backup_for",p["id"]) for step in snapshot["steps"]
                    if step["id"] in invalid and step["kind"]=="dem" and (p:=step.get("pair"))}
    def upstream(step,seen):
        """Describe the failing input on the affected pair, including old runs."""
        for name in step.get("dependencies",()):
            if name in seen or name in reports or name not in steps:
                continue
            seen.add(name)
            parent=steps[name]
            yield from upstream(parent,seen)
            if parent["kind"] not in ("dem","stereo") and (cause:=invalid.get(name) or failures.get(name)):
                yield parent["label"]+" · "+str(cause)
    for step in snapshot["steps"]:
        if step["kind"]!="dem" or not (p:=step.get("pair")):
            continue
        stereo=step["dependencies"][0]
        key=step["id"]
        stats=reports.get(key,{}).get("raster",{})
        error=next((d[k] for d in (invalid,failures) for k in (stereo,key) if k not in reports and d.get(k)),None)
        phase=("invalid" if stereo in invalid or key in invalid else "succeeded" if key in reports else
               "failed" if error else "standby" if key in state.get("standby",[]) else
               "running" if active in (stereo,key,"bundle-"+p["id"]) else "pending")
        if phase in ("invalid","failed","standby","pending"):
            if cause:="。".join(upstream(step,set())):
                error=cause
                if phase=="pending":
                    phase="failed"
        cloud=reports.get(stereo,{}).get("cloud")
        reason=state.get("backup_decisions",{}).get(p["id"])
        spatial=state.get("backup_spatial",{}).get(p["id"])
        if phase=="standby" and p.get("backup_for") in stale_families:
            spatial=reason=None
            error="。".join(filter(None,[error,"同组 DEM 已失效，继续后重新判断是否启用备用对"]))
        forecast=backup_forecast(snapshot,p)
        rows.append(dict(p,status=phase,dem=key,stereo=stereo,message=error,coverage=stats.get("coverage_percent"),
                         **({"trigger":reason} if reason else {}),
                         **({"spatial":spatial} if spatial else {}),
                         **({"backup_forecast":forecast} if forecast else {}),
                         inside=cloud.get("inside_points") if cloud else None,
                         shared=any(set(p["observations"])&set(s["pair"]["observations"])
                                    for s in snapshot["steps"] if s["kind"]=="dem" and s.get("pair")
                                    and s["id"]!=key and s["pair"]["sensor"]==p["sensor"])))
    return rows


def trigger(p,completed,limits):
    """Actual conditions for dispatch. Missing evidence cannot silently pass a threshold."""
    primary=p["backup_for"]
    earlier=completed.get("dem-"+primary)
    if not earlier:
        return "主对未生成 DEM"
    surface=earlier["result"]["raster"]
    cloud=completed.get("stereo-"+primary,{}).get("result",{}).get("cloud",{})
    direct=cloud.get("direct_percent")
    if cloud.get("region_cells") and "occupied_cells" in cloud:
        direct=100*cloud["occupied_cells"]/cloud["region_cells"]
    valid=surface.get("coverage_percent")
    if surface.get("area_pixels") and "valid_pixels" in surface:
        valid=100*surface["valid_pixels"]/surface["area_pixels"]
    criteria=[("coverage","主对覆盖率",valid,"%","<"),
              ("max_gap_m2","最大无值缺口",surface.get("largest_gap_m2")," m²",">"),
              ("min_direct","直接落点覆盖率",direct,"%","<"),
              ("max_p95_m","射线交会 P95",(cloud.get("intersection_m") or {}).get("p95")," m",">"),
              ("max_lr_px","左右差均值",((cloud.get("disparity") or {}).get("left_right_px") or {}).get("mean")," px",">")]
    thresholds=dict(limits)
    if p["backup_below"]:
        thresholds["coverage"]=p["backup_below"]
    reasons=[]
    for name,label,value,unit,op in criteria:
        if name not in thresholds:
            continue
        threshold=thresholds[name]
        if value is None:
            reasons.append(label+"未知")
        elif (value<threshold if op=="<" else value>threshold):
            reasons.append(f"{label} {value:.6g}{unit} {op} {threshold:g}{unit}")
    return "、".join(reasons)


def standby(p,completed,limits=None):
    if not p or "backup_for" not in p:
        return False
    return not trigger(p,completed,limits or {})


def _single_trial(trial,steps,reports,invalid,failures):
    """有可用读数不等于可推荐。只比较本对已按计划执行的方法。"""
    from .stereo_trial import compare
    expected={s["id"]:s["method"] for s in steps if s["kind"]=="trial"}
    rows=[reports[k] for k,m in expected.items() if k in reports and
          reports[k]["kind"]=="trial" and reports[k]["result"]["trial"].get("method")==m]
    result=compare(rows,invalid)
    outstanding=expected.keys()-failures.keys()-{r["id"] for r in rows}
    pending=bool(outstanding) or set(expected.values())!=set(trial["methods"])
    ranks=result["ranking"]
    # 排序最后使用内部方法名，不能把字母顺序当成质量优势。
    tied=len(ranks)>1 and all(ranks[0][k]==ranks[1][k] for k in ("rank","quality","seconds"))
    if pending or tied or len(ranks)<2:
        result["method"]=None
    return dict(result,pending=pending,tied=tied)


def trials(snapshot,state,invalid):
    """Compare within each site, aggregate only within the same camera pair."""
    from .stereo_trial import compare_windows
    trial=snapshot["options"]["trial"]
    reports={s["id"]:s for s in state["completed"]}
    failures=state.get("branch_errors",{})
    if "pairs" not in snapshot["options"]:
        if "zones" in trial:
            return compare_windows(trial,snapshot["steps"],reports,invalid,failures)
        return _single_trial(trial,snapshot["steps"],reports,invalid,failures)
    groups={}
    for step in snapshot["steps"]:
        p=step.get("pair")
        if not p:
            continue
        row=groups.setdefault(p["id"],dict(pair=p,records=[],errors=[],steps=[]))
        row["steps"].append(step)
        key=step["id"]
        if key in reports:
            row["records"].append(key)
        if reason:=invalid.get(key) or failures.get(key):
            row["errors"].append(step["label"]+" · "+reason)
    for group in groups.values():
        steps=group.pop("steps")
        if "zones" in trial:
            group.update(compare_windows(trial,steps,reports,invalid,failures))
        else:
            group.update(_single_trial(trial,steps,reports,invalid,failures))
    return dict(groups=list(groups.values()))



def branched(options):
    """Single-pair multi-window trials can also leave holes in step order."""
    return "pairs" in options or "zones" in options.get("trial",{})


def _trial_outcome(ctx,errors):
    comparison=trials(ctx.plan,ctx.state,{})
    rows=comparison.get("groups",[comparison])
    if "zones" in ctx.opts["trial"]:
        sites=[w for row in rows for w in row["windows"]]
        successful=sum(row["usable"] for row in rows)
        issued=sum(bool(row["method"]) for row in rows)
        label=f"{successful} / {len(sites)} 个试窗取得不同范围的落点，{issued} / {len(rows)} 对有综合推荐，未生产 DEM"
        failed=any(w["status"] not in ("ready","duplicate") or w.get("duplicate_partial") for w in sites)
    else:
        successful=sum(bool(row["eligible"]) for row in rows)
        label=f"{successful} / {len(rows)} 对取得小窗结果，仅用于比较参数，未生产 DEM"
        failed=successful!=len(rows)
    if errors or failed:
        return dict(status="partial" if successful else "failed",
                    error=next(iter(errors.values()),"部分试窗或方法没有可核对的落点，请查看试匹配记录"),
                    activity=label)
    return dict(status="succeeded",error=None,activity=label)


def match_steps(snapshot,completed):
    """Partial completion is a subsequence, always in frozen topological order."""
    steps=snapshot["steps"]
    if not branched(snapshot.get("options",{})):
        return steps[:len(completed)]
    done={r["id"] for r in completed}
    selected=[s for s in steps if s["id"] in done]
    if [s["id"] for s in selected]!=[r["id"] for r in completed]:
        raise ValidationError("多像对成果顺序、编号或数量与方案不符")
    return selected


def _quarantine(ctx,key,problem):
    """Preserve unusable bytes for inspection. Never edit any source product."""
    from .production import directory
    folder=directory(ctx.run/"results",key)
    if folder.resolve()!=folder:
        raise ValidationError("成果目录含链接，请核对工作台目录")
    version=directory(directory(ctx.run,"superseded",True),uuid.uuid4().hex,True)
    folder.rename(version/key)
    ctx.log(f"隔离失效成果 {key} · {problem} · {version.name}")


def recover(ctx):
    from .production import inspect_report
    ctx.save(activity="逐景核对相机和已完成的像对")
    old={s["id"]:s for s in ctx.state["completed"]}
    valid=[]
    for step in ctx.plan["steps"]:
        key=step["id"]
        folder=ctx.run/"results"/key
        ctx.poll(True)
        if folder.is_symlink():
            raise ValidationError("已有成果不能是链接，请核对工作目录")
        if not folder.exists():
            continue
        try:
            rec=inspect_report(ctx.run,ctx.state,step,valid,full=True,poll=ctx.poll)
            if key in old and rec!=old[key]:
                raise ValidationError("发布记录与快照不一致")
        except (KeyError,FileNotFoundError,TypeError,ValueError,ValidationError) as exc:
            ctx.poll(True)
            _quarantine(ctx,key,exc)
            continue
        valid.append(rec)
        ctx.state.setdefault("branch_checkpoints",{}).pop(key,None)
    decisions=ctx.state.get("backup_decisions",{})
    spatial=ctx.state.get("backup_spatial",{})
    ctx.save(completed=valid,checkpoint=None,reused_steps=[r["id"] for r in valid],
             active_step=None,standby=[],branch_errors={},
             backup_spatial={r["id"][7:]:spatial[r["id"][7:]] for r in valid
                               if r["id"].startswith("stereo-") and r["id"][7:] in spatial},
             backup_decisions={r["id"][7:]:decisions[r["id"][7:]] for r in valid
                               if r["id"].startswith("stereo-") and r["id"][7:] in decisions})


def run(ctx):
    """Execute ready branches serially under the normal production lock."""
    from .production import checkpoint_info
    recover(ctx)
    errors=ctx.state["branch_errors"]
    standby_ids=ctx.state["standby"]
    completed={s["id"]:s for s in ctx.state["completed"]}
    ctx.branch_order={s["id"]:i for i,s in enumerate(ctx.plan["steps"])}
    retry=ctx.state.get("retry_pair")
    prior=ctx.state.get("pending_errors",{})
    # A selective restart can recreate shared dependencies, never dispatch a
    # different pair that happened to be pending on interruption.
    allowed=set()
    if retry:
        for item in reversed(ctx.plan["steps"]):
            if item.get("pair",{}).get("id")==retry or item["id"] in allowed:
                allowed.add(item["id"])
                allowed.update(item["dependencies"])
        if not allowed:
            raise ValidationError("找不到需单独重试的像对")
    from .pair_backup import scheduled
    for step in scheduled(ctx,completed,retry):
        ctx.poll(True)
        key=step["id"]
        if key in completed:
            continue
        p=step.get("pair")
        if p and "backup_for" in p and "trial" not in ctx.opts and "stereo-"+p["id"] not in completed:
            reason=trigger(p,completed,ctx.opts.get("backup_limits",{}))
            if p["id"]==retry:
                reason="手动重试此备用对"+(" · "+reason if reason else "")
            elif not reason or ctx.state["backup_spatial"].get(p["id"],{}).get("satisfied"):
                standby_ids.append(key)
                continue
            if not retry or key in allowed:
                ctx.state["backup_decisions"][p["id"]]=reason
        if retry and key not in allowed:
            errors[key]=prior.get(key,"本次仅重试指定像对，其他未完成步骤可在核验后继续")
            continue
        missing=[k for k in step["dependencies"] if k not in completed]
        if missing:
            errors[key]="前置步骤未完成 · "+"、".join(missing)
            continue
        ctx.branch=key
        ctx.state["checkpoint"]=checkpoint_info(ctx.state.get("branch_checkpoints",{}).get(key))
        try:
            ctx.execute(step)
        except ValidationError as exc:
            # Source, toolchain and storage failures affect the entire run.
            # A bad image window or failed reconstruction affects only a branch.
            ctx.poll(True)
            ctx.verify_environment()
            from .production_inputs import check_source
            for source in ctx.sources:
                check_source(source)
            if (ctx.run/"results"/key).exists():
                raise
            if "zones" in ctx.opts.get("trial",{}):
                if not p and "zone" not in step and ctx.opts.get("pair_mode")!="local":
                    raise  # shared single-pair setup, no independent branch
                # A damaged parent is not an ordinary bad crop or failed match.
                from .production import inspect_report
                for parent in step["dependencies"]:
                    spec=ctx.plan["steps"][ctx.branch_order[parent]]
                    if inspect_report(ctx.run,ctx.state,spec,ctx.state["completed"],
                                      full=True,poll=ctx.poll)!=completed[parent]:
                        raise
            errors[key]=str(exc)[:1600]
            ctx.log(f"{step['label']} 未完成 · {errors[key]}")
            ctx.state["checkpoint"]=None
            ctx.save(active_step=None,activity=f"{step['label']} 失败，继续其他分支")
        else:
            completed[key]=next(r for r in ctx.state["completed"] if r["id"]==key)
        finally:
            ctx.branch=None
    ctx.state.pop("pending_errors",None)
    # Keep retry_pair on disk until Worker commits the outcome under control.lock.
    # A stop between the last publication and that commit must not widen resume.
    ctx.save(checkpoint=None)
    if "trial" in ctx.opts:
        return _trial_outcome(ctx,errors)
    ok=sum(s["kind"]=="dem" for s in completed.values())
    pending=sum(key.startswith("dem-") for key in standby_ids)
    label=f"已生成 {ok} 对 DEM，{pending} 对备用未启用"
    if errors:
        return dict(status="partial" if ok else "failed",retry_pair=None,error=next(iter(errors.values())),
                    activity=label+f"。{len(errors)} 个步骤待核对，可单独重试")
    return dict(status="succeeded",retry_pair=None,error=None,activity=label+"。独立精度待检验")

