"""Freeze same-grid source orthos. Never mix scientific units in a quantitative layer."""
from pathlib import Path
import re

from . import production_derived as derived
from .domain import ValidationError
from .production import digest

DEFAULTS = dict(blend="multiscale", balance=True, fallback=False, max_shift_px=1.,
                favour_texture=1., feather_px=10, seam_cost=.25)
TRANSITION_HALO=96
PROFILE_HALO=304
SEAM_TONE_HALO=624
PROTECTED_HALO=800
PAIR_HALO=72
SCRIPTS = ("dom_fusion.py","dom_transition.py","dom_profiles.py","dom_seam_tone.py","dom_pairs.py","dom_review.py","dom_model.py","dom_render.py","terrain_raster.py",
           "production_raster.py","coverage_metrics.py","rework_raster.py")
GROUPS = ("nac-iof","nac-radiance","shadowcam-radiance")


def display_halo(opts):
    """Additional native-pixel support for both seam edits and terrain refreshes."""
    margin=PAIR_HALO if opts.get("seam_pairs") else 0
    if opts.get("transition"):
        margin+=TRANSITION_HALO
        if opts.get("halo_guard"):
            margin+=PROFILE_HALO
        if opts.get("seam_tone"):
            margin+=PROTECTED_HALO if opts.get("protect_peaks") else SEAM_TONE_HALO
    return margin


def _rule(rule, ids):
    if (not isinstance(rule,dict) or set(rule)!={"step","action","vertices"}
            or rule["step"] not in ids or rule["action"] not in ("lock","exclude")):
        raise ValidationError("接缝规则必须绑定本次勾选的影像，请先撤销无关规则")
    points=rule["vertices"]
    if (not isinstance(points,list) or not 3<=len(points)<=512 or
            not all(isinstance(p,list) and len(p)==2 and all(type(v) in (int,float) and 0<=v<=1 for v in p)
                    for p in points)):
        raise ValidationError("请在图内绘制 3 到 512 个顶点")
    from shapely.geometry import Polygon
    polygon=Polygon(points)
    if not polygon.is_valid or polygon.area<1e-12:
        raise ValidationError("接缝选区需要有效面积，请重新绘制不自交的边界")


def settings(raw):
    if set(raw)-DEFAULTS.keys()-{"mode","parent_id","ortho_ids","ortho_runs","rules","transition","halo_guard","seam_tone","protect_peaks","seam_pairs","sun_guided","guard_edges","source_review"}:
        raise ValidationError("DOM 融合参数不完整或不受支持，请重新设置")
    opts={**DEFAULTS,"rules":[],**raw}
    if type(opts.get("transition",False)) is not bool or (opts.get("transition") and opts["blend"]!="adaptive"):
        raise ValidationError("跨传感器亮度过渡只能与局部匀光一起使用，请先选择局部匀光或关闭过渡")
    if not opts.get("transition"):
        opts.pop("transition",None)
    if type(opts.get("halo_guard",False)) is not bool or opts.get("halo_guard") and not opts.get("transition"):
        raise ValidationError("明暗带保护需要跨传感器亮度过渡，请先开启亮度过渡")
    if not opts.get("halo_guard"):
        opts.pop("halo_guard",None)
    if type(opts.get("seam_tone",False)) is not bool or opts.get("seam_tone") and not opts.get("transition"):
        raise ValidationError("接缝引导需要跨传感器亮度过渡，请先开启亮度过渡")
    if opts.get("seam_tone") and opts.get("halo_guard"):
        raise ValidationError("请选择接缝引导或初版明暗带保护中的一种，两者不能叠加")
    if not opts.get("seam_tone"):
        opts.pop("seam_tone",None)
    if type(opts.get("protect_peaks",False)) is not bool or opts.get("protect_peaks") and not opts.get("seam_tone"):
        raise ValidationError("原有峰谷保护仅适用于接缝引导，请检查过渡方法")
    if not opts.get("protect_peaks"):
        opts.pop("protect_peaks",None)
    if type(opts.get("seam_pairs",False)) is not bool or (opts.get("seam_pairs") and opts["blend"]!="adaptive"):
        raise ValidationError("接缝两景复核需要局部匀光与接缝精修，请重新选择显示方式")
    if not opts.get("seam_pairs"):
        opts.pop("seam_pairs",None)
    if type(opts.get("source_review",False)) is not bool:
        raise ValidationError("请明确选择是否生成主景质量复核图")
    if not opts.get("source_review"):
        opts.pop("source_review",None)
    if type(opts.get("sun_guided",False)) is not bool:
        raise ValidationError("请明确选择是否参考拍摄时局部光照")
    if not opts.get("sun_guided"):
        opts.pop("sun_guided",None)
    if type(opts.get("guard_edges",False)) is not bool or opts.get("guard_edges") and opts["blend"]!="adaptive":
        raise ValidationError("避让亮度突变需要局部匀光与接缝精修，请检查显示方式")
    if not opts.get("guard_edges"):
        opts.pop("guard_edges",None)
    ids=opts.get("ortho_ids")
    from . import dom_groups
    dom_groups.validate(opts)
    if opts["blend"] not in ("multiscale","best","adaptive") or any(type(opts[k]) is not bool for k in ("balance","fallback")):
        raise ValidationError("请核对显示方式、匀光与回退选项")
    for k,title,lo,hi in (("max_shift_px","重影警戒位移",.05,4),("favour_texture","纹理权重",0,3),
                          ("feather_px","过渡半径",2,32),("seam_cost","接缝平滑权重",0,1)):
        v=opts[k]
        if type(v) not in (int,float) or not lo<=v<=hi or k=="feather_px" and type(v) is not int:
            raise ValidationError(f"{title}请填写 {lo} 到 {hi} 之间"+("的整数" if k=="feather_px" else "的数值"))
    if opts.get("guard_edges") and not opts["seam_cost"]:
        raise ValidationError("避让亮度突变需要大于 0 的接缝平滑权重。可填 0.25，或关闭避让")
    if not isinstance(opts["rules"],list) or len(opts["rules"])>100:
        raise ValidationError("每次最多 100 个局部锁定或排除选区")
    for rule in opts["rules"]:
        _rule(rule,ids)
    return opts


def prepare(catalog,task,report,opts,path,state,source,invalid):
    if opts.get("ortho_runs"):
        from . import dom_groups
        return dom_groups.prepare(catalog,task,report,opts,path,state,source,invalid)
    return compose(opts,source,collect(opts,path,state,source,invalid))


def collect(opts,path,state,source,invalid):
    from . import dom_groups
    by_id={s["id"]:s for s in state["completed"] if s["kind"]=="ortho" and s["id"] not in invalid}
    indices={s["id"]:s["index"] for s in source["steps"] if s["kind"]=="ortho"}
    records,files,scenes=[],[],[]
    solution=(source.get("camera_solution") or {}).get("binding")
    final=dom_groups.common(source) if source["options"]["mode"]==derived.ORTHO else None
    strips=set()
    for key in opts["ortho_ids"]:
        if key not in by_id or key not in indices:
            raise ValidationError("所选正射有未完成或失效项，请先核实上游运行")
        image=source["images"][indices[key]]
        s=by_id[key]
        r=s["result"]
        series=image["sensor"]+"-"+image["unit"]
        if series not in GROUPS or image["unit"]!=r["unit"] or not image.get("observation"):
            raise ValidationError("正射缺少明确的仪器、观测编号或定量单位，不能融合")
        if final:
            dom_groups.check_ortho(image,r,solution,final)
            strip=(image["sensor"],image["observation"],image.get("instrument"))
            if strip[2] and strip in strips:
                raise ValidationError(f"{image['product_id']} 重复使用同一条带，请只保留一份正射")
            strips.add(strip)
        elif "raster" in r:
            derived.require_pixels(r["raster"],image["product_id"])
        if r.get("camera_binding") and r["camera_binding"]!=solution:
            raise ValidationError("正射使用的相机解版本不一致，请先使用同一版本重新正射")
        item=dict(step=key,product=image["product_id"],observation=image["observation"],sensor=image["sensor"],
                  unit=r["unit"],series=series,surface=r["surface"],terrain_sha256=r.get("terrain_sha256"))
        item["files"]={}
        records.append(s)
        roles=["product","support"] if r.get("terrain_support") else ["product"]
        if opts.get("sun_guided"):
            solar=(r.get("terrain_support") or {}).get("solar")
            if not solar or solar.get("method")!="solar_section_v1":
                raise ValidationError(f"{image['product_id']} 尚未估计光照。请在重新正射时填写太阳方向检查距离，或取消参考光照")
            if not solar.get("positions"):
                raise ValidationError(f"{image['product_id']} 的行时太阳位置无法核验。请核查相机或关闭光照择优")
            roles.append("illumination")
        for role in roles:
            registered=derived.registered(path,s,role)
            item["files"][role]=registered["id"]
            files.append(registered)
        scenes.append(item)
    return dict(upstream=derived.freeze_parent(path,state,records,files),scenes=scenes,binding=solution)


def compose(opts,source,inputs):
    grid=source["grids"]["output"]
    scenes,solution=inputs["scenes"],inputs["binding"]
    if len({(v["surface"],v["terrain_sha256"]) for v in scenes})!=1:
        raise ValidationError("正射使用的参考地形不同，请用同一高程版本重新正射")
    warnings=["按传感器和单位分别保存取自单景的原值与来源。多尺度图为显示产品，不可用于定量测量。",
              "配准可疑或证据不足的重叠区只选一景，局部对照仅供相对检查。缺少独立平面检查时精度未验证。"]
    if opts["blend"]=="adaptive":
        warnings.append("局部匀光仅用于判读。保留精修前后来源与亮度，配准未通过的区域仍只采用一景。")
    if opts.get("transition"):
        if opts.get("seam_tone"):
            warnings.append("接缝引导直接从过渡前判读图计算，每格最多 ±3.2 级。按原始保护区和主景限制范围，"
                            "复核亮暗带和取整后的变化。不能消除错位或修复相机杂散光。")
            if opts.get("protect_peaks"):
                warnings.append("若原有峰谷增强超过 2 级，局部收紧显示调整至每格不足 1 级。"
                                "部分接缝可能更明显，请查看明暗带复核图中仍需复核的位置。")
            if not opts.get("sun_guided"):
                warnings.append("未使用逐景光照，仅按影像和保护区限定接缝引导。请重点核查阴影边缘。")
        else:
            warnings.append("试验性跨源过渡只改变判读图的低频亮度，每格最多 ±10 级。保留原图、改变量与保护原因，不能消除几何错位。")
        if opts.get("halo_guard"):
            warnings.append(("从可调整且两侧跳变确实减小的接缝出发，避开保护区并复核明暗带。" if opts.get("sun_guided") else
                             "本次未选用逐景光照，只在剖面出现亮暗反转时缩小过渡量。")+
                            "保留初版改变量和复核标记。可能牺牲部分接缝平滑度，不能修复相机杂散光。")
        if len({v["sensor"] for v in scenes})<2:
            warnings.append("当前只有一种传感器，过渡量将全部为零。")
    if opts.get("seam_pairs"):
        if len(scenes)<2:
            raise ValidationError("接缝两景复核至少需要两景不同的正射。请多选一景或关闭复核")
        warnings.append("逐条接缝复核主景与相邻景的配准与亮暗方向，只在通过处混合低、中频。保留所有影像的原窗口判定。")
    if opts.get("sun_guided"):
        warnings.append("在定量原值、纹理和几何检查基础上，局部无遮挡时略优先 NAC，阴影候选略优先 ShadowCam。明暗不符或光照不明时禁止混合，仍保留单景。")
    if opts.get("source_review"):
        warnings.append("单独输出主景质量复核、邻域信号比、异源备选三层。低信号不代表缺测，备选需复核配准和细节。")
    if opts.get("guard_edges"):
        warnings.append("接缝精修会避让亮度突变。仅变更选景位置，不会修改任一原始观测。请与原版在相同位置检查接缝和真实边缘。")
    if not solution and opts.get("ortho_runs"):
        warnings.append("多组使用不同相机解。局部配准证据不足或位移超限的区域只选单景，检查接缝后再交付。")
    elif not solution:
        warnings.append("来源未绑定已核验的联合相机解，接缝处请核对几何偏差。")
    if not all("support" in v["files"] for v in scenes):
        warnings.append("已有正射缺逐像元遮挡或地形来源标记，缺失的证据列为未知。")
    if opts["fallback"]:
        warnings.append("仅在没有可靠影像时，允许显示仍有原始观测的低质量像元。回退不计入可靠覆盖。")
    if opts["rules"]:
        warnings.append("局部锁定只允许该景参加。锁定景缺测处保持空值，排除与锁定不修改上游文件。")
    n=len(scenes)
    groups=sorted({v["series"] for v in scenes})
    pixels=grid["width"]*grid["height"]
    estimate=pixels*(60+len(groups)*12+n*14+(10 if opts["blend"]=="adaptive" else 0)+(15 if opts.get("transition") else 0)+(11 if opts.get("halo_guard") else 6 if opts.get("seam_tone") else 0)+(25 if opts.get("seam_pairs") else 0)+(6 if opts.get("sun_guided") else 0)+(16 if opts.get("source_review") else 0))+256*1024**2
    out=dict(title=f"DOM 择优与融合 · {n} 景",grids=dict(output=grid),images=[],reference=None,
             estimate=estimate,warnings=warnings,upstream=inputs["upstream"],
             scenes=scenes,series=groups,binding=solution,
             algorithm={k:digest(Path(__file__).with_name(k)) for k in SCRIPTS})
    if source.get("targets"):
        out["targets"]=source["targets"]
    return out


def steps(plan):
    return [dict(id="display",kind="dom_fusion",label="分源原值、接缝与显示融合",
                 dependencies=[],index=None,tools=["python"])]


def request(ctx,paths):
    names=SCRIPTS+(("dom_groups.py",) if ctx.plan.get("additional_parents") else ())
    for name in names:
        if digest(Path(__file__).with_name(name))!=ctx.plan["algorithm"].get(name):
            raise ValidationError("DOM 择优算法发生变化，请重新检查方案")
    scenes=[dict(s,files={k:paths[v] for k,v in s["files"].items()}) for s in ctx.plan["scenes"]]
    return dict(scenes=scenes), "dom_render.py"

