"""One camera version, one preparation per scene and isolated stereo branches."""
from collections import Counter
from contextlib import contextmanager
import uuid

from .auditstate import fingerprint
from .domain import ValidationError

MAX_PAIRS=128


def settings(raw,opts):
    rows=raw["pairs"]
    ids=opts["image_ids"]
    if opts["mode"] not in ("dem","stereo_dom") or not opts.get("camera_solution"):
        raise ValidationError("多像对生产需从控制网带入同一已核验相机版本并选择立体成果")
    if opts["mode"]!="dem":
        raise ValidationError("请先按多像对生成 DEM")
    if opts.get("windows") or "trial" in opts or "batch_size" in raw:
        raise ValidationError("多像对生产请用研究区自动裁窗。试匹配和手工裁窗需先选择单对")
    if not isinstance(rows,list) or not 1<=len(rows)<=MAX_PAIRS:
        raise ValidationError(f"请选择 1–{MAX_PAIRS} 个同源像对")
    if not opts.get("auto_margin") and "map_spacing_m" not in opts:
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
    opts["pairs"]=result


def observation(image):
    # describe_camera groups the L/R NAC heads and all levels of an exposure.
    return image["sensor"],image["observation"]


def identify(opts,images):
    lookup={img["id"]:i for i,img in enumerate(images)}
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
    prepared=build_steps("camera",images)
    cameras={s["index"]:s["id"] for s in prepared if s["kind"]=="camera"}
    shared=Counter(i for p in pairs for i in p["indices"])
    for item in prepared:
        item["uses"]=shared[item["index"]]
    result=list(prepared)
    for p in pairs:
        name=("备用" if "backup_for" in p else "第")+str(p["number"])+" 对"
        a,b=p["indices"]
        members=[images[a],images[b]]
        pair=adapt(build_steps("dem",members,opts["matching"]),opts)
        for step in pair:
            if step["kind"] not in ("dem","stereo"):
                continue
            kind=step["kind"]
            deps=[cameras[a],cameras[b]] if kind=="stereo" else ["stereo-"+p["id"]]
            result.append(dict(step,id=kind+"-"+p["id"],pair=p,dependencies=deps,
                               label=f"{name} · {step['label']} · {images[a]['product_id']} ＋ {images[b]['product_id']}"))
    return result


def estimate(images,opts,grids):
    """Budget persistent outputs plus the largest concurrent pair workspace."""
    from .production_plan import estimate,RESERVE
    single={k:v for k,v in opts.items() if k!="pairs"}
    pair_images=[[images[i] for i in p["indices"]] for p in identify(opts,images)]
    base=sum(im["size"]+im["samples"]*im["lines"]*16 for im in images)
    if "map_spacing_m" in opts:
        from .stereo_trial import resample
        grid=resample(grids.get("dem",grids["output"]),opts["map_spacing_m"],128)
        projected=grid["width"]*grid["height"]*2
    else:
        projected=0
    workspace=max(estimate(items,single,grids) for items in pair_images)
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
    solution=base["camera_solution"]
    images=[base["images"][i] for i in pair["indices"]]
    updated=[solution["updated"][i] for i in pair["indices"]]
    if [v["image_id"] for v in updated]!=[i["id"] for i in images]:
        raise ValidationError("像对相机绑定次序不一致，请重新检查方案")
    ctx.opts=dict(options,image_ids=[i["id"] for i in images])
    ctx.plan=dict(base,images=images,camera_solution=dict(solution,updated=updated),options=ctx.opts)
    try:
        yield
    finally:
        ctx.plan,ctx.opts=base,options


def status(snapshot,state,invalid):
    """Expose only results backed by a valid pair, never infer coverage from a count."""
    reports={s["id"]:s["result"] for s in state["completed"] if s["id"] not in invalid}
    rows=[]
    failures=state.get("branch_errors",{})
    steps={item["id"]:item for item in snapshot["steps"]}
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
               "running" if state.get("active_step") in (stereo,key) else "pending")
        if phase in ("invalid","failed"):
            error="。".join(upstream(step,set())) or error
        cloud=reports.get(stereo,{}).get("cloud")
        rows.append(dict(p,status=phase,dem=key,stereo=stereo,message=error,coverage=stats.get("coverage_percent"),
                         inside=cloud.get("inside_points") if cloud else None,
                         shared=any(set(p["observations"])&set(s["pair"]["observations"])
                                    for s in snapshot["steps"] if s["kind"]=="dem" and s.get("pair")
                                    and s["id"]!=key and s["pair"]["sensor"]==p["sensor"])))
    return rows


def standby(p,completed):
    if not p or "backup_for" not in p:
        return False
    earlier=completed.get("dem-"+p["backup_for"])
    return bool(earlier and earlier["result"]["raster"]["coverage_percent"]>=p["backup_below"])



def match_steps(snapshot,completed):
    """Partial completion is a subsequence, always in frozen topological order."""
    steps=snapshot["steps"]
    if "pairs" not in snapshot.get("options",{}):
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
    ctx.save(completed=valid,checkpoint=None,reused_steps=[r["id"] for r in valid],
             active_step=None,standby=[],branch_errors={})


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
    for step in ctx.plan["steps"]:
        ctx.poll(True)
        key=step["id"]
        if key in completed:
            continue
        p=step.get("pair")
        if standby(p,completed):
            standby_ids.append(key)
            continue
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
            errors[key]=str(exc)[:1600]
            ctx.log(f"{step['label']} 未完成 · {errors[key]}")
            ctx.state["checkpoint"]=None
            ctx.save(active_step=None,activity=f"{step['label']} 失败，继续其他分支")
        else:
            completed[key]=next(r for r in ctx.state["completed"] if r["id"]==key)
        finally:
            ctx.branch=None
    ctx.state.pop("pending_errors",None)
    ctx.save(checkpoint=None,retry_pair=None)
    ok=sum(s["kind"]=="dem" for s in completed.values())
    pending=sum(key.startswith("dem-") for key in standby_ids)
    label=f"已生成 {ok} 对 DEM，{pending} 对备用未启用"
    if errors:
        return dict(status="partial" if ok else "failed",error=next(iter(errors.values())),
                    activity=label+f"。{len(errors)} 个步骤待核对，可单独重试")
    return dict(status="succeeded",error=None,activity=label+"。独立精度待检验")

