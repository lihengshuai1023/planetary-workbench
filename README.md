# 行星摄影测量工作台

**v0.25.0**　[多源生产图文指南](guide/09-production.md) · [增补 PDF](guide/workbench-production-zh.pdf) · [验证记录](docs/INTEGRATION.md)

从源码启动可使用有效区补选、LOLA 分轨约束、多景联合平差、多像对 DEM 融合、DOM 接缝返工与质量报告。首次使用建议建立小区任务，保留原任务与成果。前八章手册对应 v0.24.0，新增功能参阅多源生产指南。

**图文操作手册（v0.24.0）**　[正式版第 1–8 章](guide/README.md)　·　[在仓库查看 PDF](guide/planetary-workbench-0.24.0-guide-zh.pdf)　·　[下载 PDF（49 页）](https://github.com/lihengshuai1023/planetary-workbench/releases/download/v0.24.0/planetary-workbench-0.24.0-guide-zh.pdf)

在同一张月球地图中筛选 LROC NAC 和 ShadowCam 影像，按观测覆盖率选择数据，完成定标、控制网构建、双景立体 DEM 和 DOM 生产。也可以单独使用影像检索、下载和数据管理功能。

**适用系统**　Ubuntu 26.04 x86_64，glibc 2.43。当前版本 [**v0.25.0**](https://github.com/lihengshuai1023/planetary-workbench/releases/tag/v0.25.0)。

## 下载安装包

| 版本 | 下载大小 | 如何选择 | 完整性校验 |
| --- | ---: | --- | --- |
| [轻量版](https://github.com/lihengshuai1023/planetary-workbench/releases/download/v0.25.0/planetary-workbench-0.25.0-ubuntu26.04-x86_64-lite.tar.gz) | 66.7 MB | 先检索和下载影像，需要摄影测量时再在线补齐 | [SHA-256](https://github.com/lihengshuai1023/planetary-workbench/releases/download/v0.25.0/planetary-workbench-0.25.0-ubuntu26.04-x86_64-lite.tar.gz.sha256) |
| [完整版](https://github.com/lihengshuai1023/planetary-workbench/releases/download/v0.25.0/planetary-workbench-0.25.0-ubuntu26.04-x86_64-full.tar.gz) | 1.97 GB | 自带科研计算环境和月球基础数据，适合离线部署 | [SHA-256](https://github.com/lihengshuai1023/planetary-workbench/releases/download/v0.25.0/planetary-workbench-0.25.0-ubuntu26.04-x86_64-full.tar.gz.sha256) |

两种版本功能相同，选择其一即可。使用 [Releases](https://github.com/lihengshuai1023/planetary-workbench/releases) 中的安装包，希望修改程序，请从下方的「参与开发」开始。GitHub 的 Code → Download ZIP 提供源码和文档，运行桌面发行版请下载上表中的安装包。

## 第一次打开

1. 解压下载的 `.tar.gz`，进入解压后的文件夹，在终端运行 `./launch.sh`。需要应用菜单入口时再运行 `./install-menu.sh`。
2. 打开右上角的 **基础配置**，检查本机已有的 ISIS、ASP、GDAL、NumPy 和 OpenCV。轻量版会列出缺项和所需空间，点击「一键补齐」并确认。完整版在全新环境中会自动离线安装。
3. 新建任务，选择月球南极、北极或全球视图。绘制研究区后，进入「在线检索」查看覆盖率、分辨率和观测时间。勾选影像后点「保存至下载清单」，选取 EDR 或 CDR 及配套标签。保存后打开清单，核对并确认下载。
4. 在「数据管理」按景补齐轨道、姿态和暗场文件。在「影像处理」选择生产目标并检查方案。成果精度需要结合任务数据独立检核。

## v0.25.0 更新

支持自动组片、主备像对关联、分区有效覆盖分析和批量 DEM 生产。改进了镶嵌范围检查、暂停续算和任务切换。[查看测试与修复记录](docs/USER_TESTING_FIXES.md)

## v0.24.0 更新

- **自定义流程**　在「命令库 → 流程」组合 ISIS、ASP 或已登记的自定义命令，设置参数和输入输出关系。保存后可直接「导入并运行」，也可先手动核对左右片顺序。[流程图解](guide/06-commands.md)
- **辅助数据**　按景检查后可「联网补齐缺项」。核对大小并确认，全部文件核验通过后启用。只能下载部分文件时先缓存，保留当前辅助目录。[按景补齐](guide/03-input.md)
- **任务回收站**　在启动页右键任务即可删除，默认保留所有文件。可独立选择影像、SPICE、参考 DEM 和处理成果。共享文件和手动导入的原件会保留。回收站中的文件仍占空间。[删除、还原和清理](guide/07-storage.md)
- **检索和处理**　保存清单后停留在原页，支持分批续选。点击「去处理」时会核对当前勾选的本地输入，避免沿用其他影像。[检索与下载](guide/02-search.md)

## 参与开发

[源代码](planetary_workbench/) · [贡献指南](CONTRIBUTING.md) · [测试](tests/) · [发行包构建](docs/OFFLINE_RUNTIME.md) · [版本记录](docs/PROGRESS.md)

欢迎通过 [Issues](https://github.com/lihengshuai1023/planetary-workbench/issues) 反馈问题，或 Fork 仓库后提交 Pull Request。Ubuntu 26.04 桌面安装[开发依赖](CONTRIBUTING.md)后，可直接从源码启动。

```sh
git clone https://github.com/lihengshuai1023/planetary-workbench.git
cd planetary-workbench
chmod +x launch.sh
/usr/bin/python3 scripts/setup_regions.py
./launch.sh
```

源码默认将数据保存到项目的 `.state/`，与桌面发行包的数据目录分开。第三方组件及底图说明见 [vendor](planetary_workbench/web/vendor/) 和 [assets](planetary_workbench/web/assets/)。请勿提交个人数据和模型。

## 影像筛选与处理

- **立体像对**　点「定位」查看两景在研究区的位置。共享影像的勾选状态会同步更新。「查看已勾选」汇总跨页影像，可逐景定位或取消勾选。
- **下载清单**　检索页和像对窗口都能保存清单。需要分批挑选文件时先点「仅加入待选文件」。按类别移除 XML、LBL、EDR、CDR 或浏览图等文件后，重新生成并保存即可。移除不会删除磁盘文件。
- **本地输入**　新导入的影像默认不勾选。「全选」和「取消全选」包含本任务其他页和筛选外的本地文件。地图随当前页面更新，缺少足迹的影像会提示。
- **影像处理**　双景立体需要左右各一景，其他目标的上限以「本次输入」为准。支持分批的目标可点「分批载入」，每批 1–12 景。网格超限时可以直接填入建议的米/像元值，或缩小研究区，保存后重新检查方案。

### 选取参考 DEM

1. 绘制并保存研究区。在「影像处理」选择参考 DEM 正射投影或正射与 DOM，也可以从「研究区」打开「参考 DEM」。
2. 已有地形时点「导入本地 DEM」，选择单波段月球 GeoTIFF 并检查。需要在线获取时点「检索 LOLA DEM」，查看覆盖研究区的[极区](https://pds-geosciences.wustl.edu/lro/lro-l-lola-3-rdr-v1/lrolol_1xxx/data/lola_gdr/polar/img/)和[全球](https://pds-geosciences.wustl.edu/lro/lro-l-lola-3-rdr-v1/lrolol_1xxx/data/lola_gdr/cylindrical/img/)整幅产品，比较分辨率和大小。全球产品的米制分辨率按赤道估算。
3. 选中合适分辨率，核对下载目录和转换所需空间后点「下载并检查」。软件会下载整幅产品并用 GDAL 转换为 GeoTIFF，当前不拼接分块产品。正射处理时再按研究区裁切。
4. 核对研究区边界的覆盖情况，确认高程以米为单位、相对半径 1,737,400 米的月球参考球后，点「绑定并保存任务」。参考地形与影像分别选择，随后重新检查处理方案。

## 安装与数据存放

- 首次全新部署科研环境，建议解压后为轻量版预留 24 GB、完整版预留 22 GB。安装后科研环境和基础辅助文件共约 8.2 GB。影像、地形和处理成果另计。
- 软件随附 Python。优先使用 GTK 3 和 WebKitGTK 4.1 窗口。缺少相应桌面组件时，可运行 `./launch.sh --browser`，在本机默认浏览器打开工作台。
- 默认工作目录为 `~/.local/share/planetary-workbench`，两个版本共用。可用 `./launch.sh --data-dir /path/to/workbench` 指定新位置。科研环境和数据工作目录请使用不含空格的英文路径。
- 完整版可离线安装。在线检索和公共影像下载仍需网络。离线任务请提前准备观测时段对应的 SPICE、影像和参考地形。

## 可选扩展

进入 **基础配置 → 扩展组件**，接入自己的 YOLO 撞击坑检测程序、模型与 Python 环境，或接入 MatchCrater。可在命令库中单独调参运行，并直接将检测表交给匹配程序。两款安装包均不含个人算法程序和模型权重。

更多操作请参阅解压目录中的 `开始使用.md` 和 `docs/`。
