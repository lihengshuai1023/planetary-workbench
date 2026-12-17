"""LROC NAC PDS3 CDR 的定量值和相机标签。仅映射可核验的固定字段。"""

import math
import re
from datetime import datetime

from .domain import ValidationError
from .labels import scalar

# 对应 ISIS LroNacInstrument.trn，SampleFirstPixel 的默认值为 0。
TIME = r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,9})?Z?"
CLOCK = r"\d{1,2}/\d{1,12}:\d{1,6}"
NUMBER = r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+-]?\d{1,3})?"
CODES = {
    "NULL": -32768,
    "LOW_REPR_SATURATION": -32767,
    "LOW_INSTR_SATURATION": -32766,
    "HIGH_INSTR_SATURATION": -32765,
    "HIGH_REPR_SATURATION": -32764,
    "VALID_MINIMUM": -32752,
}


def describe_cdr(entries, product, width):
    """从同一 IMG 拷贝仪器元数据，禁止把未解释的标签内容写入新 PVL。"""

    def field(key, pattern, path=()):
        found = [scalar(v["value"]) for v in entries if v["path"] == list(path) and v["key"] == key]
        if len(found) != 1 or not re.fullmatch(pattern, found[0] or ""):
            raise ValidationError(f"NAC CDR 缺少或不支持 {key}，请检查归档标签")
        return found[0]

    image = ("IMAGE",)
    field("RECORD_TYPE", "FIXED_LENGTH")
    field("SAMPLE_TYPE", "LSB_INTEGER", image)
    field("UNIT", r"(?i:Scaled I/F)", image)
    for key, num in CODES.items():
        field(key, str(num), image)
    scale = float(field("SCALING_FACTOR", NUMBER, image))
    if not math.isclose(scale, 1.0 / 32767, rel_tol=1e-9):
        raise ValidationError("当前只支持按 32767 缩放的 NAC CDR I/F")
    for key in ("OFFSET", "LINE_PREFIX_BYTES", "LINE_SUFFIX_BYTES"):
        if any(v["path"] == ["IMAGE"] and v["key"] == key for v in entries):
            field(key, r"0(?:\.0+)?", image)
    side = product[-2]
    frame = field("FRAME_ID", "LEFT" if side == "L" else "RIGHT")
    summing = field("CROSSTRACK_SUMMING", "[12]")
    if width * int(summing) != 5064:
        raise ValidationError("NAC CDR 行宽与横向合并因子不一致")
    mission = field("MISSION_NAME", "LUNAR RECONNAISSANCE ORBITER")
    start = field("START_TIME", TIME)
    stop = field("STOP_TIME", TIME)
    preroll = field("LRO:PREROLL_TIME", TIME)
    try:
        delta = (datetime.fromisoformat(start) - datetime.fromisoformat(preroll)).total_seconds()
    except (ValueError, TypeError) as exc:
        raise ValidationError("NAC CDR 预滚时间无效") from exc
    if not 0 <= delta < 3600:
        raise ValidationError("NAC CDR 预滚时间与观测时段不符")
    exposure = field("LINE_EXPOSURE_DURATION", NUMBER + r"[ ]*<ms>")
    if not 0 < float(exposure.split("<")[0]) < 1000:
        raise ValidationError("NAC CDR 的行曝光时间无效")
    instrument = {
        "SpacecraftName": f'"{mission}"',
        "InstrumentHostName": f'"{mission}"',
        "InstrumentHostId": "LRO",
        "InstrumentName": f'"LUNAR RECONNAISSANCE ORBITER NARROW ANGLE CAMERA {frame}"',
        "InstrumentId": "NAC" + side,
        "FrameId": frame,
        "TargetName": "MOON",
        "PrerollTime": preroll,
        "StartTime": start,
        "StopTime": stop,
        "SpacecraftClockPrerollCount": field("LRO:SPACECRAFT_CLOCK_PREROLL_COUNT", CLOCK),
        "SpacecraftClockStartCount": field("SPACECRAFT_CLOCK_START_COUNT", CLOCK),
        "SpacecraftClockStopCount": field("SPACECRAFT_CLOCK_STOP_COUNT", CLOCK),
        "LineExposureDuration": exposure,
        "SpatialSumming": summing,
        "SampleFirstPixel": "0",
    }
    for suffix in ("SCS", "FPA", "FPGA", "Telescope"):
        name = "LRO:TEMPERATURE_" + suffix.upper()
        instrument["Temperature" + suffix] = field(name, NUMBER + r"[ ]*<degC>")
        instrument["Temperature" + suffix + "Raw"] = field(name + "_RAW", r"\d{1,6}")
    groups = {
        "Instrument": instrument,
        "BandBin": {
            "FilterName": "BroadBand",
            "Center": field("CENTER_FILTER_WAVELENGTH", NUMBER + r"[ ]*<nm>"),
            "Width": field("BANDWIDTH", NUMBER + r"[ ]*<nm>"),
        },
        "Kernels": {"NaifFrameCode": "-85600" if side == "L" else "-85610"},
        "Radiometry": {
            "RadiometricType": "IOF",
            "CalibrationSource": "LROC_CDR",
            "SourceProductId": product,
        },
    }
    return {"scale": scale, "groups": groups}


def camera_label(info):
    lines = []
    for group, values in info["groups"].items():
        lines.append("  Group = " + group)
        lines.extend(f"    {k} = {v}" for k, v in values.items())
        lines.append("  End_Group")
    lines.extend(("End", ""))
    return "\n".join(lines)
