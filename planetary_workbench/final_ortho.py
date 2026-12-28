"""Project each original image with the solution and terrain that travel together."""
import math
from pathlib import Path
import re

from . import production_derived as derived
from .auditstate import atomic_json
from .domain import ValidationError
from .production import digest, document
from .production_grid import interpolation_grid, make_grid, pixel_size, TILE_SIZES
from .production_inputs import check_source

SCRIPTS = ("final_ortho.py","ortho_support.py","solar_geometry.py","solar_field.py","terrain_worker.py","terrain_model.py",
           "production_raster.py","production_tools.py","production_cameras.py","production_tiles.py")


def signatures():
    return {p:digest(Path(__file__).with_name(p)) for p in SCRIPTS}


def reference_grid(grid,opts,warnings):
    """Retain real terrain beyond the output AOI, never expand image coverage."""
    from .production_grid import MAX_EDGE, MAX_PIXELS
    distance=max(opts.get("sun_m",0),opts.get("trace_m",0))
    padding=math.ceil(1.25*distance/grid["resolution_m"])+4
    grid["reference_padding"]=padding
    padded=interpolation_grid(grid)
    w,h=padded["width"],padded["height"]
    if "tiling" not in padded and (max(w,h)>MAX_EDGE or w*h>MAX_PIXELS):
        raise ValidationError(f"参考地形加上通视和光照邻域后为 {w} × {h} 格。请勾选「大范围分块处理」，或减小检查距离")
    warnings.append(f"参考 DEM 按正射格距额外保留每侧 {padding} 格邻域，仅供局部检查。原地形分辨率和缺测仍会限制判断，外圈不计入成图覆盖。")
    if opts.get("trace_m"):
        warnings.append(f"按相机行时检查 {opts['trace_m']:g} 米内的地形遮挡，未检查的远处仍可能遮挡。")
    if opts.get("sun_m"):
        warnings.append(f"按拍摄时的太阳方向估计 {opts['sun_m']:g} 米内的阴影。未知区不推断，不能据此认定永久阴影。")


def settings(raw):
    base = {"mode","parent_id","resolution_m","image_ids","surface","tile_size","trace_m","sun_m","follow_tiles"}
    if "follow_tiles" in raw and (raw["follow_tiles"] is not True or "tile_size" in raw):
        raise ValidationError("请选择沿用地形分块或指定像元边长")
    if set(raw)-base:
        raise ValidationError("仅能使用所选 DEM 对应的相机版本，请重新打开正射设置")
    ids = raw.get("image_ids")
    if (not isinstance(ids,list) or not 1<=len(ids)<=64 or
            not all(isinstance(i,str) and re.fullmatch("[a-zA-Z0-9_-]{1,96}",i) for i in ids)
            or len(set(ids)) != len(ids)):
        raise ValidationError("请从同一版本勾选 1–64 景不同的影像")
    if raw.get("surface") not in ("stereo","product"):
        raise ValidationError("请选择纯立体或最终地形")
    opts = dict(raw,resolution_m=pixel_size(raw.get("resolution_m")),trace_m=raw.get("trace_m",0))
    if "tile_size" in opts and (type(opts["tile_size"]) is not int or opts["tile_size"] not in TILE_SIZES):
        raise ValidationError("请选择列表中的正射分块边长")
    if type(opts["trace_m"]) not in (int,float) or not 0<=opts["trace_m"]<=20000:
        raise ValidationError("局部遮挡检查距离为 0 到 20000 米，填 0 可关闭")
    if "sun_m" in opts and (type(opts["sun_m"]) not in (float,int) or not 0<=opts["sun_m"]<=20000):
        raise ValidationError("太阳方向的地形检查距离为 0 到 20000 米，填 0 可关闭")
    return opts


def prepare(catalog,task,report,opts,path,state,source,invalid):
    from . import height_native
    step = next((s for s in state["completed"] if s["id"]=="merged" and s["kind"]=="dem"),None)
    if not step or "merged" in invalid:
        raise ValidationError("缺少可核验的融合 DEM，请先完成地形融合")
    result = step["result"]
    if result.get("height_reference")!="sphere_1737400" or result.get("unit")!="m" or not result.get("fusion"):
        raise ValidationError("上游没有可核对的月球高程基准与融合记录")
    final = opts["surface"]=="product"
    stats = result["raster"] if final else result["fusion"]["stereo"]
    if not stats.get("valid_pixels"):
        raise ValidationError("所选地形没有有效高程，请检查冲突区或补选立体像对")
    files = [derived.registered(path,step,role) for role in
             ([opts["surface"],"fill","risks"] if final else ["stereo","risks"])]
    by_id = {v["id"]:i for i,v in enumerate(source["images"])}
    if set(opts["image_ids"])-by_id.keys():
        raise ValidationError("新增影像需先接入同版相机解。请从本次融合来源中选择")
    images,solution = derived.select_images(catalog.store.data_dir,source,[by_id[i] for i in opts["image_ids"]])
    dem = source["grids"]["output"]
    edge = opts.get("tile_size")
    if opts.get("follow_tiles"):
        from .production_grid import inherited_edge
        edge = inherited_edge(task["region"], dem, opts["resolution_m"])
    grid = make_grid(task["region"],opts["resolution_m"],kind="output",tile_size=edge,
                     partition_scope=dem.get("partition_scope"))
    if grid["proj"]!=dem["proj"] or dem["radius_m"]!=1737400:
        raise ValidationError("正射格网与地形投影或月球基准不一致")
    if opts["trace_m"] > 512*dem["resolution_m"]:
        raise ValidationError(f"局部遮挡距离请降至 {512*dem['resolution_m']:g} 米内，避免将全区外推为可见")
    sun=opts.get("sun_m",0)
    if sun and not dem["resolution_m"]<=sun<=512*dem["resolution_m"]:
        raise ValidationError(f"太阳方向的检查距离请填 {dem['resolution_m']:g}–{min(20000,512*dem['resolution_m']):g} 米，或填 0 关闭")
    warnings = ["按上游运行的相机和地形版本逐景正射。保留原定量单位，缺高程和插值邻域不完整处可能留空。"]
    if opts.get("follow_tiles"):
        blocks = grid["tiling"]
        warnings.append(f"按上游地形块宽换算为 {edge} 像元，正射 {blocks['rows']} 行 × {blocks['cols']} 列。格距和成图范围保持不变。")
    if final and sum(result["fusion"]["fill"].values()):
        warnings.append("最终地形含补缺。每景将另存位置与插值邻域受补缺影响的标志。")
    if opts["trace_m"]:
        warnings.append("遮挡按局部地形和推扫时刻估计，未检查的远处与地形空洞不能当作通视。只在融合择优时参考。")
    if sun:
        warnings.append(f"按每景拍摄时的太阳方向检查 {sun:g} 米内地形。仅估计局部阴影，不判断永久阴影。地形缺测、补缺和远处遮挡仍需复核。")
    title = "最终 DEM" if final else "纯立体 DEM"
    keep = sum(im["size"]+im["samples"]*im["lines"]*4 for im in images)
    pixels = grid["width"]*grid["height"]
    estimate = keep+max(im["size"] for im in images)+sum(f["size"] for f in files)+pixels*(12*len(images)+28)
    estimate += dem["width"]*dem["height"]*12
    if sun:
        estimate+=pixels*len(images)*10+dem["width"]*dem["height"]*8+len(images)*65536
    data = dict(title=f"{title} 重新正射 · {len(images)} 景",grids=dict(output=grid,dem=dem),
                images=images,camera_solution=solution,reference=None,estimate=estimate,warnings=warnings,
                upstream=derived.freeze_parent(path,state,[step],files),
                geometry=height_native.describe(report) if opts["trace_m"] or sun else None,
                algorithm=signatures())
    if source.get("targets"):
        data["targets"]=source["targets"]
    return data


def steps(plan):
    from .production_plan import build_steps
    # Each orthorectification consumes one camera and the immutable upstream
    # terrain. It never recalibrates, rewrites the terrain or fits a new pair.
    result = build_steps("camera",plan["images"])
    for step in list(result):
        if step["kind"]!="camera":
            raise ValidationError("需要上游的定标相机，不能重复处理原片")
        j=step["index"]
        result.append(dict(id=f"ortho-{j+1}",kind="ortho",label=f"{j+1} · 地形正射 · "+plan["images"][j]["product_id"],
                           index=j,tools=["mapproject_single","python"]+(["campt"] if plan["options"].get("sun_m") else []),
                           dependencies=[step["id"]]))
    return result


def _probe(ctx, req, script):
    from .production_tools import ToolError,target_grid
    atomic_json(ctx.work/"support-input.json",req)
    ctx.command("python","-I","-B",script,"probe")
    grid = document(ctx.work/"probe.json")
    if not grid:
        return None
    args = ["--bundle-adjust-prefix","ba"] if req["shift"] is not None else []
    try:
        for key in ("plane","hole"):
            ctx.command("mapproject_single","-t","isis","--threads","1",*args,*target_grid(grid),
                        key+".tif","camera.cub","probe-"+key+".tif")
    except ToolError:
        return None
    return grid


def reference_audit(ctx,result):
    """Use the exact terrain and camera copies that just drove mapproject."""
    for name in SCRIPTS:
        if ctx.plan["algorithm"].get(name)!=digest(Path(__file__).with_name(name)):
            raise ValidationError("正射或地形检查程序已更新，请重新检查方案")
    parent=next(item for item in ctx.state["completed"] if item["id"]==ctx.parents[1])
    sha=next(item["sha256"] for item in parent["files"] if item["role"]=="product")
    return annotate(ctx,result,interpolation_grid(ctx.grid),sha)


def execute(ctx):
    from . import production_tools
    for k in SCRIPTS:
        if digest(Path(__file__).with_name(k)) != ctx.plan["algorithm"].get(k):
            raise ValidationError("正射或地形核查程序有变动，请重新检查")
    if ctx.step["kind"]=="camera":
        return production_tools.camera(ctx)
    inputs = {f["role"]:f for f in ctx.plan["upstream"]["files"]}
    terrain = inputs[ctx.opts["surface"]]
    ctx.copy(check_source(terrain),"terrain.tif",terrain["sha256"])
    result = production_tools.project(ctx)
    return annotate(ctx,result,ctx.plan["grids"]["dem"],terrain["sha256"],
                    fill=inputs.get("fill",{}).get("path"),risks=inputs["risks"]["path"])


def annotate(ctx,result,dem,sha,*,fill=None,risks=None):
    from . import height_native, camera_native
    ctx.save(activity="核对正射地形支撑、补缺影响和邻域")
    solution=ctx.plan.get("camera_solution")
    ref=solution["updated"][ctx.step["index"]] if solution else {}
    req = dict(run_id=ctx.run.name, grid=ctx.grid, dem=dem,trace_m=ctx.opts.get("trace_m",0),
               fill=fill,risks=risks,
               product="publish/"+next(f["name"] for f in ctx.files if f["role"]=="product"),
               shift=ref.get("adjustment",{}).get("translation_m"), samples=ctx.image["samples"],lines=ctx.image["lines"])
    script = str(Path(__file__).with_name("ortho_support.py"))
    req["probe"] = _probe(ctx,req,script)
    if ctx.opts.get("sun_m"):
        from .solar_geometry import acquire
        req["solar"]=acquire(ctx,req)
    if req["trace_m"] or req.get("solar"):
        ctx.save(activity="核对推扫行时与地形遮挡")
        runtime=camera_native.Runtime(ctx.work,ctx.plan["geometry"],ctx.poll)
        height_native.build(runtime)
        (ctx.work/"camera.cub").rename(ctx.work/"scene-0.cub")
    atomic_json(ctx.work/"support-input.json",req)
    ctx.command("python","-I","-B",script,"inspect")
    report = document(ctx.work/"support.json")
    ctx.deliver("terrain-support.tif","terrain-support.tif","support")
    if req["trace_m"]:
        ctx.deliver("visibility.tif","visibility.tif","visibility")
    if req["trace_m"] or req.get("solar"):
        ctx.deliver("view-samples.csv","view-samples.csv","observers")
    if req.get("solar"):
        ctx.deliver("illumination.tif","illumination.tif","illumination")
        ctx.deliver("sun-margin.tif","sun-margin.tif","sun_margin")
        ctx.deliver("sun-samples.csv","sun-samples.csv","sun_samples")
    if result.get("surface")=="reference_dem":
        report["terrain_source"]="reference"
        report["fill_history"]="unknown"
    if solution:
        result=dict(result,camera_binding=solution["binding"])
    return dict(result,terrain_support=report,terrain_sha256=sha)

