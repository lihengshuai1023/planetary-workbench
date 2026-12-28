"""Freeze fit tracks, build the same direct graph for every solver and check its output."""
from collections import Counter,defaultdict
from datetime import datetime, timezone
import math
import re

from .camera_native import require_private
from .domain import ValidationError
from .selection_bridges import topology

DEFAULTS=dict(mode="joint",anchors=[],surface_index=None,angles_sigma=.01,twist=False,
              reject=True,rejection_multiplier=3.,max_iterations=50,tolerance=1e-6,
              huber_m=2.5,roundtrip_px=.25,projection="auto")


class MeasurementProblem(ValidationError):
    """Structured links back to the frozen observations of an unsuccessful solve."""
    def __init__(self, message, indices, tracks=None, affected=()):
        super().__init__(message)
        self.review = dict(scenes=sorted(indices), measures=[])
        for code,i in affected:
            peers=sorted(b if i==a else a for a,b in tracks[code]["edges"] if i in (a,b))
            self.review["measures"].append(dict(track=code,index=i,peer=peers[0] if peers else None))
            if len(self.review["measures"])>=25:
                break


def options(payload,n):
    if not isinstance(payload,dict) or set(payload)-DEFAULTS.keys()-{"height","surface_model"}:
        raise ValidationError("请核对联合平差参数")
    o={**DEFAULTS,**payload}
    if "surface_model" in payload and (payload["surface_model"]!="lola128" or o["surface_index"] is not None
                                         or "height" in payload):
        raise ValidationError("本机 LOLA 地形仅用于 Jigsaw 方案，请勿同时指定另一景的形状面")
    if "height" in payload:
        from .height_solution import parameters
        o["height"]=parameters(payload["height"])
        if o["twist"] is not False:
            raise ValidationError("仅高程约束的相机姿态固定，请关闭扭转角求解")
    def index(i):
        return type(i) is int and 0<=i<n
    anchors=o["anchors"]
    if (not isinstance(anchors,list) or len(anchors)>n or not all(map(index,anchors))
            or len(set(anchors))!=len(anchors)):
        raise ValidationError("每个网最多一景锚片，请按当前控制网编号选择")
    if (o["mode"] not in ("joint","sensor","components") or
            o["projection"] not in ("auto","south","north","local") or
            o["surface_index"] is not None and not index(o["surface_index"]) or
            type(o["twist"]) is not bool or type(o["reject"]) is not bool or
            type(o["max_iterations"]) is not int or not 2<=o["max_iterations"]<=200):
        raise ValidationError("请核对解算分组、形状面及迭代次数（2–200）")
    for key,title,lo,hi in [("angles_sigma","相机角度先验（度）",1e-7,10),
                          ("rejection_multiplier","剔除倍数",1,50),("tolerance","收敛阈值",1e-12,.01),
                          ("huber_m","平移稳健尺度（米）",.001,1e5),("roundtrip_px","往返误差上限（像素）",.0001,1.)]:
        if type(o[key]) not in (int,float) or not lo<=o[key]<=hi:
            raise ValidationError(f"{title} 请填 {lo}–{hi}")
    return o


def tracks(net):
    """Expand legacy coordinates once, never fabricate an endpoint from the other camera."""
    from .control_reference import verify_unique
    from .control_measurements import verify_pixel_roles
    edits=net.get("overrides",{})
    verify_unique(edits)
    verify_pixel_roles(edits, net["points"])
    direct=defaultdict(list)
    for pair in net["pairs"]:
        for row in pair["matches"]:
            if row[6] and not row[7]:
                direct[row[6]].append((pair["left"],pair["right"]))
    result={}
    for p in net["points"]:
        k=p["id"]
        if k in edits and edits[k]["status"]!="fit":
            raise ValidationError(f"{k} 是留出或停用轨迹，不能用于求解")
        result[k]=dict(purpose="fit",sl={i:(x,y) for i,x,y in p["measures"]},edges=direct[k])
    for k,t in edits.items():
        if t["status"] in ("tune","check"):
            sl={m["index"]:(m["sample"],m["line"]) for m in t["measures"] if m["active"]}
            result[k]=dict(purpose=t["status"],sl=sl,edges=[(a,b) for a,b in t["links"] if a in sl and b in sl])
        if k in result:
            result[k].update(window=t.get("window",""),reference=t.get("reference"),ground=t.get("ground"),
                    covariance={m["index"]:(m["sigma_x"],m["sigma_y"],m["rho"]) for m in t["measures"] if m["active"]},
                    weighted=any(m["active"] and (m["sigma_x"],m["sigma_y"],m["rho"])!=(1.,1.,0.) for m in t["measures"]))
    for code,t in result.items():
        single=len(t["sl"])==1 and (t.get("ground") or {}).get("kind")=="xyz"
        if not single and (not t["edges"] or topology(t["sl"],t["edges"])["count"]!=1):
            raise ValidationError(f"{code} 的直接量测连接不完整，请检查停用状态")
    return result


def partition(observations,cameras,opts):
    """Use only fit observations, and direct within-sensor evidence for separate solutions."""
    links=defaultdict(list)
    for k,t in observations.items():
        if t["purpose"]!="fit":
            continue
        for a,b in t["edges"]:
            if opts["mode"]!="sensor" or cameras[a]["sensor"]==cameras[b]["sensor"]:
                links[a,b].append(k)
    external={k:t for k,t in observations.items() if t["purpose"]=="fit" and t.get("ground")}
    source=opts.get("height",{}).get("controls","laser")
    if external and source=="laser":
        raise ValidationError("拟合轨迹中含外部地控。请将相机模型切换为月固平移，并选择外部地控或联合约束")
    if not external and source in ("external","combined"):
        raise ValidationError("没有可用于拟合的外部地控，请在原图量测中录入或从 CSV 导入")
    groups=topology(range(len(cameras)),links)
    if groups["count"]>1 and opts["mode"]=="joint":
        raise ValidationError(f"拟合量测分成 {groups['count']} 组，请增加实测桥接点，或选按连通组分别解算")
    plans=[]
    isolated=[]
    for scene_ids in groups["components"]:
        if len(scene_ids)==1:
            isolated.extend(scene_ids)
            continue
        subset=defaultdict(list)
        for (a,b),keys in links.items():
            if a in scene_ids:
                for key in keys:
                    subset[key].append((a,b))
        used={}
        counts=Counter()
        for key,edges in subset.items():
            nodes={i for e in edges for i in e}
            # A track connected only through a third, removed sensor is not
            # evidence for a same-sensor link in a split solve.
            if topology(nodes,edges)["count"]!=1:
                continue
            used[key]=sorted(nodes)
            counts.update(nodes)
        if any(counts[i]<3 for i in scene_ids):
            raise ValidationError("第 "+"、".join(str(i+1) for i in scene_ids if counts[i]<3)+" 景不足 3 个拟合点，请先增补分散的同名点")
        anchors=set(opts["anchors"])&set(scene_ids)
        if len(anchors)>1:
            raise ValidationError("同一连通组只能选择一个锚景，请取消多余的勾选")
        anchor=next(iter(anchors)) if anchors else max(scene_ids,key=lambda i:counts[i])
        # Surveyed 3D coordinates can constrain one image. They never
        # supply fictitious links, votes for an anchor or missing tie support.
        for key,t in external.items():
            if len(t["sl"])==1 and next(iter(t["sl"])) in scene_ids:
                used[key]=list(t["sl"])
                counts.update(used[key])
        if source=="external" and not any(k in used for k in external):
            raise ValidationError(f"第 {scene_ids[0]+1} 景所在分网没有外部地控，请补点或改用整网")
        plans.append(dict(ids=scene_ids,anchor=anchor,automatic=not anchors,tracks=used,
                          count=len(used),measures=sum(counts.values()),
                          edges=len({e for k in used for e in subset[k]})))
    absent=external.keys()-set().union(*(set(g["tracks"]) for g in plans))
    if absent:
        raise ValidationError(f"地控 {min(absent)} 未进入任何拟合组。请核实该景连通性和分网方式")
    if not plans:
        raise ValidationError("没有可求解的拟合组，请补充同名点或改用联合解")
    if set(isolated)&set(opts["anchors"]):
        raise ValidationError("孤立景不能作为锚景，请取消或增补量测")
    return plans,isolated


def pvl(group,observations,serial):
    stamp=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    rows=["Object = ControlNetwork","  NetworkId = LunarTie","  TargetName = MOON","  UserName = Workbench",
          "  Created = "+stamp,"  LastModified = "+stamp,'  Description = "Independent native fit measurements"',
          "  Version = 5"]
    mapping={}
    for n,(key,ids) in enumerate(group["tracks"].items(),1):
        point=f"P{n:07d}"
        mapping[point]=key
        t=observations[key]
        ref=t.get("reference") if t.get("reference") in ids else ids[0]
        rows.extend(["  Object = ControlPoint","    PointType = Free","    PointId = "+point,
                     "    ChooserName = Workbench","    DateTime = "+stamp])
        for i in sorted(ids,key=lambda i:i!=ref):
            x,y=t["sl"][i]
            s,l=format(x+1,".15f"),format(y+1,".15f")
            rows.extend(["    Group = ControlMeasure","      SerialNumber = "+serial[i],
                         "      MeasureType = RegisteredSubPixel","      ChooserName = Workbench",
                         "      DateTime = "+stamp,"      Sample = "+s,"      Line = "+l,
                         "      AprioriSample = "+s,"      AprioriLine = "+l])
            if i==ref:
                rows.append("      Reference = True")
            rows.append("    End_Group")
        rows.append("  End_Object")
    return "\n".join(rows+["End_Object","End",""]),mapping


def solve(runtime,folder,paths,serial,group,observations,opts):
    text,keys=pvl(group,observations,serial)
    (folder/"input.pvl").write_text(text,encoding="ascii")
    (folder/"images.lis").write_text("".join(paths[i].name+"\n" for i in group["ids"]),encoding="ascii")
    (folder/"held.lis").write_text(paths[group["anchor"]].name+"\n",encoding="ascii")
    tool=lambda name,args:runtime.tool(folder,name,args)
    tool("cnetpvl2bin",["from=input.pvl","to=input.net"])
    qa=tool("cnetcheck",["fromlist=images.lis","cnet=input.net","prefix=qa_"])
    if not re.search(r"\bIslands\s*=\s*1\b",qa):
        raise ValidationError("ISIS 量测网未通过单连通组检查，请检查实际序列号和桥接点")
    for i in group["ids"]:
        require_private(paths[i])
    args=["fromlist=images.lis","cnet=input.net","onet=updated.net","heldlist=held.lis",
          "file_prefix=solve_","camsolve=angles","twist="+("yes" if opts["twist"] else "no"),
          "overexisting=yes","spsolve=none","radius=no","camera_angles_sigma="+str(opts["angles_sigma"]),
          "outlier_rejection="+("yes" if opts["reject"] else "no")]
    if opts["reject"]:
        args.append("rejection_multiplier="+str(opts["rejection_multiplier"]))
    args.extend(["maxits="+str(opts["max_iterations"]),"sigma0="+str(opts["tolerance"]),
                 "imagescsv=yes","output_csv=yes","residuals_csv=yes","update=yes",
                 "errorpropagation=no","-verbose","-log=solve.pvl"])
    log=tool("jigsaw",args)
    if not re.search(r"\bConverged\s*=\s*TRUE\b",log,re.I):
        raise MeasurementProblem("Jigsaw 未收敛，未发布改正相机。请复核弱连接、形状面与角度先验",group["ids"])
    tool("cnetbin2pvl",["from=updated.net","to=updated.pvl"])
    return log,keys,args

def validate_solution(folder,group,observations,serial,log,keys):
    """Cross-check every residual and recompute support *after* outlier rejection."""
    import csv
    def final(name):
        found=re.findall(r"\b"+name+r"\s*=\s*([+0-9.eE-]+)",log)
        if not found or not math.isfinite(float(found[-1])):
            raise ValidationError(f"Jigsaw 缺少求解诊断 {name}")
        return float(found[-1])
    iterations=re.findall(r'Group\s*=\s*"Iteration(\d+): Final"',log)
    if not iterations or "Camera pointing updated" not in log:
        raise ValidationError("没有找到收敛迭代或相机指向更新的记录")
    expected={(k,i) for k,indices in group["tracks"].items() for i in indices}
    names={serial[i]:i for i in group["ids"]}
    accepted=defaultdict(set)
    rejected=set()
    residuals=[]
    with (folder/"solve__residuals.csv").open(encoding="utf8",newline="") as f:
        reader=csv.reader(f)
        for _ in range(3):
            next(reader,None)
        for row in reader:
            if not row:
                continue
            if len(row) not in (10,11) or row[0] not in keys or row[2] not in names:
                raise ValidationError("平差残差表点号或相机与提交记录不符")
            k,i=keys[row[0]],names[row[2]]
            if (k,i) not in expected:
                raise ValidationError("返回重复或未提交的量测，请核对序列号")
            expected.remove((k,i))
            x,y,dx,dy,r=map(float,row[5:10])
            if (not all(map(math.isfinite,(x,y,dx,dy,r))) or abs(math.hypot(dx,dy)-r)>1.e-5
                    or math.dist((x-1,y-1),observations[k]["sl"][i])>1.e-5):
                raise ValidationError("平差回读量测与原图位置或残差记录不符")
            removed=len(row)==11 and bool(row[10].strip())
            if removed:
                rejected.add((k,i))
            else:
                accepted[k].add(i)
            residuals.append(dict(id=k,index=i,sample=x-1,line=y-1,dx=dx,dy=dy,rejected=removed))
    if expected or final("Rejected_Measures")!=len(rejected):
        raise ValidationError("平差后量测或剔除数无法逐条核验，暂不启用此相机解")
    edges=Counter()
    counts=Counter()
    for k,ids in accepted.items():
        for a,b in observations[k]["edges"]:
            if a in ids and b in ids:
                edges[a,b]+=1
        if len(ids)>1:
            counts.update(ids)
    support=topology(group["ids"],edges)
    sparse=[i for i in group["ids"] if counts[i]<3]
    if support["count"]!=1 or sparse:
        priority=sorted(rejected,key=lambda t:(t[1] not in sparse,t[1],t[0]))
        raise MeasurementProblem("剔除异常量测后分网或有影像不足 3 个支撑点，请补充桥接量测",
                                 sparse or group["ids"],observations,priority)
    corrections={}
    filenames={f"scene-{i}.cub":i for i in group["ids"]}
    for path in folder.glob("solve__bundleout_images*.csv"):
        with path.open(encoding="utf8",newline="") as f:
            reader=csv.reader(f)
            fields,units=next(reader),next(reader)
            for row in reader:
                if not row:
                    continue
                name=filenames.get(row[0])
                val={key:float(v) for key,field,v in zip(fields,units,row)
                     if key in {"RA","DEC","TWIST"} and field=="Correction"}
                if name is None or name in corrections or len(val)!=3 or not all(map(math.isfinite,val.values())):
                    raise ValidationError("相机改正表缺少可核验的姿态改正")
                corrections[name]=val
    if set(corrections)!=set(group["ids"]):
        raise ValidationError("未能回读每一景的姿态改正")
    return dict(iterations=int(iterations[-1]),sigma0=final("Sigma0"),dof=final("Degrees_of_Freedom"),
                rejected=len(rejected),accepted=len(residuals)-len(rejected),support=support,
                corrected_angles=corrections,points_used=sum(len(s)>1 for s in accepted.values()),
                pair_support=[[a,b,n] for (a,b),n in sorted(edges.items())]),residuals
