"""Read-only map index based solely on frozen, registered production records."""
from collections import OrderedDict
from pathlib import Path
from threading import Lock
import time

from .archive_files import attrs
from .auditstate import fingerprint
from .domain import ValidationError
from .production import artifact, directory, read_status, snapshot_for, invalid_steps
from .production_grid import interpolation_grid

SCHEMA=1
KINDS={"geometry","ortho","mosaic","dem","reference","terrain_pair","height_check","dom_fusion","stereo"}
HEIGHT_ROLES={"nac","shadowcam","stereo"}
QUANTITATIVE={"nac-iof":"NAC I/F","nac-radiance":"NAC 辐亮度","shadowcam-radiance":"ShadowCam 辐亮度"}
TITLES={
    "contributors":"镶嵌实际来源",
    "edit_index":"上次重匹配 · 历史修改序号","edit_review":"上次重匹配 · 修改复核",
    "cloud_heights":"逐对配准后高程","cloud_counts":"逐对配准后落点数",
    "match_generation":"匹配版本 · 0 为原版","interpolation":"正射用外扩地形","error":"交会误差","count":"有值景数","accepted":"筛后落点数",
    "mean-ray":"平均射线差","mean-lr":"平均左右差","angle":"局部交会角","sigma":"估计高程标准差",
    "quality":"相对质量","risks":"风险标记","risk":"显示风险","scatter":"格内高程离散",
    "stereo":"纯立体 DEM","nac":"NAC DEM","shadowcam":"ShadowCam DEM","difference":"NAC 减 ShadowCam",
    "candidate":"高差冲突候选 · 仅复核","decision":"跨源权重及冲突判定","nac_share":"NAC 实际权重",
    "nac_reason":"NAC 复核依据","shadowcam_reason":"ShadowCam 复核依据",
    "spread":"重叠高差","valid_pairs":"有效像对数","observations":"不同观测次数","disjoint":"无共景像对数",
    "possible":"候选像对数","points":"点数","weights":"贡献权重","source":"来源","fill":"补缺及人工采纳",
    "partner":"接缝相邻景","seam_code":"两景接缝复核","seam_shift":"两景相对位移",
    "seam_gradient":"两景梯度方向一致性","all_views":"全窗口配准判定",
    "unadjusted":"过渡前判读图","tone_shift":"亮度改变量","tone_guard":"过渡保护原因",
    "tone_initial":"初版亮度改变量","tone_review":"明暗带复核",
    "source_review":"主景质量复核","source_signal":"主景邻域信号比","alternative_source":"异源备选影像",
    "coarse":"精修前显示图","coarse_source":"精修前来源",
    "baseline":"未混合的择优图","eligible":"可用主来源","fallback":"低质量回退","registration":"相对配准",
    "illumination":"拍摄时局部光照","sun_margin":"太阳与局部地形夹角","visibility":"局部通视","samples":"有效检验点数","candidates":"检验候选点数","above":"超限数",
    "absolute":"最大绝对高差","direct_count":"原始落点数","ray_error":"落点平均射线差",**QUANTITATIVE,
    **{key+"_source":title+" 来源" for key,title in QUANTITATIVE.items()}}
WEIGHT_BITS=dict(geometry="几何不明",missing="无局部邻域",few_points="直接落点不足 3",edge="靠近边界",
    lr="左右差偏大",ray="射线差偏大",scatter="高程离散偏大",local="邻域差异偏大",spike="局部突变",
    support="对向邻域不足",dispersion="离散异常",single_pair="仅一对支持",pair_disagreement="同源高差偏大",
    incomplete="证据不全",registration="配准待查")
CODES={"seam_code":{0:"接缝带外或交点",1:"通过 · 两景参与",2:"局部证据不足",3:"局部位移超限",4:"纹理或梯度方向不符",
                    5:"相邻景无有效支撑",6:"显示差异大",7:"人工锁定",8:"该对原窗口位移超限",9:"过渡边缘 · 保留主景",10:"明暗不符或光照不明"},
       "all_views":{0:"无竞争",1:"全窗口通过",2:"部分未核验",3:"存在位移超限"},
       "decision":{0:"单源或无共区",1:"局部调权",2:"沿用默认权重",3:"冲突未决",
                    4:"NAC 原候选 · 查最终来源",5:"ShadowCam 原候选 · 查最终来源",
                    6:"复核 NAC · 未采用",7:"复核 ShadowCam · 未采用"},
       "fill":{0:"未补缺",1:"局部插值",2:"LOLA 补缺",4:"人工采纳冲突格"},
       "edit_review":{0:"没有修改",1:"核验后沿用",2:"新立体量测",3:"新增冲突或风险",4:"本格依据变化",
                      5:"邻域依据变化",6:"内洞边界或插值变化",7:"候选已改变",8:"参考高程不符"},
       "illumination":{1:"局部无遮挡",2:"阴影候选",3:"光照未知",4:"明暗交界"},
       "visibility":{0:"无高程",1:"局部通视",2:"可能遮挡",3:"未知"},
       "registration":{0:"无重叠",1:"窗口一致",2:"待核验",3:"测得位移超限"},
       "fallback":{0:"未回退",1:"低质量显示回退"}}
SUPPORT_BITS={"no_height":1,"incomplete":2,"projected_missing":4,"interpolation":8,"lola":16,
              "terrain_risk":32,"kernel_unknown":64,"outside_dem":128,"contradictory":256,
              "local_blocked":512,"sight_unknown":1024,"support_unknown":2048,"reviewed_height":4096}
BIT_LABELS=dict(no_height="中心缺高程",incomplete="插值邻域不全",projected_missing="正射缺测",
    interpolation="使用插值",lola="使用 LOLA",terrain_risk="地形风险",kernel_unknown="插值邻域未知",
    reviewed_height="涉及人工采纳地形",
    outside_dem="超出地形",contradictory="邻域与投影不一致",local_blocked="局部遮挡风险",
    sight_unknown="通视未知",support_unknown="无支撑记录",fallback="低质量回退",
    displacement="窗口位移超限",registration_unknown="配准未知",disagreement="亮度差异大",
    visibility_unknown="通视未知",interpolated="涉及插值地形",blocked="可能遮挡",manual="手工锁定",
    mixed="多源显示融合",weak_texture="低纹理",no_direct="无直接落点",unknown_geometry="射线几何未知",
    angle="交会角不足",ray_or_lr="射线差或左右差超限",isolated_spike="局部突变",point_count="点数不足",
    dispersion="格内离散",no_raster="无栅格值",sigma="模型误差超限",lr_unknown="左右差未知",
    robust_reject="格内孤立点已剔除",nac_conflict="NAC 内部冲突",shadowcam_conflict="ShadowCam 内部冲突",cross_conflict="跨源冲突",
    outlier="离群",review="待复核",unknown_model="测高模型未知",conflict="高差冲突",shared="共景相关",registration="配准风险",single="单对支持")


def grid_name(snap,kind,role):
    if kind=="reference":
        return "reference"
    if kind in ("stereo","dem") and "dem" in snap["grids"]:
        return "padded" if role=="interpolation" else "dem"
    return "output"


def grid_shape(g):
    return {k:g[k] for k in ("width","height","extent","resolution_m","proj","wkt","radius_m","name")}


def _meaning(kind,role,result):
    """Semantic type and units constrain styling and numerical comparisons."""
    if role=="contributors":
        return "flags","bits"
    if role=="product":
        if kind in ("dem","reference","terrain_pair"):
            return "elevation","m"
        if kind=="dom_fusion":
            return "visual","display"
        if kind=="height_check":
            return "residual","m"
        return "image",result.get("unit","unknown")
    if role=="sun_margin":
        return "residual","degree"
    if role in ("tone_shift","tone_initial"):
        return "residual","display"
    if role in ("baseline","coarse","unadjusted"):
        return "visual","display"
    if (role in HEIGHT_ROLES or role=="cloud_heights") and kind=="dem":
        return "elevation","m"
    if role=="interpolation":
        return "terrain","m"
    if role in QUANTITATIVE:
        return "image",role.split("-")[1]
    if role in ("risks","risk","tone_guard","tone_review","source_review","nac_reason","shadowcam_reason") or (role=="support" and kind!="dem"):
        return "flags","bits"
    if role.endswith("_source") or role in ("source","eligible","support","match_generation","edit_index","partner",*CODES):
        return "category","code"
    if role in ("valid_pairs","observations","disjoint","possible","points","count","samples",
                "candidates","above","direct_count","accepted","cloud_counts"):
        return "count","count"
    if role in ("angle","mean-lr","quality","weights","nac_share","source_signal"):
        return "metric",{"angle":"degree","mean-lr":"px"}.get(role,"relative")
    if role in ("seam_shift","seam_gradient"):
        return ("metric","px") if role=="seam_shift" else ("residual","relative")
    if role=="difference":
        return "residual","m"
    return "metric","m"


def mosaic_name(index, image):
    label=image.get("product_id") or image.get("name") or image.get("id") or "未命名"
    return f"{index+1} · {Path(label).name}"


def _description(snap,step,rec,item):
    role,kind,rr=item["role"],step["kind"],rec["result"]
    name=step["label"]
    layer_type,unit=_meaning(kind,role,rr)
    series=None
    if kind=="dom_fusion" and role=="product" and rr["display"].get("transition"):
        name="过渡后判读图"
    if kind=="height_check":
        name="格内平均高差"
    elif kind in ("ortho","geometry"):
        image=snap["images"][step["index"]]
        series=image.get("sensor")
        if role=="product":
            name=image["product_id"]+(" · 正射" if kind=="ortho" else " · 球面投影")
    elif kind=="mosaic":
        senses={s.get("sensor") for s in snap["images"]}
        series=next(iter(senses)) if len(senses)==1 else None
    elif role in QUANTITATIVE:
        series=role.split("-")[0]
    title=({"product":name,"support":"立体支撑来源" if kind=="dem" else "正射地形支撑"}
           .get(role,TITLES.get(role,role)))
    # 步骤名可以同时提到多个文件。产品图层只标自己实际承载的数据。
    if role=="product":
        if kind=="dem" and name=="DEM 与交会误差栅格":
            title="DEM · 立体高程"
        elif kind=="mosaic" and name=="正射镶嵌与重叠统计":
            title="DOM · 正射镶嵌"
    codes=CODES.get(role,{})
    bits={}
    bit_counts={}
    attention=0
    bands=1
    if role in ("weights","cloud_heights","cloud_counts"):
        bands=len(snap.get("groups",[])) if kind=="dem" else 3*len(snap.get("scenes",[]))
    if role=="contributors":
        bands=(len(snap["images"])+14)//15
    elif layer_type=="flags":
        raw=SUPPORT_BITS if role=="support" else (rr.get("screening") or rr.get("fusion") or rr.get("display") or {}).get("flags",{})
        labels=BIT_LABELS
        if role=="tone_guard":
            raw=rr["display"]["transition"]["flags"]
            labels=dict(unavailable="缺少两侧原值",occluded="视线遮挡",strong_edge="强明暗边界",
                        opposed="梯度相反",locked="手动锁定",fallback="低质量回退",
                        saturation="饱和",stray_light="杂散光",shadow_edge="太阳阴影边界")
        if role=="source_review":
            review=rr["display"]["source_review"]
            raw=review["flags"]
            counts=review["counts"]
            bit_counts={str(v):counts[k] for k,v in raw.items() if type(counts.get(k)) is int}
            for flag in ("low_signal","both_weak","alternative","light_texture"):
                if counts.get(flag,0)>0:
                    attention |= raw[flag]
            labels=dict(low_signal="主景邻域信号偏低",unknown_signal="信号证据不足",
                        both_weak="两种相机的候选均偏弱",alternative="有异源备选",
                        light_texture="光照加权主景纹理弱且有异源备选",weak_texture="主景纹理偏弱")
        if role=="tone_review":
            review=rr["display"]["transition"]["profile_filter"]
            raw=review["flags"]
            counts=review.get("counts",{})
            bit_counts={str(v):counts[k] for k,v in raw.items() if type(counts.get(k)) is int}
            for name_bit in ("profile_turn","increased","new_peak","round_turn","existing_peak","conflict","seam_check"):
                if counts.get(name_bit,0)>0:
                    attention |= raw[name_bit]
            labels=dict(seed="允许调整的接缝端点",detached="无可达接缝，偏移归零",limited="缩小亮度偏移",
                        reverted="接缝跳变增大，撤回调整",profile_turn="剖面出现新峰谷，需复查",
                        increased="相邻跨源跳变仍增大")
            if "propagated" in raw:
                labels.update(propagated="接缝附近同主景",crest="限制了剖面峰谷",quantized="限制了 8 位取整变化",
                              reverted="调整量已归零",unverified="无逐景光照，需核查阴影",conflict="相邻约束待核对",
                              existing_peak="原有峰谷增强超过 2 级",new_peak="新增峰谷超过 2 级",
                              round_turn="取整后新增峰谷超过 2 级",rollback="局部复核后回退",seam_check="换景边跳变待核对",
                              peak_limited="为保护原有峰谷收紧亮度改变量")
        if role in ("nac_reason","shadowcam_reason"):
            raw=rr["fusion"]["weighting"]["reasons"]
            labels=WEIGHT_BITS
        bits={str(v):labels.get(k,k) for k,v in raw.items() if type(v) is int and v>0}
    elif layer_type=="category" and kind=="dom_fusion" and not codes:
        codes={v["id"]:v["product"] for v in rr["display"]["sources"]}
    elif layer_type=="category" and role in ("source","support") and kind=="dem":
        names=dict(missing="缺测",nac="NAC",shadowcam="ShadowCam",both="两源",interpolation="局部插值",lola="LOLA 补缺")
        names.update(reviewed_nac="人工采纳 NAC",reviewed_shadowcam="人工采纳 ShadowCam")
        codes={v:names.get(k,k) for k,v in rr.get("fusion",{}).get("source_codes",{}).items()}
    stats=rr.get("raster",{}) if role=="product" else {}
    stretch=stats.get("preview") or {}
    return dict(id=step["id"]+"/"+role,step=step["id"],role=role,kind=kind,title=title,step_title=name,
        type=layer_type,unit=unit,sensor=series,sha256=item["sha256"],size=item["size"],name=item["name"],
        grid=grid_name(snap,kind,role),bands=bands,range=[stretch.get("p02",stats.get("min")),
        stretch.get("p98",stats.get("max"))],codes={str(k):v for k,v in codes.items()},bits=bits,bit_counts=bit_counts,attention=attention,
        height_reference=rr.get("height_reference") if layer_type=="elevation" else None)


def _signature(p):
    if p.is_symlink() or not p.is_file():
        raise ValidationError("运行记录已变化，请重新打开成果")
    return attrs(p.stat())


class Book:
    def __init__(self,production,tid,rid):
        self.tid=tid
        self.rid=rid
        self.path=path=production._run(tid,rid)
        self.opened=time.monotonic()
        self.records={}
        state=self.state=read_status(path)
        self.stamps={p:_signature(path/p) for p in ("state.json","snapshot.json")}
        snap=self.snap=snapshot_for(path,state)
        self.invalid=invalid_steps(path,state,snap)
        self.grids={**snap.get("grids",{})}
        self.layers={}
        stages={st["id"]:st for st in snap["steps"]}
        self.steps={}
        for rec in reversed(state["completed"]):
            key=rec["id"]
            kind=rec["kind"]
            if key in self.invalid or kind not in KINDS:
                continue
            self.steps[key]=rec
            stage=stages[key]
            for file in sorted(rec["files"],key=lambda f:f["role"]!="product"):
                if not file["name"].endswith(".tif"):
                    continue
                role=file["role"]
                if kind=="stereo" and role not in ("direct_count","ray_error"):
                    continue
                if role not in {"product","support",*TITLES}:
                    continue
                layer=_description(snap,stage,rec,file)
                grid=layer["grid"]
                if grid in ("reference","padded") and grid not in self.grids:
                    self.grids[grid]=interpolation_grid(self.grids["dem" if grid=="padded" else "output"])
                if grid not in self.grids:
                    continue
                self.layers[layer["id"]]=layer
                self.records[layer["id"]]=file
        self.grids={k:v for k,v in self.grids.items() if any(a["grid"]==k for a in self.layers.values())}
        self.version=fingerprint([SCHEMA,state["hash"],list(self.invalid),self.grids,
                                  [(k,v["sha256"]) for k,v in self.layers.items()]])
        self.verify()

    def verify(self):
        if any(_signature(self.path/k)!=v for k,v in self.stamps.items()):
            raise ValidationError("运行状态已改变，请重新打开成果")

    def layer(self,key):
        if not isinstance(key,str) or key not in self.layers:
            raise ValidationError("图层不属于该任务的已核验成果，请重新打开")
        return self.layers[key]

    def file(self,key,*,full=False,poll=lambda:None):
        layer=self.layer(key)
        folder=directory(directory(self.path,"results"),layer["step"])
        return artifact(folder,self.records[key],full=full,poll=poll)

    def entry(self,key,band=1,*,mask=False):
        layer=self.layer(key)
        if type(band) is not int or not 1<=band<=layer["bands"]:
            raise ValidationError("所选波段超出范围")
        path=self.file(key)
        g=self.grids[layer["grid"]]
        if layer["role"]=="decision":
            fusion=self.steps[layer["step"]]["result"].get("fusion") or {}
            layer=dict(layer,decisions=(fusion.get("weighting") or {}).get("decisions",{}))
        if layer["role"]=="contributors":
            info=self.steps[layer["step"]]["result"]["raster"].get("contributors") or {}
            images=self.snap["images"]
            if (info.get("encoding")!="lsb15_v1" or info.get("bands")!=layer["bands"]
                    or len(info.get("used",[]))!=len(images)
                    or info.get("blend")!=self.snap["options"].get("blend")):
                raise ValidationError("镶嵌来源编码与方案不一致，请核对运行记录")
            start=(band-1)*15
            slots=range(start,min(start+15,len(images)))
            layer=dict(layer,bits={str(1<<(i-start)):mosaic_name(i,images[i]) for i in slots},
                       bit_counts={str(1<<(i-start)):info["used"][i] for i in slots})
        return dict(layer=layer,path=str(path),attrs=self.records[key]["attrs"],band=band,
                    grid=g if mask else grid_shape(g))

    def spot_table(self,step):
        record=self.steps.get(step)
        if not record or record["kind"]!="height_check":
            raise ValidationError("请选择已有高程检验记录")
        files=[v for v in record["files"] if v["role"]=="spots"]
        if len(files)!=1 or files[0]["name"]!="spot-residuals.csv":
            raise ValidationError("缺少已登记的逐光斑表，无法做同点对照")
        folder=directory(directory(self.path,"results"),step)
        path=artifact(folder,files[0],full=True)
        return dict(path=str(path),attrs=files[0]["attrs"])

    def description(self):
        s=self.snap
        return dict(version=self.version,run=self.rid,revision=s["revision"],title=s["title"],
                    mode=s["options"]["mode"],blend=s["options"].get("blend"),
                    display_options={k:bool(s["options"].get(k)) for k in ("sun_guided","transition","halo_guard","seam_tone","protect_peaks","seam_pairs","guard_edges","source_review")}
                    if s["options"]["mode"]=="dom_fusion" else None,
                    created=self.state.get("created_at"),grids=self.grids,layers=list(self.layers.values()),
                    invalid=list(self.invalid),camera=(s.get("camera_solution") or {}).get("binding") or s.get("binding"),
                    camera_ids=[c["binding"]["id"] for c in (s.get("camera_solution") or {}).get("components",[])]
                                or list(dict.fromkeys(b["id"] for b in s.get("ortho_bindings",[]))),
                    parent=(s.get("upstream") or {}).get("id"),target=s.get("targets",{}).get("settings"))


class Books:
    """An entry is a view of one immutable run, never the current task AOI."""
    def __init__(self,production):
        self.production=production
        self.lock=Lock()
        self.books=OrderedDict()

    def get(self,tid,rid,version=None):
        if version is not None and not isinstance(version,str):
            raise ValidationError("请重新打开该版本")
        key=(tid,rid)
        with self.lock:
            old=self.books.get(key)
            if not old or not version or time.monotonic()-old.opened>60:
                old=Book(self.production,tid,rid)
                self.books[key]=old
                if len(self.books)>6:
                    self.books.popitem(last=False)
            old.verify()
            if version is not None and old.version!=version:
                raise ValidationError("成果版本已变化，请重新打开")
            self.books.move_to_end(key)
            return old

