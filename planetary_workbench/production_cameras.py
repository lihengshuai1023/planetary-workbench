"""Versioned ASP translations travel with their own base CUB at every step."""
from pathlib import Path
import math

from .domain import ValidationError


def active(ctx):
    binding=ctx.plan.get("camera_solution") or {}
    chosen=binding.get("updated",[])
    flags=[c.get("correction")=="asp_translation" for c in chosen]
    if not any(flags):
        return False
    if not all(flags) or ctx.opts.get("bundle") or ctx.opts.get("control_network"):
        raise ValidationError("相机改正版本不一致或重复，请解除双景平差")
    return True


def reference(ctx,index):
    return ctx.plan["camera_solution"]["updated"][index]


def check(path,info):
    from .production import digest
    if path.is_symlink() or not path.is_file() or path.stat().st_size>4096 or digest(path)!=info["sha256"]:
        raise ValidationError("相机平移文件与选中的高程约束版本不一致")
    try:
        values=list(map(float,path.read_text(encoding="ascii").split()))
    except (UnicodeError,ValueError) as exc:
        raise ValidationError("无法读取 ASP 改正文件") from exc
    # VW also serializes the identity pixel offset and scale.
    if len(values)==10 and values[7:]==[0.,0.,1.]:
        values=values[:7]
    if len(values)!=7 or values[3:]!=[1.,0.,0.,0.] or not math.dist(values[:3],info["translation_m"])<1e-7:
        raise ValidationError("相机文件必须只含当前版本的平移，不得另含旋转或像元偏移")


def attach(ctx,ref):
    from .height_solution import verify_adjustment
    name="camera.adjust"
    info=ref["adjustment"]
    path=verify_adjustment(Path(ref["adjust_path"]),ref)
    ctx.copy(path,name,info["sha256"])
    check(ctx.work/name,info)
    ctx.deliver(name,name,"camera_adjustment")
    return dict(translation_m=info["translation_m"],adjustment_sha256=info["sha256"],
                sampling_frame="base_camera",measures_verified=info["projections"],
                projection_error_px=info["error_px"])


def apply(ctx,spec):
    if not active(ctx):
        return []
    for parent,index,cube in spec:
        rec=reference(ctx,index)
        if rec["image_id"]!=ctx.plan["images"][index]["id"]:
            raise ValidationError("高程约束相机与指定影像不一致")
        name="ba-"+Path(cube).stem+".adjust"
        ctx.dependency(parent,name,"camera_adjustment")
        check(ctx.work/name,rec["adjustment"])
    return ["--bundle-adjust-prefix","ba"]

def project_window(ctx,cube,index,xyz,nominal):
    """Use the translated camera for hit positions and round trips.

    Include exterior nominal projections *only* as extra padding when a
    boundary sample cannot be seen by this sensor. Never count those as hits.
    """
    from .camera_native import Runtime
    ref=reference(ctx,index)
    shift=ref["adjustment"]["translation_m"]
    runtime=Runtime(ctx.work,ctx.plan["camera_solution"]["locator"],ctx.poll)
    if not runtime.bridge.is_file():
        runtime.build()
    runtime.verify()
    points=[[x-d for x,d in zip(p,shift,strict=True)] for p in xyz]
    mapped=runtime.query(ctx.work/cube,points,f"check-window-{index}","checked_xyz")
    corrected=[]
    motion=[]
    for v,p in zip(mapped,nominal,strict=True):
        if v is not None:
            x,y,miss,pixels=v
            if miss>2 or pixels>.25:
                raise ValidationError("改正相机的研究区反算往返过大，请核实相机和形状面")
            corrected.append((x,y))
            motion.append(math.dist((x,y),p))
    if len(corrected)<3:
        raise ValidationError(f"第 {index+1} 景改正后只有 {len(corrected)} 个可核验投影点，请缩小研究区或手动指定窗口")
    padding=sum(p is None for p in mapped)
    bounds=[]
    if padding:
        # Extend conservatively instead of losing the borders of a narrow
        # strip. A margin is still applied by the window builder afterwards.
        bound=math.ceil(max(motion))
        edge=[v for v,w in zip(nominal,mapped) if w is None]
        xs,ys=zip(*edge)
        bounds=[(min(xs)-bound,min(ys)-bound),(max(xs)+bound,max(ys)+bound)]
    return corrected,dict(bounds_padding=bounds,corrected_count=len(motion),outside_count=padding,
                          max_shift_px=max(motion),adjustment_sha256=ref["adjustment"]["sha256"])
