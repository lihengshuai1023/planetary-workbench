"""ASP 月球摄影测量表单。相机来自 CUB，位置参数在工作副本就绪后生成。"""

from pathlib import Path

from .asp_schema import command, flags, inp, opt, out
from .domain import ValidationError

_CUB = (".cub",)
_TIF = (".tif", ".tiff")
_IO = "输入与输出"
_IP = "特征点与匹配"
_CORR = "视差搜索"
_GRID = "投影与网格"
_RUNTIME = "计算资源"
_POSITIVE = dict(minimum=0, minimum_inclusive=False)
_MOON = "D_MOON"
_POLAR = "+proj=stere +lat_0=-90 +lon_0=0 +lat_ts=-90 +R=1737400 +units=m +no_defs"


def _image():
    return inp("IMAGE", "带相机表的 ISIS 影像", suffixes=_CUB,
               description="先在影像处理完成相机初始化并登记 camera.cub，或直接选择已有相机表的 CUB。")


def _dem(flag="--dem-file", **extra):
    return inp("DEM", "参考地形 DEM（可选）", flag=flag, suffixes=_TIF, required=False,
               description="单波段地形 GeoTIFF，须覆盖所需范围并与月球参考球及高程单位一致。", **extra)


def _threads(default="1"):
    return opt("THREADS", "--threads", "integer", "每个进程使用的线程数", minimum=1, maximum=128,
               preset=default, group=_RUNTIME, description="ISIS 相机投影建议使用单线程。")


def _srs():
    return opt("T_SRS", "--t_srs", "srs", "目标投影（PROJ 字符串）", group=_GRID,
               placeholder=_POLAR, description="按影像所在区域选投影。南极可用 " + _POLAR)


def _tiff():
    return opt("TIF_COMPRESS", "--tif-compress", "string", "TIFF 压缩方式",
               options=("None", "LZW", "Deflate", "Packbits"), default="LZW", group="栅格输出")


def _camera_test():
    return command("相机往返与模型差异检查", "在同一影像上比较两套相机模型，查看往返像素差。",
                   [
                       _image(),
                       inp("CAM1", "第一套相机模型，留空使用 IMAGE", flag="--cam1", required=False, suffixes=_CUB),
                       inp("CAM2", "第二套相机模型，留空使用 IMAGE", flag="--cam2", required=False, suffixes=_CUB),
                       opt("SAMPLE_RATE", "--sample-rate", "integer", "采样间隔（像元）",
                           minimum=1, default="100", description="数值越小，参与比较的像元越多，耗时也会增加。"),
                       opt("SINGLE_PIXEL", "--single-pixel", "doubles", "只检查指定像元，列和行从 0 开始",
                           count=2, minimum=0, placeholder="1536 0", description="设置后只计算这一点，覆盖网格采样。"),
                       opt("SUBPIXEL_OFFSET", "--subpixel-offset", "double", "网格采样的行列共同偏移（像元）", default="0"),
                       opt("HEIGHT_ABOVE_DATUM", "--height-above-datum", "double", "假定地面高出月球参考球的米数", default="0"),
                       opt("PRINT_PER_PIXEL_RESULTS", "--print-per-pixel-results", "boolean",
                           "在日志输出逐点往返结果", description="密集采样会产生很长的日志，宜先选单点或较大间隔。"),
                       _threads(),
                   ], category="相机模型", panel="input-panel",
                   description="使用 ISIS 相机和 D_MOON 月球参考球。仅选择 IMAGE 时，用其相机自身做投影与反投影。"
                               "如指定另一套相机，需与 IMAGE 对应同一影像及像元网格。结果见日志，往返差不能衡量绝对定位精度。",
                   examples=["cam_test --image obs.cub --cam1 obs.cub --cam2 obs.cub --session1 isis "
                             "--session2 isis --datum D_MOON --single-pixel 1536 0 --print-per-pixel-results"])


def _footprint():
    return command("计算相机足迹", "从相机及参考面估计覆盖范围和地面采样距离，可导出 SHP 或 KML。",
                   [
                       _image(), _dem(),
                       out("OUTPUT_SHP", "足迹凸包文件", flag="--output-shp", required=False, suffixes=(".shp",),
                           placeholder="footprint.shp"),
                       out("OUTPUT_KML", "足迹 KML 文件", flag="--output-kml", required=False, suffixes=(".kml",),
                           placeholder="footprint.kml"),
                       _srs(),
                       opt("QUICK", "--quick", "boolean", "用较少采样快速估计，精度较低"),
                       _threads(),
                   ], category="相机模型",
                   description="使用影像自身的 ISIS 相机。无 DEM 时采用 D_MOON。输出范围和采样距离的单位取决于投影，"
                               "未指定投影时请先在日志核对坐标系。两个输出文件均留空时只打印计算结果。",
                   examples=["camera_footprint -t isis --datum D_MOON --output-shp footprint.shp obs.cub obs.cub"])


def _rpc():
    return command("拟合 RPC 相机模型", "在给定地理、高程范围内采样 ISIS 相机，拟合有理多项式模型。",
                   [
                       _image(), _dem(),
                       out("OUTPUT", "RPC 系数文件", suffixes=(".xml",), placeholder="model.xml"),
                       opt("LON_LAT_RANGE", "--lon-lat-range", "doubles", "经纬度范围（度）", count=4,
                           placeholder="15.30 -9.63 15.33 -9.60", description="依次填写最小经度、最小纬度、最大经度、最大纬度。"),
                       opt("HEIGHT_RANGE", "--height-range", "doubles", "参考球以上最小和最大高程（米）",
                           count=2, placeholder="-8000 3000"),
                       opt("NUM_SAMPLES", "--num-samples", "integer", "经度、纬度和高程每一维的采样数量",
                           minimum=2, default="40", description="总采样数随每维数量的三次方增长。"),
                       opt("PENALTY_WEIGHT", "--penalty-weight", "double", "高阶 RPC 系数的惩罚权重", minimum=0, default="0.03"),
                       opt("IMAGE_CROP_BOX", "--image-crop-box", "integers", "限制原片范围，起始列、行、宽、高（像元）",
                           count=4, minimum=0, placeholder="0 0 1024 1024"),
                       opt("SAVE_TIF_IMAGE", "--save-tif-image", "boolean", "同时生成与 RPC 对应的 TIFF 影像"),
                       opt("INPUT_NODATA_VALUE", "--input-nodata-value", "double", "输入影像空值"),
                       opt("OUTPUT_NODATA_VALUE", "--output-nodata-value", "double", "生成 TIFF 的输出空值"),
                       opt("GSD", "--gsd", "double", "写入模型的预期地面采样距离（米）", **_POSITIVE),
                       _threads(),
                   ], category="相机模型",
                   description="选择一份地形，由 ASP 估计相机可见的地形范围，或手工给出 D_MOON 下的经纬度和高程范围。"
                               "范围必须覆盖有足够二维采样的有效影像。裁片对应的模型不能直接套用到整幅影像。",
                   examples=["cam2rpc -t isis --dem-file terrain.tif obs.cub obs.cub model.xml"])


def _project(parallel):
    name = "mapproject" if parallel else "mapproject_single"
    resources = [_threads()]
    if parallel:
        resources.extend([
            opt("PROCESSES", "--processes", "integer", "本机同时计算的进程数", minimum=1, preset="1", group=_RUNTIME),
            opt("TILE_SIZE", "--tile-size", "integer", "并行分块边长（像元）", minimum=1, default="1024", group=_RUNTIME),
        ])
    else:
        resources.append(_tiff())
    return command("分块正射投影" if parallel else "单进程正射投影",
                   "将相机 CUB 投影到参考地形或月球参考球，输出 GeoTIFF。",
                   [
                       _image(), _dem(flag=""),
                       out("OUTPUT", "投影影像文件名", suffixes=_TIF, placeholder="ortho.tif"),
                       _srs(),
                       opt("TR", "--tr", "double", "像元大小（目标投影单位）", group=_GRID, **_POSITIVE,
                           description="米制投影下单位为米，地理经纬度下为度。与 MPP 或 PPD 三选一。"),
                       opt("MPP", "--mpp", "double", "地面像元大小（米）", group=_GRID, **_POSITIVE),
                       opt("PPD", "--ppd", "double", "每度对应的像元数", group=_GRID, **_POSITIVE),
                       inp("REF_MAP", "沿用已投影栅格的投影和分辨率", flag="--ref-map", suffixes=_TIF, required=False,
                           group=_GRID, description="不能同时填写 T_SRS、TR、MPP 或 PPD。"),
                       opt("T_PROJWIN", "--t_projwin", "doubles", "投影坐标范围，最小 X、最小 Y、最大 X、最大 Y",
                           count=4, group=_GRID),
                       opt("T_PIXELWIN", "--t_pixelwin", "integers", "输出像元范围，最小列、最小行、最大列、最大行",
                           count=4, minimum=0, group=_GRID, description="从 0 计数，右端和下端的最大值不包含在输出中。"),
                       opt("GDAL_TAP", "--gdal-tap", "boolean", "将影像边界对齐到整像元网格", group=_GRID),
                       opt("DATUM_OFFSET", "--datum-offset", "double", "仅按参考球投影时的表面偏移（米）", default="0"),
                       opt("NODATA_VALUE", "--nodata-value", "double", "输入影像未指定空值时使用的值", default="-32768"),
                       opt("OT", "--ot", "string", "单波段输出数据类型", default="Float32",
                           options=("Byte", "UInt16", "Int16", "UInt32", "Int32", "Float32"),
                           description="整数类型会舍入并截断超出范围的数值。定量分析建议保留浮点。"),
                       opt("NEAREST_NEIGHBOR", "--nearest-neighbor", "boolean", "使用最近邻插值，适用于分类影像"),
                       opt("MODEL_OCCLUSION", "--model-occlusion", "boolean", "根据局部垂直方向和相机视线估算星体遮挡"),
                       opt("COG", "--cog", "boolean", "生成云优化 GeoTIFF"),
                       *resources,
                   ], category="正射投影", panel="production-panel",
                   description="选择 DEM 可校正地形起伏造成的位移。留空时只按 D_MOON 参考球进行几何校正。"
                               "若未指定网格，可沿用 DEM 或由 ASP 估计。通过参数控制输出范围，未自动套用任务研究区。",
                   examples=[f"{name} -t isis --mpp 2 --gdal-tap terrain.tif obs.cub ortho.tif",
                             f"{name} -t isis --mpp 32 D_MOON obs.cub sphere.tif"])


def _matching():
    return [
        opt("IP_DETECT_METHOD", "--ip-detect-method", "integer", "特征点检测算法", group=_IP,
            options={"0": "OBALoG", "1": "SIFT", "2": "ORB"}, default="0"),
        opt("IP_PER_TILE", "--ip-per-tile", "integer", "每个 1024 × 1024 图块检测的特征点数", minimum=0, group=_IP,
            description="0 为自动估计。可改用 IP_PER_IMAGE 指定每幅的上限。"),
        opt("IP_PER_IMAGE", "--ip-per-image", "integer", "每幅影像检测的特征点数", minimum=0, group=_IP),
        opt("MATCHES_PER_TILE", "--matches-per-tile", "integer", "每块期望的匹配点数", minimum=0, group=_IP),
        opt("IP_UNIQUENESS_THRESHOLD", "--ip-uniqueness-threshold", "double", "最近和次近描述子的距离比阈值",
            maximum=1, default="0.8", group=_IP, description="提高阈值可允许更多候选通过。", **_POSITIVE),
        opt("IP_NUM_RANSAC_ITERATIONS", "--ip-num-ransac-iterations", "integer", "特征匹配的 RANSAC 迭代次数",
            minimum=1, default="1000", group=_IP),
        opt("EPIPOLAR_THRESHOLD", "--epipolar-threshold", "double", "到核线的最大搜索距离（像元）",
            group=_IP, **_POSITIVE),
        opt("IP_TRIANGULATION_MAX_ERROR", "--ip-triangulation-max-error", "double", "最大三角交会误差（米）",
            group=_IP, **_POSITIVE),
        opt("INDIVIDUALLY_NORMALIZE", "--individually-normalize", "boolean", "分别归一化每幅影像的灰度", group=_IP),
        opt("NORMALIZE_IP_TILES", "--normalize-ip-tiles", "boolean", "逐块归一化后检测特征点", group=_IP),
        opt("NODATA_VALUE", "--nodata-value", "double", "参与特征检测的输入空值", group=_IP),
        opt("ELEVATION_LIMIT", "--elevation-limit", "doubles", "允许匹配点的最小和最大高程（米）", count=2, group=_IP),
    ]


def _bundle():
    return command("影像区域网平差", "自动匹配同名点，联合优化多幅 ISIS 相机的位置和姿态。",
                   [
                       inp("IMAGES", "按顺序选择 2–12 幅带相机表的 CUB", suffixes=_CUB, multiple=True,
                           min_items=2, max_items=12, description="需要足够的共同可见地物，校正文件按工作副本名称生成。"),
                       out("OUTPUT", "相机修正与质量报告的文件前缀", prefix=True, flag="-o", placeholder="ba"),
                       opt("NUM_PASSES", "--num-passes", "integer", "平差轮数，轮次之间剔除粗差", minimum=1, preset="2"),
                       opt("NUM_ITERATIONS", "--num-iterations", "integer", "每轮最多迭代次数", minimum=1, preset="100"),
                       opt("MIN_MATCHES", "--min-matches", "integer", "匹配点数不足的影像对不参与求解", minimum=1, default="5"),
                       opt("OVERLAP_LIMIT", "--overlap-limit", "integer", "每幅与后续几幅尝试配对，0 表示全部",
                           minimum=0, default="0"),
                       opt("TRI_WEIGHT", "--tri-weight", "double", "约束三角交会点偏离初值的权重", minimum=0, default="0.1"),
                       opt("CAMERA_POSITION_WEIGHT", "--camera-position-weight", "double", "约束相机位置偏离初值的权重",
                           minimum=0, default="0"),
                       opt("ROTATION_WEIGHT", "--rotation-weight", "double", "约束相机旋转偏离初值的权重", minimum=0, default="0"),
                       opt("COST_FUNCTION", "--cost-function", "string", "残差代价函数", default="Cauchy",
                           options=("Cauchy", "PseudoHuber", "Huber", "L1", "L2", "Trivial")),
                       opt("ROBUST_THRESHOLD", "--robust-threshold", "double", "稳健代价阈值", default="0.5", **_POSITIVE),
                       opt("PARAMETER_TOLERANCE", "--parameter-tolerance", "double", "参数相对变化收敛阈值", default="1e-8",
                           **_POSITIVE),
                       opt("REMOVE_OUTLIERS_PARAMS", "--remove-outliers-params", "doubles",
                           "剔除阈值的百分位、倍数、下限和上限（像元）", count=4, minimum=0, placeholder="75 3 1 5",
                           description="以重投影误差的指定百分位乘倍数，将结果限制到上下限之间。多轮平差时生效。"),
                       opt("MIN_TRIANGULATION_ANGLE", "--min-triangulation-angle", "double",
                           "最小交会角（度）", maximum=180, default="0.1", **_POSITIVE),
                       opt("ENABLE_TRI_IP_FILTER", "--enable-tri-ip-filter", "boolean", "按三角交会结果预先筛除异常匹配"),
                       inp("HEIGHTS_FROM_DEM", "已经对齐的高度约束 DEM", flag="--heights-from-dem",
                           required=False, suffixes=_TIF, group="地形约束"),
                       opt("HEIGHTS_FROM_DEM_UNCERTAINTY", "--heights-from-dem-uncertainty", "double",
                           "约束 DEM 的 1σ 高程不确定度（米）", group="地形约束", **_POSITIVE),
                       *_matching(), _threads("2"),
                   ], category="平差", panel="production-panel",
                   description="独立运行会重新匹配，输出每幅相机的 .adjust 文件和残差报告。"
                               "请对照日志中的收敛情况和残差检查结果。若要沿用已筛选的双景控制网并继续立体处理，请使用影像处理流程。",
                   examples=["bundle_adjust -t isis --num-passes 2 --num-iterations 100 left.cub right.cub -o ba"])


def _stereo(parallel):
    name = "parallel_stereo" if parallel else "stereo"
    algorithm = "asp_mgm" if parallel else "asp_bm"
    resources = [_threads("2")]
    algorithms = {"asp_bm": "块匹配"}
    if parallel:
        algorithms.update(asp_sgm="半全局匹配", asp_mgm="多路径匹配", asp_final_mgm="精细层使用 MGM")
        resources = [
            opt("PROCESSES", "--processes", "integer", "同时处理的本地瓦片数", minimum=1, maximum=128,
                preset="1", group=_RUNTIME),
            opt("THREADS_SINGLEPROCESS", "--threads-singleprocess", "integer", "单进程阶段的线程数", minimum=1,
                maximum=128, preset="2", group=_RUNTIME),
            opt("THREADS_MULTIPROCESS", "--threads-multiprocess", "integer", "每个瓦片进程使用的线程数", minimum=1,
                maximum=128, preset="2", group=_RUNTIME),
            opt("JOB_SIZE_W", "--job-size-w", "integer", "瓦片宽度（像元）", minimum=1, preset="1024", group=_RUNTIME),
            opt("JOB_SIZE_H", "--job-size-h", "integer", "瓦片高度（像元）", minimum=1, preset="1024", group=_RUNTIME),
            opt("SGM_COLLAR_SIZE", "--sgm-collar-size", "integer", "瓦片外扩区宽度（像元）", minimum=0, group=_RUNTIME,
                description="适当加宽重叠区可降低 SGM 或 MGM 接缝的影响，也会增加计算量。"),
            opt("CORR_MEMORY_LIMIT_MB", "--corr-memory-limit-mb", "integer", "每块匹配的内存目标（MB）",
                minimum=1, preset="2048", group=_RUNTIME),
            opt("KEEP_ONLY", "--keep-only", "string", "选择合并瓦片后保留的成果", group=_RUNTIME, preset="essential",
                options={"essential": "保留主要成果和重建所需文件", "all_combined": "保留全部合并结果，空间占用较大"}),
        ]
    fields = [
        inp("LEFT", "左片，带相机表的 CUB 或仅求视差时的 TIFF", suffixes=_CUB + _TIF),
        inp("RIGHT", "右片，需与左片有足够重叠和可匹配的纹理", suffixes=_CUB + _TIF),
        out("OUTPUT", "结果前缀，如 run 将生成 run-PC.tif 点云", prefix=True, placeholder="run"),
        opt("CORRELATOR_MODE", "--correlator-mode", "boolean", "仅求视差，使用预先配准的 TIFF 影像对", group=_IO,
            description="跳过相机和三角交会，主要成果为带 -F.tif 后缀的过滤视差。此模式不生成点云。"),
        opt("STEREO_ALGORITHM", "--stereo-algorithm", "string", "密集匹配算法", options=algorithms,
            preset=algorithm, description="SGM 和 MGM 使用 parallel_stereo 分块运行。"),
        opt("ALIGNMENT_METHOD", "--alignment-method", "string", "输入影像配准方式",
            options={"affineepipolar": "仿射核线", "homography": "单应变换", "none": "已配准，跳过变换"},
            description="ISIS 相机默认使用 affineepipolar。仅求视差使用 none。"),
        opt("LEFT_IMAGE_CROP_WIN", "--left-image-crop-win", "integers", "左片窗口，起始列、行、宽、高（像元）",
            count=4, minimum=0, placeholder="0 0 2048 2048", description="列、行从 0 计数，留空使用整幅。"),
        opt("RIGHT_IMAGE_CROP_WIN", "--right-image-crop-win", "integers", "右片窗口，起始列、行、宽、高（像元）",
            count=4, minimum=0, description="与左片裁剪范围配合使用。"),
        *_matching(),
        opt("CORR_KERNEL", "--corr-kernel", "integers", "整像元匹配窗口宽高（正奇数）", count=2, odd=True,
            minimum=1, maximum=255, group=_CORR, placeholder="21 21",
            description="窗口大可增强低纹理区的稳定性，但会平滑细节。留空采用所选算法的默认值。"),
        opt("COST_MODE", "--cost-mode", "integer", "匹配代价度量", group=_CORR,
            options={"0": "绝对差", "1": "平方差", "2": "归一化互相关",
                     **({"3": "Census", "4": "三值 Census"} if parallel else {})}),
        opt("CORR_SEED_MODE", "--corr-seed-mode", "integer", "低分辨率视差种子", group=_CORR,
            options={"0": "不估计种子", "1": "低分辨率影像匹配", "2": "根据参考地形估计"}, default="1"),
        inp("DISPARITY_ESTIMATION_DEM", "估计初始视差的 DEM，仅用于种子模式 2", flag="--disparity-estimation-dem",
            suffixes=_TIF, required=False, group=_CORR),
        opt("DISPARITY_ESTIMATION_DEM_ERROR", "--disparity-estimation-dem-error", "double",
            "初始视差 DEM 的高程不确定度（米）", group=_CORR, **_POSITIVE),
        opt("CORR_SEARCH", "--corr-search", "integers", "水平最小、垂直最小、水平最大、垂直最大视差（像元）",
            group=_CORR, count=4, placeholder="-64 -5 64 5", description="留空根据匹配点自动估计。"),
        opt("CORR_SEARCH_LIMIT", "--corr-search-limit", "integers", "限制自动视差搜索的范围", group=_CORR,
            count=4, placeholder="-128 -10 128 10"),
        opt("XCORR_THRESHOLD", "--xcorr-threshold", "double", "左右双向一致性阈值（像元），负数关闭检查",
            default="2", group=_CORR),
        opt("CORR_MAX_LEVELS", "--corr-max-levels", "integer", "整像元匹配金字塔最大层数，0 表示单层", minimum=0,
            default="5", group=_CORR),
        opt("CORR_TIMEOUT", "--corr-timeout", "integer", "单个瓦片的匹配超时（秒）", minimum=1, default="900", group=_CORR),
        opt("SUBPIXEL_MODE", "--subpixel-mode", "integer", "亚像元细化算法", group="亚像元细化",
            options={"0": "不细化", "1": "抛物线", "2": "贝叶斯 EM", "3": "仿射", "4": "相位相关", "5": "LK",
                     **({"7": "SGM 不细化", "8": "SGM 线性", "9": "SGM 四次多项式", "10": "SGM 余弦",
                         "11": "SGM 抛物线", "12": "SGM 混合"} if parallel else {})}),
        opt("SUBPIXEL_KERNEL", "--subpixel-kernel", "integers", "细化窗口宽高（正奇数）",
            count=2, minimum=1, maximum=255, odd=True, group="亚像元细化", placeholder="35 35"),
        opt("FILTER_MODE", "--filter-mode", "integer", "异常视差过滤方法", group="过滤与交会",
            options={"0": "不过滤", "1": "相对邻域均值的偏差", "2": "邻域一致性阈值"}, default="1"),
        opt("RM_CLEANUP_PASSES", "--rm-cleanup-passes", "integer", "视差清理轮数", minimum=0, group="过滤与交会"),
        opt("ERODE_MAX_SIZE", "--erode-max-size", "integer", "移除不超过指定像元数的孤岛", minimum=0, group="过滤与交会"),
        opt("MIN_TRIANGULATION_ANGLE", "--min-triangulation-angle", "double", "点云最小交会角（度）", maximum=180,
            group="过滤与交会", **_POSITIVE),
        opt("MAX_VALID_TRIANGULATION_ERROR", "--max-valid-triangulation-error", "double",
            "最大交会误差（米），0 表示不按误差剔除", minimum=0, group="过滤与交会"),
        opt("SAVE_DOUBLE_PRECISION_POINT_CLOUD", "--save-double-precision-point-cloud", "boolean",
            "使用双精度存储点云坐标", group="过滤与交会"),
        _tiff(), *resources,
    ]
    return command("分块立体重建" if parallel else "双景立体重建",
                   "对两幅影像进行配准、密集匹配和三角交会，生成点云或视差。",
                   fields, category="立体重建", panel="production-panel",
                   description="使用相同仪器系列、不同观测时刻的两幅相机 CUB。独立命令不自动读取任务的研究区或平差结果。"
                               "可先选小范围裁片，确认共同纹理和视差范围，再处理整幅。完成后可将 -PC.tif 登记给 point2dem。",
                   examples=[f"{name} -t isis --stereo-algorithm {algorithm} left.cub right.cub run",
                             f"{name} --correlator-mode --alignment-method none left.tif right.tif disp"])


COMMANDS = {
    "cam_test": _camera_test(),
    "camera_footprint": _footprint(),
    "cam2rpc": _rpc(),
    "mapproject": _project(True),
    "mapproject_single": _project(False),
    "bundle_adjust": _bundle(),
    "stereo": _stereo(False),
    "parallel_stereo": _stereo(True),
}


def _exclusive(values, *names):
    present = [key for key in names if key in values]
    if len(present) > 1:
        raise ValidationError("、".join(present) + " 不能同时设置")


def _check_ranges(values):
    for key in ("T_PROJWIN", "T_PIXELWIN", "CORR_SEARCH", "CORR_SEARCH_LIMIT", "LON_LAT_RANGE"):
        if key in values:
            x1, y1, x2, y2 = map(float, values[key].split())
            if x1 >= x2 or y1 >= y2:
                raise ValidationError(key + " 最小坐标必须小于最大坐标")
            if key == "LON_LAT_RANGE" and (y1 < -90 or y2 > 90 or x2 - x1 > 360):
                raise ValidationError("RPC 纬度须在 ±90° 内，经度跨度不能超过 360°")
    for key in ("ELEVATION_LIMIT", "HEIGHT_RANGE"):
        if key in values:
            low, high = map(float, values[key].split())
            if low >= high:
                raise ValidationError(key + " 下限必须小于上限")
    for key in ("LEFT_IMAGE_CROP_WIN", "RIGHT_IMAGE_CROP_WIN", "IMAGE_CROP_BOX"):
        if key in values and min(map(int, values[key].split()[2:])) <= 0:
            raise ValidationError(key + " 裁剪宽度和高度需要大于 0")


def _compile_stereo(name, values):
    only_disparity = values.get("CORRELATOR_MODE") == "true"
    if "RIGHT_IMAGE_CROP_WIN" in values and "LEFT_IMAGE_CROP_WIN" not in values:
        raise ValidationError("右片裁剪窗口需要与左片窗口配合使用")
    if values.get("STEREO_ALGORITHM") == "asp_bm":
        if int(values.get("COST_MODE", 0)) >= 3 or int(values.get("SUBPIXEL_MODE", 0)) >= 7:
            raise ValidationError("选择的代价或亚像元模式不适用于块匹配")
    if (values.get("CORR_SEED_MODE") == "2") != ("DISPARITY_ESTIMATION_DEM" in values):
        raise ValidationError("种子模式 2 需要选择用于估计视差的 DEM，其他模式请留空")
    if "DISPARITY_ESTIMATION_DEM_ERROR" in values and "DISPARITY_ESTIMATION_DEM" not in values:
        raise ValidationError("请先选择用于估计视差的 DEM")
    if only_disparity:
        if any(Path(values[side]).suffix.lower() not in _TIF for side in ("LEFT", "RIGHT")):
            raise ValidationError("仅求视差时请选择两幅已配准的 TIFF")
        if values.get("ALIGNMENT_METHOD", "none") != "none":
            raise ValidationError("仅求视差时请将配准方式设为 none 或留空")
        if ("DISPARITY_ESTIMATION_DEM" in values or "MIN_TRIANGULATION_ANGLE" in values
                or "MAX_VALID_TRIANGULATION_ERROR" in values or "ELEVATION_LIMIT" in values
                or values.get("SAVE_DOUBLE_PRECISION_POINT_CLOUD") == "true"):
            raise ValidationError("仅求视差时不能使用地形、交会角或点云参数")
        args = ["--alignment-method", "none"]
    else:
        if any(Path(values[side]).suffix.lower() != ".cub" for side in ("LEFT", "RIGHT")):
            raise ValidationError("点云重建需要两幅带相机表的 CUB，仅求视差可使用已配准的 TIFF")
        args = ["-t", "isis", "--alignment-method", values.get("ALIGNMENT_METHOD", "affineepipolar")]
    args.extend(flags(COMMANDS[name], values, skip=("ALIGNMENT_METHOD",)))
    args.extend([values["LEFT"], values["RIGHT"], values["OUTPUT"]])
    suffix = "-F.tif" if only_disparity else "-PC.tif"
    return args, [values["OUTPUT"] + suffix]


def compile_args(name, values):
    """将已校验的值和本地副本名转为工具参数及必须生成的成果名。"""
    _check_ranges(values)
    if int(values.get("IP_PER_TILE", 0)) and int(values.get("IP_PER_IMAGE", 0)):
        raise ValidationError("IP_PER_TILE 和 IP_PER_IMAGE 仅可设置一项")
    if name in ("stereo", "parallel_stereo"):
        return _compile_stereo(name, values)
    image = values.get("IMAGE")
    if name == "cam_test":
        args = ["--image", image, "--cam1", values.get("CAM1", image), "--cam2", values.get("CAM2", image),
                "--session1", "isis", "--session2", "isis", "--datum", _MOON]
        return args + flags(COMMANDS[name], values, skip=("CAM1", "CAM2")), []
    if name == "camera_footprint":
        args = ["-t", "isis", "--datum", _MOON, *flags(COMMANDS[name], values), image, image]
        return args, [values[k] for k in ("OUTPUT_SHP", "OUTPUT_KML") if k in values]
    if name == "cam2rpc":
        has_bounds = "LON_LAT_RANGE" in values or "HEIGHT_RANGE" in values
        if "DEM" in values and has_bounds:
            raise ValidationError("选择 DEM 时请清空手动的经纬度和高程范围")
        if "DEM" not in values and not ("LON_LAT_RANGE" in values and "HEIGHT_RANGE" in values):
            raise ValidationError("请选 DEM，或同时填写经纬度范围和高程范围")
        datum = [] if "DEM" in values else ["--datum", _MOON]
        args = ["-t", "isis", *datum, *flags(COMMANDS[name], values), image, image, values["OUTPUT"]]
        return args, [values["OUTPUT"]]
    if name in ("mapproject", "mapproject_single"):
        _exclusive(values, "TR", "MPP", "PPD")
        if "REF_MAP" in values and any(key in values for key in ("T_SRS", "TR", "MPP", "PPD")):
            raise ValidationError("沿用参考栅格时，请清空指定投影与分辨率")
        if "DEM" in values and "DATUM_OFFSET" in values:
            raise ValidationError("使用 DEM 时不能再设置参考球偏移")
        args = ["-t", "isis", *flags(COMMANDS[name], values), values.get("DEM", _MOON), image, values["OUTPUT"]]
        return args, [values["OUTPUT"]]
    if name == "bundle_adjust":
        if ("HEIGHTS_FROM_DEM" in values) != ("HEIGHTS_FROM_DEM_UNCERTAINTY" in values):
            raise ValidationError("地形约束需要同时提供 DEM 和正的高程不确定度")
        images = values["IMAGES"]
        args = ["-t", "isis", *flags(COMMANDS[name], values, skip=("OUTPUT", "REMOVE_OUTLIERS_PARAMS"))]
        if "REMOVE_OUTLIERS_PARAMS" in values:
            spec = values["REMOVE_OUTLIERS_PARAMS"]
            pct, factor, low, high = map(float, spec.split())
            if pct > 100 or factor <= 0 or low > high:
                raise ValidationError("粗差剔除参数需要 0–100 的百分位、正倍数和有序上下限")
            # ASP 该参数需要四个数字合并为同一个 argv 成员。
            args.extend(["--remove-outliers-params", spec])
        prefix = values["OUTPUT"]
        expected = [prefix + "-" + Path(item).stem + ".adjust" for item in images]
        return args + [*images, "-o", prefix], expected
    raise ValidationError("未知的 ASP 摄影测量命令")
