"""SER 只提供有上限的结果集。以 UTC 观测开始时刻切分，按产品编号核对并集。"""

import hashlib
import json
from datetime import datetime, time, timedelta, timezone

from .domain import ValidationError


class ResponseTooLarge(ValidationError):
    """单次响应过大，可以缩短时间范围重查。"""


def _stamp(value):
    return value.isoformat(timespec='microseconds') + 'Z'


def _instant(value):
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo:
            return parsed.astimezone(timezone.utc).replace(tzinfo=None)
        return parsed
    except (ValueError, TypeError, OverflowError):
        return None


def _boundary(lo, hi, times, repeated):
    # 用户指定的短时间窗直接平分。开放端点不假设任务的最早或最晚日期。
    if not repeated and hi - lo <= timedelta(days=36525):
        return lo + (hi - lo) // 2
    if times:
        # 记录集中在长时间窗的同一端时，下一次用样本中位时刻切开。
        times.sort()
        pivot = times[(len(times)-1) // 2]
        if pivot == hi or (pivot == times[-1] and times[0] < pivot):
            pivot -= timedelta(microseconds=1)
        return pivot
    for year in (datetime.now(timezone.utc).year, 2000):
        pivot = datetime(year, 1, 1)
        if lo < pivot < hi:
            return pivot
    return lo + (hi - lo) // 2


def collect(db, criteria, initial, url, fetch, unpack, report):
    """临时库保存每份唯一原记录。父批保留，用于子批失败时显示可用部分。"""
    from .online_search import DATASETS, query_url, scene_key

    db.execute('CREATE TABLE raw (id TEXT PRIMARY KEY, scene TEXT, data TEXT)')
    db.execute('CREATE INDEX raw_scene ON raw(scene)')
    prefix = DATASETS[criteria['source']][0] + ':'
    lower = datetime.fromisoformat(criteria['start_date']) if criteria['start_date'] else datetime.min
    upper = (datetime.combine(datetime.fromisoformat(criteria['end_date']).date(), time.max)
             if criteria['end_date'] else datetime.max)
    pending = [(lower, upper, None, 0)]
    requests, issues = [], []
    target = None
    count = transferred = 0
    while pending:
        lo, hi, previous, repeated = pending.pop()
        first = not requests
        address = url if first else query_url(criteria, (_stamp(lo), _stamp(hi)))
        report(stage='fetch', requests=len(requests)+1, received=count, total=target)
        entry = {'url': address}
        requests.append(entry)
        try:
            if first:
                if initial is None:
                    raise ResponseTooLarge('首批响应超过限制')
                response, digest = initial
            else:
                response, digest = fetch(address)
            rows, total = unpack(response, criteria)
            if first:
                target = total
            entry.update(sha256=digest, total_reported=total, received=len(rows))
            transferred += len(rows)
            before = db.total_changes
            db.executemany('INSERT OR IGNORE INTO raw VALUES (?,?,?)',
                           ((prefix+r['identifier'], scene_key(prefix+r['identifier']),
                             json.dumps(r, ensure_ascii=False, allow_nan=False, separators=(',', ':'))) for r in rows))
            count += db.total_changes - before
            if target is not None and count >= target:
                if count != target:
                    issues.append('来源总数在检索期间发生变化')
                break
            if total == len(rows):
                continue
            # 服务忽略时间条件时不能让相同的截断页无限分裂。
            identifiers = sorted(row['identifier'] for row in rows)
            fingerprint = (total, hashlib.sha256('|'.join(identifiers).encode()).digest())
            times = [t for r in rows if (t := _instant(r.get('start_time'))) is not None and lo <= t <= hi]
            repeated = repeated + 1 if fingerprint == previous else 0
            if repeated and (not times or repeated >= 3):
                issues.append('来源连续返回相同的截断记录')
                break
        except ResponseTooLarge:
            times = []
            entry['oversize'] = True
            fingerprint = None
            repeated = 0
        except ValidationError as exc:
            if not count:
                raise
            issues.append(str(exc)[:250])
            break
        if lo >= hi:
            issues.append('同一观测时刻的记录仍超过单批上限')
            break
        pivot = _boundary(lo, hi, times, repeated)
        # SER 的 rng 两端均包含。按微秒切分，当日数据过多时也可继续拆分。
        pending.append((pivot + timedelta(microseconds=1), hi, fingerprint, repeated))
        pending.append((lo, pivot, fingerprint, repeated))

    db.commit()
    if target is None and not issues:
        # 首次响应过大时，用不重叠的完整叶子批次核对总数。
        target = sum(b['total_reported'] for b in requests
                     if 'received' in b and b['received'] == b['total_reported'])
    if target is not None and count != target and not issues:
        issues.append('去重后的产品数量与来源总数不符')
    if not count and issues:
        raise ValidationError(issues[0])
    digest = hashlib.sha256(json.dumps(requests, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    return dict(total_reported=target, received=count, deduplicated=transferred-count,
                truncated=bool(issues), batch_issue='；'.join(issues), batch_count=len(requests),
                query_batches=requests, response_sha256=digest)


def collect_wrapped(db, criteria, initial, url, fetch, unpack, report):
    """两侧各自分页核对来源总数，最后按产品主键去掉跨缝重叠项。"""
    from .online_search import query_url
    west = criteria | {"bounds": criteria["bounds"] | {"east": 180}}
    east = criteria | {"bounds": criteria["bounds"] | {"west": -180}}
    first = collect(db, west, initial, url, fetch, unpack, report)
    db.execute('DROP INDEX raw_scene')
    db.execute('ALTER TABLE raw RENAME TO first_half')
    second_url = query_url(east)

    def report_second(**fields):
        fields["requests"] += first["batch_count"]
        fields["received"] += first["received"]
        fields["total"] = None
        report(**fields)

    report_second(stage='fetch', requests=1, received=0)
    try:
        initial = fetch(second_url)
    except ResponseTooLarge:
        initial = None
    second = collect(db, east, initial, second_url, fetch, unpack, report_second)
    db.execute('INSERT OR IGNORE INTO raw SELECT * FROM first_half')
    db.execute('DROP TABLE first_half')
    db.commit()
    received = db.execute('SELECT count(*) FROM raw').fetchone()[0]
    transferred = sum(b['received'] + b['deduplicated'] for b in (first,second))
    batches = first['query_batches'] + second['query_batches']
    issue = '；'.join(b['batch_issue'] for b in (first,second) if b['batch_issue'])
    digest = hashlib.sha256(json.dumps(batches, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    return dict(total_reported=None if issue else received, received=received, deduplicated=transferred-received,
                truncated=bool(issue), batch_issue=issue, batch_count=len(batches), longitude_slices=2,
                query_batches=batches, response_sha256=digest)


def raw_scenes(db):
    """同一相机的 E、C 可以分属不同批次。在空间复核前按景归并。"""
    for scene, in db.execute('SELECT scene FROM raw GROUP BY scene ORDER BY min(rowid)'):
        yield [json.loads(data) for data, in db.execute(
            'SELECT data FROM raw WHERE scene=? ORDER BY rowid', (scene,))]
