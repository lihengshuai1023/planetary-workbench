"""Bind an immutable set of control shots to a versioned relative solution."""
from collections import Counter
from contextlib import closing
import csv
import math
import os
from pathlib import Path

from . import height_native,laser,laser_points,laser_split
from .archive_files import attrs
from .auditstate import atomic_json,fingerprint
from .domain import ValidationError
from .production import directory,digest,document

# Engineering weights and safeguards, never statements of product accuracy.
FIELDS={
    "sigma_px":(1.,.001,100.,"普通量测标准差 / px"),
    "huber":(1.5,.1,20.,"原像稳健阈值 / σ"),
    "ground_huber":(2.,.1,20.,"外部地控稳健阈值 / σ"),
    "height_huber":(2.,.1,20.,"高程稳健阈值 / σ"),
    "sigma_laser_m":(1.,.001,5000.,"缺省测高标准差 / m"),
    "sigma_xy_m":(10.,.001,5000.,"缺省水平标准差 / m"),
    "floor_m":(10.,.01,5000.,"地形代表性误差下限 / m"),
    "radius_m":(120.,1.,5000.,"邻域半径 / m"),
    "min_points":(6,4,100,"最少光斑"),
    "min_orbits":(2,2,30,"最少轨道"),
    "neighbors":(48,6,256,"邻域光斑上限"),
    "max_slope_deg":(55.,.1,89.,"坡度上限 / °"),
    "max_scatter_m":(15.,.001,5000.,"局部离散上限 / m"),
    "diff_m":(.5,.01,10.,"数值差分步长 / m"),
    "camera_limit_m":(150.,.01,2000.,"相机平移上限 / m"),
    "point_limit_m":(400.,.01,5000.,"地物移动上限 / m")}


def parameters(raw):
    if (not isinstance(raw,dict) or set(raw)-set(FIELDS)-{"collection","reviewed","apply","frame_confirmed","controls","motion","seed"}
            or raw.get("controls","laser") not in ("laser","external","combined")
            or raw.get("motion","xyz") not in ("xyz","transverse")
            or raw.get("seed","rays") not in ("rays","shape")
            or raw.get("apply","constrained") not in ("constrained","unconstrained")):
        raise ValidationError("请核对仅高程平差参数和控制组")
    if raw.get("frame_confirmed") is not True:
        raise ValidationError("请核实影像与点集的月固框架和高程基准一致，再启用约束")
    result=dict(collection=raw.get("collection"),reviewed=raw.get("reviewed"),frame_confirmed=True,
                apply=raw.get("apply","constrained"))
    result["controls"]=raw.get("controls","laser")
    result.update(motion=raw.get("motion","xyz"),seed=raw.get("seed","rays"))
    if result["controls"]=="external" and (result["collection"] is not None or result["reviewed"] is not None):
        raise ValidationError("仅用外部地控时请解除光斑点集")
    for key,(value,lo,hi,title) in FIELDS.items():
        x=raw.get(key,value)
        if (type(x) not in (float,int) or type(value) is int and type(x) is not int or not lo<=x<=hi):
            raise ValidationError(f"{title} 应在 {lo}–{hi} 范围内")
        result[key]=x
    if max(result["min_points"],result["min_orbits"])>result["neighbors"]:
        raise ValidationError("最少光斑或轨道数不得超过邻域光斑上限")
    return result


def reference(opts):
    return {k:opts["height"][k] for k in ("collection","reviewed")}


def evidence(meta,split,region,opts):
    if meta["frame"] not in ("MOON_ME_DE421","MOON_ME","RDR_product") or meta["area"]["radius_m"]!=1737400:
        raise ValidationError("高程控制需要已核实的月球 ME 框架和 1737400 米基准球，请核对点源并重新导入")
    if meta["region_hash"]!=fingerprint(region):
        raise ValidationError("激光点对应其他研究区。请按当前范围另取光斑并先冻结分组")
    fit=split["summary"]["control"]
    if fit["orbits"]<opts["min_orbits"] or fit["points"]<opts["min_points"]:
        raise ValidationError(f"仅有 {fit['orbits']} 条控制轨道、{fit['points']} 点，请补充不同轨道的光斑")
    return dict(collection=meta["id"],reviewed=split["reviewed"],sha256=meta["sha256"],source=meta["source_hash"],
                name=meta["name"],frame=meta["frame"],proj=meta["area"]["proj"],control=fit,
                region=meta["region_hash"],warnings=split["warnings"],check=split["summary"]["check"]["points"])


def guard(plan,root,poll):
    opts=plan["options"]["height"]
    if opts.get("controls")=="external":
        if plan.get("laser") is not None:
            raise ValidationError("外部地控方案不应附加光斑约束")
        return None,None
    base=directory(directory(root,"laser"),plan["task_id"])
    path,meta,frozen=laser.partition(base,opts["collection"],opts["reviewed"],poll)
    if evidence(meta,frozen,plan["region"],opts)!=plan["laser"]:
        raise ValidationError("光斑分组、基准或地形范围已变化，请重新检查")
    return path,frozen


def verify_code(runtime):
    for name,value in runtime.config["height_code"].items():
        if digest(Path(__file__).with_name(name))!=value:
            raise ValidationError("高程约束算法有变动，请重新检查方案")


def prepare(runtime,plan,root):
    """Copy only control columns and no withheld heights into the solver."""
    import numpy as np
    verify_code(runtime)
    path,frozen=guard(plan,root,runtime.poll)
    if path is not None:
        copy_control(runtime,plan,path,frozen,np)
    runtime.env.update(OPENBLAS_NUM_THREADS="1",MKL_NUM_THREADS="1",OMP_NUM_THREADS="1")
    if path is not None:
        runtime.run([str(runtime.prefix/"bin/python"),"-I","-B","-c",
                    'from scipy.spatial import cKDTree,ConvexHull;import numpy'],"numpy-scipy")
    height_native.build(runtime)


def copy_control(runtime,plan,path,frozen,np):
    opts=plan["options"]["height"]
    out=np.lib.format.open_memmap(runtime.work/"control.npy",mode="w+",dtype="<f8",
                    shape=(plan["laser"]["control"]["points"],6))
    count=0
    with closing(laser_points.readonly(path/"spots.db")) as db:
        for rec in laser_split.selected(db,frozen,"control"):
            if not count%2048:
                runtime.poll()
            out[count]=[rec[k] for k in ("x","y","height","orbit")]+[
                   rec["sigma_h"] or opts["sigma_laser_m"],rec["sigma_xy"] if rec["sigma_xy"] is not None else opts["sigma_xy_m"]]
            count+=1
    if count!=len(out):
        raise ValidationError("控制组光斑数校验失败，未送入解算")
    out.flush()
    del out


def group_request(g,tracks,plan):
    opts=plan["options"]
    params={k:opts["height"][k] for k in (*FIELDS,"apply")}
    params.update(motion=opts["height"].get("motion","xyz"),seed=opts["height"].get("seed","rays"))
    params.update(max_iterations=opts["max_iterations"],tolerance=opts["tolerance"])
    idx={v:n for n,v in enumerate(g["ids"])}
    def item(key,ids):
        t=tracks[key]
        measures=[]
        for i in ids:
            weights=t.get("covariance",{}).get(i,(1.,1.,0.))
            if weights==(1.,1.,0.):
                weights=(params["sigma_px"],params["sigma_px"],0.)
            measures.append([idx[i],*t["sl"][i],*weights])
        return dict(id=key,purpose=t["purpose"],measures=measures,ground=t.get("ground"),
                    edges=[[idx[a],idx[b]] for a,b in t["edges"] if a in ids and b in ids])
    fit=[item(k,ids) for k,ids in g["tracks"].items()]
    if any(len(p["measures"])==1 for p in fit) and params["apply"]=="unconstrained":
        raise ValidationError("单景三维地控无法进入无约束对照，请选择有约束解")
    checks=[]
    for k,t in tracks.items():
        if t["purpose"] not in ("check","tune"):
            continue
        inside=[i for i in t["sl"] if i in idx]
        if len(inside)>=3 or (t.get("ground") and len(inside)>=(1 if t["ground"]["kind"]=="xyz" else 2)):
            checks.append(item(k,inside))
    count=sum(math.comb(len(k["measures"]),2)*(len(k["measures"])-2) for k in checks)
    if count>300000 or sum(len(ids)**2 for ids in g["tracks"].values())>5000000:
        raise ValidationError("多视轨迹规模超过当前安全范围，请拆分子网或精简重复轨迹")
    return dict(params=params,proj=(plan.get("laser") or {}).get("proj"),fit=fit,anchor=idx[g["anchor"]],
                names=[f"scene-{i}.cub" for i in g["ids"]]),checks


def solve(runtime,local,g,tracks,plan,progress,seeds=None):
    request,checks=group_request(g,tracks,plan)
    request["labels"]=[f"第 {i+1} 景 "+plan["cameras"][i]["product_id"] for i in g["ids"]]
    if request["params"]["seed"]=="shape":
        if not seeds or set(seeds)!=set(g["tracks"]):
            raise ValidationError("形状面初始化缺少拟合交点，无法解算")
        for row in request["fit"]:
            row["start_xyz"]=seeds[row["id"]]
    atomic_json(local/"measurements.json",request)
    atomic_json(local/"held.json",checks)
    last=None
    poll=runtime.poll
    def update():
        nonlocal last
        poll()
        path=local/"step.json"
        if path.is_file():
            step=document(path)
            if step!=last:
                last=step
                label="有约束解" if step["constrained"] else "无约束对照"
                retry=f" · 第 {step['attempt']} 轮，退出支撑 {step['removed']} 点" if step.get("attempt",1)>1 else ""
                progress(f"{label}{retry} · 第 {step['iteration']} 次迭代 · 目标函数 {step['cost']:.5g}")
    runtime.poll=update
    try:
        runtime.run([str(runtime.prefix/"bin/python"),"-I","-B",str(Path(__file__).with_name("height_solver.py"))],
                    "height",cwd=local,timeout=14400)
    except ValidationError as exc:
        reason=local/"failure.json"
        if reason.is_file():
            raise ValidationError(document(reason)["message"]) from exc
        raise
    finally:
        runtime.poll=poll
    response=document(local/"answer.json")
    ids=g["ids"]
    fit=response[response["apply"]]
    if response["apply"]!=request["params"]["apply"] or fit["status"]!="converged":
        raise ValidationError("高程方案选用的相机未通过收敛检查")
    for metric in response["third_view"]:
        metric["pair"]=[ids[i] for i in metric["pair"]]
        metric["third"]=ids[metric["third"]]
    shifts={i:v for i,v in zip(ids,fit["translation_m"],strict=True)}
    if shifts[g["anchor"]]!=[0.,0.,0.] or any(not math.hypot(*v)<=request["params"]["camera_limit_m"]
                                              for v in shifts.values()):
        raise ValidationError("高程约束的锚景或平移上限核验失败")
    if (response.get("motion","xyz")!=request["params"]["motion"] or
            response.get("seed","rays")!=request["params"]["seed"]):
        raise ValidationError("平移模型或初值方式与方案不一致，未启用相机解")
    if request["params"]["motion"]=="transverse":
        directions=response.get("mean_look",[])
        if (len(directions)!=len(ids) or any(len(v)!=3 or not abs(math.hypot(*v)-1)<1.e-9 or
                not abs(math.fsum(x*y for x,y in zip(shifts[i],v)))<1.e-7 for i,v in zip(ids,directions))):
            raise ValidationError("平移分量不在指定相机的视线垂面内，未启用相机解")
    rows=[]
    pending={(k,i) for k,v in g["tracks"].items() for i in v}
    with (local/"native.csv").open(encoding="utf-8",newline="") as stream:
        for k,number,s,l,x,y in csv.reader(stream):
            i=ids[int(number)]
            if (k,i) not in pending or (float(s),float(l))!=tuple(tracks[k]["sl"][i]) or not math.isfinite(math.hypot(float(x),float(y))):
                raise ValidationError("原像量测回读或残差表异常")
            pending.remove((k,i))
            rows.append(dict(id=k,index=i,sample=float(s),line=float(l),dx=float(x),dy=float(y),rejected=False))
    if pending:
        raise ValidationError("原像量测未全部进入解算")
    edges=Counter((a,b) for k,v in g["tracks"].items() for a,b in tracks[k]["edges"] if a in v and b in v)
    response["artifacts"]={k:digest(local/k,poll) for k in ("fitted.npz","fit.json","measurements.json","held.json")}
    from .selection_bridges import topology
    return dict(height=response,support=topology(ids,edges),translations=shifts,iterations=fit["iterations"],rejected=0,accepted=len(rows),
                points_used=g["count"],pair_support=[[a,b,n] for (a,b),n in sorted(edges.items())]),rows

def summarize(folder,groups):
    """One report per solution. Convert local camera ordinals to plan ordinals."""
    out={}
    names=["height.csv","predictions.csv"]
    if any((folder/f"g{i}"/"ground.csv").is_file() for i in range(len(groups))):
        names.append("ground.csv")
    for name in names:
        path=folder/name
        with path.open("x",encoding="utf-8-sig",newline="") as stream:
            writer=csv.writer(stream)
            first=True
            for n,g in enumerate(groups):
                if name=="ground.csv" and not (folder/f"g{n}"/name).is_file():
                    continue
                with (folder/f"g{n}"/name).open(encoding="utf-8-sig",newline="") as f:
                    reader=csv.reader(f)
                    headers=next(reader)
                    if first:
                        writer.writerow(["solution_group_1based",*headers])
                        first=False
                    for row in reader:
                        if name=="predictions.csv":
                            for i in (2,3,4):
                                row[i]=g["ids"][int(row[i])]+1
                        writer.writerow([n+1,*row])
        out[name]=digest(path)
    return out


def verify_adjustment(path,record,full=False,poll=lambda:None):
    meta=record["adjustment"]
    if (path.resolve()!=path or not path.is_file() or path.stat().st_nlink!=1 or
            path.stat().st_size>4096 or attrs(path.stat())!=meta["attrs"] or
            digest(path,poll)!=meta["sha256"]):
        raise ValidationError("ASP 平移文件发生变化，不能启用此版本，请重新计算")
    return path


def corrected(work,record,poll=lambda:None):
    group=directory(directory(work,"output"),"g"+str(record["group"]))
    key=record["adjustment"]["ordinal"]
    if type(key) is not int or key<0:
        raise ValidationError("相机改正编号不正确")
    return verify_adjustment(group/f"corrected-{key}.adjust",record,poll=poll)


def describe(folder,n,index,solutions):
    g=solutions[n]
    k=g["ids"].index(index)
    t=g["translations"][index]
    path=folder/f"g{n}"/f"corrected-{k}.adjust"
    info=dict(ordinal=k,translation_m=t,sha256=digest(path),attrs=attrs(path.stat()),
              **g["height"]["verified"][k])
    verify_adjustment(path,dict(adjustment=info))
    return dict(correction="asp_translation",adjustment=info)
