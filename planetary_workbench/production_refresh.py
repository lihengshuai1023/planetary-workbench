"""Propagate a terrain edit to an explicitly selected, same-version downstream.

The upstream of the new run supplies the new measurements. The sibling
("source") supplies the old outputs and the exact settings to replay. Only
the local DEM repair or a verified refresh can establish this relationship.
"""
from datetime import datetime
import math
from pathlib import Path
import re

from . import production_derived as derived, production_rework as edit
from .auditstate import atomic_json, fingerprint
from .domain import ValidationError
from .production import directory, read_status, snapshot_for, digest, document, inspect_report
from .production_inputs import check_source

NEXT={derived.TERRAIN:derived.ORTHO,derived.ORTHO:derived.DISPLAY}
SCRIPTS=("production_refresh.py","refresh_raster.py","rework_raster.py")
HISTORY=32


def settings(raw,mode):
    policies=("auto","whole","retain") if mode==derived.DISPLAY else ("auto","whole")
    if (mode not in NEXT.values() or not isinstance(raw,dict) or set(raw)!={"id","hash","policy"} or
            not isinstance(raw["id"],str) or not re.fullmatch("[a-f0-9]{32}",raw["id"]) or
            not isinstance(raw["hash"],str) or not re.fullmatch("[a-f0-9]{64}",raw["hash"]) or
            raw["policy"] not in policies):
        raise ValidationError("请在已返工的成果中选择同版的下游运行和更新方式")
    return dict(raw)


def _run(root,tid,link):
    path=directory(directory(directory(root,"production"),tid),link["id"])
    state=read_status(path)
    if state["hash"]!=link["hash"] or state["status"]!="succeeded":
        raise ValidationError("下游对照或返工来源尚未完整成功，或版本已改变")
    snap=snapshot_for(path,state)
    if len(state["completed"])!=len(snap["steps"]):
        raise ValidationError("对照版本没有完整的步骤记录")
    return path,state,snap


def _parents(root,tid,source):
    """Recent original versions and bounding windows on a single common grid."""
    mode=source["options"]["mode"]
    section="rework" if mode==derived.TERRAIN else "refresh"
    seen=set()
    accumulated=None
    stereo_changed=False
    for _ in range(HISTORY):
        op=source.get(section) or source.get("rematch")
        if not op:
            break
        ref=op["source"]
        if ref["id"] in seen:
            raise ValidationError("上游返工版本形成循环，请核对生产记录")
        seen.add(ref["id"])
        window=op["affected"]
        if accumulated is None:
            accumulated=window
        else:
            x,y=min(accumulated[0],window[0]),min(accumulated[1],window[1])
            accumulated=[x,y,max(q[0]+q[2] for q in (window,accumulated))-x,
                         max(q[1]+q[3] for q in (window,accumulated))-y]
        stereo_changed |= bool(source.get("rematch"))
        yield (dict(ref,stereo_changed=True) if stereo_changed else ref),accumulated
        _,_,previous=_run(root,tid,ref)
        if (previous["options"]["mode"]!=mode or previous["region"]!=source["region"] or
            source["grids"]!=previous["grids"] or previous.get("camera_solution")!=source.get("camera_solution")):
            raise ValidationError("返工链中地形格网、相机或研究区发生变化，请单独重新生产")
        source=previous


def _options(old,parent_id):
    """Carry every previous manual seam edit, once, into the new baseline."""
    opts={k:v for k,v in old["options"].items() if k not in ("refresh","rework")}
    if opts["mode"]==derived.DISPLAY:
        opts["rules"]=opts["rules"]+old.get("rework",{}).get("edits",[])
    return dict(opts,parent_id=parent_id)


def choices(production,tid,rid,version):
    path,state,snap=_run(production.store.data_dir,tid,dict(id=rid,hash=version))
    mode=NEXT.get(snap["options"]["mode"])
    if mode is None:
        raise ValidationError("请选择返工地形或由返工地形更新的正射")
    ancestors=list(_parents(production.store.data_dir,tid,snap))
    parents={f["id"]:f["hash"] for f,_ in ancestors}
    rematched={f["id"] for f,_ in ancestors if f.get("stereo_changed")}
    items=[]
    if parents:
        for p in path.parent.iterdir():
            if p.is_symlink() or not re.fullmatch("[0-9a-f]{32}",p.name):
                continue
            try:
                s=document(p/"state.json")
                if s["status"]!="succeeded" or s["id"]!=p.name:
                    continue
                old=snapshot_for(p,s)
                link=old.get("upstream")
                if not link or old["options"]["mode"]!=mode or parents.get(link["id"])!=link["hash"]:
                    continue
                if mode==derived.ORTHO and old["options"]["surface"]!="product" and link["id"] not in rematched:
                    continue
                opts=_options(old,rid)
                items.append(dict(id=p.name,hash=s["hash"],title=old["title"],time=s["updated_at"],
                                  parent=link["id"],options=opts))
            except (OSError,ValidationError,KeyError,TypeError,ValueError):
                continue
    return dict(items=sorted(items,key=lambda q:q["time"],reverse=True),mode=mode,parents=list(parents))


def _outputs(root,tid,link,mode,full=False,poll=lambda:None):
    path,state,old=_run(root,tid,link)
    if old["options"]["mode"]!=mode:
        raise ValidationError("对照成果类型有误，请重新选择")
    files=[]
    records=[]
    kind="ortho" if mode==derived.ORTHO else "dom_fusion"
    for i,rec in enumerate(state["completed"]):
        if rec["kind"]!=kind:
            continue
        item=inspect_report(path,state,old["steps"][i],state["completed"][:i],full=full,poll=poll)
        if rec!=item:
            raise ValidationError("对照成果与原始记录不一致，请先核查原版本")
        records.append(rec)
        for f in rec["files"]:
            if f["name"].endswith(".tif") or f["role"] in ("registration_grid","registration_table"):
                files.append(derived.registered(path,rec,f["role"]))
    if not records:
        raise ValidationError("没有可核对的下游对照图层")
    return old,records,derived.freeze_parent(path,state,records,files)


def scale_window(win,src,dst,pad):
    """Inclusive source cells -> half-open destination window after dilation."""
    if src["proj"]!=dst["proj"] or src["radius_m"]!=dst["radius_m"]:
        raise ValidationError("上下游月球坐标基准不同，需全幅重做")
    x,y,w,h=win
    t=src["resolution_m"]
    r=dst["resolution_m"]
    left=src["extent"][0]-dst["extent"][0]
    top=dst["extent"][3]-src["extent"][3]
    l=max(0,math.floor((left+(x-pad)*t)/r)-1)
    a=max(0,math.floor((top+(y-pad)*t)/r)-1)
    b=min(dst["width"],math.ceil((left+(x+w+pad)*t)/r)+1)
    c=min(dst["height"],math.ceil((top+(y+h+pad)*t)/r)+1)
    if b<=l or c<=a:
        raise ValidationError("改动区与下游不相交，请确认范围")
    return [l,a,b-l,c-a]


def _projection(plan,op,old,records,reasons):
    g=plan["grids"]["output"]
    dem=plan["grids"]["dem"]
    opts=plan["options"]
    if ((opts["surface"]!="product" and not op.get("stereo_changed")) or old["images"]!=plan["images"] or
            old["camera_solution"]!=plan["camera_solution"] or
            old.get("geometry")!=plan.get("geometry") or len(records)!=len(plan["images"])):
        raise ValidationError("需要同一版联合相机、相同底片和最终融合地形，纯立体地形不受补缺影响")
    checks=[item["result"]["terrain_support"] for item in records]
    kernels=[c.get("kernel") for c in checks]
    if not all(c.get("verified") and c.get("kernel") in (1,2,4,6,8) for c in checks):
        reasons.append("原版未能验证每景的地形插值邻域")
    width=max([k for k in kernels if k] or [1])
    # Conservative radius includes GDAL reprojection edge effects. The local
    # sight check additionally samples one observer per terrain cell group.
    pad=math.ceil(width/2)+2
    trace=max(opts["trace_m"],opts.get("sun_m",0))
    sight=0
    if trace:
        cells=[(c.get("trace") or c.get("solar") or {}).get("cell") for c in checks]
        if not all(isinstance(c,int) and c>0 for c in cells):
            reasons.append("旧通视检查未保存相机采样步长")
        sight=math.ceil(1.25*trace/dem["resolution_m"])+(3 if opts.get("sun_m") else 2)+max([c for c in cells if c] or [1])
    product=scale_window(op["window"],dem,g,pad)
    affected=scale_window(op["window"],dem,g,max(pad,sight))
    edge=g.get("tiling",{}).get("edge",512)
    from .production_grid import layout
    while True:
        try:
            layout(g,edge)
            break
        except ValidationError:
            if edge>=8192:
                raise
            edge*=2
    op.update(project=product,affected=affected,kernels=kernels,halo=pad,sight=sight,edge=edge)
    plan["warnings"].append(f"改动区按原 DEM 外扩 {pad} 格检查正射。地形支撑、局部通视和光照另行全图核对，预计影响半径最多 {max(pad,sight)} 个地形格。")


def _display(plan,op,old,records,reasons):
    g=plan["grids"]["output"]
    opts=plan["options"]
    scenes=lambda p:[{k:v for k,v in im.items() if k!="terrain_sha256"} for im in p["scenes"]]
    if (old.get("binding")!=plan.get("binding") or scenes(old)!=scenes(plan) or
            plan["series"]!=old["series"] or len(records)!=1):
        raise ValidationError("上游相机、单位、场景或正射顺序改变，不能沿用原融合")
    d=records[0]["result"]["display"]
    edge=max(96,min(512,int(math.sqrt(1_600_000/len(plan["scenes"])))))
    if d.get("patch_version")!=1 or d.get("filter_method")!="stencil" or d.get("edge_px")!=edge:
        reasons.append("旧版缺少同一版局部滤波与接缝参数")
    stride=d["cell_px"]
    block=d["registration"]["block_px"]
    # A changed registration status affects the whole registration window.
    changed,_=edit._tiles(g,op["window"],block)
    pad=stride*13+2*opts["feather_px"]+12+(36 if opts["blend"]=="adaptive" else 0)
    if opts.get("transition"):
        from .dom_fusion import TRANSITION_HALO,PROFILE_HALO,SEAM_TONE_HALO
        pad+=TRANSITION_HALO+(PROFILE_HALO if opts.get("halo_guard") else SEAM_TONE_HALO if opts.get("seam_tone") else 0)
    if opts.get("seam_pairs"):
        from .dom_fusion import PAIR_HALO
        pad+=PAIR_HALO
    affected=edit.grow(g,changed,pad)
    op.update(edge=edge,halo=pad,affected=affected,project=affected,
              statistics={k:d[k] for k in ("registration","sources","cell_px")})
    op["retain"]=opts["refresh"]["policy"]=="retain"
    if op["retain"]:
        plan["warnings"].append("沿用原版匀光量、显示拉伸和噪声尺度，所有配准窗口按更新后的正射重新核对。若区外配准有变则整幅重融。")
    else:
        plan["warnings"].append("保留原规则和手工接缝。复核全区亮度、噪声与配准。匀光、有效竞争范围或配准在区外改变时会自动改为整幅重融。")

def prepare(root,source,plan):
    opts=plan["options"]
    mode=opts["mode"]
    tid=plan["task_id"]
    link=opts["refresh"]
    old,records,registered=_outputs(root,tid,link,mode)
    parent=old["upstream"]
    ancestor=next(((a,win) for a,win in _parents(root,tid,source)
                    if a["id"]==parent["id"] and a["hash"]==parent["hash"]),None)
    if not ancestor or _options(old,opts["parent_id"])!={k:v for k,v in opts.items() if k!="refresh"}:
        raise ValidationError("原下游与本次改动无对应关系或处理参数不一致，请重新选择")
    if (old["region"]!=plan["region"] or old["grids"]!=plan["grids"] or
            old.get("targets")!=plan.get("targets")):
        raise ValidationError("研究区、格网或目标已改变，请另开完整方案")
    ref,win=ancestor
    if not set(parent["reports"]).issubset(ref["reports"]) or any(
            ref["reports"][k]!=v for k,v in parent["reports"].items()):
        raise ValidationError("原下游使用的步骤与返工来源不符")
    op=plan["refresh"]=dict(source=registered,old_parent=ref["id"],window=win)
    reasons=[]
    if ref.get("stereo_changed"):
        op["stereo_changed"]=True
        reasons.append("像对重新匹配后复核了整幅配准、纯立体与补缺，需要整幅更新")
    if link["policy"]=="whole":
        reasons.append("已选择整幅重新计算")
    if old["environment"]!=plan["environment"]:
        reasons.append("科学软件版本或运行环境有变")
    # The tile scheduler selects read-only inputs; compare every numerical
    # component. The original run may predate partial scheduling.
    if any(old.get("algorithm",{}).get(k)!=v for k,v in plan["algorithm"].items() if k!="production_tiles.py"):
        reasons.append("数值算法版本有变")
    project=mode==derived.ORTHO
    if project:
        _projection(plan,op,old,records,reasons)
    else:
        _display(plan,op,old,records,reasons)
    for k in SCRIPTS:
        plan["algorithm"][k]=digest(Path(__file__).with_name(k))
    g=plan["grids"]["output"]
    edge=op["edge"]
    total=math.ceil(g["width"]/edge)*math.ceil(g["height"]/edge)
    tiled,n=edit._tiles(g,op["project"],edge)
    whole=[0,0,g["width"],g["height"]]
    if n==total and not reasons:
        reasons.append("必要邻域已涉及全部分块")
    if reasons:
        op["candidate"]=op["affected"]
        op["affected"]=whole
    duration=sum((datetime.fromisoformat(r["finished_at"])-datetime.fromisoformat(r["started_at"])).total_seconds()
                 for r in records)
    op.update(full_replay=bool(reasons),reasons=reasons,tiled=whole if reasons else tiled,blocks=total,
              recompute=total if reasons else n,seconds_reference=max(0.,duration))
    count=len(records)
    op.update(steps=count,estimated_seconds=round(op["seconds_reference"]*(.6+.4*op["recompute"]/total),1))
    msg="正射" if project else "融合 DOM"
    plan["title"]="更新"+msg+" · "+link["id"][:8]+" 的派生版本"
    if reasons:
        plan["warnings"].append("本次整幅计算。"+"。".join(reasons)+"。")
    plan["warnings"].append(f"计划更新 {op['recompute']} / {total} 块"+(f" × {count} 景" if project else "")+
        f"，逐块回读。按旧版粗估主步骤约 {math.ceil(op['estimated_seconds'])} 秒，另需输入核验与准备时间。")
    plan["warnings"].append("保留原版。新版须另行检验，使用过的最终检查点不能继续用作独立验收。")


def verify(run,snapshot,full,poll):
    opts=snapshot["options"]
    ref=snapshot["refresh"]
    if run.name==ref["source"]["id"] or opts["refresh"]["id"]!=ref["source"]["id"]:
        raise ValidationError("不能将当前版本当作自身对照")
    old,_,link=_outputs(run.parents[2],snapshot["task_id"],opts["refresh"],opts["mode"],full,poll)
    if link!=ref["source"] or old["upstream"]["id"]!=ref["old_parent"]:
        raise ValidationError("返工依据或对照图层发生变化，请核查旧版")


def check_scripts(plan):
    for name in SCRIPTS:
        if digest(Path(__file__).with_name(name))!=plan["algorithm"].get(name):
            raise ValidationError("下游更新算法已变化，请重新检查方案")


def _files(plan,step):
    return {item["role"]:str(check_source(item)) for item in plan["refresh"]["source"]["files"]
            if item["step"]==step}


def projection_tile(ctx,grid):
    op=ctx.plan.get("refresh")
    if not op or op["full_replay"] or ctx.step["kind"]!="ortho":
        return grid,None
    from .production_grid import layout
    path=_files(ctx.plan,ctx.step["id"])["product"]
    return dict(grid,tiling=layout(grid,op["edge"])),(op["project"],path)


def request(ctx):
    return {k:v for k,v in ctx.plan["refresh"].items() if k!="source"}|dict(files=_files(ctx.plan,ctx.step["id"]))


def audit_projection(ctx,result):
    """Separate the actual radiance change from terrain/visibility risks."""
    op=request(ctx)
    if not op["full_replay"]:
        h=result["terrain_support"]
        if not h.get("verified") or h["kernel"]!=op["kernels"][ctx.step["index"]]:
            raise ValidationError("复核时未能确认同一插值邻域，请改用整幅更新")
    files=[[str(ctx.out/f["name"]),f["role"]] for f in ctx.files if f["name"].endswith(".tif")]
    atomic_json(ctx.work/"audit-input.json",dict(grid=ctx.grid,refresh=op,files=files))
    ctx.save(activity="逐块核对正射、地形支撑和通视差异")
    ctx.command("python","-I","-B",str(Path(__file__).with_name("refresh_raster.py")))
    ctx.deliver("tile-audit.csv","tile-audit.csv","tile_audit")
    result["refresh"]=document(ctx.work/"refresh.json")
    return result

