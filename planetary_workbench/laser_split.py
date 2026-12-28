"""Assign whole LOLA orbits to disjoint roles before making any control surface."""
from collections import Counter,defaultdict
import math
import random
import re

from .auditstate import fingerprint
from .domain import ValidationError

ROLES=("control","tune","check")
ALL=(*ROLES,"omit")
LABELS={"control":"高程控制","tune":"调参验证","check":"最终检查","omit":"不使用"}
COMPARISON="comparison-only-orbits-v1"


def comparison_only(split):
    options=split.get("options")
    return isinstance(options,dict) and options.get("comparison_only") is True


def core_orbits(split):
    """Count tracks that actually enter the AOI, including in older snapshots."""
    counts=Counter(role for _,role,n,_ in split["groups"] if n>0)
    return {role:counts[role] for role in ALL}


def parameters(body):
    if isinstance(body,dict) and "comparison_only" in body:
        if body["comparison_only"] is not True or set(body)!={"comparison_only"}:
            raise ValidationError("仅作高程对照时不能指定比例、种子或人工用途。请先切回常规分组。")
        return {"comparison_only":True}
    if not isinstance(body,dict) or set(body)-{"seed","tune","check","manual"}:
        raise ValidationError("请核对整轨分组参数")
    opts=dict({"seed":42,"tune":10,"check":20,"manual":{}},**body)
    for k,high in [("seed",2**31-1),("tune",99),("check",99)]:
        if type(opts[k])!=int or not 0<=opts[k]<=high:
            raise ValidationError("随机种子和留出百分比请填写范围内的整数")
    if opts["tune"]+opts["check"]>=100:
        raise ValidationError("请为高程控制保留至少 1% 的轨道")
    if not isinstance(opts["manual"],dict) or len(opts["manual"])>100000 or any(
            not isinstance(k,str) or not re.fullmatch(r"[1-9]\d{0,7}",k) or role not in ALL
            for k,role in opts["manual"].items()):
        raise ValidationError("人工分组须指定有效轨号和完整用途")
    return opts


def _features(db,stats):
    # Aggregate once at a coarse spatial resolution; missing slope and
    # illumination do not become measured strata by implication.
    count=defaultdict(Counter)
    lo=stats["min_h"] or 0.
    dz=max(.001,((stats["max_h"] or 0.)-lo)/4)
    rows=db.execute("""SELECT orbit,cell,
        CASE WHEN solar IS NULL THEN -1 WHEN solar<90 THEN 0 ELSE 1 END sun,
        CASE WHEN slope IS NULL THEN -1 WHEN slope<10 THEN 0 WHEN slope<25 THEN 1 ELSE 2 END slope_group,
        min(3,CAST((height-?)/? AS INTEGER)) height_group,count(*) n
        FROM spots WHERE orbit IS NOT NULL
        GROUP BY orbit,cell,sun,slope_group,height_group""",(lo,dz))
    for orbit,cell,light,slope,h,n in rows:
        c=count[orbit]
        c["total"]+=n
        if cell>=0:
            c["core"]+=n
            c["tile",cell//64*4+cell%16//4]+=n
            c["height",h]+=n
            if light>=0:
                c["light",light]+=n
            if slope>=0:
                c["slope",slope]+=n
    return count


def _allocate(features,opts):
    # Give every orbit one seat. The point and stratum targets are soft,
    # the manual overrides, whole-track constraint and seats are hard.
    manual={int(k):v for k,v in opts["manual"].items()}
    if manual.keys()-features.keys():
        raise ValidationError("人工分组中存在本批未核对的轨号，请刷新点集")
    n=len(features)-sum(v=="omit" for v in manual.values())
    p={"control":1-(opts["check"]+opts["tune"])/100,"tune":opts["tune"]/100,"check":opts["check"]/100}
    if not n:
        raise ValidationError("没有可分组的轨道，请补充有轨号的点表或核对轨道索引")
    if n<sum(v>0 for v in p.values()):
        raise ValidationError(f"只有 {n} 条可分配轨道。只想看 DEM 高差时可预览「仅作高程对照」。"
                              "常规分组请将可选调参或终检比例设为 0，或补充更多轨道。")
    assignments=dict(manual)
    counts=Counter(manual.values())
    minimum={k:max(counts[k],int(p[k]>0)) for k in ROLES}
    if sum(minimum.values())>n:
        raise ValidationError("手动指定后可用轨道不足，请给所需用途各留一轨或调整比例")
    seats=minimum.copy()
    for _ in range(n-sum(seats.values())):
        seats[max(ROLES,key=lambda k:p[k]*n-seats[k])]+=1
    totals,used=Counter(),{role:Counter() for role in ROLES}
    for orbit,vec in features.items():
        tag=assignments.get(orbit)
        if tag=="omit":
            continue
        totals.update(vec)
        if tag:
            used[tag].update(vec)
    rng=random.Random(opts["seed"])
    keys=[k for k in sorted(features) if k not in assignments]
    tie={k:rng.random() for k in keys}
    # Rarer cells and orbits with many spots are harder to place later.
    weights={"height":.5,"slope":.5,"light":.5,"tile":1.}
    def balance(k):
        return (4. if k=="core" else 2. if k=="total" else weights[k[0]]) / max(totals[k],1)
    keys.sort(key=lambda k:(-sum(value*value*balance(j) for j,value in features[k].items()),tie[k]))
    for orbit in keys:
        values=features[orbit]
        def delta(role):
            fraction=seats[role]/n
            return sum(weight*balance(k)*(2*(used[role][k]-totals[k]*fraction)+weight)
                       for k,weight in values.items())
        role=min((k for k in ROLES if counts[k]<seats[k]),key=delta)
        assignments[orbit]=role
        counts[role]+=1
        used[role].update(values)
    return assignments


def group(db,meta,body,*,inherit=None):
    opts=parameters(body)
    compare=opts.get("comparison_only",False)
    stats=meta["stats"]
    if db.execute("""SELECT product FROM spots WHERE product LIKE 'LOLARDR_%'
                   GROUP BY product HAVING count(DISTINCT orbit)>1 LIMIT 1""").fetchone():
        raise ValidationError("同一 RDR 产品指向多条轨道，暂不能隔离分组，请检查时刻和索引")
    features=_features(db,stats)
    if inherit is None and compare:
        if not any(v["core"] for v in features.values()):
            raise ValidationError("区内没有带轨号的可用光斑，不能作高程对照。请核对轨号、研究区和质量标志。")
        assigned={orbit:"tune" for orbit in features}
    elif inherit is None:
        assigned=_allocate(features,opts)
    else:
        # A cropped point set must never repurpose a tuning/check orbit just
        # because it is now rare, or the AOI contains no control orbits.
        assigned={n:p for n,p,_,_ in inherit["groups"]}
        if (compare!=comparison_only(inherit) or (compare and any(v!="tune" for v in assigned.values()))
                or len(assigned)!=len(inherit["groups"]) or not features.keys()<=assigned.keys()
                or any(role not in ALL for role in assigned.values())):
            raise ValidationError("原始整轨用途不完整，禁止对裁剪后的光斑重新分组")
    aggregate={k:Counter() for k in ALL}
    groups=[]
    occupied=defaultdict(set)
    for orbit in sorted(features):
        role=assigned[orbit]
        vec=features[orbit]
        aggregate[role].update(vec)
        aggregate[role]["orbits"]+=1
        groups.append([orbit,role,vec["core"],vec["total"]])
    for orbit,cell in db.execute("SELECT DISTINCT orbit,cell FROM spots WHERE orbit IS NOT NULL AND core=1"):
        occupied[assigned[orbit]].add(cell)
    summary={}
    warnings=list(meta.get("warnings",[]))
    for role in ALL:
        c=aggregate[role]
        summary[role]=dict(orbits=c["orbits"],points=c["total"],core=c["core"],cells=sorted(occupied[role]),
                           solar=[c["light",i] for i in range(2)],slopes=[c["slope",i] for i in range(3)],
                           height=[c["height",i] for i in range(4)])
        if role!="omit" and c["total"] and not c["core"]:
            warnings.append(f"{LABELS[role]}只有外围点，未覆盖核心研究区")
    if compare:
        warnings.append("仅作高程对照。只读取区内有轨号的光斑，不参与建面、平差或融合权重拟合，不能用于独立终检。")
    elif not summary["control"]["points"] and inherit is None:
        raise ValidationError("没有可用高程控制点，请重新分组")
    if not compare and not summary["check"]["core"]:
        warnings.append("研究区内没有留出的最终检查点，不能给出独立高程精度")
    if not compare and summary["control"]["orbits"]<2:
        warnings.append("控制组不足两轨，无法提供跨轨地形支撑")
    if not compare and not any(summary[r]["slopes"]!=[0,0,0] for r in ROLES):
        warnings.append("点源没有坡度字段，未按坡度分层")
    if not compare and not any(summary[r]["solar"]!=[0,0] for r in ROLES):
        warnings.append("未提供太阳入射角，未作光照分层")
    if not compare and len(summary["check"]["cells"])<len(meta["area"]["cells"]):
        warnings.append("留出点未遍及研究区各格，检验结论只适用于有支撑的位置")
    frozen=dict(schema=1,collection=meta["id"],content=meta["sha256"],source=meta["source_hash"],
                region=meta["region_hash"],options=opts,groups=groups,summary=summary,
                rules=COMPARISON if compare else "ascending-node-orbit-stratified-v1")
    if inherit is not None:
        frozen.update(rules="preserve-frozen-orbits-v1",inherited=inherit["reviewed"])
    return dict(**frozen,reviewed=fingerprint(frozen),warnings=warnings)


def selected(db,frozen,role):
    if role not in ROLES:
        raise ValidationError("请指定冻结分组中的用途")
    if comparison_only(frozen) and role!="tune":
        raise ValidationError("点集仅作高程对照，不能用于控制或终检")
    for orbit,use,_,_ in frozen["groups"]:
        if use==role:
            yield from db.execute("SELECT * FROM spots WHERE orbit=? ORDER BY cell,id",(orbit,))


def sample(db,stats,*,orbit=None,limit=18000):
    """Only locations and IDs in the preview, never test heights or residuals."""
    if orbit is not None and (type(orbit)!=int or orbit<0):
        raise ValidationError("请指定轨号")
    condition=" WHERE orbit IS NULL" if orbit==0 else " WHERE orbit=?" if orbit is not None else ""
    args=(orbit,) if orbit else ()
    total=stats["points"] if orbit is None else db.execute("SELECT count(*) FROM spots"+condition,args).fetchone()[0]
    step=max(1,math.ceil(total/limit))
    sql="SELECT orbit,lon,lat,core,cell FROM spots"+condition
    if step>1:
        sql=("SELECT orbit,lon,lat,core,cell FROM (SELECT row_number() OVER (ORDER BY orbit,cell) AS pos,"
             "orbit,lon,lat,core,cell FROM spots"+condition+") WHERE (pos-1)%?=0")
        args=(*args,step)
    return dict(total=total,points=[list(r) for r in db.execute(sql,args)])

