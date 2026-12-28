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
    if not isinstance(body,dict) or set(body)-{"mode","target","repeat","variant","mask","selected","filters","explicit_filters",
            "locked","excluded","anchors","rim_m","budget","precision","min_effective","min_scene_rate","min_coverage","max_resolution",
            "min_light","max_light","visibility","max_emission","q","relation","auto_bridge","target_version","compare","control","repair",
            "batch_settings","partition_scope"}:
        raise ValidationError("智能选片参数无效")
    data={"mode":"single","target":100,"repeat":1,"mask":"mask","variant":"raw","selected":False,
          "compare":"fewest","visibility":"available","auto_bridge":False,"rim_m":0,"filters":{},**body}
    # 仅随方案保存，实际执行仍需用户发起，并由 verification 单独核对批大小。
    if "batch_settings" in data:
        batch=data["batch_settings"]
        if (not isinstance(batch,dict) or set(batch)!={"policy","size","rounds"}
                or batch["policy"] not in ("quick","refine")
                or type(batch["size"]) is not int or batch["size"] not in (4,8,12)
                or type(batch["rounds"]) is not int or batch["rounds"] not in (1,3,6)):
            raise ValidationError("请核对分批核验方式、每批景数和本轮批数上限")
        data["batch_settings"]=batch.copy()
    if "partition_scope" in data:
        from .production_scope import validate
        data["partition_scope"]=validate(data["partition_scope"])
        if "repair" in data:
            raise ValidationError("补测和分区选片请分别进行")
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
        if not isinstance(data["filters"],dict) or type(data.get("explicit_filters",False)) is not bool:
            raise ValidationError("立体筛选条件无效")
        # 旧请求沿用推荐值。新版表单已显式给出所有生效的条件，留空即不限。
        if not data.get("explicit_filters"):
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


def _companion_size(files,main,stem,*,label_only):
    """Follow the product page's same-directory XML/LBL choice, never charge both."""
    linked=main is not None and "label_id" in main
    if linked and not main["label_id"]:
        return None
    if main is None and not label_only:
        return None
    for extension in ((".XML",) if label_only else (".XML",".LBL")):
        labels=[f for f in files if f["role"]=="label" and f.get("bytes") and
                f.get("filename","").upper()==stem+extension]
        if linked:
            labels=[f for f in labels if f["id"]==main["label_id"]]
        elif main is not None:
            # Older HEAD results predate label_id. A filename alone does not
            # establish that two files from different archives are companions.
            base=main.get("resolved_url","").rsplit(".",1)[0].lower()
            labels=[f for f in labels if base and f.get("resolved_url","").rsplit(".",1)[0].lower()==base]
        if labels:
            return labels[0]["bytes"] if len(labels)==1 else None
    return None


def _estimated_sizes(service,tid,sid,rows,hits,variant):
    from .archive_files import MAX_LABEL
    requested=[row["id"] for s,row in rows.items() if not hits[s]["available"]]
    known=service.downloads.cached_sizes(tid,sid,requested,include_labels=True) if requested else {}
    costs={}
    for s,row in rows.items():
        hit=hits[s]
        if hit["available"]:
            costs[s]=0
            continue
        label_only=hit["state"]=="label"
        role="calibrated" if label_only else variant
        stem=s+("E" if role=="raw" else "C")
        files=known.get(row["id"],[])
        mains=[f for f in files if f["role"]==role and f["filename"].rsplit(".",1)[0].upper()==stem]
        main=next((f for f in mains if f["bytes"]),mains[0] if mains else None)
        label=_companion_size(files,main,stem,label_only=label_only)
        if label_only:
            # Never charge for an already registered cube. Reserve the parser's
            # upper bound if its companion has not yet been sized.
            costs[s]=label or MAX_LABEL
            hit["reason"]+=" · "+("按已查 XML 大小估算" if label else "XML 大小未知，预算暂预留 4 MiB")
            continue
        image=(main and main["bytes"]) or row.get("size_estimates",{}).get(role)
        # Unknown companions do not turn SER estimates into verified totals.
        # The final manifest budget always checks every file before download.
        if main is None or "label_id" not in main or main["label_id"]:
            hit["label_bytes"]=label
        costs[s]=image+label if image is not None and label is not None else image
    return costs


def _count_map(grid,chosen,masks,disjoint=False,poll=lambda:None):
    import numpy as np
    import base64
    counts=np.zeros((grid.h,grid.w),"u4")
    if disjoint:
        from .selection_solver import union
        counts_by_level=union(chosen,masks,4,disjoint=True,poll=poll)
    else:
        counts_by_level=planes(chosen,masks)
    for bits in counts_by_level:
        counts+=grid.expand(bits)
    pixels=np.zeros((*counts.shape,4),"u1")
    for level,color in enumerate(([64,177,242,160],[46,206,153,175],[255,202,75,180],[219,132,251,196]),1):
        pixels[counts>=level]=color
    return base64.b64encode(cg.png(pixels)).decode()


def _potential(grid,outlines,unknown,progress,*,rank):
    """投影一次，同时用于标注未知范围和安排核验顺序。"""
    import shapely as sh
    import numpy as np
    projected={}
    for i,s in enumerate(sorted(unknown)):
        if i%64==0:
            progress(stage="核对待分析影像足迹")
        try:
            if outlines[s]:
                projected[s]=sp.projected(outlines[s],grid.forward)
        except (ValueError,TypeError,sh.errors.GEOSException):
            pass
        if not rank and s not in projected:
            return grid.inside,projected
    if len(projected)!=len(unknown):
        # 没有可靠足迹的景可能落在任何位置，不能把未知区域标为已知缺口。
        return grid.inside,projected
    if not projected:
        return 0,{}
    poly=sh.union_all(list(projected.values()))
    sh.prepare(poly)
    mask=np.zeros(grid.w*grid.h,bool)
    mask[grid.indices]=sh.intersects_xy(poly,grid.x,grid.y)
    return cg.pack(mask),projected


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


def _selected_maps(grid,solution,masks,unknown,precision,poll=lambda:None):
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
    layers["counts"]=_count_map(grid,solution["chosen"],masks,solution.get("disjoint"),poll)
    gap = _gap(grid,missing)
    gap["known_gap_m2"] = _gap(grid,areas["gap"])["largest_gap_m2"]
    return layers,{k:grid.percent(v) for k,v in areas.items()},gap


def _brief(scene,row,hit,meta,size,roles):
    return dict(scene=scene,id=row["id"],instrument=row["instrument"],size=0 if hit["available"] else size,
                local=hit,roles=roles,product=row["product_id"],effective=meta,
                resolution=row.get("resolution_m"),observed_at=row.get("observed_at"))


def plan(service,tid,sid,body,progress=lambda **info:None, *, pair_maps=None, verification=None, geometry=None,digest_cache=None):
    from .online_search import canonical_selection, check_selection
    expected_key = None
    if isinstance(body,dict) and "selection_key" in body:
        body = body.copy()
        expected_key = body.pop("selection_key")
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
    selection_key = fingerprint(sorted(canonical_selection(doc,selected)))
    if expected_key is not None and expected_key != selection_key:
        raise ConflictError("检索勾选已变化，请核对候选范围并重新初筛")
    row_filters=opts
    if opts.get("q"):
        from .online_search import result_text
        row_filters=opts | {"q":result_text(doc,opts["q"])}
    region=ec.study(doc,task)
    grid=ec.active_grid(service.searches,tid,region)
    scope=opts.get("partition_scope")
    if scope:
        from .selection_scope import restrict, relation, clip_records
        grid,partition,tiles=restrict(grid,scope)
    precision=Precision(grid,opts.get("precision")) if opts["mode"]=="precision" else None
    locked,excluded,anchors=(_ids(opts,k) for k in ("locked","excluded","anchors"))
    repair=population=None
    if "repair" in opts:
        from .selection_repair import apply
        repair,used,population=apply(service,tid,region,grid,opts["repair"],opts["mode"],progress)
        excluded.update(used)
        if any("+".join(sorted(s.split("+"))) in used for s in locked):
            raise ValidationError("锁定项已用于原成果，若需重新使用，请取消跳过原景或原像对")
    if (locked|anchors) & excluded or any("+" in s for s in anchors):
        raise ValidationError("锁定、桥接和排除条件冲突")
    progress(stage="整理整次检索中的观测")
    rows={}
    observations={}
    outlines={}
    reasons=Counter()
    source_counts=Counter()
    source_issues=[]
    read=0
    # 直接使用上面读出的勾选，不能在准备几何期间改用另一批影像。
    source = service.searches._selected(doc,selected) if opts["selected"] else sp.search_rows(service,tid,sid,False)
    for read,row in enumerate(source,1):
        s=sp.identity(row["product_id"])
        if len(rows)%256==0:
            progress()
        if not s:
            source_counts["无法识别编号"]+=1
            continue
        if s in excluded and s not in anchors:
            source_counts["已排除"]+=1
            continue
        if s in rows:
            source_counts["重复观测"]+=1
            continue
        if not _allowed(row,row_filters):
            source_counts["不符合选片筛选条件"]+=1
            continue
        item=sp.compact(row)
        if not item or item["flags"]:
            source_counts["数据源标记异常"]+=1
            reasons["数据源标记异常"]+=1
            if item and read<=2:
                source_issues.append(sp.source_issue(item))
            continue
        if scope:
            row=dict(row,region_relation=relation(grid,item["footprint"]))
        rows[s]=row
        if opts["mode"]!="single":
            observations[s]=item
        outlines[s]=item["footprint"]
    if read>2:
        source_issues.clear()
    if not rows:
        if source_issues:
            raise ValidationError("。".join(source_issues)+"。请补选其他影像。")
        raise ValidationError("当前条件下没有可识别的候选影像，请放宽筛选条件")
    if not anchors<=set(rows):
        raise ValidationError("桥接或锚定影像不属于候选范围")
    fields=("mask",opts["mask"]) if opts["mask"]!="mask" and (scope or opts["mode"]!="single") else (opts["mask"],)
    from .selection_quality import Evidence,local_lighting
    ranking=(Evidence(grid,len(rows)) if opts["compare"]=="quality" or
             len({row["instrument"] for row in rows.values()})>1 else None)
    records=ec.read(service.searches,tid,grid.key,masks=True,ids=rows,mask_fields=fields,quality=ranking)
    if scope:
        clip_records(service.searches,tid,grid,partition,tiles,records,opts["mask"],progress,ranking)
    progress(stage="核对本机已登记的同景影像、级别和文件完整性",total=len(rows))
    mode=opts["mode"]
    local_mode="joint" if anchors or opts["auto_bridge"] else mode
    hits=local.reconcile(service,tid,rows,records,local_mode,progress,digest_cache=digest_cache)
    existing={s for s in rows if hits[s]["available"]}
    sizes=_estimated_sizes(service,tid,sid,rows,hits,opts["variant"])
    from .selection_visibility import visibility
    shadows=visibility(service,tid,grid,region,rows) if opts["visibility"]!="ignore" else {}
    masks={}
    metadata={}
    unknown_scenes=set()
    evidence_counts=Counter()
    quality={}
    for s,row in rows.items():
        record=records.get(s,{})
        info=metadata[s]=record.get("meta",{"status":"pending"})
        if not matches(row,opts.get("relation","all")):
            evidence_counts["peripheral"]+=1
            reasons["不符合成图轮廓关系，仍可参与外围连接"]+=1
            continue
        bits=record.get(opts["mask"])
        if bits is None:
            unknown_scenes.add(s)
            evidence_counts["missing_mask"]+=1
            reasons["未分析或有效区待核验"]+=1
            continue
        if opts.get("min_scene_rate") is not None:
            if info.get("scene_rate") is None:
                unknown_scenes.add(s)
                evidence_counts["missing_rate"]+=1
                reasons["整景有效成像率待核验"]+=1
                continue
            if info["scene_rate"]<opts["min_scene_rate"]:
                evidence_counts["known"]+=1
                reasons["低于最低整景有效成像率"]+=1
                continue
        evidence_counts["known"]+=1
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
    if ranking is not None:
        local_lighting(service,ranking,records,masks,progress)
    # 连接候选使用 rows，故即使在前述循环中没有成图贡献也不会丢弃。
    progress(stage="核对控制连接和未知区域")
    edges,evidence=bridges.measured_edges(service,tid,hits,opts.get("control"))
    unknown,projected=_potential(grid,outlines,unknown_scenes,progress,rank=verification is not None)
    candidates=[]
    forecast=None
    if verification is not None and unknown_scenes:
        from .selection_verify import Forecast
        forecast=Forecast(grid,rows,unknown_scenes,masks,existing,metadata,opts,excluded,progress,projected,sizes)
    reused=False
    exclusion=None
    if mode=="single":
        for s,bits in masks.items():
            accepted,note,unchecked=_obstruction([s],bits,shadows,opts["visibility"])
            unknown|=unchecked
            if accepted:
                candidates.append(Candidate((s,),quality[s],qualified=accepted,visibility=note))
            elif unchecked or opts["visibility"]=="required":
                reasons["遮挡或通视待核验"]+=1
    else:
        def uncertain(a,b):
            nonlocal unknown
            x,y=a["scene"],b["scene"]
            if x not in masks or y not in masks:
                return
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
        include=set(masks)
        if forecast:
            include.update(forecast.pending)
        from .selection_verify import PairGeometry
        reused,exclusion=(geometry or PairGeometry()).evaluate(service,tid,data,region,observations,include,
                                                              records,progress,visit,uncertain,forecast,subset=grid if scope else None)
        # 两景异源时，无需等有效区齐备就能解释为什么无法组对。
        if len(observations)==2 and len({item["sensor"] for item in observations.values()})==2:
            exclusion={"key":"different_sensors"}
        elif len(masks)!=2:
            exclusion=None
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
    covered=0
    pixels={s:image_pixels(row) for s,row in rows.items()}
    ties=Counter(s for edge in edges for s in edge)
    bridge_sets={}
    geometries=None
    def analyze(main):
        nonlocal geometries
        # Cache only within this AOI, camera version and selection request.
        key=frozenset(main)
        if key not in bridge_sets:
            automatic=opts["auto_bridge"]
            count=len(key|anchors) if automatic else len(key)
            if geometries is None and count>1 and (automatic or count<len(rows)):
                progress(stage="核对控制网与外围桥接足迹")
                geometries=bridges.footprints(grid,outlines.items(),projected,progress)
            report=bridges.propose(grid,rows,key,hits,edges,opts["rim_m"],locks=anchors,costs=sizes,
                                   poll=progress,geometries=geometries,automatic=automatic)
            if automatic:
                from .control_graph import MAX_IMAGES
                # Each stereo batch must fit one main pair and all controls.
                slots=MAX_IMAGES-(len(key|anchors) if mode=="single" else len(anchors)+min(len(key-anchors),2))
                report.update(bridges.connect(report,key,anchors,existing,sizes,opts.get("budget"),
                                              poll=progress,capacity=max(0,slots)))
            report.pop("direct",None)
            report.pop("measured_pairs",None)
            bridge_sets[key]=report
        return bridge_sets[key]

    for strategy in ("local",opts["compare"]):
        prefer_local=strategy=="local"
        progress(stage="比较本地优先与备选方案",qualified=len(candidates))
        exchange={}
        def refine_network(primary,forced,evaluate):
            from .selection_connect import refine
            progress(stage="比较成图覆盖、实测连接和桥接成本")
            updated,changes=refine(primary,forced,evaluate,analyze=analyze,candidates=candidates,
                                   masks=masks,anchors=anchors,local=existing,edges=edges,sizes=sizes,
                                   budget=opts.get("budget"),strategy=strategy,scene_count=len(rows),poll=progress)
            exchange.update(changes)
            return updated
        result=solve(candidates,masks,existing,grid.inside,opts["target"],opts["repeat"],prefer_local=prefer_local,
                     locked=locked,poll=progress,budget=remaining,sizes=sizes,prepaid=anchors,gap_ok=gap_ok,strategy=strategy,pixels=pixels,ties=ties,
                     repair_population=population,disjoint=opts.get("repeat_basis")=="disjoint",ranking=ranking,
                     refine_network=refine_network if opts["auto_bridge"] else None)
        chosen=result["scenes"]
        if prefer_local or strategy=="quality":
            covered=result["layers"][-1]
            verified_choices=result["chosen"]
        roles={s:["立体" if mode!="single" else "主覆盖" if s==chosen[0] else "补缺"] for s in chosen}
        analysis=analyze(chosen).copy()
        control=set(anchors)
        if opts["auto_bridge"]:
            if exchange:
                analysis["exchange"]=exchange
            control.update(analysis["recommended"])
        for s in sorted(control):
            if s not in roles:
                roles[s]=[]
            roles[s].append("锚定" if s in anchors else "桥接")
        distinct=list(roles)
        missing=set(distinct)-existing
        layers,areas,gap=_selected_maps(grid,result,masks,unknown,precision,progress)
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
                          progress_coverage=round(sum(v.bit_count() for v in result["layers"])*100/(opts["repeat"]*grid.n),6),
                          alternatives=alternatives,reserve_items=reserve_items,supplements=additions,workload=workload(pixels,distinct,result["chosen"]),
                          coverage=grid.percent(result["layers"][-1]),reachable=grid.percent(result["reachable"]),
                          local_potential=grid.percent(result["existing"]),
                          layers=layers,areas=areas,gap=gap,items=descriptions,groups=result["contributions"],
                          count=len(distinct),images=len(chosen),pairs=len(result["chosen"]) if mode!="single" else 0,
                          downloads=len(missing),bytes=sum(sizes[s] or 0 for s in missing),
                          unknown_sizes=sum(sizes[s] is None for s in missing),locally_checked=supporting,
                          bridges=analysis))
        if population is not None:
            plans[-1]["repair_outlook"]=population.forecast(result,unknown,grid.inside)
        if change:=result.get("exchange"):
            plans[-1]["exchange"]=dict(change,coverage=[100*change[k]/grid.n for k in ("before","after")])
    # 已核验的候选不进入 forecast。单独识别「全部组合都超预算」，
    # 否则用户只看到有合格像对，却被引导去调低覆盖目标。
    budget_blocked=bool(remaining is not None and candidates and not any(p["count"] for p in plans)
                        and all(sum(sizes.get(s) or math.inf for s in entry.scenes
                                    if s not in existing and s not in anchors)>remaining for entry in candidates))
    if forecast:
        verification.update(forecast.batch(covered,chosen=verified_choices,refine=opts["compare"]=="quality" and plans[-1]["satisfied"]),
                            selection=selected if opts["selected"] else None,
                            unscheduled=len(forecast.pending-forecast.best.keys()-forecast.over_budget),
                            count=len(forecast.best),outside=forecast.outside,unlocated=forecast.unlocated,
                            over_budget=len(forecast.over_budget-forecast.best.keys()),
                            retry=len(forecast.retry.intersection(forecast.best)))
    grid_info=grid.description()
    label="按现有数据推荐，可能还有更优组合。"
    if mode!="single":
        label+="实际成图范围还要用密集匹配结果确认。"
    if scope:
        grid_info.update(partition_ids=scope["tile_ids"],study_area_m2=partition.grid.area.area)
        label=f"仅统计所选 {len(tiles)} 个核心块的并集，扣除孔洞，不含外扩。分块缓存的信号和纹理仅在选区内估算。"+label
    if repair:
        grid_info.update(repair=repair,study_area_m2=grid_info["area_m2"],area_m2=grid.n*grid.scale**2)
        where=" · "+repair["target"] if repair.get("target") else ""
        label=(f"局部补选{where}。{repair['original_pixels']:,} 个目标格映射到 {grid.n:,} 个等面积采样格，"
               "统计按补测采样格计算，细小缺口可能放大。全区筛选门槛仍按原研究区。实际补测能力需复算。"+label)
    with service.searches.connection() as db:
        check_selection(db,tid,doc,selection_key)
    return dict(options=opts,targets=targets,task_id=tid,search_id=sid,selection_key=selection_key,
                task_revision=task["revision"],grid=grid_info,region=region,
                same_region=cg.key(region)==cg.key(task.get("region")),records=len(rows),eligible=len(candidates),
                geometry_reused=reused,evidence=dict(evidence_counts),source_exclusions=dict(source_counts),
                **({"budget_blocked":True} if budget_blocked else {}),
                **({"source_issues":source_issues} if source_issues else {}),
                **({"exclusion":exclusion} if exclusion and not candidates else {}),
                eligible_images=len(masks),unknown=len(unknown_scenes),existing=len(existing),
                rejected={s:hit["rejected"] for s,hit in hits.items() if hit["rejected"]},
                reasons=dict(reasons),plans=plans,precision=precision.summary() if precision else None,
                truncated=bool(doc.get("truncated")),rim_searched=doc["criteria"].get("rim_m",0),
                label=label)


def combination_plan(service, tid, sid, body, progress):
    """只冻结用户在联合预览中选定的边，不经推荐求解器补景或删对。"""
    from .pair_coverage import measure
    from .selection_solver import exposure, required_cells, union

    if (set(body)-{"combination","variant","target"} or not isinstance(body.get("combination"),dict)
            or body.get("variant") not in ("raw", "calibrated")):
        raise ValidationError("请核对手动组合和产品级别")
    request = body["combination"]
    review, outlines = service.pairs.preview(tid, request, search_id=sid)
    task = service.store.get_task(tid)
    if not task.get("region") or not review.get("region") or cg.key(review["region"]) != cg.key(task["region"]):
        raise ConflictError("请先保存与像对检索一致的研究区，并重新筛选")
    grid, scenes, records, masks, chosen, pending, contributions, bits = measure(
        service, tid, review, request["indices"], request["mask"], outlines)
    target = body.get("target", 100)
    required = required_cells(grid.n, target)
    _, doc, _ = service.searches._record(tid, sid)
    ids = {v["id"] for v in scenes.values()}
    rows = {sp.identity(r["product_id"]): r for r in service.searches._selected(doc, ids) if r["id"] in ids}
    if any(rows.get(s, {}).get("id") != v["id"] for s, v in scenes.items()):
        raise ConflictError("组合内的影像已变化，请重新筛选像对")
    progress(stage="核对组合内的本地影像", total=len(scenes))
    hits = local.reconcile(service, tid, rows, records, "stereo", progress)
    sizes = _estimated_sizes(service, tid, sid, rows, hits, body["variant"])
    items = [_brief(s, rows[s], hits[s], records.get(s, {}).get("meta", {"status":"pending"}),
                    sizes[s], ["立体"]) for s in scenes]
    missing = [item for item in items if not item["local"]["available"]]
    existing = union([c for c in chosen if all(hits[s]["available"] for s in c.scenes)], masks, 1)[0]
    layers, areas, gap = _selected_maps(grid, dict(chosen=chosen, layers=[bits["dem"]],
        reachable=bits["dem"], selected_local=existing), masks, bits["unknown"], None)
    uses = Counter(exposure(s) for c in chosen for s in c.scenes)
    groups = [dict(report, key=c.key, scenes=list(c.scenes), angle=c.angle, ratio=c.ratio,
                   quality=c.quality, locked=True, shared=[s for s in c.scenes if uses[exposure(s)]>1])
              for c, report in zip(chosen, contributions)]
    coverage = grid.percent(bits["dem"])
    opts = options(dict(mode="stereo", variant=body["variant"], mask=request["mask"], target=target,
                        filters=review["filters"], explicit_filters=True,
                        locked=[c.key for c in chosen], visibility="ignore"))
    strategy = dict(strategy="manual", groups=groups, items=items, count=len(items),
                    layers=layers, areas=areas, gap=gap, bridges={}, coverage=coverage,
                    satisfied=bits["dem"].bit_count()>=required, reachable=coverage, local_potential=grid.percent(existing),
                    downloads=len(missing), bytes=sum(i["size"] or 0 for i in missing),
                    unknown_sizes=sum(i["size"] is None for i in missing),
                    locally_checked=sum(bool(i["effective"].get("native_check")) for i in items))
    return dict(options=opts, task_id=tid, search_id=sid, task_revision=review["revision"],
                grid=grid.description(), region=review["region"], unknown=len(pending),
                truncated=bool(doc.get("truncated")), precision=None, reasons={}, plans=[strategy],
                label="手动组合。仅统计预览中有证据的共同覆盖，未核验遮挡和实际匹配。")


class SmartSelection:
    def __init__(self,service):
        self.service=service
        self.lock=threading.Lock()
        self.active=None
        self.tickets={}
        from .selection_verify import PairGeometry
        self.geometry=PairGeometry()
        self.digest_scope=None
        self.digests={}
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
            pair_maps,verification = {},{}
            if isinstance(body,dict) and "combination" in body:
                result=combination_plan(self.service,tid,sid,body,progress)
            else:
                if self.digest_scope!=(tid,sid):
                    self.digests.clear()
                    self.digest_scope=(tid,sid)
                result=plan(self.service,tid,sid,body,progress,pair_maps=pair_maps,verification=verification,
                            geometry=self.geometry,digest_cache=self.digests)
                if verification:
                    result["verification"]={k:verification[k] for k in ("count","outside","unlocated","retry","retry_only","over_budget","unscheduled")}
                    result["verification"]["batch"]=len(verification["ids"])
            progress()
            if self.service.store.get_task(tid)["revision"]!=result["task_revision"]:
                raise ConflictError("任务已变化，请重新计算推荐")
            token=secrets.token_hex(24)
            with self.lock:
                while len(self.tickets)>=4:
                    del self.tickets[next(iter(self.tickets))]
                self.tickets[token]=dict(result, _pair_maps=pair_maps, _verification=verification)
            return {**result,"token":token}
        finally:
            with self.lock:
                self.active=None

    def verification(self,tid,sid,token,grid_key,selected,limit,*,include_scope=False):
        from .selection_verify import MAX_BATCH
        if not isinstance(token,str) or type(limit) is not int or not 2<=limit<=MAX_BATCH:
            raise ValidationError("请从当前选片结果选择核验批量")
        with self.lock:
            data=self.tickets.get(token)
            check=data and data.get("_verification")
        if (not check or not data["same_region"] or data["task_id"]!=tid or data["search_id"]!=sid
                or self.service.store.get_task(tid)["revision"]!=data["task_revision"]
                or grid_key!=data["grid"]["key"]
                or check["selection"] is not None and check["selection"]!=selected):
            raise ConflictError("选片范围或条件已变更，请重新初筛")
        if not check["ids"]:
            raise ValidationError("当前条件下没有可继续核验的候选")
        # 核验上限只能落在完整像对之后，避免末尾一景单独读取。
        end=max(n for n in check["ends"] if n<=limit)
        result=(check["ids"][:end],data["options"]["mask"],data["options"].get("min_scene_rate") is not None)
        return (*result,data["options"].get("partition_scope")) if include_scope else result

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
        from .selection_apply import apply, retry_manifests
        from .selection_alternatives import with_backups
        retry=isinstance(body,dict) and set(body)=={"token","retry"} and isinstance(body["token"],str)
        if (not retry and (not isinstance(body,dict) or set(body)-{"token","strategy","backups","batch_settings","isolate"}
                or type(body.get("isolate",False)) is not bool
                or not isinstance(body.get("token"),str) or not isinstance(body.get("strategy"),str))):
            raise ValidationError("请选择一套已计算的推荐方案")
        if not retry:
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
            if not retry and self.tickets.get(body["token"]) is not result:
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
            if retry:
                return retry_manifests(self.service,tid,sid,body["retry"],progress)
            proposal=result
            if "batch_settings" in body:
                batch=options({"batch_settings":body["batch_settings"]})["batch_settings"]
                previous=result["options"].get("batch_settings")
                if strategy["strategy"]=="manual" or previous and previous["policy"]!=batch["policy"]:
                    raise ValidationError("核验方式已变更，请重新计算方案")
                proposal=dict(result,options=dict(result["options"],batch_settings=batch))
            out=apply(self.service,tid,sid,proposal,chosen,progress=progress,isolate=body.get("isolate",False))
            with self.lock:
                self.tickets.pop(body["token"],None)
            return out
        finally:
            with self.lock:
                self.saving=None
