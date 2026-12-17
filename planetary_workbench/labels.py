"""PDS4 观测标签和有界的 PDS3 / ISIS PVL 摘要。影像生产单独读取实际内嵌标签。"""

import hashlib
import json
import re
import stat
from datetime import datetime
from pathlib import Path

from .domain import ValidationError
from .pds4 import Observation, find_xml, xml_candidates

LIMIT = 256 * 1024
TRACKED = "labels-v1:"


def _pvl_candidates(path):
    path = Path(path)
    return list(dict.fromkeys([path.with_suffix(s) for s in ('.lbl', '.LBL')] +
                              [Path(str(path) + s) for s in ('.lbl', '.LBL')]))


def candidates(path):
    return _pvl_candidates(path) + xml_candidates(Path(path))


def linked_xml(path, signature):
    """非同名标签仅从已登记签名还原，不能借用其他目录的文件。"""
    if isinstance(signature,str) and signature.startswith(TRACKED):
        states = json.loads(signature[len(TRACKED):])
        if states and isinstance(states[-1],dict):
            name = states[-1].get('xml')
            if isinstance(name,str) and name == Path(name).name and name.lower().endswith('.xml'):
                return Path(path).with_name(name)
    return None


def _stamp(path, follow=True):
    try:
        info = path.stat() if follow else path.lstat()
        if not stat.S_ISREG(info.st_mode):
            return 'not_a_file'
        return f'{info.st_size}:{info.st_mtime_ns}'
    except FileNotFoundError:
        return 'none'


def metadata_signature(path, track_labels=False, xml=None):
    """无 XML 时维持既有签名，以免升级后旧任务无法续算。"""
    path = Path(path)
    companion = _stamp(Path(str(path) + '.meta.json'))
    if not track_labels:
        return companion
    states = [companion] + [_stamp(p, False) for p in _pvl_candidates(path)]
    options = xml_candidates(path)
    if xml and xml not in options:
        options.append(xml)
    stamps = {p.name:s for p in options if (s:=_stamp(p,False))!='none'}
    if stamps:
        states.append({"xml":xml.name if xml else next(iter(stamps)), "files":stamps})
    return TRACKED + json.dumps(states)


def parse_label(stream):
    """支持常用标量、分组、多行值和注释；遇到含糊结构拒绝识别。"""
    entries, stack, text = [], [], []
    pending = ''; quote = None; comment = False; depth = 0; used = 0; continued = False
    while used < LIMIT:
        raw = stream.readline(min(8193, LIMIT - used + 1))
        used += len(raw)
        if not raw or used > LIMIT or len(raw) > 8192:
            break
        try:
            line = raw.decode('ascii')
        except UnicodeDecodeError as exc:
            raise ValidationError('标签不是支持的 ASCII PVL，或在 END 前遇到二进制数据') from exc
        if any(ord(c) < 32 and c not in '\r\n\t' for c in line):
            raise ValidationError('END 前出现非文本数据，未识别为完整标签')
        text.append(line)
        clean = []; i = 0
        while i < len(line):
            char = line[i]; pair = line[i:i+2]
            if comment:
                if pair == '*/':comment = False;i += 2;continue
            elif quote:
                clean.append(char)
                if char == quote:quote = None
            elif pair == '/*':comment = True;i += 2;continue
            elif char=='#' and (i==0 or line[i-1].isspace()):clean.append('\n');break
            elif char in ('"', "'"):quote = char;clean.append(char)
            else:
                clean.append(char)
                if char in '({':depth += 1
                elif char in ')}':depth -= 1
                if depth < 0:raise ValidationError('标签集合括号不匹配')
            i += 1
        fragment = ''.join(clean)
        pending += fragment.lstrip() if continued else fragment
        continued = False
        # ISIS PVL wraps long unquoted values with a trailing hyphen marker.
        # Kernel names also wrap inside collections, before the closing bracket.
        if not quote and not comment and '=' in pending and pending.rstrip().endswith('-'):
            pending = pending.rstrip()[:-1]
            continued = True
            continue
        if quote or comment or depth:
            continue
        statement = pending.strip().rstrip(';').strip();pending = ''
        if not statement:continue
        if statement.upper() == 'END':
            if stack:raise ValidationError('标签在分组闭合前结束')
            if not entries:raise ValidationError('标签没有可识别的字段')
            return entries, ''.join(text), used
        # ISIS 的 NaifKeywords 含 INS-155151_F/RATIO 等光学参数名。
        match = re.fullmatch(r'([\w:^/-]+)\s*(?:=\s*(.*))?', statement, re.S)
        if not match:raise ValidationError('不支持的 PVL 语句，未猜测字段含义')
        key, value = match[1].upper(), (match[2] or '').strip()
        if key in ('OBJECT', 'GROUP'):
            name = scalar(value)
            if not name:raise ValidationError('标签分组缺少名称')
            stack.append((key, name.upper()))
            if len(stack) > 32:raise ValidationError('标签分组过深')
        elif key in ('END_OBJECT', 'END_GROUP'):
            if not stack or stack[-1][0] != key[4:] or (value and (scalar(value) or '').upper() != stack[-1][1]):
                raise ValidationError('标签分组结束不匹配')
            stack.pop()
        elif not value:raise ValidationError('标签字段缺少值')
        else:
            entries.append({'path':[item[1] for item in stack], 'key':key, 'value':value})
            if len(entries) > 4096:raise ValidationError('标签字段过多')
    raise ValidationError('未在 256 KiB 范围内找到完整 END 标签，或单行超过 8 KiB')


def scalar(value):
    value = value.strip()
    if value.startswith(('(', '{')):return None
    if len(value) >= 2 and value[0] in ('"', "'") and value[-1] == value[0]:
        value = value[1:-1]
    return ' '.join(value.split())


def read_label(path):
    xml = find_xml(path)
    return Observation(xml).label(path) if xml else read_pvl_label(path)


def read_pvl_label(path):
    path = Path(path)
    detached = [p for p in _pvl_candidates(path) if p.exists() or p.is_symlink()]
    if len(detached) > 1:raise ValidationError('发现多个相邻标签，来源含糊；请保留明确的一份后重试')
    source = detached[0] if detached else path
    if source.is_symlink() or not source.is_file():raise ValidationError('标签必须为普通文件，暂不跟随符号链接')
    if not detached and path.suffix.lower() not in ('.cub', '.img'):
        raise ValidationError('当前只支持 IMG/CUB 内嵌标签，或影像旁的 .lbl/.LBL 标签；其他格式需相应适配器')
    before = source.stat()
    with source.open('rb') as stream:
        entries, text, count = parse_label(stream)
    after = source.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise ValidationError('读取过程中标签已变化，请重试')
    isis = any(e['path'][:1] == ['ISISCUBE'] for e in entries)
    pds = any(e['path'] == [] and e['key'] == 'PDS_VERSION_ID' and scalar(e['value']) == 'PDS3' for e in entries)
    if isis == pds:raise ValidationError('当前仅识别明确的 PDS3 或 IsisCube 标签；不按文件名猜测')
    if detached:
        pointers=[e['value'] for e in entries if
                  (pds and e['path']==[] and e['key']=='^IMAGE') or
                  (isis and e['path']==['ISISCUBE','CORE'] and e['key']=='^CORE')]
        if len(pointers)!=1:raise ValidationError('分离标签缺少唯一影像指针，无法确认属于当前影像')
        match=re.match(r'''^\s*\(?\s*["']([^"']+)["']\s*(?:,|\)|$)''',pointers[0])
        if not match or match[1]!=path.name:
            raise ValidationError('分离标签指向的文件与当前影像不一致，未跟随外部指针')
    kind = 'isis_pvl' if isis else 'pds3'
    fields, sources, warnings = {}, {}, []

    def extract(field, choices, numeric=False):
        found = [e for e in entries if (tuple(e['path']), e['key']) in choices]
        values = [scalar(e['value']) for e in found]
        if not found:return
        if None in values or len(set(values)) != 1:
            warnings.append(f'{field} 含集合或冲突值，未采用');return
        value = values[0]
        if value.upper() in ('NULL','N/A','UNK','UNKNOWN'):return
        if numeric:
            if not re.fullmatch(r'[1-9][0-9]*', value):
                warnings.append(f'{field} 不是正整数，未采用');return
            value = int(value)
            if value > 2**31-1:warnings.append(f'{field} 超出支持范围，未采用');return
        fields[field] = value
        sources[field] = ['/'.join(e['path'] + [e['key']]) for e in found]

    root = ()
    if pds:
        mapping = {'mission':['MISSION_NAME','SPACECRAFT_NAME','INSTRUMENT_HOST_NAME'],
                   'instrument':['INSTRUMENT_ID'], 'product_id':['PRODUCT_ID'],
                   'level':['PROCESSING_LEVEL_ID'], 'observed_at':['START_TIME'],
                   'stop_time':['STOP_TIME'], 'target':['TARGET_NAME']}
        # 不同层次的任务名可能不同，优先选择最具体的已声明键。
        for field, keys in mapping.items():
            for key in keys:
                if any(e['path'] == [] and e['key'] == key for e in entries):
                    extract(field, {(root,key)});break
        for field, key in [('samples','LINE_SAMPLES'),('lines','LINES'),('bands','BANDS'),('sample_bits','SAMPLE_BITS')]:
            extract(field, {(('IMAGE',),key)}, True)
    else:
        for field, key in [('mission','SPACECRAFTNAME'),('instrument','INSTRUMENTID'),('target','TARGETNAME'),
                           ('observed_at','STARTTIME'),('stop_time','STOPTIME')]:
            extract(field, {(('ISISCUBE','INSTRUMENT'),key)})
        extract('product_id', {(('ISISCUBE','ARCHIVE'),'PRODUCTID'),
                               (('ISISCUBE','ARCHIVE'),'PDSIDENTIFIER')})
        for field in ('samples','lines','bands'):
            extract(field, {(('ISISCUBE','CORE','DIMENSIONS'),field.upper())}, True)
        extract('pixel_type', {(('ISISCUBE','CORE','PIXELS'),'TYPE')})
    if 'target' not in fields:warnings.append('未声明观测天体，不能默认按月球处理')
    elif fields['target'].upper() != 'MOON':warnings.append('标签声明的天体不是月球，当前月球流程不可使用')
    if 'instrument' not in fields:warnings.append('未识别到仪器标识')
    if not all(key in fields for key in ('samples','lines')):warnings.append('未获得完整影像尺寸')
    for name in ('observed_at','stop_time'):
        if name in fields:
            try:datetime.fromisoformat(fields[name].replace('Z','+00:00'))
            except ValueError:warnings.append(f'{name} 时间格式未验证，保留原值')
    return {'format':kind, 'source_path':str(source), 'attached':not detached,
            'label_bytes':count, 'sha256':hashlib.sha256(text.encode('ascii')).hexdigest(),
            'fields':fields, 'field_sources':sources, 'warnings':warnings, 'raw_label':text,
            'status':'parsed_unverified', 'notice':'只提取标签声明；未验证像元、解码/定标、相机、SPICE 或科学质量；未跟随任何数据指针。'}


def _shadowcam_cdr_identifier(archive, label):
    """ShadowCam 定标 CUB 的 Archive/PDSIdentifier 可保留同一观测的 EDR 编号。"""
    xml, cube = archive['fields'], label['fields']
    product = xml.get('product_id', '').upper()
    return (
        archive.get('format') == 'pds4' and xml.get('level') == 'CDR'
        and xml.get('instrument', '').upper() == 'SHADOWCAM'
        and re.fullmatch(r'M[0-9]{9}SC', product) is not None
        and label['format'] == 'isis_pvl' and label.get('attached')
        and label.get('field_sources', {}).get('product_id') == ['ISISCUBE/ARCHIVE/PDSIDENTIFIER']
        and cube.get('product_id', '').upper() == product[:-1] + 'E'
        and cube.get('instrument', '').upper() == 'SHADOWCAM'
        and cube.get('target', '').upper() == 'MOON'
        and cube.get('pixel_type', '').upper() == 'REAL'
        and cube.get('bands') == 1 and 0 < cube.get('samples', 0) <= 3072
    )


def _merge_embedded(result, label):
    """相机诊断使用 CUB 内嵌 PVL，保留原 XML 几何、归档版本及原文。"""
    result['embedded_label'] = label
    conflicts = set(result.get('label_conflicts', []))
    for key in ('product_id', 'target', 'samples', 'lines', 'bands'):
        original = result['label_metadata']['fields'].get(key)
        current = label['fields'].get(key)
        if original is not None and current is not None and str(original).casefold() != str(current).casefold():
            if key == 'product_id' and _shadowcam_cdr_identifier(result['label_metadata'], label):
                # 重新诊断可清除旧版误报；仍保留用户伴随元数据与 XML 的分歧。
                if str(result.get(key)).casefold() == str(original).casefold():
                    conflicts.discard(key)
                continue
            conflicts.add(key)
    result['label_conflicts'] = sorted(conflicts)
    result['metadata_status'] = 'label_conflict_unverified' if conflicts else 'label_fields_unverified'
    return result


def merge_label(metadata, label, path):
    result = dict(metadata)
    previous = result.get('label_metadata', {})
    if previous.get('format') == 'pds4' and label['format'] != 'pds4':
        return _merge_embedded(result, label)
    user = {key:value for key,value in result.get('raw_metadata', {}).items()
            if key in result and value is not None and key in
            ('mission','instrument','product_id','level','observed_at','resolution_m','footprint','coordinate_system')}
    for key, value in previous.get('fields', {}).items():
        if key not in user and result.get(key) == value:result.pop(key, None)
    conflicts = []
    for key, value in label['fields'].items():
        if key in user and user[key] is not None:
            actual = result[key]
            if actual != value and str(actual).casefold() != str(value).casefold():conflicts.append(key)
        else:result[key] = value
    if 'footprint' in label['fields'] and 'footprint' not in user:
        result['footprint_status'] = 'geometry_validated_source_unverified'
    result.setdefault('product_id', Path(path).stem)
    result['label_metadata'] = label
    result['label_conflicts'] = conflicts
    result['metadata_status'] = 'label_conflict_unverified' if conflicts else 'label_fields_unverified'
    if label['format'] == 'pds4' and result.get('embedded_label'):
        return _merge_embedded(result, result['embedded_label'])
    return result
