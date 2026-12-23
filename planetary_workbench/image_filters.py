"""影像筛选。列表、跨页全选和条件勾选共用同一组范围定义。"""

from datetime import date, datetime, timezone
import math
from pathlib import Path
import re

from .domain import ValidationError

SENSORS = {"lroc_nac": "LROC NAC", "shadowcam": "ShadowCam"}
AVAILABILITY = ("not_checked", "attributes_match", "missing", "not_file", "inaccessible",
                "changed", "metadata_changed")
_COMMON = {"sensor": SENSORS, "start": None, "end": None, "resolution": 1e9}
_LOCAL = {**_COMMON, "extension": ("img", "cub", "tif", "jp2", "fits"),
          "availability": AVAILABILITY, "level": ("EDR", "CDR"), "size": 1e10}
_ONLINE = {**_COMMON, "incidence": 180, "emission": 180}
_NAMES = {"resolution": "分辨率", "size": "文件大小", "incidence": "入射角", "emission": "出射角"}


def validate(filters, *, local=False):
    if filters is None:
        return {}
    if not isinstance(filters, dict):
        raise ValidationError("影像筛选条件应为对象")
    allowed = _LOCAL if local else _ONLINE
    for key, value in filters.items():
        if not isinstance(key, str):
            raise ValidationError("影像筛选条件的名称无效")
        if key in ("start", "end"):
            try:
                if len(value) != 10 or date.fromisoformat(value).isoformat() != value:
                    raise ValueError()
            except (ValueError, TypeError):
                raise ValidationError("请选择有效的 UTC 日期") from None
        elif key in allowed and isinstance(allowed[key], (dict, tuple)):
            if not isinstance(value, str) or value not in allowed[key]:
                raise ValidationError("影像筛选选项无效")
        else:
            bound, _, field = key.partition("_")
            if bound not in ("min", "max") or field not in _NAMES or field not in allowed:
                raise ValidationError("存在不支持的影像筛选条件")
            if type(value) not in (int, float) or not 0 <= value <= allowed[field]:
                raise ValidationError(_NAMES[field] + "超出筛选范围")
    if filters.get("start", "") > filters.get("end", "9999-12-31"):
        raise ValidationError("开始日期不能晚于结束日期")
    for field, label in _NAMES.items():
        if filters.get("min_" + field, 0) > filters.get("max_" + field, math.inf):
            raise ValidationError(label + "下限不能大于上限")
    return filters


def _day(value):
    try:
        moment = datetime.fromisoformat(value)
        return (moment.astimezone(timezone.utc) if moment.tzinfo else moment).date().isoformat()
    except (OverflowError, ValueError, TypeError):
        return None


def matches(filters, **fields):
    for key, expected in filters.items():
        if key in ("start", "end"):
            day = _day(fields.get("observed"))
            if not day or (day < expected if key == "start" else day > expected):
                return False
        elif key.startswith(("min_", "max_")):
            actual = fields.get(key[4:])
            if type(actual) not in (int, float) or not math.isfinite(actual):
                return False
            if (key.startswith("min_") and actual < expected) or (key.startswith("max_") and actual > expected):
                return False
        elif fields.get(key) != expected:
            return False
    return True


def local_match(filters, path, product, instrument, level, size, availability, resolution, observed):
    # 仅建立了文件名索引的标准 NAC、ShadowCam 产品也能按仪器筛选。
    filename = Path(path)
    instrument = str(instrument or "").lower()
    sensor = ("shadowcam" if instrument in ("shadowcam", "kplo") else
              "lroc_nac" if instrument in ("lroc nac", "nac", "nacl", "nacr", "lro") else "")
    scene = re.match(r"^M\d{9,10}([SLR])([EC])?(?:[._-]|$)", str(product or filename.stem).upper())
    if scene:
        sensor = sensor or ("shadowcam" if scene[1] == "S" else "lroc_nac")
        if scene[2] and not level and str(product or filename.stem).upper() == scene[0]:
            level = {"C": "CDR", "E": "EDR"}[scene[2]]
    ext = filename.suffix[1:].lower()
    return matches(filters, sensor=sensor, extension={"tiff": "tif", "fit": "fits"}.get(ext, ext),
                   level=str(level or "").upper(), size=size / 1024**2, availability=availability,
                   resolution=resolution, observed=observed)


def online_sql(filters, where, args):
    """索引的时间列已统一到 UTC。只向 SQL 写入固定列名，值始终参数化。"""
    for key, value in filters.items():
        if key == "sensor":
            prefix = {"shadowcam": "luna_shadowcam_pds:", "lroc_nac": "luna_lroc_pds_nac_edrcdr:"}[value]
            where.append("instr(canonical,?)=1")
            args.append(prefix)
        elif key in ("start", "end"):
            where.append("substr(observed,1,10)" + (">=?" if key == "start" else "<=?"))
            args.append(value)
        else:
            column = {"resolution": "resolution", "emission": "emission", "incidence": "incidence"}[key[4:]]
            where.append(column + (">=?" if key.startswith("min_") else "<=?"))
            args.append(value)


def request(payload, fields):
    if not isinstance(payload, dict) or set(payload) != {"operation", "filters"}:
        raise ValidationError("请提供筛选条件和勾选操作")
    operation, filters = payload["operation"], payload["filters"]
    if (operation not in ("count", "add", "remove", "replace")
            or not isinstance(filters, dict) or not filters.keys() <= fields):
        raise ValidationError("不支持的勾选操作或筛选条件")
    return operation, filters
