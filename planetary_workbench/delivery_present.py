"""One rendering model for the desktop, printable report, offline HTML and CSV."""
import csv
import html
import math
import json
from datetime import datetime

from .result_report import STATS,KINDS

MODES={"dem":"立体重建","stereo_dom":"立体与正射","dom":"正射镶嵌","mosaic":"镶嵌",
       "ortho":"参考 DEM 正射","geometry":"球面校正","terrain_fusion":"多像对 DEM 融合",
       "height_check":"高程检验","final_ortho":"最终地形正射","dom_fusion":"DOM 融合"}
EVIDENCE={"tuning":"调参验证","reused":"重复使用检查组","correlated":"相关检核",
          "held_out":"留出组检核","not_evaluated":"未检验"}
GROUPS={"stereo":"纯立体","interpolation":"插值补缺","lola":"LOLA 补缺","mixed":"混合支撑",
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


def primary_data(doc):
    a=doc["primary"]
    run=doc["executions"][0]
    step=next(x for x in run["history"] if x["id"]==a["step"])
    return a,run,step["results"]


def facts(doc):
    a,r,step=primary_data(doc)
    q=doc["map"]
    g=r["grids"][a["grid"]]
    c=doc["coverage"]
    status=doc["status"]
    assessment=step.get("validation")
    main="检核格占比" if assessment else "有值完整率"
    estimate=c.get("complete_percent")
    measured=100*q["valid"]/q["area"] if q.get("area") else None
    if measured is not None:
        estimate=measured
    cards=[(main,pct(estimate)),("有值格数",fmt(q["valid"])),("格距",fmt(g["resolution_m"],4)+" m")]
    if assessment:
        info=assessment["layers"][0]
        cards[1]=("可用检核点",fmt(info.get("valid")))
        stat=info["stats"] or {}
        cards[2]=("高差 RMSE",fmt(stat.get("rmse"),3)+" m" if stat else "未检验")
    elif c.get("stereo_percent") is not None and step.get("fusion"):
        cards[1]=("纯立体覆盖",pct(c["stereo_percent"]))
    elif c.get("eligible_percent") is not None:
        cards[1]=("可用来源覆盖",pct(c["eligible_percent"]))
    limits=[("生产运行",STATUS.get(status["run"],status["run"])),("覆盖目标",state(status["coverage"])),
            ("最大空洞",state(status["gap"])),("独立绝对精度","未验证")]
    if assessment:
        limits[1:3]=[("数据用途",EVIDENCE.get(status["evidence"],"未检验")),("共同有效点数",fmt(assessment.get("n_common")))]
    name=MODES.get(r["mode"],r["mode"])
    unit=UNITS.get(a["unit"],a["unit"])
    proj=("月球南极" if "South" in g["name"] else "月球北极" if "North" in g["name"] else "月球等距圆柱")
    when=datetime.fromisoformat(doc["produced_at"]).astimezone()
    tag=KINDS.get(a["kind"],a["kind"])
    if tag==name:
        tag="运行质检"
    return dict(name=name,title=a["title"],tag=tag,
                grid=f"{proj} · {fmt(g['width'])} × {fmt(g['height'])} · {fmt(g['resolution_m'],4)} m/像元",
                unit=unit,cards=cards,limits=limits,meta=f"运行 {r['id'][:12]} · 任务版本 {r['revision']} · {when:%Y-%m-%d %H:%M %z}")


def section(title,head,rows,weights,note=""):
    return dict(title=title,head=head,rows=rows,weights=weights,note=note)


def gap_rows(doc):
    items=[]
    for p in doc["sample_issues"]:
        tags=[doc["reasons"][key]["title"] for key in p["reasons"].split("|") if key]
        items.append(["#"+str(p["gap_id"]),"触边" if p["edge"] else "内洞",fmt(p["pixels"]),
                      fmt(p["area_m2"]),str(p["row0"])+" / "+str(p["col0"]),"、".join(tags)])
    return items


def _planar_groups(p):
    labels={"nac":"NAC","shadowcam":"ShadowCam","unknown":"未知","light":"光照","shadow":"阴影",
            "observed":"无补缺标记","lola":"LOLA 补缺","interpolation":"插值地形",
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
    note+=f"方向按参照点真东、真北。图幅 16 个分区中 {sum(n>0 for n in p['cells'])} 个有检查点。"
    if p["limit_m"] is not None:
        note+=f"超过 {fmt(p['limit_m'],3)} m 的有 {p['stats']['over']} 点。"
    if p["target_m"] is not None:
        decision={True:"仅该样本符合",False:"样本超限",None:"未判定"}[p["meets_sample_target"]]
        note+=f"目标平面 RMSE 为 {fmt(p['target_m'],3)} m，{decision}。"
    note+="全区独立绝对精度未判定。"+"".join(p["reasons"])
    return section("平面检验 · "+titles[p["evidence"]],["分组","有效 / 总数","东偏差","北偏差","RMSE","P90","P95","最大值"],
        rows,[20,14,11,11,11,11,11,11],note+"单位均为米。记录 "+p["id"][:12]+"。")


def _selection_sections(run):
    data=run["selection_evidence"]
    o=data["settings"]
    n=o["repeat"]
    short=run["id"][:8]
    rows=[["平差后抽样",pct(data["predicted"]),pct(data["disjoint"]),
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
    yield section("选片与覆盖 · "+short,["依据",f"至少 {n} 对",f"互不共景 ≥ {n} 对","范围"],
                  rows,[1.3,1.1,1.5,1.9],note)
    if not obs:
        rows=[[(f"主对 {p['primary']} 的备用 · " if p.get("primary") else "")+" ＋ ".join(p["scenes"]),
               pct(p["expected"]),pct(p["direct"]),pct(p["dem"])]
              for p in data["pairs"]]
        yield section("逐对实算 · "+short,["同源立体像对","预计通过","直接落点","DEM 有值"],
                      rows,[2.8,1,1,1],"共景可能共享误差。各对覆盖不可相加，未完成或失效的像对不计实算。")


def site_sections(field):
    if not field.get("sample_sites"):
        return []
    groups=[[k,info["title"],fmt(info["windows"]),fmt(info["pixels"])] for k,info in sorted(field["review"].items())]
    locations=[]
    for row in field["sample_sites"]:
        metric=(fmt(row["metric"],3)+" "+row["unit"]) if row["metric"] is not None else "未记录" if row["unit"] else "按格数"
        status="缺测" if row["missing"] else "有值"
        if row["verdict"]:
            status+=" · "+row["verdict"]
        locations.append([row["site_id"],str(row["row0"])+" / "+str(row["col0"]),fmt(row["pixels"]),metric,status])
    note="每类列前 3 个。行列从 0 开始，按原格中心定位。高差为 NAC 减 ShadowCam，接缝跳变以显示灰阶计。候选高程未采用。"
    note+="在同一运行的全区「定位风险区域」输入编号。完整位置、坐标与范围见 quality/review-sites.csv。"
    return [section("风险复核区",["类别代码","依据","区域数","标记格数"],groups,[1.4,2.2,1,1],
                   "按原图每边最多 64 格分区，同格可有多项标记。缺测且涉及高差冲突 "+fmt(field.get("missing_conflicts"))+" 格。复核区编号与缺口编号分开使用。"),
            section("复核位置与证据",["复核编号","行 / 列","区内标记","代表值","该格状态"],locations,[1.4,1.1,.9,1.1,1.9],note)]


def details(doc):
    out=[]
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
            out.append(section("问题依据与处理建议",["问题","格数","建议"],acts,[1.6,.8,3],note))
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
            if conflicts:=data.get("rematch_conflicts"):
                keys="original remaining with_stereo without_stereo new_inside new_outside".split()
                out.append(section("指定高差冲突复查",["原冲突","仍冲突","已消退且有立体值","已消退但仍无值","框内新增","框外新增"],
                    [[fmt(conflicts[k]) for k in keys]],[1,1,2,2,1,1],
                    "按所选冲突标记复查。冲突消退可能源于某侧量测丢失。有值按未补缺的纯立体 DEM 判断，未独立验证精度。"))
            weighting=data.get("fusion",{}).get("weighting")
            if weighting:
                counts=weighting["counts"]
                rows=[["局部调权",fmt(counts["local"])],["沿用模型权重",fmt(counts["baseline"])],
                      ["NAC 候选",fmt(counts["candidate_nac"])],["ShadowCam 候选",fmt(counts["candidate_shadowcam"])],
                      ["建议复核",fmt(counts["review_nac"]+counts["review_shadowcam"])],
                      ["冲突未决",fmt(counts["unresolved"])]]
                calibration=run.get("weight_source",{}).get("calibration")
                origin="对称先验"
                if calibration:
                    origin=f"调参组 {fmt(calibration['orbits'])} 轨 {fmt(calibration['points'])} 个共同光斑"
                    origin+="，样本不足，退回对称先验" if calibration["fallback"] else "，按轨等权"
                status="" if weighting["enabled"] else "支撑不足，使用原权重。"
                out.append(section("双源 DEM 局部调权试验 · "+short,["分区","格数"],rows,[3,1],
                    f"{status}{origin}，NAC 先验 {fmt(weighting['prior'],4)}。"
                    "仅对一致共区调权。冲突候选未用于立体或补缺。调参高差不能证明独立精度。"))
            validation=data.get("validation")
            if validation:
                rows=[]
                def line(label,count,stats):
                    st=stats or {}
                    rows.append([label,fmt(count)]+[fmt(st.get(k),3) for k in ("n","orbits","bias","rmse","nmad","p90","p95")])
                for layer in validation["layers"]:
                    line(layer["label"],layer["count"],layer["stats"])
                    line("共同 · "+layer["label"],validation["n_common"],layer["all_common"])
                for key,group in validation["groups"].items():
                    line(GROUPS.get(key,key),group["count"],group["stats"])
                note=EVIDENCE.get(validation["status"],"未检验")+"。高差为 DEM 减 LOLA，单位为米。P90 和 P95 使用绝对误差。"
                out.append(section("高程分组检验 · "+short,
                    ["分组","候选","有效","轨道","偏差","RMSE","NMAD","P90","P95"],
                    rows,[1.75,1,1,.74,.94,1,1,.85,.85],note))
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
                             state(k["coverage_ok"]),state(k["gap_ok"])])
            out.append(section("生产目标核验 · "+short,["步骤","格距 / m","覆盖","规定次数覆盖","覆盖目标","最大空洞"],
                    rows,[1.6,1,1,1.2,1,1],"目标覆盖 "+pct(run["targets"].get("coverage"))+
                    "，最低次数 "+fmt(run["targets"].get("repeat"))+"。精度需要独立检核。"))
    steps=[]
    for run in doc["executions"]:
        for k in run["history"]:
            raster=k["results"].get("raster")
            if raster:
                steps.append([run["id"][:8],k["id"],KINDS.get(k["kind"],k["kind"]),fmt(raster.get("valid_pixels")),
                              pct(raster.get("coverage_percent")),fmt(raster.get("resolution_m"),4)])
    if steps:
        out.append(section("各阶段原格统计",["运行","步骤","成果","有值格数","完整率","格距 / m"],steps,[1,1.7,1.3,1.1,1,1],
            "高程检验步骤表示检核格分布。其他步骤按各自冻结格网统计，不能跨步骤累加。"))
    provenance=[]
    for r in doc["executions"]:
        provenance.append(["运行",r["id"],r["plan_sha256"][:24]])
        if r.get("camera"):
            provenance.append(["相机",r["camera"].get("id",NA),r["camera"].get("solution_sha256","")[:24]])
        if r.get("network_sha256"):
            provenance.append(["控制网",r["camera"].get("version",NA),r["network_sha256"][:24]])
        if r.get("laser"):
            provenance.append(["激光分组",r["laser"].get("purpose",NA),r["laser"].get("reviewed","")[:24]])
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


def caption(doc):
    hints=[]
    info=doc["map"]
    if info["step"]>1:
        hints.append("每图格最多汇总 "+str(info["step"])+" × "+str(info["step"])+" 个原格")
    if info["north_deg"] is not None:
        hints.append("图心真北相对图上方向顺时针 "+fmt(info["north_deg"]%360,1)+"°")
    else:
        hints.append("极点处方位未定义")
    return " · ".join([*hints,"比例尺取图心东西方向"])


def issue_note(doc):
    d=doc["issues"]
    q=d["gap"]
    name="无检核值" if doc["scope"]=="sampled" else "缺测"
    return (f"{name} {fmt(d['missing'])} 格 · {fmt(q['count'])} 个连通区 · 内洞 {fmt(q['interior'])} 个 · "
            f"有值风险 {fmt(d['valid_risk'])} 格")


CSS="""
*{box-sizing:border-box}body{font:15px/1.65 system-ui,'Noto Sans CJK SC',sans-serif;color:#162e42;background:#edf1f5;margin:0}
main{max-width:1050px;padding:4% 5%;margin:auto;background:white}h1,h2,h3{line-height:1.35;color:#112c40;break-after:avoid}
h1{margin:9px 0;font-size:2.05rem}h2{margin:2.5em 0 12px;font-size:1.32rem}header{border-top:5px solid #157677;padding-top:1em}
.tag{color:#157677;font-weight:650}small,.muted,figcaption{font-size:.88em;color:#536879}
.pills,.metrics{display:flex;gap:12px;flex-wrap:wrap;margin:20px 0}
.pills span{padding:4px 9px;border:1px solid #d3e0e6;border-radius:6px;font-size:14px}
.metrics div{min-width:150px;flex:1;padding:14px 18px;background:#f0f6f7;border-top:3px solid #1c8181}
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
    def figure(file):
        shape=doc["map"]
        span,label=scale(doc)
        w=min(820,440*shape["width"]/shape["height"])
        out.append(f'<figure><div class="map" style="width:{w:.2f}px"><img src="quality/{file}.png" alt="月球成果图">'
                   f'<div class="scale"><i style="width:{100*span:.3f}%"></i>{esc(label)}</div></div>')
        if file=="overview":
            lo,hi=shape["range"]
            colors=",".join("rgb("+",".join(map(str,t))+")" for t in shape["colors"] or [])
            out.append(f'<p>{fmt(lo,4)} <span class="ramp" style="background:linear-gradient(to right,{colors})"></span>'
                       f' {fmt(hi,4)} {esc(f["unit"])}　深灰为{"无检核值" if doc["scope"]=="sampled" else "缺测"}，浅灰为区外。</p>')
        elif doc["scope"]=="sampled":
            out.append('<p>青色已检核　·　红色高差超限　·　黄色光斑未能取值　·　蓝灰未抽样　·　浅灰区外。未检区的高程质量未知。</p>')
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
        out.append('<h2 class="issues">空间缺口与风险</h2><p>'+esc(issue_note(doc))+"</p>")
        figure("issues")
        if doc["issues"].get("sample_sites"):
            out.append('<p><a href="quality/review-sites.csv">查看全部复核编号与月球投影坐标</a></p>')
        gaps=gap_rows(doc)
        if gaps:
            tab(section("",["编号","位置","格数","投影面积 / m²","行 / 列","标记"],gaps,(),
                        "按面积显示前 15 个连通区。打开同一运行的主图，在全区缺口列表输入编号定位。完整明细见 quality/gaps.csv。"))
    for sec in details(doc):
        out.append("<h2>"+esc(sec["title"])+"</h2>")
        tab(sec)
    out.append('<footer><a href="report.json">查看报告数据</a>　<a href="manifest.json">核对文件摘要</a>　'
               '<a href="layers.csv">查看图层目录</a><p>月球参考半径 1,737,400 m · 行列从 0 开始，坐标取像元中心。</p></footer></main></html>')
    (folder/"report.html").write_text("\n".join(out),"utf-8")


def csv_report(folder,doc):
    # Identifiers are never interpolated as formulas by spreadsheet readers.
    def table(name,rows):
        with (folder/name).open("x",newline="",encoding="utf-8-sig") as f:
            writer=csv.writer(f)
            for row in rows:
                writer.writerow(["'"+v if isinstance(v,str) and v.lstrip().startswith(("=","+","-","@")) else v for v in row])
    keys="file title run id type unit bands sha256".split()
    table("layers.csv",[[*keys[:-1],"source_sha256","values_verified"],
        *[[*[f.get(k) for k in keys],f["proof"]["values_checked"]] for f in doc["files"]]])
    fields="area_pixels valid_pixels missing_pixels coverage_percent largest_gap_m2 resolution_m".split()
    coverage=[["run","step","kind",*fields,"stereo_percent","eligible_percent"]]
    metrics=STATS.split()
    checks=[["run","status","layer","subset",*metrics]]
    seams=[["run","step","edges","count","stage","mean_abs_jump","p90_abs_jump","changed_source_pixels"]]
    for run in doc["executions"]:
        for stage in run["history"]:
            r=stage["results"]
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
            def stats(layer,key,values):
                checks.append([run["id"],v["status"],layer,key,*[(values or {}).get(k) for k in metrics]])
            for layer in v["layers"]:
                for k in ("stats","all_common","paired","paired_final"):
                    stats(layer["role"],k,layer[k])
            for k,g in v["groups"].items():
                stats("product",k,g["stats"])
    table("coverage.csv",coverage)
    if len(seams)>1:
        table("seams.csv",seams)
    pair_rows=[["run","survey","pair_id","left","right","state","predicted_percent",
                "pending_percent","angle_deg","model_sigma_m","direct_percent","dem_percent","backup_for_number","backup_below_percent"]]
    estim_rows=[["run","survey","subset","repeat","predicted_percent","predicted_disjoint_percent",
                 "measured_repeat_percent","measured_disjoint_percent","stereo_percent","complete_percent",
                 "preflight","preflight_percent","preflight_repeat","same_settings","same_surface",
                 "online_version","online_percent","online_repeat","direct_percent","interpolation_percent","lola_percent",
                 "at_least_two_pairs","at_least_two_disjoint_pairs"]]
    for run in doc["executions"]:
        if e:=run.get("selection_evidence"):
            obs=e.get("observed",{})
            pre,online=e.get("preflight",{}),e.get("online",{})
            estim_rows.append([run["id"],e["hash"],bool(e.get("subset")),e["settings"]["repeat"],
                               e["predicted"],e["disjoint"],obs.get("repeat_percent"),obs.get("disjoint_percent"),
                               obs.get("stereo_percent"),obs.get("complete_percent"),
                               pre.get("hash"),pre.get("coverage"),pre.get("repeat"),
                               pre.get("settings_equal"),pre.get("terrain_equal"),online.get("version"),
                               online.get("coverage"),online.get("repeat"),obs.get("direct_percent"),
                               obs.get("interpolation_percent"),obs.get("lola_percent"),obs.get("multiple_percent"),
                               obs.get("disjoint_multiple_percent")])
            if "original_count" not in e:
                for row in e["pairs"]:
                    pair_rows.append([run["id"],e["hash"],row["id"],*row["scenes"],row["status"],
                                      row["expected"],row["unknown"],row["angle"],row["sigma"],row["direct"],row["dem"],
                                      row.get("primary"),row.get("backup_below")])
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
        if p.get("rows"):
            columns=("index id status column row image_x image_y lon_deg lat_deg sigma_xy_m ref_column ref_row "
                     "ref_x ref_y east_m north_m radial_m over sensor product terrain light quality").split()
            table("quality/planar-points.csv",[columns,*[[r.get(k) for k in columns] for r in p["rows"]]])
    if len(checks)>1:
        table("height.csv",checks)
    if doc.get("issues"):
        table("quality/reasons.csv",[["code","bit","pixels","title","action"],
             *[[k,v["bit"],doc["issues"]["totals"][k],v["title"],v["action"]] for k,v in doc["reasons"].items()]])


def write(folder,doc,pdf):
    (folder/"report.json").write_text(json.dumps(doc,ensure_ascii=False,allow_nan=False,indent=2)+"\n","utf-8")
    html_report(folder,doc)
    csv_report(folder,doc)
    if pdf:
        from .delivery_pdf import render
        render(folder,doc)
