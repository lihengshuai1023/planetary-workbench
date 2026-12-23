"""Redo an independently measured stereo branch in a frozen terrain solution."""
from datetime import datetime
from pathlib import Path
import re

from . import production_derived as derived
from .domain import ValidationError
from .production_inputs import check_source
from .production_rework import grow
from .stereo_trial import METHODS,clip_grid

STRATEGIES={"holes":"仅补本对原有缺测","replace":"替换框内本对量测","full":"替换整对"}
TARGETS={"cross":("cross_conflict",),"nac":("nac_conflict",),"shadowcam":("shadowcam_conflict",),
         "weak":("angle","sigma"),"outliers":("isolated_spike","dispersion","ray_or_lr")}
STRATEGIES.update(cross="仅替换跨传感器冲突格",nac="仅替换 NAC 内部冲突格",shadowcam="仅替换 ShadowCam 内部冲突格",
                  weak="仅替换本对交会角或高程模型风险格",outliers="仅替换本对异常量测格")
ALGORITHMS=("asp_bm","asp_mgm","local_mgm")
SCRIPTS=("production_rematch.py","rematch_raster.py","relative_adjustment.py","stereo_trial.py","stereo_windows.py",
         "production_cameras.py","production_tools.py","production_checkpoints.py","production_tiles.py")
HALO=12


def settings(op,mode):
    if mode!=derived.TERRAIN or not isinstance(op,dict) or set(op)!={
            "id","hash","window","pair","method","strategy","margin"}:
        raise ValidationError("请从同版的融合 DEM 选择需要重算的像对和范围")
    for name,n in (("id",32),("hash",64),("pair",16)):
        if not isinstance(op[name],str) or not re.fullmatch("[0-9a-f]{"+str(n)+"}",op[name]):
            raise ValidationError("原版本或像对编号无效，请重新选择")
    if (op["method"] not in ALGORITHMS or not isinstance(op["strategy"],str)
            or op["strategy"] not in STRATEGIES):
        raise ValidationError("请选择重匹配方法和替换范围")
    win=op["window"]
    if (not isinstance(win,list) or len(win)!=4 or any(type(v) is not int or v<0 for v in win)
            or not min(win[2:])):
        raise ValidationError("请选择原 DEM 网格上的非空范围")
    if type(op["margin"]) is not int or not 64<=op["margin"]<=8192:
        raise ValidationError("原像窗口余量请填写 64–8192 之间的整数")
    return dict(op)


def _base(root,tid,op):
    from . import production as jobs
    from .production_refresh import _run
    path,state,snap=_run(root,tid,op)
    if snap["options"]["mode"]!=derived.TERRAIN or "rework" in snap:
        raise ValidationError("请在保留逐对量测的融合版发起重匹配。局部填补版请先返回原融合版")
    records=[]
    files=[]
    for i,(step,record) in enumerate(zip(snap["steps"],state["completed"],strict=True)):
        if step["kind"]=="terrain_pair" or step["id"]=="merged":
            # All review grids are retained as independent evidence. Never merge
            # a new rectified point-cloud buffer into a prior disparity grid.
            if jobs.inspect_report(path,state,step,state["completed"][:i])!=record:
                raise ValidationError("原融合版本的文件或量测记录有变")
            records.append(record)
            for f in record["files"]:
                if step["id"]=="merged" and f["role"] not in ("product","stereo","risks","fill","support"):
                    continue
                files.append(derived.registered(path,record,f["role"]))
    if ([r["id"] for r in records]!=["review-"+p["id"] for p in snap["groups"]]+["merged"] or
            any(len({f["role"] for f in r["files"]})!=len(r["files"]) for r in records)):
        raise ValidationError("原版缺少唯一且已核验的逐像对记录")
    link=derived.freeze_parent(path,state,records,files)
    # terrain_prior also freezes the registered measurements for a weight
    # baseline. That operation has no rematch strategy or selected pair.
    if op.get("strategy") in TARGETS:
        link["target"]=_target(records,op)
    return snap,link


def _target(records,op):
    """Get bit assignments from the frozen reports. Never accept paths or bits from the UI."""
    strategy=op["strategy"]
    pair="review-"+op["pair"]
    local=strategy in ("weak","outliers")
    source=pair if local else "merged"
    record=next((row for row in records if row["id"]==source),None)
    if not record or not any(row["id"]==pair for row in records):
        raise ValidationError("所选像对或风险图不属于父版本")
    flags=record["result"].get("screening" if local else "fusion",{}).get("flags",{})
    keys=TARGETS[strategy]+(("no_raster",) if local else ())
    bits=[flags.get(k) for k in keys]
    if (any(type(v) is not int or not 0<v<2**32 or v&(v-1) for v in bits) or len(set(bits))!=len(bits)
            or not any(f["role"]=="risks" for f in record["files"])):
        raise ValidationError("父版没有可核对的风险标记，请改用普通窗口或重建融合对照")
    return dict(step=source,include=sum(flags[k] for k in TARGETS[strategy]),
                exclude=flags["no_raster"] if local else 0)


def _target_files(link,pair):
    spec=link["target"]
    def path(step,role):
        f=next((f for f in link["files"] if f["role"]==role and f["step"]==step),None)
        if f is None:
            raise ValidationError("缺少已登记的原版像对或风险图，请核查上游量测")
        return str(check_source(f))
    return dict(spec,risks=path(spec["step"],"risks"),product=path("review-"+pair,"product"))


def _preview(link,match,grid,core,strategy,prefix):
    from .result_view import Reader
    if strategy in ("nac","shadowcam") and match["sensor"]!=strategy:
        raise ValidationError("请选择对应传感器的同源像对，或改为跨传感器冲突格")
    reader=Reader()
    try:
        data=reader.run(prefix,dict(action="rematch_count",grid=grid,window=core,
                                    target=_target_files(link,match["id"])),seconds=120)
    finally:
        reader.close()
    if not data["pixels"]:
        raise ValidationError("所选像对在当前框内没有这类风险格。请切换像对、风险类别或重新框选")
    return data


def extent(grid,window):
    x,y,w,h=window
    l,_,_,t=grid["extent"]
    a=grid["resolution_m"]
    return [round(k,5) for k in (l+x*a,t-(y+h)*a,l+(x+w)*a,t-y*a)]


def _scope(grid,op):
    from shapely.geometry import box,shape
    x,y,w,h=op["window"]
    full=[0,0,grid["width"],grid["height"]]
    if x+w>full[2] or y+h>full[3] or not shape(grid["mask"]).intersection(box(*extent(grid,op["window"]))).area:
        raise ValidationError("重匹配范围应位于图幅内且与原研究区相交")
    core=full if op["strategy"]=="full" else op["window"]
    return core,grow(grid,core,HALO),full


class RematchBaselineError(ValidationError):
    """Offer a new full comparison only for compatible, unedited inputs."""


def prepare(root,task,opts,plan,*,prefix=None):
    from .production import digest,directory,read_status
    from .production_plan import estimate
    op=opts["rematch"]
    old,link=_base(root,task["id"],op)
    compare=lambda o:{k:v for k,v in o.items() if k!="rematch"}
    parts={"upstream":"上游运行","grids":"格网","images":"影像","camera_solution":"相机解","reference":"参考地形",
           "targets":"生产目标","groups":"像对分组","cell_pixels":"采样间隔","geometry":"相机几何","weight_source":"调权基线"}
    changes=[title for k,title in parts.items() if old.get(k)!=plan.get(k)]
    if compare(old["options"])!=compare(opts):
        changes.append("质检或融合参数")
    if changes:
        raise ValidationError("与原融合版不同的项目有"+"、".join(changes)+"。请恢复原输入和参数，或重新生成融合版本后再框选")
    if any(old["algorithm"].get(k)!=v for k,v in plan["algorithm"].items()):
        if "rematch" in old:
            raise ValidationError("融合算法已更新。请打开首次重匹配之前的融合版，按当前算法重建对照，再复核之前的局部修改")
        raise RematchBaselineError("融合算法已更新。请用相同像对和相机重建融合对照，再在新成果中框选重匹配。原成果会保留")
    pairs=plan["groups"]
    match=next((p for p in pairs if p["id"]==op["pair"]),None)
    if not match:
        raise ValidationError("所选像对不在原融合版内，请从该版逐对结果中选择")
    grid=plan["grids"]["output"]
    core,region,full=_scope(grid,op)
    source=read_status(directory(directory(directory(root,"production"),task["id"]),opts["parent_id"]))
    past=[s for s in source["completed"] if s["id"] in ("stereo-"+op["pair"],"dem-"+op["pair"])]
    def seconds(record):
        return (datetime.fromisoformat(record["finished_at"])-datetime.fromisoformat(record["started_at"])).total_seconds()
    # Previous pair timing is only a comparison point. Keep the resource estimate
    # conservative because local parallax ranges are not known before matching.
    imgs=[plan["images"][i] for i in match["indices"]]
    extra=estimate(imgs,dict(mode="dem",windows=None),plan["grids"])
    plan["estimate"]+=extra+sum(f["size"] for f in link["files"])+grid["height"]*grid["width"]*72
    plan["title"]=f"重匹配第 {match['number']} 对 · {STRATEGIES[op['strategy']]} · 重新融合"
    generation=old.get("rematch",{}).get("generation",0)+1
    plan["rematch"]=dict(source=link,group=pairs.index(match),generation=generation,window=op["window"],
        core=core,locate=region,affected=full,halo=HALO,method=op["method"],margin=op["margin"],
        strategy=op["strategy"],name=METHODS[op["method"]][0],previous_seconds=round(sum(map(seconds,past)),1),
        reused=[p["id"] for p in pairs if p is not match],
        history=old.get("rematch",{}).get("history",[])+[dict(pair=op["pair"],method=op["method"],core=core,
             source=op["id"],strategy=op["strategy"],generation=generation)])
    if op["strategy"] in TARGETS:
        plan["rematch"]["target"]=_preview(link,match,grid,core,op["strategy"],prefix)
        plan["warnings"].append("仅更新父版风险掩膜中的本对量测。框内其余像元保留，后续融合和配准仍需全区复核。")
    for name in SCRIPTS:
        plan["algorithm"][name]=digest(Path(__file__).with_name(name))
    plan["warnings"]+=["只重算所选同源像对，沿用原联合相机和质检参数。裁窗外扩只供定位和匹配，原版保留。",
        "局部对齐与全幅求解可能不同。重核全区配准、权重、冲突和填补，框外也可能发生变化。"
        "下游正射、镶嵌和检验需使用新版本。"]
    if op["strategy"]!="holes":
        plan["warnings"].append("替换范围内以新量测为准。新结果缺测时不回填旧量测，已有覆盖可能减少。")


def verify(run,snap,full,poll):
    from .production import digest
    spec=snap["options"]["rematch"]
    if spec["id"]==run.name:
        raise ValidationError("重匹配不可依赖自身")
    old,link=_base(run.parents[2],snap["task_id"],spec)
    if link!=snap["rematch"]["source"] or old["camera_solution"]!=snap["camera_solution"]:
        raise ValidationError("重匹配所依据的父版本或相机已经变化")
    if full:
        for f in link["files"]:
            if digest(check_source(f),poll)!=f["sha256"]:
                raise ValidationError("重匹配所用原始量测文件内容已经变化")


def steps(snap):
    from . import terrain_fusion
    group=snap["rematch"]["group"]
    pair=snap["groups"][group]
    name=pair["id"]
    tool="stereo" if snap["rematch"]["method"]=="asp_bm" else "parallel_stereo"
    scene=dict(index=None,scene_indices=pair["indices"])
    match=dict(id="local-cloud-"+name,kind="stereo",label=f"第 {pair['number']} 对 · 重新裁窗和匹配",
               tools=["campt",tool,"python"],dependencies=[],**scene)
    dem=dict(id="local-dem-"+name,kind="dem",label="重匹配单对地形 · 含外扩，仅供复核",
             tools=["point2dem","python"],dependencies=[match["id"]],**scene)
    stages=terrain_fusion.steps(snap)
    for i,item in enumerate(stages[:-1]):
        if i==group:
            item["dependencies"]=[match["id"],dem["id"]]
            item["label"]="量测更新 · "+item["label"]
        else:
            item["label"]="核对并沿用 · "+item["label"]
            item["tools"]=[]
    return [match,dem,*stages]

class _Pair:
    """Narrow two-camera view over a derived worker. Never attach adjustments twice."""
    def __init__(self,ctx):
        self.ctx=ctx
        src=ctx.plan
        change=src["rematch"]
        indices=src["groups"][change["group"]]["indices"]
        updated=[src["camera_solution"]["updated"][i] for i in indices]
        images=[src["images"][i] for i in indices]
        solution=dict(src["camera_solution"],updated=updated,locator=src["geometry"])
        self.opts=dict(mode="dem",image_ids=[x["id"] for x in images],matching=change["method"],
                       windows=None,auto_margin=change["margin"],bundle=False)
        self.plan=dict(src,camera_solution=solution,images=images,options=self.opts)
        self.location_grid=clip_grid(ctx.grid,extent(ctx.grid,change["locate"]))

    def __getattr__(self,key):
        return getattr(self.ctx,key)

    @property
    def phase(self):
        return self.ctx.phase

    @phase.setter
    def phase(self,value):
        self.ctx.phase=value

    def dependency(self,index,name,role="product"):
        if self.step["kind"]!="stereo":
            return self.ctx.dependency(index,name,role)
        if role=="product":
            rec=self.plan["images"][index]
            self.ctx.input(rec,name)
            return rec["camera_sha256"]
        if role=="camera_adjustment":
            from .height_solution import verify_adjustment
            ref=self.plan["camera_solution"]["updated"][index]
            path=verify_adjustment(Path(ref["adjust_path"]),ref)
            self.ctx.copy(path,name,ref["adjustment"]["sha256"])
            return ref["adjustment"]["sha256"]
        raise ValidationError("重匹配只使用冻结的相机及其单次改正")


def execute(ctx):
    from . import production_tools
    from .production import digest
    step=ctx.step
    plan=ctx.plan
    change=plan["rematch"]
    for name,val in plan["algorithm"].items():
        if digest(Path(__file__).with_name(name))!=val:
            raise ValidationError("重匹配软件已更新，请重新检查方案")
    if step["id"].startswith("local-"):
        stage=_Pair(ctx)
        if step["kind"]=="stereo":
            result=production_tools.stereo(stage)
        else:
            result=production_tools.dem(stage)
        return dict(result,rematch_scope=change["locate"],candidate=True)
    if step["kind"]=="terrain_pair" and step["group"]!=change["group"]:
        return derived.reuse_step(ctx,change["source"])
    return None


def amend(ctx,req):
    from .production import artifact,directory
    change=ctx.plan["rematch"]
    old={f["role"]:str(check_source(f)) for f in change["source"]["files"] if f["step"]==ctx.step["id"]}
    patch=dict(source=change["source"]["id"],generation=change["generation"],window=change["core"],
               strategy=change["strategy"],method=change["method"],old=old)
    if ctx.step["kind"]=="terrain_pair":
        if "target" in change:
            patch["target"]=dict(_target_files(change["source"],ctx.plan["groups"][change["group"]]["id"]),
                                 expected=change["target"])
        results={r["id"]:r for r in ctx.state["completed"]}
        lookup={"product":"stereo","error":"error","direct_count":"direct_count",
                "disparity_difference":"lr","ray_error":"ray_error"}
        paths={}
        for key in ctx.parents:
            rec=results[key]
            folder=directory(ctx.run/"results",key)
            for f in rec["files"]:
                role=f["role"]
                if role in lookup:
                    name=rec["kind"] if role=="product" else lookup[role]
                    paths[name]=str(artifact(folder,f,full=True,poll=ctx.poll))
        if ctx.opts["maximum_lr"] is not None and "lr" not in paths:
            raise ValidationError("本对未生成视差互检图，无法沿用原互检阈值。请核对匹配方法或另开方案")
        req["files"]=paths
    elif change["strategy"] in ("cross","nac","shadowcam"):
        patch["conflict"]=dict(before=change["source"]["target"]["include"],pixels=change["target"]["pixels"])
    req["patch"]=patch
    return "rematch_raster.py"
