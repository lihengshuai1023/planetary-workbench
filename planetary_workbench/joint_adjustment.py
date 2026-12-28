"""Versioned relative camera solutions bound to one immutable control network."""
from pathlib import Path
import hashlib
import os
import shutil
import sys
import subprocess
import threading
import uuid

from . import camera_native as native, joint_model as model
from .archive_files import attrs
from .auditstate import atomic_json, fingerprint
from .control_network import (_id, _state, _version, _stale, _run, HEX, checked_bytes)
from .domain import ValidationError, ConflictError
from .production import directory, document, digest, locked, ACTIVE
from .store import now

MODELS={"joint":"整网联合","components":"按连通组","sensor":"按传感器分网"}


class SurfaceChoiceError(ValidationError):
    """Explain only the participating scenes, without exposing local directories."""

    def __init__(self, indices, surfaces):
        super().__init__("各景形状面不同。请核对地形来源，在「共同地形」中选一景。只修改相机副本。")
        groups={}
        for i,surface in zip(indices,surfaces,strict=True):
            row=groups.setdefault(surface["label"],dict(ids=[],name=surface["name"],kind=surface["kind"]))
            row["ids"].append(i)
        self.sources=list(groups.values())


def launch(work,slot,s,module,label):
    """Use the control slot until the isolated worker exits, including cancellation."""
    sha=s["plan_sha256"]
    with locked(work/"worker.lock") as worker,(work/"worker.log").open("xb") as log:
        atomic_json(work/"state.json",s)
        try:
            proc=subprocess.Popen([sys.executable,"-B","-m",module,
                    str(work),sha,str(slot),str(worker)],cwd=Path(__file__).resolve().parent.parent,
                    pass_fds=(slot,worker),start_new_session=True,stdin=subprocess.DEVNULL,
                    stdout=log,stderr=subprocess.STDOUT)
        except OSError as exc:
            s.update(status="failed",message=label+"进程启动失败",finished_at=now())
            atomic_json(work/"state.json",s)
            raise ValidationError(s["message"]) from exc
        threading.Thread(target=proc.wait,daemon=True).start()
    return s


def status(work, *, refresh=True):
    def load():
        s=document(work/"state.json")
        if (s["id"],s["run_id"],s["task_id"])!=(work.name,work.parents[1].name,work.parents[2].name):
            raise ValidationError("相机解与控制网归属不符")
        return s
    s=load()
    if refresh and s["status"] in ACTIVE:
        try:
            with locked(work/"worker.lock"):
                s=load()
                if s["status"] in ACTIVE:
                    message = ("相机复核进程中断，原相机未更改。可重新核对后再试" if work.parent.name == "readbacks"
                               else "平差进程中断，未启用相机。请重新检查并另算")
                    s.update(status="interrupted",message=message,finished_at=now())
                    atomic_json(work/"state.json",s)
        except BlockingIOError:
            pass
    return s


def _work(run,ident):
    return directory(directory(run,"solutions"),_id(ident))


def _read(work):
    s=status(work)
    if s["status"]!="succeeded":
        raise ValidationError("此相机版本尚未完成核验")
    result=document(work/"solution.json")
    if (fingerprint(result)!=s["solution_sha256"] or
            any(result[key]!=s[key] for key in ("task_id","run_id","id","version","network_sha256"))):
        raise ValidationError("相机解指纹或网络归属异常，请重新求解")
    return s,result


def _camera_path(work,record):
    group=directory(directory(work,"output"),"g"+str(record["group"]))
    path=group/("scene-"+str(record["index"])+".cub")
    native.require_private(path)
    if attrs(path.stat())!=record["attrs"]:
        raise ValidationError(f"第 {record['index']+1} 景改正相机已变化，请恢复或另算")
    return path


def verify_terrain(terrain,*,full=False,poll=lambda:None):
    if terrain["path"]:
        path=Path(terrain["path"])
        if (not path.is_file() or path.resolve()!=path or attrs(path.stat())!=terrain["attrs"]
                or full and digest(path,poll)!=terrain["sha256"]):
            raise ValidationError("求解所用形状面发生变化，请重新核验")


def frozen(root,task_id,binding,image_ids,*,full=False,verify_control=False,poll=lambda:None,with_split=False):
    """Resolve one correction per scene: embedded pointing OR a separate ASP file."""
    if not isinstance(binding,dict) or set(binding)!={"run_id","version","id","solution_sha256"}:
        raise ValidationError("需要指定完整的相机解版本")
    run=_run(root,task_id,binding["run_id"])
    work=_work(run,binding["id"])
    s,result=_read(work)
    if s["solution_sha256"]!=binding["solution_sha256"] or s["version"]!=binding["version"]:
        raise ValidationError("相机解版本不符，请重新选择")
    net,token=_version(run,_state(run),binding["version"])
    if token!=s["network_sha256"] or _stale(net["images"]):
        raise ValidationError("相机解所依赖的控制网或来源已变化")
    verify_terrain(result["surface"],full=full,poll=poll)
    if result.get("options",{}).get("height") or result.get("laser"):
        from .height_solution import guard
        guard(result,root,poll if full or verify_control else None)
        if any(r["correction"]!="asp_translation" for r in result["cameras"]):
            raise ValidationError("高程约束相机解的改正方式混用")
    lookup={r["image_id"]:r for r in result["cameras"]}
    if not image_ids or set(image_ids)-lookup.keys():
        raise ValidationError("有输入未参与该相机解，请先将新增景接入同一版本")
    if len({lookup[i]["group"] for i in image_ids})>1:
        raise ValidationError("所选影像属于不同分网，不能当作同一联合解")
    outputs=[]
    for key in image_ids:
        record=lookup[key]
        path=_camera_path(work,record)
        if full and digest(path,poll)!=record["sha256"]:
            raise ValidationError("改正影像内容已变化，请重新平差")
        item=dict(record,path=str(path))
        if record.get("correction")=="asp_translation":
            from .height_solution import corrected
            if not result.get("options",{}).get("height") or record["updated_pointing"]!=record["prior_pointing"]:
                raise ValidationError("相机已改正或缺少高程控制版本，请避免重复施加改正")
            item["adjust_path"]=str(corrected(work,record,poll))
        elif "adjustment" in record:
            raise ValidationError("相机改正方式不唯一，请重新选择版本")
        outputs.append(item)
    proof=dict(binding=binding,updated=outputs,surface=result["surface"],network_sha256=token)
    if with_split and result.get("laser"):
        proof["laser_split"]={k:result["laser"][k] for k in ("collection","reviewed","source","sha256")}
    return proof


class JointAdjustment:
    def __init__(self,service):
        self.service=service

    def _network(self,task,ident):
        return self.service.control._folder(task,ident)

    def history(self,task,ident,*,refresh=True,issues=None):
        run=self._network(task,ident)
        if not (run/"solutions").exists():
            return []
        items=[]
        for work in directory(run,"solutions").iterdir():
            if not HEX.fullmatch(work.name) or work.is_symlink() or not (work/"state.json").is_file():
                continue
            try:
                row=status(work,refresh=refresh)
                if issues is not None and not all(isinstance(row[k],str) and row[k] for k in ("created_at","status")):
                    raise ValidationError("相机解状态不完整")
                items.append(row)
            except (ValueError,KeyError,TypeError,AttributeError,RecursionError) as exc:
                if issues is None or isinstance(exc.__cause__,OSError):
                    raise
                issues.append("相机解 "+work.name[:8]+" 的记录无法读取，已跳过")
        return sorted(items,key=lambda s:s["created_at"],reverse=True)

    def plan(self,task,ident,body):
        if (not isinstance(body,dict) or set(body)-{"version","options","reviewed"}):
            raise ValidationError("请指定控制网版本和相机解参数")
        run=self._network(task,ident)
        net,token=_version(run,_state(run),body.get("version"))
        if _stale(net["images"]):
            raise ValidationError("来源影像已发生变化，请先更新控制网")
        opts=model.options(body.get("options",{}),len(net["images"]))
        task_data=self.service.store.get_task(task)
        laser={}
        if "height" in opts:
            from . import height_solution as vertical
            if opts["height"]["controls"]!="external":
                _,meta,split=self.service.laser.read(task,vertical.reference(opts))
                laser["laser"]=vertical.evidence(meta,split,task_data.get("region"),opts["height"])
            runtime=vertical.height_native.describe(self.service.environment())
        else:
            runtime=native.describe_runtime(self.service.environment())
        cameras=[native.camera(img) for img in net["images"]]
        if len({(v["sensor"],v["observation"],v["instrument"]) for v in cameras})!=len(cameras):
            raise ValidationError("同一相机曝光存在多个处理版本，请仅保留一份")
        tracks=model.tracks(net)
        groups,excluded=model.partition(tracks,cameras,opts)
        used={i for group in groups for i in group["ids"]}
        surface_index=opts["surface_index"]
        if opts.get("surface_model")=="lola128":
            surface=native.local_lola(runtime["data"])
        elif surface_index is None:
            candidates=[native.surface(cameras[i]["shape"],runtime["data"]) for i in sorted(used)]
            if len({s["label"] for s in candidates})>1:
                raise SurfaceChoiceError(sorted(used), candidates)
            surface=candidates[0]
        else:
            surface=native.surface(cameras[surface_index]["shape"],runtime["data"])
        estimated=sum(net["images"][i]["size"] for i in used)+1024**3+sum(g["measures"] for g in groups)*6500
        if "height" in opts:
            if laser:
                estimated+=laser["laser"]["control"]["points"]*48
            estimated+=sum(g["measures"] for g in groups)*1024
            for g in groups:
                vertical.group_request(g,tracks,dict(options=opts,**laser))
        if shutil.disk_usage(run).free<estimated:
            raise ValidationError(f"独立相机副本与平差记录需预留约 {estimated/1024**3:.2f} GiB，请先清理工作台存储")
        warnings=["固定每组一景及与它关联的地面点。仅解姿态，位置和地面点半径不自由调整。",
                  "影像留出用于相对平面检验，无法据此确认独立高程或绝对平面精度。"]
        if opts.get("surface_model")=="lola128":
            warnings.append("临时相机副本使用本机 LOLA 全球地形（约 237 米/格）。它只反映较大范围起伏，不能代替局部地形，也不能用同源激光证明独立精度。")
        if "height" in opts:
            warnings=["仅固定每组锚相机和各景姿态。其余相机各解一个月固三维平移，地面点 XYZ 可调。",
                      "仅使用拟合组。不能以同源高差、第三景预测或平移对照判定独立精度。"]
            if opts["height"]["motion"]=="transverse":
                warnings[0]="固定锚相机和各景姿态。每景仅解垂直于平均拟合视线的两个平移分量，视线方向固定为零。地面点 XYZ 可调。"
            if opts["height"]["seed"]=="shape":
                warnings.append("两解均从原相机的形状面交点和均衡平移起算。地物移动从此初值计量，相机上限仍按总改正检查。形状面可能与激光同源。")
            if laser:
                warnings.extend(["在多轨有效支撑内加入一个高程残差，权重是估算值。已有外部高程的点不叠加光斑约束。",*laser["laser"]["warnings"]])
            if opts["height"]["controls"]!="laser":
                warnings.append("外部地控按标准差加权。单景三维地控只进入有约束解，只有多景同名点参与无约束对照。")
        elif any(t.get("ground") for t in tracks.values()):
            warnings.append("Jigsaw 仅做相对检核。需要外部地控报告时请用月固平移模型。")
        elif any(t.get("weighted") for t in tracks.values() if t["purpose"]=="fit"):
            warnings.append("本次 Jigsaw 使用统一像点权重。原记录中的自定义协方差仅保留在量测表内。")
        if any(r["level"]=="geometry_only" for r in cameras):
            warnings.append("整型 NAC CDR 仅核验几何，辐射单位需另行检查。")
        if excluded:
            warnings.append("不参与分网求解的孤立影像为第 "+"、".join(str(i+1) for i in excluded)+" 景")
        counts={k:sum(t["purpose"]==k for t in tracks.values()) for k in ("fit","tune","check")}
        if not counts["check"]:
            warnings.append("未单独留出终检点，可回到原图量测先另存留出版本。")
        summary=[{k:v for k,v in g.items() if k!="tracks"} for g in groups]
        return dict(**laser,ground=net.get("summary",{}).get("ground",{}),schema=1,task_id=task,run_id=ident,version=net["version"],network_sha256=token,
                    revision=task_data["revision"],region=task_data.get("region"),options=opts,
                    estimate_bytes=estimated,groups=summary,excluded=excluded,tracks=counts,
                    warnings=warnings,runtime=runtime,cameras=cameras,surface=surface)

    def preview(self,task,ident,body):
        plan=self.plan(task,ident,body)
        # An optional hint only. Switching models creates a new plan whose
        # fingerprint includes the chosen file and must be reviewed separately.
        available=False
        if "height" not in plan["options"] and plan["surface"]["kind"]=="ellipsoid":
            try:
                native.local_lola(plan["runtime"]["data"])
                available=True
            except ValidationError:
                pass
        return {k:plan[k] for k in ("groups","excluded","tracks","warnings","estimate_bytes","surface")} | dict(
            lola128_available=available,
            laser=plan.get("laser"),ground=plan.get("ground"),reviewed=fingerprint(plan),shapes=[c["shape"] for c in plan["cameras"]])

    def start(self,task,ident,body):
        run=self._network(task,ident)
        try:
            with locked(run.parents[1]/"slot.lock",grace=.4) as slot:
                plan=self.plan(task,ident,body)
                if body.get("reviewed")!=fingerprint(plan):
                    raise ValidationError("参数、依赖或任务范围发生变化，请重新检查平差方案")
                work=directory(directory(run,"solutions",True),uuid.uuid4().hex,True)
                plan["id"]=work.name
                sha=fingerprint(plan)
                atomic_json(work/"plan.json",plan)
                s={k:plan[k] for k in ("task_id","run_id","version","id","network_sha256","options")}
                s.update(plan_sha256=sha,created_at=now(),status="queued",message="正在准备联合平差",
                         total=4*sum(len(g["ids"]) for g in plan["groups"])+len(plan["groups"])+3,completed=0)
                return launch(work,slot,s,"planetary_workbench.joint_worker","平差")
        except BlockingIOError as exc:
            raise ConflictError("已有构网或平差任务，请等待完成或停止后再试") from exc

    def cancel(self,task,ident,solution):
        work=_work(self._network(task,ident),solution)
        with locked(work/"publish.lock",wait=True):
            s=status(work)
            if s["status"] not in ACTIVE:
                raise ConflictError("该平差已经结束")
            atomic_json(work/"cancel.json",dict(at=now()))
        return dict(s,message="正在停止并清理未启用的副本…")

    def detail(self,task,ident,solution):
        run=self._network(task,ident)
        work=_work(run,solution)
        s,result=_read(work)
        problem=None
        state=net={}
        try:
            state=_state(run)
            net,sha=_version(run,state,s["version"])
            if sha!=s["network_sha256"] or _stale(net["images"]):
                raise ValidationError("控制网来源已变化")
            verify_terrain(result["surface"])
            if result.get("options",{}).get("height") or result.get("laser"):
                from .height_solution import guard,corrected
                guard(result,self.service.store.data_dir,None)
            for record in result["cameras"]:
                _camera_path(work,record)
                if result.get("options",{}).get("height") or result.get("laser"):
                    corrected(work,record)
        except (OSError,KeyError,ValidationError) as exc:
            problem=str(exc)
        data=dict(result,stale=problem,binding={k:s[k] for k in ("run_id","version","id","solution_sha256")})
        if "dem_recipe_sha256" in state or "dem_recipe_sha256" in net:
            from .control_recipe import restore
            try:
                if problem:
                    raise ValidationError("相机版本或来源已变化，不能按原 DEM 组合继续")
                data["dem_recipe"]=restore(run,state,net,result)
            except ValidationError as exc:
                data["dem_recipe_issue"]=str(exc)
            except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError, RecursionError):
                data["dem_recipe_issue"]="原 DEM 组合的版本凭据不完整，请重新核对输入"
        return data

    def compare(self,task,ident,solution,body):
        from .joint_diagnostics import compare
        if not isinstance(body,dict) or set(body)!={"other"}:
            raise ValidationError("请指定对比的相机版本")
        run=self._network(task,ident)
        cases=[_read(_work(run,key))[1] for key in (solution,body["other"])]
        return compare(*cases,(self.export(task,ident,r["id"],"residuals.csv") for r in cases))

    def export(self,task,ident,solution,kind):
        work=_work(self._network(task,ident),solution)
        s,result=_read(work)
        if kind not in ("residuals.csv","measurements.csv","rays.csv","height.csv","predictions.csv","ground.csv") or kind not in result["exports"]:
            raise ValidationError("未知的平差报告")
        return checked_bytes(directory(work,"output")/kind,result["exports"][kind],256*1024**2)
