"""冻结相机版本下的智能选片复核。只取原片小窗，不做密集匹配。"""
import base64
import json
from pathlib import Path
import re
import secrets
import shutil
import tempfile

from . import camera_native, coverage_grid, height_native, joint_adjustment, pair_geometry as geo
from . import production_plan, production_targets, pair_initial
from .auditstate import atomic_json, fingerprint
from .diagnostics import diagnostic_slot
from .domain import ConflictError, ValidationError
from .production import digest, directory, document
from .production_inputs import check_source, reference
from .raster_metadata import reference_status
from .stereo_pairs import identity

SCOPE = "camera-review"
ALGORITHM = ("pair_geometry.py","pair_pixels.py","coverage_quality.py","terrain_model.py","height_camera.cpp",
             "height_native.py","selection_solver.py","selection_alternatives.py","coverage_grid.py","pair_survey.py","pair_initial.py")
KEY = re.compile("[0-9a-f]{64}")


def _code():
    return {name:digest(Path(__file__).with_name(name)) for name in ALGORITHM}


def terrain(catalog, task, solution, opts):
    if opts["surface"]=="reference":
        config=task.get("reference_dem")
        product=production_plan._get_product(catalog,task["id"],config["product_id"]) if config else None
        review=reference_status(task,product)
        if not review["preparation_ready"]:
            raise ValidationError("请先绑定并核对任务参考 DEM。"+"，".join(review["blockers"]))
        return dict(reference(product),kind="reference",datum=config["height_reference"])
    if opts["surface"]=="camera" and solution["surface"]["kind"]=="radius_cube":
        return solution["surface"]
    if opts["visibility_m"]:
        raise geo.SightRangeError("相机没有真实形状面，请使用任务参考 DEM 或关闭局部通视")
    return dict(kind="height",height_m=0. if opts["surface"]=="camera" else opts["height_m"])


def _read_inputs(service,tid,body,poll=lambda **kw:None,cache=None):
    initial=isinstance(body,dict) and body.get("initial") is True
    allowed={"ids","revision","settings","target_version","partition_scope"}|({"initial","confirm_calibrated"} if initial else {"binding"})
    if (not isinstance(body,dict) or set(body)-allowed
            or type(body.get("revision")) is not int or not isinstance(body.get("ids"),list)
            or not 2<=len(body["ids"])<=64):
        raise ValidationError("请在同一相机解算组中选用 2–64 景")
    task=service.store.get_task(tid)
    if body["revision"]!=task["revision"]:
        raise ConflictError("任务版本已变化，请重新打开任务并检查相机解")
    binding=body.get("binding")
    ids=body["ids"]
    if initial:
        pair_initial.validate(ids)
    elif (not isinstance(binding,dict) or set(binding)!={"run_id","id","version","solution_sha256"}
            or any(not isinstance(v,str) or not re.fullmatch("[0-9a-f]{64}" if k=="solution_sha256"
                                                             else "[0-9a-f]{32}",v) for k,v in binding.items())
            or any(not isinstance(v,str) or not 1<=len(v)<=128 for v in ids) or len(set(ids))!=len(ids)):
        raise ValidationError("相机版本或所选影像无效，请从控制网重新带入")
    goals = production_targets.get(service.store,tid)
    if body.get("target_version") is not None:
        if type(body["target_version"]) is not int or body["target_version"]!=goals["version"] or not goals["settings"]:
            raise ConflictError("生产目标已变更，请重新打开相机复核")
    else:
        goals=None
    opts=geo.options(body.get("settings",{}),goals)
    environment=height_native.describe(service.environment())
    if initial:
        images,solution=pair_initial.images(service,task,ids,body.get("confirm_calibrated",False),
                                           opts["surface"],environment,poll,{} if cache is None else cache)
    else:
        solution=joint_adjustment.frozen(service.store.data_dir,tid,binding,ids)
        images=production_plan._images(task,service.catalog,dict(mode="dem",image_ids=ids,pairs=[],
                                        confirm_calibrated=True),environment["prefix"],solution)
    for image in images:
        image["scene"]=identity(image["product_id"])
        if not image["scene"]:
            raise ValidationError("有影像未能确定产品与机位编号")
    if len({i["scene"] for i in images})!=len(images):
        raise ValidationError("同一影像有多个版本，请保留一个版本后重试")
    if not any(geo.pairs(images)):
        raise ValidationError("同源候选不足两次不同观测，跨传感器只用于几何控制")
    surface=terrain(service.catalog,task,solution,opts)
    scope=None
    if "partition_scope" in body:
        from .production_scope import validate
        from .selection_scope import restrict
        scope=validate(body["partition_scope"])
        grid,_,_=restrict(coverage_grid.Grid(task["region"],scope["options"]["sample_m"]),scope)
    else:
        grid=coverage_grid.Grid(task["region"])
    code=_code()
    provenance=dict(task=tid,revision=task["revision"],area=grid.key,binding=binding,
                    sources=[(im["id"],im["camera_sha256"],im["attrs"]) for im in images],
                    network=solution["network_sha256"],surface=fingerprint(surface),environment=fingerprint(environment),
                    algorithm=code,step=opts["step"],visibility_m=opts["visibility_m"])
    if scope:
        provenance["partition_scope"]=scope
    if initial:
        provenance.update(initial=True,confirm_calibrated=body.get("confirm_calibrated",False))
    return dict(task=task,opts=opts,goals=goals,solution=solution,environment=environment,surface=surface,
                images=images,grid=grid,index=fingerprint(provenance),provenance=provenance)


def _check(service,source):
    task=source["task"]
    tid=task["id"]
    if service.store.get_task(tid)["revision"]!=task["revision"]:
        raise ConflictError("研究区或任务版本已经变化，请重新复核")
    if source["goals"] and source["goals"]!=production_targets.get(service.store,tid):
        raise ConflictError("生产目标已变更，请重新复核")
    if source["surface"].get("path"):
        check_source(source["surface"])
    for image in source["images"]:
        check_source(image)
        check_source(image["original"])
    if source["provenance"].get("initial"):
        for im in source["images"]:
            product=production_plan._get_product(service.catalog,tid,im["id"])
            if reference(product)!=dict((k,im[k]) for k in ("id","name","path","size","attrs")):
                raise ConflictError("登记影像已变化，请重新复核")
    else:
        sol=joint_adjustment.frozen(service.store.data_dir,tid,source["solution"]["binding"],
                                    [im["id"] for im in source["images"]])
        if sol!=source["solution"]:
            raise ConflictError("相机解已有变化，请重新复核")
    if source["provenance"]["algorithm"]!=_code():
        raise ConflictError("复核程序已更新，请重启工作台后重新取样")
    if source["environment"]!=height_native.describe(service.environment()):
        raise ConflictError("科学环境已变化，请重新复核")


def _run(runtime,phase,config):
    with (runtime.work/"request.json").open("w+b") as data:
        data.write(json.dumps(dict(config,phase=phase)).encode())
        data.seek(0)
        result=runtime.run([str(runtime.prefix/"bin/python"),"-I","-B",str(Path(__file__).with_name("pair_pixels.py"))],
                           "check-"+phase,stdin=data,timeout=360)
    return json.loads(result)


def _sample(store,source,cache,progress,*,picture=False):
    import numpy as np
    opts=source["opts"]
    grid=source["grid"]
    cells=geo.Cells(grid,opts["step"])
    amount=len(source["images"])
    if cache.get("index")!=source["index"]:
        cache.clear()
        cache.update(index=source["index"],data={})
    records=cache["data"]
    if len(records)==amount:
        return cells,cache["points"],cache["meta"],records
    need=max(i["size"] for i in source["images"])+512*1024**2
    if shutil.disk_usage(store.data_dir).free<need:
        raise ValidationError(f"需要约 {need/1.e9:.2f} GB 临时空间，逐景核验后立即释放副本")
    config=dict(terrain=source["surface"],visibility_m=opts["visibility_m"])
    with diagnostic_slot(store.data_dir), tempfile.TemporaryDirectory(prefix="angle-",dir=store.data_dir/"diagnostics") as folder:
        work=Path(folder)
        runtime=camera_native.Runtime(work,source["environment"],progress)
        if "points" not in cache:
            progress(stage="核对参考地形和区内采样点",completed=0,total=amount)
            np.savez(work/"coordinates.npz",lon=cells.lon,lat=cells.lat)
            meta=_run(runtime,"terrain",config)
            geo.check_sight(opts["visibility_m"],meta["pixel_m"])
            if not meta["support"]:
                raise ValidationError("采样范围内没有可用参考高程，请核对地形的实际覆盖和单位")
            cache.update(meta=meta,points=np.load(work/"points.npy",allow_pickle=False))
        else:
            np.save(work/"points.npy",cache["points"],allow_pickle=False)
        progress(stage="准备推扫相机接口",completed=len(records),total=amount)
        height_native.build(runtime)
        for im,cam in zip(source["images"],source["solution"]["updated"],strict=True):
            scene=im["scene"]
            if scene in records:
                continue
            progress(stage="核对相机副本与底片 · "+scene,completed=len(records),total=amount)
            check_source(im["original"])
            copy=work/"scene-0.cub"
            camera_native.private_copy(cam,copy,progress)
            shift=[0.,0.,0.]
            if cam["correction"]=="asp_translation":
                from .production_cameras import check
                check(Path(cam["adjust_path"]),cam["adjustment"])
                shift=cam["adjustment"]["translation_m"]
            progress(stage=("投影到原图并回查视线 · " if picture else "按原图与真实视线取样 · ")+scene)
            meta=_run(runtime,"preview" if picture else "camera",
                      dict(config,shift=shift,dimensions=[im["samples"],im["lines"]]))
            if meta["n"]!=len(cells.weight) or digest(copy,progress)!=cam["sha256"]:
                raise ValidationError("推扫相机抽样不完整或读取期间副本发生变化")
            check_source(im)
            with np.load(work/"samples.npz",allow_pickle=False) as values:
                samples=dict(values)
                if any(len(v)!=len(cells.weight) for v in samples.values()):
                    raise ValidationError("复核采样数量与研究区不一致")
                records[scene]=samples
            copy.unlink()
            (work/"samples.npz").unlink()
    return cells,cache["points"],cache["meta"],records


def _picture(scene,cells,samples):
    """Display only. Nearest original pixels, scaled independently, never used as masks."""
    import numpy as np
    grid=cells.grid
    values=np.asarray(samples["intensity"])
    if values.shape!=(len(cells.weight),):
        raise ValidationError("相机原图预览没有返回全部取样位置，请重新取样")
    data=np.full(grid.w*grid.h,np.nan)
    data[grid.indices]=values[cells.index]
    data=data.reshape(grid.h,grid.w)
    valid=np.isfinite(data)
    return dict(scene=scene,image=base64.b64encode(coverage_grid._display(data,valid,data.shape)).decode(),
                sample_m=cells.step*grid.scale,step=cells.step,n=len(values),valid=int(np.isfinite(values).sum()))


def prior_reserves(doc):
    keep={}
    if not doc or doc.get("stale") or "repair" in doc.get("options",{}):
        return keep
    parents={g["key"]:frozenset(g["scenes"]) for g in doc["groups"]}
    for b in doc.get("backups",[]):
        if b["primary"] in parents:
            keep.setdefault(parents[b["primary"]],{})[frozenset(b["scenes"])]=b["below"]
    return keep


def comparison(service, tid, result, doc=None):
    """只对比同一范围与同一机位，不把在线概览和原分辨率重算当作同一测量。"""
    if doc is None:
        from .selection_apply import saved
        doc = saved(service,tid)
    # 缺口补选以局部范围为分母，不能与全区复核百分比对照。
    if (not doc or doc.get("stale") or "repair" in doc.get("options",{})
            or doc.get("options",{}).get("partition_scope")!=result.get("partition_scope")):
        return None
    earlier = {tuple(sorted(g["scenes"])):g for g in doc["groups"] if len(g["scenes"])==2}
    if not earlier:
        return None
    prior = []
    rows = {tuple(sorted(r["scenes"])):r for r in result["candidates"]}
    for names,g in earlier.items():
        entry=rows.get(names)
        if entry:
            entry["previous"]=True
        prior.append(dict(scenes=g["scenes"],angle=g.get("angle"),coverage=g.get("coverage"),
                          key=entry["key"] if entry else None,
                          status=entry["status"] if entry else "absent",
                          current=entry["expected"] if entry else None))
    reserves=[]
    for b in doc.get("backups",[]):
        entry=rows.get(tuple(sorted(b["scenes"])))
        if entry:
            entry["previous"]=True
        reserves.append(dict(scenes=b["scenes"],primary=b["primary"],below=b["below"],
            status=entry["status"] if entry else "absent",chosen=bool(entry and entry["chosen"]),
            current=entry["expected"] if entry else None))
    return dict(version=doc["version"],mode=doc["options"]["mode"],mask=doc["options"].get("mask"),backups=reserves,
                coverage=doc["coverage"],repeat=doc["options"].get("repeat",1),
                repeat_basis=doc["options"].get("repeat_basis","pairs"),pairs=prior)


def _record(source,result,requests=None):
    from .selection_alternatives import backup_groups
    reserves=backup_groups(result,[] if requests is None else requests)
    rows={row["key"]:row for row in result["candidates"]}
    pairs=[{k:rows[g["key"]][k] for k in ("left","right")} for g in result["groups"]]
    report={k:result[k] for k in ("options","target_version","cells","surface","images","areas",
                                  "coverage","reachable","gap","satisfied","unique","groups","alternatives","support")}
    report["details"]=[rows[g["key"]] for g in report["groups"]]
    if reserves:
        parents={p["key"]:n for n,p in enumerate(result["groups"])}
        for backup in reserves:
            row=rows[backup["key"]]
            if row["status"]!="eligible" or row["chosen"]:
                raise ValidationError("备用对未通过本次相机复核或已选为主对")
            pairs.append(dict(left=row["left"],right=row["right"],
                              backup_for=parents[backup["primary"]],backup_below=backup["below"]))
            report["details"].append(row)
        report["backups"]=reserves
    if result.get("prior"):
        report["previous"]={k:result["prior"][k] for k in ("version","coverage","repeat","mode","mask")}
        if result["prior"].get("repeat_basis")=="disjoint":
            report["previous"]["repeat_basis"]="disjoint"
    if result.get("before"):
        report["before"]=result["before"]
    return dict(schema=1, provenance=source["provenance"],pairs=pairs,report=report)


def _file(root,tid,binding,key,create=False):
    from .control_network import _run
    if not isinstance(key,str) or not KEY.fullmatch(key):
        raise ValidationError("请选择已保存的相机复核版本")
    base=_run(root,tid,binding["run_id"])
    try:
        return directory(base,"surveys",create)/(key+".json")
    except KeyError as error:
        raise ValidationError("相机复核记录不存在，请重新复核") from error


def certified(catalog,task,opts,solution):
    """把保存时的可审计估计交给实算。任务、地形、相机、像对或格距失配时不能沿用。"""
    key=opts["camera_review"]
    data=document(_file(catalog.store.data_dir,task["id"],solution["binding"],key))
    if fingerprint(data)!=key or data.get("schema")!=1:
        raise ValidationError("相机复核记录已变化，请重新复核")
    origin=data["provenance"]
    report=data["report"]
    survey=report["options"]
    scope=opts.get("partition_scope")
    if scope!=origin.get("partition_scope"):
        raise ConflictError("生产选块与相机复核范围不同，请恢复原分区，或按当前选块重新复核")
    if (origin["task"]!=task["id"] or origin["revision"]!=task["revision"]
            or origin["area"] not in coverage_grid.geometry_keys(task["region"],scope["options"]["sample_m"] if scope else 0)
            or origin["binding"]!=solution["binding"] or origin["network"]!=solution["network_sha256"]
            or data["pairs"]!=opts["pairs"] or report["target_version"]!=opts.get("target_version")):
        raise ConflictError("任务、相机版本、目标或像对分组与复核时不同，请重新复核或解除复核绑定")
    if survey["spacing"]!=opts["resolution_m"]:
        raise ValidationError(f"本次复核使用 {survey['spacing']:g} 米格距。请恢复格距、重新复核或解除复核绑定")
    if fingerprint(terrain(catalog,task,solution,survey))!=origin["surface"]:
        raise ConflictError("用于选片的地形已变化，请重新复核")
    evidence={image:(sha,attrs) for image,sha,attrs in origin["sources"]}
    for cam in solution["updated"]:
        if evidence.get(cam["image_id"])!=(cam["sha256"],cam["attrs"]):
            raise ConflictError("实算相机与复核时不同，请重新复核")
    return dict(report,hash=key,provenance=origin)


class CameraSurvey:
    """与在线推荐共用计算槽。只缓存最近一版取样，重算时可修改筛选条件。"""
    def __init__(self,owner):
        self.owner=owner
        self.service=owner.service
        self.cache={}
        self.initial_hashes={}
        self.last=None

    def status(self,tid,stop=None):
        return self.owner.status(tid,SCOPE,stop)

    def _start(self,tid,stage):
        with self.owner.lock:
            if self.owner.active:
                raise ConflictError("正在计算或保存另一套选片方案，请稍后重试")
            self.owner.active=dict(task_id=tid,search_id=SCOPE,running=True,id=secrets.token_hex(16),
                                   stage=stage,completed=0,total=0)

    def _end(self):
        with self.owner.lock:
            self.owner.active=None

    def _progress(self,**info):
        with self.owner.lock:
            if self.owner.active.get("stopping"):
                raise ValidationError("已停止复核。重试时可复用已完成的相机取样，原有像对分组保留")
            self.owner.active.update(info)

    def run(self,tid,body):
        if isinstance(body,dict) and set(body)=={"stop"}:
            return self.status(tid,body["stop"])
        self._start(tid,"正在核对任务、控制网与相机版本")
        try:
            source=_read_inputs(self.service,tid,body,self._progress,self.initial_hashes)
            task=source["task"]
            reused=len(self.cache["data"]) if self.cache.get("index")==source["index"] else 0
            with self.owner.lock:
                self.last=None
            opts=source["opts"]
            cells,xyz,meta,records=_sample(self.service.store,source,self.cache,self._progress)
            self._progress()
            from .selection_apply import saved
            online=saved(self.service,tid) or {}
            scope=source["provenance"].get("partition_scope")
            mismatch=bool(online) and online.get("options",{}).get("partition_scope")!=scope
            result=geo.recommend(cells,xyz,source["images"],records,opts,source["goals"],self._progress,
                                 keep=prior_reserves({} if mismatch else online))
            self._progress(stage="核对来源与上次选片结果")
            surface=source["surface"]
            label=surface.get("name") or (Path(surface["path"]).name if surface.get("path")
                                           else f"假设高程 {surface['height_m']:g} 米")
            result.update(task_id=tid,revision=task["revision"],binding=source["solution"]["binding"],
                          grid=source["grid"].description(),region=task["region"],reused=reused,
                          surface=dict(meta,label=label,kind=surface["kind"]),token=secrets.token_hex(24))
            if scope:
                result["partition_scope"]=scope
            if mismatch:
                result["different_scope"]=True
            result["prior"]=comparison(self.service,tid,result,online)
            if source["provenance"].get("initial"):
                result.update(initial=True)
            else:
                result["before"]=pair_initial.previous(self.service,source,result)
            _check(self.service,source)
            self._progress()
            with self.owner.lock:
                self.last=(source,cells,xyz,records,result)
            return result
        finally:
            self._end()

    def _current(self,tid,body,fields):
        if (not isinstance(body,dict) or set(body)!=fields or any(not isinstance(v,str) for v in body.values())):
            raise ValidationError("请先完成相机复核，再选择已有结果")
        with self.owner.lock:
            item=self.last
            if not item or item[-1]["task_id"]!=tid or item[-1]["token"]!=body["token"]:
                raise ConflictError("复核结果已过期，请重新计算")
        if self.service.store.get_task(tid)["revision"]!=item[-1]["revision"]:
            raise ConflictError("任务版本已变化，请重新复核")
        return item

    def view(self,tid,body):
        source,cells,xyz,records,result=self._current(tid,body,{"token","key"})
        row=next((r for r in result["candidates"] if r["key"]==body["key"]),None)
        if row is None:
            raise ValidationError("所选像对不在复核结果中")
        inventory={im["scene"]:im for im in source["images"]}
        group=[inventory[s] for s in row["scenes"]]
        _,_,flags=geo.pair(cells,xyz,group,records,source["opts"])
        return dict(layers=geo.render(cells,flags,source["opts"]["rmse"] is not None),
                    pictures=[_picture(s,cells,records[s]) for s in row["scenes"]])

    def picture(self,tid,body):
        """Densify one registered camera without mutating the decision grid or score."""
        self._start(tid,"检查原图与相机版本")
        try:
            source,cells,_,records,_=self._current(tid,body,{"token","scene","level"})
            scene,level=body["scene"],body["level"]
            if scene not in records or level not in ("sample","medium","fine"):
                raise ValidationError("请从本次复核的影像和预览密度中选择")
            _check(self.service,source)
            if level=="sample":
                return _picture(scene,cells,records[scene])
            key=(scene,level)
            pictures=self.cache.setdefault("pictures",{})
            if key in pictures:
                return dict(pictures[key],reused=True)
            i=next(i for i,im in enumerate(source["images"]) if im["scene"]==scene)
            sol=source["solution"]
            local=dict(source,images=[source["images"][i]],solution=dict(sol,updated=[sol["updated"][i]]),
                       opts=dict(source["opts"],step=2 if level=="medium" else 1,visibility_m=0))
            cells,_,_,pixels=_sample(self.service.store,local,{},self._progress,picture=True)
            result=_picture(scene,cells,pixels[scene])
            _check(self.service,source)
            self._progress()
            if len(pictures)>=8:
                pictures.pop(next(iter(pictures)))
            pictures[key]=result
            return dict(result,reused=False)
        finally:
            self._end()

    def saved(self,tid,body):
        """重开同版相机使用的历史参数。需要再次计算，不能从摘要伪造可运行的推荐。"""
        from .control_network import _run
        if isinstance(body,dict) and body.get("initial") is True:
            return pair_initial.history(self.service,tid,body)
        if not isinstance(body,dict) or set(body)-{"binding","ids","revision","target_version","partition_scope"}:
            raise ValidationError("请从已核验的解算组查看复核记录")
        source=_read_inputs(self.service,tid,body)
        run=_run(self.service.store.data_dir,tid,body["binding"]["run_id"])
        if not (run/"surveys").exists():
            return dict(items=[],issues=[])
        items=[]
        issues=[]
        for path in directory(run,"surveys").glob("*.json"):
            if not KEY.fullmatch(path.stem):
                continue
            try:
                value=document(path)
                if fingerprint(value)!=path.stem or value.get("schema")!=1:
                    raise ValidationError("记录指纹不符")
                prov=value["provenance"]
                report=value["report"]
                if (prov["task"]!=tid or prov["binding"]!=body["binding"] or
                        [i[0] for i in prov["sources"]]!=body["ids"]):
                    continue
                current=(prov["revision"]==body["revision"] and prov["area"]==source["grid"].key
                         and prov.get("partition_scope")==source["provenance"].get("partition_scope")
                         and report["target_version"]==body.get("target_version"))
                items.append(dict(hash=path.stem,modified=path.stat().st_mtime*1000,current=current,
                                  revision=prov["revision"],settings=report["options"],coverage=report["coverage"],
                                  target_version=report["target_version"],surface=report["surface"]["label"],
                                  groups=[g["key"] for g in report["groups"]],backups=report.get("backups",[])))
            except (OSError,TypeError,KeyError,ValueError,AttributeError,IndexError):
                issues.append("记录 "+path.stem[:8]+" 无法读取或内容发生变化")
        return dict(items=sorted(items,key=lambda i:-i["modified"]),issues=issues)

    def apply(self,tid,body):
        from .production_pairs import MAX_PAIRS
        self._start(tid,"核对并保存像对组合")
        try:
            requests=[]
            if isinstance(body,dict) and "backups" in body:
                body=dict(body)
                requests=body.pop("backups")
                if not isinstance(requests,list):
                    raise ValidationError("请从本次相机复核中选择备用对")
            source,cells,xyz,records,result=self._current(tid,body,{"token"})
            initial=source["provenance"].get("initial")
            if not initial and not 1<=len(result["groups"])<=MAX_PAIRS:
                raise ValidationError(f"请选择 1–{MAX_PAIRS} 对，调整条件后再试")
            _check(self.service,source)
            self._progress()
            if initial and requests:
                raise ValidationError("请先完成联合平差，再按更新的相机核验备用对")
            record=_record(source,result,requests)
            if requests:
                from .pair_backup import freeze
                report=record["report"]
                report["spatial_support"]=freeze(report,cells,xyz,source["images"],records,self._progress)
            if initial:
                key=pair_initial.save(self.service,tid,record)
                return dict(hash=key,initial=True,ids=[i["id"] for i in source["images"]],pairs=record["pairs"],
                            coverage=result["coverage"],revision=source["task"]["revision"])
            key=fingerprint(record)
            path=_file(self.service.store.data_dir,tid,result["binding"],key,True)
            if path.exists() or path.is_symlink():
                if fingerprint(document(path))!=key:
                    raise ConflictError("已保存的复核记录发生变化，请检查任务目录")
            else:
                atomic_json(path,record)
            return dict(hash=key,pairs=record["pairs"],spacing=result["options"]["spacing"],
                        target_version=result["target_version"],coverage=result["coverage"],
                        satisfied=result["satisfied"],revision=result["revision"])
        finally:
            self._end()

