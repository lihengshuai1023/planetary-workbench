"""流程可调用的本地 GDAL 栅格工具。仅生成受控 GeoTIFF，输入由任务绑定。"""
from .asp_library import _available
from .asp_schema import inp, opt, out, flags, validate as validate_fields
from .domain import ValidationError


_TOOLS = {
    "gdal_translate": ("单景格式转换与裁窗", "将单景或像素窗口写为 GeoTIFF，支持选波段、数据类型及重采样。"),
    "gdalwarp": ("单景重投影与重采样", "按投影、范围和格距生成单景 GeoTIFF，支持源和目标缺测值。"),
}
_FORMATS = (".tif", ".tiff", ".cub", ".img", ".jp2")


def recognizes(name):
    return isinstance(name, str) and name in _TOOLS


def commands(prefix):
    for name, (title, brief) in _TOOLS.items():
        enabled = _available(prefix, name)
        yield dict(name=name, title=title, brief=brief, category="栅格处理", engine="GDAL", runnable=enabled,
                   reason="" if enabled else "当前科研环境缺少 " + name + "，请检查基础配置")


def detail(prefix, name):
    item = next(i for i in commands(prefix) if i["name"] == name)
    warp = name == "gdalwarp"
    fields = [inp("INPUT", "已登记的单景栅格或前步成果", suffixes=_FORMATS),
              out("OUTPUT", "GeoTIFF 文件名", suffixes=(".tif", ".tiff"))]
    if warp:
        fields += [
            opt("SRS", "-t_srs", "srs", "目标投影，例如 +proj=stere +lat_0=-90 +lon_0=0 +R=1737400 +units=m"),
            opt("EXTENT", "-te", "doubles", "目标坐标范围，依次为 xmin ymin xmax ymax", count=4),
            opt("RESOLUTION", "-tr", "doubles", "目标坐标单位下的 X、Y 格距", count=2, minimum=0, minimum_inclusive=False),
            opt("ALIGNED", "-tap", "boolean", "按目标格距对齐范围，须指定 RESOLUTION"),
            opt("SRCNODATA", "-srcnodata", "double", "源缺测值"),
        ]
    else:
        fields += [
            opt("BAND", "-b", "integer", "选择单个波段，序号从 1 开始", minimum=1),
            opt("WINDOW", "-srcwin", "integers", "像素窗口，零起算列、行、宽、高", count=4, minimum=0),
            opt("SIZE", "-outsize", "integers", "输出宽和高，单位为像素", count=2, minimum=1),
        ]
    fields += [
        opt("TYPE", "-ot", "string", "输出像元类型", options=("Byte", "UInt16", "Int16", "UInt32", "Int32", "Float32", "Float64")),
        opt("RESAMPLING", "-r", "string", "重采样方法，分类数据宜用最近邻",
            options=("near" if warp else "nearest", "bilinear", "cubic", "cubicspline", "lanczos", "average", "mode")),
        opt("NODATA", "-dstnodata" if warp else "-a_nodata", "double",
            "输出缺测值" if warp else "指定缺测值标记，不重写已有像元"),
        opt("COMPRESS", "-co", "string", "无损压缩方式", options=("NONE", "DEFLATE", "LZW")),
        opt("TILED", "-co", "boolean", "分块存储"),
    ]
    return dict(item, parameters=fields, examples=[],
                description="仅使用任务输入副本，不读取外部清单或配置。需完整地理配准的操作请先核对源坐标与月球基准。")


def validate(definition, params):
    allowed = {p["name"] for p in definition["parameters"]}
    if not isinstance(params, dict) or params.keys() - allowed:
        raise ValidationError("包含未适配的 GDAL 参数")
    values = validate_fields(definition, params)
    if "SRS" in values and values["SRS"].upper().startswith("EPSG:"):
        raise ValidationError("目标坐标系请使用半径 1737400 米的月球 PROJ 参数")
    if "WINDOW" in values and min(map(int, values["WINDOW"].split()[2:])) < 1:
        raise ValidationError("WINDOW 宽度和高度必须为正数")
    if "EXTENT" in values:
        x, y, right, top = map(float, values["EXTENT"].split())
        if x >= right or y >= top:
            raise ValidationError("EXTENT 请按 xmin ymin xmax ymax 填写递增的范围")
    if values.get("ALIGNED") == "true" and "RESOLUTION" not in values:
        raise ValidationError("ALIGNED 需要同时指定 RESOLUTION")
    return values


def compile_args(definition, values):
    args = ["-of", "GTiff", *flags(definition, values, skip=("COMPRESS", "TILED"))]
    if "COMPRESS" in values:
        args.extend(["-co", "COMPRESS=" + values["COMPRESS"]])
    if "TILED" in values:
        args.extend(["-co", "TILED=" + ("YES" if values["TILED"] == "true" else "NO")])
    return [*args, values["INPUT"], values["OUTPUT"]]
