"""Reuse frozen pair rasters and, on request, fit one scalar on tuning orbits."""
from collections import defaultdict
from contextlib import closing
import csv
import math
import re

from . import production_derived as derived
from .domain import ValidationError
from .production import directory,document,snapshot_for,inspect_report,digest

KEY=re.compile("[0-9a-f]{32}")
EXCLUDE={"target_version","weighting","weight_base","tune_run","rework","rematch"}


def validate(opts):
    mode=opts.get("weighting")
    if ("weighting" in opts and mode not in ("local","tune") or
            ("tune_run" in opts)!=(mode=="tune") or
            mode=="tune" and "weight_base" not in opts or
            "weight_base" in opts and not mode):
        raise ValidationError("请选择默认权重、局部对比或已完成的同版调参记录")
    for k in ("weight_base","tune_run"):
        if k in opts and (not isinstance(opts[k],str) or not KEY.fullmatch(opts[k])):
            raise ValidationError("请从本任务选择已完成的基线与调参记录")


def _read(folder):
    # Listing possible baselines must never reconcile another run's worker.
    state=document(folder/"state.json")
    snap=snapshot_for(folder,state)
    if state["status"]!="succeeded" or len(state["completed"])!=len(snap["steps"]):
        raise ValidationError("需要完整成功的双源融合基线或调参组检验")
    return state,snap


def _baseline(snap,parent):
    opts=snap["options"]
    if (opts["mode"]!=derived.TERRAIN or opts["parent_id"]!=parent or
            any(k in opts for k in ("weighting","rework","rematch","refresh")) or
            {g["sensor"] for g in snap["groups"]}!={"nac","shadowcam"}):
        return False
    if "additional_runs" not in opts:
        return not snap.get("additional_parents")
    # Missing or partial group metadata cannot establish which cameras and
    # pair products produced a cross-run height comparison.
    parents=opts["additional_runs"]
    links=snap.get("additional_parents",[])
    if (not parents or len(links)!=len(parents) or snap["upstream"]["id"]!=parent or
            any((p["id"],p["hash"])!=(r["id"],r["hash"]) for p,r in zip(links,parents)) or
            set(snap.get("source_grids",{}))!={parent,*(r["id"] for r in parents)}):
        return False
    pairs=[(parent,p) for p in opts["pair_ids"]]+[(r["id"],p) for r in parents for p in r["pair_ids"]]
    return pairs==[(g.get("source_run"),g.get("source_pair")) for g in snap["groups"]]


def _is_tuning(snap):
    o=snap["options"]
    return (o["mode"]==derived.HEIGHT and o["step_id"]=="merged" and
            o["purpose"]=="tune" and o["confirm_final"] is False and not o.get("external") and
            snap["laser"]["purpose"]=="tune" and not snap["laser"].get("comparison_only") and
            {"nac","shadowcam","stereo"}<={s["role"] for s in snap["layers"]})


def _same_trial(trial,base,plan):
    """Metadata gate used by both the picker and execution, before reading any spots."""
    from .terrain_groups import check_splits
    link=trial["upstream"]
    sol=plan["camera_solution"]
    validation=trial["validation"]
    laser=trial["laser"]
    if (trial["options"]["parent_id"]!=base["id"] or link["id"]!=base["id"] or
            link["hash"]!=base["hash"] or link["reports"].get("merged")!=base["reports"]["merged"] or
            trial["grids"]!=plan["grids"] or not (sol.get("binding") or sol.get("components")) or
            validation.get("camera")!=sol.get("binding") or
            validation.get("components")!=sol.get("components")):
        return False
    rule=plan.get("laser_preflight")
    if rule and (not rule["compatible"] or any(rule[k]!=laser[k] for k in ("collection","reviewed"))):
        return False
    return check_splits(sol,laser)["compatible"]


def catalog(root,tid,rid):
    """Metadata only. No point table is opened when picking a reference."""
    base=directory(directory(root,"production"),tid)
    items={}
    trials=defaultdict(list)
    for folder in sorted(base.iterdir()):
        if not KEY.fullmatch(folder.name) or folder.is_symlink() or not folder.is_dir():
            continue
        try:
            state,s=_read(folder)
            info=dict(id=folder.name,created=state["created_at"])
            if _baseline(s,rid):
                link=dict(id=folder.name,hash=state["hash"],reports={"merged":derived.fingerprint(state["completed"][-1])})
                sol=s["camera_solution"]
                match=dict(grids=s["grids"],laser_preflight=s.get("laser_preflight"),
                           camera_solution={k:sol[k] for k in ("binding","components") if k in sol})
                items[folder.name]=(dict(info,options=s["options"],parent_hash=s["upstream"]["hash"]),link,match)
            elif _is_tuning(s):
                info.update(n=s["laser"]["n"],diameter_m=s["options"]["diameter_m"],orbits=s["laser"]["orbits"])
                trials[s["options"]["parent_id"]].append((info,{k:s[k] for k in
                    ("options","laser","upstream","grids","validation")}))
        except (ValidationError,OSError,TypeError,KeyError,IndexError,AttributeError,ValueError):
            continue
    result=[]
    for key,(item,link,plan) in items.items():
        ready=[]
        for row,s in trials[key]:
            try:
                if _same_trial(s,link,plan):
                    ready.append(row)
            except (TypeError,KeyError,ValueError,AttributeError):
                continue
        result.append(dict(item,trials=sorted(ready,key=lambda t:t["created"],reverse=True)))
    return sorted(result,key=lambda v:v["created"],reverse=True)


def estimate(rows):
    """Minimise the mean of per-track MSEs. Data-dependent prior, not accuracy."""
    totals=defaultdict(lambda:[0,0.,0.])
    points=0
    for orbit,nac,shadow in rows:
        if not orbit or not all(math.isfinite(x) and abs(x)<=50000 for x in (nac,shadow)):
            raise ValidationError("逐光斑高差或轨道无效，请核对调参版本")
        diff=nac-shadow
        v=totals[orbit]
        v[0]+=1
        v[1]+=-shadow*diff
        v[2]+=diff*diff
        points+=1
    numerator=sum(v[1]/v[0] for v in totals.values())
    energy=sum(v[2]/v[0] for v in totals.values())
    # Do not fit nearly identical surfaces or an isolated track.
    fallback=points<12 or len(totals)<3 or energy<=1e-8*len(totals)
    p=.5 if fallback else min(.99,max(.01,numerator/energy))
    return dict(prior=p,points=points,orbits=len(totals),fallback=fallback,
                mean_squared_difference=energy/len(totals) if totals else None)


def _rows(filename,db,split,expected,poll):
    from . import laser_split,height_check
    spot_count=0
    def matches(row,rec):
        return all(row[k]==str(height_check._safe(rec[k])) for k in ("id","orbit","cell","x","y","height"))
    try:
        if split is not None:
            if laser_split.comparison_only(split):
                raise ValidationError("该点集仅作高程对照，不能用于融合权重拟合")
            roles={orbit:role for orbit,role,_,_ in split["groups"]}
            if len(roles)!=len(split["groups"]):
                raise ValidationError("调参组与其他用途存在重复轨道，请复核冻结分组")
        with filename.open(encoding="utf-8-sig",newline="") as f:
            table=csv.DictReader(f)
            for rec in laser_split.selected(db,split,"tune"):
                if split is not None and roles.get(rec["orbit"])!="tune":
                    raise ValidationError("发现非调参轨道，已停止读取逐点表")
                if not rec["core"]:
                    continue
                if not spot_count%2048:
                    poll()
                row=next(table,None)
                if not row or not matches(row,rec):
                    raise ValidationError("逐点表与冻结的调参光斑或轨道不一致，请重新做调参检验")
                spot_count+=1
                if all(row[k+"_status"]=="valid" for k in ("stereo","nac","shadowcam")):
                    yield rec["orbit"],float(row["nac_dem_minus_lola_m"]),float(row["shadowcam_dem_minus_lola_m"])
            if spot_count!=expected or next(table,None) is not None:
                raise ValidationError("调参光斑数有变化，已停止拟合先验")
    except ValidationError:
        raise
    except (ValueError,KeyError,TypeError,csv.Error) as exc:
        raise ValidationError("请重新生成逐光斑调参结果，原分组不变") from exc


def _tuning(folder,base,plan,poll,full):
    from . import height_check,laser_points
    state,snap=_read(folder)
    # Purpose, provenance, coordinate frame, role and split must all agree
    # before we resolve the CSV or open a laser database.
    if (snap.get("laser") or {}).get("comparison_only"):
        raise ValidationError("该记录仅作高程对照。拟合融合权重请选择常规分组的调参验证记录。")
    if (not _is_tuning(snap) or len(state["completed"])!=1 or not _same_trial(snap,base,plan)):
        raise ValidationError("仅能使用同一融合基线的调参验证组，控制轨道及终检轨道均不可选")
    if plan.get("additional_parents"):
        # Covers runs using one common camera solution too. Those plans, like
        # earlier single-run baselines, do not store component-level splits.
        height_check._lineage(folder.parents[2],plan,snap["laser"])
    record=state["completed"][0]
    if (record["result"]["validation"]["purpose"]!="tune" or
            record!=inspect_report(folder,state,snap["steps"][0],[])):
        raise ValidationError("调参记录缺失或内容已变化，请重新核实")
    derived.verify_parent(folder,snap,full=False,poll=poll)
    path,split=height_check.verify(folder,snap,full=full,poll=poll)
    spec=derived.registered(folder,record,"spots")
    table=derived.check_source(spec)
    if digest(table,poll)!=spec["sha256"]:
        raise ValidationError("逐光斑调参表摘要已变，请重新检验基线")
    with closing(laser_points.readonly(path/"spots.db")) as db:
        fit=estimate(_rows(table,db,split,snap["laser"]["n"],poll))
    derived.check_source(spec)
    laser=snap["laser"]
    return dict(**fit,laser={k:laser[k] for k in ("collection","reviewed","sha256","source",
               "orbit_version","purpose","n")},diameter_m=snap["options"]["diameter_m"],
               source=derived.freeze_parent(folder,state,[record],[spec]))


def freeze(root,tid,opts,plan,poll=lambda:None,full=False):
    from . import production_rematch
    folder=directory(directory(root,"production"),tid)
    path=directory(folder,opts["weight_base"])
    state,snap=_read(path)
    comparable=lambda o:{k:v for k,v in o.items() if k not in EXCLUDE}
    # The camera adjustment solver is not rerun when copying measured rasters.
    # Pin the exact historical implementation, and compare the native sampler,
    # libraries, camera bindings and actual inputs used to form these products.
    def sampler(info):
        meta=dict(info)
        meta["height_code"]={"height_camera.cpp":meta["height_code"]["height_camera.cpp"]}
        return meta
    if (not _baseline(snap,opts["parent_id"]) or sampler(snap["geometry"])!=sampler(plan["geometry"]) or comparable(opts)!=comparable(snap["options"]) or
            "additional_runs" in opts and snap.get("targets")!=plan.get("targets") or
            opts.get("point_fusion") and (not plan["algorithm"].get("terrain_points.py") or
                plan["algorithm"]["terrain_points.py"]!=snap["algorithm"].get("terrain_points.py")) or
            any(snap.get(k)!=plan.get(k) for k in ("upstream","images","grids","reference",
                         "camera_solution","groups","cell_pixels","additional_parents","source_grids"))):
        raise ValidationError("相机、格网、像对或质检参数与所选基线不一致。请重新载入原条件，或取消复用")
    _,base=production_rematch._base(root,tid,dict(id=path.name,hash=state["hash"]))
    if full:
        for item in base["files"]:
            if digest(derived.check_source(item),poll)!=item["sha256"]:
                raise ValidationError("基线质量图内容有变，请重新核实")
    data=dict(source=base,prior=.5,measured_with=snap["geometry"]["height_code"])
    if opts["weighting"]=="tune":
        fit=_tuning(directory(folder,opts["tune_run"]),base,snap,poll,full)
        data.update(tune=fit,prior=fit["prior"])
    return data


def verify(run,plan,full,poll):
    if full:
        expected=freeze(run.parents[2],plan["task_id"],plan["options"],plan,poll,True)
        if expected!=plan["weight_source"]:
            raise ValidationError("权重基线或调参组已经变化，请重新检查")
    else:
        source=plan["weight_source"]
        links=[source["source"]]
        if "tune" in source:
            links.append(source["tune"]["source"])
        for link in links:
            folder=directory(run.parent,link["id"])
            state,snap=_read(folder)
            if link["hash"]!=state["hash"]:
                raise ValidationError("调参或基线运行与检查时不同，请重新核实")
            if plan.get("additional_parents"):
                reports={s["id"]:derived.fingerprint(s) for s in state["completed"]}
                if any(reports.get(k)!=v for k,v in link["reports"].items()):
                    raise ValidationError("跨组基线或调参报告已变化，请重新核实")
            for item in link["files"]:
                derived.check_source(item)

