# 本地索引与区域格式

目录导入登记影像属性，读取相邻的 PDS4 观测 XML 和可选的用户 JSON。PDS3 / ISIS PVL 标签可从产品行显式读取，GeoTIFF 另有头部检查。标签和用户字段均未经科学验证。

## 独立命令

GET `/api/tasks/<task>/commands` 返回当前科研环境、任务输入和条目列表。条目的 `engine` 为 `ISIS`、`ASP`、`custom` 或 `workflow`，`runnable` 和 `reason` 表示运行资格。以下路径均相对此命令接口。

- GET `/detail/<name>` 读取详情。参数按 `mode` 接受任务输入 ID（`input`，多文件用有序数组）、文件名或前缀（`output`）、本任务已有命令运行 ID（`run`）或字符串值（`value`）。ASP 的 `flag` 标明命令行选项，`preset` 是省略字段时工作台会传入的值，`default` 用于说明程序默认行为。`blocked` 字段带有原因的参数只可查阅。
- POST `/preview` 提交 `{"name":"hillshade","params":{"IMAGE":"<输入 ID>","OUTPUT":"shade.tif","AZIMUTH":"315"}}`。POST `/start` 提交相同内容并在顶层附上预览返回的 `token`。修改参数、输入或运行环境后需重新预览。
- GET `/history` 读取作业与成果。POST `/<run>/cancel` 提交空对象停止作业。POST `/<run>/register` 提交 `{"name":"shade.tif"}` 登记可导入的成果。平差和特征匹配用 `ADJUSTMENTS`、`FEATURES` 选择上游运行，无需手动登记修正文件和特征文件。

- POST `/custom` 提交 `{"spec":{...},"replace":false}` 注册程序。可参考[示例定义](custom-image-sha256.json)。更新同名定义时使用 `replace=true`。POST `/remove-custom` 提交 `{"name":"custom_image_sha256"}` 移除定义和关联的参数预设。普通配套文件参数的模式为 `file`，仅接受本机绝对路径。内建 `matchcrater` 使用 `directory` 选择可选检测表目录，多对调用按顺序列在 `argvs`。
- GET `/<run>/table/<name>` 返回自定义程序已发布 CSV 的 `headers`、`rows`、`truncated`。文件须为 UTF-8 且不超过 32 MiB，预览最多 1 MiB、100 行、100 列。
- 检测命令可提交 `{"name":"yolo_crater","params":{"IMAGES":["<影像 ID 1>","<影像 ID 2>"],"CONF":"0.3","DRAW":"true"}}`。IMAGES 接受 1–64 景。成功记录的 `detections` 依次包含输入 ID、原文件名、工作文件名、原图 SHA-256、对应的 CSV、可选 PNG、候选数及实际设备。CSV 表头固定为 `id,x,y,w,h,conf,r`，详见[检测表约定](CUSTOM_COMMANDS.md#检测表)。
- GET `/<run>/image/<name>` 返回当前任务 YOLO 已发布且通过校验的标注 PNG。最长边 2048 像素。像素坐标以检测表为准。
- 匹配命令可提交 `{"name":"matchcrater","params":{"IMAGES":["<影像 ID 1>","<影像 ID 2>"],"DETECTIONS":["<检测运行 ID>"]}}`。IMAGES 接受 2–12 景，DETECTIONS 为 1–12 个本任务已成功的检测运行 ID，和 CSV_DIR 互斥。每景须恰好命中一份检测表。GET `/detail/matchcrater` 中该参数的 `option_details` 提供可选记录和原图 ID 列表。未选择记录时仍可指定目录或自动查找外部表。

## 自定义命令流程

以 `/api/tasks/<task>/commands/pipelines` 为起点，GET 列出模板。POST `/save` 接受 `id`、`version` 和 `recipe`，新增时用空 ID 和版本 0。POST `/remove` 只接受 ID 和版本。流程定义包括 `title` 和有序数组 `steps`，每步由 `name`、`params` 和 `bindings` 组成。绑定类型包括 `each`、`all`、`input`、`step`、`group` 和 `run`。其中步骤和输入索引从 0 开始。

POST `/import` 接受 `path`、`recursive`，返回本次成功登记的 ID 和任务目录。POST `/preview` 接受 `recipe` 和有序影像 ID 列表 `ids`，POST `/start` 追加预览返回的 `token`。输出记录包含展开后的调用编号 `step`、模板内编号 `step_no`、批次 `batch` 和原文件名 `original_name`。流程记录、停止和成果登记复用独立命令接口。

## 任务回收站

POST `/api/tasks/<task>/delete-preview` 提交空对象，获得 10 分钟有效的预览和各类可移动及保留数量。POST `/api/tasks/<task>/delete` 只接受 `token`、`confirm=true` 和 `categories` 数组，空数组只归档任务。GET `/api/deleted-tasks` 列出归档记录。POST `/api/tasks/<task>/restore-deleted` 需要 `confirm=true`。POST `/api/tasks/<task>/purge-deleted` 另需匹配本次归档时间 `deleted_at`，只处理归档清单中的文件。

## 控制网

本机会话以 `/api/tasks/<task>/control` 为起点。GET 读取任务输入、环境和历史，POST 接受有序的 `ids` 与可选的 `options`、`filters`。GET `/runs` 轮询运行。POST `/<run>/cancel` 停止构建。POST `/<run>/filter` 接受 `base_version`、`filters`、`excluded` 点号数组和布尔 `save`。预览返回空版本号，另存产生独立版本，保留父版本。

GET `/<run>/<version>` 读取筛选结果，后接 `/export.json` 或 `/export.csv` 导出。GET `/<run>/image/<index>` 读取预览。文件位于数据目录的 `control/<task>/<run>/`。运行级 `source/matches.json` 每行记录左右特征号、左右列行、近邻比与双向偏差。筛选版 `versions/<version>/network.json` 中索引和像元中心从 0 起算。

- `images` 与输入顺序一致。`points[].measures` 每行是影像索引、列、行。`pairs[].matches` 每行依次为左列、左行、右列、右行、近邻比、偏差、保留点号、剔除原因。未能拟合时偏差为空。手工排除的量测随分支累积在 `excluded_measures`。
- `summary` 包含保留点、量测、候选及直接匹配数量、连通组、偏差统计和提示。CSV 为带 BOM 的 UTF-8，按保留量测逐行导出，`sample_1based` 和 `line_1based` 从 1 起算。
- 选择至少两景后，可在「控制网 → 构建 → 用已有原像量测构网」下载 `control-measures-template.csv`。模板列出文件名和本地影像 ID。填写实测列、行，同一点用相同的 `point_id`，不同点换号。每景至少有一次量测。普通同名点至少两景，单景限有完整外部三维地控的点。
- 量测表按 `purpose` 区分拟合 `fit`、调参 `tune`、终检 `check`，有权重的记录保留列行标准差 `sigma_x`、`sigma_y` 和相关系数 `rho`。仅导出当前启用且有效的量测。保留原控制网版本以查看停用记录、编辑锁和历史。
- 三景及以上的同名点应保留 `direct_image_ids` 和 `reference_image_id`。前者以半角分号分隔直接对端的本地影像 ID，同一连接的两景必须互相列出。后者标明该点的参考景。没有这两列的普通表及旧表按同一点第一行的影像连接其余各景，排序前请先核对行序。

## 月球影像处理

本机会话接口以 `/api/tasks/<task>/production` 为起点。GET 根路径读历史，GET `/inputs` 返回本任务的文件引用。POST `/plan` 提交 `mode` 和有序的 `image_ids` 及下表参数。POST 根路径只接受 `{"options": 原方案参数, "hash": 预检摘要}`，启动前重新检查。

| 目标或适用范围 | 参数 |
|---|---|
| `calibrate`、`camera` | 定标或 CDR 转换、相机检查，无输出投影参数 |
| `geometry`、`ortho`、`dom`、`dem`、`stereo_dom`、`mosaic` | `resolution_m` 以米为单位，`stereo_dom` 另传 `dem_resolution_m` |
| 需要相机时 | `confirm_calibrated` 确认 ShadowCam 定标状态，`nac_spice` 明确允许 LRO 核查询和下载 |
| 双景 | `matching` 取 `asp_bm` 或 `asp_mgm`。可选布尔 `bundle`。自动外扩 `auto_margin` 与两组手动 `windows` 互斥，均省略为全幅 |
| 控制网平差 | 可在全幅且 `bundle=true` 时传 `control_network` 对象，仅含同一任务的 `run_id` 和 `version`。平差输入须为有相机表的定标 CUB |
| 镶嵌 | `blend` 取 `mean` 或 `first`，`mosaic` 还需 `confirm_ortho=true` |

GET `/<run>` 读快照、状态、已完成步骤、`invalid_steps` 及日志尾部。POST `/<run>/pause`、`/cancel`、`/resume` 和 `/<run>/<step>/register` 使用空对象。GET `/<run>/<step>/preview.png` 仅返回已验证的预览。

运行目录的 `snapshot.json`、`state.json`、`commands.log` 及 `results/<step>/step.json` 分别保存冻结计划、控制状态、命令日志及成果清单。每项清单含文件属性、SHA-256 和角色。详见[月球影像处理指南](LUNAR_PRODUCTION.md)。

## 在线检索、下载与本地关联

以下 JSON 接口使用本地会话令牌，路径以 `/api/tasks/<task>` 为起点。记 `S` 为 `/searches/<search>`。旧检索记录在主动复核前不补写覆盖率。空值表示当前没有可用结论。

| 操作 | 接口 | 内容 |
|---|---|---|
| 筛选检索结果 | `GET S` | 支持 `offset`、`q`、`relation`、`min_coverage`（0 至 100）、`order`（`source`、`coverage`、`resolution`、`newest`、`size_asc`、`size_desc` 等） |
| 查看归档大小 | `POST S/file-sizes` | 仅传 `product_id`（当前行的 `id`）查询主影像，或仅传 `catalog_id` 查询具体文件列表。单次最多检查 20 个文件 |
| 复核冻结区域 | `POST S/review-region` | 仅接受 `{}`。每项 `region_relation` 记录关系、使用的方法与区域摘要，极区可附 `overlap_m2`、`coverage_percent`。`spatial_review` 包含面积、采样规则和统计 |
| 批量预览 | `GET S/batch-files` | 返回已按标识排序的 `ids`、`selection_sha256` 和 `batch_size` |
| 批量加入 | `POST S/batch-files` | 传入 `selection_sha256`、`expected_revision`、从 0 开始的 `offset`、`count`（1 至 5）、布尔 `include_labels` 和 `variant`（`raw`、`calibrated`、`map_projected`、`browse`）。按 `results` 的实际长度推进，`stopped` 有值时停止 |
| 清空当前选择 | `POST S/clear-cart` | 仅传 `expected_revision`，保留历史清单 |
| 读取已保存清单 | `GET S/manifest?id=<manifest>` | `schema_version=1`。保留查询条件、区域、来源、文件相对路径、检查依据和保存时状态 |
| 创建下载 | `POST /downloads` | 传入 `search_id`、`manifest_id`、`target_directory` 和可选的 `file_ids`。省略列表表示全部，空数组与 null 均拒绝。目标为空时使用清单已指定的目录 |
| 读取下载 | `GET /downloads`、`GET /downloads/<job>` | 前者列出当前任务全部批次，运行中优先，可按 `manifest_id` 筛选。指定 `overview=1` 时，第 50 批后的非活动批次只返回 ID、时间、状态和目录。后者含完整 `files` |
| 控制下载 | `POST /downloads/<job>/<action>` | 仅接受 `{}`。支持 `pause`、`resume`、`cancel`、`retry`、`verify`、`import`。离线复核的恢复仍然离线 |
| 登记位置 | `GET /locations`、`POST /locations` | 新增传 `path` 和布尔 `recursive`。修改另带 `id`，移除仅传 `remove` 对应位置 ID |
| 查询与匹配 | `GET S/local-files?manifest_id=<id>`、`POST S/local-files` | GET 只读记录。POST 仅传 `manifest_id` 才扫描。`status` 为 `not_checked`、`partial` 或 `checked` |
| 确认关联 | `PUT S/local-files` | 传 `manifest_id`、`scan_id`、`expected_revision` 和 `choices`，后者从文件 ID 映射到候选 ID。null 解除已确认关联 |
| 登记关联影像 | `POST S/import-local` | 仅传 `manifest_id`。新引用默认不勾选 |

`download-report.json` 记录下载状态与核对依据。批次状态为 `queued`、`running`、`paused`、`cancelled`、`interrupted`、`failed`、`completed`。`request` 表示尚未处理的停止请求。`mode` 区分 `download` 与 `verify`。每个文件的 `verification` 区分 `not_checked`、`failed`、`size_local_sha256`、`http_sha256` 和 `pds4_md5`。`sha256` 为完整文件的本地回读依据，`prefix_sha256` 为断点证据。`quality_status` 保持 `not_evaluated`。

**文件大小**　`GET S` 的每行提供 `size_estimates`，以 `raw` / `calibrated` 区分各版本的估计字节数。缺少维度时省略对应项。NAC 读取行数、列数和采样位数。ShadowCam 仅对已识别的 3144 列布局估算，原始影像为每像元 1 字节，定标数据按 3072 列、每像元 4 字节估算。排序使用最小估算值，未知排在最后。新建分批索引在 `search_scenes.min_bytes` 保存该排序值。旧记录保留原始快照，按需从元数据计算。

如有 24 小时内的有效归档记录，分页响应附带 `size_files`，按文件列出 `id`、`filename`、`role`、`bytes`。查询只写独立缓存，不改勾选、清单版本或已提交的下载任务。具体文件的 `estimated_bytes` 仅供显示。归档 `bytes` 和下载 `total_bytes` 未知时保持空值，`known_bytes` 不累计估算值。文件校验、磁盘空间核对和断点续传均不得使用估算值。

匹配记录中的 `basis` 区分 `name`、`name_size`、`size_mismatch` 和 `download_record`。`attrs` 依次存放设备号、inode、字节数、修改和状态变化时间（纳秒）。关联保存在任务与归档文件 ID 下，同一任务中包含该 URL 的清单可复用。它不改变本地输入原有的勾选或审计结果。

## ShadowCam 采样记录

`POST /api/tasks/<task>/products/<product>/camera-sampling` 只接受 `{}`。`metadata.camera_sampling` 和 `metadata.camera_diagnostic` 分开保存。`shadowcam-sampling.json` 导出采样时的输入属性、标签摘要、工具路径与版本、原始报告、有效点和错误。记录含本地路径，分享前请检查。

- `isis.points` 的 `sample` 和 `line` 从 1 开始。有效点包含东经、行星中心纬度、局部半径及列行分辨率，失败点含 `error`。
- `asp.points` 从 0 开始，记录 `x`、`y`、`max_error_px`。每点取双向残差模的较大值，汇总最小值、最大值与均方根。采样位置独立于 ISIS 列表。
- `status` 为 `measured`、`partial` 或 `failed`。ASP 还可能为 `unavailable` 或 `skipped`。报告为历史测量，不据此宣告科学质量通过。

## 产品伴随元数据

影像为 `example.IMG` 时，伴随文件命名为 `example.IMG.meta.json`。单个文件不超过 256 KiB，UTF-8 JSON 对象。以下是字段示例，不是实际观测数据：

```json
{
  "mission": "由用户填写",
  "instrument": "由用户填写",
  "product_id": "由用户填写",
  "level": "由用户填写",
  "observed_at": "2026-01-01T00:00:00Z",
  "resolution_m": 10,
  "source_url": "",
  "coordinate_system": {
    "body": "Moon", "radius_m": 1737400,
    "latitude_type": "planetocentric", "longitude_direction": "east",
    "longitude_range": [-180, 180], "projection": "equirectangular", "units": "degree"
  },
  "footprint": {
    "type": "Polygon",
    "coordinates": [[[10,-85],[20,-85],[15,-80],[10,-85]]]
  }
}
```

各字段可省略。提供足迹时必须同时提供受支持的月球坐标定义；不能用示例中的数字代替真实影像足迹。字符串上限 2048 字符；分辨率必须为正数。无效伴随文件会报告问题并跳过本次索引更新，不把它标记为已验证。

不计算或导入用户声称的校验值作为“已验证”；当前校验状态始终为 `not_computed`。修改原文件的大小/修改时间或伴随元数据属性后，再次导入会更新索引。修改后又恢复相同大小和时间可能无法被属性索引发现，需要后续完整校验能力。

## PDS4 观测 XML

在“本地输入”中可以导入影像、影像目录或一份 XML。下载后登记和已有文件关联也会查找 XML。对于 `example.cub`，自动候选为 `example.xml`、`example.XML`、`example.cub.xml`、`example.cub.XML`。异名标签需要第一次直接输入 XML 路径，后续复查沿用该关联。只有影像进入产品列表。多份候选、文件名不匹配、异常 XML 或字节数不符会返回问题并保留既有索引。

支持带 PDS4 核心命名空间的 `Product_Observational`。在每个 `File_Area_Observational` 内按 `File/file_name` 核对同目录普通文件，区分大小写。显式导入一份 XML 时，可分别登记多个文件区的受支持影像。最多 128 个文件区，每区唯一文件，不允许外部路径或标签、影像符号链接。只接受 UTF-8 或 ASCII，最多 4 MiB、32,768 个元素、48 层。拒绝 DTD 和实体声明，不访问网络或加载 XSD。归档下载核对仍按下载流程单独执行。

| 存储位置 | 内容 |
|---|---|
| `metadata.label_metadata` | `format=pds4`，来源路径、XML 字节数和 SHA-256、原文 `raw_label`、结构化值 `fields`、源字段路径 `field_sources` 及警告 |
| `metadata.label_metadata.pds4` | 文档树 `tree` 按顺序保留命名空间、属性、单位、重复元素和扩展字段。另存关联文件名、声明字节数、MD5 及文件区数量 |
| `metadata` | 逻辑标识、版本、任务、仪器、天体、起止时间、产品级别、轨道、像元类型、数组尺寸等。用户 JSON 的受支持字段优先，不一致的字段列入 `label_conflicts` |

从 LRO、KPLO 任务字典和 GEOM、CART 学科字典提取已识别的字段。产品编号缺失时采用关联影像文件名去掉扩展名。显式 EDR、CDR、RDR 优先，缺少声明时将 Raw、Calibrated 分别显示为 EDR、CDR。分辨率和距离换算为米，分辨率仅有两轴值时取较大值。入射角、出射角、相位角、中心点、星下点、太阳直射点等采用度。无法确定的单位或冲突数值会提示并省略，原文可供核对。

仅在月球目标有明确的 GEOM `Footprint_Vertices` 边界时，按顺序解析各 `Pixel_Intercept` 的经纬度，归一到东经为正、±180° 并检查几何。没有边界时保留中心点，不从单点、尺寸或外接矩形估算足迹。字段结构参考 [PDS4 数据提供者手册](https://pds.nasa.gov/data/pds4/releases/en/system_bundle-20251215/PDS4_DataProvidersHandbook_1.17.0.pdf#page=36) 和 [GEOM 轨道器几何说明](https://pds.nasa.gov/datastandards/training/documents/Filling%20Out%20the%20Geometry%20Orbiter%20Class.pdf#page=8)。

产品详情可查完整标签，目录分页和审计引用不返回原文及树。CSV 导出所选影像的常用结构化字段、足迹 GeoJSON、标签来源和摘要。文件检查跟踪关联 XML 属性，变化后请重新导入。导入时不读取像元或核验完整影像 MD5，不确认相机、定标或 SPICE 状态。影像处理仍须检查真实影像标签，相机诊断读取的 PVL 将另存为 `embedded_label`。

## 显式读取 PDS3 / ISIS 标签

入口：产品行“读取影像标签”，或 `POST /api/tasks/<task>/products/<product>/label`，请求体仅 `{}`。后端只读取当前任务已索引的产品，不接受自定义路径或命令。读取前核对输入及伴随文件属性，读取后复核文件变化，并防止并发索引更新覆盖。

支持 IMG/CUB 内嵌标签；分离标签候选为同名干文件的 `.lbl` / `.LBL` 或完整影像名后加 `.lbl` / `.LBL`。多个候选同时存在、符号链接、不匹配的文件指针会拒绝读取。PDS3 分离标签要求唯一 `^IMAGE` 文件名与当前影像一致；ISIS 分离标签要求 `IsisCube/Core/^Core`。不会跟随指针读取其他数据。

读取范围最多 256 KiB，每行最多 8 KiB、嵌套最多 32 层、字段最多 4096 个。只识别明确 `PDS_VERSION_ID=PDS3` 或 `Object=IsisCube`，支持常用分组、注释、多行值，非通用 PVL 解析器。`END` 必须完整且分组闭合，遇到二进制、截断或不支持语法明确拒绝。

提取字段来自明确路径：PDS3 根级任务/仪器/产品/时间/天体及 IMAGE 尺寸；ISIS Instrument、Archive、Core/Dimensions、Core/Pixels。History 等同名字段不会覆盖观测字段。集合、重复冲突、非法尺寸等保留警告，未知值不猜测；时间原样保存，不推断时区或任务时间覆盖。当前不从标签推算分辨率、足迹或坐标系。

`metadata.label_metadata` 保存格式、来源路径、是否内嵌、标签读取字节数、ASCII 标签文本 SHA-256、字段、字段位置、警告和原文 `raw_label`。摘要只覆盖读取的标签文本，**不是完整影像校验值**。目录分页及审计引用不加载原文，详情才返回原文。

用户 JSON 字段优先保留，标签字段另存。双方不同则记录 `label_conflicts`，不静默覆盖；即便用户字段与标签不同，工作流仍依据原始标签声明提示非月球输入。标签读取状态为 `parsed_unverified`，不能据此证明解码、辐射定标、SPICE 或相机可用。

显式读取后，`metadata_signature` 使用 `labels-v1:` 编码 JSON 伴随文件及全部标签候选的文件属性签名；旧产品继续使用原签名格式，无数据库结构迁移。页面检查、后台审计、运行当前性和恢复均复用该签名。变化产品重新导入后清除旧标签摘要，需要重新读取；未改变产品保持摘要。恢复相同大小与修改时间的内容变化仍可能漏检，不宣称完成内容校验。

## 月球区域导入

接受 Polygon / MultiPolygon，或恰含一个几何要素的 Feature / FeatureCollection，保留空洞和所有部分。前端上传文件上限 768 KiB，区域导入请求上限 1 MiB。原始区域整体最多 2048 个顶点、32 个环。可使用上例的 `footprint` 对象单独保存为 JSON 文件，然后在导入对话框确认坐标语义。

如来源使用 0…360° 东经，应在对话框明确选择该范围。程序归一化为 −180…180°，同时保留 `source_coordinate_system`。跨缝和环极的坐标约定见下文。

`projection: equirectangular` 在当前内部模型中标识经纬度存储及二维显示约定，单位始终为 degree；不是读取任意米制等距圆柱投影的许可。GeoJSON 入口拒绝地球 CRS、米制投影坐标及含糊坐标；明确月球 PRJ 的受支持投影可通过下述 SHP 入口转换。

## Shapefile 月球经纬区域

使用“导入区域”选择配套文件或单套 ZIP。必须有 SHP / SHX / DBF / PRJ，可选 CPG；同目录、同干文件名，各扩展最多一份。总上传/解压最多 4 MiB，单组件最多 2 MiB、PRJ 最多 8 KiB、CPG 最多 64 字节；ZIP 最多 5 个文件、不得加密、路径不得绝对或含上级遍历，不写解压文件。

接口：`POST /api/regions/shapefile/inspect` 接收 `{"files":[{"name":"area.shp","data":"base64..."},...]}`。返回坐标名、原始 PRJ、组件摘要及要素预览。`POST /api/regions/shapefile/import` 还需 `feature_index`（从零开始）及明确的 `coordinate_system`，格式同月球 GeoJSON 导入；不接受服务器文件路径或下载 URL。

当前限定二维 Polygon（类型 5），最多 100 个要素。先校验 SHP 记录长度/点数/分环、SHX 偏移和 DBF 数量，避免损坏计数交给读取器无限分配。预览允许展示暂不支持的要素，可导入一个完整未删除要素，整体最多 2048 个不同顶点、32 环。不会自动选最大部分、抛弃空洞或合并其他要素；仍复用现有几何合法性检查。

PRJ 必须是可解析 WKT，明确 Moon，二维地理坐标、1737400 m 球体、角度单位、东/北轴和零本初子午线；不接受地球、其他半径、绑定和复合 CRS。0.9 还支持同一球体上的极地立体 A/B 和等距圆柱投影（含标准球体方法），输入必须为二维米制 X/Y。SHP 按 GIS X/Y 约定解释为经度/纬度，需用户明确确认；0…360° 来源归一化后保留原经度约定。CPG 支持 UTF-8/65001、GBK/936、GB18030、1252 和 ASCII；未提供 CPG 时按 UTF-8 严格解码，错误需补充正确编码声明。

投影输入必须显式确认 `coordinate_system={"body":"Moon","radius_m":1737400,"projection":"from_prj","units":"m","xy_convention":"easting_northing"}`，不能用经纬度声明冒充米制坐标。保存的来源坐标声明链接原始 PRJ，区域几何始终为内部月球经纬度。

投影转换记录 `import_provenance.conversion` 包含实际方法、PyProj/PROJ 版本、操作定义、输入/输出顶点数量、原投影坐标摘要和数值检查结果。`always_xy=True` 固定 GIS 坐标顺序，禁用近似基准转换。原投影直线按需二分加密：1/4、1/2、3/4 处回投影误差不超过 1 m、段长不超过 10 km，顶点往返不超过 1 mm；整体 2048 顶点、每环 20 层和 16384 次反算上限。触极、跨接缝、非有限数或未收敛明确拒绝。这不是全连续边界的严格误差证明，更不是独立定位精度。

保存的 `import_provenance` 包括原始 PRJ、坐标名、零基要素编号、前八个属性摘要（字段最多 64、值最多 128 字符）、组件名/体积/SHA-256、读取器版本、X/Y 约定和导入几何摘要。来源记录最多 16 KiB。编辑后保存重新计算 `geometry_edited`，不会把编辑后的几何冒充原文件结果；撤销回原几何后保存可恢复为 false。任务历史与分支继续保留该记录。这里没有重新验证原始数据发布者或独立空间精度。

## 多部分、空洞与来源规范化

草稿 `kind=polygon` 可带 `holes`（每项为顶点数组）；`kind=multipolygon` 用 `parts=[{"vertices":[...],"holes":[...]}]`。保存后使用 Polygon / MultiPolygon 几何。界面按部分/边界选择顶点编辑，几何、其他环和来源一起进入撤销/重做及任务版本。

复杂拓扑在对应的经纬或投影平面用 Shapely/GEOS 检查。拒绝自交、重叠、洞在外部、洞触边以及超过 2048 总顶点或 32 总环的区域。程序不自动简化、删环或修复拓扑。

SHP 依据包含层级验证 ESRI 环方向：外环顺时针、空洞逆时针，洞内岛屿作为独立部分。方向与包含关系冲突时拒绝，不自动把重叠外环改成空洞。允许精确相邻重复坐标形成的零长度边做无损规范化，`import_provenance.normalization.removed_zero_length_vertices` 记录数量，原组件摘要保留；非相邻重复、自交或拓扑错误不修复。投影转换跨全部环汇总顶点数量和误差，所有部分一并保存/导出。

## 跨经度与环极研究区

在「跨 ±180°」视图绘制矩形或多边形时，地图中心为 180°，坐标表仍显示 −180…180°。矩形以西界大于东界表示跨缝，例如西界 179°、东界 −178° 表示经度跨度 3°。经纬度多边形相邻顶点的经差超过 180° 时取跨缝的短边，跨缝多边形展开后的经度跨度须不超过 180°。在北纬 60° 以北或南纬 60° 以南，经纬度矩形可以超过半周。西界向东到东界的长弧决定范围。

- 跨缝区域保存 `wraps=true`，`geometry` 是沿 ±180° 切开的经纬面，`unwrapped` 是连续东经的几何。多边形的 `parts` 保存切缝前的原始顶点与空洞。检索在接缝两侧分别分批，按来源产品编号合并去重。复核、输出网格和窗口采样使用连续经度，网格中心归一到 ±180°。
- 在「月球南极」或「月球北极」视图直接绘制的区域使用 `pole=south` 或 `north`。矩形以 `kind=polar_rectangle` 和 `extent=[xmin,ymin,xmax,ymax]` 定义。多边形以 `kind=polar_polygon` 和 `parts=[{"vertices":[[x,y],...],"holes":[]}]` 定义。X、Y 均为米，极点为原点，中央经线为 0°，极点比例因子为 1，半径 1,737,400 m。所有顶点须在同一开半球内。经纬度输入的闭合环若沿短边绕行一整周，将在所属半球内转换为投影直边。
- 极区表格、地图编辑与输出掩膜保留投影直边。覆盖率按原始米制边加密后估算。多边形的 `extent` 只作外接框，`geometry` 是按经线切开的浏览轮廓，最多 8192 个采样点。测量与再编辑应使用 `parts`。图形包含极点时远端按全部经度初筛。
- 工作台 JSON 在 `properties` 内以 `wrapped_region` 保存跨缝边界，以 `wide_rectangle` 保存未跨缝的高纬长弧矩形四界，以 `polar_rectangle` 或 `polar_polygon` 保存米制极区图形。导入时核对坐标定义、经纬轮廓与摘要。
- 高纬长弧矩形的 SHP 使用 −180…180° 经纬度，标记为 `wide_rectangle_v1`。跨缝时东西两块属于同一要素，导入后还原为一个矩形。旧版连续东经矩形仍以原边界核验。普通跨缝 SHP 使用连续 0…360° 东经，标记为 `wrapped_rectangle_v1` 或 `wrapped_polygon_v1`。米制极区 SHP 采用极地立体投影，标记为 `polar_rectangle_v1` 或 `polar_polygon_v1`，用 `PW_POLE` 指明南北极。所有标记都在 DBF 的 `PW_KIND` 字段内，`GEOM_SHA` 校验相应边界。缺少工作台标记的普通投影 SHP 仍受上文的转换限制。

## 已保存区域导出

`GET /api/tasks/<task>/region.json` 返回月球 GeoJSON 形状 Feature，properties 明确包含 coordinate_system、任务 ID/版本、来源坐标和 import_provenance。它不是默认地球 WGS84 的 RFC7946 数据；重新导入时仍须明确确认月球坐标。几何是规范化月球经纬度，不因原文件为投影坐标而回写原投影。

`GET /api/tasks/<task>/region.zip` 返回 moon-region.shp/.shx/.dbf/.prj/.cpg 五个组件；PRJ 声明 R=1737400 m 的月球地理坐标或上述极地投影，CPG 为 UTF-8。所有外环写为顺时针、空洞逆时针，DBF 含 NAME、TASK_ID、PURPOSE、SOURCE、GEOM_SHA、REVISION。中文名称在 UTF-8 字节边界截断，避免损坏编码。该包可由 SHP 入口重新预览和导入；环方向或起始顶点可能不同，但坐标集合和区域边界保持一致。完整来源记录随 JSON 导出，不塞入额外 ZIP 文件破坏现有导入约定。

导出只针对已保存任务版本，接口继续使用本地会话认证，不写入原路径。无区域、未知格式或当前模型不支持的大经度跨度均明确拒绝，不生成看似有效但无法重新导入的包。所有摘要用于本地内容追溯，不构成独立科学验证。

## 本地输入导出清单

CSV 使用 UTF-8 BOM，包含任务、任务/仪器来源、产品 ID、级别、时间、分辨率、覆盖状态、来源地址、本地位置和校验状态。仅导出当前任务勾选的产品。覆盖率固定明确标为 `not_computed`，校验状态为 `not_computed`。

0.7 增加 `target`、`samples`、`lines`、`bands`、`label_source`、`label_sha256`、`label_conflicts`。缺失值留空，尺寸不代表精度，标签摘要不代表完整影像校验。

0.4 起另含 `availability` 与 `availability_checked_at`。`attributes_match` 只表示检查时文件大小/修改时间及伴随文件属性与索引一致；`changed`、`metadata_changed`、`missing`、`not_file`、`inaccessible` 分别描述变化或访问问题，不能解释为科学质量结果。重新索引变化产品后，属性检查状态重置为 `not_checked`。

以 `= + - @` 等开头的文本会加单引号，防止外部元数据被电子表格解释为公式；数据库仍保留原始文本。

## 参考 DEM 与只读 GeoTIFF 头部

任务可保存 `reference_dem={"product_id":"本任务产品ID","height_units":"unknown","height_reference":"unknown"}`；明确确认后为 `height_units="m"`、`height_reference="sphere_1737400"`。产品必须属于本任务；不接受任意路径。旧客户端省略该字段不会清除已有绑定，显式 null 才清除。创建任务后才能导入并绑定产品。

`POST /api/tasks/<task>/products/<product>/raster` 仅接受 `{}`。独立 GDAL helper 仅用本地普通 .tif/.tiff、只读 GTiff 驱动，关闭旁文件读取/PAM/网络，临时 HOME/cwd，禁止写字节码，CPU、超时及输出限制；不调用 RasterIO、ReadAsArray、统计或重采样。读取前后核对索引属性，失败/并发变化不覆盖新记录。

`metadata.raster_metadata` 保存尺寸、波段类型/单位/空值/比例偏移、GeoTransform、WKT、GDAL 版本、处理解释器、时间与头部检查条目。列表不返回完整 WKT，详情保留。候选条件仅为头部结构和受支持月球坐标；未验证真实高程内容、垂直基准、覆盖或独立精度。源文件重新索引变化后旧头部摘要清除，需再检查。

数据库 schema 5 为任务增加参考地形配置，保留旧任务/历史/运行。旧审计快照没有该空字段时仍可与未绑定当前任务判为一致，不修改历史快照或摘要；绑定或高程声明变更仍使旧审计配置失效。分支保留历史配置中的 DEM 只读引用（selected=0），不会复制地形或其他影像选择。

## 参考 DEM 边界采样状态

工作流 `reference_dem.coverage` 返回 `boundary_samples_inside`、`boundary_samples_outside` 或 `not_checked`。仅依据头部和已保存研究区所有外/内环做网格范围采样，不解码 DEM 像元。经纬 DEM 选择与网格中心一致的经度周期；投影 DEM 固定 GIS X/Y 后正算，再以 GeoTransform 转为像元坐标。

边界在 1/4、1/2、3/4 分数点检查网格曲率，超过 0.05 像元或经纬跨度超过 1° 则二分，最多 20000 个缓存采样点、16 层；记录采样数、已接受段采样偏差、最小已采样边距和首个超界点。所有边界采样在内仍不代表连续边界的严格数学证明、NoData 有效面积或相机实际足迹。

`metadata_ready` 仅表示头部/属性与用户高程声明就绪；`preparation_ready` 还需已保存区域的边界采样在内。科学质量和科学执行状态独立，缺区域、超界或预算耗尽不会自动放行。

## 中心点相机诊断

`POST /api/tasks/<task>/products/<product>/camera` 仅接受 `{}`，先验证本任务产品、文件/伴随属性和内嵌 ISIS 标签尺寸，再用固定 campt 参数和显式几何中心。输入路径含 ISIS `+` 属性分隔符或控制字符时拒绝，不把路径解释成波段/输出命令。只读 Cube，结果写临时目录；可能读取中心像元，不进行生产初始化/修改。

`metadata.camera_diagnostic` 的 `status` 为 `passed_single_point` 或 `failed`，另存输入属性、标签摘要、工具签名/包版本、ISISDATA、检查时间、中心点坐标/米制数值、原始 PVL、退出码/日志与具体错误。严格核对唯一字段、单位、范围和所请求像元位置；工具返回零但报告缺失/超限/无效不能通过。PVL 解析兼容 # 注释，同时保留引号内 # 和 PDS 数制符号。

子进程临时 cwd/HOME/TMPDIR、单线程环境、CPU/文件体积/超时受限。GDAL/相机检查跨窗口用继承 flock 串行，关闭窗口后锁随实际子进程退出，不能反复开启窗口无界并发。列表省略原始报告和长日志，详情保留；工作流仅统计历史单点结果，不将其当作初始化完成或全景质量通过。

辅助工具 campt 缺失会在环境检测中指出并允许准备独立环境；缺数据与缺软件仍分开处理。公共示例的 MGS 缺核是实际已验证失败原因，不表示整套 ISIS 不可用。

## 任务缺核隔离修复

`POST /api/tasks/<task>/products/<product>/camera-repair-plan` 仅接受 `{}`。从真实保存的失败诊断提取 `Spice file does not exist [绝对路径]`，解析到当前 ISISDATA 内 base/kplo 的明确 SPICE 相对文件名；拒绝路径上跳、外部/符号链接逃逸、其他组及非支持扩展。输入、工具签名、数据根和诊断版本必须仍一致。已有非空缺项则要求先重诊断，避免重复下载。

计划继续用环境补充 jobs 接口执行。新数据根仅为缺项路径创建真实目录，所有其他条目只读链接原数据；只对明确文件调用 rclone copyto，目标须仍在隔离根内。先 size 精确文件（必须 count=1、bytes>0），空间检查为 1.1 倍体积加 64 MiB 预留，下载后核对体积并写 kernel_source.json 本地 SHA-256；这不是发布者校验签名。

复验输入属性、标签摘要、工具签名和中心点结果，失败保留原配置。成功前用 profile.lock 与原指纹原子条件写入，拒绝覆盖补充期间的用户配置。产品诊断版本未变化才自动发布新结果；并发更新时保留用户新记录，camera_verification.json 留存本次复验并显示 warning。若原缺项已由别处补齐，保留原根并要求重诊断。

普通数据组准备仍按已安装下载器的固定过滤表（AST 字面量解析，不执行脚本）下载组；远端 size 与 copy 分开传参，显式使用安装内 rclone.conf 和可靠退出码。修复接口不会让任意任务/文件进入任意下载来源。

## 文件审计输出

每次运行独立保存于工作台数据目录下：

```text
runs/<运行ID>/
  manifest.json   冻结任务配置、输入路径/大小/修改时间、审计范围
  checkpoint.json 绑定运行 ID 与配置 SHA-256 的已检查前缀，定期原子保存
  worker.log      带时间的运行日志
  report.json     每个输入的属性检查结果、总量、时间及质量未评估声明
```

报告文件与数据库中的报告内容一致才会显示完整性已验证。这只验证本次审计报告自身；不验证源影像的内容、相机或科学质量。审计不会生成 DEM / DOM，也不启动 ISIS / ASP。

0.4 的冻结输入还包含伴随元数据文件的大小/修改时间签名。报告含 `resumed_from`、`reused_after_recheck` 和每个输入的复核时间；恢复始终产生新运行 ID，不覆盖原报告。即使检查点匹配，仍重新检查源文件属性才记录复用。

检查点读取上限 4 MiB，超出或无效时重新审计。报告完整性检查也有 4 MiB 上限；超过时显示“尚未验证”，不会仅凭报告存在就显示验证通过。
