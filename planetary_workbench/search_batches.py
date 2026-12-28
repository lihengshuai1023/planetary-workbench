"""SER 只提供有上限的结果集。以 UTC 观测开始时刻切分，按产品编号核对并集。"""

import hashlib
import json
import zlib
from datetime import datetime, time, timedelta, timezone

from .domain import ValidationError
from .observation_time import observation_utc, in_date_range


class ResponseTooLarge(ValidationError):
    """单次响应过大，可以缩短时间范围重查。"""


class MetadataTimeout(ValidationError):
    """目录查询超时，区别于限流、连接错误和用户主动停止。"""


def _timeout_ranges(lo, hi, source):
    """长时间段超时后，在数据密集的年份用短批次重查。两端均查询，不能假定任务起止日期。"""
    step = timedelta(days=75 if source == 'shadowcam' else 10)
    tick = timedelta(microseconds=1)
    first = max(lo, datetime(2022 if source == 'shadowcam' else 2008, 1, 1))
    last = min(hi, datetime(datetime.now(timezone.utc).year, 12, 31, 23, 59, 59, 999999))
    if hi - lo < step or first >= last:
        mid = lo + (hi - lo) // 2
        return [(lo, mid), (mid + tick, hi)]
    spans = [(lo, first - tick)] if lo < first else []
    while last - first >= step:
        spans.append((first, first + step - tick))
        first += step
    spans.append((first, last))
    if last < hi:
        spans.append((last + tick, hi))
    return spans


def _stamp(value):
    return value.isoformat(timespec='microseconds') + 'Z'


def _instant(value):
    moment = observation_utc(value)
    return moment.replace(tzinfo=None) if moment else None


def within_dates(rows, criteria):
    """仅核对用户限定的日期。未限制日期时保留无时间的原始记录。"""
    start, end = criteria.get("start_date"), criteria.get("end_date")
    if not (start or end):
        return rows
    return [row for row in rows if in_date_range(row.get("start_time"), start, end)]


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


def collect(db, criteria, initial, url, fetch, unpack, report, *, window=None, checkpoint=False):
    """临时库保存每份唯一原记录。父批保留，用于子批失败时显示可用部分。"""
    from .online_search import DATASETS, query_url, scene_key

    db.execute('CREATE TABLE IF NOT EXISTS raw (id TEXT PRIMARY KEY, scene TEXT, data TEXT)')
    if not checkpoint:
        db.execute('CREATE INDEX raw_scene ON raw(scene)')
    if window:
        # 仅保留区外产品的编号。完整性核对用整个目录，显示和建索引用区内候选。
        db.execute('CREATE TABLE scanned(id TEXT PRIMARY KEY) WITHOUT ROWID')
    prefix = DATASETS[criteria['source']][0] + ':'
    lower = datetime.fromisoformat(criteria['start_date']) if criteria['start_date'] else datetime.min
    upper = (datetime.combine(datetime.fromisoformat(criteria['end_date']).date(), time.max)
             if criteria['end_date'] else datetime.max)
    pending = [(lower, upper, None, 0)]
    requests, issues = [], []
    target = None
    count = transferred = unknown = kept = 0
    if checkpoint:
        # 目录同步专用，按已提交批次恢复。未完成的批次不进入正式目录。
        saved = db.execute("SELECT state FROM sync WHERE url=?", (url,)).fetchone()
        if saved and saved[0]:
            state = json.loads(saved[0])
            requests, target, count, transferred = state[:4]
            pending = [(datetime.fromisoformat(a), datetime.fromisoformat(b),
                        (fp[0], bytes.fromhex(fp[1])) if fp else None, n)
                       for a, b, fp, n in state[4]]
    timed_out = any(r.get('timeout') for r in requests)
    while pending:
        if checkpoint and requests:
            stack = [(a.isoformat(), b.isoformat(), (fp[0],fp[1].hex()) if fp else None,n)
                     for a,b,fp,n in pending]
            db.execute("UPDATE sync SET state=?, n=? WHERE url=?",
                       (json.dumps([requests,target,count,transferred,stack]), count, url))
            db.commit()
        lo, hi, previous, repeated = pending.pop()
        first = not requests
        address = url if first else query_url(criteria, (_stamp(lo), _stamp(hi)))
        report(stage='fetch', requests=len(requests)+1, received=count, total=target,
               **({'time_batches': timed_out} if checkpoint else {}))
        entry = {'url': address}
        requests.append(entry)
        try:
            if first and not checkpoint:
                if initial is None:
                    raise ResponseTooLarge('首批响应超过限制')
                response, digest = initial
            else:
                response, digest = fetch(address)
            rows, total = unpack(response, criteria)
            if first:
                target = total
            entry.update(sha256=digest, total_reported=total, received=len(rows))
            rows = within_dates(rows, criteria)
            excluded = entry["received"] - len(rows)
            transferred += len(rows)
            if window:
                matched = []
                for index, row in enumerate(rows):
                    if index % 500 == 0:
                        report(stage='filter', received=count, total=target, candidates=kept)
                    if not db.execute('INSERT OR IGNORE INTO scanned VALUES(?)',(row['identifier'],)).rowcount:
                        continue
                    count += 1
                    hit = window.intersects(row)
                    if hit is not False:
                        matched.append(row)
                        unknown += hit is None
                        kept += 1
            else:
                matched = rows
            before = db.total_changes
            def records():
                for r in matched:
                    key = prefix+r['identifier']
                    if checkpoint and db.execute("SELECT 1 FROM raw WHERE id=?",(key,)).fetchone():
                        continue
                    data = json.dumps(r, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
                    yield key, None if checkpoint else scene_key(key), zlib.compress(data.encode(), 1) if checkpoint else data
            db.executemany('INSERT OR IGNORE INTO raw VALUES (?,?,?)', records())
            if not window:
                count += db.total_changes - before
            if excluded:
                # 误回的条数不能当作重复项，来源总数也不再能证明查询完整。
                entry["date_excluded"] = excluded
                issues.append(f"本批排除 {excluded} 条 UTC 日期未知或超出范围的记录。总数待核对。")
                target = None
                break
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
            # SER 常按新到旧返回。优先查末条时刻及更早记录，同一时刻的另一侧相机也要保留。
            # 另一段仍进断点栈，只有全局唯一产品数与来源一致时才可以提前结束。
            if (checkpoint and target is not None and not repeated and len(times)==len(rows)
                    and times and lo < times[-1] < times[0] <= hi
                    and all(a >= b for a, b in zip(times, times[1:]))):
                pending.append((times[-1] + timedelta(microseconds=1), hi, fingerprint, 0))
                pending.append((lo, times[-1], fingerprint, 0))
                continue
        except ResponseTooLarge:
            times = []
            entry['oversize'] = True
            fingerprint = None
            repeated = 0
        except ValidationError as exc:
            # 一次目录同步只因超时改用短批一次。再次超时保留进度，避免断网时一直重试。
            if (checkpoint and not timed_out and isinstance(exc, MetadataTimeout)
                    and hi - lo >= timedelta(days=30)):
                timed_out = entry['timeout'] = True
                spans = _timeout_ranges(lo, hi, criteria['source'])
                pending.extend((a, b, None, 0) for a, b in reversed(spans))
                continue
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

    if not checkpoint:
        db.commit()
    if target is None and not issues:
        # 首次响应过大时，用不重叠的完整叶子批次核对总数。
        target = sum(b['total_reported'] for b in requests
                     if 'received' in b and b['received'] == b['total_reported'])
    if target is not None and count != target and not issues:
        issues.append('去重后的产品数量与来源总数不符')
    if not count and issues and not requests[-1].get("date_excluded"):
        raise ValidationError(issues[0])
    digest = hashlib.sha256(json.dumps(requests, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    result = dict(total_reported=target, received=count, deduplicated=transferred-count,
                truncated=bool(issues), batch_issue='；'.join(issues), batch_count=len(requests),
                query_batches=requests, response_sha256=digest)
    if window:
        db.execute('DROP TABLE scanned')
        result.update(catalog_received=count, catalog_total=target, window_unknown=unknown,
                      received=kept, total_reported=None if issues else kept)
    return result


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
