# 参与开发

欢迎改进月球影像检索、数据管理、摄影测量流程和操作体验。先从 GitHub 的 Fork 创建个人副本，在自己的分支修改，完成测试后向本仓库的 `main` 提交 Pull Request。报告问题时请给出系统版本、操作步骤、期望结果和实际结果。截图请遮去个人路径和未公开的数据。

## 在本地运行

以下步骤用于 Ubuntu 26.04 x86_64 桌面。使用系统 Python 3.14，先安装 GTK 3、WebKitGTK 4.1、Python 桌面绑定和常用依赖。Node.js 仅用于前端测试。

```sh
sudo apt install git python3 python3-venv python3-pil python3-gi python3-gi-cairo python3-cairo python3-certifi gir1.2-gtk-3.0 gir1.2-webkit2-4.1 nodejs
git clone https://github.com/lihengshuai1023/planetary-workbench.git
cd planetary-workbench
chmod +x launch.sh
/usr/bin/python3 scripts/setup_regions.py
./launch.sh
```

若从个人 Fork 开发，请将克隆地址换成自己的仓库。首次设置需从 PyPI 获取区域和几何计算依赖。Linux 从 ZIP 解压或通过网页上传代码后，可能需要重新执行上面的 `chmod`。也可以用 `sh launch.sh` 启动。

源码默认将任务放在项目内的 `.state/`。个人发行包的默认目录为 `~/.local/share/planetary-workbench`。调试时可使用 `./launch.sh --data-dir /path/to/test-workbench` 指定独立目录，避免写入日常任务库。不要让两个实例同时操作同一工作目录。

## 从哪里开始

| 目标 | 代码与说明 |
| --- | --- |
| 界面、交互与地图 | [前端](planetary_workbench/web/)、[操作规范](docs/WORKBENCH_UI.md) |
| 本地 API 与数据 | [服务入口](planetary_workbench/server.py)、[数据格式](docs/DATA_FORMATS.md) |
| 检索和下载 | [检索](planetary_workbench/online_search.py)、[下载清单](planetary_workbench/download_manifest.py) |
| 影像处理与控制网 | [处理流程](docs/LUNAR_PRODUCTION.md)、[控制网](docs/CONTROL_NETWORK.md) |
| 命令与自定义流程 | [命令库](docs/COMMAND_LIBRARY.md)、[流程](planetary_workbench/pipelines.py)、[自定义程序](docs/CUSTOM_COMMANDS.md) |
| 任务回收站与缓存 | [任务删除](planetary_workbench/task_delete.py)、[辅助数据与本地管理](docs/DATA_MANAGEMENT.md) |
| 单元与桌面测试 | [测试目录](tests/)、[测试样例](tests/fixtures/) |

## 验证改动

在仓库根目录执行以下命令。默认测试使用临时数据。有些集成用例依赖外部科研环境，未配置时会跳过。桌面启动检查需要图形会话。

```sh
.venv/bin/python -B -m unittest discover -s tests
for spec in tests/*.cjs; do node "$spec" || exit 1; done
./launch.sh --smoke-test
```

建议为修复补充能重复展示问题的小样例。修改界面时，检查浅色、深色和窄窗口。提交时说明验证过的路径、跳过项及原因。二进制科学成果请保留在本机，优先提供合成数据或公开产品编号。

## 科研环境与发行包

克隆源码不会下载 ISIS、ASP、SPICE 时段核或个人模型。做真实影像处理时请在「基础配置」接入本机环境。离线安装包中的科研组件与源码目录分开维护。运行源码和单元测试无需先生成两个安装包。

构建安装包请参照[构建说明](docs/OFFLINE_RUNTIME.md)，准备固定版本的原始包缓存和月球基础数据。打包脚本从项目 `.venv/lib/python3.14/site-packages` 收集 NumPy、PyProj、Shapely、PyShp 及其 wheel 元数据。仅从系统目录继承这些包时，请先将对应 wheel 安装到项目环境。

### 发布支持增量更新的 Linux 版本

1. 在首次签名发布前执行 `python3 -B scripts/build_release.py --init-update-key`。私钥默认写入 `~/.config/planetary-workbench-release/ed25519.pem`，请单独离线备份，后续发布沿用同一把密钥。不要提交、上传或随安装包分发私钥。也可用 `--update-key` 指定项目外的私钥路径。
2. 在隔离的发布目录将包版本和 `pyproject.toml` 设为相同的三段正式版本号。按正常方式构建两版，推荐显式传入 `--update-key`，缺少私钥时会停止构建。未指定密钥的开发构建不提供自动安装。
3. 在同一个 GitHub 正式发布中上传两套安装包、校验文件，以及共用的 `planetary-workbench-update.json` 和 `planetary-workbench-update.bin`。版本标签为 v 加版本号。每次使用空输出目录，发布前核对两版内置公钥一致，并核对签名清单中的版本号。旧版本或新密钥均无法通过原安装的信任检查。
4. 增量包只包含 `planetary_workbench/` 下的程序和资源。保持启动器、Python 运行时、任务库格式、科研环境及组件接口向后兼容。若需要不兼容变更，只发布安装包，省略两个增量附件，客户端会引导用户手动安装。

离线验证可运行 `.venv/bin/python -B -m unittest discover -s tests -p 'test_software_updates.py'`，图形会话可追加 `PYTHONPATH=. .venv/bin/python -B tests/desktop_updates.py`。两者仅使用临时签名密钥。

## 提交前检查

- 在 `git diff --cached` 中核对实际提交范围。排除任务库、真实影像、模型权重、外部程序、日志、缓存、私有绝对路径和账号信息。
- 修改第三方组件时请核对版本、来源及现有许可声明，保留 [地图组件声明](planetary_workbench/web/vendor/) 和 [底图来源](planetary_workbench/web/assets/moon.json)。
- 涉及按钮、默认值或操作顺序的改动，请同步更新 [操作手册](guide/) 中对应章节，注明是否影响已有任务。
