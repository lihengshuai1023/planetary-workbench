"""在线检索上的整区推荐。方案仅用于预览，应用时重新核对来源、切换任务及文件变化。"""
from collections import Counter
import math
import re
import secrets
import threading
import zlib

from . import coverage_grid as cg, effective_coverage as ec, stereo_pairs as sp
from . import selection_bridges as bridges, selection_local as local
from .selection_precision import Precision
from .selection_alternatives import image_pixels, substitutes, supplements, workload
from .search_spatial import matches
from .selection_solver import Candidate, solve, planes
from .domain import ValidationError,ConflictError
from .auditstate import fingerprint

PALETTE={"existing":[37,191,153,165],"added":[75,154,254,175],"gap":[250,86,75,169],
         "unknown":[175,143,206,165],"nac":[255,181,59,178],"shadowcam":[58,212,246,172],
         "both":[164,120,249,164],"fillable":[255,177,32,202],"exhausted":[237,70,64,185],"weak":[242,142,37,179],"expected":[56,197,127,183]}


def _ids(data,key):
    values=data.get(key,[])
    if (not isinstance(values,list) or len(values)>1000 or
            any(not isinstance(s,str) or not re.fullmatch(r"M\d{9,10}[LRS](?:\+M\d{9,10}[LRS])?",s) for s in values)):
        raise ValidationError("锁定或排除项须为景号或用 + 连接的像对")
    return set(values)


def options(body):
    if not isinstance(body,dict) or set(body)-{"mode","target","repeat","variant","mask","selected","filters",
            "locked","excluded","anchors","rim_m","budget","precision","min_effective","min_scene_rate","min_coverage","max_resolution",
            "min_light","max_light","visibility","max_emission","q","relation","auto_bridge","target_version","compare","control","repair"}:
        raise ValidationError("智能选片参数无效")
    data={"mode":"single","target":100,"repeat":1,"mask":"mask","variant":"raw","selected":False,
          "compare":"fewest","visibility":"available","auto_bridge":False,"rim_m":0,"filters":{},**body}
    if "repair" in data:
        from .selection_repair import settings
        settings(data["repair"])
    control=data.get("control")
    if control not in (None,"none") and (not isinstance(control,dict) or set(control)!={"run_id","version"}
            or not all(isinstance(v,str) and re.fullmatch("[a-f0-9]{32}",v) for v in control.values())):
        raise ValidationError("请选择有效的控制网版本")
    if data["compare"] not in ("fewest","volume","compute","quality","stability"):
        raise ValidationError("请选择可用的对比策略")
    if (data["mode"] not in ("single","stereo","precision") or data["mask"] not in ("mask","signal","texture")
            or data["variant"] not in ("raw","calibrated") or type(data["selected"]) is not bool
            or type(data["auto_bridge"]) is not bool or data["visibility"] not in ("ignore","available","required")
            or not isinstance(data.get("q",""),str) or len(data.get("q",""))>200):
        raise ValidationError("请核对选片方式、质量要求与所需产品")
    for key,n in (("min_effective",100),("min_scene_rate",100),("min_coverage",100),("max_resolution",100000),("max_emission",180),
                  ("min_light",180),("max_light",180),("rim_m",100000),("budget",10**16)):
        if data.get(key) is not None:
            sp.number(data[key],0,n,key)
    if data.get("min_light",0)>data.get("max_light",180):
        raise ValidationError("入射角最小值不能大于最大值")
    if data["mode"]=="precision":
        data["mask"]="texture"
    if data["mode"]!="single":
        if not isinstance(data["filters"],dict):
            raise ValidationError("立体筛选条件无效")
        # 无论是否指定门槛，密集匹配必须有不同观测与可计算的非零交会角。
        data["filters"]={"min_angle":10,"max_angle":60,"min_overlap":20,"max_ratio":3,**data["filters"]}
    return data


def _allowed(row,opts):
    from .search_spatial import FILTERS
    relation=opts.get("relation","all")
    if relation not in FILTERS:
        raise ValidationError("轮廓关系选项无效")
    if opts.get("q") and not any(opts["q"].casefold() in v.casefold() for v in row.get("product_ids",[row["product_id"]])):
        return False
    for name,key,sign in (("max_resolution","resolution_m",1),("max_emission","emission_deg",1),
                          ("min_light","incidence_deg",-1),("max_light","incidence_deg",1)):
        if opts.get(name) is not None and (row.get(key) is None or sign*row[key]>sign*opts[name]):
            return False
    return True


def _availability(row,meta,opts):
    if opts.get("min_coverage") is not None:
        coverage=row.get("region_relation",{}).get("coverage_percent")
        if coverage is None or coverage<opts["min_coverage"]:
            return False
    if opts.get("min_effective") is not None and meta.get("coverage",-1)<opts["min_effective"]:
        return False
    return True


def _estimated_sizes(service,tid,sid,rows,hits,variant):
    known=service.downloads.cached_sizes(tid,sid,[row["id"] for row in rows.values()])
    costs={}
    for s,row in rows.items():
        if hits[s]["state"]=="label":
            costs[s]=None
            continue
        role=variant
        costs[s]=next((v["bytes"] for v in known.get(row["id"],[]) if v["role"]==role),
                      row.get("size_estimates",{}).get(role))
    return costs


def _count_map(grid,chosen,masks):
    import numpy as np
    import base64
    counts=np.zeros((grid.h,grid.w),"u4")
    for bits in planes(chosen,masks):
        counts+=grid.expand(bits)
    pixels=np.zeros((*counts.shape,4),"u1")
    for level,color in enumerate(([64,177,242,160],[46,206,153,175],[255,202,75,180],[219,132,251,196]),1):
        pixels[counts>=level]=color
    return base64.b64encode(cg.png(pixels)).decode()


def _potential(grid,rows,unknown):
    """未分析不等于无覆盖。仅在有几何证据时缩小未知范围。"""
    import shapely as sh
    import numpy as np
    pending=[]
    for s in unknown:
        item=sp.compact(rows[s])
        if not item or not item.get("footprint"):
            return grid.inside
        try:
            pending.append(sp.projected(item["footprint"],grid.forward))
        except (ValueError,TypeError,sh.errors.GEOSException):
            return grid.inside
    if not pending:
        return 0
    poly=sh.union_all(pending)
    sh.prepare(poly)
    mask=np.zeros(grid.w*grid.h,bool)
    mask[grid.indices]=sh.intersects_xy(poly,grid.x,grid.y)
    return cg.pack(mask)


def _obstruction(items,bits,visibility,mode):
    if mode=="ignore":
        return bits,"未使用遮挡检查",0
    info=visibility.get(tuple(sorted(items)))
    if not info:
        return (0,"缺少通视核验",bits) if mode=="required" else (bits,"遮挡待核验",0)
    clear,blocked=info
    unknown=bits&~(clear|blocked)
    if mode=="required":
        return bits&clear,"仅已核验通视区",unknown
    return bits&~blocked,"排除已知遮挡"+("，其余部分待核验" if unknown else ""),0


def _gap(grid, missing):
    from .coverage_metrics import GapCounter
    counter = GapCounter()
    if missing:
        counter.feed(grid.expand(missing))
    return counter.report(grid.scale)


def _gap_sites(grid, gap, layers, reachable, unknown):
    """A bounded locator list. The global totals and comparisons still use every cell."""
    import numpy as np
    from .coverage_metrics import largest_components
    missing = grid.inside & ~layers[-1]
    if not missing:
        return []
    count, sites = largest_components(grid.expand(missing))
    gap.update(components=count, sites=[])
    local_masks = []
    for index, mask in enumerate(sites,1):
        rows, cols = np.nonzero(mask)
        cells = cg.pack(mask)
        fillable = cells & reachable
        pending = cells & ~reachable & unknown
        x, y = int(cols.min()), int(rows.min())
        site = dict(index=index, area_m2=round(int(rows.size)*grid.scale**2,6), cells=int(rows.size),
                    window=[x,y,int(cols.max())+1-x,int(rows.max())+1-y],
                    fillable=fillable.bit_count(), unknown=pending.bit_count(),
                    exhausted=(cells & ~reachable & ~unknown).bit_count(),
                    highlight=cg.overlay(grid,cells,[248,252,255,224]))
        gap["sites"].append(site)
        local_masks.append(fillable)
    return local_masks


def _selected_maps(grid,solution,masks,unknown,precision):
    complete=solution["layers"][-1]
    missing=grid.inside&~complete
    source=[0,0]
    for e in solution["chosen"]:
        source[int(e.scenes[0].endswith("S"))]|=e.bits(masks)
    # A pending observation cannot make the contribution of known, eligible data unknown.
    fillable=missing & solution["reachable"]
    pending=unknown & missing & ~fillable
    areas=dict(existing=solution["selected_local"],added=complete&~solution["selected_local"],unknown=pending,
               gap=missing&~pending,nac=source[0]&~source[1],shadowcam=source[1]&~source[0],both=source[0]&source[1])
    if missing:
        areas.update(fillable=fillable,exhausted=missing&~pending&~fillable)
    if precision:
        areas.update(expected=complete,weak=precision.weak&missing&~unknown)
    layers={k:cg.overlay(grid,v,PALETTE[k]) for k,v in areas.items()}
    layers["counts"]=_count_map(grid,solution["chosen"],masks)
    gap = _gap(grid,missing)
    gap["known_gap_m2"] = _gap(grid,areas["gap"])["largest_gap_m2"]
    return layers,{k:grid.percent(v) for k,v in areas.items()},gap


def _brief(scene,row,hit,meta,size,roles):
    return dict(scene=scene,id=row["id"],instrument=row["instrument"],size=0 if hit["available"] else size,
                local=hit,roles=roles,product=row["product_id"],effective=meta,
                resolution=row.get("resolution_m"),observed_at=row.get("observed_at"))


def plan(service,tid,sid,body,progress=lambda **info:None, *, pair_maps=None):
    opts=options(body)
    task=service.store.get_task(tid)
    targets = None
    gap_ok = None
    if "target_version" in opts:
        from .production_targets import freeze, selection_inputs
        targets = freeze(service.store,tid,opts["target_version"])
        selection_inputs(opts,targets)
        limit = targets["settings"]["max_gap_m2"]
        if limit is not None:
            def gap_ok(bits):
                missing = grid.inside & ~bits
                return not missing or (limit > 0 and _gap(grid,missing)["largest_gap_m2"] <= limit)
    _,doc,selected=service.searches._record(tid,sid)
    region=ec.study(doc,task)
    grid=ec.active_grid(service.searches,tid,region)
    precision=Precision(grid,opts.get("precision")) if opts["mode"]=="precision" else None
    locked,excluded,anchors=(_ids(opts,k) for k in ("locked","excluded","anchors"))
    repair=None
    if "repair" in opts:
        from .selection_repair import apply
        repair,used=apply(service,tid,region,grid,opts["repair"],opts["mode"],progress)
        excluded.update(used)
        if any("+".join(sorted(s.split("+"))) in used for s in locked):
            raise ValidationError("锁定项已用于原成果，若需重新使用，请取消跳过原景或原像对")
    if (locked|anchors) & excluded or any("+" in s for s in anchors):
        raise ValidationError("锁定、桥接和排除条件冲突")
    progress(stage="整理整次检索中的观测")
    rows={}
    reasons=Counter()
    for row in sp.search_rows(service,tid,sid,opts["selected"]):
        s=sp.identity(row["product_id"])
        if len(rows)%256==0:
            progress()
        if not s or (s in excluded and s not in anchors) or s in rows or not _allowed(row,opts):
            continue
        item=sp.compact(row)
        if not item or item["flags"]:
            reasons["来源标记损坏或缺项"]+=1
            continue
        rows[s]=row
    if not rows:
        raise ValidationError("当前条件下没有可识别的候选影像，请放宽筛选条件")
    if not anchors<=set(rows):
        raise ValidationError("桥接或锚定影像不属于候选范围")
    fields=(opts["mask"],) if opts["mode"]=="single" or opts["mask"]=="mask" else ("mask",opts["mask"])
    records=ec.read(service.searches,tid,grid.key,masks=True,ids=rows,mask_fields=fields)
    progress(stage="核对本机已登记的同景影像、级别和文件完整性",total=len(rows))
    mode=opts["mode"]
    local_mode="joint" if anchors or opts["auto_bridge"] else mode
    hits=local.reconcile(service,tid,rows,records,local_mode,progress)
    existing={s for s in rows if hits[s]["available"]}
    sizes=_estimated_sizes(service,tid,sid,rows,hits,opts["variant"])
    from .selection_visibility import visibility
    shadows=visibility(service,tid,grid,region,rows) if opts["visibility"]!="ignore" else {}
    masks={}
    metadata={}
    unknown_scenes=set()
    quality={}
    for s,row in rows.items():
        record=records.get(s,{})
        info=metadata[s]=record.get("meta",{"status":"pending"})
        if not matches(row,opts.get("relation","all")):
            reasons["不符合成图轮廓关系，仍可参与外围连接"]+=1
            continue
        bits=record.get(opts["mask"])
        if bits is None:
            unknown_scenes.add(s)
            reasons["未分析或有效区待核验"]+=1
            continue
        if opts.get("min_scene_rate") is not None:
            if info.get("scene_rate") is None:
                unknown_scenes.add(s)
                reasons["整景有效成像率待核验"]+=1
                continue
            if info["scene_rate"]<opts["min_scene_rate"]:
                reasons["低于最低整景有效成像率"]+=1
                continue
        if not _availability(row,info,opts):
            reasons["未达到单景覆盖要求"]+=1
            continue
        if repair:
            bits&=grid.inside
        if not bits:
            reasons["核心区没有符合要求的像元"]+=1
            continue
        quality[s]=50*min(1,info.get("quality",0))+25*(info.get("texture",0)/100)+20/max(row.get("resolution_m") or 100,.5)+5*bool(info.get("native_check"))
        masks[s]=bits
    # 连接候选使用 rows，故即使在前述循环中没有成图贡献也不会丢弃。
    progress(stage="核对控制连接和未知区域")
    edges,evidence=bridges.measured_edges(service,tid,hits,opts.get("control"))
    unknown=_potential(grid,rows,unknown_scenes)
    candidates=[]
    if mode=="single":
        for s,bits in masks.items():
            accepted,note,unchecked=_obstruction([s],bits,shadows,opts["visibility"])
            unknown|=unchecked
            if accepted:
                candidates.append(Candidate((s,),quality[s],qualified=accepted,visibility=note))
    else:
        def uncertain(a,b):
            nonlocal unknown
            x,y=a["scene"],b["scene"]
            if x+"+"+y in excluded or y+"+"+x in excluded:
                return
            overlap=masks[x]&masks[y]
            if overlap:
                unknown|=overlap
                reasons["筛选所需几何、时间或光照参数待核验"]+=1

        def visit(a,b,score,angle,ratio):
            nonlocal unknown
            x,y=a["scene"],b["scene"]
            if x+"+"+y in excluded or y+"+"+x in excluded:
                return
            common=masks[x]&masks[y]
            if not common:
                reasons["两景有效区不相交"]+=1
                return
            if angle is None or not 0<angle<90 or ratio is None:
                reasons["缺少可用的观测方向或分辨率"]+=1
                unknown|=common
                return
            raw_common=common
            common,note,unchecked=_obstruction([x,y],common,shadows,opts["visibility"])
            unknown|=unchecked
            if not common:
                reasons["遮挡或通视待核验"]+=1
                return
            sigma=None
            if precision:
                common,sigma=precision.evaluate(a,b,common,angle)
                if not common:
                    return
            if tuple(sorted((x,y))) in edges:
                score+=3
            candidates.append(Candidate((x,y),score,angle,ratio,
                              common if common!=raw_common else None,sigma,note))
        filters=opts["filters"]
        data=dict(source="online",search_id=sid,selected=opts["selected"],filters=filters)
        sp.evaluate(service,tid,data,progress,visitor=visit,include=set(masks),masks=records,uncertain=uncertain)
        if precision:
            unknown|=precision.unknown
    if doc.get("truncated"):
        unknown=grid.inside
    remaining=opts.get("budget")
    if remaining is not None:
        remaining-=sum(sizes[k] or math.inf for k in anchors-existing)
        if remaining<0:
            raise ValidationError("锚定景的大小未知或已超出本次下载预算")
    plans=[]
    pixels={s:image_pixels(row) for s,row in rows.items()}
    ties=Counter(s for edge in edges for s in edge)
    for strategy in ("local",opts["compare"]):
        prefer_local=strategy=="local"
        progress(stage="比较本地优先与备选方案",qualified=len(candidates))
        result=solve(candidates,masks,existing,grid.inside,opts["target"],opts["repeat"],prefer_local=prefer_local,
                     locked=locked,poll=progress,budget=remaining,sizes=sizes,prepaid=anchors,gap_ok=gap_ok,strategy=strategy,pixels=pixels,ties=ties)
        chosen=result["scenes"]
        roles={s:["立体" if mode!="single" else "主覆盖" if s==chosen[0] else "补缺"] for s in chosen}
        analysis=bridges.propose(grid,rows,chosen,hits,edges,opts["rim_m"],locks=anchors,costs=sizes,poll=progress)
        control=set(anchors)
        if opts["auto_bridge"] and analysis["possibilities"]:
            for v in analysis["possibilities"]:
                possible=set(chosen)|control|{v["scene"]}
                if opts.get("budget") is None or sum(sizes[k] or math.inf for k in possible-existing)<=opts["budget"]:
                    control.add(v["scene"])
                    break
        for s in sorted(control):
            if s not in roles:
                roles[s]=[]
            roles[s].append("锚定" if s in anchors else "桥接")
        distinct=list(roles)
        missing=set(distinct)-existing
        layers,areas,gap=_selected_maps(grid,result,masks,unknown,precision)
        if mode != "single" and pair_maps is not None:
            # 按推荐时的实际合格像元生成单对预览，保留精度、遮挡和局部补测限制。
            pair_maps.setdefault("inside", grid.inside)
            for entry in result["chosen"]:
                if entry.key not in pair_maps:
                    pair_maps[entry.key] = zlib.compress(entry.bits(masks).to_bytes(grid.bytes, "little"), 1)
        descriptions=[dict(_brief(s,rows[s],hits[s],metadata[s],sizes[s],roles[s]),
                           exclusive=result["exclusive"].get(s,0)) for s in distinct]
        analysis["with_controls"]=bridges.topology(distinct,edges)
        analysis["source"]=evidence
        supporting=sum(metadata[k].get("native_check",False) for k in chosen)
        alternatives=substitutes(grid,result,candidates,masks,existing,sizes,control,opts.get("budget"),progress)
        reserve_items={}
        for entry in alternatives:
            for other in entry["alternatives"]:
                other["ids"]=[rows[s]["id"] for s in other["scenes"]]
                for s in other["scenes"]:
                    if s not in roles and s not in reserve_items:
                        reserve_items[s]=dict(_brief(s,rows[s],hits[s],metadata[s],sizes[s],["备用"]),exclusive=0.)
        sites=_gap_sites(grid,gap,result["layers"],result["reachable"],unknown)
        additions=supplements(grid,result,candidates,masks,existing,sizes,control,opts.get("budget"),progress,sites=sites)
        for other in additions:
            progress()
            other["ids"]=[rows[s]["id"] for s in other["scenes"]]
            other["highlight"]=cg.overlay(grid,other.pop("footprint"),[255,235,50,238])
        plans.append(dict(strategy=strategy,satisfied=result["satisfied"],
                          alternatives=alternatives,reserve_items=reserve_items,supplements=additions,workload=workload(pixels,distinct,result["chosen"]),
                          coverage=grid.percent(result["layers"][-1]),reachable=grid.percent(result["reachable"]),
                          local_potential=grid.percent(result["existing"]),
                          layers=layers,areas=areas,gap=gap,items=descriptions,groups=result["contributions"],
                          count=len(distinct),images=len(chosen),pairs=len(result["chosen"]) if mode!="single" else 0,
                          downloads=len(missing),bytes=sum(sizes[s] or 0 for s in missing),
                          unknown_sizes=sum(sizes[s] is None for s in missing),locally_checked=supporting,
                          bridges=analysis))
    grid_info=grid.description()
    label="启发式推荐，未证明全局最优。共同有效不保证密集匹配成功。"
    if repair:
        grid_info.update(repair=repair,study_area_m2=grid_info["area_m2"],area_m2=grid.n*grid.scale**2)
        where=" · "+repair["target"] if repair.get("target") else ""
        label=(f"局部补选{where}。{repair['original_pixels']:,} 个目标格映射到 {grid.n:,} 个等面积采样格，"
               "统计按补测采样格计算，细小缺口可能放大。全区筛选门槛仍按原研究区。实际补测能力需复算。"+label)
    return dict(options=opts,targets=targets,task_id=tid,search_id=sid,task_revision=task["revision"],grid=grid_info,region=region,
                same_region=cg.key(region)==cg.key(task.get("region")),records=len(rows),eligible=len(candidates),
                eligible_images=len(masks),unknown=len(unknown_scenes),existing=len(existing),
                rejected={s:hit["rejected"] for s,hit in hits.items() if hit["rejected"]},
                reasons=dict(reasons),plans=plans,precision=precision.summary() if precision else None,
                truncated=bool(doc.get("truncated")),rim_searched=doc["criteria"].get("rim_m",0),
                label=label)


class SmartSelection:
    def __init__(self,service):
        self.service=service
        self.lock=threading.Lock()
        self.active=None
        self.tickets={}
        self.saving=None
        from .pair_survey import CameraSurvey
        self.cameras=CameraSurvey(self)

    def status(self,tid,sid,stop=None):
        with self.lock:
            if not self.active or (self.active["task_id"],self.active["search_id"])!=(tid,sid):
                return {"running":False}
            if stop and stop==self.active["id"]:
                self.active["stopping"]=True
            return self.active.copy()

    def run(self,tid,sid,body):
        if isinstance(body,dict) and set(body)=={"stop"}:
            return self.status(tid,sid,body["stop"])
        with self.lock:
            if self.active:
                raise ConflictError("正在计算另一套选片方案，请稍后重试")
            self.active=dict(task_id=tid,search_id=sid,running=True,id=secrets.token_hex(16))
        def progress(**info):
            with self.lock:
                if self.active.get("stopping"):
                    raise ValidationError("已停止推荐，原有勾选和下载清单不变")
                self.active.update(info)
        try:
            pair_maps = {}
            result=plan(self.service,tid,sid,body,progress,pair_maps=pair_maps)
            progress()
            if self.service.store.get_task(tid)["revision"]!=result["task_revision"]:
                raise ConflictError("任务已变化，请重新计算推荐")
            token=secrets.token_hex(24)
            with self.lock:
                while len(self.tickets)>=4:
                    del self.tickets[next(iter(self.tickets))]
                self.tickets[token]=dict(result, _pair_maps=pair_maps)
            return {**result,"token":token}
        finally:
            with self.lock:
                self.active=None

    def pair_map(self,tid,sid,body):
        from .pair_coverage import COLORS
        if (not isinstance(body,dict) or set(body)!={"token","key"}
                or not all(isinstance(v,str) for v in body.values()) or "+" not in body["key"]):
            raise ValidationError("请选择推荐方案中的像对")
        with self.lock:
            result=self.tickets.get(body["token"])
            if not result or (result["task_id"],result["search_id"])!=(tid,sid):
                raise ConflictError("推荐已过期，请重新计算")
            maps=result["_pair_maps"]
            if body["key"] not in maps:
                raise ValidationError("该像对不在推荐方案中")
        import base64
        import numpy as np
        h,w=result["grid"]["height"],result["grid"]["width"]
        data=zlib.decompress(maps[body["key"]])
        gap=maps["inside"] & ~int.from_bytes(data,"little")
        def image(raw, key):
            mask=np.unpackbits(np.frombuffer(raw,"u1"),count=h*w,bitorder="little").reshape(h,w).astype(bool)
            pixels=np.zeros((h,w,4),"u1")
            pixels[mask]=COLORS[key]
            return base64.b64encode(cg.png(pixels)).decode()
        return {"dem":image(data,"dem"),"gap":image(gap.to_bytes(len(data),"little"),"gap")}

    def saving_status(self,tid,sid,body=None):
        if body is not None and (not isinstance(body,dict) or set(body)!={"stop"} or not isinstance(body["stop"],str)):
            raise ValidationError("请指定要停止保存的方案")
        with self.lock:
            job=self.saving
            if not job or (job["task_id"],job["search_id"])!=(tid,sid):
                return {"running":False}
            if body is not None:
                if job["token"]!=body["stop"]:
                    raise ConflictError("当前保存的方案已变化")
                if not job["committing"]:
                    job["stopping"]=True
            return job.copy()

    def apply(self,tid,sid,body):
        from .selection_apply import apply
        from .selection_alternatives import with_backups
        if (not isinstance(body,dict) or set(body)-{"token","strategy","backups"}
                or not isinstance(body.get("token"),str) or not isinstance(body.get("strategy"),str)):
            raise ValidationError("请选择一套已计算的推荐方案")
        with self.lock:
            result=self.tickets.get(body["token"])
            if not result or (result["task_id"],result["search_id"])!=(tid,sid):
                raise ConflictError("推荐已过期，请重新计算")
        strategy=next((p for p in result["plans"] if p["strategy"]==body["strategy"]),None)
        if not strategy or not strategy["items"]:
            raise ValidationError("该方案没有可应用的推荐影像")
        chosen=with_backups(strategy,body.get("backups",[]),result["options"].get("budget"))
        with self.lock:
            if self.saving:
                raise ConflictError("已有方案正在保存，请稍后重试")
            if self.tickets.get(body["token"]) is not result:
                raise ConflictError("推荐已过期，请重新计算")
            self.saving=dict(task_id=tid,search_id=sid,token=body["token"],running=True,
                             completed=0,total=None,scene=None,committing=False,stopping=False)

        def progress(**values):
            # 停止和提交在同一把锁下决定，提交开始后不再接受取消。
            with self.lock:
                if self.saving["stopping"]:
                    raise ConflictError("已停止保存。原清单和勾选未变，可再次点击保存。")
                self.saving.update(values)
        try:
            out=apply(self.service,tid,sid,result,chosen,progress=progress)
            with self.lock:
                self.tickets.pop(body["token"],None)
            return out
        finally:
            with self.lock:
                self.saving=None
