"""Freeze the extra inputs used by local projections and registered matchers."""
from pathlib import Path

from .auditstate import fingerprint
from .domain import ValidationError
from .production_grid import pixel_size
from .production_inputs import check_source
from .stereo_trial import projection_grid

MAP_METHODS=("map_bm","map_mgm")


def fields(op):
    """Never take a program, argv or reference path from the request."""
    if op.get("method") in MAP_METHODS:
        return dict(map_spacing_m=pixel_size(op.get("map_spacing_m")))
    if op.get("method")=="custom":
        from .stereo_custom import options
        return dict(custom_match=options(op.get("custom_match")))
    return {}


def tools(method):
    tool="parallel_stereo" if method in ("asp_mgm","map_mgm","local_mgm") else "stereo"
    return ["mapproject_single" if method in MAP_METHODS else "campt",tool,"python"]


def prepare(catalog,task,op,plan,local,images):
    """Add a method-specific dependency to the matching branch only."""
    from .production_derived import resolve_reference
    change=plan["rematch"]
    entry=change["history"][-1]
    method=change["method"]
    if method in MAP_METHODS:
        grid=projection_grid(local,op["map_spacing_m"],pad=op["margin"])
        ref=resolve_reference(catalog,task)
        prior=plan.get("reference")
        if prior:
            # When the fusion already uses LOLA, keep its additional checksum
            # and require the very same task reference for the projection.
            if any(prior.get(k)!=v for k,v in ref.items()):
                raise ValidationError("预投影地形与原融合版的参考地形不一致，请恢复原版绑定")
            ref=prior
        if any(ref["id"]==im["id"] for im in plan["images"]):
            raise ValidationError("参考地形与重匹配相机编号冲突，请重新检查输入")
        # Store just the local affine grid. The projection, mask and radius
        # belong to the frozen parent grid and must never be supplied by UI.
        dims={k:grid[k] for k in ("extent","resolution_m","width","height")}
        change["projection"]=dict(reference=ref,grid=dims)
        entry.update(map_spacing_m=op["map_spacing_m"],reference_version=fingerprint(ref))
        area=grid["width"]*grid["height"]
        native=sum(i["samples"]*i["lines"] for i in images)
        # The ordinary estimate already reserves a full native stereo pair.
        plan["estimate"]+=ref["size"]+8*area+96*max(0,2*area-native)
        plan["warnings"].append("仅在外扩地面窗口上预投影，核对原片、相机和地形头信息后反算交会。"
                                "参考地形可能影响同源检核，不改变全区配准或补缺开关。外扩区地形有效性需运行后核对。")
        return ("rematch_methods.py","map_headers.py","production_raster.py")
    if method=="custom":
        from .stereo_custom import freeze
        try:
            matcher=freeze(catalog.store,op["custom_match"])
        except KeyError as exc:
            raise ValidationError("密集匹配程序已移除，请刷新并重新选择") from exc
        plan["matcher"]=matcher
        entry.update(matcher_version=fingerprint(matcher),lr_px=matcher["lr_px"])
        plan["warnings"].append("程序「"+matcher["title"]+"」将按登记参数交换左右片运行两次。"
                                "仅确认运行可信本机程序。每片最多 2500 万像元，自动定位后再核对。")
        plan["warnings"].append("双向视差过滤后使用原相机交会。往返差统计阶段与 ASP 默认方法不同。")
        return ("rematch_methods.py","stereo_custom.py","matcher_io.py","command_custom.py")
    return ()


def verify(snap,full,poll):
    change=snap["rematch"]
    if "projection" in change:
        check_source(change["projection"]["reference"])
    if full and change["method"]=="custom":
        from .production import digest
        from .command_custom import verify as check_tools
        matcher=snap["matcher"]
        check_tools(matcher["tools"])
        for name,sha in matcher["sha256"].items():
            if digest(Path(name),poll)!=sha:
                raise ValidationError("重匹配程序内容已变化，请重新预演确认")


def attach(pair,change):
    if change["method"] in MAP_METHODS:
        projection=change["projection"]
        pair.plan["reference"]=projection["reference"]
        pair.opts["map_spacing_m"]=pair.ctx.opts["rematch"]["map_spacing_m"]
        grid=projection_grid(pair.location_grid,pair.opts["map_spacing_m"],pad=change["margin"])
        if any(grid[k]!=projection["grid"][k] for k in ("extent","resolution_m","width","height")):
            raise ValidationError("预投影窗口与冻结方案不一致，请重新预演")
        pair.preprojection_grid=grid
    elif change["method"]=="custom":
        pair.opts["custom_match"]=pair.ctx.opts["rematch"]["custom_match"]
