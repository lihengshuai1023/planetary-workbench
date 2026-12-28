"""影像元数据的 UTC 日界计算。原始时间串由标签与目录保留。"""

import re
from datetime import datetime, timezone


# 与检索表中的 observationUTC 一致。fromisoformat 单独使用会把 +00:60
# 进位为 +01:00，也允许任意字符分隔日期和时间。
_OBSERVATION = re.compile(
    r"(?:\d{4}-\d\d-\d\d|\d{8})(?:[Tt ]\d\d(?::\d\d(?::\d\d)?|(?:\d\d){1,2})?"
    r"(?:[.,]\d+)?(?:Z|[+-]\d\d(?::?[0-5]\d)?)?)?", re.ASCII)


def observation_utc(value):
    """仅用于影像目录的日历日期和排序。未注明时区按 UTC，未知或越界返回 None。"""
    if not isinstance(value, str) or not _OBSERVATION.fullmatch(value):
        return None
    try:
        moment = datetime.fromisoformat(value)
        return moment.astimezone(timezone.utc) if moment.tzinfo else moment.replace(tzinfo=timezone.utc)
    except (OverflowError, ValueError, TypeError):
        return None


def in_date_range(value, start, end):
    moment = observation_utc(value)
    if moment is None:
        return False
    day = moment.date().isoformat()
    return (not start or day >= start) and (not end or day <= end)
