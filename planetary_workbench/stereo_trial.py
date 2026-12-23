"""小窗试匹配。与正式立体共用相机、裁窗、参数和实际 ASP 调用。"""
import math
from pathlib import Path

from .auditstate import atomic_json
from .domain import ValidationError
from .production_grid import pixel_size

METHODS = {
    "asp_bm": ("BM · 仿射极线","asp_bm","affineepipolar"),
    "asp_mgm": ("MGM · 仿射极线","asp_mgm","affineepipolar"),
    "local_mgm": ("MGM · 局部极线","asp_mgm","local_epipolar"),
    "map_bm": ("BM · 参考地形预投影","asp_bm","none"),
    "map_mgm": ("MGM · 参考地形预投影","asp_mgm","none"),
    "custom": ("自定义密集匹配","custom","affineepipolar"),
}
ZONES = {"area":"当前研究区","flat":"相对平缓","steep":"相对陡峭","dark":"低信号","weak":"低纹理","center":"区内中心附近"}
LIMIT = 4096


def validate(raw, opts):
    match = raw.get("matching","asp_bm")
    if not isinstance(match,str) or match not in METHODS:
        raise ValidationError("请选择可用的 ASP 立体匹配方案")
    opts["matching"] = match
    if "trial" in raw:
        data = raw["trial"]
        if not isinstance(data,dict) or set(data)-{"methods","zone","width_m"}:
            raise ValidationError("请重新选择试匹配方案与位置")
        methods, zone = data.get("methods"), data.get("zone","area")
        if (not isinstance(methods,list) or not 1<=len(methods)<=len(METHODS)
                or any(not isinstance(k,str) or k not in METHODS for k in methods)
                or len(set(methods))!=len(methods)):
            raise ValidationError("请勾选至少一种试匹配方法，同一方法仅选一次")
        if not isinstance(zone,str) or zone not in ZONES:
            raise ValidationError("请选择研究区内的试匹配位置")
        trial = {"methods":methods, "zone":zone}
        if raw.get("control_network") or not (opts.get("windows") or opts.get("auto_margin")):
            raise ValidationError("试匹配须使用自动或手动小窗。已有整幅控制网请保留用于正式解算")
        if zone!="area":
            if not opts.get("auto_margin"):
                raise ValidationError("按地形或成像选择位置时，请切回自动定位窗口")
            width = data.get("width_m",600)
            if type(width) not in (int,float) or not 32<=width<=10000:
                raise ValidationError("试验区宽度应在 32 至 10000 米之间")
            trial["width_m"] = width
        elif "width_m" in data:
            raise ValidationError("当前研究区模式不需额外指定试验区宽度")
        if opts.get("windows"):
            check_windows(opts["windows"])
        opts["trial"] = trial
    if "custom" in methods_for(opts):
        from .stereo_custom import options as custom_options
        opts["custom_match"] = custom_options(raw.get("custom_match"))
        if not opts.get("windows") and not opts.get("auto_margin"):
            raise ValidationError("自定义匹配请先选自动定位或手动窗口，再核对窗口大小")
        if any(w*h>25_000_000 for _,_,w,h in opts.get("windows") or ()):
            raise ValidationError("自定义匹配每片最多 2500 万像元，请缩小匹配窗口")
    if any(key.startswith("map_") for key in methods_for(opts)):
        if opts.get("windows") and not opts.get("bundle"):
            raise ValidationError("地形预投影按地面范围裁切。请使用自动定位，或为手动窗口启用相对平差")
        opts["map_spacing_m"] = pixel_size(raw.get("map_spacing_m"))


def methods_for(opts):
    return opts["trial"]["methods"] if "trial" in opts else [opts["matching"]]


def needs_reference(opts):
    return ("map_spacing_m" in opts or opts.get("trial",{}).get("zone") in ("flat","steep"))


def check_windows(windows):
    if not windows or any(max(win[2:])>LIMIT for win in windows):
        raise ValidationError("试匹配窗口每边最多 4096 像元。请选择较小的区内样窗，或减小每边外扩量")


def adapt(steps,opts):
    """小窗独立成步骤，完整步骤可在暂停、进程退出后复用。"""
    source = next(step for step in steps if step["kind"]=="stereo")
    if "trial" not in opts:
        if "map_spacing_m" in opts:
            source["tools"].append("mapproject_single")
        return steps
    keep = steps[:steps.index(source)]
    cameras = [s["id"] for s in keep if s["kind"]=="camera"]
    site = opts["trial"]["zone"]
    tools = ["campt"]
    if site in ("dark","weak"):
        tools.extend(["mapproject_single","python"])
    elif site in ("steep","flat"):
        tools.append("python")
    area = dict(kind="trial_site",id="trial-site",index=None,label="确认试验区 · "+ZONES[site],
                tools=tools,dependencies=cameras)
    if opts["bundle"]:
        assert keep[-1]["kind"]=="bundle"
        keep.insert(-1,area)
        keep[-1]["dependencies"] = [*cameras,"trial-site"]
    else:
        keep.append(area)
    for key in methods_for(opts):
        title, algorithm, alignment = METHODS[key]
        tools = ["parallel_stereo" if algorithm=="asp_mgm" else "stereo","python"]
        if alignment=="none":
            tools.append("mapproject_single")
        keep.append(dict(kind="trial",id="trial-"+key,index=None,label="试匹配 · "+title,
                         method=key,tools=tools,dependencies=[*source["dependencies"],"trial-site"]))
    return keep


def original_grid(ctx):
    return ctx.plan["grids"].get("dem",ctx.grid)


def current_site(ctx):
    if "trial" not in ctx.opts:
        return None
    return next(step["result"]["site"] for step in ctx.state["completed"] if step["id"]=="trial-site")


def clip_grid(grid, extent):
    if list(extent)==list(grid["extent"]):
        return grid
    west,south,east,north=extent
    res=grid["resolution_m"]
    return {**{k:v for k,v in grid.items() if k!="tiling"}, "extent":extent,
            "width":round((east-west)/res),"height":round((north-south)/res)}


def resample(grid, res, pad=0):
    x0,y0,x1,y1=grid["extent"]
    west,south=math.floor(x0/res)-pad,math.floor(y0/res)-pad
    east,north=math.ceil(x1/res)+pad,math.ceil(y1/res)+pad
    extent=[round(v*res,6) for v in (west,south,east,north)]
    return {**{k:v for k,v in grid.items() if k!="tiling"}, "extent":extent, "resolution_m":res,
            "width":east-west,"height":north-south}


def site_extent(grid,point,width_m):
    step=grid["resolution_m"]
    x,y=point
    west,south,east,north=grid["extent"]
    def section(a,b,q):
        length=min(round((b-a)/step),max(1,math.ceil(width_m/step)))
        left=min(b-step*length,max(a,a+round((q-a)/step-length/2)*step))
        return round(left,6),round(left+step*length,6)
    x0,x1=section(west,east,x)
    y0,y1=section(south,north,y)
    return [x0,y0,x1,y1]


def _choose(ctx, grid, zone):
    from .production import document
    from .production_tools import target_grid
    if zone=="center":
        from shapely.geometry import box, shape
        from shapely.ops import nearest_points
        region = shape(grid["mask"]).intersection(box(*grid["extent"]))
        return {"point":list(nearest_points(region, region.centroid)[0].coords[0])}
    res = max(grid["resolution_m"], math.ceil(max(grid["width"],grid["height"])*grid["resolution_m"]/640))
    scout = resample(grid,res)
    terrain = zone in ("steep","flat")
    if terrain:
        ctx.input(ctx.plan["reference"],"terrain.tif")
    else:
        for i in range(2):
            from .production_cameras import apply
            extra=apply(ctx,[(i,i,str(i)+".cub")])
            ctx.command("mapproject_single","-t","isis","--threads","1",*extra,*target_grid(scout),
                        "D_MOON",str(i)+".cub","preview"+str(i)+".tif")
    atomic_json(ctx.work/"site.json",dict(grid=scout,zone=zone,width_m=ctx.opts["trial"]["width_m"]))
    ctx.command("python","-I","-B",str(Path(__file__).with_name("match_site.py")))
    return document(ctx.work/"chosen.json")


def prepare(ctx):
    from .stereo_windows import locate
    settings = ctx.opts["trial"]
    grid = original_grid(ctx)
    zone = settings["zone"]
    names = ("0.cub","1.cub")
    for i,name in enumerate(names):
        ctx.dependency(i,name)
    choice = {}
    if zone!="area":
        choice = _choose(ctx,grid,zone)
        grid = clip_grid(grid,site_extent(grid,choice["point"],settings["width_m"]))
    if grid["width"]*grid["height"]>16_777_216:
        raise ValidationError("试验区 DEM 网格过大，请减小试验宽度或增大格距")
    windows,locations = ctx.opts.get("windows"),[]
    if not windows:
        locations = [locate(ctx,cube,i,ctx.opts["auto_margin"],grid=grid if zone!="area" else None)
                     for i,cube in enumerate(names)]
        windows = [item["window"] for item in locations]
    check_windows(windows)
    site = dict(choice,zone=zone,extent=grid["extent"],windows=windows,locations=locations)
    atomic_json(ctx.work/"selected.json",site)
    ctx.deliver("selected.json","trial-site.json")
    return {"site":site}


def _project(ctx,grid,adjustments,trial):
    from .production_tools import target_grid
    from .production import document
    step = ctx.opts["map_spacing_m"]
    map_grid = resample(grid,step,pad=128)
    if max(map_grid["width"],map_grid["height"])>(LIMIT if trial else 32768) or map_grid["width"]*map_grid["height"]>100_000_000:
        raise ValidationError("预投影网格过大。请减小试验范围或增大预投影米/像元值")
    ctx.input(ctx.plan["reference"],"terrain.tif")
    sources = []
    for side in ("left","right"):
        output = "m"+side+".tif"
        ctx.command("mapproject_single","-t","isis","--threads","1",*adjustments,
                    *target_grid(map_grid),"terrain.tif",side+".cub",output)
        sources.append(output)
    atomic_json(ctx.work/"mapping.json",dict(grid=map_grid,bundle=bool(adjustments)))
    ctx.command("python","-I","-B",str(Path(__file__).with_name("map_headers.py")))
    return sources,document(ctx.work/"headers.json")


def execute(ctx,key,trial):
    from .production_tools import _validate
    from .production_checkpoints import run_stereo
    from .relative_adjustment import pair_windows, adjusted_camera
    _,algorithm,alignment = METHODS[key]
    terrain = alignment=="none"
    images = ["left.cub","right.cub"]
    adjustments = []
    site = current_site(ctx)
    grid = original_grid(ctx)
    if site:
        grid = clip_grid(grid,site["extent"])
    if ctx.opts["bundle"]:
        for i in range(2):
            adjusted_camera(ctx,i)
        adjustments = ["--bundle-adjust-prefix","ba"]
        record = next(r["result"] for r in ctx.state["completed"] if r["id"]=="bundle")
        windows,locations = record["windows"],record["locations"]
    else:
        for i,name in enumerate(images):
            ctx.dependency(i,name)
        from .production_cameras import apply
        adjustments=apply(ctx,[(i,i,name) for i,name in enumerate(images)])
        windows,locations = pair_windows(ctx,images) if not terrain or site else (None,[])
    inputs = images
    mapping = None
    crop = []
    if terrain:
        sources,mapping = _project(ctx,grid,adjustments,trial)
        inputs = [*sources,*images]
    elif windows and not ctx.opts["bundle"]:
        for side,win in zip(("left","right"),windows):
            crop.extend(["--"+side+"-image-crop-win",*map(str,win)])
    args = ["-t","isis","--alignment-method",alignment]
    if algorithm!="custom":
        args.extend(["--stereo-algorithm",algorithm,"--save-left-right-disparity-difference"])
    if algorithm=="asp_mgm":
        tool="parallel_stereo"
        args.extend(["--processes","1","--threads-singleprocess","2","--threads-multiprocess","2",
                     "--job-size-w","1024","--job-size-h","1024","--corr-memory-limit-mb","2048",
                     "--keep-only","L.txt R.txt .exr -L.tif -F.tif -lMask.tif disp-diff.tif -PC.tif"])
    else:
        tool="stereo"
        args.extend(["--threads","2"])
    args.extend([*adjustments,*crop,*inputs,"pair/run"])
    if terrain:
        args.append("terrain.tif")
    external={}
    if algorithm=="custom":
        from .stereo_custom import run as run_matcher
        reused,report=run_matcher(ctx,tool,args,trial)
        external=dict(custom_title=ctx.plan["matcher"]["title"],crosscheck=report)
    elif trial:
        ctx.command(tool,*args)
        reused=0
    else:
        reused=run_stereo(ctx,tool,args)
    stats = _validate(ctx,"stereo",["pair/run-PC.tif"],"xyz_m",grid=grid)
    for name,role in (("direct-count","direct_count"),("ray-error","ray_error")):
        ctx.deliver(name+".tif",name+".tif",role)
    if not trial:
        if terrain:
            for name in sources:
                ctx.deliver(name,name,"stereo_projected")
        for suffix,role in (("F.tif","filtered_disparity"),("L-R-disp-diff.tif","disparity_difference"),
                            ("lMask.tif","disparity_left_mask"),("align-L.txt","alignment_left"),("align-R.txt","alignment_right")):
            file = "pair/run-"+suffix
            path = ctx.work/file
            if path.is_file() and not path.is_symlink():
                ctx.deliver(file,"stereo-"+suffix,role)
        ctx.deliver("pair/run-PC.tif","stereo-PC.tif")
    return dict(cloud=stats, alignment=alignment, algorithm=algorithm, mapping=mapping,
                reused_stages=reused,relative_adjustment=ctx.opts["bundle"],windows=windows,locations=locations,**external)


def run(ctx):
    """隔离单方法的匹配失败。取消、数据变化及磁盘错误交给 worker 统一处理。"""
    from .production_tools import ToolError
    from time import monotonic
    key = ctx.step["method"]
    started=monotonic()
    try:
        result = execute(ctx,key,True)
        result["success"] = bool(result["cloud"]["inside_points"])
        if not result["success"]:
            result["failure"]="试验区内没有直接落点。请核对两片的共同范围、交会和影像质量"
    except ToolError as exc:
        result={"success":False,"failure":str(exc)}
    result.update(method=key,seconds=round(monotonic()-started,3),
                  measured_bytes=sum(p.stat().st_size for p in ctx.work.rglob("*")
                                     if not p.is_symlink() and p.is_file()))
    atomic_json(ctx.work/"report.json",result)
    ctx.deliver("report.json","trial.json")
    return {"trial":result}


def compare(completed,invalid):
    """在同一试验区上给出可解释排序，不以射线交会误差代替绝对高程精度。"""
    rows=[]
    for record in completed:
        if record["kind"]!="trial" or record["id"] in invalid:
            continue
        t = record["result"]["trial"]
        if not t["success"]:
            continue
        cloud=t["cloud"]
        lr=cloud["disparity"].get("left_right_px")
        rows.append(dict(id=record["id"],method=t["method"],direct=cloud["direct_percent"],
                         p95=cloud["intersection_m"]["p95"],lr=lr["mean"] if lr else None,
                         seconds=t["seconds"]))
    # 不将未知误当零误差。若缺失则整批不靠该项优选。
    # 自定义程序的往返差由过滤后双向场计算，ASP 保存的原始检查阶段和阈值不同。
    keys = ["p95"] if any(r["method"]=="custom" for r in rows) else ["p95","lr"]
    available = [k for k in keys if all(row[k] is not None for row in rows)]
    for item in rows:
        item["rank"] = sum(1 for other in rows if other["direct"]>item["direct"])
        item["quality"] = sum(1 for other in rows for k in available if other[k]<item[k])
    rows.sort(key=lambda r:(r["rank"]*2+r["quality"],r["rank"],r["seconds"],r["method"]))
    return {"method":rows[0]["method"] if rows else None, "metrics":available,
            "eligible":len(rows),"ranking":rows}

