# 摄影测量环境发行包

适用于 Linux x86_64。轻量版和完整版锁定同一份科研环境清单。生成包时只使用公开渠道的原始发行文件，不能直接归档已展开的用户 Conda 环境。

## 重建离线资源

构建机需要已准备好的 ISIS 10.0.0、ASP 3.7.0 科研环境元数据，带 micromamba 2.9.0 的 Miniforge 目录及完整的原始包缓存。输出目录必须是新路径。构建脚本不会安装或联网下载依赖。

```sh
python3 -B scripts/build_science_runtime.py \
  --prefix /path/to/asp37 \
  --miniforge /path/to/miniforge3 \
  --output dist/build-cache/science
```

`manifest.json` 含原始包的相对路径、来源渠道、许可证标识、字节数及 SHA-256。清单本身的 SHA-256 固定在 [offline_runtime.py](../planetary_workbench/offline_runtime.py) 的 `BUNDLE_SHA256`。重建同一版本时，脚本返回的 `fingerprint` 必须匹配。升级依赖时需先核对来源、版本、授权文件、完整性及迁移测试结果，再更新代码中的固定摘要。

- 完整版将 `science/` 整个目录放入 `components/science/`。原始软件包总计 1,764,855,936 字节。连同引导程序、清单及许可说明共 1,783,287,220 字节。月球基础数据另计。
- 轻量版将 `manifest.json`、`micromamba` 和 `licenses/` 放入 `components/seed/`，在线补齐由[基础配置](../planetary_workbench/basic_setup.py)负责。两种方式都校验固定清单和每一项原始文件。
- 切勿将生产任务数据库、个人程序、影像、模型、用户主目录、包管理器配置或已安装的 `bin/`、`lib/` 打入上述目录。

## 安装与复查

安装包所在目录可带中文或空格。ISIS、ASP 的实际运行路径应为不含空格的 ASCII 路径。`--data-dir` 可指定独立的数据位置。安装会在目标位置旁建立临时目录，在临时 HOME 下以显式本地包列表安装，禁用读取系统及用户 Conda 配置，不执行源环境的激活脚本。校验通过后原子移动到目标位置。缓存和临时副本由安装器清理。最终启用还须通过工作台的工具及科学 Python 启动检查。

科研环境安装阶段预留 20 GiB，常规文件系统上环境自身约 8.0 GB。安装包、在线下载缓存、影像、按景 SPICE、DEM 和成果均单独计量。

```sh
python3 -B -m unittest discover -s tests -p test_offline_runtime.py
```

单元测试使用模拟包。需要在隔离目录验收发行包时，可使用以下显式测试。请使用已准备好工作台依赖的 Python，并将月球数据源指向包含基础核与定标数据的 ISISDATA 根目录，或完整版中的 `components/moon`。测试在当前目录下使用临时 HOME、临时配置和离线安装包副本，完成后会清理。它会实际解包并验证工具的帮助或版本输出和 Python 导入，不执行相机解算、影像处理或模型推理。

```sh
PLANETARY_TEST_SCIENCE_BUNDLE="$PWD/dist/build-cache/science" \
  PLANETARY_TEST_MOON_SOURCE=/path/to/ISIS_DATA \
  .venv/bin/python -B -m unittest discover -s tests -p test_offline_runtime.py
```

## 生成可分发的工作台

构建机使用 Ubuntu 26.04 x86_64、Python 3.14、GTK 和 Pillow，先按项目说明准备区域依赖。桌面构建只从系统以及项目虚拟环境选取明确列出的依赖，全部路径从解压位置动态定位。门户菜单入口使用 `install-menu.sh` 按用户生成。程序使用系统 glibc 2.43、证书和已有图形会话。

```sh
python3 -B scripts/build_release.py --edition both --data /path/to/ISIS_DATA
cd dist
sha256sum -c *.tar.gz.sha256
```

可选 `--edition lite`、`--edition full` 或 `--stage-only`。完整版会核对清单内的 65 份月球静态辅助文件。指定 `--data` 时，轻量版也携带小型文件和时钟文件以减少对变化中的历史索引的依赖。完整的观测时段核、月度暗场、大型 DEM 与个人扩展均不在包内。

两种版本都应包含 `planetary_workbench/native_camera.cpp` 和 `planetary_workbench/height_camera.cpp`。测试发行包时，在解压目录核对这两个文件并用选定的科研环境执行相机核验。只看主窗口能否启动无法发现编译文件缺失。

联网补齐仅缓存已校验的包，失败重试跳过完整文件，成功后释放该批下载缓存。已有科研环境若无法通过启动验证，可在「基础配置」中重新检查并确认安装独立环境。详见[启动与使用](BASIC_SETUP.md)。
