"""本机 YOLO 撞击坑检测的命令表、输出检查和 MatchCrater 数据交接。"""
import csv
import json
from pathlib import Path
import re
import struct
import zlib

from . import asp_schema, matchcrater
from .asp_schema import inp, opt, out
from .domain import ValidationError
from .extensions import file_entry

_RUNNER = Path(__file__).with_name("yolo_runner.py").resolve()
_BUNDLE = "02_03_crater_pipeline_portable_20261108/crater_pipeline_portable_20261108/02_extract"
_DETECT = "检测与筛选"
_TILE = "切片与尺度"
_STRETCH = "亮度处理"
_RUNTIME = "计算资源"


def _locations():
    home = Path.home()
    python = home/"crater-envs/yolov11/bin/python"
    if not python.is_file():
        for root in ("miniconda3/envs", "anaconda3/envs", "miniforge3/envs", ".conda/envs"):
            candidate = home / root / "yolov11/bin/python"
            if candidate.is_file():
                python = candidate
                break
    return python, home/_BUNDLE/"crater.py"


def detail(prefix=None, *, bindings=None):
    python, source = _locations()
    bindings = bindings or {}
    python = Path(bindings.get("yolo_python", python))
    source = Path(bindings.get("yolo_dir", source.parent)) / "crater.py"
    files = [python, _RUNNER, source, source.with_name("utils.py"), source.with_name("v8x.pt")]
    entries = [file_entry("YOLO Python", python, "python")]
    entries.extend(file_entry(p.name, p) for p in files[1:])
    missing = [row["name"] for row in entries if not row["present"]]
    fields = [
        inp("IMAGES", "按顺序选择 1–64 景单波段正射 GeoTIFF，可使用浮点辐亮度影像或 8 位影像",
            suffixes=(".tif", ".tiff"), multiple=True, min_items=1, max_items=64,
            description="用于撞击坑匹配的影像应具有相同的投影、分辨率和方向。检测保留各景原始行列坐标。"),
        out("OUTPUT", "结果前缀。分景生成检测 CSV 和一份全批汇总", prefix=True, preset="yolo"),
        opt("DRAW", "--draw", "boolean", "同时输出带检测框的 PNG 预览，便于核查", preset="true", group="输入与输出"),
        opt("CONF", "--conf", "double", "检测置信度下限，调高会减少低分候选", preset="0.3",
            minimum=0, maximum=1, group=_DETECT),
        opt("IOU", "--iou", "double", "单块内 YOLO 非极大值抑制的交并比阈值", preset="0.7",
            minimum=0, maximum=1, group=_DETECT, description="跨块合并沿用原程序的 nms_crater 规则。"),
        opt("MAX_DET", "--max-det", "integer", "每个切片保留的最大检测框数", preset="1000",
            minimum=1, maximum=3000, group=_DETECT),
        opt("MIN_ASPECT", "--min-aspect", "double", "检测框宽高比下限", preset="0.7",
            minimum=0, minimum_inclusive=False, group=_DETECT),
        opt("MAX_ASPECT", "--max-aspect", "double", "检测框宽高比上限", preset="1.43",
            minimum=0, minimum_inclusive=False, group=_DETECT),
        opt("IMGSZ", "--imgsz", "integer", "模型推理边长（像素），填写 32 的倍数", preset="640",
            minimum=320, maximum=1280, group=_TILE),
        opt("TILE", "--tile", "integer", "小尺度切片边长（原图像素），填写偶数", preset="640",
            minimum=128, maximum=2048, group=_TILE),
        opt("LARGE_TILE", "--large-tile", "integer", "大尺度切片边长（原图像素），设为 0 关闭", preset="5000",
            minimum=0, maximum=8192, group=_TILE,
            description="开启时为 1024–8192 的偶数且大于小尺度。短边不足时跳过大尺度。原程序仅保留尺寸值大于 300 像素且置信度大于 0.5 的大尺度候选。"),
        opt("STRETCH", "--stretch", "string", "推理前的亮度转换，仅作用于工作副本", preset="auto",
            options={"auto":"8 位原样使用，其余按百分位拉伸", "percentile":"强制百分位拉伸", "none":"仅接受 8 位输入"},
            group=_STRETCH),
        opt("LOW", "--low", "double", "拉伸下限百分位", preset="1", minimum=0, maximum=100, group=_STRETCH),
        opt("HIGH", "--high", "double", "拉伸上限百分位", preset="99.5", minimum=0, maximum=100, group=_STRETCH),
        opt("DEVICE", "--device", "string", "推理设备", preset="auto", group=_RUNTIME,
            options={"auto":"按环境自动选择", "cpu":"处理器", "cuda:0":"第一块可用 CUDA 显卡"}),
        opt("THREADS", "--threads", "integer", "CPU 推理线程数", preset="4", minimum=1, maximum=32, group=_RUNTIME),
    ]
    return dict(name="yolo_crater", title="YOLO 撞击坑自动检测", engine="custom", category="撞击坑匹配",
                argv_prefix=[str(python), "-B", "-u", str(_RUNNER), "--source", str(source)],
                prefix=str(python.parent.parent), tools=[str(p) for p in files],
                component_files=entries, runnable=not missing,
                reason="请在「基础配置 → 扩展组件」中接入 " + "、".join(missing) if missing else "",
                brief="使用本机 v8x.pt 检测正射影像上的撞击坑。完成后可直接将影像和检测表送入 MatchCrater。",
                description="使用原程序的模型与跨切片去重。按影像顺序输出编号表，原图像素坐标与检测框均不随预览缩放。"
                            "不向原图目录写文件。检测完成后在运行记录中点「用于撞击坑匹配」，或在匹配时选择本次检测记录。"
                            "检测框是算法候选，需核查。模型文件位于 " + str(files[-1]), examples=[], parameters=fields)


def validate(definition, params, partial=False):
    values = asp_schema.validate(definition, params, partial=partial)
    if "OUTPUT" in values and (values["OUTPUT"].lower()=="input" or
                              not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", values["OUTPUT"])):
        raise ValidationError("OUTPUT 请输入不带目录和扩展名的前缀")
    if int(values.get("IMGSZ", 0)) % 32:
        raise ValidationError("IMGSZ 需要是 32 的倍数")
    tile, large = int(values.get("TILE", 0)), int(values.get("LARGE_TILE", 0))
    if tile % 2 or large % 2 or (large and (large < 1024 or large <= tile)):
        raise ValidationError("切片边长应为偶数，LARGE_TILE 为 0 或至少 1024 且大于 TILE")
    if {"LOW", "HIGH"} <= values.keys() and float(values["LOW"]) >= float(values["HIGH"]):
        raise ValidationError("亮度拉伸下限 LOW 应小于上限 HIGH")
    if {"MIN_ASPECT", "MAX_ASPECT"} <= values.keys() and float(values["MIN_ASPECT"]) > float(values["MAX_ASPECT"]):
        raise ValidationError("检测框宽高比下限不能大于上限")
    return values


def plan(definition, params, sources):
    output = params["OUTPUT"]
    records = []
    outputs = [output+"-summary.csv"]
    for i, source in enumerate(sources, 1):
        base = f"{output}-{i:03d}"
        png = base+".png" if params["DRAW"]=="true" else ""
        records.append(dict(id=source["id"], name=Path(source["path"]).name, local=source["local"],
                            csv=base+".csv", png=png))
        outputs.append(base+".csv")
        if png:
            outputs.append(png)
    argv = [*definition["argv_prefix"], *asp_schema.flags(definition, params), *[s["local"] for s in sources]]
    return argv, dict(records=records, outputs=outputs)


def _regular(path, limit):
    if (path.resolve()!=path or not path.is_file() or path.stat().st_nlink!=1
            or not 0 < path.stat().st_size <= limit):
        raise ValidationError("检测结果缺失、过大或无效 " + path.name)


def check_png(path):
    _regular(path, 24*1024**2)
    # 工作台主环境不依赖 Pillow。逐块核对完整性，不解压像素。
    data = memoryview(path.read_bytes())
    if (data[:16] == b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" and len(data) >= 33
            and all(0 < v <= 2048 for v in struct.unpack_from(">II", data, 16))):
        pos, image = 8, False
        while pos+12 <= len(data):
            length, kind = struct.unpack_from(">I4s", data, pos)
            end = pos+8+length
            if end+4 > len(data) or zlib.crc32(data[pos+4:end]) != struct.unpack_from(">I", data, end)[0]:
                break
            if kind == b"IDAT" and length:
                image = True
            if kind == b"IEND":
                if not length and image and end+4 == len(data):
                    return
                break
            pos = end+4
    raise ValidationError("检测框预览不是完整有效的 PNG 缩略图")


def finish(files, job, poll):
    """发布前用匹配程序相同的输入规则逐行复核，空表也有完整表头。"""
    records = []
    with (files/job["outputs"][0]).open("x", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["image", "csv", "count", "width", "height", "device", "preview"])
        for record in job["records"]:
            poll()
            stem = Path(record["local"]).stem
            status = files/("."+stem+".json")
            _regular(status, 65536)
            try:
                info = json.loads(status.read_bytes())
                size, count, device = info["size"], info["count"], info["device"]
            except (KeyError, TypeError, ValueError) as exc:
                raise ValidationError("检测运行报告缺失或无效 " + record["name"]) from exc
            before = info.get("before_nms", count)
            if (not isinstance(size, list) or len(size)!=2 or not all(type(v) is int and v>0 for v in size)
                    or type(count) is not int or type(before) is not int or not 0 <= count <= before
                    or device not in ("cpu","cuda:0")):
                raise ValidationError("检测结果尺寸、数量或设备无效 " + record["name"])
            raw = files/(stem+".csv")
            _regular(raw, 64*1024**2)
            actual = matchcrater.write_table(raw, files/record["csv"], size, record["name"])
            if actual != count:
                raise ValidationError("检测表行数与运行报告不符 " + record["name"])
            raw.unlink()
            if record["png"]:
                preview = files/(stem+".png")
                check_png(preview)
                preview.rename(files/record["png"])
            label = record["name"]
            if label.lstrip().startswith(("=", "+", "-", "@")):
                label = "'" + label
            writer.writerow([label, record["csv"], count, *size, device, record["png"]])
            records.append({**record, "count": count, "device":device})
    return records
