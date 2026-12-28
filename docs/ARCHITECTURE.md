# 架构决策

## 0.21.0 · 控制网构建与筛选

[控制网服务](../planetary_workbench/control_network.py)按任务隔离运行和版本。独立后台进程核对任务输入、文件摘要和伴随标签，在科研环境调用[特征匹配](../planetary_workbench/control_match.py)。每景提取一次 SIFT，按像对做双向互配和几何模型检核。原始候选及预览图在全部匹配结束后发布，后续版本仅重算筛选和关联。

[同名点合并](../planetary_workbench/control_graph.py)按近邻比和几何偏差排序，合并时拒绝同一轨迹中同景的不同位置。弱像对和观测数不足的点迭代删除至稳定。手工排除保持父版本的其他淘汰决定。阈值变化时从原始候选重筛，仍排除已手工删除的量测。

[平差接口](../planetary_workbench/network_adjustment.py)从所选版本提取两景直接匹配，按生产输入顺序写入 ASP 二进制量测。生产快照保存版本摘要、源影像摘要、尺寸和坐标。重试复用冻结量测，实际相机副本摘要仍需与构网输入相符。生产步骤的相机重投影残差与筛选阶段的二维模型偏差分别记录。

## 0.21.0 · 命令复用和观测分析

[自定义程序注册表](../planetary_workbench/custom_library.py)按工作台数据库保存并校验用户定义。`custom_` 前缀区分用户条目。内建 [MatchCrater](../planetary_workbench/matchcrater.py) 使用独立适配器，按原工具约定准备输入、配置和像对，逐对执行并检查日志及正反向点号与坐标。[作业接口](../planetary_workbench/command_custom.py)把解释器、程序、脚本、辅助工具和配套文件纳入预览。注册和查看无需启动用户程序。自定义程序复用写入隔离、后台状态、取消和结果登记，使用单独的环境变量集合。CSV 预览仅接受当前任务已发布且摘要一致的文件。

[YOLO 命令](../planetary_workbench/yolo_crater.py)维护参数、程序路径、分景输出和交接约定。[检测进程](../planetary_workbench/yolo_runner.py)在本机独立 Python 环境载入用户模型，分块读取单波段正射 GeoTIFF，调用原程序的跨切片去重，在原图网格复核有效区，按需生成 PNG。工作台复用 MatchCrater 的 CSV 校验器并记录原图摘要。匹配时按同一任务的影像 ID 解析检测表，核对来源、文件属性及内容摘要。允许重排或合并批次，拒绝缺表、重复和失效记录。显式选择检测记录后不会回退到按文件名查表。

[命令接口](../planetary_workbench/command_api.py)组合 ISIS、ASP 和工作台流程。[ISIS 命令定义](../planetary_workbench/command_library.py)读取当前环境的 Application XML，保留类型、范围、默认值、依赖和互斥条件。[ASP 命令注册表](../planetary_workbench/asp_library.py)检查本机主程序和辅助程序，按命令将表单转为位置参数和选项，列出运行成功应有的文件。[本机说明](../planetary_workbench/asp_help.py)只按需读取 RST 纯文本，文档中的额外选项仅用于查阅。

命令名、文件参数和执行资格在服务端检查。预设表不保存输入、输出或前次运行编号。预览指纹包含任务版本、工具及辅助程序签名、参数定义、输入属性和有序参数。复用同一任务的平差或特征提取结果时，根据原始影像 ID、路径、文件属性和元数据确定对应的 `.adjust` 或 `.vwip` 文件，复核摘要后按新输入顺序复制。ASP 作业检查必需成果名和影像文件头，不登记分块工作目录或依赖临时路径的 VRT。

[命令作业](../planetary_workbench/command_jobs.py)在独立进程中制作输入副本并生成程序参数列表。子进程写入限制使用 [Linux Landlock](https://docs.kernel.org/userspace-api/landlock.html)。每次作业有独立目录、锁、运行记录和日志。发布前检查输出与摘要，登记时重新核对。复用旧参数需要重新预览。流程中的定标参数另经 `production_plan.calibration_settings` 检查，目标单位和相机几何仍由生产适配器控制。

[观测 XML](../planetary_workbench/pds4.py)直接参与本地索引和元数据签名。原文、完整结构和来源路径在详情读取，列表只读提取后的字段。[跨经度研究区](../planetary_workbench/meridian_regions.py)以连续经度或极地投影直边作为源几何，地图展示和查询轮廓由源几何派生。坐标及互导规则见[数据格式](DATA_FORMATS.md)。

[像对评价](../planetary_workbench/stereo_pairs.py)直接读取任务的已存场景或本地记录，用等面积投影和空间索引限制求交范围，每块至多 512 对，保留前 100 对及完整计数。高度重叠时两两比较仍可能达到平方量级。地形检查在[独立进程](../planetary_workbench/terrain_worker.py)中对齐网格并按球面大圆追踪射线，[父进程](../planetary_workbench/terrain_analysis.py)检查来源与任务版本，按分析 ID 整目录发布结果并记录摘要。

## 0.21.0 月球实算

[处理方案](../planetary_workbench/production_plan.py)按保存版本、任务内输入和目标组成依赖图，冻结输入属性、工具与辅助文件签名。影像处理和长期工作流规划彼此独立。参考地形、立体地形和直接镶嵌各有入口。

[运行管理](../planetary_workbench/production.py)持有跨窗口独占锁，由[独立进程](../planetary_workbench/production_worker.py)继承。外部工具在当前步骤的独立会话和临时目录运行，取消会覆盖同会话内的子进程组。每一步检查后整目录发布。重启复查步骤记录、前置摘要与文件内容。查看历史记录时按实际依赖传播失效。

[命令适配](../planetary_workbench/production_tools.py)只用预定义的命令和校验后的参数。可选的[双景相对平差](../planetary_workbench/relative_adjustment.py)给匹配与正射提供同一组影像及修正文件。[月球格网](../planetary_workbench/production_grid.py)统一投影、边界和分辨率，[栅格检查器](../planetary_workbench/production_raster.py)在科研解释器内读取实际像元并输出统计。运行成功不改变独立精度评估状态。

[内部检查点](../planetary_workbench/production_checkpoints.py)绑定运行编号、冻结方案、输入和依赖摘要。BM、MGM 按完成的子阶段复用，镶嵌按块复用，完整成果发布后才清除临时检查点。未通过核验的内部产物不会成为下游输入。

以下章节按版本保留历史设计和当时的实现边界。

## 0.20.0 月球候选、归档传输与相机采样

### 极区轮廓

[polar_coverage.py](../planetary_workbench/polar_coverage.py) 在研究区完全位于纬度绝对值至少 60° 的同一极区时，采用半径 1,737,400 m 的极心球面心射投影。球面大圆在该投影上为直线，参见 [PROJ 的心射投影说明](https://proj.org/en/stable/operations/projections/gnom.html)。源顶点之间用短大圆弧近似是工作台的筛选假设。保存的研究区保持经纬直线边，递归细分至投影中点偏差不超过 0.25 m 且每轴跨度不超过 1°，最多 16,384 点。Shapely 在投影面检查拓扑与裁剪，按有向球面三角形立体角求面积，扣除内环。测试用 [PyProj Geod 的椭球多边形积分](https://pyproj4.github.io/pyproj/stable/api/geod.html) 设置同一球体独立核对。

明确复核时可以从保存的 WKB 恢复旧版本在经纬平面弃用的源环，不修补原始几何。无法确认的关系保持 `not_checked`，没有覆盖率值。查询仍按来源外接矩形，默认保留全部结果。地图在全球视图按经度接缝切分极区轮廓，在对应极区按短弧加密显示。

### 归档下载

[download_manifest.py](../planetary_workbench/download_manifest.py) 依勾选集合摘要和选择版本分组处理。读取网络页面时不持有 SQLite 写锁，每次提交前重新确认快照。主文件要求在官方列表中精确且唯一，已有手工选择保留同一来源页版本。清单保存后不再随下载状态更新。

[transfers.py](../planetary_workbench/transfers.py) 在 `search.sqlite3` 中保存执行批次和逐文件检查点。冻结清单、目标目录和文件子集的 SHA-256。独立进程继承批次的 `flock`，进程意外退出由后续查询识别。每个工作台目录最多两批并行，每批串行，标签优先。轮询检查停止请求，流式写入期间约每 0.8 秒同步文件后提交前缀摘要。阻塞 I/O 会延迟暂停。命令行只传递工作台目录、批次标识和锁描述符。

[transfer_worker.py](../planetary_workbench/transfer_worker.py) 复用部分文件前核对身份和前缀摘要。仅凭强 ETag 发起 `Range` 与 `If-Range`，206 响应需精确匹配资源、范围、总长度和版本。完整 200 响应重新开始，416 可回退一次完整请求。参见 [RFC 9110 的条件范围请求](https://www.rfc-editor.org/rfc/rfc9110.html#section-13.1.5) 和 [Content-Range](https://www.rfc-editor.org/rfc/rfc9110.html#section-14.4)。

[archive_files.py](../planetary_workbench/archive_files.py) 逐层打开实际目录，检查空间与标签上限，拒绝链接及现有同名目标。传输完成时核对响应正文摘要，再从磁盘回读整份文件。按 [RFC 9530](https://www.rfc-editor.org/rfc/rfc9530.html) 区分 `Content-Digest` 和 `Repr-Digest`，分段正文摘要不作为完整文件摘要。配套 XML 只解析有界的 PDS4 File 信息。发布使用同目录硬链接或 Linux `renameat2(RENAME_NOREPLACE)`，完成后同步目录。发布前记录待发布文件身份和摘要，恢复时只接受同一文件并再次核对。

### 多目录匹配与相机

[local_files.py](../planetary_workbench/local_files.py) 分离目录登记、显式扫描、候选确认与任务输入引用。以任务及归档文件地址摘要为关联键。登记变更使旧候选失效，已确认的引用保留。确认时检查扫描标识、修订摘要和文件身份、体积、时间，再提交到数据库。属性一致只是一种匹配依据。

[camera_sampling.py](../planetary_workbench/camera_sampling.py) 和中心点诊断共享执行锁、隔离临时目录、只读约束、输入复核与并发写入保护。只对内嵌标签声明月球 ShadowCam 的 CUB 运行固定参数。按 [ISIS campt 坐标列表说明](https://isis.astrogeology.usgs.gov/8.3.0/Application/presentation/PrinterFriendly/campt/campt.html) 检查每个 GroundPoint 的位置、单位和错误字段。按 [ASP 3.7 cam_test](https://stereopipeline.readthedocs.io/en/stable/tools/cam_test.html) 用同一相机在 D_MOON 上做往返检查，验证实际尺寸、球体、样本数量、坐标和双向残差。只报告采样统计，不自动推进生产节点。

### 桌面生命周期

显式检查未保存配置，释放地图和计时器后调用 [WebKitWebView.try_close](https://webkitgtk.org/reference/webkit2gtk/stable/method.WebView.try_close.html)。针对本机 WebKitGTK 2.52 与 Wayland 组合，将[硬件加速策略](https://webkitgtk.org/reference/webkit2gtk/stable/method.Settings.set_hardware_acceleration_policy.html)设为 NEVER，可通过 `WORKBENCH_RENDERER=auto` 取消该规避。其他环境保留默认策略。

## 0.19.1：桌面配套发现与本次区域查询快照

[region_files.py](../planetary_workbench/region_files.py) 仅在用户显式选择 SHP 后查找同目录、同名配套。目录扫描最多 4096 项，校验大小写歧义与体积，不跨目录猜测文件或 CRS。GTK 文件选择器将完整路径交给 WebKit 后仍经过原上传字节/配套/坐标/拓扑校验；没有绕开科学坐标定义。

在线查询可显式携带当前草稿区域，后台调用 validate_region 建立独立快照，记录 request_snapshot 来源和当时任务版本，保留任务本身不变。旧调用继续支持任务保存区域。256 KiB 请求上限覆盖当前复杂区域模型；未保存几何也要通过相同月球范围、接缝、拓扑和来源验证。

前端区分“按当前区域检索”与“筛选已加载结果”。忙状态保护阻止后者使前者的请求票据失效；未检索、条件错误、零结果分别就地提示。关系复核结束恢复全部查询控件。版本标签取自后端实际版本。

用户真实 SHP（4 部分、646 顶点）联合桌面检索与清单回归通过，输入字节/mtime 未变；214 项后端及独立 Node 交互回归通过。系统文件选择器未纳入自动手势点击验收，配套发现逻辑有独立回归。

## 0.19：官方具体文件发现、选择和固定下载清单

[download_manifest.py](../planetary_workbench/download_manifest.py) 从已有检索产品的官方详情页提取真实归档锚点。白名单绑定当前 ShadowCam 观测或 LROC 同一相机观测，区分文件用途，同名 XML/LBL 配套关系必须同时出现在源页；不合成未发现的文件地址。HTML 限 4 MiB、单页最多 200 个文件，路径/组件长度和主机有限制，不接收客户端 URL。浏览/拉伸/有损金字塔明确标为显示用途。

新表 file_catalogs 保存不可变来源页快照信息，download_carts 保存按检索分组的当前选择，download_manifests 保存固定文件清单。仍使用 search.sqlite3，不变更任务 schema，也不向本地科学输入索引写入远端文件。多观测同 URL 去重、JSON 保留全部来源。选择和清单生成绑定已展示 revision，HEAD 检查条件更新，不覆盖并发选择。

HEAD 严格不读取正文，保存字节数或未知、ETag/Last-Modified、实际规范地址与时间，不视为内容完整性通过。每次最多 20 个并优先未查项；预算在逐项请求间核对。已证实两种明确重定向：ShadowCam 当前观测数字页到规范观测页（GET）；LROC 同一归档路径迁移到 NASA MCP（HEAD）。仅一跳并保持方法；额外跳转/换观测/任意主机均拒绝，防止 HEAD 被 urllib 改成 GET。

schema_version=1 的清单保留源查询/区域快照、来源页本地摘要、选定具体文件、可选目标目录和本地尚未检查/执行未开始状态。生成清单不要求本地清单或统一目录，不扫描或创建目标目录，导出只写用户选择的文本文件。数据位置注册/匹配与实际下载执行器后续独立实现；在线检索不依赖它们。

[files.js](../planetary_workbench/web/files.js) 提供逐产品选择、自动加入已列出的标签、远端体积检查、清单历史及 JSON/CSV 原生导出；与任务/检索 ID 及请求票据绑定，防旧请求覆盖新任务。真实桌面已验证完整流程和重开，209 项后端回归通过。

## 0.18：保存经纬直线环的候选关系与历史复核

[search_spatial.py](../planetary_workbench/search_spatial.py) 在普通非极区沿用 `stored_moon_lonlat_linear_rings_v1` 判断轮廓关系。GEOS 按保存的月球经纬直线环求交。普通区域和展开经度后的跨缝区域都沿边积分求球面积，汇总各部分并扣除孔洞，分母为检索快照中的研究区。完全包含计 100%，触及和不交计 0%，缺足迹和运算失败保留未知。旧记录仍按原值展示，显式复核后才更新。默认保留全部候选，几何覆盖率不反映地形遮挡、实际像元质量或来源截断。

几何先检查闭合、有限数字、坐标范围、接缝、触极、顶点/环预算与拓扑，不自动修复。单次源顶点和逐项耗时有预算，未检查项保留原因。检查绑定记录内 region_snapshot，保存方法、几何摘要、库版本和检查时间。旧记录需显式调用 review-region 补查，禁止客户端提交替换区域；无快照时保留未知。

[online_search.py](../planetary_workbench/online_search.py) 条件写入原 document，防止重检覆盖其他窗口的新文档；勾选单独写 selection，重检不覆盖并发选择。关系筛选影响显示，不取消隐藏选择，导出和地图继续使用所有勾选项，界面说明此含义。CSV 附关系、方法及几何摘要。

[map.js](../planetary_workbench/web/map.js) 新增源足迹视野定位，仅改变 view，保持规范研究区原样。真实 ShadowCam 桌面验收验证区域查询、关系筛选、定位、保存依据不变和重开；完整 193 项回归通过。原生桌面退出警告的历史问题未因本次验收通过而宣称修复。

## 0.17：固定来源月球观测检索与独立结果存储

[online_search.py](../planetary_workbench/online_search.py) 适配 [SER Data Portal](https://data.im-ldi.com/mds)，仅允许 ShadowCam PDS / LROC NAC EDR/CDR 两个明确的月球数据集。[ShadowCam 官方归档](https://shadowcam.im-ldi.com/archive) 推荐此门户。请求字段依据门户公开的 [配置](https://data.im-ldi.com/mds/config) 和 [前端请求实现](https://data.im-ldi.com/javascripts/metaDataSearch.js)；它不是本项目控制的版本化接口，上游结构变化必须明确失败。实时查询只访问固定 HTTPS 接口，响应有体积限制，拒绝重定向、非有限 JSON 和不匹配数据集。

检索条件冻结到已保存任务版本。区域仅发送已保存研究区外接矩形，日期过滤观测开始时间，关键词沿用来源全文检索，不宣称精确 ID 或任意多边形过滤。源服务每次最多返回 5000 条，本地每页 50 景。[search_batches.py](../planetary_workbench/search_batches.py) 在总数超出单次实收量时按 UTC 开始时刻切分闭区间，相邻区间相隔一微秒。临时 SQLite 库按产品键合并父批和子批，数量不符则标为部分结果。WKB 足迹源自明确月球数据集，EWKB SRID 仅为传输标记，不进行地球投影转换；跨接缝/触极等不支持几何不绘制，不计算覆盖率或质量。

同一数据目录内新增 search.sqlite3，与任务/本地影像索引分开，避免将远端结果注册成可执行本地输入。每次查询保留独立 UUID、任务版本、区域/条件快照、源响应摘要及原始产品字段，结果不覆盖其他检索。勾选更新用写事务，验证产品归属，历史列表按任务检索。文件连接显式关闭。首批失败不创建记录。已有可用结果的后续失败单独标为不完整。整体备份仍复制整个 .state。

[search_index.py](../planetary_workbench/search_index.py) 将分批查询按景写入 search_scenes，每 500 景复核一次，保存各成员原始记录、可排序字段及来源顺序。只有完成合并、复核后才在同一事务发布检索和索引。历史单次响应仍从原格式加载。大结果分页先排行号，再读取当前页和勾选足迹。分批清单保存各次查询地址、响应摘要及合并摘要。补全使用旧区域快照另存新检索，未变更旧清单。

[search.js](../planetary_workbench/web/search.js) 提供条件、历史、分页、跨页选择、详情和 CSV；请求票据及任务/检索 ID 防止旧请求覆盖新界面。地图独立青色检索图层，不替代本地黄色输入足迹。来源页仅白名单官方路径，由真实点击在系统浏览器打开；不允许 WebKit 导航到任意外部页面。元数据详情及 CSV 清单始终保留未评估质量状态，不触发下载、相机或生产脚本。

真实 ShadowCam 桌面闭环、LROC 实时元数据，以及 185 项完整后端回归通过。原有原生桌面退出警告尚未定位；检索功能验收与此关闭稳定性问题分开记录。

## 0.16：固定月球样例与真实 ShadowCam 正向验收

[lunar_camera_example.py](../planetary_workbench/lunar_camera_example.py) 从固定 ISIS 仓库提交下载单个 80,559 字节样例，校验固定 SHA-256 后原子发布，已有缓存校验后离线复用。CLI 使用工作台共享诊断锁，只执行已有 campt 的只读单点诊断，记录原始来源、输入未变检查、工具签名和单点报告，不修改任务库、处理环境或原 ISISDATA。样例文件损坏时拒绝覆盖，不自动重新初始化。

[labels.py](../planetary_workbench/labels.py) 支持含负 NAIF 编号的键、集合内未加引号内核路径的连字符续行；ShadowCam Archive/PDSIdentifier 与原 ProductId 同时作为产品标识来源，冲突仍不采用。真实原始头部为 [shadowcam_label.pvl](../tests/fixtures/shadowcam_label.pvl)，不会把二进制测试影像打包到源码。

真实样例来自 [ISIS ShadowCam 相机测试](https://github.com/DOI-USGS/ISIS3/blob/96ff9a2776df9278cf8cc5ba71f1cbd1f080020d/isis/tests/ShadowcamCameraTests.cpp) 及其 [CameraFixtures](https://github.com/DOI-USGS/ISIS3/blob/96ff9a2776df9278cf8cc5ba71f1cbd1f080020d/isis/tests/CameraFixtures.cpp)。该测试数据仅一行、ShapeModel=Null 且含欠曝光/损坏标志，只用于模型接口的正向验证。首次真实中心点纬度约 −87.73355437°、东经 −78.55924360°，不作为独立定位精度真值。

172 项完整回归通过，真实 WebKit 增加严格的月球 ShadowCam 成功断言；测试仍全部使用临时任务库及公共样例副本。相机准备、全景时段覆盖和科学执行器继续独立开发。

## 0.15.1：真实 campt 的 PVL 报告兼容

[labels.py](../planetary_workbench/labels.py) 支持 ISIS 未加引号赋值的末尾连字符续行，只拼接已经开始的赋值，保留负数与引号中的连字符。[camera_diagnostic.py](../planetary_workbench/camera_diagnostic.py) 在组报告末尾补文档 End 后调用原有有界解析器；缺失组结束、未闭合集合、错误单位和非中心点仍拒绝。文件标签读取继续要求真实 End。

原始真实输出保存为 [mgs_campt.pvl](../tests/fixtures/mgs_campt.pvl)。已有公共 MGS 独立内核缓存的真实 campt 复验通过，样例副本摘要和 mtime 未变；164 项完整回归无跳过。集成测试可用 PLANETARY_TEST_ISIS_EXPECT_SUCCESS=1 强制要求真实成功；未设置时保留原缺核失败路径测试能力。样例目标是火星，不用于月球科学任务准备就绪判定。本轮无新增下载或生产数据/环境配置变更。

## 0.15 增量：精确缺核修复与来源查询修正

[isis_download.py](../planetary_workbench/isis_download.py) 复用安装内 rclone.conf。修正上游包装器对 size 多传 destination 的接口不匹配，直接用固定 rclone 参数查询单一来源，并检查实际退出码。普通组过滤表只作 AST 字面量解析；不 import/eval 下载脚本。

任务修复仅来自已保存且仍匹配的缺核诊断，限定 base/kplo 明确文件。以新目录分支和只读链接构建覆盖层，精确 size/copyto/体积/本地摘要与中心点复验后才启用；既有数据和 CUB 不写入。profile.lock 承担配置原子条件更新，工具/配置/包构建签名纳入指纹，诊断 UUID 防止后台覆盖新报告。

隔离回归验证成功/失败/并发配置/并发报告/原缺项已补齐/越界等路径。真实网络仅在临时目录查询并下载官方 naif0012.tls（5257 字节，KPL/LSK、本地 SHA-256 记录），未执行真实任务组修复。完整修复的相机成功分支仍是模拟夹具，不扩张为 ShadowCam 科学质量验收。

## 0.14 增量：有界只读相机单点诊断

[camera_diagnostic.py](../planetary_workbench/camera_diagnostic.py) 验证内嵌 CUB 标签和输入属性，固定查询显式几何中心，解析唯一 GroundPoint 数值及单位，失败同样持久化具体日志；不以退出零/文件存在判断成功。精确指定中心是为避免 ISIS SetCenter 的默认 N/2 与几何中心 (N+1)/2 差半像元。

[camera_probe.py](../planetary_workbench/camera_probe.py) 是独立资源限制 wrapper，用 execv 启动固定 campt，没有 shell、用户命令或生产脚本。campt 上游输入 Cube 以 r 打开；它可能读取中心像元。没有写回、spiceinit 或重投影。

[diagnostics.py](../planetary_workbench/diagnostics.py) 给 GDAL 和相机请求统一跨窗口 flock，并由实际子进程继承；不用线程环境下危险的 preexec_fn。原始报告/输入属性/标签摘要/工具版本记录用于历史追溯，不能视为完整科学依赖冻结或全景覆盖证明。

本机公共 ISIS MGS 示例副本真实返回缺 mgs_ab1.bsp；输入副本内容与 mtime 不变。未运行生产相机流程，成功路径用标明模拟的报告夹具。参数依据本机 ISIS 10.0.0 XML；只读与中心默认依据 [campt 源码](https://raw.githubusercontent.com/DOI-USGS/ISIS3/dev/isis/src/base/apps/campt/campt.cpp)、[CameraPointInfo](https://raw.githubusercontent.com/DOI-USGS/ISIS3/dev/isis/src/base/objs/CameraPointInfo/CameraPointInfo.cpp)。

## 0.12 增量：完整区域拓扑与实际 PSR 验收

[complex_regions.py](../planetary_workbench/complex_regions.py) 延伸现有月球区域模型为 Polygon 空洞和 MultiPolygon，使用 Shapely/GEOS 校验最多 2048 顶点、32 环；旧小型单环仍可使用标准库路径。不自动修复或简化。跨缝与环极规则已在 0.21.0 增量更新。SHP 验证包含树与 ESRI 环方向，保留洞内岛屿；精确零长度边规范化单独记录，原组件摘要不变。

前端草稿以 parts/holes 保存，选定环的表格操作和全图 Modify 均更新完整区域，撤销/重做及来源不丢弃其他环；地图和产品足迹支持完整 MultiPolygon/洞。导出 JSON/SHP 经过同一完整几何验证，SHP 按外/内环方向输出，重新导入用拓扑等价验证。

只读验收实际共享 PSR 文件（4 部分、654 原记录点）：保留四个部分，精确规范化四个重复闭合点后 646 个独立顶点；临时库保存及 SHP 导出再导入拓扑相等，原始五个组件摘要和 mtime 未变。该文件仍是 PSR，不扩张解释为完整陨坑，也未处理生产影像。

依据：[Shapely 合法性 API](https://shapely.readthedocs.io/en/stable/reference/shapely.is_valid.html)。新增依赖仅在项目 .venv，原科研环境不变；本机新增 Shapely 2.1.2 / NumPy 2.5.4。

## 0.11 增量：参考地形准备与独立 GTiff 头部检查

[raster_probe.py](../planetary_workbench/raster_probe.py) 由已接入处理环境的 Python 独立执行，仅导入 GDAL 和标准库，不导入生产脚本；固定只读 GTiff，关闭 PAM/目录旁文件/网络，临时工作目录和 HOME、禁写字节码、单线程、8 MiB GDAL 缓存、CPU/超时/输出限制。只取空间/波段头部，不读像元或算统计。本机用现有 GDAL 3.12.2 验证小型合成 TIFF，无额外依赖安装。

[raster_metadata.py](../planetary_workbench/raster_metadata.py) 检查单波段数值/北向上网格/像元比例偏移/明确受支持月球 CRS；保存摘要前复核属性和并发索引。高程单位和球体基准单独由用户声明，结构候选与科学质量分开。任务 schema 5 保留 reference_dem，输入归属在保存时校验；旧 API 省略字段保留原绑定，显式 null 清除。

参考地形正射依赖外部 DEM 节点；指定 DEM DOM 复用该分支，立体新 DEM 分支独立。参考产品从影像输入规划排除。头部就绪仍显示覆盖/像元/相机/质量待核验，科学执行仍未接入。分支保留 DEM 的未勾选引用及配置，不继承影像选择。旧快照仅新增空 reference_dem 时用等价比较保留当前性，原快照和摘要不变。

依据：[GDAL Raster API](https://gdal.org/en/stable/api/python/raster_api.html)。只读结构验证不扩大为科学输入审计或地形精度认证。

## 0.9 增量：月球投影反算和边界采样

[projected_regions.py](../planetary_workbench/projected_regions.py) 仅为已验证月球球体的受支持原生投影建立源投影与其自身 geodetic_crs 的正反变换，不跨天体/基准。GIS X/Y 顺序固定，禁止 ballpark。先检查有限值与 1 mm 往返，再按原始投影直线的分数点检查经纬线性近似，超 1 m 采样容差或 10 km 段长则二分。预算不满足时拒绝，不简化输入；经度跳变和极点继续由当前模型明确阻止。

来源记录保留米制输入声明、原 PRJ、操作/库版本、原坐标摘要、顶点数量及实际误差。旧 0.8 经纬来源记录无需迁移。界面根据预览切换确认文本并禁用不适用的经度范围选择。用南北极 A/B、假东/北移、独立球体解析式、额外边界分数样本、等距圆柱、损坏/超预算/触极/接缝验证；真实桌面另验证投影 SHP 保存和来源。

技术依据：[PyProj Transformer](https://pyproj4.github.io/pyproj/stable/api/transformer.html)、[PROJ Stereographic](https://proj.org/en/stable/operations/projections/stere.html)。容差仅用于数值检查和有限采样，不能扩张为科学精度。

## 0.8 增量：SHP 上传检查与来源追溯

[shapefiles.py](../planetary_workbench/shapefiles.py) 在内存中读取有限上传组件或 ZIP，不接受任意路径/URL，不写解压文件。先校验二进制文件长度、记录边界、点数/分环、索引与属性数量，再交由 PyShp 读取。PyProj 解析 PRJ，检查月球标识、1737400 m 球体、二维经纬坐标、角度单位、方向和本初子午线。本版不转换投影坐标。

检查与导入分两步，使用同一份上传字节；预览编号与属性后显式选择单环要素，后端导入时重做所有校验，不信任前端预览。几何复用月球 GeoJSON 检查，原经度约定保留。组件摘要、PRJ、要素和属性摘要存入任务区域，后续保存依据几何摘要重算编辑标记，历史/分支沿用既有机制，无数据库迁移。

依赖只装于项目 `.venv`（系统 site-packages 可见，以复用 GTK/Pillow），原科研环境不变。[准备脚本](../scripts/setup_regions.py) 使用已核对摘要的固定 pip wheel 和固定区域依赖版本；成功验证桌面与解析器后写入就绪标记。启动器优先采用该解释器，未准备时回退系统 Python；可选模块懒加载，缺少区域依赖不会阻止原功能启动。

技术依据：[PyShp 官方说明](https://pypi.org/project/pyshp/)、[PyProj CRS API](https://pyproj4.github.io/pyproj/stable/api/crs/crs.html)。所有当前限制见 [数据格式](./DATA_FORMATS.md)。

## 0.7 增量：有界标签识别与审计失效

[labels.py](../planetary_workbench/labels.py) 实现常用 ASCII PDS3/ISIS PVL 子集，按作用域提取字段，保存原文及字段位置；读取文本上限 256 KiB，不解码像元、不执行标签内容、不跟随文件指针。多个分离标签或指针不匹配时拒绝。标签只表达来源声明，不能代替相机和科学质量验证。

目录导入保留原有“不打开影像”的边界；显式标签读取才访问头部。读取前后核对属性，并用旧索引和 JSON 条件更新，防止并发导入被覆盖。用户 JSON 优先保留，标签原始字段和冲突单独记录；工作流用原标签提示非月球输入。列表去掉原文，审计引用只查询小型 label_review，避免全量加载来源内容。

显式读取后的属性签名加 `labels-v1:` 版本，包含相邻标签候选。旧记录仍兼容，不迁移数据库。页面检查与 worker 复用同一签名函数；标签变化会导致 metadata_changed，并阻止变化索引继续恢复旧运行。重新导入变化产品会清除旧标签摘要；未变化增量导入保持现有摘要。

格式边界与 API 见 [数据格式](./DATA_FORMATS.md)。技术依据为 [PDS3 标签标准](https://pds.nasa.gov/datastandards/pds3/standards/sr/Chapter05.pdf) 与 [ISIS 标签字典](https://isis.astrogeology.usgs.gov/7.1.0/documents/LabelDictionary/LabelDictionary.html)，仅用于已实现的文本结构及字段路径，不代表已适配所有产品。

## 0.6 增量：环境修复与原生极区高清瓦片

[environment.py](../planetary_workbench/environment.py) 负责只读发现、同一环境内的工具选择、安装版本与基础数据结构检查；不以可选测试库或不存在的版本命令判断安装失败。激活脚本只解析无控制流的安全字面量，不 source、不执行替换。

[dependencies.py](../planetary_workbench/dependencies.py) 将工作台专用 profile、工具签名绑定验证和补充日志独立存放于 `dependencies/`。启动验证仅用固定参数在临时目录执行帮助/版本命令。软件补充使用固定渠道和版本写新 prefix，数据补充先查询体积写新 ISISDATA；非目标数据组可链接旧目录，下载目标组独立。只有结构和启动检查通过才切换 profile，失败保留原配置。独立进程继承 flock；读取状态时识别已退出 worker 并持久化 interrupted，支持重试。未实现补充任务取消。

[lunar_tiles.py](../planetary_workbench/lunar_tiles.py) 使用 [固定注册表](../planetary_workbench/web/assets/lunar-wmts.json) 代理 NASA WMTS，拒绝自定义 URL 和越界瓦片。缓存记录来源与摘要、检验图像大小，用 flock 跨窗口复用，最多四个网络请求并发。NAC 的零值按元数据转透明，404 记录为无覆盖；网络错误单独提示。

[map.js](../planetary_workbench/web/map.js) 为全球和两极分别建立原生 WMTS 网格，显式使用月球半径 1737400 m。全球经纬分辨率从矩阵宽度推导，不套用服务中可能带地球尺度的 scaleDenominator。极区服务 EPSG 标记不完整，按 NASA 对应图层 FGDC 投影元数据绑定月球立体投影。两极视图仅加载对应 WAC/NAC，避免全球重投影在极点阻塞渲染。离线色彩图则在 canvas 内按月球立体投影反算采样，作为原生极区 ImageCanvas 绘制；不依赖跨极重投影三角网，视图切换会更换来源并丢弃过期加载结果。NAC 1 m 是原始栅格标称分辨率，当前服务最后一级约 4.18 m/像元；显示分辨率与科学定位精度分开说明。

## 0.5 增量：真实浏览底图及按需资源准备

[basemap.py](../planetary_workbench/basemap.py) 提供固定来源白名单、2K/4K 资源定义、尺寸/体积限制、状态与来源记录。2K 可用打包缓存，4K 从 NASA SVS 获取原始 TIFF 后由已有 Pillow 转为浏览 JPEG。原始文件及两者摘要保留于工作台数据目录，浏览副本不进入科学处理输入。

准备接口只接受资源 ID，不接受 URL、路径或命令。下载从 [NASA CGI Moon Kit](https://science.nasa.gov/svs/cgi-moon-kit/) 的原始文件地址发起。2K 浏览图按打包时的摘要校验，预览链接返回的压缩图不能代替原图。下载进程继承父进程已取得的 flock 文件描述符，父界面退出后锁和下载均继续。来源地址、ETag、If-Range 和 Content-Range 同时匹配才拼接部分文件。服务器忽略 Range 时从头写入。失败只保留部分数据，不发布可用缓存。首次来源未提供发布者校验清单时，只记录本地摘要，不宣称完成独立发布者验证。

缓存成功时核对浏览副本摘要并从回环接口提供 JPEG。显示偏好独立于任务科学配置，不因切换透明度或底图使任务版本失效；它们串行提交，文件原子替换使用唯一临时名以支持多窗口并发。

经纬数据仍采用月球参考球，栅格重投影的周期设置与研究区拓扑分别处理。OpenLayers 的 `metersPerUnit` 与 `getPointResolution` 使用显式月球公式，避免默认地球半径影响栅格采样。依据：[Projection API](https://openlayers.org/en/latest/apidoc/module-ol_proj_Projection-Projection.html)、[NASA CGI Moon Kit](https://svs.gsfc.nasa.gov/4720/)。

## 0.4 增量：属性状态与检查点恢复

schema 4 为产品新增最近文件检查状态、时间和说明，为运行新增恢复来源、检查数量及心跳时间；迁移在写事务中逐列检查，保留已有任务、产品和运行。

[filechecks.py](../planetary_workbench/filechecks.py) 统一页面检查与后台审计的判断，避免两套规则不一致。显式检查只访问文件属性和伴随文件签名，不打开影像。状态更新绑定原索引大小、时间及伴随签名，若索引并发更新，则旧检查不会覆盖新记录。查看单产品详情才加载其完整原始元数据，列表不加载这些原文。

[auditstate.py](../planetary_workbench/auditstate.py) 负责原子 JSON、fsync 和冻结快照的 SHA-256 绑定。检查点包含运行 ID、配置摘要和按输入顺序记录的结果前缀。恢复仅接受同一任务、配置仍一致且已失败/取消/中断的记录；新建运行保存父运行 ID。即便旧检查点绑定有效，仍复核文件属性后才记录 `reused_after_recheck`。

worker 每 50 个输入或约一秒保存进度，并在首项和结束时保存。进度是已检查数量，不是估算百分比。文件审计 worker 降低自身 CPU 调度优先级，不更改其他进程。原始审计与恢复审计互不覆盖，也不自动重跑科学程序。

恢复验收使用临时测试库的明确“中断状态夹具”；正式程序没有修改历史执行状态以伪装中断的接口。源文件变化、检查点损坏、配置变化、进程失踪和取消分别测试，不把文件存在当作有效检查点的证据。

## 0.3 增量：区域、目录、任务历史与独立文件审计

界面继续复用 WebKit；以固定版本的本地 OpenLayers / Proj4js 提供编辑与投影，该版尚不加载在线瓦片；0.6 已加入固定来源 WMTS。月球经纬度与南北极投影均显式使用 R=1737400 m。规范几何与显示几何分开，投影视图变化不改写保存的顶点。

```text
GTK → WebKit → 回环 HTTP → WorkbenchService
                              ├─ TaskStore：任务、历史、分支、运行记录
                              ├─ Catalog：文件属性与伴随元数据索引
                              ├─ Workflow：参考 DAG 与不可执行原因
                              └─ JobManager → 独立 worker 进程
                                              └─ 只读输入文件属性审计
```

数据库 schema 3，包含 tasks、task_history、task_branches、products、task_products、runs。迁移使用 SQLite 写事务；原始科学文件仍在文件系统，工作台只引用路径。原始伴随元数据保留于数据库，列表移除原始大段内容，仅传递显示与足迹所需摘要。

配置历史并不包含输入选择的历史版本。因此从历史配置新建分支只继承配置，并记录父任务/版本，不继承当前输入或成果。独立审计运行另行冻结其实际输入选择及属性。

worker 用参数列表启动，固定为程序内部的文件属性审计，不接受任意命令。后台独立会话与进程组、文件锁和数据库活动状态共同限制每个工作台库只能运行一个审计。取消前核实 /proc 启动时间、命令参数与进程组；排队阶段仅记录取消请求，避免信号早于 worker 安装处理器。

窗口关闭只关闭界面和其本地 API，不终止独立 worker。新界面读取持久运行状态并核查实际进程；丢失进程标记 interrupted，不因文件存在就当成成功。报告原子写入后登记数据库，查看报告时比较实际文件与记录；不把执行完成、报告完整与科学质量混为一谈。

这个执行目标只检查路径存在性/大小/修改时间。科学适配器、计算进程资源调度、检查点、工具版本冻结、输出复用和科学质量状态仍未完成，不能用本实现声称已完成阶段 C。

相关模块：[catalog.py](../planetary_workbench/catalog.py)、[importers.py](../planetary_workbench/importers.py)、[workflow.py](../planetary_workbench/workflow.py)、[jobs.py](../planetary_workbench/jobs.py)、[worker.py](../planetary_workbench/worker.py)、[map.js](../planetary_workbench/web/map.js)。

## 0.1 初始选型记录（历史）

日期：2026-11-01，首版 0.1.0。

## 本次选择

使用 **Python 标准库后台 + HTML/CSS/JavaScript 界面 + GTK 3 / WebKitGTK 桌面宿主**。先不用前端构建工具和第三方 Python Web 框架。界面代码集中在 `web`，没有科学处理规则或命令拼接。复杂地图后续可逐步采用 TypeScript 与成熟投影库。

这属于交接文档候选 A 的轻量原型；桌面封装采用本机已有 WebKitGTK。Linux 宿主不要求在 Windows 上复用，应用接口与领域模型供未来 Windows 界面复用。

## 选型依据与最小验证

1. 本机 Python 3.14.4、GTK 3.24、WebKit 2.52 可用；PySide6 / PyQt6 在开发沙箱中未找到。
2. 文件系统只剩约 3.2 GiB，内存与交换区已有占用，存在真实科研处理进程。优先复用现有组件，减少额外下载与后台资源占用。
3. 沙箱中 `Gtk.init_check()` 无法连接显示；系统 Python 在宿主图形会话中返回成功。宿主默认 `python3` 为其他环境，缺少 `gi`，因此启动器明确选择系统 Python。
4. 已验证 WebKit 加载本地页面、呈现二维经纬网格和矩形、创建任务、保存区域和打开环境报告。
5. 后台已在不导入 GTK 的测试中独立处理领域验证、数据库及 HTTP 接口。

未对未安装的 Qt/Electron 做性能比较，也未声称地图原型已验证极区投影或真实底图。引入真实底图与投影库之前，需补已知坐标和极区案例。

## 边界

```text
GTK 桌面宿主 → WebKit 界面 → 本地 HTTP API → WorkbenchService
                                                  ├─ TaskStore → SQLite
                                                  ├─ 月球区域验证
                                                  └─ 只读环境检测

后续：工作流服务 → 独立执行器 → ISIS / ASP
```

- [domain.py](../planetary_workbench/domain.py)：输入验证与月球区域模型。
- [store.py](../planetary_workbench/store.py)：SQLite 事务、配置版本冲突检查。
- [service.py](../planetary_workbench/service.py)：应用服务及真实能力声明。
- [environment.py](../planetary_workbench/environment.py)：快速、只读、明确验证边界的检测。
- [server.py](../planetary_workbench/server.py)：本机接口、请求认证与静态资源白名单。
- [desktop.py](../planetary_workbench/desktop.py)：窗口、导航限制、关闭确认和桌面验收。
- [web/](../planetary_workbench/web/)：页面、交互与坐标网格预览。

数据库 `user_version=1`，未来版本需要显式迁移。配置 revision 用于并发保存保护，**尚不是科学运行的冻结配置或参数分支**。执行和质量状态分别固定为 `not_implemented` 和 `not_evaluated`，不显示虚假的处理成功。

本机 API 的令牌与来源检查是本地边界保护，不是可对公网暴露的认证系统。科学文件位置映射尚未设计；当前数据库路径配置不代表已经完成成果存储层。

## 未来执行器前必须补齐

在启动任何科学处理前，先建立独立后台生命周期、进程组与取消、资源预算、独占锁、冻结运行配置、依赖 DAG 及失效传播、输出完整性验证、恢复与质量状态。本版不添加会假装执行成功的模拟运行按钮。

先只读提取生产脚本规则；不导入有启动副作用的生产主脚本，不自动激活或修改 `asp37`，不把科研目录当作工作台数据库或开发测试目录。
