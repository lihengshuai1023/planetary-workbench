"""ASP 和配套 Vision Workbench 的地形、点云及影像命令表与位置参数。"""

from .asp_schema import command, flags, inp, opt, out
from .domain import ValidationError

_TIF = (".tif", ".tiff")
_MOON_EQC = "+proj=eqc +lon_0=0 +lat_ts=0 +a=1737400 +b=1737400 +units=m +no_defs"


def _image(name, brief, **kw):
    return inp(name, brief, suffixes=_TIF, **kw)


def _tif(placeholder, brief="输出 GeoTIFF 文件名", flag="-o"):
    return out("OUTPUT", brief, flag=flag, placeholder=placeholder, suffixes=(".tif",))


def _prefix(placeholder, brief, flag="-o"):
    return out("OUTPUT", brief, flag=flag, placeholder=placeholder, prefix=True)


def _toggle(name, flag, brief, **kw):
    return opt(name, flag, "boolean", brief, **kw)


def _resources(raster=True):
    group = "计算与存储"
    items = [
        opt("THREADS", "--threads", "integer", "进程使用的线程数，增加线程也会占用更多内存",
            minimum=1, maximum=128, preset="2", group=group),
        opt("CACHE_SIZE_MB", "--cache-size-mb", "integer", "每个进程的影像缓存容量，单位 MB",
            minimum=1, default="1024", group=group),
    ]
    if raster:
        items += [
            opt("TIF_COMPRESS", "--tif-compress", "string", "输出 TIFF 的压缩方式", group=group,
                options=["None", "LZW", "Deflate", "Packbits"], default="LZW"),
            _toggle("COG", "--cog", "生成适合分块远程读取的云优化 GeoTIFF", group=group),
        ]
    return items


def _light():
    return [
        opt("AZIMUTH", "--azimuth", "double", "光源方向，单位度。图像向右为 0°，逆时针为正",
            minimum=0, maximum=360, default="300", group="光照"),
        opt("ELEVATION", "--elevation", "double", "光源仰角，单位度。90° 表示从上方照射",
            minimum=0, maximum=90, default="20", group="光照"),
    ]


def _dtype(short=False):
    if short:
        return opt("OT", "--ot", "string", "输出像元类型，整数类型会取整并限制数值范围", default="Float32",
                   options=["Byte", "UInt16", "Int16", "UInt32", "Int32", "Float32"])
    return opt("OUTPUT_DATA_TYPE", "--output-data-type", "string", "输出像元类型，小数高程建议保留浮点数",
               options=["uint8", "uint16", "uint32", "int16", "int32", "float32", "float64"], default="float32")


def _window():
    return opt("T_PROJWIN", "--t_projwin", "doubles", "投影矩形范围，依次为最小 X、最小 Y、最大 X、最大 Y",
               count=4, placeholder="-1000 -1000 1000 1000", group="投影与网格")


def _datum(*, projected=False):
    options = {"D_MOON": "月球，半径 1737400 米", "WGS_1984": "地球 WGS 84"}
    if not projected:
        options.update(D_MARS="火星，半径 3396190 米", MOLA="火星，半径 3396000 米")
    return opt("DATUM", "--datum", "string", "点云参考基准，月球通常使用 D_MOON", preset="D_MOON",
               options=options, group="投影与网格")


def _projection(point_cloud=False):
    group = "投影与网格"
    return ([_datum(projected=True)] if point_cloud else []) + [
        opt("T_SRS", "--t_srs", "srs", "目标投影。月球南极示例见参数说明", group=group,
            preset=_MOON_EQC if point_cloud else "", placeholder=_MOON_EQC,
            description=("月球以外的数据需同时核实参考基准和投影。" if point_cloud else "留空沿用首幅影像投影。")
                        + "月球南极可填 +proj=stere +lat_0=-90 +lon_0=0 +R=1737400 +units=m +no_defs"),
        opt("TR", "--tr", "double", "网格间距，按目标投影单位每像元填写。米制投影填米数", minimum=0,
            minimum_inclusive=False, placeholder="4", group=group),
        _window(),
        _toggle("GDAL_TAP", "--gdal-tap", "将输出边界对齐到像元间距的整数倍", group=group,
                description="此时像元中心偏移半个网格。要精确匹配以整数个网格间距表示的 T_PROJWIN 边界，请启用此项。"),
    ]


def _outliers():
    group = "点云筛选"
    return [
        opt("REMOVE_OUTLIERS_PARAMS", "--remove-outliers-params", "doubles", "交会误差百分位数及倍率，高于两者计算出的阈值则剔除",
            minimum=0, count=2, default="75 3", group=group),
        _toggle("USE_TUKEY", "--use-tukey-outlier-removal", "按四分位距剔除离群点，优先于百分位数法", group=group),
        opt("MAX_ERROR", "--max-valid-triangulation-error", "double", "最大交会误差，单位米。正数优先于以上两种方法",
            minimum=0, default="0", group=group),
    ]


def _matching(threshold):
    group = "匹配与筛选"
    return [
        opt("IP_PER_TILE", "--ip-per-tile", "integer", "每个 1024 × 1024 分块提取的特征点数，0 表示自动",
            minimum=0, default="0", group=group),
        opt("RANSAC_ITERATIONS", "--num-ransac-iterations", "integer", "随机采样一致性筛选的最大迭代次数",
            minimum=1, default="1000", group=group),
        opt("INLIER_THRESHOLD", "--inlier-threshold", "double", "匹配内点的偏差限值，单位像元",
            minimum=0, minimum_inclusive=False, default=threshold, group=group),
    ]


COMMANDS = {
    "hillshade": command("地形晕渲", "根据 DEM 和指定的光照方向生成地形阴影图。", [
        _image("IMAGE", "单波段高程栅格，建议采用米制投影"),
        _tif("shade.tif", "晕渲影像文件名"),
        *_light(),
        _toggle("ALIGN_TO_GEOREF", "--align-to-georef", "以地理正东代替图像向右作为方位角起点", group="光照"),
        opt("SCALE", "--scale", "double", "每个像元对应的水平距离，单位与高程相同。留空时使用地理参考",
            minimum=0, default="0"),
        opt("BLUR", "--blur", "double", "晕渲前的高斯平滑标准差，单位像元", minimum=0),
        opt("NODATA_VALUE", "--nodata-value", "double", "指定输入 DEM 的无数据值"),
        *_resources(),
    ], description="适合观察山脊、坑壁和起伏。输出是模拟光照下的灰度影像，不保留输入的高程值。此工具由 ASP 配套的 Vision Workbench 提供。",
        examples=["hillshade dem.tif -o shade.tif --azimuth 315 --elevation 30 --threads 2"], category="地形显示"),
    "geodiff": command("DEM 高程差", "在第一幅 DEM 的网格上计算两幅地形的高程差。", [
        _image("DEM1", "第一幅 DEM，作为输出网格及被减数"),
        _image("DEM2", "第二幅 DEM，需与第一幅有重叠且高程基准一致"),
        _prefix("change", "输出前缀，生成 <前缀>-diff.tif"),
        _toggle("ABSOLUTE", "--absolute", "输出差值的绝对值"),
        _toggle("REVERSE", "--reverse", "改为第二幅减第一幅，仍沿用第一幅的网格"),
        opt("NODATA_VALUE", "--nodata-value", "double", "输入未声明空值时采用的值", default="-32768"),
        *_resources(),
    ], description="默认计算 DEM1 减 DEM2。请先核对两幅地形的参考球、垂直基准和单位，必要时先配准。",
        examples=["geodiff dem1.tif dem2.tif -o change --absolute"], category="地形处理"),
    "colormap": command("高程分层设色", "给单波段高程或灰度影像着色，可合成晕渲。", [
        _image("IMAGE", "输入 DEM 或单波段影像"),
        _tif("color.tif", "彩色渲染结果文件名"),
        _image("RELIEF", "可选的同网格晕渲底图", required=False, flag="--shaded-relief-file"),
        opt("STYLE", "--colormap-style", "string", "选择内置色带，按显示范围映射像元值",
            options=["binary-red-blue", "jet", "black-body", "viridis", "kindlmann", "cubehelix",
                     "plasma", "inferno", "rainbow", "turbo"], default="binary-red-blue"),
        _toggle("MOON", "--moon", "采用月球全局高程范围 −8499 至 10208 米，局部地形可改用自定义范围"),
        opt("MIN", "--min", "double", "色带起始值，和 MAX 一起指定"),
        opt("MAX", "--max", "double", "色带终止值，须大于 MIN"),
        opt("NODATA_VALUE", "--nodata-value", "double", "指定输入影像的无数据值"),
        _toggle("LEGEND", "--legend", "另存无刻度色带图例 legend.png"),
        _toggle("HILLSHADE", "--hillshade", "直接由输入地形生成晕渲并叠加", group="光照"),
        *_light(),
        *_resources(),
    ], description="建议先查看高程范围再设置色带上下限。光照角度仅用于当前命令生成的晕渲，外部晕渲影像请在 RELIEF 选择。",
        examples=["colormap dem.tif -o color.tif --colormap-style viridis --hillshade --legend"],
        category="地形显示"),
    "point2dem": command("点云生成 DEM", "把立体点云投影到规则网格，可同时输出交会误差和纹理正射图。", [
        _image("CLOUDS", "一幅或多幅 ASP 点云，通常是立体匹配生成的 -PC.tif", multiple=True),
        _prefix("terrain", "输出前缀，默认生成 <前缀>-DEM.tif"),
        _image("TEXTURES", "可选正射纹理，每幅点云对应一幅同尺寸影像，顺序与 CLOUDS 一致",
               flag="--orthoimage", multiple=True, required=False),
        *_projection(point_cloud=True),
        _toggle("ERRORIMAGE", "--errorimage", "另存 -IntersectionErr.tif，记录两条相机视线的交会误差，单位米"),
        _toggle("SCALAR_ERROR", "--scalar-error", "将向量交会误差转为模长，需同时启用 ERRORIMAGE"),
        opt("FILTER", "--filter", "string", "点云栅格化的邻域统计方式，非默认模式会在文件名中加入方法名",
            default="weighted_average", options={
                "weighted_average": "按距离加权，适合连续高程", "median": "高程中位数", "mean": "算术平均",
                "min": "最低点", "max": "最高点", "stddev": "高程标准差", "count": "贡献点数", "nmad": "归一化中位数绝对偏差"}),
        opt("NODATA_VALUE", "--nodata-value", "double", "没有有效点的位置写入的空值", default="-1000000"),
        opt("SEARCH_RADIUS_FACTOR", "--search-radius-factor", "double", "以网格间距的倍数设置搜索半径，0 表示自动",
            minimum=0, default="0"),
        opt("GAUSSIAN_SIGMA_FACTOR", "--gaussian-sigma-factor", "double", "距离加权的高斯衰减系数，0 表示自动",
            minimum=0, default="0"),
        opt("DEM_HOLE_FILL_LEN", "--dem-hole-fill-len", "integer", "可填补高程孔洞的最大尺寸，单位像元，0 保留缺测",
            minimum=0, default="0"),
        opt("ORTHOIMAGE_HOLE_FILL_LEN", "--orthoimage-hole-fill-len", "integer", "正射图中允许填补的孔洞尺寸，单位像元",
            minimum=0, default="0"),
        opt("ROUNDING_ERROR", "--rounding-error", "double", "高程及交会误差的取整精度，单位米", minimum=0,
            default="0.0009765625"),
        opt("ERODE_LENGTH", "--erode-length", "integer", "剔除点云边缘的像元宽度", minimum=0, default="0"),
        opt("MAX_OUTPUT_SIZE", "--max-output-size", "integers", "输出宽、高的限制，达到上限时 ASP 停止写入",
            count=2, minimum=1, placeholder="20000 20000"),
        *_outliers(),
        *_resources(),
    ], description="默认使用半径 1737400 米的月球参考球和等距圆柱投影。极区建议改用极射投影。单命令处理点云的完整范围或指定的矩形，未自动应用任务研究区掩膜。交会误差不能替代高程精度检核。",
        examples=["point2dem run-PC.tif -o terrain --datum D_MOON --tr 4 --errorimage --t_srs '" + _MOON_EQC + "'"],
        category="地形处理"),
    "dem_mosaic": command("DEM 与正射影像镶嵌", "按地理参考拼接单波段栅格，可对重叠区域做统计。", [
        _image("IMAGES", "按优先顺序选择 DEM 或单波段正射图，单图可用于裁剪重采样", multiple=True),
        _tif("mosaic.tif", "镶嵌结果文件名，指定 .tif 以写入一个文件"),
        opt("METHOD", "", "string", "重叠区的处理方法，默认按边界距离加权",
            description="选择 blend 时不附加统计选项，其他值映射到对应选项，例如 mean 对应 --mean。",
            options={"blend": "平滑加权，使用 ASP 默认融合", "first": "第一个有效值", "last": "最后一个有效值",
                     "min": "最小值", "max": "最大值", "mean": "均值", "median": "中位数", "stddev": "标准差",
                     "nmad": "归一化中位数绝对偏差", "count": "有效覆盖次数"}, preset="blend"),
        *_projection(),
        _toggle("FORCE_PROJWIN", "--force-projwin", "必要时填充外缘，严格覆盖指定的 T_PROJWIN", group="投影与网格"),
        opt("PRIORITY_LENGTH", "--priority-blending-length", "integer", "保留先选影像，仅在该宽度的边缘进行混合，单位像元",
            minimum=0, default="0", group="拼接与补洞"),
        opt("WEIGHTS_EXPONENT", "--weights-exponent", "double", "融合权重随到边界距离增长的幂次", minimum=0,
            default="2", group="拼接与补洞"),
        opt("WEIGHTS_BLUR_SIGMA", "--weights-blur-sigma", "double", "融合权重的高斯平滑标准差，0 不平滑",
            default="5", minimum=0, group="拼接与补洞"),
        opt("DEM_BLUR_SIGMA", "--dem-blur-sigma", "double", "输入地形的高斯平滑标准差，0 不平滑", minimum=0,
            default="0", group="拼接与补洞"),
        opt("ERODE_LENGTH", "--erode-length", "integer", "裁去每幅输入边缘的宽度，单位像元", minimum=0,
            default="0", group="拼接与补洞"),
        opt("HOLE_FILL_LENGTH", "--hole-fill-length", "integer", "允许插值的最大孔洞尺寸，单位像元。0 保留孔洞",
            minimum=0, default="0", group="拼接与补洞"),
        opt("NODATA_THRESHOLD", "--nodata-threshold", "double", "不超过此值的输入像元处理为空值"),
        _toggle("PROPAGATE_NODATA", "--propagate-nodata", "任一输入在此处无数据时，输出也保留空值"),
        opt("OUTPUT_NODATA_VALUE", "--output-nodata-value", "double", "输出空值，留空沿用第一幅输入的定义"),
        _dtype(short=True),
        *_resources(),
    ], description="选择顺序决定 first、last 和优先融合的结果。分别镶嵌高程与灰度数据，先核实单位、参考球与配准情况。",
        examples=["dem_mosaic first.tif second.tif -o mosaic.tif --mean --tr 4"], category="地形处理"),
    "pc_align": command("点云或 DEM 配准", "把源点集配准到参考点集，输出变换矩阵与配准前后的残差。", [
        _image("REFERENCE", "参考点集，选择带地理参考的 DEM 或 ASP 点云"),
        _image("SOURCE", "待移动的 DEM 或 ASP 点云，二者需要有共同覆盖"),
        _prefix("fit", "输出前缀，生成 -transform.txt、-inverse-transform.txt 等文件"),
        opt("MAX_DISPLACEMENT", "--max-displacement", "double", "预估源点最大移动距离，单位米。过小会剔除过多点",
            minimum=0, minimum_inclusive=False, required=True, placeholder="50"),
        opt("METHOD", "--alignment-method", "string", "选择优化模型，使用相似变换时也会估算尺度",
            default="point-to-plane", options={
                "point-to-plane": "最小化点到局部平面的距离", "point-to-point": "点到点刚体配准",
                "similarity-point-to-plane": "点到平面相似变换", "similarity-point-to-point": "点到点相似变换"}),
        _toggle("TRANSLATION_ONLY", "--compute-translation-only", "只估计平移，不旋转"),
        _toggle("HIGHEST_ACCURACY", "--highest-accuracy", "使用较慢的高精度点到平面计算"),
        opt("NUM_ITERATIONS", "--num-iterations", "integer", "最大迭代次数", minimum=1, default="1000"),
        opt("OUTLIER_RATIO", "--outlier-ratio", "double", "粗差筛选后作为内点保留的比例", minimum=0,
            minimum_inclusive=False, maximum=1, default="0.75"),
        opt("REFERENCE_POINTS", "--max-num-reference-points", "integer", "参考点的最大抽样数", minimum=3,
            default="100000000", group="采样与收敛"),
        opt("SOURCE_POINTS", "--max-num-source-points", "integer", "有效源点的最大抽样数", minimum=3,
            default="100000", group="采样与收敛"),
        opt("ROTATION_ERROR", "--diff-rotation-error", "double", "旋转变化的收敛阈值，单位度，需同时满足平移阈值",
            minimum=0, default="0.00001", group="采样与收敛"),
        opt("TRANSLATION_ERROR", "--diff-translation-error", "double", "平移变化的收敛阈值，单位米", minimum=0,
            default="0.001", group="采样与收敛"),
        _toggle("SAVE_SOURCE", "--save-transformed-source-points", "另存变换后的源点云 -trans_source.tif", group="保存点云"),
        _toggle("SAVE_REFERENCE", "--save-inv-transformed-reference-points", "另存逆变换后的参考点云 -trans_reference.tif",
                group="保存点云"),
        *_resources(),
    ], description="参考数据放在前面，源数据放在后面。保存变换点云可再用 point2dem 栅格化。配准残差依赖参考面质量，使用前请检查两幅数据的高程基准与重叠区域。",
        examples=["pc_align ref.tif src.tif -o fit --max-displacement 50 --save-transformed-source-points"],
        category="点云处理"),
    "pc_filter": command("点云质量过滤", "按三角交会误差剔除低质量点，可同时计算像元权重。", [
        _image("CLOUD", "ASP 立体三角化生成的四波段点云", flag="--input-cloud"),
        out("OUTPUT", "过滤后的点云，建议保存为 .tif，.ply 或 .pcd 只保存顶点", suffixes=(".tif", ".ply", ".pcd"),
            flag="--output-cloud", placeholder="filtered.tif"),
        _image("TEXTURE", "同尺寸纹理图，可选用同次立体结果中的 -L.tif", flag="--input-texture", required=False),
        out("WEIGHT", "可选的单独权重栅格", flag="--output-weight", required=False, placeholder="weight.tif",
            suffixes=(".tif",)),
        opt("MAX_ERROR", "--max-valid-triangulation-error", "double", "交会误差上限，单位米。0 表示不按此阈值过滤",
            minimum=0, default="0"),
        opt("BLENDING_DIST", "--blending-dist", "double", "在有效点边界内逐渐降低权重的宽度，单位像元", minimum=0, default="0"),
        opt("BLENDING_POWER", "--blending-power", "double", "控制边缘权重变化的幂次，需设置 BLENDING_DIST",
            minimum=0, minimum_inclusive=False, default="1"),
        opt("SURFACE_RESOLUTION", "--reliable-surface-resolution", "double", "可靠表面分辨率，降低过稀疏点的权重", minimum=0, default="0"),
        *_resources(),
    ], examples=["pc_filter --input-cloud run-PC.tif --output-cloud clean.tif --max-valid-triangulation-error 5"],
        category="点云处理"),
    "pc_merge": command("合并多幅点云", "将同一坐标基准下的多幅 ASP 点云写入一个点云文件。", [
        _image("CLOUDS", "至少两幅坐标基准一致的 ASP 点云", multiple=True, min_items=2),
        _tif("merged.tif", "合并点云文件名"),
        _toggle("WRITE_DOUBLE", "--write-double", "保存双精度坐标，增大文件体积"),
        *_resources(),
    ], description="请先检查点云间的系统偏移。此命令直接合并点集，不执行配准。",
        examples=["pc_merge a-PC.tif b-PC.tif -o merged.tif --write-double 1"], category="点云处理"),
    "point2las": command("点云导出 LAS 或 LAZ", "把 ASP 点云或带地理参考的 DEM 导出为点云交换文件。", [
        _image("CLOUD", "输入点云。输入 DEM 时还需启用 DEM 选项"),
        _prefix("cloud", "输出前缀，按压缩选项生成 .las 或 .laz"),
        _toggle("DEM", "--dem", "输入为地理参考 DEM，按地形像元生成点集"),
        _toggle("COMPRESSED", "--compressed", "采用 LASzip 压缩，输出 LAZ"),
        _toggle("SAVE_ERROR", "--save-triangulation-error", "将点云交会误差写入 LAS 1.4 的 TextureU 字段"),
        _toggle("SAVE_STDDEV", "--save-stddev", "将点云的水平及垂直标准差写入 LAS 1.4 的 TextureV、TextureW 字段"),
        _datum(),
        _toggle("ECEF", "--ecef", "保留天体固连直角坐标 XYZ，跳过平面投影", group="投影与网格"),
        *_outliers(),
        *_resources(raster=False),
    ], description="LAS 和 LAZ 可从结果目录取用。若希望继续用工作台的点云工具处理，请同时保留源 TIFF。",
        examples=["point2las run-PC.tif -o cloud --datum D_MOON --compressed"], category="点云处理"),
    "point2mesh": command("点云三角网模型", "由规则排列的立体点云生成 OBJ 表面模型，可选纹理。", [
        _image("CLOUD", "立体三角化生成的有序点云"),
        _image("TEXTURE", "与点云逐像素对应的纹理影像，通常为 -L.tif", required=False),
        _prefix("mesh", "模型前缀，保存 OBJ、材质和纹理"),
        opt("POINT_STEP", "--point-cloud-step-size", "integer", "点云行列抽样间隔。间隔越小，面片越多",
            minimum=1, default="10"),
        opt("TEXTURE_STEP", "--texture-step-size", "integer", "纹理抽样间隔，单位像元", minimum=1, default="2"),
        _toggle("CENTER", "--center", "将模型原点移至包围盒中心，改善显示精度但改变坐标原点"),
        opt("PRECISION", "--precision", "integer", "写入坐标的有效位数", minimum=1, maximum=17, default="17"),
        *_resources(raster=False),
    ], examples=["point2mesh run-PC.tif run-L.tif -o mesh --point-cloud-step-size 10"], category="点云处理"),
    "image_calc": command("影像像元运算", "对单波段影像进行差值、均值、比例或范围拉伸等逐像元运算。", [
        _image("IMAGES", "按顺序选择一幅或两幅尺寸、类型相同的影像，首幅为 var_0，第二幅为 var_1",
               multiple=True, max_items=2),
        _tif("result.tif"),
        opt("CALC", "--calc", "string", "根据输入张数选择对应公式，默认保留单幅像元", options={
            "var_0": "保留原值，可配合像元类型转换", "abs(var_0)": "单幅取绝对值",
            "var_0-var_1": "第一幅减第二幅", "abs(var_0-var_1)": "两幅差异的绝对值",
            "var_0+var_1": "逐像元相加", "(var_0+var_1)/2": "逐像元均值", "var_0*var_1": "乘积",
            "var_0/var_1": "两幅比值，使用前检查分母的零值",
            "min(var_0,var_1)": "取较小值", "max(var_0,var_1)": "取较大值"}, preset="var_0"),
        _dtype(),
        opt("INPUT_NODATA_VALUE", "--input-nodata-value", "double", "覆盖输入的无数据标识"),
        opt("OUTPUT_NODATA_VALUE", "--output-nodata-value", "double", "输出空值，须符合输出类型"),
        _toggle("STRETCH", "--stretch", "按百分位数将单幅影像线性拉伸到 0–255 的 8 位显示范围"),
        opt("PERCENTILE_RANGE", "--percentile-range", "doubles", "拉伸下限和上限百分位，配合 STRETCH",
            count=2, minimum=0, maximum=100, default="2 98"),
        _toggle("NO_GEOREF", "--no-georef", "移除输出中的地理参考，后续无法直接按地理位置镶嵌"),
        *_resources(),
    ], description="选择固定公式，不执行自定义脚本。逐像元运算前需核对影像网格是否对齐。",
        examples=["image_calc a.tif b.tif -o diff.tif --calc 'abs(var_0-var_1)'"], category="影像处理"),
    "image_align": command("二维影像配准", "提取和匹配特征点，将第二幅影像变换到参考影像。", [
        _image("REFERENCE", "作为对齐基准的参考影像"),
        _image("SOURCE", "需要变换的源影像"),
        _tif("aligned.tif", "变换后的源影像"),
        opt("TRANSFORM", "--alignment-transform", "string", "变换模型", default="rigid", options={
            "translation": "只平移", "rigid": "平移与旋转", "similarity": "增加统一缩放",
            "affine": "仿射变换", "homography": "平面投影变换"}),
        opt("IP_DETECT_METHOD", "--ip-detect-method", "string", "特征检测算法", default="0",
            options={"0": "OBALoG", "1": "OpenCV SIFT", "2": "OpenCV ORB"}),
        opt("IP_PER_IMAGE", "--ip-per-image", "integer", "每幅图像提取的特征点数量", minimum=1, default="20000"),
        opt("MIN_MATCHES", "--min-matches", "integer", "成功配准要求的最少内点数", minimum=1, default="10"),
        _toggle("NORMALIZE", "--individually-normalize", "两幅影像分别归一化亮度"),
        opt("NODATA_VALUE", "--nodata-value", "double", "不超过此值的像元视为无数据"),
        _dtype(),
        *_matching("50"),
        *_resources(),
    ], description="将变换矩阵、匹配点和辅助统计结果统一写入 align 前缀。二维配准不能取代相机模型或地形正射。",
        examples=["image_align ref.tif src.tif -o matched.tif --output-prefix align --alignment-transform rigid"],
        category="影像处理"),
    "image_mosaic": command("横向影像拼接", "在相邻影像的重叠条带匹配特征并按横向次序拼接。", [
        _image("IMAGES", "从左至右选择至少两幅有重叠的影像", multiple=True, min_items=2),
        _tif("joined.tif"),
        opt("OVERLAP_WIDTH", "--overlap-width", "integer", "相邻影像的重叠条带宽度，单位像元", minimum=1, default="2000"),
        opt("BLEND_RADIUS", "--blend-radius", "integer", "接边融合半径，0 使用重叠宽度", minimum=0, default="0"),
        opt("BAND", "--band", "integer", "使用的波段编号，从 1 开始", minimum=1, default="1"),
        _toggle("REVERSE", "--reverse", "按选择顺序的逆序拼接"),
        _toggle("USE_AFFINE", "--use-affine-transform", "使用完整仿射变换，默认仅估计旋转和平移"),
        opt("ROTATION", "", "string", "拼接后旋转影像", options={"180": "旋转 180°，--rotate",
            "90": "顺时针 90°，--rotate-90", "-90": "逆时针 90°，--rotate-90-ccw"}),
        opt("INPUT_NODATA_VALUE", "--input-nodata-value", "double", "不超过此值的像元视为无数据"),
        opt("OUTPUT_NODATA_VALUE", "--output-nodata-value", "double", "输出空值"),
        _dtype(short=True),
        *_matching("10"),
        *_resources(),
    ], description="适合按相邻重叠纹理拼接。带地理参考的正射栅格可改用 dem_mosaic 按地理位置镶嵌。",
        examples=["image_mosaic left.tif right.tif -o joined.tif --overlap-width 400"], category="影像处理"),
    "image_subset": command("影像覆盖子集筛选", "按超过阈值的有效覆盖贡献选取影像子集，并保存排序结果。", [
        _image("IMAGES", "选取覆盖同一地区的影像。按工作副本名列出结果，可在命令预览中核对原片",
               flag="--image-list", multiple=True, filelist=True),
        out("OUTPUT", "输出文本，记录选中的工作副本和贡献像元数", suffixes=(".txt",), flag="-o", placeholder="selection.txt"),
        opt("THRESHOLD", "--threshold", "double", "像元值达到此阈值时才计入覆盖", required=True),
        _window(),
        *_resources(raster=False),
    ], description="指定投影矩形时，所有输入必须具有相同的投影。输出为文本报告，不改变任务已有的勾选。",
        examples=["image_subset --image-list filelist-1.lis -o selected.txt --threshold 50"], category="影像处理"),
    "otsu_threshold": command("大津法影像阈值", "由灰度直方图估计 Otsu 阈值，结果在命令日志中。", [
        _image("IMAGES", "一幅或多幅单波段影像", multiple=True),
        opt("NUM_SAMPLES", "--num-samples", "integer", "抽取的样本像元数，留空使用全图", minimum=1),
        opt("NUM_BINS", "--num-bins", "integer", "直方图分箱数", minimum=2, maximum=65536, default="256"),
        opt("NODATA_VALUE", "--nodata-value", "double", "覆盖输入文件中的空值"),
        *_resources(raster=False),
    ], description="本命令输出阈值统计，供后续选择分割参数使用。",
        examples=["otsu_threshold input.tif --num-bins 512"], category="影像处理"),
    "pansharp": command("全色与彩色影像融合", "把高分辨率灰度影像的纹理与同区彩色影像融合。", [
        _image("GRAY", "高分辨率单波段灰度影像"),
        _image("COLOR", "同区彩色影像，需有匹配的地理参考"),
        _tif("sharp.tif", flag=""),
        opt("MIN", "--min-value", "double", "有效像元范围的下限，和 MAX 配对填写"),
        opt("MAX", "--max-value", "double", "有效像元范围的上限，和 MIN 配对填写"),
        opt("NODATA_VALUE", "--nodata-value", "double", "未在彩色影像中声明时采用的空值"),
        *_resources(),
    ], description="需要实际彩色影像。单独两幅全色 NAC 影像不能提供真实彩色信息。",
        examples=["pansharp gray.tif color.tif sharp.tif"], category="影像处理"),
    "disparitydebug": command("视差场可视化", "将 ASP 视差图拆为水平、垂直分量，或计算视差模长与相邻变化。", [
        _image("DISPARITY", "立体匹配产生的视差栅格，如 -D.tif 或 -F.tif"),
        _prefix("disp", "输出前缀，默认生成 -H.tif 和 -V.tif", flag="--output-prefix"),
        _toggle("RAW", "--raw", "保存原始视差值，跳过显示归一化"),
        _toggle("SAVE_NORM", "--save-norm", "仅保存视差模长 -norm.tif"),
        _toggle("SAVE_NORM_DIFF", "--save-norm-diff", "保存四邻域最大差异模长 -norm-diff.tif"),
        opt("ROI", "--roi", "integers", "像素区域的最小列、最小行、最大列、最大行", minimum=0, count=4),
        opt("NORMALIZATION", "--normalization", "doubles", "归一化范围，水平下限、垂直下限、水平上限、垂直上限", count=4),
        *_resources(),
    ], examples=["disparitydebug run-F.tif --output-prefix disp --save-norm"], category="视差分析"),
    "disp_avg": command("视差逐列统计", "在指定行段统计各列的水平与垂直平均视差。", [
        _image("DISPARITY", "立体匹配产生的视差栅格"),
        out("DX", "水平视差统计文件", suffixes=(".txt",), placeholder="dx.txt"),
        out("DY", "垂直视差统计文件", suffixes=(".txt",), placeholder="dy.txt"),
        opt("BEG_ROW", "--beg-row", "integer", "从此行开始统计", minimum=0),
        opt("END_ROW", "--end-row", "integer", "到此行之前停止统计，不包含本行", minimum=1),
        opt("REMOVE_OUTLIERS_PARAMS", "--remove-outliers-params", "doubles", "剔除离群值的百分位数及倍率", minimum=0, count=2),
        _toggle("SAVE_NO_METADATA", "--save-no-metadata", "省略每个输出文件中的起始列和终止列信息"),
        *_resources(raster=False),
    ], examples=["disp_avg run-F.tif dx.txt dy.txt --beg-row 0 --end-row 128"], category="视差分析"),
}


def _check_ranges(name, values):
    for key in ("T_PROJWIN", "ROI", "NORMALIZATION"):
        if key in values:
            x0, y0, x1, y1 = map(float, values[key].split())
            if x0 >= x1 or y0 >= y1:
                raise ValidationError(key + " 的两个下限均应小于对应上限")
    if "MIN" in values or "MAX" in values:
        if "MIN" not in values or "MAX" not in values or float(values["MIN"]) >= float(values["MAX"]):
            raise ValidationError("请同时指定 MIN 和 MAX，且 MIN 小于 MAX")
    if "REMOVE_OUTLIERS_PARAMS" in values:
        pct, factor = map(float, values["REMOVE_OUTLIERS_PARAMS"].split())
        if not (0 < pct <= 100 and factor > 0):
            raise ValidationError("百分位数应大于 0 且不超过 100，倍率应为正值")
    if "T_SRS" in values and "DATUM" in values:
        projection = values["T_SRS"]
        if projection.startswith("+") != (values["DATUM"] == "D_MOON"):
            raise ValidationError("请使 DATUM 与目标投影一致，月球使用半径 1737400 米的 PROJ 定义")
    if name == "disp_avg" and "END_ROW" in values and int(values.get("BEG_ROW", "0")) >= int(values["END_ROW"]):
        raise ValidationError("起始行必须小于终止行")


def compile_args(name, values):
    """只接受已校验的参数和任务副本名，返回参数列表及需要核验的成果。"""
    _check_ranges(name, values)
    args = flags(COMMANDS[name], values, skip=("WRITE_DOUBLE",))
    target = values.get("OUTPUT")
    enabled = {k for k, v in values.items() if v == "true"}
    if name == "hillshade":
        return [values["IMAGE"], *args], [target]
    if name == "geodiff":
        if {"ABSOLUTE", "REVERSE"} <= enabled:
            raise ValidationError("高程差的绝对值和反向相减请只选一项")
        return [values["DEM1"], values["DEM2"], *args], [target + "-diff.tif"]
    if name == "colormap":
        if "MOON" in enabled and "MIN" in values:
            raise ValidationError("月球全局范围与自定义设色上下限请只选择一种")
        if "HILLSHADE" in enabled and "RELIEF" in values:
            raise ValidationError("请选择外部晕渲图或自动生成晕渲其中一种")
        if "HILLSHADE" not in enabled and ("AZIMUTH" in values or "ELEVATION" in values):
            raise ValidationError("设置光照角度前请启用 HILLSHADE")
        return [values["IMAGE"], *args], [target] + (["legend.png"] if "LEGEND" in enabled else [])
    if name == "point2dem":
        clouds = values["CLOUDS"]
        if "TEXTURES" in values and len(values["TEXTURES"]) != len(clouds):
            raise ValidationError("纹理和点云必须数量相同并一一对应")
        if "ORTHOIMAGE_HOLE_FILL_LEN" in values and "TEXTURES" not in values:
            raise ValidationError("正射图补洞需要先选择 TEXTURES")
        if "SCALAR_ERROR" in enabled and "ERRORIMAGE" not in enabled:
            raise ValidationError("SCALAR_ERROR 需要同时启用 ERRORIMAGE")
        method = values.get("FILTER", "weighted_average")
        stem = target if method == "weighted_average" else target + "-" + method
        expected = [stem + "-DEM.tif"]
        if "ERRORIMAGE" in enabled:
            expected.append(stem + "-IntersectionErr.tif")
        if "TEXTURES" in values:
            expected.append(stem + "-DRG.tif")
        return [*clouds, *args], expected
    if name == "dem_mosaic":
        if "FORCE_PROJWIN" in enabled and "T_PROJWIN" not in values:
            raise ValidationError("对齐指定范围需要 T_PROJWIN")
        if values.get("METHOD", "blend") != "blend":
            if any(key in values for key in ("PRIORITY_LENGTH", "WEIGHTS_EXPONENT", "WEIGHTS_BLUR_SIGMA")):
                raise ValidationError("优先融合和权重参数仅用于 blend 模式")
            args.append("--" + values["METHOD"])
        return [*values["IMAGES"], *args], [target]
    if name == "pc_align":
        method = values.get("METHOD", "point-to-plane")
        if "HIGHEST_ACCURACY" in enabled and method != "point-to-plane":
            raise ValidationError("高精度选项仅用于 point-to-plane")
        if "TRANSLATION_ONLY" in enabled and method.startswith("similarity"):
            raise ValidationError("只估计平移时请使用刚体配准方法")
        expected = [target + "-transform.txt", target + "-inverse-transform.txt"]
        if "SAVE_SOURCE" in enabled:
            expected.append(target + "-trans_source.tif")
        if "SAVE_REFERENCE" in enabled:
            expected.append(target + "-trans_reference.tif")
        return [values["REFERENCE"], values["SOURCE"], *args], expected
    if name == "pc_filter":
        if "BLENDING_POWER" in values and not float(values.get("BLENDING_DIST", "0")):
            raise ValidationError("设置边缘权重幂次时需要正的 BLENDING_DIST")
        return args, [target] + ([values["WEIGHT"]] if "WEIGHT" in values else [])
    if name == "pc_merge":
        # pc_merge 的 --write-double 是带布尔值的选项，不能仅传标志。
        if "WRITE_DOUBLE" in enabled:
            args.extend(["--write-double", "1"])
        return [*values["CLOUDS"], *args], [target]
    if name == "point2las":
        if "DEM" in enabled and {"SAVE_ERROR", "SAVE_STDDEV"} & enabled:
            raise ValidationError("输入 DEM 不包含交会误差或点云标准差")
        return [values["CLOUD"], *args], [target + (".laz" if "COMPRESSED" in enabled else ".las")]
    if name == "point2mesh":
        texture = [values["TEXTURE"]] if "TEXTURE" in values else []
        return [values["CLOUD"], *texture, *args], [target + ".obj", target + ".mtl", target + ".png"]
    if name == "image_calc":
        count = 2 if "var_1" in values.get("CALC", "") else 1
        if len(values["IMAGES"]) != count:
            raise ValidationError(f"当前像元运算需要 {count} 幅影像")
        if "STRETCH" in enabled and (count != 1 or values.get("OUTPUT_DATA_TYPE", "uint8") != "uint8"):
            raise ValidationError("拉伸适用于单幅影像，输出类型请留空或选择 uint8")
        if "PERCENTILE_RANGE" in values:
            low, high = map(float, values["PERCENTILE_RANGE"].split())
            if "STRETCH" not in enabled or low >= high:
                raise ValidationError("请启用 STRETCH 并填写由小到大的拉伸百分位数")
        return [*values["IMAGES"], *args], [target]
    if name == "image_align":
        return [values["REFERENCE"], values["SOURCE"], "--output-prefix", "align", *args], [target, "align-transform.txt"]
    if name == "image_mosaic":
        if "ROTATION" in values:
            args.append({"180": "--rotate", "90": "--rotate-90", "-90": "--rotate-90-ccw"}[values["ROTATION"]])
        return [*values["IMAGES"], *args], [target]
    if name == "image_subset":
        return args, [target]
    if name == "otsu_threshold":
        return [*values["IMAGES"], *args], []
    if name == "pansharp":
        return [values["GRAY"], values["COLOR"], target, *args], [target]
    if name == "disparitydebug":
        if {"SAVE_NORM", "SAVE_NORM_DIFF"} <= enabled or "NORMALIZATION" in values and "RAW" in enabled:
            raise ValidationError("两种模长输出不能同时选择，原值模式不能同时设置归一化范围")
        if "SAVE_NORM_DIFF" in enabled:
            expected = [target + "-norm-diff.tif"]
        elif "SAVE_NORM" in enabled:
            expected = [target + "-norm.tif"]
        else:
            expected = [target + "-H.tif", target + "-V.tif"]
        return [values["DISPARITY"], *args], expected
    if name == "disp_avg":
        return [values["DISPARITY"], values["DX"], values["DY"], *args], [values["DX"], values["DY"]]
    raise ValidationError("未适配的栅格命令")
