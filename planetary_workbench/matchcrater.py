"""MatchCrater 原生命令适配。只在当前命令作业的副本目录编写配置和匹配成果。"""
import csv
from itertools import combinations
import json
import math
from pathlib import Path
import re

from . import asp_schema
from .asp_schema import inp, opt, out
from .domain import ValidationError
from .extensions import file_entry


# 与原 03_match/workflow/cfg/config.cfg 及其 C++ 读取顺序一致。
_CFG = (
    ("DOMAIN_RANGE", "50", "邻域搜索半径（像素）", 0, None),
    ("NUM_RATIO", "0.65", "邻域内较少坑数与较多坑数的最小比值", 0, 1),
    ("DOMAIN_FACTOR_RATIO", "0.4", "邻域匹配比例与坑数比值乘积的下限", 0, 1),
    ("OFFSET_NUM_RATIO", "0.5", "自动估算偏移后可采用的坑数比下限", 0, 1),
    ("OFFSET_DOMAIN_FACTOR_RATIO", "0.3", "自动估算偏移后采用的邻域匹配得分下限", 0, 1),
    ("ANGLE_TOLERANCE", "2", "邻域方向角最大差值（度）", 0, 360),
    ("DISTANCE_RATIO", "1.25", "两景中对应邻坑距离的最大比值", 1, None),
    ("AREA_TOLERANCE_RATIO", "1.25", "两坑面积的最大比值", 1, None),
    ("ASPECTRATIO_RATIO", "1.25", "两坑宽高比的最大比值", 1, None),
    ("SEARCH_RANGE", "2000", "按地理坐标在目标影像内搜索的半径（像素）", 0, None),
)
_COLUMNS = ["id", "x", "y", "w", "h", "conf", "r"]
_IO = "输入与输出"
_GUIDANCE = "引导匹配（可选）"
_DEFAULT_TOOL = ("02_03_crater_pipeline_portable_20261108/crater_pipeline_portable_20261108/"
                 "03_match/shadowcam37/bin/MatchCrater")


def detail(prefix, *, bindings=None):
    """使用已有 ASP 3.7 版 MatchCrater，允许将一套依赖安装到所选环境的 bin 下。"""
    installed = Path.home() / _DEFAULT_TOOL
    default_env = Path.home() / "crater-envs/asp37"
    runtime = Path(prefix) if prefix else default_env
    override = (bindings or {}).get("matchcrater")
    binary = Path(override) if override else runtime / "bin/MatchCrater"
    if not override and not binary.is_file():
        binary = installed
    gdal = runtime / "bin/gdalinfo"
    entries = [file_entry("MatchCrater", binary, "match"), file_entry("gdalinfo", gdal, "program")]
    missing = [row["name"] for row in entries if not row["present"]]
    parameters = [
        opt("DETECTIONS", "", "string", "选择本任务的 YOLO 检测记录，可合并不同影像的批次",
            mode="run", multiple=True, group=_IO,
            description="按原始影像匹配检测表，可更换顺序或选取部分影像。未选记录时使用外部 CSV。"
                        "同一幅待匹配影像请只选一份检测结果。"),
        inp("IMAGES", "按顺序选 2–12 幅同投影、同分辨率的正射 GeoTIFF。多景将两两匹配。",
            suffixes=(".tif", ".tiff"), multiple=True, min_items=2, max_items=12,
            description="只选取已有撞击坑检测表的影像。匹配器不执行检测、正射或重采样。"),
        opt("CSV_DIR", "", "filename", "外部检测表目录，未选 YOLO 记录时可用。留空自动查找同名 CSV", mode="directory", group=_IO,
            description="例如 A.tif 配套 A.csv 或 A.tif.csv。自动查找影像目录、其下的 csv 目录及相邻的 csv 目录。"
                            "若有多个版本，请指定目录。表头为 id,x,y,w,h,conf,r，x、y 为原图中的坑中心像素坐标。"),
        out("OUTPUT", "汇总、匹配点、日志、配置和原始 .key 文件的前缀", prefix=True, preset="crater"),
        opt("FILTER", "--filter", "boolean", "双向单应 RANSAC 异常点剔除", preset="true", default="false",
            description="与本机批处理脚本一致，建议开启。关闭时匹配点没有经过此项几何筛选。"),
    ]
    for key, value, brief, minimum, maximum in _CFG:
        parameters.append(opt(key, "", "double", brief, preset=value, minimum=minimum, maximum=maximum,
                              minimum_inclusive=key not in ("SEARCH_RANGE", "DOMAIN_RANGE"),
                              group="匹配参数", description="仅写入此作业的 cfg/config.cfg。"))
    parameters.extend([
        opt("OFFSET", "--offset", "doubles", "由第一景到第二景的列、行偏移（像素）", count=2,
            group=_GUIDANCE, description="双景可设置，须同时指定 VARIANCE。均留空则由程序自动估算。"),
        opt("VARIANCE", "--variance", "doubles", "列、行偏移的方差（像素平方）", count=2,
            group=_GUIDANCE, minimum=0, description="须同时指定 OFFSET。两项方差不能都为 0。"),
    ])
    return dict(name="matchcrater", title="MatchCrater 撞击坑匹配", engine="custom", category="撞击坑匹配",
                argv_prefix=[str(binary)], prefix=str(runtime), runnable=not missing, component_files=entries,
                reason="请在「基础配置」中接入 " + "、".join(missing) if missing else "",
                brief="使用 YOLO 检测记录或外部 CSV 匹配正射影像中的同名坑，输出候选像素坐标、地图坐标与像对汇总。",
                description="使用本机 MatchCrater。TRUE 表示通过程序门槛，FALSE 或 WARNING 表示未通过。"
                            "地图坐标按各景的仿射变换计算，单位随投影。"
                            "导出点仍需人工核查，正射像素坐标不可直接用于原始 CUB 平差。"
                            "默认引导过程带随机性。原 .key 中的 m 分组实际按像素直径划分，"
                            "只导出第一景坑径小于 100 像素的对应点。汇总会区分筛选后与最终导出数量。",
                examples=["MatchCrater --N1=input-001 --N2=input-002 --filter true"], parameters=parameters)


def validate(definition, params, partial=False):
    if not isinstance(params, dict) or set(params) - {p["name"] for p in definition["parameters"]}:
        raise ValidationError("含有未知的 MatchCrater 参数")
    raw = dict(params)
    folder = raw.pop("CSV_DIR", "")
    runs = raw.pop("DETECTIONS", [])
    values = asp_schema.validate(definition, raw, partial=partial)
    if runs != []:
        if (partial or not isinstance(runs, list) or len(runs)>12
                or any(not isinstance(r, str) or not re.fullmatch("[0-9a-f]{32}", r) for r in runs)
                or len(set(runs)) != len(runs)):
            raise ValidationError("请选择不重复的 YOLO 检测记录，最多 12 批")
        if folder != "":
            raise ValidationError("YOLO 检测记录和外部 CSV 目录只能选一种")
        values["DETECTIONS"] = runs
    if folder != "":
        if (partial or not isinstance(folder, str) or not folder.isprintable() or len(folder) > 4096
                or not Path(folder).is_absolute() or not Path(folder).is_dir()):
            raise ValidationError("CSV_DIR 应为现有检测表目录的绝对路径，不能作为预设保存")
        values["CSV_DIR"] = str(Path(folder).resolve())
    if "OUTPUT" in values and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", values["OUTPUT"]):
        raise ValidationError("OUTPUT 须为不带扩展名的简单前缀，最多 64 个字符")
    if ("OFFSET" in values) != ("VARIANCE" in values):
        raise ValidationError("OFFSET 和 VARIANCE 应同时设置或同时留空")
    if "VARIANCE" in values:
        if not any(map(float, values["VARIANCE"].split())):
            raise ValidationError("VARIANCE 的两项方差不能都为零")
        if not partial and len(values["IMAGES"]) != 2:
            raise ValidationError("手动引导只用于单个像对，多景请清空 OFFSET 和 VARIANCE")
    return values


def _csv_for(image, folder):
    dirs = [Path(folder)] if folder else [image.parent, image.parent/"csv", image.parent.parent/"csv"]
    names = (image.stem + ".csv", image.name + ".csv")
    matches = set()
    for root in dirs:
        for name in names:
            candidate = root / name
            if candidate.is_file():
                if candidate.resolve() != candidate:
                    raise ValidationError("请直接选择检测表所在目录，避免使用链接 " + str(candidate))
                matches.add(candidate)
    if not matches:
        raise ValidationError(f"{image.name} 缺少 {names[0]} 或 {names[1]}，请指定 CSV_DIR")
    if len(matches) > 1:
        raise ValidationError(f"{image.name} 找到多份检测表，请用 CSV_DIR 指定只含一个匹配文件的目录")
    return str(matches.pop())


def plan(definition, params, sources, detections=None):
    images = [Path(s["path"]) for s in sources]
    if params.get("DETECTIONS"):
        if not detections or len(detections) != len(images):
            raise ValidationError("所选 YOLO 检测记录未覆盖全部影像")
        tables = [d["path"] for d in detections]
    else:
        tables = [_csv_for(image, params.get("CSV_DIR")) for image in images]
    if len(set(tables)) != len(tables):
        raise ValidationError("不同影像不能共用同一份撞击坑检测表")
    config = {key: params[key] for key, *_ in _CFG}
    flags = ["--filter", params["FILTER"]]
    if "OFFSET" in params:
        flags += ["--offset=" + params["OFFSET"].replace(" ", ","),
                  "--variance=" + params["VARIANCE"].replace(" ", ",")]
    locals_ = [s["local"] for s in sources]
    pairs = list(combinations([Path(s).stem for s in locals_], 2))
    argvs = [[*definition["argv_prefix"], "--N1=" + a, "--N2=" + b, *flags] for a, b in pairs]
    prefix = params["OUTPUT"]
    names = [p.name for p in images]
    # 令同名文件仍可唯一识别，表格软件打开时避免把文件名当作公式。
    labels = {Path(s).stem: (f"{i:03d} {n}" if names.count(n) > 1 or n.lstrip().startswith(("=", "+", "-", "@")) else n)
              for i, (s, n) in enumerate(zip(locals_, names), 1)}
    return dict(csv=tables, images=locals_, labels=labels, pairs=pairs, argvs=argvs, config=config, output=prefix,
                gdalinfo=str(Path(definition["prefix"]) / "bin/gdalinfo"),
                outputs=[prefix+"-summary.csv", prefix+"-matches.csv", prefix+"-config.cfg"])


def _header(files, stem):
    path = files / ("." + stem + ".json")
    try:
        if path.resolve() != path or not path.is_file() or path.stat().st_size > 4*1024*1024:
            raise ValueError
        header = json.loads(path.read_bytes())
        width, height = header["size"]
        wkt = header["coordinateSystem"]["wkt"]
        gt = header["geoTransform"]
        if (header["driverShortName"] != "GTiff" or not isinstance(wkt, str) or not wkt.strip()
                or not all(type(v) is int and v > 0 for v in (width, height))
                or len(gt) != 6 or not all(type(v) in (float, int) and math.isfinite(v) for v in gt)
                or gt[1]*gt[5] == gt[2]*gt[4]):
            raise ValueError
        return (width, height), wkt, gt
    except (ValueError, KeyError, TypeError, OSError, OverflowError) as exc:
        raise ValidationError(stem + " 需要带有效投影和仿射变换的 GeoTIFF") from exc


def write_table(source, dest, size, name):
    """原程序按固定列读取并按末行 ID 分配索引。检查后生成顺序编号的工作表。"""
    with source.open(encoding="utf-8-sig", newline="") as src, dest.open("x", newline="") as dst:
        reader = csv.reader(src, strict=True)
        writer = csv.writer(dst, lineterminator="\n")
        try:
            if [v.strip() for v in next(reader, [])] != _COLUMNS:
                raise ValidationError(name + " 检测表需要表头 id,x,y,w,h,conf,r")
            writer.writerow(_COLUMNS)
            ids = set()
            for row in reader:
                if not row:
                    continue
                ident, x, y, w, h, conf, r = row
                ident = int(ident)
                numbers = [float(v) for v in (x, y, w, h, conf, r)]
                x, y, w, h, conf, r = numbers
                if (not all(map(math.isfinite, numbers)) or not (0 <= x < size[0] and 0 <= y < size[1])
                        or min(w, h, r) <= 0 or not 0 <= conf <= 1 or ident in ids or ident < 0):
                    raise ValueError
                writer.writerow([len(ids), *numbers])
                ids.add(ident)
            return len(ids)
        except ValidationError:
            raise
        except (ValueError, csv.Error) as exc:
            raise ValidationError(f"{name} 检测表第 {reader.line_num} 行无效，请核对编号、坑坐标、尺寸和置信度") from exc


def prepare(files, job):
    for sub in ("images", "csv", "cfg", "matches"):
        (files/sub).mkdir()
    (files/"cfg/path.cfg").write_text("tifPath images/\ncsvPath csv/\nsavePath matches/\nconfigFile cfg/config.cfg\n")
    config = "".join(f"{k} {v}\n" for k, v in job["config"].items())
    (files/"cfg/config.cfg").write_text(config)
    with (files/job["outputs"][2]).open("x") as record:
        record.write(config)
    grid = None
    for local in job["images"]:
        stem = Path(local).stem
        size, wkt, gt = _header(files, stem)
        spatial = (wkt, gt[1], gt[2], gt[4], gt[5])
        if grid is not None and grid != spatial:
            raise ValidationError("所选影像的投影、像元大小或方向不一致，请先统一正射网格")
        grid = spatial
        write_table(files/(stem+".csv"), files/"csv"/(stem+".csv"), size, job["labels"][stem])
        (files/local).rename(files/"images"/(stem+".tif"))


def _read(path, max_bytes):
    if (path.resolve() != path or not path.is_file() or path.stat().st_nlink != 1
            or not 0 < path.stat().st_size <= max_bytes):
        raise ValidationError("MatchCrater 缺失或无效的文件 " + path.name)
    lines = path.read_text(encoding="utf-8").strip().splitlines()
    if not lines:
        raise ValidationError("MatchCrater 文件无内容 " + path.name)
    return lines


def no_candidates(files, argv):
    # 该版在一侧有效坑数为 0 时返回 -1（255），须同时具备当前像对的 FALSE 终止标记。
    pair = argv[1].split("=")[1] + "_" + argv[2].split("=")[1]
    return _read(files/"matches"/pair/"match.log", 65536)[-1] == "FALSE"


def _key(path, size):
    lines = _read(path, 64*1024*1024)
    try:
        if (lines[:2] != ["IC", "Crater_Matched_Points"] or tuple(map(int, lines[2:4])) != size
                or int(lines[4]) != len(lines) - 5):
            raise ValueError
        for i, row in enumerate(lines[5:], 1):
            label, x, y = row.split()
            if (not re.fullmatch(r"P(?:20|50|100)m_" + str(i), label)
                    or not (0 <= float(x) < size[0] and 0 <= float(y) < size[1])):
                raise ValueError
            yield label, float(x), float(y)
    except (ValueError, IndexError) as exc:
        raise ValidationError("MatchCrater 点号、数量或像素范围异常 " + path.name) from exc


def _map(gt, x, y):
    # 与用户原始 C++ 及导出脚本一致，直接使用检测器坐标做变换。
    return gt[0] + x*gt[1] + y*gt[2], gt[3] + x*gt[4] + y*gt[5]


def _export(files, folder, prefix, left, right, names, writer):
    size1, _, gt1 = _header(files, left)
    size2, _, gt2 = _header(files, right)
    paths = [folder / f"{a}__{b}_{side}.key" for a, b in ((left, right), (right, left)) for side in "LR"]
    groups = [_key(p, size) for p, size in zip(paths, (size1, size2, size2, size1))]
    count = 0
    try:
        for first, second, back1, back2 in zip(*groups, strict=True):
            if first[0] != second[0] or first != back2 or second != back1:
                raise ValidationError("MatchCrater 左右及反向匹配记录不对应")
            label, x1, y1 = first
            _, x2, y2 = second
            writer.writerow([*names, label.replace("m_", "px_"), x1, y1, x2, y2,
                             *_map(gt1, x1, y1), *_map(gt2, x2, y2)])
            count += 1
    except ValidationError:
        raise
    except ValueError as exc:
        raise ValidationError("MatchCrater 左右及反向点数不一致") from exc
    for path in paths:
        path.rename(files / (prefix + "-" + path.name))
    return count


def finish(files, job):
    prefix = job["output"]
    passed = total = 0
    with (files/job["outputs"][0]).open("x", encoding="utf-8-sig", newline="") as table, \
            (files/job["outputs"][1]).open("x", encoding="utf-8-sig", newline="") as points:
        summary, matches = csv.writer(table), csv.writer(points)
        summary.writerow(["left", "right", "status", "before_ransac", "after_ransac", "exported_points"])
        matches.writerow(["left", "right", "id_diameter_bin_px", "x1_px", "y1_px", "x2_px", "y2_px",
                          "map_x1", "map_y1", "map_x2", "map_y2"])
        for left, right in job["pairs"]:
            folder = files / "matches" / (left + "_" + right)
            path = folder / "match.log"
            lines = _read(path, 65536)
            status = lines[-1]
            if status not in {"TRUE", "FALSE", "WARNING"}:
                raise ValidationError("MatchCrater 缺少像对终止状态 " + folder.name)
            counts = {m[1]: int(m[2]) for line in lines
                      if (m := re.fullmatch(r"(Before|After) ransac:\s*([0-9]+)", line))}
            names = [job["labels"][v] for v in (left, right)]
            count = 0
            if status == "TRUE":
                count = _export(files, folder, prefix, left, right, names, matches)
                passed += 1
                total += count
            summary.writerow([*names, status, counts.get("Before", ""), counts.get("After", ""), count])
            path.rename(files / f"{prefix}-{left}_{right}.log")
    review = "，需人工核查" if total else "，请查看像对汇总与日志"
    return f"通过匹配门槛 {passed}/{len(job['pairs'])} 对，导出 {total} 组候选" + review
