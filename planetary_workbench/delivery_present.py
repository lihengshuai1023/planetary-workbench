"""One rendering model for the desktop, printable report, offline HTML and CSV."""
import csv
import html
import math
import json
import re
from datetime import datetime

from .result_report import (STATS,KINDS,comparison_only,height_evidence,height_decision,height_peak,height_tendency,
                            checked_height,height_count_conflict,height_reference_issue)

MODES={"dem":"立体重建","stereo_dom":"立体与正射","dom":"正射镶嵌","mosaic":"镶嵌",
       "ortho":"参考 DEM 正射","geometry":"球面校正","terrain_fusion":"多像对 DEM 融合",
       "height_check":"高程检验","final_ortho":"最终地形正射","dom_fusion":"DOM 融合"}
EVIDENCE={"tuning":"调参验证","reused":"重复使用检查组","correlated":"相关检核","dependent":"相关性未排除",
          "held_out":"留出组检核","not_evaluated":"未检验","external_samples":"用户声明独立的外部点样本"}
GROUPS={"stereo":"纯立体","interpolation":"插值补缺","lola":"LOLA 补缺","mixed":"混合支撑",
        "reviewed":"人工采纳","reviewed_interpolation":"采纳和插值","reviewed_lola":"采纳和 LOLA","reviewed_mixed":"采纳和混合补缺",
        "steep":"陡坡","gentle":"缓坡","unknown_slope":"坡度未知","sunward":"向阳","nightward":"背阳",
        "unknown_solar":"光照未知"}
STATUS={"succeeded":"已完成","partial":"部分完成","failed":"未完成","cancelled":"已取消",
        "interrupted":"已中断","paused":"已暂停"}
UNITS={"display":"显示值","radiance":"辐亮度","iof":"I/F","m":"m","unknown":"单位未知",
       "declared_ortho":"已声明正射值","relative":"相对值"}
NA="—"
SEAM_GROUPS=dict(initial="原接缝",final="现接缝",retained="保留",removed="消失",added="新增",union="并集",interior="均无接缝")
SEAM_STAGES=("coarse","refined","mixed")


def fmt(v,digits=2):
    if v is None:
        return NA
    if type(v)==int:
        return f"{v:,}"
    if type(v)==float and math.isfinite(v):
        return f"{v:,.{digits}f}".rstrip("0").rstrip(".") if digits else f"{v:,.0f}"
    return str(v)


def pct(v):
    return fmt(v)+"%" if v is not None else "未记录"


def state(v):
    return "满足" if v is True else "未满足" if v is False else "未评定"


def height_label(run,status):
    if comparison_only(run,status):
        return "仅作高程对照 · 无有效样本" if status=="not_evaluated" else "仅作高程对照"
    return EVIDENCE.get(status,"未检验")


def group_valid(report,group):
    # Subsets come from the first layer. When it has no successful samples,
    # none of its subgroups can contain one. Older records may lack counts.
    primary=next(iter(report.get("layers") or ()),{})
    if any(type(v) is int and v==0 for v in (primary.get("valid"),group.get("count"))):
        return 0
    count=group.get("valid")
    if type(count) is int and count>=0:
        return count
    return (group.get("stats") or {}).get("n")


def boundary_note(layer):
    mask=layer.get("mask_edge")
    reasons=layer.get("reasons")
    if not isinstance(reasons,dict):
        return ""
    if not isinstance(mask,dict):
        if reasons.get("missing_cell") or reasons.get("missing_neighbour"):
            return "旧记录未区分区内缺测和边界裁切。"
        return ""
    centre,near=mask.get("centre"),mask.get("neighbour")
    edge,count,valid=reasons.get("edge"),layer.get("count"),layer.get("valid")
    if not all(type(x) is int and x>=0 for x in (centre,near,edge,count,valid)) or not 0<centre+near<=edge<=count-valid:
        return ""
    parts=[]
    if centre:
        parts.append(f"所在格中心在区外 {centre} 点")
    if near:
        parts.append(f"插值邻格超出研究区 {near} 点")
    return "边界项中，"+"，".join(parts)+"。这些点计入候选数，无法取值。"


def sampling_label(validation):
    source=validation.get("sampling_source")
    value=validation.get("diameter_m")
    if source=="conflict":
        return "取样记录不一致"
    if source=="unknown" or type(value) not in (int,float) or not 0<=value<=200:
        return "取样未核实"
    label="中心取样" if value==0 else f"直径 {value:g} m"
    return label+("（据冻结方案）" if source=="snapshot" else "")


def orbit_count(value,points):
    if type(points) is int and points==0:
        return 0
    if type(value) is int and value>0 and (type(points) is not int or value<=points):
        return value
    return "未知"


def primary_data(doc):
    a=doc["primary"]
    run=doc["executions"][0]
    step=next(x for x in run["history"] if x["id"]==a["step"])
    return a,run,step["results"]


def _cell_share(rate,valid,area):
    """Preserve the difference between sparse and empty, or nearly full and full."""
    label=pct(rate)
    if type(valid) is int and type(area) is int and 0<valid<area:
        if label=="0%" and valid*10000<area:
            return "<0.01%"
        if label=="100%" and (area-valid)*10000<area:
            return ">99.99%"
    return label


def _checked_dem(doc,layer):
    """Identify the sampled product from frozen linkage and its file digest only."""
    unknown=("被检 DEM","来源待核对")
    primary=doc["primary"]
    run,*others=doc["executions"]
    link=run.get("upstream") or {}
    options=run.get("parameters") or {}
    step=options.get("step_id")
    rid=link.get("id")
    if (primary.get("kind")!="height_check" or primary.get("role")!="product" or primary.get("run")!=run["id"] or
            run.get("mode")!="height_check" or layer.get("role")!="product" or
            not isinstance(rid,str) or not re.fullmatch("[a-f0-9]{32}",rid)
            or options.get("parent_id",rid)!=rid or not step or
            not all(isinstance(v,str) and re.fullmatch("[a-f0-9]{64}",v)
                    for v in (layer.get("sha256"),link.get("hash")))):
        return unknown
    short=rid[:8]
    parents=[r for r in others if str(r.get("id")).startswith(short)]
    if (run["id"].startswith(short) or len(parents)!=1 or parents[0]["id"]!=rid
            or link["hash"]!=parents[0].get("plan_sha256") or type(link.get("revision")) is not int
            or link["revision"]!=parents[0].get("revision") or step in parents[0].get("invalid",())):
        return unknown
    rows=[row for row in parents[0].get("history") or () if row.get("id")==step]
    if len(rows)!=1 or rows[0].get("kind")!="dem":
        return unknown
    files=[f.get("sha256") for f in rows[0].get("files") or () if f.get("role")=="product"]
    if files!=[layer["sha256"]]:
        return unknown
    raster=rows[0]["results"].get("raster") or {}
    area,valid,rate=(raster.get(k) for k in ("area_pixels","valid_pixels","coverage_percent"))
    if (type(area) is int and type(valid) is int and 0<=valid<=area and area>0 and area==doc["map"].get("area")
            and type(rate) in (int,float) and rate==round(100*valid/area,5)
            and raster.get("missing_pixels",area-valid)==area-valid and not rows[0]["results"].get("candidate")):
        return "被检 DEM · "+short,"有值完整率 "+_cell_share(rate,valid,area)
    return "被检 DEM 运行",short


def sampling_note(doc):
    if doc["scope"]!="sampled":
        return ""
    q=doc["map"]
    area="出图范围" if doc.get("coverage",{}).get("output_scope")=="images" else "研究区"
    count=(f"{area} {fmt(q['area'])} 格中有 {fmt(q['valid'])} 格取得检核值。" if
           q.get("area") and q.get("valid") is not None else "")
    return count+"一格可有多个点，不能用检核格占比推算 DEM 完整率。"


def facts(doc):
    a,r,step=primary_data(doc)
    q=doc["map"]
    g=r["grids"][a["grid"]]
    c=doc["coverage"]
    status=doc["status"]
    assessment=step.get("validation")
    estimate=100*q["valid"]/q["area"] if q.get("area") and q.get("valid") is not None else None
    cards=[("有值完整率",pct(estimate)),("有值格数",fmt(q["valid"])),("格距",fmt(g["resolution_m"],4)+" m")]
    if assessment:
        assessment=checked_height(assessment,r.get("laser"))
        info=next(iter(assessment.get("layers") or ()),{})
        conflict=height_count_conflict(info)
        stats=info.get("stats") or {}
        valid=info.get("valid") if info.get("valid") is not None else stats.get("n")
        cards[0]=("有效点 / 候选点","点数待核对" if conflict else fmt(valid)+" / "+fmt(info.get("count")))
        cards[1]=("检核格占比",_cell_share(estimate,q["valid"],q.get("area")))
        rmse=stats.get("rmse")
        cards[2]=("高差 RMSE","统计待核对" if conflict else
                  fmt(rmse,3)+" m" if rmse is not None else "未检验")
    elif c.get("stereo_percent") is not None and step.get("fusion"):
        cards[1]=("纯立体覆盖",pct(c["stereo_percent"]))
    elif c.get("eligible_percent") is not None:
        cards[1]=("可用来源覆盖",pct(c["eligible_percent"]))
    limits=[("生产运行",STATUS.get(status["run"],status["run"])),("覆盖目标",state(status["coverage"])),
            ("最大空洞目标",state(status["gap"])),("独立绝对精度","未验证")]
    if assessment:
        level=status["evidence"]
        if level in ("external_samples","held_out") and height_evidence(assessment)!=level:
            level="dependent"
        extra=(("共同有效点数",fmt(assessment.get("n_common"))) if len(assessment.get("layers") or ())>1
               else _checked_dem(doc,info))
        limits[1:3]=[("数据用途",height_label(r,level)),extra]
    name=MODES.get(r["mode"],r["mode"])
    if r.get("output_scope")=="images":
        name+=" · 影像范围"
    unit=UNITS.get(a["unit"],a["unit"])
    proj=("月球南极" if "South" in g["name"] else "月球北极" if "North" in g["name"] else "月球等距圆柱")
    when=datetime.fromisoformat(doc["produced_at"]).astimezone()
    tag=KINDS.get(a["kind"],a["kind"])
    if a["kind"]=="mosaic":
        tag="DOM"
    elif tag==name:
        tag="运行质检"
    inspections=[(run["id"],v) for run in doc["executions"] for row in run.get("history",())
                 if (v:=row["results"].get("validation"))]
    check=""
    if len(inspections)==1:
        rid,info=inspections[0]
        check=" · 高程检验 "+rid[:8]+" · "+sampling_label(info)
    elif inspections:
        check=f" · {len(inspections)} 份高程检验，取样方式见分组检验表"
    return dict(name=name,title=a["title"],tag=tag,
                grid=f"{proj} · {fmt(g['width'])} × {fmt(g['height'])} · {fmt(g['resolution_m'],4)} m/像元"+check,
                unit=unit,cards=cards,limits=limits,meta=f"运行 {r['id'][:12]} · 任务版本 {r['revision']} · {when:%Y-%m-%d %H:%M %z}")


def section(title,head,rows,weights,note=""):
    return dict(title=title,head=head,rows=rows,weights=weights,note=note)


def gap_rows(doc):
    items=[]
    interior="不触边" if doc.get("scope")=="sampled" else "内洞"
    for p in doc["sample_issues"]:
        tags=[doc["reasons"][key]["title"] for key in p["reasons"].split("|") if key]
        items.append(["#"+str(p["gap_id"]),"触边" if p["edge"] else interior,fmt(p["pixels"]),
                      fmt(p["area_m2"]),str(p["row0"])+" / "+str(p["col0"]),"、".join(tags)])
    return items


def gap_dimensions(doc,limit=15):
    sampled=doc["scope"]=="sampled"
    rows=[[f"#{p['gap_id']}",fmt(p.get("perimeter_m")),fmt(p.get("equivalent_width_m")),
           fmt(p.get("compactness"),4),fmt(p.get("box_fraction"),4),fmt(p.get("surface_m2")),
           *([] if sampled else [fmt(p.get("potential"))])] for p in doc["sample_issues"][:limit]]
    note=("等效宽取等面积、等栅格周长矩形的短边。紧凑度为 16 × 格数 ÷ 外露格边数的平方，"
          "正方形为 1。外框占比按面积计算。球面面积依据月球参考球估算。")
    note+=("无检核值可能是无样本或有点但取值失败。记录不足时原因待核，不能据此判断 DEM 缺测。未估计修复收益。" if sampled else
           "可复核格数按已知冲突、筛除、未显示或可恢复地形支撑等线索逐格去重。实际能恢复多少须返工后核实。")
    return section("无检核值区域的形状与范围" if sampled else "缺口形状与复核范围",
                   ["编号","周长 / m","等效宽 / m","紧凑度","外框占比","球面面积 / m²"]+
                   ([] if sampled else ["可复核格数"]),rows,[.7,1,1.1,.95,1,1.5]+([] if sampled else [1.1]),note)


def _planar_groups(p):
    labels={"nac":"NAC","shadowcam":"ShadowCam","unknown":"未知","light":"光照","shadow":"阴影",
            "observed":"无补缺标记","lola":"LOLA 补缺","interpolation":"插值地形","reviewed":"涉及人工采纳高程",
            "fallback":"低质量回退","regular":"正常"}
    yield "all","全部",p["stats"]
    for name,title in (("sensor","来源"),("terrain","地形"),("light","明暗"),("quality","显示")):
        for k,stats in p["groups"][name].items():
            yield name+"."+k,title+" · "+labels[k],stats


def _planar_summary(p):
    titles=dict(tune="开发复核",relative="两图相对配准",dependent="相关或模拟对照",no_evidence="无有效点",
                external_samples="用户声明的外部检查点样本")
    rows=[]
    for key,label,st in _planar_groups(p):
        rows.append([label,f"{st['n']} / {st['total']}",fmt(st["east"].get("mean"),3),
            fmt(st["north"].get("mean"),3),*[fmt(st["radial"].get(k),3) for k in ("rmse","p90","p95","max_abs")]])
    note=("A 减参照图 B。" if p["purpose"]=="relative" else "图上量测减参照值。")
    note+="方向按参照点真东、真北。"
    if p.get("distribution") and all(v["in_region"] is not None for v in p["distribution"]):
        count=sum(v["in_region"] for v in p["distribution"])
        note+=f"涉及研究区的 {count} 个分区中 {sum(n>0 for n in p['cells'])} 个有检查点。"
    else:
        note+=f"图幅 16 个分区中 {sum(n>0 for n in p['cells'])} 个有检查点。"
    if p["limit_m"] is not None:
        note+=f"超过 {fmt(p['limit_m'],3)} m 的有 {p['stats']['over']} 点。"
    if p["target_m"] is not None:
        decision={True:"仅该样本符合",False:"样本超限",None:"未判定"}[p["meets_sample_target"]]
        note+=f"目标平面 RMSE 为 {fmt(p['target_m'],3)} m，{decision}。"
    if p.get("reference_sigma_max_m") is not None:
        note+=f"参照单轴 σ 最大 {fmt(p['reference_sigma_max_m'],3)} m。"
        if p["target_m"] is not None and 2**.5*p["reference_sigma_max_m"]>=p["target_m"]:
            note+="部分参照点按两轴等方差估计的平面误差不小于目标。"
    note+="全区独立绝对精度未判定。"+"".join(p["reasons"])
    return section("平面检验 · "+titles[p["evidence"]],["分组","有效 / 总数","东偏差","北偏差","RMSE","P90","P95","最大值"],
        rows,[20,14,11,11,11,11,11,11],note+"单位均为米。记录 "+p["id"][:12]+"。")


def _selection_sections(run):
    data=run["selection_evidence"]
    scope=("预估按原研究区，实算按影像出图范围，两者不能直接比较。"
           if run.get("output_scope")=="images" else "")
    if "batches" in data:
        rows=[]
        for part in data["batches"]:
            f=part.get("forecast",{})
            actual=part.get("retained",{})
            settings=f.get("settings",{})
            basis="互不共景" if settings.get("repeat_basis")=="disjoint" else "像对"
            threshold=settings.get("repeat",actual.get("repeat",data["repeat"]))
            label=part["run"][:8]+(" · 子集" if part.get("subset") else "")+(" · 目标变化" if part.get("target_changed") else "")
            rows.append([label,part["camera"][:8],str(len(part["selected"])),basis+" ≥ "+str(threshold),
                         pct(f.get("predicted")),pct(actual.get("repeat_percent")),pct(actual.get("disjoint_percent"))])
        obs=data.get("observed")
        note=(f"核心区并集纯立体 {pct(obs['stereo_percent'])}，直接落点 {pct(obs['direct_percent'])}，最终完整率 {pct(obs['complete_percent'])}。" if obs else "")
        note+="原组合预估按等面积抽样。各组实测为其原核心区内在融合中保留的支撑，不累加组间重叠，不计补缺。"
        if data.get("rematched"):
            note+="已局部重匹配。"
        yield section("跨组预估与实际支撑 · "+run["id"][:8],
            ["原运行","相机","采用对数","原预估口径","预估","实测像对","实测无共景"],rows,[2,1.2,.9,1.5,1,1,1.2],scope+note)
        return
    o=data["settings"]
    n=o["repeat"]
    short=run["id"][:8]
    strict=o.get("repeat_basis")=="disjoint"
    rows=[["平差后抽样",NA if strict else pct(data["predicted"]),pct(data["disjoint"]),
           "待核验 "+pct(data["unknown"])]]
    if obs:=data.get("observed"):
        rows.append(["纯立体实算",pct(obs["repeat_percent"]),pct(obs["disjoint_percent"]),
                     "至少一对 "+pct(obs["stereo_percent"])])
        rows.append(["最终完整率",NA,NA,pct(obs["complete_percent"])])
    note=(f"复核 {data['hash'][:8]}，{data['samples']} 个样点，约 {fmt(data['block_m'])} 米一块。"
          f"每景单轴像点与位置误差假设为 {fmt(o['pixel_sigma'])} px 和 {fmt(o['position_sigma'])} m。"
          if o["rmse"] is not None else f"复核 {data['hash'][:8]}，未指定高程误差目标。")
    if o["rmse"] is not None:
        note+=f"高程 RMSE 目标 {fmt(o['rmse'])} m。"
    if pre:=data.get("preflight"):
        note+=f"内嵌相机预检 {pre['hash'][:8]} 预计覆盖 {pct(pre['coverage'])}，最低 {pre['repeat']} 对。"
        note+=("同地形和复核条件，推荐组合可能不同。" if pre["settings_equal"] and pre["terrain_equal"] else
               "地形或复核条件有变化，覆盖差异不能只归因于平差。")
    if data.get("online"):
        old=data["online"]
        note+=f"此前在线选片 v{old['version']} 预计覆盖 {pct(old['coverage'])}，最低 {old['repeat']} 对，采样与组合可能不同。"
    if obs and n==1 and len(data["pairs"])>1:
        note+=f"纯立体至少两对 {pct(obs['multiple_percent'])}，至少两对互不共景 {pct(obs['disjoint_multiple_percent'])}。"
    if data.get("subset"):
        note+=f"本次仅采用原组合 {data['original_count']} 对中的 {len(data['pairs'])} 对。"
    if data.get("rematched") or data.get("target_changed"):
        note+="已调整目标或局部重匹配，沿用原组合预估作回溯。"
    if any(p.get("primary") for p in data["pairs"]):
        note+="原估算不计备用，实算只计成功且采用的组合。"
    note+="预估为等面积抽样，实算按网格统计。补缺只计完整率，独立绝对精度未验证。"
    if strict:
        note+="本次相机复核只按互不共景像对计次。"
    yield section("选片与覆盖 · "+short,["依据",f"至少 {n} 对",f"互不共景 ≥ {n} 对","范围"],
                  rows,[1.3,1.1,1.5,1.9],scope+note)
    if not obs:
        rows=[[(f"主对 {p['primary']} 的备用 · " if p.get("primary") else "")+" ＋ ".join(p["scenes"]),
               pct(p["expected"]),pct(p["direct"]),pct(p["dem"])]
              for p in data["pairs"]]
        yield section("逐对实算 · "+short,["同源立体像对","预计通过","直接落点","DEM 有值"],
                      rows,[2.8,1,1,1],scope+"共景可能共享误差。各对覆盖不可相加，未完成或失效的像对不计实算。")


def site_sections(field):
    if not field.get("sample_sites"):
        return []
    groups=[[k,info["title"],fmt(info["windows"]),fmt(info["pixels"])] for k,info in sorted(field["review"].items())]
    locations=[]
    windows=[]
    for row in field["sample_sites"]:
        metric=(fmt(row["metric"],3)+" "+row["unit"]) if row["metric"] is not None else "未记录" if row["unit"] else "按格数"
        status="缺测" if row["missing"] else "有值"
        if row["verdict"]:
            status+=" · "+row["verdict"]
        if row.get("cell_accepted"):
            status+=" · 已采纳"
        if row.get("win_unknown") is not None:
            keys="candidate_nac candidate_shadowcam review_nac review_shadowcam unresolved unknown accepted".split()
            windows.append([row["site_id"]]+[fmt(row["win_"+k]) for k in keys])
        locations.append([row["site_id"],str(row["row0"])+" / "+str(row["col0"]),fmt(row["pixels"]),metric,status])
    note="每类列前 3 个。行列从 0 开始，按原格中心定位。高差为 NAC 减 ShadowCam，接缝跳变以显示灰阶计。状态仅描述代表格。"
    note+="在同一运行的全区「定位风险区域」输入编号。完整位置、坐标与范围见 quality/review-sites.csv。"
    sections=[section("风险复核区",["类别代码","依据","区域数","标记格数"],groups,[1.4,2.2,1,1],
                   "按原图每边最多 64 格分区，同格可有多项标记。缺测且涉及高差冲突 "+fmt(field.get("missing_conflicts"))+" 格。复核区编号与缺口编号分开使用。"),
            section("复核位置与证据",["复核编号","行 / 列","区内标记","代表值","该格状态"],locations,[1.4,1.1,.9,1.1,1.9],note)]
    if windows:
        sections.append(section("跨源冲突整窗计数",["编号","NAC 候选","SC 候选","复查 NAC","复查 SC","未决","未知","其中采纳"],
            windows,[1.5,1.2,1.1,1.2,1.1,.8,.8,1.1],
            "SC 指 ShadowCam。按整窗原冲突格分类，采纳数已含在候选内。CSV 与空间图层的 code 和 verdict 只表示代表格，win_ 开头各列统计窗口。"))
    return sections


def _comparisons(group):
    for i,version in enumerate(group["versions"]):
        yield ("B"+str(i) if i else "A",version,group["results"][i-1] if i else {},
               group["weights"]["contributions"][i] or {})


def _pair_sites(group):
    for i,row in enumerate(group.get("pairs",[]),1):
        for name,site in row.get("sites",{}).items():
            yield i,name,site
        if row.get("peak"):
            yield i,"peak",row["peak"]


def comparison_sections(group):
    rows=[]
    refs=[]
    shares=[]
    unit=group["versions"][0]["unit"] or "未标注"
    unit={"count":"次","degree":"°","px":"像元",**UNITS}.get(unit,unit)
    methods={"asp_bm":"BM","asp_mgm":"MGM","map_bm":"预投影 BM","map_mgm":"预投影 MGM","local_mgm":"局部 MGM","custom":"自定义"}
    show_methods=any(v.get("matching") in methods for v in group["versions"])
    for label,version,stats,weights in _comparisons(group):
        resampled=version["alignment"]!="native"
        rows.append([label,version["run"][:10],version["layer"]+(" *" if resampled else ""),
                     *[fmt(stats.get(k),5) for k in ("bias","rmse","mae")]])
        if show_methods:
            rows[-1].insert(2,methods.get(version.get("matching"),NA))
        for camera in version["cameras"]:
            if camera.get("basis")=="run_bundle":
                refs.append([label,"本次平差",str(camera.get("run_id") or "自动匹配")[:12],
                             str(camera.get("version") or NA)[:12],
                             camera["left_adjust_sha256"][:6]+" / "+camera["right_adjust_sha256"][:6]])
            else:
                refs.append([label,*[str(camera.get(k) or "未知")[:12] for k in ("id","run_id","version","solution_sha256")]])
        w=version["weighting"] or {}
        if w or weights:
            method={"baseline":"默认","local":"局部","tune":"调参后局部"}.get(w.get("mode"),"未知")
            if w.get("enabled") is False:
                method+="（回退默认）"
            shares.append([label,method,*[fmt(weights[k]*100,3) if weights.get(k) is not None else NA
                                        for k in ("nac","shadowcam","nac_delta_vs_a")]])
    note=f"出图范围交集 {fmt(group['area'])} 格，所有版本共同有值 {fmt(group['common'])} 格。"
    note+=("统一按 B − A 统计，单位 "+unit+"。仅反映相对差异，无法据此判定独立精度。"
           if group["common"] else "没有共同有效格，无法计算全组同格差异。")
    if any(v["alignment"]!="native" for v in group["versions"]):
        note+=" * 表示已重采样到 A 的格网。"
    head=["版本","运行","图层","平均差","RMSE","MAE"]
    widths=[.7,1.4,2.2,1,1,1]
    if show_methods:
        head.insert(2,"匹配方法")
        widths.insert(2,1.15)
    yield section("多版本共同样本对比",head,rows,widths,note)
    if group.get("pairs"):
        coverage=[]
        differences=[]
        origins=[]
        for i,row in enumerate(group["pairs"],1):
            label="B"+str(i)
            coverage.append([label,*[fmt(row[k]) for k in ("gained","lost","common","neither","outside_b","unsupported")]])
            for title,s in (("共同有值",row),("未补缺",row.get("unfilled"))):
                if s:
                    differences.append([label,title,fmt(s["common"]),*[fmt(s.get(k),5) for k in ("bias","rmse","mae")]])
            for side,name in (("a","A"),("b",label),("gained","新增"),("lost","失去")):
                if evidence:=row.get("sources",{}).get(side):
                    origins.append([label,name,*[fmt(evidence[k]) for k in
                                   ("unfilled","lola","interpolation","reviewed","reference","unknown")]])
        scope=f"以 A 的出图范围 {fmt(group['anchor_area'])} 格为准，不含外部及内环。最后两列不可评估，不计作缺测。"
        if unit=="次":
            scope+="计数图的有效零值仍为有值。"
        if any(_pair_sites(group)):
            scope+="代表位置见 comparison-sites.csv，按 A 的零基行列定位。"
        # With two versions, pair and group metrics often describe the same
        # sample. Keep different scopes, evidence and per-pair CSV intact.
        pair=group["pairs"][0]
        repeated=(len(group["pairs"])==1 and pair["common"]==group["common"]
                  and all(pair.get(k)==group["results"][0].get(k) for k in ("bias","mae","rmse"))
                  and not (pair.get("unfilled") or {}).get("common"))
        if repeated and origins and all(v.get("fill_record")=="unknown" for v in group["versions"]):
            scope+="两版未记录逐格补缺来源，不能单列未补缺高差。来源计数见 comparison-pairs.csv。"
            origins=[]
        yield section("各版本相对 A 的覆盖变化",["版本","新增","失去","双方有值","均缺测","B 区外","支撑不足"],
            coverage,[.8,1,1,1,1,1,1],scope)
        if not repeated:
            yield section("各版本与 A 的共同有效差值",["版本","样本","格数","平均差","RMSE","MAE"],
                differences,[.8,1.3,1,1,1,1],f"每次仅取 A 和该版的共同有值格，B − A，单位 {unit}。各行样本可能不同。"
                +("未补缺一行仅保留双方均有未补缺依据的高程，不含人工采纳或来源未知格。" if origins else ""))
        if origins:
            yield section("高程补缺与来源",["版本","范围","未补缺","LOLA","插值","人工采纳","参考面","未知"],
                origins,[.7,.8,1,1,1,1,.8,.8],"仅统计可评估范围内的有值格。LOLA 和插值补缺不增加立体实测支撑。"
                "重采样格涉及多种来源时分别计入，不能直接相加。单独对比的参考面不视作补缺。")
    if refs:
        note="仅列已有记录，完整标识与图层摘要见报告 JSON。"
        if any(row[1]=="本次平差" for row in refs):
            note+="本次平差分别列出左、右相机改正文件的摘要，完整值见 comparison-cameras.csv。"
        yield section("对照组相机与控制网",["版本","相机","控制网","控制版本","改正摘要"],refs,
                      [.7,1.3,1.4,1.4,1.8],note)
    if shares:
        yield section("共同样本上的传感器贡献",["版本","权重模式","NAC %","ShadowCam %","NAC 较 A / 百分点"],
                      shares,[.7,1.4,1,1.6,1.5],f"同格权重均完整且和为 1 的纯立体样本共 {fmt(group['weights']['cells'])} 格。"
                      "缺少记录或需重采样的版本不参与权重统计。")


def _point_summary(run,fusion):
    cloud=fusion["cloud"]
    fits={fit["id"]:fit for fit in fusion.get("registration",[])}
    rows=[]
    for pair in fusion.get("pairs",[]):
        fit=fits.get(pair["id"],{})
        move=fit.get("move_m")
        rows.append([fmt(pair["band"]),fmt(pair["number"]),fmt(pair.get("points")),fmt(pair.get("pixels")),
                     fmt(pair.get("weight"),4)," / ".join(fmt(v,4) for v in move) if move else "未平移",
                     fmt(fit.get("correction_m"),4)])
    return section("联合点云与纯立体贡献 · "+run["id"][:8],
        ["波段","像对","贡献点","贡献格","格权重和","平移 X / Y (m)","高程改正 (m)"],
        rows,[.7,.7,1.3,1.2,1.2,1.5,1.2],
        f"共 {fmt(cloud.get('points'))} 个落点，{fmt(cloud.get('contributing_pairs'))} 对参与，"
        f"{fmt(cloud.get('xy_applied'))} 对重新落格。波段对应联合点表中的 pair_band，按像对来源表追溯影像。"
        "点权重仅复算纯立体高程，不含补缺、冲突格或人工采纳。相对平移不改变原相机，内部留出不代表独立精度。")


def details(doc):
    out=[]
    sampled=doc.get("scope")=="sampled"
    if doc.get("comparison"):
        out.extend(comparison_sections(doc["comparison"]))
    if doc.get("planar"):
        out.append(_planar_summary(doc["planar"]))
    a,root,focus=primary_data(doc)
    field=doc.get("issues")
    if field:
        acts=[]
        for key,n in field["totals"].items():
            if n:
                i=doc["reasons"][key]
                acts.append([i["title"],fmt(n),i["action"]])
        note="同一格可有多项标记，数量不可相加。请据原始数据复核风险。"
        if field.get("kernel"):
            note+="插值邻域 "+str(field["kernel"])+" × "+str(field["kernel"])+(" 已核验。" if field["kernel_verified"] else " 由掩膜推断。")
        if acts:
            out.append(section("检核格标记与判读" if sampled else "问题依据与处理建议",
                               ["标记" if sampled else "问题","格数","建议"],acts,[1.6,.8,3],note))
        out.extend(site_sections(field))
        peaks=field.get("peaks",[])
        if peaks:
            rows=[[str(x["row"]),str(x["col"]),fmt(x["delta"],3)] for x in peaks]
            out.append(section("高差复核位置",["行（零基）","列（零基）","相邻高差 / m"],rows,[1,1,1],
                               "四邻域中的最大绝对高差。真实陡坡也可能触发，未据此删除原值。"))
        support=field.get("support")
        if support and support.get("gains"):
            rows=[[str(x["hole"]),fmt(x["cells"]),fmt(x["restored"])] for x in support["gains"]]
            note=f"单独模拟合计 {fmt(support['separate'])} 格，同时模拟 {fmt(support['combined'])} 格。只代表地形支撑上限。"
            out.append(section("地形内洞的潜在影响",["地形内洞编号","地形格数","单独恢复支撑的投影格数"],rows,[1,1,2],note))
    for run in doc["executions"]:
        short=run["id"][:8]
        if run.get("selection_evidence"):
            out.extend(_selection_sections(run))
        revisions=[]
        remarks=[]
        exposures=[]
        reference_terrain=False
        for stage in run["history"]:
            data=stage["results"]
            if rays := data.get("ray_geometry"):
                source = "双景平差" if rays["adjusted"] else "未追加平差"
                note = ("射线间距偏大，建议复核相机相对位置。" if rays["review"] else "")
                note += ("两景各抽样 25 处，使用最大的地面像元尺寸。至少 30 个区内点，射线间距均值和近似中位数"
                         "都达到该尺寸两倍时提醒。此项只描述内部几何，高程仍需独立检验。")
                method={"asp_bm":"BM 块匹配","asp_mgm":"MGM 多方向匹配","local_mgm":"MGM 局部极线"}.get(rays.get("matching"))
                out.append(section("立体交会 · " + short + (" · " + method if method else ""),
                    ["相机", "区内点数", "均值 / m", "中位数约 / m", "像元最大 / m"],
                    [[source, fmt(rays["count"]), fmt(rays["mean_m"], 4),
                      fmt(rays["median_m"], 4), fmt(rays["pixel_m"], 4)]],
                    [1.2, 1, 1, 1.3, 1.2], note))
            if sunlight:=(data.get("terrain_support") or {}).get("solar"):
                reference_terrain|=data["terrain_support"].get("terrain_source")=="reference"
                nums=sunlight["counts"]
                exposures.append([stage["id"],fmt(sunlight["distance_m"]),fmt(sunlight["terrain_m"]),
                    *[fmt(nums[k]) for k in ("exposed","shadow","limb","unknown")]])
            changes=data.get("refresh") or data.get("rework")
            if changes:
                revisions.append([stage["id"],fmt(changes["verified"]),fmt(changes["recomputed"]),
                                  fmt(changes["unchanged_tiles"]),fmt(changes["gained"]),
                                  fmt(changes["lost"]),fmt(changes["changed"])])
                remarks.extend(changes.get("reasons",[]))
                if changes.get("retained_transfer"):
                    remarks.append("沿用原版匀光、显示和噪声尺度，重新核对配准")
            if edit:=(data.get("rework") or {}).get("seam_edit"):
                rows=[]
                for title,key in (("选区内","selected"),("周边","surrounding")):
                    row=edit[key]
                    rows.append([title]+[fmt(row[k]) for k in ("gained","lost","changed","switched","primary_before","primary_after")])
                support=run.get("rework",{}).get("support",{})
                estimate=(f"预演预计选区内至少失去 {fmt(support['loss'])} 格。" if support.get("loss") is not None else "")
                if bands:=support.get("weights"):
                    estimate+=f"原版中该景参与合成 {fmt(bands['contributing'])} 格，其中仅作辅助来源 {fmt(bands['secondary'])} 格。"
                action="锁定" if edit["action"]=="lock" else "排除"
                out.append(section("局部接缝变化 · "+short,["范围","新增","失去","显示值变","主景切换","该景原主导","该景现主导"],
                    rows,[1.3,1,1,1.4,1.4,1.5,1.5],f"{action} {edit['product']}。{estimate}"
                    "按原格比较，周边指影响范围内选区以外的部分。仅对两版均有值的格统计显示值变化和主景切换，两者可能重叠。"))
            if data.get("rematch_delta"):
                labels=dict(product="最终 DEM",stereo="纯立体",support="立体支撑",fill="补缺",risks="风险")
                rows=[[labels[k],*[fmt(d[key]) for key in ("gained","lost","changed","changed_outside")]]
                      for k,d in data["rematch_delta"].items()]
                info=run["rematch"]
                window=" × ".join(map(str,info["core"][2:]))
                out.append(section("像对重匹配与整幅重融",["图层","新增","失去","变化总数","其中范围外"],rows,[2,1,1,1.5,1.5],
                    f"第 {info['generation']} 版 · {info['method']} · 替换范围 {window} 格。勾选的像对单独重算。"
                    "全区复核配准与融合后，框外也可能变化。新增、失去按有效掩膜计数，变化含数值或标记改变。"))
            if change:=data.get("rematched"):
                if change.get("screened_points") is not None:
                    summary=change.get("target",{})
                    out.append(section("重匹配后本对落点 · "+short,["候选筛后点","合并后点","直接支撑格","替换格","反查框外格"],
                        [[fmt(data.get("screening",{}).get("counts",{}).get("screened_points")),
                          fmt(change["screened_points"]),fmt(change["direct"]),fmt(change["delta"]["chosen"]),fmt(summary.get("outside"))]],
                        [1,1,1,1,1],"候选包括匹配外扩范围。合并后按实际落点代次核对，未采用的候选不计入。"
                        "对已平移的点云，按冲突格反查原始量测，整格去重。"))
            if reviewed_edits:=data.get("rematch_edits"):
                from .result_index import CODES
                labels=dict(interpolate="内洞插值",lola="LOLA 补缺",clear="撤去补缺",accept="采纳冲突",revoke="撤回采纳")
                rows=[]
                for i,row in enumerate(reviewed_edits["rows"],1):
                    reasons="、".join(CODES["edit_review"].get(item["code"],"待核")+" "+fmt(item["count"])
                                     for item in row["issues"]) or NA
                    rows.append([str(i),labels.get(row["action"],"历史修改"),fmt(row["kept"]),fmt(row["pending"]),reasons])
                original=reviewed_edits.get("inherited_from")
                note=(f"上次重匹配 {original[:8]} 时的历史统计，不代表本次返工后的待核数量。" if original else "")
                out.append(section("重匹配后的历史修改复核",["序号","操作","沿用格","待核格","待复核原因与格数"],
                    rows,[.8,1.8,1,1,3.6],note+"按实际修改位置去重，重叠处取最后一次操作。待核格优先保留新立体量测，"
                    "无实测时留空。补缺及人工采纳只计最终完整率。序号对应上次重匹配的历史修改图。"))
            if conflicts:=data.get("rematch_conflicts"):
                keys="original remaining with_stereo without_stereo new_inside new_outside".split()
                out.append(section("指定高差冲突复查",["原冲突","仍冲突","已消退且有立体值","已消退但仍无值","框内新增","框外新增"],
                    [[fmt(conflicts[k]) for k in keys]],[1,1,2,2,1,1],
                    "按所选冲突标记复查。冲突消退可能源于某侧量测丢失。有值按未补缺的纯立体 DEM 判断，未独立验证精度。"))
            if data.get("fusion",{}).get("cloud"):
                out.append(_point_summary(run,data["fusion"]))
            weighting=data.get("fusion",{}).get("weighting")
            if weighting:
                counts=weighting["counts"]
                seen=data["fusion"].get("reviewed",{})
                rows=[["局部调权",fmt(counts["local"])],["沿用模型权重",fmt(counts["baseline"])],
                      ["NAC 候选",fmt(counts["candidate_nac"])],["ShadowCam 候选",fmt(counts["candidate_shadowcam"])],
                      ["建议复核",fmt(counts["review_nac"]+counts["review_shadowcam"])],
                      ["冲突未决",fmt(counts["unresolved"])]]
                if seen:
                    rows.extend([["其中人工采纳 NAC",fmt(seen["nac"])],["其中人工采纳 ShadowCam",fmt(seen["shadowcam"])]])
                calibration=run.get("weight_source",{}).get("calibration")
                origin="对称先验"
                if calibration:
                    origin=f"调参组 {fmt(calibration['orbits'])} 轨 {fmt(calibration['points'])} 个共同光斑"
                    origin+="，样本不足，退回对称先验" if calibration["fallback"] else "，按轨等权"
                status="" if weighting["enabled"] else "支撑不足，使用原权重。"
                out.append(section("双源 DEM 局部调权试验 · "+short,["分区","格数"],rows,[3,1],
                    f"{status}{origin}，NAC 先验 {fmt(weighting['prior'],4)}。"
                    "仅对一致共区调权。人工采纳的冲突格只计入最终完整率。调参高差不能证明独立精度。"))
            validation=data.get("validation")
            if validation:
                validation=checked_height(validation,run.get("laser"))
                rows=[]
                def line(label,count,stats,valid=None):
                    st=stats or {}
                    n=st.get("n") if valid is None else valid
                    rows.append([label,fmt(count),fmt(n),fmt(orbit_count(st.get("orbits"),n))]+
                                [fmt(st.get(k),3) for k in ("bias","rmse","nmad","p90","p95")])
                for layer in validation["layers"]:
                    line(layer["label"],layer.get("count"),layer.get("stats"),layer.get("valid"))
                    if (not sampled or len(validation["layers"])>1
                            or layer.get("all_common") and layer["all_common"]!=layer.get("stats")):
                        line("共同 · "+layer["label"],validation.get("n_common"),layer.get("all_common"),validation.get("n_common"))
                for key,group in validation.get("groups",{}).items():
                    line(GROUPS.get(key,key),group.get("count"),group.get("stats"),group_valid(validation,group))
                ext=validation.get("external") or {}
                external="external" in validation or validation.get("status")=="external_samples"
                reference="外部点高程" if external else "LOLA"
                usage=height_label(run,height_evidence(validation))
                note=usage+f"。{sampling_label(validation)}。高差为 DEM 减去 {reference}，单位为米。P90 和 P95 使用绝对误差。"
                if validation.get("stats_conflict"):
                    note+="有效点数、轨道或关联组数与统计记录不一致，已隐藏冲突的高差统计，请核对原始记录。"
                if validation["layers"]:
                    note+=boundary_note(validation["layers"][0])
                if validation["layers"] and (peak:=height_peak(validation["layers"][0])):
                    note+=f"最大绝对高差 {fmt(peak['magnitude'],3)} m。"
                    if peak["share"]>=.5 and validation["layers"][0]["valid"]>2:
                        note+=f"一个点占高差平方和的 {fmt(100*peak['share'],1)}%，请核对该点。"
                if (profile:=data.get("height_orbits")) and not validation.get("stats_conflict"):
                    note+=profile["note"]+"逐轨统计见 report.json 中的 height_orbits。"
                if trend:=height_tendency(validation):
                    note+=trend["title"]+"。"+trend["advice"]
                if external:
                    note+=f"区外排除 {fmt(ext.get('outside'))} 点。参照高程 σ 最大 {fmt(ext.get('max_sigma_m'),3)} m。"
                    note+=f"按等方差独立平面误差和局部坡度折算，合成 σ 最大 {fmt(ext.get('max_projected_sigma_m'),3)} m，坡度未明 {fmt(ext.get('unknown_slope'))} 点。"
                elif validation["layers"]:
                    layer=validation["layers"][0]
                    used=orbit_count((layer.get("stats") or {}).get("orbits"),layer.get("valid"))
                    total=orbit_count((run.get("laser") or {}).get("orbits"),layer.get("count"))
                    note+=f"有效轨数 / 候选轨数为 {fmt(used)} / {fmt(total)}。"
                    if used==1:
                        note+="单轨无法检验轨间差异。"
                if validation.get("target_m") is not None:
                    decision={None:"未判定",True:"仅该样本符合",False:"样本超限"}[height_decision(validation)]
                    note+=f"目标高程 RMSE {fmt(validation['target_m'],3)} m，{decision}。"
                    if not validation["layers"][0].get("stats_conflict"):
                        note+=height_reference_issue(validation)
                reasons=validation.get("related") or []
                if usage.startswith("仅作高程对照"):
                    reasons=[line.removeprefix("仅作高程对照。") for line in reasons]
                note+="仅限有检验值的分区和点位，全域绝对精度待核实。"+" ".join(reasons)
                out.append(section("高程分组检验 · "+short,
                    ["分组","候选","有效","组数" if external else "轨道","偏差","RMSE","NMAD","P90","P95"],
                    rows,[1.75,1,1,.74,.94,1,1,.85,.85],note))
            if info:=data.get("contributors"):
                rows=[[str(i+1),q.get("product_id") or q.get("id"),str(i//15+1),str(i%15),
                       fmt(info["available"][i]),fmt(info["used"][i])] for i,q in enumerate(run["sources"])]
                rule="按顺序取首个有效值" if info["blend"]=="first" else "全部有值输入取等权均值"
                out.append(section("普通镶嵌来源 · "+short,["序号","影像或输入 ID","波段","位（零基）","有值格数","实际参与"],
                                   rows,[.7,2.5,.75,1,1.25,1.25],rule+
                                   "。来源图中每波段低 15 位按顺序标记实际参与的输入，最低位为第 0 位。65535 为缺测。"))
            if data.get("display"):
                rows=[[str(q.get("id")),q.get("product"),q.get("series"),fmt(q.get("selected")),fmt(q.get("offset"),4)]
                      for q in data["display"]["sources"]]
                out.append(section("显示融合来源 · "+short,["编号","影像","物理量","择优格数","显示偏移"],rows,[.6,1.6,1.8,1,1],
                                  "不同传感器的定量原值分开保存。显示偏移与融合权重仅用于判读。"+
                                  ("接缝精修已按两景各自的亮度变化避让突变。" if data["display"].get("edge_rule") else "")))
                if light:=data["display"].get("solar"):
                    nums=light["counts"]
                    out.append(section("主景局部光照 · "+short,["无遮挡","阴影候选","明暗交界","未知"],
                        [[fmt(nums[k]) for k in ("exposed","shadow","limb","unknown")]],[1,1,1,1],
                        "仅对可用影像略微提高局部无遮挡的 NAC 和阴影候选区 ShadowCam 的优先级。明暗不符或未知时只用一景。"))
                if audit:=data["display"].get("source_review"):
                    q,params=audit["counts"],audit["parameters"]
                    rows=[["主景信号偏低",fmt(q["low_signal"]),"信号证据不足",fmt(q["unknown_signal"])],
                          ["主景纹理偏弱",fmt(q["weak_texture"]),"两种相机均偏弱",fmt(q["both_weak"])],
                          ["有异源备选",fmt(q["alternative"]),"光照加权但纹理弱且有备选",
                           fmt(q["light_texture"]) if audit["guided"] else "未启用"]]
                    side=params["window_px"]
                    out.append(section("主景质量复核 · "+short,["主景检查","格数","补充检查","格数"],
                        rows,[1.3,.85,2,.85],
                        f"{side} × {side} 格内至少 {params['min_samples']} 个样本。原值均值的绝对值低于该景噪声估计的 "
                        f"{fmt(params['signal_min'])} 倍时提示低信号，归一化纹理低于 {fmt(params['texture_min'])} 时提示纹理偏弱。"
                        "各项可重叠。备选仅供复查，不替换主景或改变覆盖率。低信号不代表缺测。"))
                if review:=data["display"].get("seam_pairs"):
                    rows=[]
                    for title,stats in (("全区",review["pixels"]),("跨源",review["cross"])):
                        rows.append([title,fmt(stats["passed"]),fmt(stats["unknown"]),
                                     fmt(stats["prior_risk"]+stats["displaced"]),fmt(stats["polarity"]),
                                     fmt(stats["appearance"]),fmt(stats["unsupported"])])
                    out.append(section("按相邻景复核 · "+short,
                        ["接缝带","混合","待核验","位移超限","方向不符","亮度不符","支撑不足"],
                        rows,[1.2,1,1,1,1,1,1],
                        "以接缝带内实际像元计数，交点、手工锁定和过渡边缘另计。只允许相邻两景混合低、中频。"
                        "高频取自主景。位移属于局部影像配准诊断。"))
                if tr:=data["display"].get("transition"):
                    rows=[]
                    pf=tr.get("profile_filter")
                    phases=[("过渡前",tr.get("before"))]
                    if pf and "initial" in pf:
                        phases.append(("初次过渡",pf["initial"].get("after")))
                    phases.append(("接缝引导" if tr.get("version")==3 else "保护后" if pf else "过渡后",tr.get("after")))
                    for label,stats in phases:
                        z=stats or {}
                        rows.append([label,fmt(tr["edges"]),fmt(z.get("mean")),fmt(z.get("p90")),fmt(z.get("over32"))])
                    out.append(section("跨源亮度过渡 · "+short,["显示阶段","边数","平均跳变","P90","超过 32 级"],
                        rows,[1.1,1,1,1,1],f"同一批相邻跨源边上，跳变减小 {fmt(tr['reduced'])} 条，"
                        f"增大 {fmt(tr['increased'])} 条，最大增量 {fmt(tr['max_increase'])} 级。忽略 ±0.01 级以内的变化。"
                        f"保护 {fmt(tr['protected'])} 格。只调整判读图亮度，来源、混合权重和定量原值保持不变。"))
                    if pf and tr.get("version")==3:
                        c=pf["counts"]
                        out.append(section("接缝引导复核 · "+short,["每格核对","位置数","补充检查","位置数"],
                            [["新增峰谷",fmt(c["new_peak"]),"原峰谷增强",fmt(c["existing_peak"])],
                             ["取整后新增峰谷",fmt(c["round_turn"]),"换景边跳变",fmt(c["seam_check"])],
                             ["局部回退",fmt(c["rollback"]),"相邻约束待查",fmt(c["conflict"])]],
                            [1.4,1,1.4,1],("使用逐景光照。" if pf["guided"] else "无光照图，需人工检查阴影。")+
                            f"直接从过渡前图计算。四方向逐格检查 1–{tr['parameters']['review_px']} 格宽的剖面。"
                            "峰谷变化超过 2 个显示灰度级时记录中心格。位置可重叠，不能据此判定杂散光或分辨率。"))
                    elif pf:
                        diag=pf["diagnostics"]
                        out.append(section("明暗带复核 · "+short,["剖面取样","检验次数","初版新增峰谷","保护后新增峰谷"],
                            [[text,fmt(diag.get(k+"_tests",0)),fmt(diag.get(k+"_initial",0)),fmt(diag.get(k+"_hits",0))]
                             for text,k in (("常规","axis"),("移位","offset"))],
                            [1,1,1,1],("沿明暗交界" if pf["guided"] else "沿跨传感器接缝")+
                            f"核对突出超过 {pf['threshold']:g} 级的新增峰谷。不同尺度可重复计同一位置。"
                            f"回退 {fmt(pf['counts']['reverted'])} 格，需复核 {fmt(pf['counts']['profile_turn'])} 个端点。"))
                if ref:=data["display"].get("refinement"):
                    rows=[]
                    for key,label in SEAM_GROUPS.items():
                        r=ref[key]
                        rows.append([label,fmt(r["coarse"]["n"])]+[fmt(r[stage].get(metric))
                                     for metric in ("mean","p90") for stage in SEAM_STAGES])
                    out.append(section("接缝精修同位置对照 · "+short,
                        ["像元边","数量","初始均值","精修均值","融合均值","初始 P90","精修 P90","融合 P90"],
                        rows,[1,1.2,1,1,1,1,1,1],f"主来源变化 {fmt(ref['changed_pixels'])} 格。"
                        "比较水平或垂直相邻的两个有效像元显示值之差的绝对值（0–255）。同一行的统计位置相同。"
                        "初始值已做局部匀光。并集含全部原接缝和新增接缝。不能据此验证平面精度。"))
        if exposures:
            out.append(section("拍摄时的局部光照估算 · "+short,
                       ["正射","范围 m","地形格距 m","无遮挡","阴影候选","明暗交界","未知"],exposures,[1.2,1,1.2,1,1,1,1],
                       "统计正射有值格。按各景原始行时和太阳方向检查，光照与相机通视分开估计。"
                       "检查范围以外及缺地形处的遮挡无法判定。不能以此判断永久阴影、曝光或匹配质量。"
                       +("参考 DEM 的补缺历史未核验。" if reference_terrain else "")))
        if revisions:
            before=(run.get("comparison") or run.get("parent") or {}).get("id","")
            if before:
                remarks.insert(0,"对照版本 "+before[:12])
            remarks.append("新增、失去及共同有值的变化按主图格数统计，原值相同按所有输出栅格核验")
            out.append(section("派生版本核对 · "+short,["步骤","核验块","重算块","相同块","新增","失去","值变化"],
                               revisions,[1.8,1,1,1,1.2,1.2,1.45],"。".join(dict.fromkeys(remarks))+"。"))
        if run["evaluation"]:
            rows=[]
            for k in run["evaluation"]:
                rows.append([k["id"],fmt(k["spacing"],4),pct(k["coverage"]),pct(k["repeat_coverage"]),
                             state(k["coverage_ok"]),fmt(k.get("largest_gap_m2")),fmt(k.get("largest_support_gap_m2")),state(k["gap_ok"])])
            out.append(section("生产目标核验 · "+short,["步骤","格距 / m","覆盖","规定次数覆盖","覆盖目标","最大无值区 / m²","最大支撑缺口 / m²","缺口目标"],
                    rows,[1.4,1,1,1.2,1,1.3,1.3,1],"目标覆盖 "+pct(run["targets"].get("coverage"))+
                    "，最低次数 "+fmt(run["targets"].get("repeat"))+"。"+
                    ("连续缺口上限 "+fmt(run["targets"]["max_gap_m2"])+" m²。" if run["targets"].get("max_gap_m2") is not None else "")+
                    ("DEM 仅计互不共景像对。" if run["targets"].get("repeat_basis")=="disjoint" else "")+
                    ("融合 DEM 的连续缺口包含纯立体无值及支撑次数不足的格网。" if (run["targets"].get("repeat") or 1)>1 else "")+
                    ("本次仅核验指定分区。" if run["targets"].get("partition_ids") else "")+
                    ("仅核验影像出图范围，不能据此判断原任务研究区达标。" if run.get("output_scope")=="images" else "")+
                    "精度需要独立检核。"))
    steps=[]
    for run in doc["executions"]:
        for k in run["history"]:
            raster=k["results"].get("raster")
            if raster:
                rate=raster.get("coverage_percent")
                share=_cell_share(rate,raster.get("valid_pixels"),raster.get("area_pixels")) if sampled else pct(rate)
                steps.append([run["id"][:8],k["id"],KINDS.get(k["kind"],k["kind"]),fmt(raster.get("valid_pixels")),
                              share,fmt(raster.get("resolution_m"),4)])
    if steps:
        rate="有值格占比" if sampled else "完整率"
        out.append(section("各阶段原格统计",["运行","步骤","成果","有值格数",rate,"格距 / m"],steps,[1,1.7,1.3,1.1,1,1],
            "高程检验步骤表示检核格分布。其他步骤按各自冻结格网统计，不能跨步骤累加。"))
    provenance=[]
    for r in doc["executions"]:
        provenance.append(["运行",r["id"],r["plan_sha256"][:24]])
        if (r.get("camera") or {}).get("basis")=="run_bundle":
            for side,name in (("left","左"),("right","右")):
                provenance.append(["本次平差",name+"相机改正",r["camera"][side+"_adjust_sha256"][:24]])
        elif r.get("camera"):
            provenance.append(["相机",r["camera"].get("id",NA),r["camera"].get("solution_sha256","")[:24]])
        if r.get("network_sha256"):
            provenance.append(["控制网",r["camera"].get("version",NA),r["network_sha256"][:24]])
        for component in r.get("camera_components",[]):
            binding=component["binding"]
            provenance.append(["分组相机",binding["id"],binding["solution_sha256"][:24]])
            provenance.append(["分组控制网",binding["version"],component["network_sha256"][:24]])
        if r.get("ortho_sources"):
            rows=[[g["product"],g["source_run"][:12],g["source_step"],g["camera_id"][:12],g["terrain_sha256"][:12]]
                  for g in r["ortho_sources"]]
            out.append(section("跨组正射来源 · "+r["id"][:8],["产品","原正射运行","原步骤","相机解","地形摘要"],
                               rows,[2.3,1.8,1.2,1.8,1.8],"每景使用原组相机。完整版本见 report.json。"))
        if r.get("group_sources"):
            sources=r["group_sources"]
            # Early reports only recorded this table for combined runs, without product names.
            products=any("products" in g for g in sources)
            cross=(r.get("additional_parents") or r.get("camera_components")
                   or len({g.get("source_run") for g in sources if g.get("source_run")})>1 or not products)
            name="跨组像对来源" if cross else "像对来源"
            head=["融合序号","原运行","原序号","原像对","相机解"]
            widths=[1,1.7,1,2,1.7]
            rows=[[str(g["number"]),(g.get("source_run") or NA)[:12],str(g["source_number"]),g["source_pair"],
                   (g.get("camera_id") or NA)[:12]] for g in sources]
            if products:
                head.append("左片 ＋ 右片")
                widths.append(2.5)
                for row,g in zip(rows,sources):
                    pair=g.get("products") or []
                    row.append(" ＋ ".join(pair[i] if i<len(pair) and pair[i] else NA for i in range(2)))
            out.append(section(name+" · "+r["id"][:8],head,rows,widths,"完整版本和共享影像索引见 report.json。"))
        if r.get("laser"):
            purpose=r["laser"].get("purpose",NA)
            if purpose=="tune" and any(comparison_only(r,v.get("status")) for stage in r["history"]
                                       if (v:=stage["results"].get("validation"))):
                purpose="仅作高程对照"
            provenance.append(["外部点表" if r["laser"].get("kind")=="external" else "激光分组",
                               purpose,r["laser"].get("reviewed","")[:24]])
        for k,v in r.get("tool_versions",{}).items():
            provenance.append(["软件",k,v])
    out.append(section("版本和复算依据",["类别","编号或工具","摘要前 24 位或版本"],provenance,[.8,2.7,2.3],doc["repeat_note"]))
    files=[[f.get("title",""),f["file"],fmt(f["proof"]["values_checked"])] for f in doc["files"]]
    if files:
        out.append(section("交付栅格",["图层","相对路径","已核数值"],files,[1.5,3.5,1.1],
                    "已逐块回读原格数值、掩膜和坐标。完整文件摘要见 manifest.json。"))
    return out

def scale(doc):
    shape=doc["map"]
    approx=shape["m_per_px"]*shape["width"]*.23
    factor=10**math.floor(math.log10(approx))
    length=factor*next(k for k in (5,2,1) if k*factor<=approx)
    fraction=length/shape["m_per_px"]/shape["width"]
    label=fmt(length/1000)+" km" if length>=1000 else fmt(length,4)+" m"
    return fraction,label


def empty_map_note(doc):
    area="出图范围" if doc.get("coverage",{}).get("output_scope")=="images" else "研究区"
    if doc["map"].get("area")==0:
        return area+"内没有可统计的格网。"
    if doc["map"].get("valid")==0:
        return ("深灰为无检核值，浅灰为区外。未检区域的质量未知。" if doc["scope"]=="sampled" else
                area+"内没有有效值。深灰为缺测，浅灰为区外。")
    return ""


def caption(doc):
    hints=[]
    info=doc["map"]
    if info["step"]>1:
        hints.append("每图格最多汇总 "+str(info["step"])+" × "+str(info["step"])+" 个原格")
    if info["north_deg"] is not None:
        # 在显示精度上取整后归一化，避免正北因极小的浮点误差显示成 360°。
        north=round(info["north_deg"]%360,1)%360
        hints.append("图心真北朝上" if north==0 else "图心真北相对图上方向顺时针 "+fmt(north,1)+"°")
    else:
        hints.append("极点处方位未定义")
    return " · ".join([*hints,"比例尺取图心东西方向"])


def issue_note(doc):
    d=doc["issues"]
    q=d["gap"]
    sampled=doc["scope"]=="sampled"
    name="无检核值" if sampled else "缺测"
    interior="不触边" if sampled else "内洞"
    return (f"{name} {fmt(d['missing'])} 格 · {fmt(q['count'])} 个连通区 · {interior} {fmt(q['interior'])} 个 · "
            f"有值风险 {fmt(d['valid_risk'])} 格")


def sample_legend(doc):
    legend=(("#c34743","高差超限"),("#f6b93e","取值失败"),("#2d928a","有检核值"))
    if doc["map"].get("sample_legend")=="separate_unknown":
        legend+=(("#9163af","原因待核"),("#c5d1e1","无样本"))
        note="紫色表示记录不足或矛盾。缩略格按图例从左到右优先显示。"
    else:
        legend+=(("#c5d1e1","无检核值"),)
        note="旧图蓝灰色只表示无检核值，无法确认该格有无样本。"
    return legend+(("#eef2f7","区外"),),"黄色表示有检核点但取值失败。"+note+"无检核值处的高程质量未知。"


CSS="""
*{box-sizing:border-box}body{font:15px/1.65 system-ui,'Noto Sans CJK SC',sans-serif;color:#162e42;background:#edf1f5;margin:0}
main{max-width:1050px;padding:4% 5%;margin:auto;background:white}h1,h2,h3{line-height:1.35;color:#112c40;break-after:avoid}
h1{margin:9px 0;font-size:2.05rem}h2{margin:2.5em 0 12px;font-size:1.32rem}header{border-top:5px solid #157677;padding-top:1em}
.tag{color:#157677;font-weight:650}small,.muted,figcaption{font-size:.88em;color:#536879}
.pills,.metrics{display:flex;gap:12px;flex-wrap:wrap;margin:20px 0}
.pills span{padding:4px 9px;border:1px solid #d3e0e6;border-radius:6px;font-size:14px}
.metrics div{min-width:150px;flex:1;padding:14px 18px;background:#f0f6f7;border-top:3px solid #1c8181;overflow-wrap:anywhere}
strong{display:block;color:#135861;font-size:1.7em;line-height:1.45}figure{margin:14px 0;break-inside:avoid}
.map{max-width:100%;margin:auto}.map img{width:100%;display:block}
.scale{display:flex;gap:10px;align-items:center;justify-content:center;font-size:13px;margin-top:5px}
.scale i{height:6px;border:solid #16394c;border-width:0 1.4px 1.4px}
.ramp{display:inline-block;width:140px;height:10px;margin:0 8px}
table{width:100%;border-collapse:collapse;font-size:.89em;margin:12px 0 7px;font-variant-numeric:tabular-nums}
td,th{padding:7px 8px;text-align:left;border-bottom:1px solid #e0e7ed;overflow-wrap:anywhere;vertical-align:top}
th{background:#e6eff2;font-weight:600}tr{break-inside:avoid}tr:nth-child(even){background:#f7f9fa}
a{color:#147474}footer{padding-top:24px;border-top:1px solid #d3dde3;margin-top:32px}
@media print{body{background:white}main{padding:0}body{font-size:10pt}figure img{max-height:90mm;object-fit:contain}
.issues{break-before:page}*{print-color-adjust:exact}}@media(max-width:680px){table{display:block;overflow:auto}body{font-size:14px}}
"""


def html_report(folder,doc):
    def esc(v):
        return html.escape(str(v if v is not None else NA))
    f=facts(doc)
    out=['<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width">',
         '<meta http-equiv="Content-Security-Policy" content="default-src &#39;none&#39;; img-src &#39;self&#39; file:; style-src &#39;unsafe-inline&#39;">',
         '<title>月球测绘质检报告</title><style>',CSS,'</style><main><header>',
         '<div class="tag">月球测绘质检报告　/　'+esc(f["tag"])+'</div><h1>'+esc(f["title"])+"</h1>",
         '<div class="muted">'+esc(f["meta"])+" · "+esc(f["grid"])+'</div></header>','<div class="metrics">']
    out.extend("<div>"+esc(k)+"<strong>"+esc(v)+"</strong></div>" for k,v in f["cards"])
    out.extend(['</div><div class="pills">',*["<span>"+esc(k)+"　"+esc(v)+"</span>" for k,v in f["limits"]],"</div>"])
    if note:=sampling_note(doc):
        out.append("<p>"+esc(note)+"</p>")
    def figure(file):
        shape=doc["map"]
        span,label=scale(doc)
        w=min(820,440*shape["width"]/shape["height"])
        out.append(f'<figure><div class="map" style="width:{w:.2f}px"><img src="quality/{file}.png" alt="月球成果图">'
                   f'<div class="scale"><i style="width:{100*span:.3f}%"></i>{esc(label)}</div></div>')
        if file=="overview" and (empty:=empty_map_note(doc)):
            out.append("<p>"+esc(empty)+"</p>")
        elif file=="overview":
            lo,hi=shape["range"]
            colors=",".join("rgb("+",".join(map(str,t))+")" for t in shape["colors"] or [])
            out.append(f'<p>{fmt(lo,4)} <span class="ramp" style="background:linear-gradient(to right,{colors})"></span>'
                       f' {fmt(hi,4)} {esc(f["unit"])}　深灰为{"无检核值" if doc["scope"]=="sampled" else "缺测"}，浅灰为区外。</p>')
        elif doc["scope"]=="sampled":
            legend,note=sample_legend(doc)
            swatches="　".join(f'<span style="white-space:nowrap"><i style="display:inline-block;width:.85em;'
                              f'height:.85em;background:{color};border:1px solid #a5afbb"></i> {esc(name)}</span>'
                              for color,name in legend)
            out.append(f'<p>{swatches}</p><small>{esc(note)}</small>')
        else:
            out.append('<p>青色有值　·　黄色有风险　·　红色存在缺测　·　浅灰区外。缩略图优先显示缺测。</p>')
        out.append("<figcaption>"+esc(caption(doc))+"</figcaption></figure>")
    def tab(record):
        out.append("<table><thead><tr>"+"".join("<th>"+esc(v)+"</th>" for v in record["head"])+"</tr></thead><tbody>")
        for row in record["rows"]:
            out.append("<tr>"+"".join("<td>"+esc(v)+"</td>" for v in row)+"</tr>")
        out.append("</tbody></table>")
        if record["note"]:
            out.append('<small>'+esc(record["note"])+'</small>')
    figure("overview")
    out.append("<h3>判读范围</h3><ul>"+"".join("<li>"+esc(i)+"</li>" for i in doc["limitations"])+"</ul>")
    if doc["issues"]:
        sampled=doc["scope"]=="sampled"
        title="检核点分布与风险" if sampled else "空间缺口与风险"
        out.append('<h2 class="issues">'+title+'</h2><p>'+esc(issue_note(doc))+"</p>")
        figure("issues")
        if doc["issues"].get("sample_sites"):
            out.append('<p><a href="quality/review-sites.csv">查看全部复核编号与月球投影坐标</a></p>')
        gaps=gap_rows(doc)
        if gaps:
            tab(section("",["编号","位置","格数","投影面积 / m²","行 / 列","标记"],gaps,(),
                        "按面积显示前 15 个连通区。打开同一运行的主图，在全区缺口列表输入编号定位。完整明细见 quality/gaps.csv。"))
            tab(gap_dimensions(doc))
            label="查看全部无检核值区域" if sampled else "查看全部缺口与复核范围"
            out.append('<p><a href="quality/gaps.csv">'+label+'</a></p>')
    for sec in details(doc):
        out.append("<h2>"+esc(sec["title"])+"</h2>")
        tab(sec)
    if group:=doc.get("comparison"):
        out.append('<p><a href="comparison.csv">下载多版对照表</a>')
        if group.get("pairs"):
            out.append('　<a href="comparison-pairs.csv">逐版覆盖与差值</a>')
            if any(_pair_sites(group)):
                out.append('　<a href="comparison-sites.csv">对照位置</a>')
        if any(v["cameras"] for v in group["versions"]):
            out.append('　<a href="comparison-cameras.csv">核对相机与控制网</a>')
        out.append('</p>')
    out.append('<footer><a href="report.json">查看报告数据</a>　<a href="manifest.json">核对文件摘要</a>　'
               '<a href="layers.csv">查看图层目录</a><p>月球参考半径 1,737,400 m · 行列从 0 开始，坐标取像元中心。</p></footer></main></html>')
    (folder/"report.html").write_text("\n".join(out),"utf-8")


def csv_report(folder,doc):
    """Declare exactly these tables for the manifest; never trust a directory listing."""
    registered=set()
    image_runs={r["id"] for r in doc["executions"] if r.get("output_scope")=="images"}
    # Identifiers are never interpolated as formulas by spreadsheet readers.
    def table(name,rows):
        registered.add(name)
        if folder is None:
            return
        with (folder/name).open("x",newline="",encoding="utf-8-sig") as f:
            writer=csv.writer(f)
            scoped=image_runs and name in ("coverage.csv","pair-estimates.csv","selection.csv","selection-groups.csv")
            survey=rows[0].index("survey") if scoped and name!="coverage.csv" else None
            for i,row in enumerate(rows):
                if scoped:
                    row=[*row,"output_scope" if not i else "images" if row[0] in image_runs else "task"]
                    if survey is not None:
                        row.append("prediction_scope" if not i else "task" if row[survey] else "")
                writer.writerow(["'"+v if isinstance(v,str) and v.lstrip().startswith(("=","+","-","@")) else v for v in row])
    keys="file title run id type unit bands sha256".split()
    table("layers.csv",[[*keys[:-1],"source_sha256","values_verified"],
        *[[*[f.get(k) for k in keys],f["proof"]["values_checked"]] for f in doc["files"]]])
    if group:=doc.get("comparison"):
        fields="run version layer band sha256 unit alignment weight_sha256".split()
        metrics="bias rmse mae min max higher lower".split()
        weights="nac shadowcam nac_delta_vs_a shadowcam_delta_vs_a".split()
        table("comparison.csv",[["label",*fields,"intersection_cells","common_cells",*metrics,
            "weighting","weighting_enabled","weight_cells",*weights,"matching"],
            *[[label,*[v.get(k) for k in fields],group["area"],group["common"],
            *[s.get(k) for k in metrics],(v["weighting"] or {}).get("mode"),(v["weighting"] or {}).get("enabled"),
            group["weights"]["cells"] if w else None,*[w.get(k) for k in weights],v.get("matching")]
            for label,v,s,w in _comparisons(group)]])
        if group.get("pairs"):
            first=group["versions"][0]
            counts="area gained lost common neither unassessed outside_b unsupported".split()
            evidence="unfilled lola interpolation reviewed mixed reference unknown".split()
            origins=("a","b","gained","lost")
            changes=[["label","run_a","layer_a","run_b","layer_b","unit","alignment","anchor_cells",
                      *[k+"_cells" for k in counts],*metrics,"fill_sha256_a","fill_sha256_b",
                      *[side+"_"+k+"_cells" for side in origins for k in evidence],
                      "both_unfilled_cells",*["unfilled_"+k for k in metrics]]]
            for i,row in enumerate(group["pairs"],1):
                peer=group["versions"][i]
                clean=row.get("unfilled",{})
                changes.append(["B"+str(i),first["run"],first["layer"],peer["run"],peer["layer"],
                    first["unit"],peer["alignment"],group["anchor_area"],*[row[k] for k in counts],
                    *[row.get(k) for k in metrics],first.get("fill_sha256"),peer.get("fill_sha256"),
                    *[row.get("sources",{}).get(side,{}).get(k) for side in origins for k in evidence],
                    clean.get("common"),*[clean.get(k) for k in metrics]])
            table("comparison-pairs.csv",changes)
            sites=[["B"+str(i),first["run"],first["layer"],group["versions"][i]["run"],
                    group["versions"][i]["layer"],name,r["row"],r["column"],*r["point"],r.get("delta"),first["unit"]]
                    for i,name,r in _pair_sites(group)]
            if sites:
                table("comparison-sites.csv",[["label","run_a","layer_a","run_b","layer_b","class",
                      "a_row0","a_column0","a_x_m","a_y_m","b_minus_a","unit"],*sites])
        extra=[]
        if any(c.get("basis")=="run_bundle" for v in group["versions"] for c in v["cameras"]):
            extra=["basis","left_adjust_sha256","right_adjust_sha256"]
        cameras=[[label,v["run"],v["layer"],i,ref.get("id"),ref.get("solution_sha256"),
                  ref.get("run_id"),ref.get("version"),ref.get("network_sha256"),*[ref.get(k) for k in extra]]
                 for label,v,_,_ in _comparisons(group) for i,ref in enumerate(v["cameras"],1)]
        if cameras:
            table("comparison-cameras.csv",[["label","run","layer","group","camera_solution","solution_sha256",
                                            "control_run","control_version","network_sha256",*extra],*cameras])
    fields="area_pixels valid_pixels missing_pixels coverage_percent largest_gap_m2 resolution_m".split()
    coverage=[["run","step","kind",*fields,"stereo_percent","eligible_percent"]]
    metrics=STATS.split()
    checks=[["run","status","layer","subset",*metrics,"observation_groups","reference",
             "diameter_m","sampling_source","usage","count","valid","outside","edge",
             "missing_cell","missing_neighbour","mask_centre","mask_neighbour"]]
    mosaics=[["run","step","input_1based","input_id","product_id","sha256","blend","band_1based",
              "bit_0based","available_pixels","contributing_pixels"]]
    seams=[["run","step","edges","count","stage","mean_abs_jump","p90_abs_jump","changed_source_pixels"]]
    for run in doc["executions"]:
        for stage in run["history"]:
            r=stage["results"]
            if info:=r.get("contributors"):
                for i,image in enumerate(run["sources"]):
                    mosaics.append([run["id"],stage["id"],i+1,image.get("id"),image.get("product_id"),
                                    image.get("sha256"),info["blend"],i//15+1,i%15,
                                    info["available"][i],info["used"][i]])
            if "raster" in r:
                coverage.append([run["id"],stage["id"],stage["kind"],*[r["raster"].get(k) for k in fields],
                    r.get("fusion",{}).get("stereo",{}).get("coverage_percent"),
                    r.get("display",{}).get("eligible",{}).get("coverage_percent")])
            if tr:=r.get("display",{}).get("transition"):
                stages=[("before",tr["before"])]
                if (pf:=tr.get("profile_filter")) and "initial" in pf:
                    stages.append(("initial",pf["initial"]["after"]))
                stages.append(("after",tr["after"]))
                for phase,values in stages:
                    sample=values or {}
                    seams.append([run["id"],stage["id"],"cross_sensor",tr["edges"],phase,
                                  sample.get("mean"),sample.get("p90"),0])
            if ref:=r.get("display",{}).get("refinement"):
                for key in SEAM_GROUPS:
                    for phase in SEAM_STAGES:
                        sample=ref[key][phase]
                        seams.append([run["id"],stage["id"],key,sample["n"],phase,
                                      sample.get("mean"),sample.get("p90"),ref["changed_pixels"]])
            v=r.get("validation")
            if not v:
                continue
            v=checked_height(v,run.get("laser"))
            def stats(layer,key,values,record=None,valid=None):
                ext="external" in v
                rec=record or {}
                why=rec.get("reasons") or {}
                mask=rec.get("mask_edge") or {}
                sample=values or {}
                if valid is None:
                    valid=sample.get("n")
                if type(valid) is int and valid==0:
                    sample={"n":0,"orbits":0}
                checks.append([run["id"],v["status"],layer,key,
                               *[None if ext and k=="orbits" else sample.get(k) for k in metrics],
                               sample.get("orbits") if ext else None,"external" if ext else "LOLA",
                               v.get("diameter_m"),v.get("sampling_source","unknown"),height_label(run,v["status"]),
                               rec.get("count"),valid,why.get("outside"),why.get("edge"),
                               why.get("missing_cell"),why.get("missing_neighbour"),mask.get("centre"),mask.get("neighbour")])
            for layer in v["layers"]:
                stats(layer["role"],"stats",layer["stats"],layer,layer.get("valid"))
                stats(layer["role"],"all_common",layer["all_common"],valid=v.get("n_common"))
                for k in ("paired","paired_final"):
                    stats(layer["role"],k,layer[k])
            for k,g in v["groups"].items():
                stats("product",k,g["stats"],g,group_valid(v,g))
    table("coverage.csv",coverage)
    if len(mosaics)>1:
        table("mosaic-sources.csv",mosaics)
    if len(seams)>1:
        table("seams.csv",seams)
    pair_rows=[["run","survey","pair_id","left","right","state","predicted_percent",
                "pending_percent","angle_deg","model_sigma_m","direct_percent","dem_percent","backup_for_number","backup_below_percent"]]
    estim_rows=[["run","survey","subset","repeat","predicted_percent","predicted_disjoint_percent",
                 "measured_repeat_percent","measured_disjoint_percent","stereo_percent","complete_percent",
                 "preflight","preflight_percent","preflight_repeat","same_settings","same_surface",
                 "online_version","online_percent","online_repeat","direct_percent","interpolation_percent","lola_percent",
                 "at_least_two_pairs","at_least_two_disjoint_pairs","predicted_basis","preflight_basis","online_basis"]]
    group_rows=[["run","source_run","camera","survey","pairs","subset","target_changed","repeat",
                 "basis","predicted_percent","area_pixels","retained_percent","retained_disjoint_percent",
                 "union_stereo_percent","union_direct_percent","union_complete_percent"]]
    for run in doc["executions"]:
        if e:=run.get("selection_evidence"):
            obs=e.get("observed",{})
            if "batches" in e:
                for part in e["batches"]:
                    f=part.get("forecast",{})
                    s=f.get("settings",{})
                    actual=part.get("retained",{})
                    group_rows.append([run["id"],part["run"],part["camera"],f.get("hash")," ".join(part["selected"]),
                         part.get("subset"),part.get("target_changed"),s.get("repeat",actual.get("repeat",e["repeat"])),
                         s.get("repeat_basis","pairs") if f else None,f.get("predicted"),actual.get("area_pixels"),
                         actual.get("repeat_percent"),actual.get("disjoint_percent"),
                         obs.get("stereo_percent"),obs.get("direct_percent"),obs.get("complete_percent")])
                continue
            pre,online=e.get("preflight",{}),e.get("online",{})
            estim_rows.append([run["id"],e["hash"],bool(e.get("subset")),e["settings"]["repeat"],
                               e["predicted"],e["disjoint"],obs.get("repeat_percent"),obs.get("disjoint_percent"),
                               obs.get("stereo_percent"),obs.get("complete_percent"),
                               pre.get("hash"),pre.get("coverage"),pre.get("repeat"),
                               pre.get("settings_equal"),pre.get("terrain_equal"),online.get("version"),
                               online.get("coverage"),online.get("repeat"),obs.get("direct_percent"),
                               obs.get("interpolation_percent"),obs.get("lola_percent"),obs.get("multiple_percent"),
                               obs.get("disjoint_multiple_percent"),e["settings"].get("repeat_basis","pairs"),
                               pre.get("repeat_basis","pairs") if pre else "",online.get("repeat_basis","pairs") if online else ""])
            if "original_count" not in e:
                for row in e["pairs"]:
                    pair_rows.append([run["id"],e["hash"],row["id"],*row["scenes"],row["status"],
                                      row["expected"],row["unknown"],row["angle"],row["sigma"],row["direct"],row["dem"],
                                      row.get("primary"),row.get("backup_below")])
    if len(group_rows)>1:
        table("selection-groups.csv",group_rows)
    if len(pair_rows)>1:
        table("pair-estimates.csv",pair_rows)
    if len(estim_rows)>1:
        table("selection.csv",estim_rows)
    if doc.get("planar"):
        p=doc["planar"]
        fields="n mean median mae rmse nmad p90 p95 minimum maximum max_abs".split()
        summary=[["inspection_id","evidence","subset","total","paired","component","limit_m","over",*fields]]
        for key,_,st in _planar_groups(p):
            for k in ("east","north","radial"):
                summary.append([p["id"],p["evidence"],key,st["total"],st["n"],k,p["limit_m"],st["over"],
                                *[st[k].get(a) for a in fields]])
        table("planar.csv",summary)
        if p.get("distribution"):
            table("planar-regions.csv",[["row","column","in_region","valid","rmse_m","over"],
                  *[[i//4+1,i%4+1,v["in_region"],v["n"],v["rmse_m"],v["over"]]
                    for i,v in enumerate(p["distribution"])]])
        if p.get("rows"):
            columns=("index id status column row image_x image_y lon_deg lat_deg sigma_xy_m ref_column ref_row "
                     "ref_x ref_y east_m north_m radial_m over sensor product terrain light quality").split()
            from itertools import chain
            table("quality/planar-points.csv",chain([columns],([r.get(k) for k in columns] for r in p["rows"])))
    if len(checks)>1:
        table("height.csv",checks)
    if doc.get("issues"):
        table("quality/reasons.csv",[["code","bit","pixels","title","action"],
             *[[k,v["bit"],doc["issues"]["totals"][k],v["title"],v["action"]] for k,v in doc["reasons"].items()]])
    return registered


def write(folder,doc,pdf):
    (folder/"report.json").write_text(json.dumps(doc,ensure_ascii=False,allow_nan=False,indent=2)+"\n","utf-8")
    html_report(folder,doc)
    csv_report(folder,doc)
    if pdf:
        from .delivery_pdf import render
        render(folder,doc)
