"""从已编译的命令和已发布的结果中识别可自动登记的终图，不访问任务库。"""

from collections import defaultdict
from pathlib import Path

from .catalog import EXTENSIONS
from .pipeline_worker import _filename


# 输出文件可由用户命名，报告、辅助图和测试立方体都不能靠扩展名认作主图。
_CUBES = {
    "lronac2isis", "lronaccal", "lronacecho", "shadowcam2isis", "shadowcamcal",
    "pds2isis", "cam2map", "map2map", "cam2cam", "crop", "reduce", "enlarge",
    "cubeatt", "cubeit", "lowpass", "highpass", "algebra", "fx", "mask", "trim",
    "stretch", "rotate", "flip", "mirror", "translate", "mosaic", "automos",
}
_TIFFS = {
    "mapproject", "mapproject_single", "dem_mosaic", "image_mosaic", "image_align",
    "image_subset", "image_calc", "pansharp",
}
_HEIGHT = {"min", "max", "median", "mean"}


def _output(value, ext):
    base = value.partition("+")[0]
    return base if Path(base).suffix else base + ext


def _images(call):
    """结合参数角色和工具声明核对真正的输出名称，绝不认领仅有相同前缀的文件。"""
    engine, tool, p = call["engine"], call["name"], call["params"]
    declared = set(call["outputs"])
    if engine == "ISIS":
        if tool == "spiceinit":
            # 只有确实发生变化的工作副本才会发布，MODEL 和内核不算。
            return {s["local"] for s in call["sources"] if s.get("id") == p.get("FROM")
                    and s.get("id") and not s.get("reference") and s["local"].lower().endswith(".cub")}
        key = "MOSAIC" if tool in ("automos", "mosaic") and "MOSAIC" in p else "TO"
        if tool in _CUBES and p.get(key):
            return declared & {_output(p[key], ".cub")}
    prefix = p.get("OUTPUT")
    if prefix and engine == "GDAL" and tool in ("gdal_translate", "gdalwarp"):
        return declared & {_output(prefix, ".tif")}
    if prefix and engine == "ASP":
        if tool == "point2dem":
            method = p.get("FILTER", "weighted_average")
            if method not in _HEIGHT | {"weighted_average"}:
                return set()  # count、stddev、nmad 也使用 -DEM.tif 后缀。
            stem = prefix if method == "weighted_average" else prefix + "-" + method
            return declared & ({stem + "-DEM.tif"} | ({stem + "-DRG.tif"} if p.get("TEXTURES") else set()))
        if tool == "sfs":
            return declared & {prefix + "-DEM-final.tif"}
        if tool == "dem_mosaic" and p.get("METHOD", "blend") not in _HEIGHT | {"blend", "first", "last"}:
            return set()
        if tool in _TIFFS:
            return declared & {_output(prefix, ".tif")}
    return set()


def _trusted_sources(call, images, clouds, adjustments):
    """常规输入附有目录签名。流程引用须追到可识别的上游，不能让自定义输出经转换后入库。"""
    seen = False
    for source in call["sources"]:
        if "from_step" in source:
            key = source["from_step"], source["output"]
            if key in adjustments:
                continue
            if key not in images and not (key in clouds and call["engine"] == "ASP"
                                          and call["name"] in ("point2dem", "pc_filter", "pc_merge", "pc_align")):
                return False
            seen = True
        elif not source.get("reference") and Path(source["local"]).suffix.lower() in EXTENSIONS:
            if not source.get("id") or "metadata" not in source:
                return False
            seen = True
    return seen


def expects_image(plan):
    """单命令预览只说明适用规则，是否真的有改动和完整影像仍以发布后核对为准。"""
    return bool(_images(plan)) and _trusted_sources(plan, (), (), ())


def _skipped_inputs(plan):
    # when 跳过下游时没有实际调用。仍按原绑定保留其中间品身份，防止误当终图。
    reserved = defaultdict(set)
    for skip in plan.get("skipped", []):
        step = plan["recipe"]["steps"][skip["step_no"]-1]
        for binding in step["bindings"].values():
            if binding["kind"] == "step":
                batch = skip["batch"]
            elif binding["kind"] == "group":
                batch = binding["index"]+1 if "index" in binding else None
            else:
                continue
            name = binding["output"]
            # 未执行的模板未展开时，保守排除该来源，不猜测变量取值。
            reserved[binding["step"]+1, batch].add("*" if "${" in name else name)
    return reserved


def final_images(plan, outputs):
    """返回成功发布的原始文件记录。由调用方另行复核运行状态、文件属性和摘要。"""
    if plan.get("trial") or plan.get("dry_run") or plan.get("requested_steps") is not None:
        return []
    pipeline = plan.get("engine") == "pipeline"
    calls = plan["steps"] if pipeline else [plan]
    published = {}
    for row in outputs:
        if row.get("issue"):
            continue
        if pipeline:
            n = row.get("step")
            if type(n) is not int or not 1 <= n <= len(calls):
                continue
            call, original = calls[n-1], row.get("original_name")
            if (not original or row.get("batch") != call["batch"] or row.get("step_no") != call["step_no"]
                    or row.get("name") != _filename(n, original)):
                continue
            key = n-1, original
        else:
            key = 0, row["name"]
        if key in published:
            return []
        published[key] = row

    # 按实际展开的调用序号和原文件名判定去向，不能按相同模板序号跨景合并。
    used = {(s["from_step"], s["output"]) for call in calls for s in call["sources"] if "from_step" in s}
    skipped = _skipped_inputs(plan)
    images, clouds, adjustments = set(), set(), set()
    for i, call in enumerate(calls):
        if ("reuse" in call or call.get("trial") or call.get("dry_run")
                or call.get("engine") not in ("ISIS", "ASP", "GDAL")
                or not _trusted_sources(call, images, clouds, adjustments)):
            continue
        for name in _images(call):
            row = published.get((i, name))
            if row and row.get("importable") is True and Path(name).suffix.lower() in (".cub", ".tif", ".tiff"):
                images.add((i, name))
                if skipped and any(skipped.get((call["step_no"], batch), set()) & {name, "*"}
                                   for batch in (call["batch"], None)):
                    used.add((i, name))
        # 允许继续用同一流程中的点云构建 DEM、用平差结果投影，但不登记这些中间量。
        if call["engine"] == "ASP":
            for name in call["outputs"]:
                row = published.get((i, name))
                if not row:
                    continue
                if call["name"] in ("bundle_adjust", "parallel_bundle_adjust") and name.endswith(".adjust"):
                    adjustments.add((i, name))
                if not row.get("importable"):
                    continue
                if ((call["name"] in ("stereo", "parallel_stereo") and name.endswith("-PC.tif"))
                        or (call["name"] in ("pc_filter", "pc_merge") and name == call["outputs"][0])
                        or (call["name"] == "pc_align" and name.endswith(("-trans_source.tif", "-trans_reference.tif")))):
                    clouds.add((i, name))
    return [row for key, row in published.items() if key in images and key not in used]
