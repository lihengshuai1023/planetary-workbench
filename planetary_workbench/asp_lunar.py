"""月球影像的特征点、相关质量和光照地形工具。"""
from pathlib import Path

from .asp_schema import command, flags, inp, opt, out
from .domain import ValidationError

_IMAGES = (".tif",".tiff",".cub")
_TIFF = (".tif",".tiff")
_THREADS = opt("THREADS","--threads","integer","单进程使用的线程数",preset="2",minimum=1,maximum=128,group="计算资源")

COMMANDS = {
    "ipfind": command("特征点提取", "逐幅检测兴趣点并计算描述子，为影像配准和匹配提供 .vwip 文件。", [
        inp("IMAGES","选择要提取特征的影像，按顺序产生独立结果",suffixes=_IMAGES,multiple=True),
        opt("METHOD","","string","检测器及相配的描述子",preset="SIFT",
            options={"SIFT":"尺度不变特征变换","ORB":"二进制描述子","OBALoG":"使用 sgrad 梯度描述子"}),
        opt("IP_PER_IMAGE","--ip-per-image","integer","每幅影像最多保留的特征点数",minimum=1),
        opt("IP_PER_TILE","--ip-per-tile","integer","每个瓦片的点数上限",minimum=1,default="250"),
        opt("GAIN","--gain","double","检测增益，过大可能增加噪点",minimum=0,default="1"),
        opt("NODATA_RADIUS","--nodata-radius","integer","距影像边界或无数据区的排除半径，单位像素",minimum=0,default="1"),
        opt("PER_TILE_NORMALIZE","--per-tile-normalize","boolean","对每块影像分别进行亮度归一化"),
        opt("DEBUG_IMAGE","--debug-image","string","额外输出带点位标记的图像",options={"0":"关闭","1":"低分辨率","2":"完整分辨率"}),
        _THREADS,
    ], category="特征匹配", description="输出沿用工作副本编号，可在命令预览中核对原始文件顺序。只提取单幅特征，不在不同影像间建立同名点。",
       examples=["ipfind input-001.tif --interest-operator sift --descriptor-generator sift --ip-per-image 3000"]),
    "ipmatch": command("特征点匹配", "读取同一任务 ipfind 提取的特征，按影像对计算二进制同名点文件。", [
        inp("IMAGES","选择同一次提取中的两幅或多幅影像",multiple=True,suffixes=_IMAGES,min_items=2,max_items=12),
        opt("FEATURES","","string","选择含有这些影像的 ipfind 记录",mode="run",group="输入与输出",
            required=True,empty_note="请先用 ipfind 提取特征点",placeholder="选择特征点记录"),
        out("OUTPUT","匹配结果前缀，按工作副本编号为各像对命名",prefix=True,flag="--output-prefix",placeholder="points"),
        opt("MATCHER_THRESHOLD","--matcher-threshold","double","近邻比值阈值，降低阈值以严格筛选",minimum=0,maximum=1,default="0.8"),
        opt("RANSAC_CONSTRAINT","--ransac-constraint","string","几何一致性模型",options=["similarity","homography","fundamental","none"]),
        opt("INLIER_THRESHOLD","--inlier-threshold","double","内点阈值，单位像素",minimum=0,default="30"),
        opt("RANSAC_ITERATIONS","--ransac-iterations","integer","稳健估计迭代次数",minimum=1,default="1000"),
        _THREADS,
    ], category="特征匹配",description="按影像 ID 自动匹配先前作业的特征文件，ORB 使用汉明距离，其余使用 L2 距离。运行前检查每幅源影像和特征文件。"),
    "corr_eval": command("视差相关质量", "根据左右影像和对应的双分量视差，生成局部相关质量栅格。", [
        inp("LEFT","参与匹配的左影像",suffixes=_TIFF),
        inp("RIGHT","与左影像处于同一匹配空间的右影像",suffixes=_TIFF),
        inp("DISPARITY","与影像对应的 ASP 视差，如匹配输出的 -F.tif",suffixes=_TIFF),
        out("OUTPUT","质量栅格前缀，结果追加 -ncc.tif 或 -stddev.tif",prefix=True,placeholder="quality"),
        opt("METRIC","--metric","string","质量评价指标",options={"ncc":"归一化互相关","stddev":"标准差"},default="ncc"),
        opt("KERNEL_SIZE","--kernel-size","integers","相关窗口宽、高，取正奇数",count=2,odd=True,minimum=1,default="21 21"),
        opt("SAMPLE_RATE","--sample-rate","integer","采样间隔，单位像素",minimum=1,default="1"),
        opt("ROUND_TO_INT","--round-to-int","boolean","将视差取整，跳过亚像素插值"),
        _THREADS,
    ], category="立体重建", examples=["corr_eval left.tif right.tif pair-F.tif quality --metric ncc"]),
    "lronacjitreg": command("NAC 逐行配准", "估算同次观测中左右 NAC 影像重叠带的逐行位移，输出文本记录。", [
        inp("LEFT","NAC 左影像",suffixes=_IMAGES),
        inp("RIGHT","同一观测的 NAC 右影像",suffixes=_IMAGES),
        out("OUTPUT","逐行位移记录",flag="--output-log",suffixes=(".txt",),placeholder="jitter.txt"),
        opt("CROP_WIDTH","--crop-width","integer","参与搜索的重叠带宽度，单位像素",minimum=1,default="200"),
        opt("LOG","--log","double","高斯拉普拉斯滤波尺度，0 关闭",minimum=0,default="1.4"),
        opt("KERNEL","--kernel","integers","匹配窗口宽、高，单位像素",minimum=1,odd=True,count=2,default="15 15"),
        opt("LRTHRESH","--lrthresh","double","左右一致性阈值",minimum=0,default="2"),
        opt("CORRELATOR_TYPE","--correlator-type","string","匹配代价",options={"0":"绝对差","1":"平方差","2":"归一化互相关"}),
        _THREADS,
    ], category="影像配准",
       reason="此工具需要在系统 /tmp 写入临时影像，无法将缓存限定在独立作业目录，当前只供查阅。",
       examples=["lronacjitreg left.cub right.cub --output-log jitter.txt --crop-width 200"]),
    "sfs": command("光照恢复地形", "通过相机、光照和反射模型对已有 DEM 进行形状从明暗恢复（SfS）细化。", [
        inp("IMAGES","一幅或多幅带相机表和太阳位置的定标 CUB",multiple=True,suffixes=(".cub",)),
        inp("DEM","与影像配准且不含空值的起始地形。请先选取连续有效区域，必要时使用 dem_mosaic 补洞",suffixes=_TIFF,flag="-i"),
        out("OUTPUT","输出前缀，最终地形为 <前缀>-DEM-final.tif",prefix=True,flag="-o",placeholder="refined"),
        opt("MAX_ITERATIONS","--max-iterations","integer","最大迭代次数",minimum=1,preset="5"),
        opt("REFLECTANCE_TYPE","--reflectance-type","string","表面反射模型",preset="1",
            options={"0":"朗伯","1":"月球朗伯","2":"Hapke","3":"扩展月球朗伯","4":"Charon"}),
        opt("SMOOTHNESS_WEIGHT","--smoothness-weight","double","平滑权重，增大可减少噪声，也会损失细节",minimum=0,default="0.04"),
        opt("INITIAL_DEM_CONSTRAINT_WEIGHT","--initial-dem-constraint-weight","double","约束细化结果接近原地形的权重",minimum=0,default="0"),
        opt("SHADOW_THRESHOLD","--shadow-threshold","double","低于此亮度的像元按阴影处理，按输入辐射单位设置"),
        opt("MODEL_SHADOWS","--model-shadows","boolean","根据地形计算太阳光遮蔽"),
        opt("FLOAT_ALBEDO","--float-albedo","boolean","联合估计地表反照率"),
        opt("FLOAT_EXPOSURE","--float-exposure","boolean","联合估计曝光"),
        opt("APPROX_CAMERA","--use-approx-camera-models","boolean","使用近似相机模型加速"),
        opt("CROP_INPUT_IMAGES","--crop-input-images","boolean","按 DEM 覆盖范围裁剪工作影像"),
        _THREADS,
    ], category="地形处理", description="先检查影像与地形的相对定位。弱纹理、阴影和反照率变化可能引入伪地形，需要用独立数据评估。",
       examples=["sfs -t isis -i terrain.tif left.cub right.cub -o refined --max-iterations 5"]),
}


def compile_args(name, values):
    args = flags(COMMANDS[name],values)
    if name=="ipfind":
        if "IP_PER_IMAGE" in values and "IP_PER_TILE" in values:
            raise ValidationError("每幅和每块特征点数量只能设置一项")
        method = values["METHOD"]
        detector, descriptor = ("OBALoG","sgrad") if method=="OBALoG" else (method.lower(),method.lower())
        args.extend(["--interest-operator",detector,"--descriptor-generator",descriptor,*values["IMAGES"]])
        return args, [Path(v).stem+".vwip" for v in values["IMAGES"]]
    target = values["OUTPUT"]
    if name=="ipmatch":
        images = values["IMAGES"]
        pairs = [target+"-"+Path(a).stem+"__"+Path(b).stem+".match" for i,a in enumerate(images) for b in images[i+1:]]
        return [*images,*args],pairs
    if name=="sfs":
        if values.get("FLOAT_EXPOSURE")=="true" and len(values["IMAGES"])<2:
            raise ValidationError("联合估计曝光需要多幅影像")
        return ["-t","isis",*args,*values["IMAGES"]],[target+"-DEM-final.tif"]
    if name=="corr_eval":
        return [values["LEFT"],values["RIGHT"],values["DISPARITY"],target,*args],[target+"-"+values.get("METRIC","ncc")+".tif"]
    raise ValidationError("未知的月球影像命令")
