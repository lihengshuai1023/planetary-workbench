"""Execute relative Jigsaw solutions on exclusive, disposable image copies."""
from collections import defaultdict
import json
import math
from pathlib import Path
import sys
import tempfile
import traceback

from . import camera_native as native, joint_diagnostics as metrics, joint_model as model
from .archive_files import attrs
from .auditstate import atomic_json, fingerprint
from .control_network import _version, _state, _stale
from .domain import ValidationError
from .joint_adjustment import verify_terrain
from .production import document, digest, locked, worker_locks
from .production_inputs import describe_camera
from .store import now


class Cancelled(Exception):
    pass


def read_rays(runtime,paths,tracks,required,limit,name,advance,translations=None):
    references=defaultdict(list)
    for key,t in tracks.items():
        for i,xy in t["sl"].items():
            references[i].append((key,xy))
    rays={}
    for i,path in paths.items():
        advance(f"{'改正前' if name=='before' else '改正后'}回读第 {i+1} 景 · {len(references[i])} 个原像位置")
        for j in range(0,len(references[i]),12000):
            rows=references[i][j:j+12000]
            mapped=runtime.query(path,[p for k,p in rows],f"{name}-{i}-{j}",
                                 translation=translations[i] if translations else None)
            for (code,xy),ray in zip(rows,mapped):
                if (not ray or not all(map(math.isfinite,ray)) or not 0<=ray[-1]<=limit or math.dist(xy,ray[:2])>1.e-5 or
                        not .95*metrics.RADIUS<math.hypot(*ray[2:5])<1.05*metrics.RADIUS):
                    if (code,i) in required:
                        raise model.MeasurementProblem(
                            f"第 {i+1} 景拟合点 {code} 未通过相机往返（上限 {limit} px）。请检查原图坐标与地形范围",
                            [i],tracks,[(code,i)])
                    continue
                rays[code,i]=ray
    return rays


def solve(work,folder,state,plan,poll,advance):
    run=work.parents[1]
    net,sha=_version(run,_state(run),plan["version"])
    if sha!=plan["network_sha256"] or _stale(net["images"]):
        raise ValidationError("控制网指纹或原始影像已变化，请重新核验")
    opts=plan["options"]
    tracks=model.tracks(net)
    groups,isolated=model.partition(tracks,plan["cameras"],opts)
    terrain=dict(plan["surface"])
    runtime=native.Runtime(folder,plan["runtime"],poll)
    advance("正在检查工具、编译 ISIS 推扫相机接口")
    runtime.build()
    vertical=None
    if "height" in opts:
        from . import height_solution as vertical
        advance("核对地控与拟合分组，准备 ASP 相机接口")
        vertical.prepare(runtime,plan,work.parents[4])
    advance("核验共同形状面与影像来源")
    verify_terrain(terrain)
    if terrain["path"]:
        terrain["sha256"]=digest(Path(terrain["path"]),poll)
    paths,serial,prior,indices={},{},{},{}
    required=set()
    for n,g in enumerate(groups):
        local=folder/f"g{n}"
        local.mkdir(mode=0o700)
        required.update((k,i) for k,ids in g["tracks"].items() for i in ids)
        for i in g["ids"]:
            image=net["images"][i]
            advance(f"核验并复制第 {i+1} 景 · {image['name']}")
            path=paths[i]=local/f"scene-{i}.cub"
            indices[i]=n
            native.private_copy(image,path,poll)
            prior[i]=native.pointing_hash(path)
            if terrain["label"]!=plan["cameras"][i]["shape"]:
                runtime.change_surface(path,terrain)
            serial[i]=runtime.serial(path)
            if len(set(serial.values()))!=len(serial):
                raise ValidationError(f"第 {i+1} 景的 ISIS 序列号重复，请移除同次曝光的其他版本")
    before=read_rays(runtime,paths,tracks,required,opts["roundtrip_px"],"before",advance)
    proj,project=metrics.projection([before[k] for k in sorted(required)],opts["projection"])
    projected={key:project(before[key]) for key in required}
    baselines=[]
    solutions=[]
    residuals=[]
    for n,g in enumerate(groups):
        advance(f"第 {n+1}/{len(groups)} 组 · 逐景平移、连接核验与"+("月固平移求解" if vertical else " Jigsaw 求解"))
        baselines.append(metrics.baseline(g,tracks,projected,opts["huber_m"]))
        local=folder/f"g{n}"
        if vertical:
            seeds=None
            if opts["height"].get("seed")=="shape":
                seeds=metrics.shape_seeds(g,before,projected,proj,baselines[-1])
            details,rows=vertical.solve(runtime,local,g,tracks,plan,advance,seeds)
            args=["height_solver",details["height"]["algorithm"]]
        else:
            log,keys,args=model.solve(runtime,local,paths,serial,g,tracks,opts)
            details,rows=model.validate_solution(local,g,tracks,serial,log,keys)
            atomic_json(local/"points.json",keys)
        residuals.extend(rows)
        solutions.append(dict(plan["groups"][n],**details,command=args))
    translations={i:v for d in solutions for i,v in d.get("translations",{}).items()}
    after=read_rays(runtime,paths,tracks,required,opts["roundtrip_px"],"adjusted",advance,translations)
    records=[]
    for i,path in paths.items():
        advance(f"核对第 {i+1} 景改正版本及指向表")
        native.require_private(path)
        meta=describe_camera(path,declared=True,geometry_only=True)
        original=plan["cameras"][i]
        if (runtime.serial(path)!=serial[i] or not meta["attached_camera"] or
                any(meta[k]!=original[k] for k in ("sensor","instrument","product_id","samples","lines","start","stop"))):
            raise ValidationError(f"第 {i+1} 景的回读相机与输入不符")
        post=native.pointing_hash(path)
        if vertical:
            if post!=prior[i]:
                raise ValidationError(f"第 {i+1} 景姿态表意外变化，请检查原始输入")
            method=vertical.describe(folder,indices[i],i,solutions)
        else:
            correction=solutions[indices[i]]["corrected_angles"][i]
            if max(map(abs,correction.values()))>1e-10 and post==prior[i]:
                raise ValidationError(f"第 {i+1} 景指向表未写入改正，不能继续")
            method=dict(correction="embedded_jigsaw",angles_deg=correction)
        held=[v for (k,j),v in after.items() if i==j and tracks[k]["purpose"]=="check"]
        records.append(dict(index=i,group=indices[i],image_id=original["image_id"],instrument=meta["instrument"],
            product_id=meta["product_id"],sensor=meta["sensor"],serial=serial[i],level=meta["level"],
            input_sha256=original["source_sha256"],prior_pointing=prior[i],updated_pointing=post,
            sha256=digest(path,poll),attrs=attrs(path.stat()),size=path.stat().st_size,
            max_roundtrip_px=max(v[-1] for (k,j),v in after.items() if j==i),
            check_measurements=len(held),**method))
    advance("统计分景留出结果、失效位置与相对平移基线")
    evaluation=metrics.evaluate(folder,plan,tracks,groups,before,after,residuals,proj,project,baselines)
    exports={k:digest(folder/k,poll) for k in ("residuals.csv","measurements.csv","rays.csv")}
    if vertical:
        vertical.verify_code(runtime)
        vertical.guard(plan,work.parents[4],poll)
        exports.update(vertical.summarize(folder,groups))
        if plan.get("laser"):
            (folder/"control.npy").unlink()
    runtime.verify()
    verify_terrain(terrain)
    if _stale(net["images"]):
        raise ValidationError("运行期间底片属性发生变化，未发布相机解")
    result={k:plan[k] for k in ("schema","task_id","run_id","id","version","network_sha256","revision",
                                "options","warnings","tracks","region")}
    result.update(completed_at=now(),surface=terrain,cameras=records,groups=solutions,excluded=isolated,
                  benchmark=baselines,diagnostics=evaluation,exports=exports,plan_sha256=state["plan_sha256"])
    if plan.get("laser"):
        result["laser"]=plan["laser"]
    if plan.get("ground"):
        result["ground"]=plan["ground"]
    # Normalize integer keys before hashing so a save/load round trip is stable.
    return json.loads(json.dumps(result,allow_nan=False))


def execute(work,token):
    state=document(work/"state.json")
    def poll():
        if (work/"cancel.json").exists():
            raise Cancelled()
    def advance(msg):
        poll()
        state.update(status="running",message=msg,completed=min(state["total"]-1,state["completed"]+1))
        atomic_json(work/"state.json",state)
    try:
        plan=document(work/"plan.json")
        if (fingerprint(plan)!=token or token!=state["plan_sha256"] or
                (plan["id"],plan["run_id"],plan["task_id"])!=(work.name,work.parents[1].name,work.parents[2].name)):
            raise ValidationError("平差快照或任务归属发生变化")
        with tempfile.TemporaryDirectory(prefix="work-",dir=work) as scratch:
            folder=Path(scratch)
            result=solve(work,folder,state,plan,poll,advance)
            with locked(work/"publish.lock",wait=True):
                poll()
                atomic_json(work/"solution.json",result)
                folder.rename(work/"output")
                state.update(status="succeeded",message=f"已核验 {len(result['cameras'])} 景更新相机",
                    completed=state["total"],finished_at=now(),solution_sha256=fingerprint(result))
                atomic_json(work/"state.json",state)
        return
    except Cancelled:
        status,message="cancelled","已停止，未发布改正相机"
    except Exception as exc:
        traceback.print_exc()
        if isinstance(exc,model.MeasurementProblem):
            state["review"]=exc.review
        status,message="failed",str(exc)[:1800] or "平差失败，请检查输入相机"
    state.update(status=status,message=message,finished_at=now())
    atomic_json(work/"state.json",state)


if __name__=="__main__":
    path, token, *handles = sys.argv[1:]
    work = Path(path)
    with worker_locks(work, work.parents[3] / "slot.lock", handles):
        execute(work, token)
