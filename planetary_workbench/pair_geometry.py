"""按已核对的推扫相机和原像取样复算同源像对。与在线方案使用同一研究区和计数。"""
from itertools import combinations
import math

from . import coverage_grid as cg
from .domain import ValidationError
from .selection_solver import Candidate, solve, exposure, union
from .stereo_pairs import GEO, number
from .production_grid import pixel_size

RANGES = {
    "min_angle": (0,89.99,"最小交会角"), "max_angle": (.01,90,"最大交会角"),
    "ratio": (1,1000,"分辨率比"), "sampling": (.1,30,"格距与像元最小比"),
    "coverage": (.001,100,"目标覆盖率"), "min_common": (0,100,"每对通过条件的面积（%）"),
    "visibility_m": (0,100000,"局部通视距离"), "height_m": (-25000,25000,"假设高程"),
}
UNCERTAINTY = {"pixel_sigma": (.005,50,"单景像点标准差"),"position_sigma": (0,10000,"相机位置标准差"),
               "rmse": (.01,10000,"高程 RMSE 目标")}
DEFAULTS = dict(step=8, surface="camera", height_m=0, visibility_m=0, min_angle=10, max_angle=60,
                ratio=3, spacing=10, sampling=1, coverage=100, min_common=0, repeat=1,
                mask="texture", strategy="quality", pixel_sigma=None,position_sigma=None,rmse=None,
                locked=[], excluded=[])


class SightRangeError(ValidationError):
    def __init__(self,message,suggested=None):
        super().__init__(message)
        self.suggested=suggested


def check_sight(distance,pixel):
    """A non-zero terrain check needs one supported pixel and bounded ray samples."""
    if not distance:
        return
    if not pixel:
        raise SightRangeError("没有实测地形，无法检查局部通视。请改用任务参考 DEM 或将通视距离设为 0。")
    upper=min(RANGES["visibility_m"][1],192*max(.1,pixel))
    if pixel<=distance<=upper:
        return
    if pixel>upper:
        raise SightRangeError("地形格距超过最大通视距离，请改用更精细的参考 DEM 或关闭通视检查。")
    lower=math.ceil(pixel*100)/100
    higher=math.floor(upper*100)/100
    reason="距离小于一个地形像元" if distance<pixel else "距离超过局部取样上限"
    raise SightRangeError(f"局部通视{reason}。按当前地形格距，可填 {lower:g}–{higher:g} 米。"
                          "也可更换地形，或填 0 关闭遮挡检查。",lower if distance<pixel else higher)


def options(value, targets=None):
    if not isinstance(value,dict) or set(value)-DEFAULTS.keys():
        raise ValidationError("请检查相机复核条件")
    opts={**DEFAULTS,**value}
    if targets:
        s=targets["settings"]
        opts.update(spacing=s["dem_m"],coverage=s["coverage"],rmse=s["vertical_m"],repeat=s["repeat"])
        if s.get("repeat_basis")=="disjoint":
            opts["repeat_basis"]="disjoint"
    if (type(opts["step"]) is not int or opts["step"] not in (4,8,16)
            or opts["surface"] not in ("camera","reference","height")
            or opts["strategy"] not in ("quality","fewest","stability","compute")
            or opts["mask"] not in ("valid","signal","texture")):
        raise ValidationError("请检查采样密度、地形、推荐策略与成像条件")
    if type(opts["repeat"]) is not int or not 1<=opts["repeat"]<=8:
        raise ValidationError("最低合格像对数须为 1–8 的整数")
    if opts["rmse"] is not None and opts["mask"]!="texture":
        raise ValidationError("按高程精度预估时，请使用共同纹理条件")
    opts["spacing"]=pixel_size(opts["spacing"])
    for key,rule in {**RANGES,**UNCERTAINTY}.items():
        if opts[key] is None and key in UNCERTAINTY:
            continue
        opts[key]=number(opts[key],*rule)
    if opts["min_angle"]>=opts["max_angle"]:
        raise ValidationError("最小交会角应小于最大交会角")
    if opts["visibility_m"] and opts["surface"]=="height":
        raise ValidationError("假设高程没有地形起伏，不能核对局部通视。请改用真实地形或关闭通视检查")
    for field in ("locked","excluded"):
        keys=opts[field]
        if not isinstance(keys,list) or len(keys)>2016 or any(not isinstance(k,str) or len(k)>64 for k in keys):
            raise ValidationError("请选择要锁定或排除的像对")
        opts[field]=sorted(set(keys))
    if set(opts["locked"]) & set(opts["excluded"]):
        raise ValidationError("同一对不能既锁定又排除")
    return opts


class Cells:
    """每块选最靠近块中心的一个区内采样点。统计按区内格数加权，不填平孔洞。"""
    def __init__(self,grid,step):
        import numpy as np
        from pyproj import Transformer
        self.grid=grid
        self.step=step
        r,c=divmod(grid.indices,grid.w)
        cells=r//step*math.ceil(grid.w/step)+c//step
        dist=(r%step+.5-step/2)**2+(c%step+.5-step/2)**2
        order=np.lexsort((dist,cells))
        _,first,inverse,counts=np.unique(cells[order],return_index=True,return_inverse=True,return_counts=True)
        self.index=np.empty(len(order),dtype=int)
        self.index[order]=inverse.reshape(-1)
        self.weight=counts
        self.near=order[first]
        self.lon,self.lat=Transformer.from_crs(grid.proj,GEO,always_xy=True).transform(grid.x[self.near],grid.y[self.near])

    def mask(self,flags):
        import numpy as np
        result=np.zeros(self.grid.w*self.grid.h,bool)
        result[self.grid.indices]=flags[self.index]
        return cg.pack(result)

    def percent(self,keep):
        return 100*int(self.weight[keep].sum())/self.grid.n

    def describe(self):
        return dict(samples=len(self.weight),block_m=self.step*self.grid.scale,step=self.step)

    def stats(self,values):
        import numpy as np
        ids=np.flatnonzero(np.isfinite(values))
        if not len(ids):
            return None
        ids=ids[np.argsort(values[ids])]
        acc=self.weight[ids].cumsum()
        # 用实际代表的面积加权，极窄边界块不能与整块等权。
        def quantile(p):
            return float(values[ids[np.searchsorted(acc,p*acc[-1])]])
        return dict(n=len(ids),min=float(values[ids[0]]),median=quantile(.5),p90=quantile(.9),max=float(values[ids[-1]]))


def pairs(images):
    for a,b in combinations(images,2):
        if (a["sensor"]==b["sensor"] and a["observation"]!=b["observation"] and a.get("start") and b.get("start")
                and a["start"]!=b["start"] and exposure(a["scene"])!=exposure(b["scene"])):
            yield a,b


def _observation(samples,opts):
    from .pair_pixels import MISSING,VALID,SIGNAL,TEXTURE,BLOCKED,INCOMPLETE,UNCHECKED
    state=samples["states"]
    valid=state>=VALID
    usable=state>={"valid":VALID,"signal":SIGNAL,"texture":TEXTURE}[opts["mask"]]
    unknown=state==MISSING
    blocked=samples["clear"]==BLOCKED
    if opts["visibility_m"]:
        unknown|=usable&((samples["clear"]==INCOMPLETE)|(samples["clear"]==UNCHECKED))
        usable&=~unknown&~blocked
    return dict(valid=valid,signal=state>=SIGNAL,texture=state>=TEXTURE,usable=usable,
                unknown=unknown,blocked=blocked)


def pair(cells,points,images,records,opts):
    """只给实际落在两张底片中的样本赋值。交会不足和未知分开。"""
    import numpy as np
    from .terrain_model import measurement
    left,right=images
    a,b=[records[i["scene"]] for i in images]
    states=[_observation(v,opts) for v in (a,b)]
    shared={k:states[0][k]&states[1][k] for k in ("valid","signal","texture","usable")}
    common=shared["valid"]
    usable=shared["usable"]
    blocked=states[0]["blocked"]|states[1]["blocked"]
    uncertain=(states[0]["unknown"]|states[0]["usable"])&(states[1]["unknown"]|states[1]["usable"])&~usable
    angles=np.full(len(points),np.nan)
    sigma=np.full(len(points),np.nan)
    specified=opts["pixel_sigma"] is not None and opts["position_sigma"] is not None
    if common.any():
        angle,errors=measurement(points[common],np.stack([a["origin"][common],b["origin"][common]],axis=1),
                             np.stack([a["jacobian"][common],b["jacobian"][common]],axis=1),
                             opts["pixel_sigma"] if specified else 1.,opts["position_sigma"] if specified else 0.)
        angles[common]=angle
        if specified:
            sigma[common]=errors
    worst=np.maximum(a["gsd"],b["gsd"])
    ratio=worst/np.minimum(a["gsd"],b["gsd"])
    scale=(worst*opts["sampling"]<=opts["spacing"])&(ratio<=opts["ratio"])
    geometry=(angles>=opts["min_angle"])&(angles<=opts["max_angle"])&(angles>1.e-6)&(angles<90)
    evidence=np.isfinite(angles)&np.isfinite(ratio)
    weak=usable&evidence&~(geometry&scale)
    uncertain|=usable&~evidence
    accepted=usable&evidence&geometry&scale
    if opts["rmse"] is not None:
        uncertain|=accepted&~np.isfinite(sigma)
        weak|=accepted&np.isfinite(sigma)&(sigma>opts["rmse"])
        accepted&=sigma<=opts["rmse"]
    name=left["scene"]+"+"+right["scene"]
    status="excluded" if name in opts["excluded"] else (
        "eligible" if accepted.any() and cells.percent(accepted)>=opts["min_common"] else
        "threshold" if accepted.any() else "unknown" if uncertain.any() else
        "geometry" if weak.any() else "blocked" if (blocked&common).any() else
        "texture" if common.any() else "disjoint")
    flags=dict(valid=common,signal=shared["signal"],texture=shared["texture"],blocked=blocked&common,
               quality=usable,weak=weak,expected=accepted,unknown=uncertain,
               angle_fail=usable&evidence&~geometry,scale_fail=usable&evidence&~scale)
    summary={k:cells.percent(v) for k,v in flags.items()}
    # 交会与误差摘要始终按共同可用样本，包含未过门槛的弱区，避免选择性报告。
    stats={k:cells.stats(np.where(usable,v,np.nan)) for k,v in
           (("angle",angles),("ratio",ratio),("sigma",sigma),("gsd",worst))}
    summary.update(stats, key=name, sensor=left["sensor"], status=status, left=left["id"],right=right["id"],
                   scenes=[left["scene"],right["scene"]],locked=name in opts["locked"])
    candidate=None
    if status=="eligible":
        angular=np.median(angles[accepted])
        spread=cells.stats(np.where(accepted,sigma,np.nan)) if specified else None
        median=spread["median"] if spread else None
        merit=100*min(1.,float(angular)/20.,(90-float(angular))/30.)/float(np.median(ratio[accepted]))
        candidate=Candidate(tuple(summary["scenes"]),merit,stats["angle"]["median"],stats["ratio"]["median"],
                            cells.mask(accepted),median)
    return summary,candidate,flags

COLORS={"expected":[56,197,127,180],"usablePair":[56,197,127,180],"weak":[242,142,37,174],
        "unknown":[175,143,206,165],"gap":[250,86,75,157],"blocked":[210,85,220,166],
        "sharedRisk":[247,113,152,192],"rejected":[156,152,120,172],"poor":[223,189,97,174],"thin":[73,170,250,166],"common":[255,220,58,155],
        "texture":[41,232,235,165],"signal":[65,178,255,164],
        "nac":[255,181,59,178],"shadowcam":[58,212,246,172],"both":[164,120,249,164]}


def render(cells, flags, precise):
    labels={"expected":"expected" if precise else "usablePair","valid":"common"}
    return {labels.get(k,k):cg.overlay(cells.grid,cells.mask(v),COLORS[labels.get(k,k)])
            for k,v in flags.items() if k in ("valid","texture","signal","expected","weak","unknown","blocked")}


def _redundancy(cells,chosen,masks,repeat,poll):
    """在取样块上计算无共景的最大匹配数，不以像对数代替。"""
    import numpy as np
    from .terrain_model import support_counts
    size=len(cells.weight)
    if chosen:
        edges=[tuple(exposure(s) for s in pair.scenes) for pair in chosen]
        indices=cells.grid.indices[cells.near]
        matrix=np.empty((len(chosen),size),dtype=bool)
        for i,item in enumerate(chosen):
            matrix[i]=cells.grid.expand(item.bits(masks)).ravel()[indices]
        counts=np.empty((3,size),dtype="u2")
        cache={}
        for i in range(0,size,128):
            poll()
            counts[:,i:i+128]=support_counts(matrix[:,i:i+128],edges,cache)
        total,observations,independent=counts
    else:
        total=observations=independent=np.zeros(size,dtype="u2")
    def histogram(a):
        return {str(int(i)):cells.percent(a==i) for i in np.unique(a)}
    return (dict(pairs=histogram(total),observations=histogram(observations),disjoint=histogram(independent),
                 sufficient=cells.percent(independent>=repeat),shared=cells.percent(total>independent)),
            cells.mask((total>=repeat)&(independent<repeat)))


def recommend(cells, points, images, records, opts, targets=None, poll=lambda **info:None, *, keep=None):
    import numpy as np
    from .smart_selection import _gap,_count_map
    from .selection_alternatives import substitutes
    from .pair_pixels import MISSING,OUTSIDE,SPECIAL,VALID,SIGNAL,TEXTURE,INCOMPLETE
    grid=cells.grid
    version=targets["version"] if targets else None
    threshold=targets["settings"]["max_gap_m2"] if targets else None
    def gap(bits):
        missing=grid.inside&~bits
        return not missing or threshold>0 and _gap(grid,missing)["largest_gap_m2"]<=threshold
    summary=[]
    candidates=[]
    masks={}
    inventory=[]
    for image in images:
        scene=image["scene"]
        samples=records[scene]
        s=samples["states"]
        usable=_observation(samples,opts)
        masks[scene]=cells.mask(usable["usable"])
        inventory.append(dict(scene=scene,id=image["id"],sensor=image["sensor"],
            valid=cells.percent(s>=VALID),signal=cells.percent(s>=SIGNAL),texture=cells.percent(s>=TEXTURE),
            unknown=cells.percent(s==MISSING),outside=cells.percent(s==OUTSIDE),special=cells.percent(s==SPECIAL),
            blocked=cells.percent(usable["blocked"]),unseen=cells.percent(samples["clear"]==INCOMPLETE),
            gsd=cells.stats(samples["gsd"]),roundtrip=cells.stats(samples["rt_m"])))
    active=list(pairs(images))
    if not active:
        raise ValidationError("需要同一传感器的两次不同观测。请检查相机组和拍摄时间")
    merged={k:np.zeros(len(points),bool) for k in ("unknown","weak","blocked","poor","rejected")}
    for i,group in enumerate(active):
        if i%8==0:
            poll(stage="核对同源像对的局部交会、纹理和测高条件",completed=i,total=len(active))
        row,candidate,flags=pair(cells,points,group,records,opts)
        summary.append(row)
        if row["status"]!="excluded":
            for k in ("unknown","weak","blocked"):
                merged[k]|=flags[k]
            merged["poor"]|=flags["valid"]&~flags[opts["mask"]]
            if row["status"]=="threshold":
                merged["rejected"]|=flags["expected"]
        if candidate:
            candidates.append(candidate)
    if (set(opts["locked"])|set(opts["excluded"]))-{row["key"] for row in summary}:
        raise ValidationError("锁定或排除的像对不在当前同源候选中，请检查相机版本")
    poll(stage="按重复覆盖次数和实际涉及影像数选择组合",completed=len(active),total=len(active))
    pixels={im["scene"]:im["samples"]*im["lines"] for im in images}
    result=solve(candidates,masks,set(masks),grid.inside,opts["coverage"],opts["repeat"],strategy=opts["strategy"],
                 disjoint=opts.get("repeat_basis")=="disjoint",
                 gap_ok=gap if threshold is not None else None,locked=opts["locked"],poll=poll,pixels=pixels)
    selected=result["chosen"]
    sets={e.key:e for e in selected}
    sources={"nac":0,"shadowcam":0}
    for row in summary:
        chosen=row["key"] in sets
        row["chosen"]=chosen
        if chosen:
            sources[row["sensor"]]|=sets[row["key"]].bits(masks)
    for image in inventory:
        image.update(chosen=image["scene"] in result["scenes"],exclusive=result["exclusive"].get(image["scene"],0))
    complete=result["layers"][-1]
    # 低于要求次数的地方按证据逐级标识。无已知观测与缺少证据分开。
    missing=grid.inside&~complete
    residual=missing
    layers={"expected" if opts["rmse"] is not None else "usablePair":complete}
    for key in ("thin","rejected","unknown","weak","blocked","poor"):
        pixels=result["layers"][0] if key=="thin" else cells.mask(merged[key])
        layers[key]=residual&pixels
        residual&=~pixels
    layers["gap"]=residual
    n,s=sources["nac"],sources["shadowcam"]
    layers.update(nac=n&~s,shadowcam=s&~n,both=n&s)
    support,layers["sharedRisk"]=_redundancy(cells,selected,masks,opts["repeat"],poll)
    maps={key:cg.overlay(grid,bits,COLORS[key]) for key,bits in layers.items()}
    maps["counts"]=_count_map(grid,selected,masks,result.get("disjoint"),poll)
    alternates=substitutes(grid,result,candidates,masks,set(masks),{},set(),None,poll,keep=keep)
    return dict(options=opts, target_version=version, support=support, cells=cells.describe(), images=inventory,
                candidates=summary, eligible=len(candidates), groups=result["contributions"],
                alternatives=alternates, layers=maps, areas={k:grid.percent(v) for k,v in layers.items()},
                coverage=grid.percent(complete),reachable=grid.percent(result["reachable"]),
                gap=_gap(grid,missing),satisfied=result["satisfied"],unique=len(result["scenes"]),
                missing_assumptions=opts["rmse"] is not None and None in (opts["pixel_sigma"],opts["position_sigma"]))
