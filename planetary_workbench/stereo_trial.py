"""小窗试匹配。与正式立体共用相机、裁窗、参数和实际 ASP 调用。"""
import math
from decimal import Decimal
from functools import cached_property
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
MAX_TRIAL_CELLS = 16_777_216  # 裁切后 DEM 的总格数，与左右影像的单边限制分开。
NO_PIXEL = "试验范围内没有研究区像元中心。请避开孔洞、调整试验位置或减小 DEM 米/像元值"


def validate(raw, opts):
    match = raw.get("matching","asp_bm")
    if not isinstance(match,str) or match not in METHODS:
        raise ValidationError("请选择可用的 ASP 立体匹配方案")
    opts["matching"] = match
    if "pair_methods" in raw:
        entries=raw["pair_methods"]
        if ("trial" in raw or not isinstance(raw.get("pairs"),list) or not isinstance(entries,list)
                or len(entries)!=len(raw["pairs"]) or any(
                    v is not None and (not isinstance(v,str) or v not in METHODS) for v in entries)):
            raise ValidationError("逐对匹配方法必须与正式生产的像对逐项对应")
        opts["pair_methods"]=entries.copy()
    if "trial" in raw:
        data = raw["trial"]
        if not isinstance(data,dict) or set(data)-{"methods","zone","zones","width_m"}:
            raise ValidationError("请重新选择试匹配方案与位置")
        methods, zone = data.get("methods"), data.get("zone","area")
        if (not isinstance(methods,list) or not 1<=len(methods)<=len(METHODS)
                or any(not isinstance(k,str) or k not in METHODS for k in methods)
                or len(set(methods))!=len(methods)):
            raise ValidationError("请勾选至少一种试匹配方法，同一方法仅选一次")
        if "zones" in data:
            sites=data["zones"]
            if (not isinstance(sites,list) or not 2<=len(sites)<len(ZONES)
                    or any(not isinstance(k,str) or k not in ZONES or k=="area" for k in sites)
                    or len(set(sites))!=len(sites) or "zone" in data and zone!=sites[0]):
                raise ValidationError("多窗试匹配请选择至少两个不同的区内位置，不能包含整个研究区")
            zone=sites[0]
        if not isinstance(zone,str) or zone not in ZONES:
            raise ValidationError("请选择研究区内的试匹配位置")
        trial = {"methods":methods, "zone":zone}
        if "zones" in data:
            trial["zones"]=sites.copy()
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
    if "trial" in opts:
        return opts["trial"]["methods"]
    return [opts["matching"],*(k for k in opts.get("pair_methods",[]) if k)]


def needs_reference(opts):
    trial=opts.get("trial",{})
    return "map_spacing_m" in opts or any(k in ("flat","steep") for k in trial.get("zones",[trial.get("zone")]))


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
    bundle=keep.pop() if opts["bundle"] else None
    trial=opts["trial"]
    for site in trial.get("zones",[trial["zone"]]):
        # Keep the original single-window step ids, labels and dependencies:
        # a stored plan is fingerprinted and reused on restart.
        tag=dict(zone=site) if "zones" in trial else {}
        suffix="-"+site if tag else ""
        site_id="trial-site"+suffix
        label=" · "+ZONES[site] if tag else ""
        tools = ["campt"]
        if site in ("dark","weak"):
            tools.extend(["mapproject_single","python"])
        elif site in ("steep","flat"):
            tools.append("python")
        keep.append(dict(kind="trial_site",id=site_id,index=None,label="确认试验区 · "+ZONES[site],
                         tools=tools,dependencies=cameras,**tag))
        parents=cameras
        if bundle:
            # Each cropped camera pair has its own adjustment. Sharing the
            # adjustment with a different crop would change the measured rays.
            keep.append(dict(bundle,id=bundle["id"]+suffix,label=bundle["label"]+label,
                             dependencies=[*cameras,site_id],**tag))
            parents=[keep[-1]["id"]]
        for key in methods_for(opts):
            title, algorithm, alignment = METHODS[key]
            tools = ["parallel_stereo" if algorithm=="asp_mgm" else "stereo","python"]
            if alignment=="none":
                tools.append("mapproject_single")
            keep.append(dict(kind="trial",id="trial-"+key+suffix,index=None,label="试匹配"+label+" · "+title,
                             method=key,tools=tools,dependencies=[*parents,site_id],**tag))
    return keep


def original_grid(ctx):
    return ctx.plan["grids"].get("dem",ctx.grid)


def current_site(ctx):
    if "trial" not in ctx.opts:
        return None
    key=ctx.step["dependencies"][-1]
    return next(step["result"]["site"] for step in ctx.state["completed"] if step["id"]==key)


def clip_grid(grid, extent):
    if list(extent)==list(grid["extent"]):
        return grid
    west,south,east,north=extent
    res=grid["resolution_m"]
    return {**{k:v for k,v in grid.items() if k!="tiling"}, "extent":extent,
            "width":round((east-west)/res),"height":round((north-south)/res)}


def resample(grid, res, pad=0):
    # Grid coordinates and spacings are frozen in decimal metres. A whole
    # pixel must not become an extra column at the 4096-pixel trial limit.
    step=Decimal(str(res))
    x0,y0,x1,y1=(Decimal(str(x))/step for x in grid["extent"])
    west,south=math.floor(x0)-pad,math.floor(y0)-pad
    east,north=math.ceil(x1)+pad,math.ceil(y1)+pad
    extent=[round(v*res,6) for v in (west,south,east,north)]
    return {**{k:v for k,v in grid.items() if k!="tiling"}, "extent":extent, "resolution_m":res,
            "width":east-west,"height":north-south}


def _site_length(width_m,step):
    return max(1,math.ceil(Decimal(str(width_m))/Decimal(str(step))))


def site_extent(grid,point,width_m):
    step=grid["resolution_m"]
    x,y=point
    west,south,east,north=grid["extent"]
    pixels=_site_length(width_m,step)
    def section(a,b,q):
        length=min(round((b-a)/step),pixels)
        left=min(b-step*length,max(a,a+round((q-a)/step-length/2)*step))
        return round(left,6),round(left+step*length,6)
    x0,x1=section(west,east,x)
    y0,y1=section(south,north,y)
    return [x0,y0,x1,y1]


def _check_size(grid, width_m=None):
    w,h = grid["width"],grid["height"]
    if width_m is not None:
        # site_extent 平移贴边而不缩小，位置未知时也能确定格数。
        side = _site_length(width_m,grid["resolution_m"])
        w,h = min(w,side),min(h,side)
    if w*h > MAX_TRIAL_CELLS:
        raise ValidationError("试验区 DEM 网格过大，请减小试验宽度或增大格距")


def _may_have_pixel(area, grid):
    """只在可能与格心相交的块内作精查，空洞和极狭长的窗均无需整幅分配。"""
    if area is None:
        return True  # 旧环境手动全区试验仍由 GDAL 栅格化检查。
    try:
        import numpy as np
        from shapely import intersects_xy
        from shapely.geometry import LineString, box
    except ImportError:
        return True
    # 格距最多四位小数，边界最多六位。先用整数微米定位，避免 0.1+0.05 越过 0.15。
    unit = 1_000_000
    step = round(grid["resolution_m"]*unit)
    west, _, _, north = grid["extent"]

    def visit(x, y, w, h):
        if w*h == 1:
            return bool(intersects_xy(area,x/unit,y/unit))
        a,b = x/unit,y/unit
        c,d = (x+(w-1)*step)/unit,(y-(h-1)*step)/unit
        envelope = LineString([(a,b),(c,d)]) if min(w,h)==1 else box(a,d,c,b)
        if not area.intersects(envelope):
            return False
        if w*h > MAX_TRIAL_CELLS:
            # 只有位置尚未确定时才可能传入超大的母网格。只排除确定不相交的情形。
            return True
        if w*h > 65_536:
            if w >= h:
                n = w//2
                return visit(x,y,n,h) or visit(x+n*step,y,w-n,h)
            n = h//2
            return visit(x,y,w,n) or visit(x,y-n*step,w,h-n)
        if intersects_xy(area,a,b):
            return True
        xs = (x+np.arange(w,dtype=np.int64)*step)/unit
        ys = (y-np.arange(h,dtype=np.int64)*step)/unit
        return bool(intersects_xy(area,xs[None,:],ys[:,None]).any())

    x,y = round(west*unit)+step//2,round(north*unit)-step//2
    return visit(x,y,grid["width"],grid["height"])


class _TrialArea:
    """仅在同一冻结网格的本次检查或运行中复用几何，不修改快照。"""

    def __init__(self, grid):
        self.grid = grid
        self.checked = {}
        try:
            from shapely.geometry import shape
        except ImportError:
            self.area = None
            return
        self.area = shape(grid["mask"])
        if self.area.is_empty or not self.area.is_valid:
            raise ValidationError("研究区在目标投影中无效，请核对边界与内环")

    @cached_property
    def center(self):
        if self.area is None:
            raise ValidationError("区内中心定位需要 Shapely 几何组件，请检查基础配置")
        from shapely.geometry import box
        from shapely.ops import nearest_points
        region = self.area.intersection(box(*self.grid["extent"]))
        if region.is_empty or region.area <= 0:
            raise ValidationError("试验区与研究区没有共同面积，请调整试验位置或研究区")
        return list(nearest_points(region,region.centroid)[0].coords[0])

    def may_have_pixel(self, site):
        key = tuple(site["extent"])
        if key not in self.checked:
            self.checked[key] = _may_have_pixel(self.area,site)
        return self.checked[key]


def check_trial_grid(grid, settings):
    """预检核对可确定的范围。影像或地形选窗在实际定位后逐窗核对。"""
    _check_size(grid,settings.get("width_m"))
    zones = settings.get("zones",[settings["zone"]])
    area = _TrialArea(grid)
    if "center" in zones:
        site = clip_grid(grid,site_extent(grid,area.center,settings["width_m"]))
        if area.may_have_pixel(site):
            return
        if len(zones)==1 or site is grid:
            raise ValidationError(NO_PIXEL)
    # 动态选窗不可按母网格大小拒绝，也不遍历超大母网格。
    if not area.may_have_pixel(grid):
        raise ValidationError(NO_PIXEL)
    if "center" in zones:
        return "中心窗没有研究区像元中心，其他位置仍可独立试验。请调整试验位置或减小 DEM 米/像元值"


def _choose(ctx, grid, zone, area=None):
    from .production import document
    from .production_tools import target_grid
    if zone=="center":
        anchors = (getattr(ctx,"plan",{}).get("extent_evidence") or {}).get("pair_centers")
        if anchors:
            from pyproj import Proj
            # production_pairs.view provides this branch's ordered pair, even for a retry subset.
            key = [image["id"] for image in ctx.plan["images"]]
            point = next((row["lonlat"] for row in anchors if row["ids"] == key), None)
            if not point:
                raise ValidationError("本像对在出图范围内没有可定位的共同试窗，请核对足迹与参考地形")
            return {"point":list(Proj(grid["proj"])(*point,errcheck=True))}
        return {"point":(area or _TrialArea(grid)).center.copy()}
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
    zone = ctx.step.get("zone",settings["zone"])
    area = getattr(ctx,"_trial_area",None)
    if area is None or area.grid is not grid:
        _check_size(grid,settings.get("width_m"))
        ctx._trial_area = area = _TrialArea(grid)
    names = ("0.cub","1.cub")
    for i,name in enumerate(names):
        ctx.dependency(i,name)
    choice = {}
    if zone!="area":
        choice = _choose(ctx,grid,zone,area)
        grid = clip_grid(grid,site_extent(grid,choice["point"],settings["width_m"]))
    _check_size(grid)
    if not area.may_have_pixel(grid):
        raise ValidationError(NO_PIXEL)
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


def projection_grid(grid,step,*,pad=128,trial=False):
    from .production_tools import ToolError
    map_grid = resample(grid,step,pad=pad)
    if max(map_grid["width"],map_grid["height"])>(LIMIT if trial else 32768) or map_grid["width"]*map_grid["height"]>100_000_000:
        # Only methods using preprojection are affected by this size limit.
        error=ToolError if trial else ValidationError
        raise error("预投影网格过大。请减小试验范围或增大预投影米/像元值")
    return map_grid


def _project(ctx,grid,adjustments,trial):
    from .production_tools import target_grid
    from .production import document
    # Local remeasurement clips the projection only. The output support and
    # DEM must still use the parent's original, full-resolution grid.
    map_grid = getattr(ctx,"preprojection_grid",None)
    if map_grid is None:
        map_grid = projection_grid(grid,ctx.opts["map_spacing_m"],trial=trial)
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
        # Use the same parent as adjusted_camera, including pair/window suffixes.
        bundle_id=ctx.step["dependencies"][0]
        record = next(r["result"] for r in ctx.state["completed"] if r["id"]==bundle_id)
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
        if algorithm=="custom" and any(w*h>25_000_000 for _,_,w,h in windows):
            raise ValidationError("自定义匹配每片最多 2500 万像元，请缩小自动匹配窗口或外扩量")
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
    def measure(value):
        if type(value) in (int,float) and math.isfinite(value) and value>=0:
            return value
    rows=[]
    for record in completed:
        if record["kind"]!="trial" or record["id"] in invalid:
            continue
        t = record["result"]["trial"]
        if not t["success"]:
            continue
        cloud=t.get("cloud") or {}
        direct=measure(cloud.get("direct_percent"))
        if direct is None or direct>100 or not measure(cloud.get("inside_points",1)):
            continue
        lr=(cloud.get("disparity") or {}).get("left_right_px") or {}
        rows.append(dict(id=record["id"],method=t["method"],direct=direct,
                         p95=measure((cloud.get("intersection_m") or {}).get("p95")),lr=measure(lr.get("mean")),
                         seconds=measure(t.get("seconds"))))
    # 不将未知误当零误差。若缺失则整批不靠该项优选。
    # 自定义程序的往返差由过滤后双向场计算，ASP 保存的原始检查阶段和阈值不同。
    keys = ["p95"] if any(r["method"]=="custom" for r in rows) else ["p95","lr"]
    available = [k for k in keys if rows and all(row[k] is not None for row in rows)]
    for item in rows:
        item["rank"] = sum(1 for other in rows if other["direct"]>item["direct"])
        item["quality"] = sum(1 for other in rows for k in available if other[k]<item[k])
    rows.sort(key=lambda r:(r["rank"]*2+r["quality"],r["rank"],r["seconds"] is None,r["seconds"],r["method"]))
    return {"method":rows[0]["method"] if rows else None, "metrics":available,
            "eligible":len(rows),"ranking":rows}


def _shared_fraction(a,b):
    """Fraction of the smaller projected window also covered by the larger one."""
    x=max(0,min(a[2],b[2])-max(a[0],b[0]))
    y=max(0,min(a[3],b[3])-max(a[1],b[1]))
    return max(x/(e[2]-e[0])*(y/(e[3]-e[1])) for e in (a,b))


def _distinct_sites(windows):
    """Keep a maximum subset without majority overlaps. Never select by results."""
    from itertools import combinations
    # At most five sites. Fixed priorities break ties regardless of order or score.
    order=("center","weak","dark","flat","steep")
    valid=sorted((w for w in windows if w.get("eligible")),key=lambda w:order.index(w["zone"]))
    def overlap(a,b):
        return _shared_fraction(a["extent"],b["extent"])
    groups=(group for n in range(len(valid),-1,-1) for group in combinations(valid,n))
    kept=next(group for group in groups if all(overlap(a,b)<=.5 for a,b in combinations(group,2)))
    for w in valid:
        if w in kept:
            continue
        ref=max(kept,key=lambda r:overlap(r,w))
        fraction=overlap(w,ref)
        same=list(w["extent"])==list(ref["extent"])
        label=ZONES[ref["zone"]]
        detail="地面范围相同" if same else f"地面范围重叠超过较小窗口的一半（约 {fraction:.1%}）"
        note=f"与{label}的{detail}，综合时只计{label}"
        partial=w["status"]=="partial"
        if partial:
            note+="。"+w["reason"]
        w.update(status="duplicate",reason=note,duplicate_partial=partial,
                 overlaps=ref["zone"],overlap_fraction=fraction)
    return kept,max((overlap(a,b) for a,b in combinations(kept,2)),default=0.)


def _crop_overlap(usable,records):
    """Context for a dual-window trial. Image margins do not vote in the ranking."""
    if len(usable)!=2:
        return None
    def boxes(w):
        site=next((records[k]["result"]["site"] for k in w["records"]
                   if records[k]["kind"]=="trial_site"),{})
        crops=site.get("windows")
        if not isinstance(crops,(list,tuple)) or len(crops)!=2:
            return None
        result=[]
        for rect in crops:
            if (not isinstance(rect,(list,tuple)) or len(rect)!=4 or
                    not all(type(v) is int and 0<=v<2**31 for v in rect) or min(rect[2:])<1):
                return None
            x,y,n,m=rect
            result.append((x,y,x+n,y+m))
        return result
    a,b=map(boxes,usable)
    if a and b:
        return [_shared_fraction(x,y) for x,y in zip(a,b)]
    return None


def _tie_break(ranking):
    if len(ranking)<2:
        return None
    a,b=ranking[:2]
    if not b["complete"] or a["score"]!=b["score"]:
        return None
    if a["coverage_rank"]!=b["coverage_rank"]:
        return "coverage"
    if a["seconds"]==b["seconds"]:
        return "tied"
    if b["seconds"] is None:
        return "missing_time"
    return "seconds"


def compare_windows(trial,steps,records,invalid,errors):
    """Summarize one camera pair. Only same-site comparisons contribute ranks."""
    windows=[]
    for zone in trial["zones"]:
        branch=[s for s in steps if s.get("zone")==zone]
        ids=[s["id"] for s in branch]
        rows=[records[k] for k in ids if k in records]
        window=dict(zone=zone,records=[s["id"] for s in rows])
        windows.append(window)
        site=next((r["result"].get("site") for r in rows if r["kind"]=="trial_site"),None)
        extent=(site or {}).get("extent")
        window["extent"]=extent
        failure=next((errors[k] for k in ids if k in errors),None)
        damaged=next((invalid[k] for k in ids if k in invalid),None)
        if damaged:
            window.update(status="invalid",reason=damaged)
            continue
        if any(k not in records and k not in errors for k in ids):
            window.update(status="pending",reason="试窗尚未完成")
            continue
        if (not isinstance(extent,(list,tuple)) or len(extent)!=4
                or any(type(v) not in (int,float) or not math.isfinite(v) for v in extent)
                or extent[0]>=extent[2] or extent[1]>=extent[3]):
            window.update(status="failed",reason=failure or "缺少可核对的试验范围")
            continue
        # Never let results from another site/method supply missing evidence.
        expected={s["id"]:s["method"] for s in branch if s["kind"]=="trial"}
        valid=[r for r in rows if r["id"] in expected and
               r["result"]["trial"].get("method")==expected[r["id"]]]
        result=compare(valid,invalid)
        if not result["eligible"]:
            window.update(status="failed",reason=failure or "没有可核对的区内直接落点")
            continue
        complete=result["eligible"]==len(trial["methods"])
        window.update(result,status="ready" if complete else "partial")
        ranks=result["ranking"]
        if len(ranks)>1 and all(ranks[0][k]==ranks[1][k] for k in ("rank","quality")):
            a,b=[v["seconds"]for v in ranks[:2]]
            window["time_decided"]=a is not None and b is not None and a<b
            if not window["time_decided"]:
                window["method"]=None
        if not complete:
            window["reason"]=failure or "部分方法失败或缺少直接落点依据"

    usable,max_overlap=_distinct_sites(windows)
    comparable=sum(w["eligible"]>1 for w in usable)
    ranking=[]
    for method in trial["methods"]:
        scores=[]
        direct=[]
        seconds=[]
        for w in usable:
            r=next((r for r in w["ranking"] if r["method"]==method),None)
            if r is None:
                continue
            direct.append(r["direct"])
            seconds.append(r["seconds"])
            if w["eligible"]>1:
                # Normalize by both the method count and comparable metrics:
                # noisy or missing LR diagnostics never change a window's weight.
                scale=(w["eligible"]-1)*(2+len(w["metrics"]))
                scores.append(((2*r["rank"]+r["quality"])/scale,r["rank"]/(w["eligible"]-1)))
        if not direct:
            continue
        complete=len(direct)==len(usable)
        ranked=complete and bool(scores)
        ranking.append(dict(method=method,successes=len(direct),complete=complete,
                            score=sum(s[0] for s in scores)/len(scores) if ranked else None,
                            coverage_rank=sum(s[1] for s in scores)/len(scores) if ranked else None,
                            min_direct=min(direct),seconds=sum(seconds) if None not in seconds else None))
    ranking.sort(key=lambda r:(-r["successes"],r["score"],r["coverage_rank"],
                               r["seconds"] is None,r["seconds"],r["method"]))
    reason=tie=None
    if any(w["status"]=="invalid" for w in windows):
        reason="试窗成果已失效，请先复核输入"
    elif any(w["status"]=="pending" for w in windows):
        reason="试窗尚未全部完成"
    elif len(usable)<2:
        reason="有直接落点的不同地面窗口不足两个"
    elif len(trial["methods"])<2:
        reason="仅试验一种方法，无法比较"
    elif comparable<2:
        reason="至少两种方法同窗取得落点的窗口不足两个"
    elif not ranking[0]["complete"]:
        reason="没有一种方法在所有可用窗口取得落点"
    else:
        tie=_tie_break(ranking)
        if tie=="tied":
            reason="前两种方法综合得分、覆盖名次和耗时并列，请手动选择"
        elif tie=="missing_time":
            reason="综合得分和覆盖名次并列，缺少可比用时，请手动选择"
    return dict(windows=windows,usable=len(usable),comparable=comparable,eligible=len(ranking),
                max_overlap=max_overlap,crop_overlap=_crop_overlap(usable,records),tie_break=tie,
                ranking=ranking,method=None if reason else ranking[0]["method"],reason=reason)

