# 月球影像处理指南

在任务的 **影像处理** 页面选择目标成果。程序根据输入级别列出所需步骤，可以一次生成最终成果，也可以只做定标或相机检查。相同任务下的每次新运行都有独立目录。

## 第一次运行

1. 在「本地输入」点击「导入文件 / 目录」登记影像，新文件默认不勾选。已完成的下载批次可在「后台下载」点击「登记影像到本地输入」。检查仪器、观测编号和处理级别。
2. 正射、几何校正、DEM 和 DOM 都需要已保存的月球研究区。在「研究区」绘制或导入范围，点击「保存任务」或按 `Ctrl+S`。首次做立体处理，建议在左右景重叠处选几百米见方的小区域。
3. 在「本地输入」勾选影像后点击「去处理」，也可直接打开「影像处理」。选好目标成果，核对「本次输入」。点击「载入目录勾选」可重新载入本地勾选，也可按文件名或路径搜索添加。这里的增删和排序只影响本次运行。双景立体需要左右各一景，其余目标每次最多处理 12 景，可分批运行。
4. 按目标设置分辨率，点击「检查方案」。查看投影、像元数、步骤、预计磁盘占用和输入警告。网格超限时，按字段下的建议填入较大的米/像元值，或点「调整研究区」缩小并保存范围，再次检查方案。首次使用 NAC 归档核时先核对下载体积。
5. 点击「开始运行」，启动后自动进入「运行与成果」。可查看工具、耗时、已完成步骤和日志。点击预览可放大，桌面窗口支持「打开成果目录」和「导出报告」。
6. 要把成果用于下一次独立处理，点击「登记到本地输入」。新登记的项目默认未勾选。要用生成的 DEM 作为其他任务的地形，请把该 GeoTIFF 登记到相应任务，检查栅格空间信息并绑定。

## 按目标选方案

| 目标成果 | 需要的输入 | 主要输出 |
|---|---|---|
| 辐射定标或 CDR 转换 | ShadowCam EDR、NAC EDR 或 NAC CDR | `*-calibrated.cub` 或 `*-iof.cub` |
| 相机初始化与检查 | 原始影像、NAC CDR 或已定标的相机 CUB | `*-camera.cub` 和相机采样结果 |
| 球体几何校正 | 上述相机输入、研究区 | `*-sphere.tif`，保留地形起伏引起的位移 |
| 参考 DEM 正射投影 | 影像、已绑定参考 DEM、研究区 | 每景一份 `*-ortho.tif` |
| 双景立体 DEM | 同一仪器系列两次观测、研究区 | `stereo-PC.tif`、`terrain-DEM.tif`、`intersection-error.tif` |
| 参考 DEM 正射与 DOM | 影像、参考 DEM、研究区 | 逐景正射、`DOM.tif`、`coverage-count.tif` |
| 立体 DEM、正射与 DOM | 同一仪器系列两次观测、研究区 | 点云、DEM、交会误差、逐景正射、DOM、计数图 |
| 已有正射影像镶嵌 DOM | 同一物理量和单位的单波段月球正射 GeoTIFF、研究区 | `DOM.tif`、`coverage-count.tif` |

选择原片并直接运行后续方案时，工作台会安排相应的定标、导入和相机步骤。已附带相机表的 CUB 也会做采样检查。仅定标和相机初始化保留输入的整景范围。

## 参数与单条命令

「影像处理」中展开「ISIS 定标参数」可调 NAC 暗场文件选择、回波系数、平滑行数和 ShadowCam 偏置统计。留空保留原流程。自定义参数在检查方案时显示并冻结。点击方案内的命令名可以跳到「命令库」查看参数说明。独立运行命令、保存预设和登记新结果见[命令库与 ISIS、ASP 调参](COMMAND_LIBRARY.md)。

## 影像格式与辐射量

- **LROC NAC EDR** 使用 PDS3 内嵌标签的 8 位 `.IMG`。依次调用 `lronac2isis`、`lronaccal`（辐亮度）和 `lronacecho`。参考 [USGS NAC 导入说明](https://isis.astrogeology.usgs.gov/dev/Application/presentation/Tabbed/lronac2isis/lronac2isis.html)和 [NAC 辐射定标说明](https://isis.astrogeology.usgs.gov/9.0.0/Application/presentation/Tabbed/lronaccal/lronaccal.html)。
- **LROC NAC CDR** 接受内嵌 PDS3 的小端有符号 16 位 `Scaled I/F`，要求明确的归档缩放系数、特殊值、曝光、帧方向、时钟和横向合并字段。`pds2isis` 转为 Float32，`editlab` 把本景的已核验字段写入相机组。逐块核对 I/F 和特殊像元位置，跳过 EDR 的定标和回波步骤。
- **ShadowCam EDR** 使用含偏置列的 3144 列原始 `.cub`。`shadowcam2isis` 导入，`shadowcamcal` 开启辐亮度修正，输出 3072 列。标签标记不可定标时停止，其他识别到的质量标记列入警告。
- **已定标 CUB** 须为单波段、未投影、内嵌像元的 ISIS Float32。NAC 需要明确的 `Radiometry` 记录。ShadowCam 的原始和定标产品可能共用观测号，浮点存储也可能来自中间导入步骤，须根据来源确认定标状态。
- **已有正射 GeoTIFF** 须为北向上、单波段、无非单位缩放或偏移，声明受支持的月球坐标。来源不明时请先核实是否已做地形正射。工作台标注的球体校正图、DEM、误差图与计数图不能作为正射输入。浏览图和单行相机样例不适合作为生产影像。

同一 DOM 的输入应采用相同仪器系列和同一种辐射量。NAC 的 I/F 与辐亮度分开处理。外部正射影像需要用户核实单位。重叠区可选有效值均值，或按本次输入顺序取首个有效值。计数图始终记录每个像元的有效来源数，0 为无数据。

## 科研环境与核文件

点击顶部「基础配置」，选择同一套 ISIS、Ames Stereo Pipeline 和带 GDAL、NumPy 的 Python。工作台使用独立的桌面 Python 负责界面与任务管理。程序按步骤检查所需命令，在私有临时目录使用工作副本，原始影像与既有科研环境保持不变。

- **按景准备** 在「影像处理」添加输入后点击「检查辅助数据」，可检查并复用现有文件、查询缺项和准备整景覆盖的 CK / SPK。已有核映射会优先用于相机初始化。详见[辅助数据和本地数据管理](DATA_MANAGEMENT.md)。
- **相机初始化** 只对缺少相机表的影像调用 `spiceinit`。默认使用本地 ISISDATA，采用球体形状模型。随后调用 `campt` 核对跨景网格采样、经纬度和月球半径。采样通过只能说明这些点能解算。
- **ShadowCam** 需要 `base` 和 `kplo` 数据。若本地索引没有选到观测期核文件，但已有日期范围匹配的本地 CK 和 SPK，程序会在干净副本上显式指定这对文件重试。
- **NAC** 需要 `base` 和 `lro` 数据。若缺少观测期姿态和轨道，可以勾选「为未初始化的 NAC 查询 NASA LRO 核文件」。检查时读取公开索引、校验表及所需文件头，开始后按块下载到工作台的 `lro-spice/`，支持接续与 MD5 回读。这个选项不会上传影像。任务仍需要本地基础核、仪器核、时钟及 DE421 数据。来源为 [NASA LRO 姿态核归档](https://naif.jpl.nasa.gov/pub/naif/pds/data/lro-l-spice-6-v1.0/lrosp_1000/data/ck/ckinfo.txt)、[轨道核归档](https://naif.jpl.nasa.gov/pub/naif/pds/data/lro-l-spice-6-v1.0/lrosp_1000/data/spk/spkinfo.txt)与[校验表说明](https://naif.jpl.nasa.gov/pub/naif/pds/data/lro-l-spice-6-v1.0/lrosp_1000/index/checksum.lbl)。
- **只镶嵌已有正射影像** 仅需科研解释器中的 GDAL 和 NumPy 以及工作台的区域依赖。无需相机核文件。

## 研究区、正射和立体匹配

**投影** 使用月球球体半径 1,737,400 m、行星中心纬度和东正经度。极区矩形和极区多边形使用绘制时的极地立体投影和米制边界确定掩膜，允许跨 ±180° 或包含极点。跨缝经纬度多边形在连续经度上生成掩膜。普通区域中心纬度绝对值达到 60° 时使用对应极地立体投影，其余使用以区域中心为中央经线和标准纬线的等距圆柱投影，边界按投影曲率加密。掩膜以像元中心判定，保留多部分和孔洞。输出按格网外扩到像元边界，外接矩形内的区外像元为 NoData。

**参考地形** 需要单波段北向上的月球 GeoTIFF，值为相对 1,737,400 m 球体的米制高程。选择参考 DEM 正射或 DOM 后，在「影像处理」的「参考 DEM」中点「导入本地 DEM」，选择文件并点「导入并检查」。也可从「研究区」打开这一入口。核对像元间距和边界采样结果，确认高程基准后点「绑定并保存任务」。地形单独绑定，保留原有影像选择。绝对半径、未恢复缩放系数的整数地形或不同基准的高程请先转换。程序先检查区域边界覆盖，再逐块读取像元，拒绝全空或超出 ±25 km 范围的地形。参考或新建地形在正射时保留四个 DEM 像元的插值边界，只使用实际有效值。参见 [ASP 地图投影工具](https://stereopipeline.readthedocs.io/en/stable/tools/mapproject.html)。

**在线获取 LOLA DEM** 在上述位置点「检索 LOLA DEM」。按提示保存研究区。软件读取 NASA PDS 的[极区目录](https://pds-geosciences.wustl.edu/lro/lro-l-lola-3-rdr-v1/lrolol_1xxx/data/lola_gdr/polar/img/)和[全球目录](https://pds-geosciences.wustl.edu/lro/lro-l-lola-3-rdr-v1/lrolol_1xxx/data/lola_gdr/cylindrical/img/)，在本机筛选覆盖研究区的整幅高程产品。全球经纬网按像元/度列出，米制近似值按赤道计算。当前不拼接分块产品。

选择一行后，核对整幅下载量和转换所需空间。可更改目录，点击「下载并检查」。转换使用基础配置中的 GDAL。关闭窗口后下载仍在进行，重新进入可查看进度或停止下载，退出程序会中止下载。相同目录的已有结果通过校验后可复用。转换为 GeoTIFF 后仍需确认高程基准并绑定。检查边界落在网格内并不能保证研究区内所有像元都有有效值。

**立体选片** 在在线检索或本地输入中点击「立体像对」，可按交会角、共同覆盖率等条件排序初选。已绑定参考地形时，支持对候选像对做[地形遮挡分析](OBSERVATION_ANALYSIS.md)。要有两次不同观测，研究区应落在两景有效重叠内。NAC 同一次曝光的左右传感器不能直接组成双景立体对。选择时综合比较观测方向、像元尺度、阴影和可辨认纹理。影像轮廓重叠只能帮助初选，实际可匹配区域往往更小。参见 [ASP 的 LRO NAC 示例](https://stereopipeline.readthedocs.io/en/stable/examples/lronac.html)。

- 默认由 `campt` 分别将研究区的网格和部分外环顶点反算到左右景。将各景的投影范围向四边外扩 1024 像元，可设置 64–8192 之间的整数。命中点过少或窗口过小时会停止，并提示改用手动窗口。
- 手动窗口使用定标后影像的零基 `x, y, 宽, 高`，各边至少 128 像元。左右片窗口可以不同。选择「两景全幅」会显著增加长条影像的时间和磁盘需求。
- 默认 `asp_bm` 使用 `stereo`。可切换 `asp_mgm`，通过 `parallel_stereo` 在本机逐瓦片计算并合并成独立点云。两种方法都使用仿射极线配准。可根据有效点、交会误差和地形细节比较结果。参数含义见 [ASP 立体处理设置](https://stereopipeline.readthedocs.io/en/stable/stereodefault.html)。
- DEM 和影像的输出分辨率可以分别设置。`point2dem` 使用月球基准，输出高程和三角交会误差，单位均为米。[ASP 点云转地形说明](https://stereopipeline.readthedocs.io/en/stable/tools/point2dem.html)解释了点云栅格化过程。交会误差反映同名像点视线的一致性，无法单独给出高程精度。

### 可选的双景相对平差

要检查所用的同名点，可在「运行与成果」登记两幅带相机表的定标 CUB，再到[控制网](CONTROL_NETWORK.md)构建、筛选并保存版本。在「像对检查」点击「用于双景平差」，会自动选取两景全幅。工作台核对左右片、像元网格和摘要，把至少 30 对直接匹配写入 `control-left__right.match`。平差跳过自动匹配，后续立体仍计算密集视差。修改筛选不会影响先前的运行和恢复。

立体方案中可勾选「双景相对平差」，默认关闭。指定窗口时先用 ISIS 裁出两片，检查裁片和原片对应像元的位置。工作台用 [ASP bundle_adjust](https://stereopipeline.readthedocs.io/en/stable/tools/bundle_adjust.html) 在同名点上求解两台相机的平移和旋转。要求每景至少 30 个匹配观测，最后一次求解收敛，残差表和两份修正文件均有效。匹配不足时可更换影像或调整窗口后新建运行。

`bundle/` 保留参与求解的左右 CUB、配套 `.adjust` 和 `residuals.csv`。立体交会与后续正射都使用这些配套文件。CSV 列出每景平差前后的点数、平均与中位重投影误差，单位为像元。点集可能经过筛选，残差变化不代表绝对精度。弱纹理和阴影条件下可能没有明显改善。

## 查看和恢复

在「运行与成果」选择历史运行，展开「输入快照与成果目录」或「工具运行日志」查看详情。同一窗口内切换任务或保存配置后，再回到「影像处理」会恢复该任务的设置和本次输入。开始新运行前需重新检查方案。

运行目录位于工作台数据目录的 `production/<任务 ID>/<运行 ID>/results/`。每步有 `step.json` 及成果。影像和 DEM 使用 Float32 GeoTIFF，NoData 为 −1e30，计数图为 Byte。点击预览看到的是 2%–98% 分位拉伸图，定量计算请使用原始 GeoTIFF 或 CUB。

- **有效覆盖率** 的投影栅格分母是研究区内的像元中心数量。原始尺寸 CUB 采用整景像元数，点云采用匹配窗口生成的点阵尺寸。低覆盖时先检查阴影、纹理、地形空洞和匹配范围。正射插值需要邻域，正射后的有效比例可能低于 DEM。保留缺测区域，不用显示拉伸填平空洞。
- **运行控制** 暂停在当前立体子阶段、镶嵌分块、LRO 归档核下载块或其他处理步骤完成后生效。LRO 核同时预取最多四块，按序写入完整块，整文件经 MD5 检查后启用。「取消运行」会终止正在执行的外部工具，保留已发布的步骤。关闭窗口后后台进程继续。重开任务后可选历史运行，失败、中断或取消后可用「核验并重试」。
- **立体续算** ASP BM 和 MGM 按预处理与配准、密集匹配、融合与亚像元细化、视差过滤、三角交会分五段。只复用核验通过的阶段边界。正在计算的子阶段若中断，需要重算该段。边界参考 [ASP 处理阶段说明](https://stereopipeline.readthedocs.io/en/stable/tools/parallel_stereo.html#processing-stages)。
- **镶嵌续算** 按 512 × 512 像元分块记录，损坏或缺失的块重新计算。检查点位于同一次运行的 `checkpoints/`，会额外占用空间，正式步骤发布后自动移除。检查点不作为成果登记。无检查点的旧运行仍可从已完成的步骤恢复。
- **核验** 查看时检查文件属性和步骤记录。登记时回读主成果 SHA-256，恢复时重新校验输入和已完成文件的完整摘要。任务配置、来源、工具或相关辅助文件变化后需检查新方案。旧运行保留，失效标记沿依赖关系传播。
- **规模限制** 同一工作台数据目录一次运行一个影像处理作业。每次 1–12 景，立体固定 2 景，单文件上限 8 GiB，相机输入单景最多 3.6 亿像元。分辨率 0.1–1000 米/像元，最多四位小数。交付格网每边最多 32,768 像元，总计最多一亿像元。磁盘空间按影像和格网估算，自动窗口在相机初始化前按全幅估算，运行中保留 512 MiB 安全余量。
- **点云支撑** 先将点云还原到月固坐标，再按交付 DEM 网格统计研究区内的落点和直接命中像元数。邻域栅格化后的有效高程像元数可以不同。匹配点全部在区外时，保留点云和诊断信息，停止 DEM 及后续步骤。
- **质量边界** 工作台检查输入、相机可解性、文件格式、网格、有效值和摘要。双景相对平差没有引入外部地面控制点。地形遮挡仅为有限距离的独立估算。独立精度检核、跨景匀光和人工接缝编辑仍需另做。运行状态与科学精度分开，成功的成果仍标记为 `not_evaluated`。

## 复现公开样例

[实际处理验收脚本](../tests/lunar_production.py) 使用独立新库，校验已准备的样例 SHA-256，结束时复查源文件、产物与预览。只对显式选择的试验运行。输出会保留在打印的验收目录中。

以 [NASA ASP LRONAC 示例包](https://github.com/NeoGeographyToolkit/StereoPipelineSolvedExamples/releases/download/LRONAC/LRONAC_example.tar) 解包后的 `LRONAC_example` 目录为例，下面的路径应指向本机的样例、科研环境和 ISISDATA。

```bash
.venv/bin/python -B tests/lunar_production.py \
  --case nac-pair --matching asp_bm --bundle \
  --samples /path/to/LRONAC_example \
  --prefix /path/to/asp37 --isisdata /path/to/ISIS_DATA
```

- `nac-pair` 使用 M181058717LE 与 M181073012LE 的 ISIS 裁片，可去掉 `--bundle` 或改用 `--matching asp_mgm`。`nac-reference` 使用同一包的 `sample_run/run-DEM.tif` 做参考地形。
- `--case nac-pair --control-network` 先自动构网，再通过手动排除接口剔除保留点中二维模型偏差最大的一点，另存版本并以两幅裁片的完整范围执行平差、立体、正射和 DOM。该选项自动启用平差，忽略样例默认的局部匹配窗口。
- `nac-edr` 和 `nac-cdr` 分别使用 [M117027072RE 原始影像](https://pds.lroc.im-ldi.com/data/LRO-L-LROC-2-EDR-V1.0/LROLRC_0002/DATA/MAP/2010001/NAC/M117027072RE.IMG)与 [M117027072RC 定标影像](https://pds.lroc.im-ldi.com/data/LRO-L-LROC-3-CDR-V1.0/LROLRC_1002/DATA/MAP/2010001/NAC/M117027072RC.IMG)。本地缺少相应的 CK/SPK 时，显式传入 `--lro-archive` 才允许查询并下载。
- `shadowcam` 使用 [M013142801SE](https://pds.shadowcam.im-ldi.com/observation/2023/004/M013142801S/M013142801SE.cub)。`shadowcam-pair` 再加 [M048942633SE](https://pds.shadowcam.im-ldi.com/observation/2024/053/M048942633S/M048942633SE.cub)，需要本地 KPLO 核覆盖两个时段。此例采用 BM，区域内存在缺测。

### 从在线检索复现

[联网验收脚本](../tests/lunar_archive_pair.py)使用与工作台相同的检索、下载清单、后台传输、登记和影像处理服务。需显式传入 `--online`。只选 M181058717LE 与 M181073012LE 的原始 EDR，合计约 504 MiB。缺少观测期 CK、SPK 时还会下载 LRO 核文件，本例约 550 MiB。建议为输出父目录预留至少 60 GiB，实际以检查方案为准。新建的隔离库会保留输入、核缓存、中间结果和成果。

```bash
.venv/bin/python -B tests/lunar_archive_pair.py --online \
  --prefix /path/to/asp37 --isisdata /path/to/ISIS_DATA \
  --output /path/to/existing/test-directory
```

此例使用研究区自动窗口、ASP 自动匹配及双景相对平差。独立控制网作为另一条可选路径，复现时按上面的 `--control-network` 运行。两种脚本都会核验原始输入与成果摘要。双景 DOM 另用 [GDAL 回读脚本](../tests/lunar_pixels.py) 检查像元、投影、网格、空值、覆盖次数和均值镶嵌。详见[检查记录](PRODUCTION_CHECK.md)。
