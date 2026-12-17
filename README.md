# 行星摄影测量工作台

**图文操作手册**　[在线阅读（8 章）](https://github.com/lihengshuai1023/planetary-workbench/blob/main/guide/README.md)　·　[下载 PDF（41 页）](https://github.com/lihengshuai1023/planetary-workbench/releases/download/v0.22.0/planetary-workbench-0.22.0-guide-zh.pdf)

在同一张月球地图中筛选 LROC NAC 和 ShadowCam 影像，按观测覆盖率选择数据，完成定标、控制网构建、双景立体 DEM 和 DOM 生产。也可以单独使用影像检索、下载和数据管理功能。

**适用系统**　Ubuntu 26.04 x86_64，glibc 2.43。当前版本 **v0.22.0**。

## 下载安装包

| 版本 | 下载大小 | 如何选择 | 完整性校验 |
| --- | ---: | --- | --- |
| [轻量版](https://github.com/lihengshuai1023/planetary-workbench/releases/download/v0.22.0/planetary-workbench-0.22.0-ubuntu26.04-x86_64-lite.tar.gz) | 65.3 MB | 先检索和下载影像，需要摄影测量时再在线补齐 | [SHA-256](https://github.com/lihengshuai1023/planetary-workbench/releases/download/v0.22.0/planetary-workbench-0.22.0-ubuntu26.04-x86_64-lite.tar.gz.sha256) |
| [完整版](https://github.com/lihengshuai1023/planetary-workbench/releases/download/v0.22.0/planetary-workbench-0.22.0-ubuntu26.04-x86_64-full.tar.gz) | 1.97 GB | 自带科研计算环境和月球基础数据，适合离线部署 | [SHA-256](https://github.com/lihengshuai1023/planetary-workbench/releases/download/v0.22.0/planetary-workbench-0.22.0-ubuntu26.04-x86_64-full.tar.gz.sha256) |

两种版本功能相同，选择其一即可。使用 [Releases](https://github.com/lihengshuai1023/planetary-workbench/releases) 中的安装包，GitHub 的 Code → Download ZIP 仅下载仓库文件。

## 第一次打开

1. 解压下载的 `.tar.gz`，进入解压后的文件夹，在终端运行 `./launch.sh`。需要应用菜单入口时再运行 `./install-menu.sh`。
2. 打开右上角的 **基础配置**，检查本机已有的 ISIS、ASP、GDAL、NumPy 和 OpenCV。轻量版会列出缺项和所需空间，点击「一键补齐」并确认。完整版在全新环境中会自动离线安装。
3. 新建任务，选择月球南极、北极或全球视图。绘制研究区后，进入「在线检索」查看覆盖率、分辨率和观测时间。选中影像后再选择下载 EDR 或 CDR。
4. 在「数据管理」按景补齐轨道、姿态和暗场文件。在「影像处理」选择生产目标并检查方案。成果精度需要结合任务数据独立检核。

## 安装与数据存放

- 首次全新部署科研环境，建议解压后为轻量版预留 24 GB、完整版预留 22 GB。安装后科研环境和基础辅助文件共约 8.2 GB。影像、地形和处理成果另计。
- 软件随附 Python。优先使用 GTK 3 和 WebKitGTK 4.1 窗口。缺少相应桌面组件时，可运行 `./launch.sh --browser`，在本机默认浏览器打开工作台。
- 默认工作目录为 `~/.local/share/planetary-workbench`，两个版本共用。可用 `./launch.sh --data-dir /path/to/workbench` 指定新位置。科研环境和数据工作目录请使用不含空格的英文路径。
- 完整版可离线安装。在线检索和公共影像下载仍需网络。离线任务请提前准备观测时段对应的 SPICE、影像和参考地形。

## 可选扩展

进入 **基础配置 → 扩展组件**，接入自己的 YOLO 撞击坑检测程序、模型与 Python 环境，或接入 MatchCrater。可在命令库中单独调参运行，并直接将检测表交给匹配程序。两款安装包均不含个人算法程序和模型权重。

更多操作请参阅解压目录中的 `开始使用.md` 和 `docs/`。
