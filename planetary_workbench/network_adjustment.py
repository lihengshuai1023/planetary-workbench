"""将指定控制网版本中的直接量测对写入 ASP 双景相对平差。"""

import math
import re
import struct
from pathlib import Path

from .control_graph import MAX_MATCHES
from .domain import ValidationError

MIN_MATCHES = 30
PREFIX = "control/run"
MATCH_FILE = PREFIX + "-left__right.match"
# 与 ASP 3.7 parse_match_file.py 中的无描述子 interest point 记录一致，无字节填充。
COUNTS = struct.Struct("<QQ")
POINT = struct.Struct("<ffiifff?IIQ")


def network_reference(value):
    if (not isinstance(value, dict) or set(value) != {"run_id", "version"}
            or not all(isinstance(s, str) and re.fullmatch("[0-9a-f]{32}", s) for s in value.values())):
        raise ValidationError("请选择任务中已保存的控制网和筛选版本")
    return dict(value)


def _sha(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value)


def check_pair(pair, opts, images):
    """只允许同一顺序、同一像元网格的整幅相机 CUB，不能复用原片或裁片的量测。"""
    selection = opts["control_network"]
    if (not isinstance(pair, dict) or not _sha(pair.get("sha256"))
            or any(pair.get(k) != selection[k] for k in ("run_id", "version"))
            or not isinstance(pair.get("images"), list) or len(pair["images"]) != 2
            or len(images) != 2 or opts["image_ids"] != [i["id"] for i in images]):
        raise ValidationError("控制网版本、摘要或双景顺序不一致")
    for source, image in zip(pair["images"], images):
        if (not isinstance(source, dict) or not _sha(source.get("sha256"))
                or source.get("id") != image["id"] or source.get("path") != image["path"]
                or source.get("width") != image["samples"] or source.get("height") != image["lines"]):
            raise ValidationError("控制网影像与当前输入的顺序、路径或尺寸不一致")
        if (Path(image["path"]).suffix.lower() != ".cub" or image["level"] != "calibrated"
                or not image.get("attached_camera")):
            raise ValidationError("控制网平差仅支持已定标且已附加相机表的整幅 CUB，请用相机检查后的影像建网")
    matches = pair.get("matches")
    if not isinstance(matches, list) or not MIN_MATCHES <= len(matches) <= MAX_MATCHES:
        raise ValidationError(f"平差要求当前像对有 {MIN_MATCHES}–{MAX_MATCHES} 个已保留的直接匹配点")
    limits = [v for image in images for v in (image["samples"], image["lines"])]
    for point in matches:
        if (not isinstance(point, list) or len(point) != 4
                or any(type(x) not in (float, int) or not 0 <= x <= bound - 1 or not math.isfinite(x)
                       for x, bound in zip(point, limits))):
            raise ValidationError("控制网量测必须是左右片范围内的零基列、行坐标")


def write_matches(work, matches):
    """x、y 为原影像像元中心的零基浮点坐标。依次写完全部左点、全部右点。"""
    path = work / MATCH_FILE
    path.parent.mkdir(mode=0o700)
    with path.open("xb") as stream:
        stream.write(COUNTS.pack(len(matches), len(matches)))
        for index in (0, 2):
            for xy in matches:
                x, y = xy[index:index + 2]
                stream.write(POINT.pack(x, y, int(x), int(y), 0.0, 1.0, 1.0, False, 0, 0, 0))
    return ["--match-files-prefix", PREFIX, "--skip-matching"]
