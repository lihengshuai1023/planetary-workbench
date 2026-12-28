"""缓存回收建议、显式重复核对，以及仅限工作台可再获取缓存的两步清理。"""

import fcntl
import hashlib
import json
import os
import re
import secrets
import sqlite3
import stat
import time
from collections import defaultdict
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

from . import kplo_kernels, lro_kernels, laser_sources, run_scratch, control_cache
from .archive_files import READ_FLAGS, attrs, directory, regular_stat
from .data_inventory import _connection, _key as _file_id
from .domain import ConflictError, ValidationError
from .lunar_tiles import LunarTiles
from .store import now

LIMIT = 500
PREVIEW_SECONDS = 600
IDENTITY = ('dev', 'ino', 'size', 'mtime_ns', 'ctime_ns')


def _selection(payload, *, allow_all=False):
    if not isinstance(payload, dict) or set(payload) - {'ids'}:
        raise ValidationError('仅按已登记的数据编号选择文件')
    if allow_all and not payload:
        return None
    ids = payload.get('ids')
    if (not isinstance(ids, list) or not 1 <= len(ids) <= LIMIT
            or not all(isinstance(v, str) and re.fullmatch('[a-f0-9]{64}', v) for v in ids)
            or len(set(ids)) != len(ids)):
        raise ValidationError(f'请选择 1 到 {LIMIT} 个不重复的数据编号')
    return ids


def _check(facts, entry):
    if (facts is None or not stat.S_ISREG(facts.st_mode) or facts.st_nlink != entry['nlink']
            or attrs(facts) != [entry[k] for k in IDENTITY]):
        raise ValidationError('文件已变化或缺失，请重新预览')


@contextmanager
def _read_checked(parent, entry, magic=None):
    name = Path(entry['path']).name
    _check(regular_stat(parent, name), entry)
    with os.fdopen(os.open(name, READ_FLAGS, dir_fd=parent), 'rb') as stream:
        _check(os.fstat(stream.fileno()), entry)
        if magic and stream.peek(len(magic))[:len(magic)] != magic:
            raise ValidationError('缓存文件头不符合来源记录')
        yield stream
        _check(os.fstat(stream.fileno()), entry)
    _check(regular_stat(parent, name), entry)


def _digest(parent, entry, *, md5=False, magic=None):
    algorithm = hashlib.md5(usedforsecurity=False) if md5 else hashlib.sha256()
    with _read_checked(parent, entry, magic) as stream:
        remaining = entry['size']
        while remaining:
            block = stream.read(min(remaining, 1024 * 1024))
            if not block:
                raise ValidationError('读取期间文件被截断')
            algorithm.update(block)
            remaining -= len(block)
    return algorithm.hexdigest()


def _metadata(parent, name, maximum, entry=None):
    with os.fdopen(os.open(name, READ_FLAGS, dir_fd=parent), 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > maximum:
            raise ValidationError('缓存来源记录无效')
        if entry is not None:
            _check(info, entry)
        data = stream.read(maximum + 1)
        if len(data) > maximum or info.st_size != len(data):
            raise ValidationError('缓存来源记录已变化')
        obj = json.loads(data)
        if not isinstance(obj, dict):
            raise ValidationError('缓存来源记录格式无效')
        return obj


@contextmanager
def _exclusive(parent, name, *, create=False):
    flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK | (os.O_CREAT if create else 0)
    fd = os.open(name, flags, 0o600, dir_fd=parent)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValidationError('缓存锁文件异常')
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def _disallow(entry):
    if not entry or entry['status'] != 'present':
        return '索引记录缺失、已变化或不可用'
    if entry['locked']:
        return '手动锁定。请先解锁后重新预览。'
    if entry.get('cleanup') == 'kernel':
        return '这是本地按景核。请单独使用「回收按景核」核对路径并确认。'
    if entry.get('cleanup') == 'protected' and entry.get('cleanup_hint'):
        return entry['cleanup_hint']
    if entry['task_ids'] and not entry.get('scratch') and not entry.get('supplement'):
        return '有关联任务或续算依赖'
    if entry['protected']:
        return '、'.join(entry['reasons']) or '受保护文件'
    if not (entry['managed'] and (entry['cache'] or entry.get('scratch')) and entry['nlink'] == 1):
        return '仅允许清理工作台中可重新获取的独立缓存'
    if _file_id(entry['path']) != entry['id']:
        return '缓存路径与编号不一致'
    return ''


def _idle(entry, cutoff):
    last = entry['mtime_ns'] / 1e9
    if entry['last_used']:
        last = max(last, datetime.fromisoformat(entry['last_used']).timestamp())
    return max(0, int((cutoff - last) // 86400))


class DataCleanup:
    def __init__(self, inventory):
        self.inventory = inventory
        self.root = inventory.data_dir
        self.tiles = LunarTiles(self.root / 'cache' / 'lunar-tiles')
        self._plans = {}

    def _tile_url(self, path):
        parts = path.relative_to(self.tiles.root).parts
        if (len(parts) != 4 or parts[0] not in self.tiles.layers or path.suffix != '.png'
                or not all(re.fullmatch('0|[1-9][0-9]{0,8}', n) for n in (*parts[1:3], path.stem))):
            raise ValidationError('请选择完整、已登记的底图瓦片')
        layer = self.tiles.layers[parts[0]]
        z, y, x = map(int, (parts[1], parts[2], path.stem))
        if z >= len(layer['grids']):
            raise ValidationError('无效的瓦片级别')
        grid = layer['grids'][z]
        if x >= grid['size'][0] or y >= grid['size'][1]:
            raise ValidationError('无效的瓦片坐标')
        url = layer['template'].replace('{TileMatrix}', grid['id']).replace('{TileRow}', str(y)).replace('{TileCol}', str(x))
        if not url.startswith('https://trek.nasa.gov/tiles/Moon/'):
            raise ValidationError('不支持的瓦片来源')
        return url

    def _bundle(self, entry, rows):
        """只接受写入方确定的布局。瓦片图及来源记录必须同时满足保护规则。"""
        reason = _disallow(entry)
        if reason:
            raise ValidationError(reason)
        path = Path(entry['path'])
        if entry.get("supplement"):
            if (not control_cache.matches(path) or path.parent.name!="cache"
                    or path.parents[3]!=self.root/"control" or entry["task_ids"]!=[path.parents[2].name]
                    or entry["stage"]!=control_cache.STAGE or not re.fullmatch("[0-9a-f]{32}",path.parents[1].name)):
                raise ValidationError("控制网补试缓存来源不符")
            return [entry]
        if entry.get("scratch"):
            work = run_scratch.workspace_for(self.root, path)
            if work is None or entry['task_ids'] != [work.parent.parent.name] or entry['stage'] != run_scratch.STAGE:
                raise ValidationError("临时作业记录不匹配")
            return [entry]
        if path.is_relative_to(self.tiles.root):
            self._tile_url(path)
            record = rows.get(_file_id(path.with_suffix('.json')))
            reason = _disallow(record)
            if reason:
                raise ValidationError('瓦片来源记录受保护或缺失，' + reason)
            return [entry, record]
        if laser_sources.cache_product(self.root,path):
            return [entry]
        if path.parent == self.root / 'lro-spice':
            digest, _, name = path.name.partition('-')
            lro_kernels._target(path.parent, {'name': name, 'md5': digest})
            return [entry]
        if path.parent == self.root / 'kplo-spice':
            kplo_kernels.url(path.name)
            return [entry]
        raise ValidationError('不在可重新获取的缓存范围内')

    def recommendations(self):
        with self.inventory.lock:
            settings = self.inventory.settings()
            rows = {row['id']: row for row in self.inventory.entries()}
        current = time.time()
        cache_bytes = 0
        seen, candidates, scratch = set(), [], []
        for row in rows.values():
            if row.get("scratch") and not _disallow(row):
                scratch.append(dict(row, estimated_bytes=row["allocated_bytes"],
                                    reason="进程中断后遗留的临时副本", idle_days=_idle(row, current)))
                continue
            if not row['cache']:
                continue
            key = (row['dev'], row['ino'])
            if key not in seen:
                cache_bytes += row['size']
                seen.add(key)
            if not row['managed'] or row['protected'] or row['path'].endswith('.json') and not row.get("supplement"):
                continue
            try:
                bundle = self._bundle(row, rows)
            except ValidationError:
                continue
            path = Path(row['path'])
            tile = len(bundle) == 2
            pending = path.with_suffix('.part') if tile else path.with_name(path.name + '.part')
            if _file_id(pending) in rows:
                continue
            if not tile:
                proof = (path.parent / control_cache.INDEX if row.get("supplement")
                         else path.parent / 'complete.json' if laser_sources.cache_product(self.root,path)
                         else path.parent / 'index.json' if path.parent.name == 'lro-spice'
                         else path.with_name(path.name + '.etag.json'))
                if rows.get(_file_id(proof), {}).get('status') != 'present':
                    continue
            idle = min(_idle(item, current) for item in bundle)
            candidates.append((idle, row['use_count'], row['id'], bundle))
        limit = settings['cache_limit_bytes']
        excess = max(cache_bytes - limit, 0) if limit else 0
        suggested, total, logical = [], 0, 0
        for idle, _, _, bundle in sorted(candidates, key=lambda r: (-r[0], r[1], r[2])):
            expired = idle >= settings['idle_days']
            if not expired and logical >= excess:
                break
            if len(suggested) < LIMIT:
                suggested.append(dict(bundle[0], idle_days=idle,
                                      estimated_bytes=sum(v['allocated_bytes'] for v in bundle),
                                      reason='已达闲置天数' if expired else '缓存容量超限'))
            total += 1
            logical += sum(v['size'] for v in bundle)
        scratch.sort(key=lambda item: (-item["estimated_bytes"], item["path"]))
        return {'scratch': scratch[:LIMIT], 'scratch_count': len(scratch),
                'scratch_bytes': sum(i["estimated_bytes"] for i in scratch[:LIMIT]),
                'items': suggested, 'count': total, 'suggested_bytes': sum(v['estimated_bytes'] for v in suggested),
                'excess_bytes': excess, 'idle_days': settings['idle_days'], 'cache_limit_bytes': limit,
                'cache_bytes': cache_bytes}

    def duplicates(self, payload):
        """只有显式核对才读文件，按物理文件去重，再对等长候选计算完整 SHA-256。"""
        ids = _selection(payload, allow_all=True)
        with self.inventory.lock:
            rows = self.inventory.entries(ids)
        if ids and len(rows) != len(ids):
            raise ValidationError('部分数据不在索引中，请刷新')
        sizes, matches, seen = defaultdict(list), defaultdict(list), set()
        scanned = skipped = 0
        for row in rows:
            key = row['dev'], row['ino']
            if row['status'] != 'present' or not row['size'] or key in seen:
                skipped += 1
                continue
            seen.add(key)
            sizes[row['size']].append(row)
        for size, candidates in sizes.items():
            if len(candidates) < 2:
                continue
            for row in candidates:
                try:
                    with directory(Path(row['path']).parent) as parent:
                        digest = _digest(parent, row)
                    matches[size, digest].append(row)
                    scanned += 1
                except (OSError, ValidationError):
                    skipped += 1
        groups, count, duplicate_bytes, remaining = [], 0, 0, LIMIT
        for (size, digest), items in sorted(matches.items(), reverse=True):
            if len(items) < 2:
                continue
            count += 1
            duplicate_bytes += (len(items) - 1) * size
            if remaining >= 2:
                groups.append({'sha256': digest, 'size': size, 'count': len(items), 'items': items[:remaining]})
                remaining -= len(groups[-1]['items'])
        return {'groups': groups, 'count': count, 'duplicate_bytes': duplicate_bytes, 'skipped': skipped,
                'scanned': scanned, 'truncated': count > len(groups) or any(g['count'] > len(g['items']) for g in groups)}

    def _validate_tile(self, parent, path, bundle):
        record = _metadata(parent, path.with_suffix('.json').name, 65536, bundle[1])
        if (record.get('source_url') != self._tile_url(path) or bundle[0]['size'] > 2 * 1024**2
                or _digest(parent, bundle[0], magic=b'\x89PNG\r\n\x1a\n') != record.get('sha256')):
            raise ValidationError('瓦片来源或校验值不符')

    def _validate_kernel(self, parent, path, entry):
        size = entry['size']
        if not 1024 <= size <= lro_kernels.MAX_FILE:
            raise ValidationError('核文件体积超出缓存范围')
        magic = b'DAF/CK' if path.suffix == '.bc' else b'DAF/SPK'
        if path.parent.name == 'kplo-spice':
            record = _metadata(parent, path.name + '.etag.json', 1024)
            etag = record.get('etag')
            if record.get('size') != size or not isinstance(etag, str) or not kplo_kernels.ETAG.fullmatch(etag):
                raise ValidationError('KPLO 核文件缺少可验证的 ETag 或体积不符')
            with _read_checked(parent, entry, magic) as stream:
                if not kplo_kernels._digest(stream, size, etag, lambda: None):
                    raise ValidationError('KPLO 核文件与归档摘要不符')
            return
        digest, _, name = path.name.partition('-')
        entries = _metadata(parent, 'index.json', lro_kernels.LIMIT).get('entries')
        if not isinstance(entries, list) or not any(
            isinstance(v, dict) and v.get('name') == name and v.get('md5') == digest for v in entries
        ):
            raise ValidationError('本地 LRO 归档索引未列出此核')
        # 旧版实算保存大小记录，按景获取则只保存带 MD5 的官方索引。
        meta = path.with_suffix('.size.json').name
        if regular_stat(parent, meta) is not None and _metadata(parent, meta, 1024).get('size') != size:
            raise ValidationError('LRO 核文件体积不符')
        if _digest(parent, entry, md5=True, magic=magic) != digest:
            raise ValidationError('LRO 核文件与归档摘要不符')

    @contextmanager
    def _verified(self, bundle):
        path = Path(bundle[0]['path'])
        with directory(path.parent) as parent, ExitStack() as stack:
            if bundle[0].get("scratch"):
                work = run_scratch.workspace_for(self.root, path)
                if work is None:
                    raise ValidationError("临时作业路径不匹配")
                window = stack.enter_context(run_scratch.inactive(work))
                observed = regular_stat(parent, path.name)
                if not run_scratch.eligible(observed, window):
                    raise ValidationError("文件可能是作业结束后添加的，已保留")
                stream = stack.enter_context(os.fdopen(os.open(path.name, READ_FLAGS, dir_fd=parent), "rb"))
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                _check(os.fstat(stream.fileno()), bundle[0])
                _check(regular_stat(parent, path.name), bundle[0])
                with directory(path.parent) as current:
                    if not os.path.samestat(os.fstat(current), os.fstat(parent)):
                        raise ValidationError("临时文件目录已更换")
                yield parent
                return
            tile = len(bundle) == 2
            if tile:
                stack.enter_context(_exclusive(parent, path.with_suffix('.lock').name))
            temporary = path.with_suffix('.part').name if tile else path.name + '.part'
            if regular_stat(parent, temporary) is not None:
                raise ValidationError('发现未完成的缓存写入')
            if tile:
                self._validate_tile(parent, path, bundle)
            elif bundle[0].get("supplement"):
                with directory(path.parents[1]) as run:
                    state=_metadata(run,"state.json",16*1024**2)
                index=_metadata(parent,control_cache.INDEX,128*1024)
                sha=control_cache.verified(path.parents[1],state,index).get(path.name)
                if not sha or sha!=bundle[0]["supplement"] or sha!=_digest(parent,bundle[0]):
                    raise ValidationError("补试缓存与完成记录不符，保留文件")
            elif laser_sources.cache_product(self.root,path):
                info=_metadata(parent,'complete.json',65536)
                sha=laser_sources.cache_hash(path,info)
                if sha!=_digest(parent,bundle[0]):
                    raise ValidationError("激光点原始缓存摘要与下载记录不一致")
            else:
                self._validate_kernel(parent, path, bundle[0])
            with directory(path.parent) as current:
                if not os.path.samestat(os.fstat(parent), os.fstat(current)):
                    raise ValidationError('缓存目录已更换')
            for entry in bundle:
                _check(regular_stat(parent, Path(entry['path']).name), entry)
            yield parent

    def _selected_rows(self, ids):
        rows = {v['id']: v for v in self.inventory.entries(ids)}
        related = []
        for row in rows.values():
            path = Path(row['path'])
            if path.is_relative_to(self.tiles.root) and path.suffix == '.png':
                related.append(_file_id(path.with_suffix('.json')))
        if related:
            rows.update({v['id']: v for v in self.inventory.entries(related)})
        return rows

    @contextmanager
    def _rescan(self, ids):
        """持有写入方的同一把锁后再检查任务、续跑、共享引用及手动锁。"""
        with ExitStack() as stack:
            before = self._selected_rows(ids)
            blocked = ''
            scratch = any(row.get("scratch") for row in before.values())
            if scratch or any(row['managed'] and row['cache'] for row in before.values()):
                try:
                    root = stack.enter_context(directory(self.root))
                    stack.enter_context(_exclusive(root, 'auxiliary.lock', create=True))
                    production = stack.enter_context(directory(self.root / 'production', create=True))
                    stack.enter_context(_exclusive(production, 'production.lock', create=True))
                    if any(row.get("supplement") for row in before.values()):
                        control=stack.enter_context(directory(self.root / "control"))
                        stack.enter_context(_exclusive(control,"slot.lock"))
                    if scratch:
                        commands = stack.enter_context(directory(self.root / 'commands', create=True))
                        stack.enter_context(_exclusive(commands, 'slot.lock', create=True))
                    for task in sorted({p.parents[2] for p in (Path(v["path"]) for v in before.values())
                                        if laser_sources.cache_product(self.root,p)}):
                        folder=stack.enter_context(directory(task))
                        stack.enter_context(_exclusive(folder,"laser.lock"))
                    # Queue claims use this same database. Do not let a new
                    # reservation land between the last rescan and the unlink.
                    db=stack.enter_context(self.inventory.store.connection())
                    db.execute("BEGIN IMMEDIATE")
                except (OSError, ValidationError, sqlite3.Error):
                    blocked = '实算或辅助准备正在使用缓存，或无法核实写入锁'
            if not blocked and not self.inventory.refresh().get('complete'):
                blocked = '扫描不完整，无法确认所有文件依赖'
            yield before, blocked

    def preview(self, payload):
        ids = _selection(payload)
        with self.inventory.lock, self._rescan(ids) as (before, blocked):
            if not all(i in before for i in ids):
                raise ValidationError('部分数据不在索引中，请刷新')
            rows = self._selected_rows(ids)
            records = {_file_id(Path(v['path']).with_suffix('.json')) for v in before.values()
                       if v['managed'] and v['path'].endswith('.png')}
            items, snapshots = [], {}
            for key in ids:
                # 同时勾选瓦片和来源记录时只预览一组，避免重复计数并将已清理的记录误报为跳过。
                if key in records:
                    continue
                old = before[key]
                item = {'id': key, 'path': old['path'], 'size': old['size'], 'task_ids': old['task_ids'],
                        'eligible': False, 'estimated_bytes': 0, 'related_paths': []}
                try:
                    if blocked:
                        raise ValidationError(blocked)
                    previous = self._bundle(old, before)
                    bundle = self._bundle(rows.get(key), rows)
                    if _version(previous) != _version(bundle):
                        raise ValidationError('自上次扫描后文件发生变化，请再次预览')
                    with self._verified(bundle):
                        snapshots[key] = _version(bundle)
                        item.update(eligible=True, estimated_bytes=sum(v['allocated_bytes'] for v in bundle),
                                    related_paths=[v['path'] for v in bundle[1:]],
                                    reason='清理中断时的临时文件，保留作业、断点和已发布成果' if old.get("scratch")
                                    else '清理正射匹配缓存，保留控制网和全部量测，下次补试将重新匹配此对' if old.get("supplement")
                                    else '清理瓦片及来源记录，下次浏览重新获取' if len(bundle) == 2
                                    else '清理可再获取的激光点下载缓存，保留已裁点集和冻结记录'
                                    if laser_sources.cache_product(self.root,Path(bundle[0]["path"]))
                                    else '清理 SPICE 核，下次处理需要重新下载')
                except (OSError, ValueError, RecursionError) as exc:
                    item['reason'] = _reason(exc)
                items.append(item)
            token = secrets.token_urlsafe(32)
            current = time.monotonic()
            self._plans = {key: value for key, value in self._plans.items() if value[0] > current}
            if len(self._plans) >= 16:
                self._plans.pop(next(iter(self._plans)))
            self._plans[token] = current + PREVIEW_SECONDS, items, snapshots
            return {'token': token, 'expires_at': (datetime.now(UTC) + timedelta(seconds=PREVIEW_SECONDS)).isoformat(),
                    'items': [dict(v) for v in items], 'estimated_bytes': sum(v['estimated_bytes'] for v in items),
                    'eligible_count': len(snapshots), 'protected_count': len(items) - len(snapshots)}

    def _journal(self):
        return _connection(self.inventory.path)

    def history(self, record_id=None):
        with self.inventory.lock, self._journal() as db:
            if record_id is not None:
                if not isinstance(record_id, str) or not re.fullmatch('[a-f0-9]{32}', record_id):
                    raise ValidationError('清理记录编号无效')
                row = db.execute('SELECT summary,items FROM cleanup_history WHERE id=?', (record_id,)).fetchone()
                if not row:
                    raise ValidationError('未找到这次清理记录')
                return dict(json.loads(row[0]), items=json.loads(row[1]))
            return [json.loads(row[0]) for row in db.execute(
                '''SELECT summary FROM cleanup_history WHERE id IN
                   (SELECT id FROM cleanup_history ORDER BY created_at DESC LIMIT 50)
                   OR json_extract(summary,'$.trashed_count')>0 OR
                   (json_extract(summary,'$.operation')='kernel' AND json_extract(summary,'$.status')='running')
                   ORDER BY created_at DESC''')]

    def execute(self, payload):
        if (not isinstance(payload, dict) or set(payload) != {'token', 'confirm'}
                or payload['confirm'] is not True or not isinstance(payload['token'], str)):
            raise ValidationError('请先预览，再明确确认清理')
        with self.inventory.lock:
            plan = self._plans.pop(payload['token'], None)
            if not plan or plan[0] <= time.monotonic():
                raise ConflictError('清理预览已失效，请重新预览')
            _, preview, snapshots = plan
            ids = [v['id'] for v in preview]
            result = {'id': secrets.token_hex(16), 'created_at': now(), 'status': 'running', 'removed_count': 0,
                      'released_bytes': 0, 'skipped_count': 0,
                      'items': [dict(item, status='pending', released_bytes=0) for item in preview]}
            with self._rescan(ids) as (before, blocked), self._journal() as db:
                # 先落盘操作范围，日志无法写入时不触碰文件。
                _record(db, result)
                rows = self._selected_rows(ids)
                for index, item in enumerate(result['items'], start=1):
                    key = item['id']
                    try:
                        if key not in snapshots:
                            raise ValidationError(item['reason'])
                        if blocked:
                            raise ValidationError(blocked)
                        if _version(self._bundle(before.get(key), before)) != snapshots[key]:
                            raise ValidationError('预览后索引或使用记录已变化')
                        bundle = self._bundle(rows.get(key), rows)
                        if _version(bundle) != snapshots[key]:
                            raise ValidationError('预览后文件或使用记录已变化')
                        with self._verified(bundle) as parent, db:
                            # 仅在最后一次复查到删除之间冻结索引写入。大文件校验期间仍可登记其他缓存的使用。
                            db.execute('BEGIN IMMEDIATE')
                            latest = self._selected_rows([key])
                            if _version(self._bundle(latest.get(key), latest)) != snapshots[key]:
                                raise ValidationError('核验期间使用记录或锁定状态发生变化')
                            for entry in bundle:
                                _unlink_checked(parent, entry)
                                item['released_bytes'] += entry['allocated_bytes']
                        item.update(status='removed', reason='已清理')
                        result['removed_count'] += 1
                    except (OSError, ValueError, RecursionError) as exc:
                        item.update(status='partial' if item['released_bytes'] else 'skipped', reason=_reason(exc))
                        result['skipped_count'] += 1
                    result['released_bytes'] += item['released_bytes']
                    if index % 25 == 0:
                        _record(db, result)
                result['status'] = 'completed'
                _record(db, result)
            return self.inventory.refresh_after_commit(result)


def _version(bundle):
    return tuple((row.get('scratch', False),row.get('supplement'), *(row[k] for k in (
        'id', 'path', *IDENTITY, 'nlink', 'last_used', 'use_count'))) for row in bundle)


def _record(db, result):
    summary = {k: v for k, v in result.items() if k != 'items'}
    db.execute('INSERT OR REPLACE INTO cleanup_history VALUES (?,?,?,?)',
               (result['id'], result['created_at'], json.dumps(summary), json.dumps(result['items'], ensure_ascii=False)))
    db.commit()


def _reason(exc):
    if isinstance(exc, ValidationError):
        return str(exc)
    if isinstance(exc, BlockingIOError):
        return '缓存正被使用'
    return '文件不可用，或无法核实来源、完整性及写入锁'


def _unlink_checked(parent, entry):
    """先隔离到同目录下的私有临时目录，复核实际移动的文件，避免删除同名替换物。"""
    name = Path(entry['path']).name
    _check(regular_stat(parent, name), entry)
    temporary = '.cleanup-' + secrets.token_hex(16)
    os.mkdir(temporary, 0o700, dir_fd=parent)
    try:
        fd = os.open(temporary, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        try:
            os.rename(name, name, src_dir_fd=parent, dst_dir_fd=fd)
            checked = False
            try:
                moved = regular_stat(fd, name)
                # rename 会更新 ctime；其余属性和物理文件身份必须完全一致。
                if (moved is None or moved.st_nlink != 1
                        or attrs(moved)[:-1] != [entry[k] for k in IDENTITY[:-1]]):
                    raise ValidationError('清理时文件被替换，已保留')
                checked = True
                os.unlink(name, dir_fd=fd)
            except (OSError, ValidationError):
                try:
                    # 不覆盖可能刚生成的同名文件。
                    os.link(name, name, src_dir_fd=fd, dst_dir_fd=parent, follow_symlinks=False)
                    os.unlink(name, dir_fd=fd)
                    if checked:
                        # 仅在隔离后已核实且撤销完成时，供仍持原文件锁的回收站复核。
                        back = regular_stat(parent, name)
                        if back and back.st_nlink == 1 and attrs(back)[:-1] == attrs(moved)[:-1]:
                            entry["_rollback"] = attrs(back)
                except OSError as exc:
                    raise ValidationError(f'原路径被占用或无法还原，请检查同目录下 {temporary}/{name}') from exc
                raise
        finally:
            os.close(fd)
    finally:
        try:
            os.rmdir(temporary, dir_fd=parent)
        except OSError:
            pass  # 非空时保留隔离文件，供人工核实。
