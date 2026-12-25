"""本机流程模板与 AI 交接资料。读取定义，不启动处理命令或下载数据。"""
import json
from pathlib import Path
import re

from . import asp_library, command_api, command_custom, command_library, pipelines
from .auxiliary_files import CAL_FILES, CLOCK
from .command_jobs import _output
from .domain import ValidationError
from .pipeline_archive import read_file, write_new
from .pipeline_variables import Variables, recipe_keys, step_keys


_DOCS = Path(__file__).resolve().parent.parent / "docs" / "workflows"


def _step(name, bindings, **params):
    return dict(name=name, params=params, bindings=bindings)


def _recipes():
    """每次生成新对象，编辑副本不改变内置模板。"""
    def item(key, title, inputs, description, *steps):
        return dict(id=key, title=title, inputs=inputs, description=description,
                    recipe=dict(title=title, steps=list(steps)))

    def each():
        return dict(kind="each")

    def prior(i, output):
        return dict(kind="step", step=i, output=output)

    def index(i):
        return dict(kind="input", index=i)

    # 与生产链中的定标顺序、辐射单位和 AI 指南示例一致。
    yield item("nac-edr", "NAC EDR 逐景辐亮度定标与回波校正", "NAC 原始 EDR · IMG",
               "逐景转换、定标为辐亮度并校正回波，输出 calibrated.cub。不要对 CDR 重复定标。"
               "先在数据管理中按景检查 LRO 定标文件。",
               _step("lronac2isis", {"FROM": each()}, TO="imported.cub"),
               _step("lronaccal", {"FROM": prior(0, "imported.cub")}, TO="radiance.cub",
                     RADIOMETRICTYPE="RADIANCE"),
               _step("lronacecho", {"FROM": prior(1, "radiance.cub")}, TO="calibrated.cub"))
    yield item("shadowcam-edr", "ShadowCam EDR 逐景辐亮度定标", "ShadowCam 原始 EDR · CUB",
               "转换原始数据并应用辐亮度校正，输出 calibrated.cub。先核对 KPLO 定标文件，"
               "已定标的产品请直接使用后续步骤。",
               _step("shadowcam2isis", {"FROM": each()}, TO="imported.cub"),
               _step("shadowcamcal", {"FROM": prior(0, "imported.cub")}, TO="calibrated.cub",
                     RADIANCECORRECTION="true"))
    yield item("spice", "NAC / ShadowCam 相机初始化", "尚未初始化的定标 CUB",
               "先在数据管理中按景补齐本地 SPICE 核及索引。以参考球初始化各景工作副本，"
               "相机表写入本步的 input-001.cub 副本。已有相机改正的底片请跳过这一步。",
               _step("spiceinit", {"FROM": each()}, SHAPE="ELLIPSOID", ATTACH="true"))
    yield item("sphere", "月球球体几何校正", "含相机表的定标 CUB",
               "按 D_MOON 逐景输出 sphere.tif。未消除地形位移。运行前核对目标投影、格距和输出范围。",
               _step("mapproject_single", {"IMAGE": each()}, OUTPUT="sphere.tif"))
    yield item("ortho", "月球参考 DEM 正射投影", "第 1 份为相机 CUB，第 2 份为月球参考 DEM · GeoTIFF",
               "用指定地形对一景影像正射投影，输出 ortho.tif。核对 DEM 覆盖、高程基准和米制格网。"
               "不会自动裁切至研究区。",
               _step("mapproject_single", {"IMAGE": index(0), "DEM": index(1)}, OUTPUT="ortho.tif"))
    yield item("stereo", "月球同源立体对生成 DEM", "同一传感器不同观测的相机 CUB，依次为左、右片",
               "ASP 块匹配后栅格化点云，生成月球 DEM 和交会误差图。先选小范围合格像对。"
               "网格默认用月球等距圆柱投影，极区请先调整 T_SRS 与 TR。交会误差不等于高程精度。",
               _step("stereo", {"LEFT": index(0), "RIGHT": index(1)}, OUTPUT="pair",
                     STEREO_ALGORITHM="asp_bm", ALIGNMENT_METHOD="affineepipolar"),
               _step("point2dem", {"CLOUDS": prior(0, "pair-PC.tif")}, OUTPUT="terrain",
                     DATUM="D_MOON", ERRORIMAGE="true"))
    yield item("features", "ASP 特征提取与匹配", "2–12 景有重叠的 CUB 或 TIFF",
               "依次提取 SIFT 特征，同一批影像两两匹配，输出 .match 文件。匹配后仍需核对同名点。",
               _step("ipfind", {"IMAGES": dict(kind="all")}, METHOD="SIFT"),
               _step("ipmatch", {"IMAGES": dict(kind="all"), "FEATURES": dict(kind="run", step=0)},
                     OUTPUT="pairs"))
    yield item("mosaic", "ISIS 地图影像镶嵌", "相同投影、分辨率与辐射单位的地图 CUB",
               "整组镶嵌为 mosaic.cub。请核对输入顺序和重叠优先级，勿混合不同辐射单位。",
               _step("automos", {"FROMLIST": dict(kind="all")}, MOSAIC="mosaic.cub"))
    yield item("hillshade", "DEM 地形晕渲", "有地理参考的高程 GeoTIFF",
               "逐幅生成 shade.tif。可调光源方向和仰角，用于地形判读。",
               _step("hillshade", {"IMAGE": each()}, OUTPUT="shade.tif", AZIMUTH="315", ELEVATION="30"))


def _data_issue(key, env):
    """只能初查公共文件。采样模式、曝光、姿轨覆盖等要在选择具体输入后核对。"""
    if key not in ("nac-edr", "shadowcam-edr", "spice"):
        return ""
    root = next((row["path"] for row in env.get("auxiliary", []) if row["name"] == "ISISDATA"), None)
    if not root or not Path(root).is_dir():
        return "在基础配置中接入 ISISDATA，再到「数据管理 → 辅助数据」按景检查并补齐。"
    data = Path(root)
    if any(not any(p.is_file() for p in (data / CLOCK[0]).glob(pattern)) for pattern in CLOCK[1]):
        return "缺少闰秒核或索引，请在基础配置中补齐 ISIS 基础数据。"
    if key == "nac-edr" and not any((data / "lro/calibration").glob("NAC_RadiometricResponsivity.????.pvl")):
        return "缺少 NAC 定标文件，请在「数据管理 → 辅助数据」按景补齐。"
    if key == "shadowcam-edr" and any(not (data / "kplo/calibration" / name).is_file() for name in CAL_FILES):
        return "缺少 ShadowCam 定标文件，请在「数据管理 → 辅助数据」按景补齐。"
    if key == "spice" and not any((data / mission / "kernels").is_dir() for mission in ("lro", "kplo")):
        return "缺少任务核文件，请按景检查并配置覆盖相应观测时段的 SPICE 数据。"
    return ""


def builtins(service, task):
    disabled = service.commands.disabled_reason()
    items = []
    for item in _recipes():
        issues = [disabled] if disabled else []
        try:
            flow = pipelines.Flow(service, task, item["recipe"])
            problem = _data_issue(item["id"], flow.env)
            if problem:
                issues.append(problem)
        except (ValidationError, OSError) as exc:
            issues.append(f"{exc}。请在基础配置核对环境，或在副本中调整步骤。")
        items.append(dict(item, runnable=not issues, issues=issues))
    return dict(items=items)


def _check_definition(service, prefix, name):
    if name in command_api._WORKFLOWS:
        return None, "", "此项是内置流程说明，请从对应功能页运行，或在副本中替换为可用命令。"
    if name in command_library._READ_ONLY and (name.startswith("cnet") or name in (
            "jigsaw", "pointreg", "autoseed", "mat2cnet")):
        return None, "control", "请在「控制网」核对量测、版本及平差设置。该操作尚未开放为通用流程步骤。"
    if command_custom.recognizes(name):
        panel = "custom" if name.startswith("custom_") else "setup"
        try:
            entry = command_custom.detail(service.store, prefix, name)
        except (OSError, ValidationError) as exc:
            return None, panel, f"{exc}。请检查程序登记或扩展配置。"
    else:
        panel = "setup"
        try:
            entry = command_library.detail(prefix, name)
        except (OSError, ValidationError) as exc:
            if name not in command_library._TITLES and not asp_library.recognizes(name):
                return None, "custom", "未识别此命令。请核对标识、登记已有程序或从命令库中替换。"
            return None, panel, f"{exc}。请检查基础配置中的科研环境。"
    if not entry.get("runnable"):
        return None, panel, entry.get("reason") or "该命令当前仅供查阅。"
    return entry, "", ""


def _check_links(step, steps, definitions, index, each, split):
    """核对明确声明的输出。根据输入动态生成的名称交给正式预览复核。"""
    for field, binding in step["bindings"].items():
        kind, parent = binding["kind"], binding.get("step")
        if kind == "group":
            if not each or parent >= split:
                raise ValidationError(field + " 需要前面逐景步骤的成果")
        elif index >= split:
            if kind == "each":
                raise ValidationError(field + " 已进入整组阶段，请选择具体景或汇总成果")
            if kind in ("step", "run") and parent < split:
                raise ValidationError(field + " 请从逐景结果中选择具体景或汇总全部")
        if kind not in ("step", "group") or not definitions[parent]:
            continue
        values = steps[parent]["params"]
        outputs = [p for p in definitions[parent]["parameters"]
                   if p["mode"] == "output" and not p.get("blocked") and values.get(p["name"])]
        if not outputs or any(p.get("prefix") for p in outputs):
            continue
        if "${" in binding["output"] or any("${" in values[p["name"]] for p in outputs):
            continue  # 各景可能产生不同的文件名，正式预览按实际输入核对。
        names = [_output(values[p["name"]], p) for p in outputs]
        target = binding["output"]
        if target in names:
            continue
        if definitions[parent].get("engine") == "ISIS" and any(
                target.lower().startswith(Path(name).stem.lower() + sep) for name in names for sep in "._-"):
            continue
        raise ValidationError(f"{field} 引用的 {target} 与第 {parent+1} 步的输出不符，请重新选择来源")


def diagnose(service, recipe):
    """单独校验各步骤，一步失败不妨碍检查其他步骤。不读取影像或运行代码。"""
    if not isinstance(recipe, dict) or not isinstance(recipe.get("steps"), list):
        raise ValidationError("请提交含步骤列表的流程")
    raw = recipe["steps"]
    if not 1 <= len(raw) <= pipelines.MAX_STEPS:
        raise ValidationError(f"请添加 1 至 {pipelines.MAX_STEPS} 个步骤后检查")
    problems, items, definitions = [], [], []
    if not recipe_keys(recipe):
        problems.append("标准流程只接受名称、步骤、变量和逐景设置，其余信息请保留在原草稿。")
    try:
        variables = Variables(recipe)
    except ValidationError as exc:
        problems.append(str(exc))
        variables = Variables({})
    title = recipe.get("title")
    if not isinstance(title, str) or not title.isprintable() or not 1 <= len(title.strip()) <= 64:
        problems.append("请填写 1–64 字的流程名称。")
    if len(json.dumps(recipe, ensure_ascii=False).encode()) > 48 * 1024:
        problems.append("流程配置超过 48 KiB，请拆分保存。")
    disabled = service.commands.disabled_reason()
    if disabled:
        problems.append(disabled)
    env = service.environment()
    prefix = env.get("selected_prefix")
    steps = [s if isinstance(s, dict) else {} for s in raw]
    split = len(steps)
    each = False
    for i, step in enumerate(steps):
        name = step.get("name")
        item = dict(index=i, name=name if isinstance(name, str) else "", panel="", issues=[])
        items.append(item)
        definitions.append(None)
        if (not step_keys(step) or not isinstance(name, str)
                or not isinstance(step["params"], dict) or not isinstance(step["bindings"], dict)):
            item.update(panel="fields", issues=["步骤格式有误，请核对命令、参数和输入来源。"])
            continue
        kinds = [b.get("kind") for b in step["bindings"].values() if isinstance(b, dict)]
        each = each or "each" in kinds
        if "group" in kinds:
            split = min(split, i)
        try:
            step = steps[i] = variables.inspect(step, i)
        except ValidationError as exc:
            item.update(panel="fields", issues=[str(exc)])
            continue
        entry, panel, reason = _check_definition(service, prefix, name)
        if reason:
            item.update(panel=panel, issues=[reason])
            continue
        try:
            pipelines.validate_step(step, i, entry, steps, deferred=True)
            _check_links(step, steps, definitions, i, each, split)
            definitions[i] = entry
        except (ValidationError, TypeError, AttributeError, KeyError) as exc:
            item.update(panel="fields", issues=[str(exc) if isinstance(exc, ValidationError)
                                                else "请核对参数类型和输入来源。"])
        key = {"lronaccal": "nac-edr", "shadowcamcal": "shadowcam-edr", "spiceinit": "spice"}.get(name)
        auxiliary = _data_issue(key, env)
        if auxiliary:
            item["panel"] = item["panel"] or "aux"
            item["issues"].append(auxiliary)
        parents = {b["step"] for b in step["bindings"].values()
                   if isinstance(b, dict) and type(b.get("step")) is int and 0 <= b["step"] < i}
        blocked = [str(j + 1) for j in sorted(parents) if items[j]["issues"]]
        if blocked:
            item["issues"].append("依赖第 " + "、".join(blocked) + " 步，请先处理上游问题。")
    return dict(items=items, issues=problems)


def _label(value):
    """不将说明中的绝对路径、链接、环境变量及长文本写入供分享的清单。"""
    if not isinstance(value, str) or re.search(r"[/\\$~@]|://|\x00", value):
        return ""
    return " ".join(value.split())[:180]


def _public_command(entry, disabled):
    # 采用字段白名单。不能直接导出命令定义，定义含本机路径和用户程序参数。
    name = entry["name"]
    custom = name.startswith("custom_")
    available = bool(entry["runnable"] and not disabled)
    result = dict(name=name, engine=entry.get("engine", "ISIS"), runnable=available,
                  title=name if custom else _label(entry.get("title")) or name, parameters=[])
    if not available:
        result["reason"] = ("请核对自定义程序及本机环境" if custom else
                            _label(disabled or entry.get("reason")) or "当前仅供查阅")
    for p in entry.get("parameters", []):
        if (p.get("blocked") and not p.get("offline_only")) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", p["name"]):
            continue
        field = {k: p[k] for k in ("name", "mode", "type", "required", "multiple", "flag", "min_items",
                                   "max_items", "minimum", "maximum", "minimum_inclusive",
                                   "maximum_inclusive", "count", "odd", "prefix", "suffixes", "cube_attributes", "persistent")
                 if k in p and p[k] != ""}
        if p.get("offline_only"):
            field.update(offline_only=True, options=["false"])
        elif not custom:
            brief = _label(p.get("brief"))
            if brief:
                field["brief"] = brief
            if p["mode"] == "value":
                for key in ("default", "preset"):
                    value = _label(p.get(key))
                    if value:
                        field[key] = value
                options = p.get("options", [])
                if options and all(_label(v) == v for v in options):
                    field["options"] = options
        result["parameters"].append(field)
    return result


def _catalog(service):
    """不读取任务输入、预设、历史作业或历史产物作为参数选项。"""
    prefix = service.environment().get("selected_prefix")
    disabled = service.commands.disabled_reason()
    items = []
    names = [i["name"] for i in command_library.commands(prefix) if not asp_library.recognizes(i["name"])]
    names.extend(i["name"] for i in asp_library.commands(prefix))
    from . import gdal_library
    names.extend(i["name"] for i in gdal_library.commands(prefix))
    names.extend(i["name"] for i in command_custom.commands(service.store, prefix))
    for name in names:
        entry = (command_custom.detail(service.store, prefix, name) if command_custom.recognizes(name)
                 else command_library.detail(prefix, name))
        items.append(_public_command(entry, disabled))
    items.extend(_public_command(command_api.workflow(name, True), "") for name in command_api._WORKFLOWS)
    return dict(format="pwf-command-catalog", version=1, commands=items,
                description="仅列命令及开放参数。runnable 为当前环境可调用标识，未核验具体数据。"
                            "未列出的命令和只读操作仍须保留在完整草稿中。"
                            "自定义程序省略用户说明、预设及枚举，需按原始记录核实。")


def dispatch(service, task, op, body):
    if op == "builtins" and body == {}:
        return builtins(service, task)
    if op == "diagnose" and isinstance(body, dict) and set(body) == {"recipe"}:
        return diagnose(service, body["recipe"])
    if (op not in ("export-guide", "export-catalog") or not isinstance(body, dict)
            or set(body) != {"path"} or not isinstance(body["path"], str)):
        raise ValidationError("请指定编写指南或命令清单的导出文件")
    path = body["path"]
    ext = ".md" if op == "export-guide" else ".json"
    if not path.lower().endswith(ext):
        raise ValidationError(f"文件名应以 {ext} 结尾")
    if op == "export-guide":
        data = read_file(str(_DOCS / "AI_GUIDE.md"), 1024 * 1024)
        return write_new(path, data)
    catalog = _catalog(service)
    data = json.dumps(catalog, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode() + b"\n"
    return dict(write_new(path, data), count=len(catalog["commands"]))
