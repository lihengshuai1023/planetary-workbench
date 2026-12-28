"""读取 ISIS 应用 XML，按命令名分发 ISIS 与 ASP 的详情及参数校验。此模块不启动任何进程。"""

import io
import math
import os
import re
import stat
from copy import deepcopy
from functools import lru_cache
from pathlib import Path
from xml.etree import ElementTree as ET

from .domain import ValidationError


# 同时作为已审查的命令名称集合。环境新增的其他 XML 可查阅，不能直接执行。
_TITLES = dict(line.split(" ", 1) for line in """
algebra 影像之间的代数运算
amica2isis 导入隼鸟一号 AMICA 影像
amicacal 隼鸟一号 AMICA 辐射定标
apollo2isis 导入阿波罗影像
apollocal 阿波罗影像辐射定标
apollofindrx 查找阿波罗相机框标
apollopaninit 初始化阿波罗全景相机
apollopanstitcher 拼接阿波罗全景扫描片
apolloremrx 去除阿波罗框标
apollowarp 阿波罗影像几何校正
appjit 按行列抖动量修正相机指向
ascii2isis 从 ASCII 文本导入像元
automos 自动镶嵌投影影像
autoregtemplate 生成自动配准模板
autoseed 按影像重叠区布设控制点
bandnorm 波段归一化
bandtrim 将任一波段的空值同步到所有波段
barscale 绘制比例尺
bit2bit 位深转换
blend 融合重叠影像
blobdump 导出立方体中的二进制对象
butterworth 巴特沃斯频域滤波
cam2cam 在两个相机模型之间重采样
cam2map 按相机模型投影到地图
camcoeffs 计算相机附加内核变换系数
camdev 生成照明与观测几何波段
caminfo 查看相机模型和影像几何
campt 查询像点、地面坐标与观测几何
camrange 计算相机影像经纬范围
camstats 统计相机几何与分辨率
camtest 检测相机模型定位精度
camtrim 按经纬度裁剪相机影像
cathist 查看立方体处理历史
catlab 查看立方体标签
catoriglab 查看原始归档标签
center 计算单波段影像质心
chan1m32isis 导入月船一号 M³ 光谱影像
circle 按圆形区域裁剪影像
ciss2isis 导入卡西尼 ISS 影像
cisscal 卡西尼 ISS 辐射定标
ckwriter 导出相机指向 CK 内核
clem2isis 导入克莱门汀影像
clemhirescal 克莱门汀高分相机定标
clemnircal 克莱门汀近红外定标
clemnirclean 清理克莱门汀近红外影像
clemnirnoise 去除克莱门汀近红外噪声
clemuvviscal 克莱门汀紫外可见光定标
cnet2dem 从控制网生成数字高程模型
cnet2mat 导出 ISIS 2 匹配点
cnetadd 向控制网添加影像
cnetbin2pvl 二进制控制网转 PVL
cnetcheck 检查控制网完整性
cnetcombinept 按公共控制点合并控制网
cnetdiff 比较控制网差异
cnetedit 按条件编辑控制网
cneteditor 交互式控制网编辑器
cnetextract 提取部分控制网
cnethist 统计控制网直方图
cnetmerge 合并多个控制网
cnetnewradii 更新控制点半径
cnetpvl2bin PVL 控制网转二进制
cnetref 选择控制点参考影像
cnetsplit 拆分控制网
cnetstats 控制网统计
cnettable 导出控制网表格
cnetthinner 按空间分布稀疏控制点
cnetwinnow 按残差筛查异常量测
copylabel 复制影像标签
coreg 双景亚像素配准
cosi 简单光度模型校正
crism2isis 导入 CRISM 影像
crop 按起始行列和采样间隔裁剪
cropspecial 按特殊像元裁剪影像
csminit 初始化社区传感器模型
csspckgen 生成卡西尼行星常数内核索引
csv2table 导入 CSV 表格
ctxcal 火星 CTX 辐射定标
ctxevenodd 校正 CTX 奇偶列差异
cubeatt 调整立方体存储属性
cubeavg 逐像元计算各波段均值
cubediff 比较立方体像元差异
cubefunc 应用单影像数学函数
cubeit 合并影像波段
cubenorm 按行或列归一化亮度
dawnfc2isis 导入黎明号分幅相机影像
dawnvir2isis 导入黎明号 VIR 光谱影像
ddd2isis 导入 DDD 影像
decorstretch 去相关拉伸
deltack 修正单景相机指向
dempack 生成 DEM 安装包描述
demprep 准备用作形状模型的 DEM
deriv 计算影像导数
desmear 消除帧转移拖影
desmile 校正光谱弯曲
divfilter 除法滤波
dsk2isis 转换 NAIF DSK 形状模型
dstripe 去除条带噪声
editlab 编辑影像标签和关键字
eis2isis 导入木卫二快船 EIS 影像
eisstitch 拼接 EIS 影像
enlarge 放大影像
equalizer 多景亮度均衡
errors 提取会话日志中的错误
explode 拆分多波段影像
fakecube 生成相机几何测试影像
fft 快速傅里叶变换
fillgap 插值填补缺失像元
findfeatures 特征匹配与控制网生成
findgaps 查找影像数据缺口
findimageoverlaps 查找影像重叠区域
findrx 查找相机框标
fits2isis 导入 FITS 影像
flip 上下翻转影像
footprintinit 生成影像足迹并写入立方体
footprintmerge 合并多景影像足迹
fplanemap 计算控制点焦平面坐标
framestitch 拼接推帧相机奇偶帧
fx 按表达式执行多影像运算
gauss 高斯滤波
gaussstretch 高斯拉伸
getkey 查询标签关键字
getsn 查询影像序列号
gllnims2isis 导入伽利略 NIMS 影像
gllssi2isis 导入伽利略 SSI 影像
gllssical 伽利略 SSI 辐射定标
gradient 梯度计算
greyscale 生成灰阶影像
grid 叠加坐标网格
handmos 按指定位置镶嵌影像
hi2isis 导入火星 HiRISE 影像
hical HiRISE 辐射定标
hicalbeta HiRISE 试验定标
hicalproc HiRISE 通道影像定标流程
hiccdstitch 拼接 HiRISE CCD
hicolormos 镶嵌 HiRISE 彩色影像
hicrop 裁剪 HiRISE 影像
hicubeit 合并 HiRISE 波段
hicubenorm HiRISE 亮度归一化
hideal2pds 导出 HiRISE 理想相机 PDS 产品
hidestripe 去除 HiRISE 条带
hidtmgen 生成 HiRISE 地形产品
hiequal 平衡 HiRISE 影像亮度
hifringe 统计 HiRISE 通道边缘像元
hifurrows 标记 HiRISE 沟纹像元
highpass 高通滤波
higlob 合并 HiRISE 像元和附属数据
hijitreg 配准估计 HiRISE 抖动
hijitter 校正 HiRISE 抖动
himos 镶嵌 HiRISE 影像
hinoise 清理 HiRISE 影像噪声
hirdr2isis 导入 HiRISE RDR 产品
hirdrgen 导出 HiRISE RDR 产品
hisharpen 锐化 HiRISE 影像
hist 计算像元直方图
histat HiRISE 像元与附属数据统计
histeq 直方图均衡
histitch 合并 HiRISE 双通道
histmatch 直方图匹配
hrsc2isis 导入火星 HRSC 影像
hsv2rgb HSV 转 RGB
hyb1pds4gen 生成隼鸟一号 PDS4 产品
hyb2onc2isis 导入隼鸟二号 ONC 影像
hyb2onccal 隼鸟二号 ONC 辐射定标
ifft 傅里叶逆变换
interestcube 生成特征响应影像
ipce 交互式摄影测量控制环境
isis2ascii 导出 ASCII 像元文本
isis2fits 导出 FITS 影像
isis2gml 导出 GML 数据
isis2pds 导出 PDS3 或 PDS4 产品
isis2raw 导出原始二进制像元
isis2std 导出 PNG、TIFF、JPEG 等图像
isiscomplete 生成命令行补全信息
isisdataeval 检查 ISISDATA 数据目录
isisexport 按模板导出归档产品
isisimport 按模板导入外部归档产品
isisminer 按策略批量处理数据源
isisui 生成 ISIS 应用命令行
jigsaw 控制网光束法平差
jitterfit 估计滚动快门相机抖动
junocam2isis 导入朱诺 JunoCam 影像
kaguyami2isis 导入辉夜号 MI 多光谱影像
kaguyasp2ascii 导出辉夜号 SP 文本数据
kaguyasp2isis 导入辉夜号 SP 光谱数据
kaguyatc2isis 导入辉夜号地形相机影像
kerneldbgen 生成 SPICE 内核数据库
kernfilter 按自定义卷积核滤波
kuwahara 保边平滑滤波
leisa2isis 导入 LEISA 光谱影像
lineeq 按行均值均衡亮度
lo2isis 导入月球轨道器影像
lopdsgen 导出月球轨道器 PDS 产品
lorri2isis 导入 LORRI 影像
lowpass 低通平滑滤波
lrolola2isis 导入月球 LOLA 激光测高数据
lromakeflat 生成平场影像
lronac2isis 导入 LROC NAC 原始影像
lronac2pds 导出 LROC NAC 归档产品
lronaccal LROC NAC 辐射定标
lronacecho 校正 LROC NAC 回波
lronacpho LROC NAC 光度校正
lrowac2isis 导入 LROC WAC 影像
lrowac2pds 导出 LROC WAC 产品
lrowaccal LROC WAC 辐射定标
lrowacpho LROC WAC 光度校正
lrowacphomap LROC WAC 多波段 Hapke 校正
m3loc2net 按月船 M³ 定位文件建立控制网
makecube 创建指定尺寸的立方体
makeflat 生成平场校正影像
map2cam 按相机模型反投影地图影像
map2map 转换已有地图投影
mapgrid 生成 GML 经纬网格
maplab 写入地图投影标签
mapmos 按地图坐标镶嵌影像
mappt 查询投影坐标与像点
mapsize 计算地图大小或比例尺
maptemplate 创建地图投影模板
maptrim 按地理范围裁剪投影影像
mar102isis 导入水手十号影像
mar10cal 水手十号影像定标
mar10clean 清理水手十号影像
mar10nonoise 去除水手十号噪声
mar10restore 恢复水手十号影像
marci2isis 导入火星 MARCI 影像
marcical 火星 MARCI 辐射定标
marciflip 翻转 MARCI 影像
mask 按阈值或掩膜保留像元
mat2cnet 匹配点转控制网
mdis2isis 导入信使号 MDIS 影像
mdis2pds 导出 MDIS 产品
mdiscal MDIS 辐射定标
mdisddr 生成 MDIS 派生数据记录
mdisedrinfo 读取 MDIS EDR 信息
mdisproc MDIS 导入与定标
median 中值滤波
mer2isis 导入火星探测车影像
messckgen 生成信使号指向内核
messspkgen 生成信使号轨道内核
mical 火星探测车显微相机定标
mimap2isis 导入辉夜号 MI 投影影像
minmax 最小值或最大值滤波
mirror 左右镜像
moc2isis 导入火星 MOC 影像
moccal 火星 MOC 辐射定标
mocevenodd 校正 MOC 奇偶列
mocgap 处理 MOC 数据缺口
mocnoise50 清除 MOC 周期噪声
mocproc MOC 导入、定标与投影
mocuncompress 解压 MOC 原始产品
mode 众数滤波
mosrange 计算多景镶嵌范围
mrf2isis 导入月球 MiniRF 产品
mrf2pds 导出 MiniRF 产品
mroctx2isis 导入火星 CTX 影像
msi2isis 导入近地小行星 MSI 影像
mvic2isis 导入新视野号 MVIC 影像
mvstats 多元统计分析
nirs2isis 导入隼鸟号近红外光谱影像
nocam2map 利用经纬度波段投影影像
noisefilter 自适应噪声滤波
noproj 将相机影像重采样到理想相机
noseam 多景无缝镶嵌
ocams2isis 导入 OSIRIS-REx 相机影像
outline 提取连通区域轮廓
overlapstats 统计影像重叠区
pad 填充影像边界
pca 主成分分析
pds2hideal 导入 HiRISE 理想相机产品
pds2isis 通用 PDS 影像导入
percent 按百分位查询像元值
phocube 生成照明与观测几何影像
phoempglobal 多相位角经验光度拟合
phoemplocal 单点经验光度拟合
phohillier Hillier 多波段光度校正
photemplate 生成光度校正模板
photomet 按光度模型校正
photrim 按照明与观测角度裁剪
pixel2map 正向逐像元地图投影
pointreg 控制点影像配准
poly 影像多项式运算
prtloganalyzer 分析 ISIS 运行日志效率
pvldiff 比较 PVL 标签
qmos 交互查看影像足迹
qnet 交互编辑控制网
qtie 交互修正单景指向
qview 交互查看和分析影像
ratio 计算像元比值
raw2isis 导入原始二进制影像
reduce 缩小影像并重采样
remrx 去除相机框标
rgb2hsv RGB 转 HSV
ringsautomos 自动镶嵌行星环影像
ringscam2map 行星环相机影像投影
ringsmappt 查询行星环地图坐标
ringspt 查询行星环相机坐标
rolo2isis 导入月球观测计划影像
rososiris2isis 导入罗塞塔 OSIRIS 影像
rosvirtis2isis 导入罗塞塔 VIRTIS 影像
rotate 旋转影像
seedgrid 按经纬度网格建立控制网
segment 按行分段输出影像
shade 生成地形晕渲影像
shadow 含投影阴影的地形晕渲
shadowcam2isis 导入 ShadowCam 原始影像
shadowcamcal ShadowCam 辐射定标
shadowtau 按阴影量测估算光学厚度
sharpen 影像锐化
sigmastretch 按标准差拉伸
skymap 星空影像投影
skypt 查询星空坐标
skyrange 计算星空坐标范围
slither 逐行列位移校正
slpmap 计算坡度、坡向或坡度百分比
smtk 双景立体匹配生成 DEM
socetframesettings 导出 SOCET 分幅相机参数
socetlinescankeywords 导出 SOCET 线阵相机参数
specadd 从参考影像复制特殊像元
specdivfilter 光谱除法滤波
spechighpass 光谱高通滤波
speclowpass 光谱低通滤波
specpix 按指定范围替换特殊像元
spicefit 拟合相机指向多项式
spiceinit 为相机影像初始化 SPICE
spiceserver 启动 SPICE 服务
spkwriter 导出航天器轨道 SPK 内核
stats 统计像元值和特殊像元数量
std2isis 导入标准图像文件
stretch 按输入输出值对拉伸
sumspice 按 SUM 文件更新影像几何
svfilter 方差或标准差滤波
table2cube 将表格转换为立方体
tabledump 导出立方体附属表格
tagcams2isis 导入 TAGCAMS 影像
tgocassis2isis 导入 TGO CaSSIS 影像
tgocassismos 镶嵌 TGO CaSSIS 影像
tgocassisrdrgen 导出 CaSSIS RDR 产品
tgocassisstitch 拼接 CaSSIS 影像
tgocassisunstitch 拆分 CaSSIS 影像
thm2isis 导入火星 THEMIS 影像
thmbasemap1 生成 THEMIS 底图
thmdriftcor 校正 THEMIS 热漂移
thmnoseam 平滑 THEMIS 帧间过渡
thmproc THEMIS 处理流程
thmvisflat THEMIS 可见光平场校正
thmvistrim 裁剪 THEMIS 可见光影像
tonematch 匹配两景单波段色调
trackextract 提取镶嵌影像跟踪波段
translate 平移影像
trim 裁剪影像边缘
trimfilter 依据邻域裁除无效像元
uncrop 将裁剪影像放回原位置
vdcomp 解压旅行者与海盗号 PDS 数据
vicar2isis 导入 VICAR 影像
vik2isis 导入海盗号影像
vikcal 海盗号影像定标
vikclean 清理海盗号影像
vikfixtrx 修复海盗号无效扫描线
viknobutter 海盗号影像最终去噪
viknonoodle 去除海盗号周期噪声
viknopepper 去除海盗号椒噪声
viknosalt 去除海盗号盐噪声
vims2isis 导入卡西尼 VIMS 影像
vimscal VIMS 光谱影像定标
voy2isis 导入旅行者影像
voycal 旅行者影像定标
voyramp 校正旅行者木卫一辐照效应
warp 按控制网变形校正
""".strip().splitlines())

_CATEGORIES = {
    "Control Networks": "控制网与平差", "Import and Export": "导入与导出", "Utility": "辅助工具",
    "Cameras": "相机与几何", "Math and Statistics": "数学与统计", "Filters": "滤波与增强",
    "Radiometric and Photometric Correction": "辐射与光度校正", "Map Projection": "地图投影",
    "Geometry": "几何校正", "System": "系统工具", "Trim and Mask": "裁剪与掩膜",
    "Mosaicking": "影像镶嵌", "Registration and Pattern Matching": "配准与匹配",
    "Display": "交互显示", "Scripting": "脚本工具", "Fourier Domain": "频域处理",
    "SOCET Set Translation": "SOCET 格式转换", "Calibrate": "定标", "Topography": "地形分析",
}
_COMMON = {
    "lronac2isis": ("月球 · LROC NAC", "从 NAC 原始 IMG 读取观测数据，转换为 ISIS 立方体，供后续定标。"),
    "lronaccal": ("月球 · LROC NAC", "对导入的 NAC 影像执行暗电流、非线性、平场及辐射校正，可选择辐亮度或 I/F。"),
    "lronacecho": ("月球 · LROC NAC", "修正 NAC 影像的回波效应。工作台的原始产品流程在辐射定标后执行此步。"),
    "shadowcam2isis": ("月球 · ShadowCam", "将 ShadowCam 原始产品转换为 ISIS 立方体，准备辐射定标。"),
    "shadowcamcal": ("月球 · ShadowCam", "对已导入的 ShadowCam 影像进行偏置、增益、暗电流、平场及辐射校正。"),
    "pds2isis": ("导入与导出", "把兼容的 PDS 影像转换为 ISIS 立方体，可将指定像元区间标记为空值或饱和。"),
    "editlab": ("标签与元数据", "在工作副本中增加、修改或删除标签组和关键字。工作台的 CDR 处理流程会自动写入仪器标签。"),
    "spiceinit": ("相机与几何", "根据影像标签在本地查找 SPICE 内核，更新工作副本的相机几何。缺少内核时请先在影像处理页补充。"),
    "campt": ("相机与几何", "查询样本列、行对应的地面经纬度与观测角度，或按地面坐标反查像点。行列从 1 开始。"),
    "cam2map": ("地图投影", "按相机模型和地图参数重采样影像。请先完成相机初始化，并确认目标投影与分辨率。"),
    "crop": ("裁剪与掩膜", "按像元窗口提取影像子区。起始行列从 1 开始，可独立设置列数、行数和采样步长。"),
    "stats": ("数学与统计", "统计各波段有效像元的最值、均值、标准差和特殊像元数量。留空输出文件时查看运行日志。"),
    "jigsaw": ("控制网与平差", "利用量测控制网联合平差相机指向、位置和地面控制点，输出调整后的控制网和残差报告。"),
    "automos": ("影像镶嵌", "将已使用相同投影和分辨率的多幅地图影像按重叠优先级拼接。"),
    "map2map": ("地图投影", "在两套地图坐标系之间转换已投影立方体并重采样像元。"),
    "isis2std": ("导入与导出", "导出单波段或组合波段的标准图像，可选择格式、位深和亮度拉伸。"),
    "fx": ("数学与统计", "使用方程对一个或多个立方体逐像元运算。表达式中的 f1、f2 等对应输入影像。"),
    "makecube": ("辅助工具", "指定列数、行数、波段数和初始像元值，创建一幅新的 ISIS 立方体，可用于测试处理参数。"),
    "lowpass": ("滤波与增强", "在局部窗口内按邻域统计量平滑像元，窗口行列数均需为奇数。"),
    "highpass": ("滤波与增强", "提取影像中的局部亮度变化，突出边缘和细小结构。"),
    "algebra": ("数学与统计", "按运算符组合两幅影像，可调整缩放和偏移系数。选择一元运算时只需第一幅影像。"),
    "cubeit": ("辅助工具", "依照输入列表的顺序将各影像波段合并为一个多波段立方体。"),
    "hist": ("数学与统计", "统计影像灰度的频率分布，可调整统计范围和分组数。"),
}

_GROUPS = {
    "Files": "文件", "Input Files": "输入文件", "Output Files": "输出文件", "Options": "选项",
    "Special Pixels": "特殊像元", "Photometry": "光度", "Parameters": "参数", "Settings": "设置",
    "Position": "位置", "Stretch Options": "拉伸选项", "Output Map Ground Range": "输出地图范围",
    "Photometric Model": "光度模型", "Output": "输出", "Output Settings": "输出设置",
    "Output Options": "输出选项", "Boxcar Size": "窗口尺寸", "Band Priority": "波段优先级",
    "Boxcar Settings": "窗口设置", "Ground Range": "地面范围",
}
_HINTS = {
    "FROM": "输入文件", "FROM2": "第二个输入文件", "TO": "输出文件", "FROMLIST": "输入影像列表",
    "CNET": "输入控制网", "ONET": "输出控制网", "INTERP": "插值方法", "APPEND": "追加写入",
    "MINLAT": "最小纬度", "MAXLAT": "最大纬度", "MINLON": "最小经度", "MAXLON": "最大经度",
    "LATITUDE": "纬度", "LONGITUDE": "经度", "UNITS": "单位", "FORMAT": "文件格式",
    "MAP": "地图投影文件", "PIXRES": "分辨率来源", "RESOLUTION": "输出分辨率",
    "SAMPLES": "列数", "LINES": "行数", "BANDS": "波段数", "MATCH": "参考影像",
    "SETNULLRANGE": "设置空值区间", "NULLMIN": "空值区间下限", "NULLMAX": "空值区间上限",
    "MASKED": "校正遮光像元", "MASKEDFILE": "遮光像元校正文件", "DARK": "暗电流校正",
    "DARKFILETYPE": "暗场文件选择方式", "DARKFILE": "自定义暗场文件",
    "NONLINEARITY": "非线性校正", "OFFSETFILE": "偏移系数文件", "NONLINEARITYFILE": "非线性系数文件",
    "FLATFIELD": "平场校正", "FLATFIELDFILE": "平场校正文件", "RADIOMETRIC": "辐射定标",
    "RADIOMETRICTYPE": "辐射定标类型", "RADIOMETRICFILE": "辐射定标系数文件",
    "SMOOTHINGROWS": "用于平滑的行数", "WRITEOUTSTEPS": "输出中间步骤",
    "BIASPIXELREMOVAL": "移除偏置像元", "BIASAVGSUBTRACTION": "减去偏置统计值",
    "BIASAVGTYPE": "偏置统计方法", "GAINCORRECTION": "增益校正", "GAINFACTORS": "增益系数文件",
    "DARKSUBTRACTION": "减去暗电流", "SLOPECOEFF": "暗电流斜率系数", "INTERCEPTCOEFF": "暗电流截距系数",
    "FLATFIELDCORRECTION": "平场校正", "FLATCOEFF": "平场系数文件", "RADIANCECORRECTION": "辐亮度校正",
    "RADCOEFF": "辐亮度系数文件", "KEEPSPECIALPIXELS": "保留特殊像元",
    "CKSMITHED": "使用精修指向", "CKRECON": "使用重建指向", "CKPREDICTED": "使用预测指向",
    "CKNADIR": "允许星下点指向", "SPKSMITHED": "使用精修轨道", "SPKRECON": "使用重建轨道",
    "SPKPREDICTED": "使用预测轨道", "STARTPAD": "起始时间前扩量", "ENDPAD": "结束时间后扩量",
    "USECOORDLIST": "读取坐标列表", "COORDLIST": "坐标列表文件", "COORDTYPE": "坐标类型",
    "VALIDMIN": "有效像元下限", "VALIDMAX": "有效像元上限", "SINC": "列采样间隔", "LINC": "行采样间隔",
    "NSAMPLES": "输出列数", "NLINES": "输出行数", "EQUATION": "逐像元运算表达式",
}
_SPECIFIC_HINTS = {
    "crop": {"SAMPLE": "起始列，从 1 开始", "LINE": "起始行，从 1 开始", "PROPSPICE": "保留 SPICE 信息"},
    "campt": {"SAMPLE": "像元列号", "LINE": "像元行号", "TYPE": "输入坐标类型",
              "ALLOWOUTSIDE": "允许超出影像边界", "ALLOWERROR": "允许单点计算失败"},
    "spiceinit": {"ATTACH": "将几何数据表写入影像副本", "MODEL": "自定义形状模型", "SHAPE": "形状模型来源",
                  "CK": "相机指向内核", "SPK": "航天器轨道内核", "WEB": "通过网络初始化"},
    "makecube": {"VALUE": "初始像元值", "PIXELS": "初始像元类型"},
    "editlab": {"OPTIONS": "编辑操作", "KEYWORD": "关键字", "VALUE": "关键字值", "GRPNAME": "标签组名称"},
    "lronacecho": {"DELTA": "回波校正系数"},
}
_READ_ONLY = {}
for _names, _why in [
    ("qnet qview qmos qtie ipce cneteditor", "需要独立图形窗口，请在 ISIS 桌面环境打开该工具。"),
    ("spiceserver isiscomplete isisui isisminer isisdataeval kerneldbgen csspckgen dempack "
     "messckgen messspkgen", "系统、服务或脚本工具仅供查阅，命令库不启动外部服务或脚本。"),
    ("cnet2dem cnet2mat cnetadd cnetcombinept cnetdiff cnetedit cnetextract "
     "cnethist cnetmerge cnetnewradii cnetref cnetsplit cnetstats cnettable cnetthinner "
     "cnetwinnow fplanemap jigsaw mat2cnet pointreg slither warp", "需要控制网或量测文件。当前命令库只接收任务影像，双景平差可使用影像处理页。"),
    ("autoseed appjit csv2table dsk2isis jitterfit kernfilter m3loc2net lrolola2isis overlapstats "
     "pvldiff prtloganalyzer sumspice lrowacpho phohillier interestcube errors", "需要专门的辅助文件，当前命令库只接收任务影像。"),
    ("mocuncompress vdcomp camcoeffs", "该程序使用专用调用方式，不能通过通用参数表单启动。"),
    ("csminit isisimport isisexport findfeatures apollopanstitcher hidtmgen mdisddr thmbasemap1 "
     "socetframesettings socetlinescankeywords", "依赖外部模板、插件或专用目录，命令库不接受自定义执行路径。"),
]:
    _READ_ONLY.update(dict.fromkeys(_names.split(), _why))

_NAME = re.compile(r"[a-z][a-z0-9_]{0,63}")
_KEY = re.compile(r"[A-Z][A-Z0-9_]{0,63}")
_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}")
_OUTPUT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?")
_TYPES = {"integer", "double", "boolean", "combo", "string", "filename", "cube"}
_BOOL = {"true": "true", "false": "false", "yes": "true", "no": "false", "1": "true", "0": "false"}
_RELATIONS = {"lessThan": "<", "lessThanOrEqual": "<=", "greaterThan": ">", "greaterThanOrEqual": ">="}
_LISTS = {"FROMLIST", "FILELIST", "CUBELIST", "HOLDLIST", "HELDLIST", "ADDLIST"}
_LOCKED = {"WEB", "URL", "PORT", "SERVER", "HOST", "COMMAND", "SCRIPT", "EXECUTABLE", "PLUGINNAME",
           "DIRECTORY", "DATADIR", "OUTPUTDIR", "OPATH", "TOPATH", "FILE_PREFIX", "FILE_BASE",
           "WORKDIR", "PROJSTRING", "USEPROJ", "PREFERENCES", "ISISDATA", "SHAPEMODELPATH"}
_MAX_XML = 1024 * 1024

# 只为已核对过的 ISIS 接口开放非影像输入。控制网文件始终通过工作副本传入。
_NET_BIN = [".net", ".bin"]
_NET_TEXT = [".pvl", ".cnet"]
_CONTROL = {
    "cnetpvl2bin": ("FROM", _NET_TEXT, _NET_BIN),
    "cnetbin2pvl": ("FROM", _NET_BIN, _NET_TEXT),
    "cnetcheck": ("CNET", _NET_BIN, None),
}
_KERNELS = {
    "CK": [".bc"], "SPK": [".bsp"], "LS": [".tls"], "PCK": [".tpc", ".bpc"],
    "TSPK": [".bsp"], "IK": [".ti"], "SCLK": [".tsc"], "FK": [".tf"], "IAK": [".ti"],
}


def _adapt_native(name, params):
    fields = {p["name"]: p for p in params}

    def matches(key, kind, mode):
        p = fields.get(key)
        return p and (p["type"], p["mode"]) == (kind, mode)

    for p in params:
        if p["type"] == "cube" and p["mode"] == "output":
            options = ["+Tile"]
            if p["pixel_type"].lower() in ("", "real"):
                options.extend(["+Real", "+Real+Tile"])
            p["cube_attributes"] = options
            p["description"] += " 文件名后可追加 " + " 或 ".join(options) + "。下游引用 .cub 文件名。"
    if name == "editlab" and matches("VALUE", "string", "value"):
        fields["VALUE"]["signed_number"] = True
    if name == "spiceinit":
        if matches("WEB", "boolean", "value") and fields["WEB"]["default"] == "false":
            fields["WEB"]["offline_only"] = True
        for key, extensions in _KERNELS.items():
            if matches(key, "filename", "input"):
                fields[key].update(mode="file", suffixes=extensions, persistent=True,
                                   brief=fields[key]["brief"] + "（可指定本机 " + " / ".join(extensions) + "）")
        if matches("MODEL", "cube", "input"):
            fields["MODEL"].update(persistent=True, brief="已登记的半径模型 CUB，路径需长期保留")
        if "EXTRA" in fields:
            fields["EXTRA"].update(disabled=True, blocked="请按内核类型指定本地文件")
    if name in _CONTROL:
        key, src, dst = _CONTROL[name]
        if (not matches(key, "filename", "input") or (dst and not matches("TO", "filename", "output"))
                or (not dst and not (matches("FROMLIST", "filename", "input")
                                     and matches("PREFIX", "string", "output")))):
            return "本机控制网接口与已核对的参数类型不一致，请检查 ISIS 版本。"
        fields[key].update(mode="file", suffixes=src, brief="控制网文件 · " + " / ".join(src))
        if dst:
            fields["TO"].update(suffixes=dst, brief="输出控制网 · " + " / ".join(dst))
        else:
            fields["FROMLIST"].update(suffixes=[".cub"], brief="选择控制网中的相机 CUB，自动生成副本列表")
            # 仅有相应问题时才会生成各类报告。PREFIX 自身不是产物文件名。
            fields["PREFIX"].update(mode="value", report_prefix=True, brief="报告文件名前缀，例如 qa_")
    return ""


def split_output(value, field):
    """ISIS 输出目录不含像元类型和存储选项，下游只引用真实文件名。"""
    if isinstance(value, str) and "+" in value:
        base, _, attrs = value.partition("+")
        for option in field.get("cube_attributes", ()):
            if base.lower().endswith(".cub") and option.lower() == "+" + attrs.lower():
                return base, option
        raise ValidationError(field["name"] + " 请使用简单文件名，CUB 属性只接受本参数注明的选项")
    return value, ""


def _text(node):
    return " ".join("".join(node.itertext()).split()) if node is not None else ""


def _rules(node):
    return {tag: [_text(item).upper() for item in node.findall(f"{tag}/item")]
            for tag in ("inclusions", "exclusions")}


def _parameter(node, group):
    name = node.get("name", "").strip().upper()
    kind = _text(node.find("type")).lower()
    mode = _text(node.find("fileMode")).lower()
    if not mode:
        if kind in ("filename", "cube"):
            mode = "output" if name in ("LOGFILE", "TOINFO", "DEBUGLOG", "RESULTS") else "input"
        else:
            mode = "value"
    options = [dict(value=item.get("value", "").strip(), brief=_text(item.find("brief")),
                    description=_text(item.find("description")), **_rules(item))
               for item in node.findall("list/option")]
    default = _text(node.find("default/item"))
    if kind == "boolean":
        default = _BOOL.get(default.lower(), default)
    elif options:
        default = next((o["value"] for o in options if o["value"].upper() == default.upper()), default)
    internal = _text(node.find("internalDefault"))
    required = node.find("default") is None and node.find("internalDefault") is None
    parameter = dict(name=name, type=kind, group=group, mode=mode, default=default,
                     internal_default=internal, required=required, needs_value=required,
                     multiple=mode == "input" and name in _LISTS, brief=_text(node.find("brief")),
                     description=_text(node.find("description")), options=[o["value"] for o in options],
                     option_details=options, odd=node.find("odd") is not None,
                     filter=_text(node.find("filter")), pixel_type=_text(node.find("pixelType")),
                     disabled=name in _LOCKED,
                     blocked="网络、外部路径或程序参数不可修改" if name in _LOCKED else "",
                     comparisons={op: [_text(n).upper() for n in node.findall(tag+"/item")]
                                  for tag, op in _RELATIONS.items() if node.find(tag) is not None},
                     **_rules(node))
    for tag in ("minimum", "maximum"):
        limit = node.find(tag)
        if limit is not None:
            value = float(_text(limit))
            if not math.isfinite(value):
                raise ValidationError("参数界限无效")
            parameter[tag] = value
            parameter[tag+"_inclusive"] = _BOOL.get(limit.get("inclusive", "yes").lower()) == "true"
    return parameter


def _read_xml(path):
    # 安装目录中的文件同样按不可信文本解析，不展开 DTD，不读取 XML 中引用的路径。
    if path.is_symlink() or not path.is_file() or path.stat().st_size > _MAX_XML:
        raise ValidationError("命令说明必须为不超过 1 MiB 的普通 XML 文件")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
        data = f.read(_MAX_XML + 1)
    if len(data) > _MAX_XML or b"\x00" in data or re.search(rb"<!\s*(?:DOCTYPE|ENTITY)\b", data, re.I):
        raise ValidationError("命令 XML 过大或包含不支持的文档声明")
    parser = ET.iterparse(io.StringIO(data.decode("utf-8-sig")), events=("start", "end"))
    depth = 0
    for event, _ in parser:
        depth += 1 if event == "start" else -1
        if depth > 48:
            raise ValidationError("命令 XML 嵌套过深")
    if parser.root.tag != "application":
        raise ValidationError("并非 ISIS 应用说明")
    return parser.root


@lru_cache(maxsize=512)
def _read(path, available, signature):
    name = path.stem
    root = _read_xml(path)
    params = [_parameter(node, group.get("name", ""))
              for group in root.findall("groups/group") for node in group.findall("parameter")]
    names = {p["name"] for p in params}
    conditional = set()
    for p in params:
        for rule in (p, *p["option_details"]):
            conditional.update(rule["exclusions"])
            if p["type"] == "boolean" and rule is p:
                conditional.update(rule["inclusions"])
    for p in params:
        if p["name"] in conditional:
            p["required"] = False
        p["original_group"] = p["group"]
        p["group"] = _GROUPS.get(p["group"], p["group"])
        hint = _SPECIFIC_HINTS.get(name, {}).get(p["name"]) or _HINTS.get(p["name"])
        if hint:
            p["original_brief"] = p["brief"]
            p["brief"] = hint
            if not p["description"]:
                p["description"] = p["original_brief"]
    reason = _READ_ONLY.get(name, "") or _adapt_native(name, params)
    if name not in _TITLES:
        reason = "当前版本尚未审核此命令，可查阅说明及参数。"
    elif root.get("name", "").strip().lower() != name:
        reason = "XML 中的应用名与安装文件名不一致。"
    elif not available:
        reason = "当前安装中没有对应的常规可执行文件。"
    elif not reason:
        invalid = any(not _KEY.fullmatch(p["name"]) or p["type"] not in _TYPES
                      or p["mode"] not in ("input", "output", "value", "file")
                      or (p["mode"] == "value") == (p["type"] in ("cube", "filename"))
                      or (p["blocked"] and (p["required"] or p["default"] == "true")) for p in params)
        if invalid or len(names) != len(params) or not params:
            reason = "存在无法安全绑定的参数，当前只提供说明。"
    categories = [_text(n) for n in root.findall("category/categoryItem")]
    missions = [_text(n) for n in root.findall("category/missionItem")]
    category = _CATEGORIES.get(categories[0], categories[0]) if categories else "任务专用"
    if missions and not categories and "Lunar Reconnaissance Orbiter" in missions:
        category = "月球 · LRO"
    english = _text(root.find("brief"))
    category, brief = _COMMON.get(name, (category, english))
    return dict(name=name, title=_TITLES.get(name, english or name), category=category, brief=brief,
                description=_text(root.find("description")), original_brief=english, categories=categories,
                missions=missions, parameters=params, runnable=not reason, reason=reason,
                examples=[name+" "+_text(n) for n in root.findall("examples/example/terminalInterface/commandLine")
                          if _text(n)])


def _fallback(name):
    category, brief = _COMMON[name]
    return dict(name=name, title=_TITLES[name], category=category, brief=brief, description=brief,
                runnable=False, reason="请在「基础配置」中选择包含 ISIS 命令及 XML 说明的安装目录。",
                parameters=[], examples=[])


def _directory(prefix):
    if not prefix or not Path(prefix).is_absolute():
        return None
    base = Path(prefix).resolve()
    xml = base / "bin" / "xml"
    return xml if xml.is_dir() and xml.resolve() == xml else None


def _lookup(folder, name):
    path = folder / (name + ".xml")
    exe = folder.parent / name
    info = path.lstat()
    try:
        available = stat.S_ISREG(exe.lstat().st_mode) and os.access(exe, os.X_OK)
    except OSError:
        available = False
    signature = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    return _read(path, available, signature)


def commands(prefix):
    """返回轻量条目。缓存使用路径和文件状态，切换环境或更换 XML 时立即失效。"""
    folder = _directory(prefix)
    keys = ("name", "title", "category", "brief", "runnable", "reason")
    result = []
    if folder:
        for item in sorted(folder.glob("*.xml")):
            if _NAME.fullmatch(item.stem):
                try:
                    entry = _lookup(folder, item.stem)
                except (OSError, ValueError, ET.ParseError):
                    continue
                result.append({k: entry[k] for k in keys})
    if not result:
        return [{k: entry[k] for k in keys} for entry in map(_fallback, _COMMON)]
    return result


def detail(prefix, name):
    from . import gdal_library
    if gdal_library.recognizes(name):
        return gdal_library.detail(prefix, name)
    from . import asp_library
    if asp_library.recognizes(name):
        return asp_library.detail(prefix, name)
    if not isinstance(name, str) or not _NAME.fullmatch(name):
        raise ValidationError("无效的 ISIS 命令名")
    folder = _directory(prefix)
    if folder:
        try:
            return dict(deepcopy(_lookup(folder, name)), engine="ISIS")
        except FileNotFoundError:
            pass
        except (OSError, ValueError, ET.ParseError) as exc:
            raise ValidationError(f"无法读取 {name} 的 ISIS 参数说明") from exc
    if name in _COMMON:
        return dict(_fallback(name), engine="ISIS")
    raise ValidationError("当前环境未找到该 ISIS 命令")


def single_command(definition):
    """仅给独立命令的交互表单和执行校验开放 WEB，保留原流程定义和指纹。"""
    if definition.get("name") != "spiceinit" or not definition.get("runnable"):
        return definition
    fields = {p["name"]: p for p in definition["parameters"]}
    web, attach = fields.get("WEB", {}), fields.get("ATTACH", {})
    if (not web.get("offline_only") or fields.get("FROM", {}).get("type") != "cube"
            or fields["FROM"]["mode"] != "input" or attach.get("type") != "boolean"
            or attach["mode"] != "value" or attach["default"] != "true"):
        return definition
    # 只允许使用 ISIS 自带的 HTTPS 服务，URL、PORT 仍禁止手动覆盖。
    if ("URL" in fields and not re.fullmatch(r"https://(?:[a-z0-9-]+\.)+usgs\.gov/[A-Za-z0-9_./-]*",
                                              fields["URL"]["default"])
            or "PORT" in fields and fields["PORT"]["default"] != "443"):
        return definition
    toggle = dict(web, disabled=False, blocked="", single_command_only=True,
                  brief="通过 ISIS SPICE 服务在线初始化，默认关闭")
    del toggle["offline_only"]
    return dict(definition, parameters=[toggle if p is web else p for p in definition["parameters"]],
                brief="默认查找本地 SPICE 内核。开启 WEB 后由 ISIS 在线初始化影像副本，保留原文件。")


def _value(param, value):
    """仅接受表单标量。文件名与输入 ID 不作为命令行路径直接使用。"""
    name, kind = param["name"], param["type"]
    if (param.get("offline_only") and name == "WEB" and isinstance(value, str)
            and _BOOL.get(value.lower()) == "false"):
        return "false"
    if param.get("blocked") or name in _LOCKED and not (name == "WEB" and param.get("single_command_only")):
        raise ValidationError(f"{name} 涉及网络或外部路径，不能手动指定")
    if param.get("multiple"):
        if (not isinstance(value, list) or not 1 <= len(value) <= 256
                or any(not isinstance(v, str) or not _ID.fullmatch(v) for v in value)):
            raise ValidationError(f"{name} 需要任务中的影像 ID 列表")
        return list(value)
    if not isinstance(value, str) or len(value) > 2048 or not value.isprintable():
        raise ValidationError(f"{name} 应为不含控制字符的短文本")
    # 本机路径按原值核对，去掉末尾空格可能指向另一个文件。
    if param["mode"] != "file":
        value = value.strip()
    if param["mode"] == "input":
        if not _ID.fullmatch(value):
            raise ValidationError(f"{name} 请从当前任务选择影像")
        return value
    if param["mode"] == "file":
        path = Path(value)
        # 流程静态检查会传入 /文件名；只有实际预览才核查文件是否存在。
        if (not path.is_absolute() or value != str(path) or value.startswith("//") or ".." in path.parts
                or path.parts[1:2] in (("proc",), ("sys",), ("dev",))
                or path.suffix.lower() not in param["suffixes"]):
            raise ValidationError(name + " 请选择本机文件的绝对路径，扩展名为 " + " / ".join(param["suffixes"]))
        return value
    if param["mode"] == "output":
        filename, option = split_output(value, param)
        if not _OUTPUT.fullmatch(filename) or ".." in filename or filename.endswith("."):
            raise ValidationError(f"{name} 输出只能是简单文件名，以英文字母或数字开头，可包含 . - _")
        if param.get("suffixes") and Path(filename).suffix and Path(filename).suffix.lower() not in param["suffixes"]:
            raise ValidationError(name + " 输出应使用 " + " / ".join(param["suffixes"]) + " 扩展名")
        return filename + option
    if param.get("report_prefix"):
        if not re.fullmatch("[A-Za-z0-9][A-Za-z0-9_-]{0,63}",value) or value.lower().startswith(("input-", "filelist-")):
            raise ValidationError("PREFIX 请使用英文字母或数字开头的简短前缀，如 qa_")
        return value
    if kind == "boolean":
        if value.lower() not in _BOOL:
            raise ValidationError(f"{name} 应为 true 或 false")
        value = _BOOL[value.lower()]
    if param["options"]:
        value = next((opt for opt in param["options"] if opt.upper() == value.upper()), "")
        if not value:
            raise ValidationError(f"{name} 必须从给定选项中选择")
    if kind in ("integer", "double"):
        if kind == "integer":
            if not re.fullmatch(r"[+-]?[0-9]{1,10}", value) or not -(2**31) <= int(value) < 2**31:
                raise ValidationError(f"{name} 应为 32 位整数")
            number = int(value)
        else:
            if not _NUMBER.fullmatch(value) or not math.isfinite(float(value)):
                raise ValidationError(f"{name} 应为有限数值")
            number = float(value)
        if param.get("odd") and number % 2 != 1:
            raise ValidationError(f"{name} 应为奇数")
        for bound, symbol in (("minimum", ">"), ("maximum", "<")):
            limit = param.get(bound)
            if limit is None:
                continue
            inclusive = param.get(bound+"_inclusive", True)
            if (number < limit if bound == "minimum" else number > limit) or (not inclusive and number == limit):
                raise ValidationError(f"{name} 应满足 {symbol}{'=' if inclusive else ''} {limit:g}")
    elif kind != "boolean":
        if name == "EQUATION":
            if (not re.fullmatch(r"[a-zA-Z0-9_+*/^(),. <>!=%-]+", value)
                    or value.startswith("/") or ".." in value or "//" in value):
                raise ValidationError(f"{name} 仅允许数学表达式")
        elif value in ("I/F", "DN/S", "DN/US") and value in param["options"]:
            return value
        elif param.get("signed_number") and _NUMBER.fullmatch(value) and math.isfinite(float(value)):
            return value
        elif (not re.fullmatch(r"[\w .:+,()%-]+", value) or ".." in value or value.startswith("-")):
            raise ValidationError(f"{name} 不接受路径、脚本或命令行开关")
    return value


def _disabled(fields, values, explicit):
    """普通参数只有显式传入才排斥互斥项，布尔开关与枚举的默认选项也控制下级参数。"""
    excluded = set()
    for key, p in fields.items():
        value = values[key]
        if p["type"] == "boolean" and value != "true":
            excluded.update(p["inclusions"])
        elif key in explicit or value == "true":
            excluded.update(p["exclusions"])
        for option in p["option_details"]:
            if value == option["value"]:
                excluded.update(option["exclusions"])
    return excluded


def validate(definition, params):
    """按引擎复核表单。ISIS 返回显式值，ASP 还会填入表单标注的建议值。"""
    if isinstance(definition,dict) and definition.get("engine")=="GDAL" and definition.get("runnable"):
        from . import gdal_library
        return gdal_library.validate(definition, params)
    if isinstance(definition,dict) and definition.get("engine")=="ASP" and definition.get("runnable"):
        from .asp_schema import validate as validate_asp
        return validate_asp(definition, params)
    if (not isinstance(definition, dict) or definition.get("name") not in _TITLES
            or definition["name"] in _READ_ONLY or not definition.get("runnable")):
        raise ValidationError("该命令当前只可查阅，不能运行")
    fields = {p["name"]: p for p in definition["parameters"]}
    if not isinstance(params, dict) or any(not isinstance(k, str) or k not in fields for k in params):
        raise ValidationError("包含未知的命令参数")
    explicit = {}
    for key, p in fields.items():
        value = params.get(key, "")
        if value == "" or (p["multiple"] and value == []):
            continue
        explicit[key] = _value(p, value)
    if definition["name"] == "spiceinit" and explicit.get("WEB") == "true":
        # ISIS 要求在线结果附在副本内，但 XML 排斥显式 ATTACH 参数。沿用已核对的 true 默认值。
        if explicit.pop("ATTACH", "true") != "true":
            raise ValidationError("WEB 开启时 ATTACH 必须保留默认开启")
        conflicts = [key for key in _KERNELS if key in explicit]
        if conflicts:
            raise ValidationError("WEB 开启时不能手动指定内核，请清空 " + "、".join(conflicts))
    values = {k: explicit.get(k, p["default"]) for k, p in fields.items()}
    disabled = _disabled(fields, values, explicit)
    for key, p in fields.items():
        value = values[key]
        if key in disabled or f"{key}.{value}" in disabled:
            if key in explicit:
                raise ValidationError(f"{key} 与当前参数选项互斥")
            continue
        if not value and p["needs_value"]:
            raise ValidationError(f"缺少必填参数 {key}")
        if not value or (p["type"] == "boolean" and value == "false"):
            continue
        required = list(p["inclusions"])
        for opt in p["option_details"]:
            if opt["value"] == value:
                required.extend(opt["inclusions"])
        for other in required:
            if other not in fields or other in disabled:
                continue
            if (not values[other] and not fields[other]["internal_default"]
                    or fields[other]["type"] == "boolean" and values[other] == "false" and key in explicit):
                raise ValidationError(f"{key} 需要同时设置 {other}")
        for op, others in p["comparisons"].items():
            for other in others:
                if other in disabled or not values.get(other):
                    continue
                try:
                    left, right = float(value), float(values[other])
                except (ValueError, TypeError) as exc:
                    raise ValidationError(f"{key} 与 {other} 需要可比较的数值") from exc
                if not {"<": left < right, "<=": left <= right, ">": left > right, ">=": left >= right}[op]:
                    raise ValidationError(f"{key} 应满足 {op} {other}")
    return explicit
