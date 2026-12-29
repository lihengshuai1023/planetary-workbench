"""有界读取 PDS4 / PDS3 / ISIS 标签。单文件 CUB 索引只采纳内嵌 ISIS 声明。

索引不读取姿轨表或推算足迹。生产仍需独立检查原文件与相机。
"""

import hashlib
import json
import re
import stat
from decimal import Decimal
from pathlib import Path

from .domain import ValidationError
from .observation_time import observation_utc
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
    """异目录引用只来自后台已核实的补标签记录，不能由 XML 内的路径指定。"""
    if isinstance(signature,str) and signature.startswith(TRACKED):
        states = json.loads(signature[len(TRACKED):])
        if states and isinstance(states[-1],dict):
            remote=states[-1].get('verified_companion')
            if isinstance(remote,str) and Path(remote).is_absolute() and Path(remote).suffix.lower()=='.xml':
                return Path(remote)
            name = states[-1].get('xml')
            if isinstance(name,str) and name == Path(name).name and name.lower().endswith('.xml'):
                return Path(path).with_name(name)
    return None


def indexed_xml(path, signature):
    path=Path(path)
    xml=linked_xml(path,signature)
    if not xml or xml.parent==path.parent:
        return find_xml(path,xml)
    if (find_xml(path) or not xml.is_file() or xml.resolve(strict=True)!=xml
            or metadata_signature(path,True,xml)!=signature):
        raise ValidationError("已补标签、原影像或相邻文件发生变化，请重新核验关联")
    return xml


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
    if xml and xml.parent!=path.parent:
        from .archive_files import attrs
        # A detached label may be moved separately. Keep the image's own
        # availability distinct from a changed or missing metadata reference.
        try:
            identity=attrs(xml.lstat()) if xml.resolve(strict=True)==xml else None
        except (FileNotFoundError,RuntimeError):
            identity=None
        states.append(dict(verified_companion=str(xml),identity=identity,image=attrs(path.lstat()),
                           adjacent=[_stamp(p,False) for p in options]))
        return TRACKED+json.dumps(states)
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


_CAMERA_TABLES = {"INSTRUMENTPOINTING", "INSTRUMENTPOSITION", "BODYROTATION", "SUNPOSITION"}


def camera_tables(entries):
    """Names declared by ISIS, without following any pointer or reading pixels."""
    return _CAMERA_TABLES.intersection(
        (scalar(e["value"]) or "").upper() for e in entries
        if e["path"] == ["TABLE"] and e["key"] == "NAME"
    )


def has_camera_tables(entries):
    return camera_tables(entries) == _CAMERA_TABLES


def _nac_hint(entries, fields):
    # 只为列表提供标签提示。投影、外置像元、局部相机表及混杂记录均留待核对。
    if (fields.get("pixel_type", "").upper() != "REAL" or fields.get("bands") != 1
            or not fields.get("samples") or not fields.get("lines")
            or any(e["key"].startswith("^") or "MAPPING" in e["path"] for e in entries)):
        return "unknown"
    types = [(scalar(e["value"]) or "").upper() for e in entries
             if e["path"] == ["ISISCUBE", "RADIOMETRY"] and e["key"] == "RADIOMETRICTYPE"]
    if len(types) != 1 or types[0] not in ("RADIANCE", "ABSOLUTERADIANCE", "IOF", "I/F"):
        return "unknown"
    tables = camera_tables(entries)
    return "camera" if tables == _CAMERA_TABLES else "unknown" if tables else "calibrated"


def _alpha_window(entries, fields):
    """AlphaCube 记录从原幅到当前网格的关系。只有完整的恒等变换能排除裁切。"""
    records = [e for e in entries if e['path'] == ['ISISCUBE', 'ALPHACUBE']]
    if not records:
        return False
    for axis in ('SAMPLE', 'LINE'):
        size = fields.get(axis.lower() + 's')
        if not size:
            return True
        for key, expected in (('ALPHA'+axis+'S', size), ('BETA'+axis+'S', size),
                              ('ALPHASTARTING'+axis, .5), ('ALPHAENDING'+axis, size+.5)):
            values = [scalar(r['value']) for r in records if r['key'] == key]
            if len(values) != 1 or not values[0] or not re.fullmatch(r'(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)', values[0]):
                return True
            if Decimal(values[0]) != expected:
                return True
    return False


def read_pvl_label(path, *, single_cube=False):
    path = Path(path)
    detached = [p for p in _pvl_candidates(path) if p.exists() or p.is_symlink()]
    if single_cube and (detached or path.suffix.lower() != '.cub'):
        return None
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
    if single_cube and (not isis or any(e['key'] == '^CORE' for e in entries)):
        return None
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
        if name in fields and observation_utc(fields[name]) is None:
            warnings.append(f'{name} 时间格式未验证，保留原值')
    result = {'format':kind, 'source_path':str(source), 'attached':not detached,
              'label_bytes':count, 'sha256':hashlib.sha256(text.encode('ascii')).hexdigest(),
              'fields':fields, 'field_sources':sources, 'warnings':warnings, 'raw_label':text,
              'status':'parsed_unverified', 'notice':'只提取标签声明；未验证像元、解码/定标、相机、SPICE 或科学质量；未跟随任何数据指针。'}
    if isis:
        result['alpha_window'] = _alpha_window(entries, fields)
        if fields.get("instrument", "").upper() in ("NACL", "NACR"):
            result["nac_hint"] = _nac_hint(entries, fields)
    if result.get('alpha_window'):
        result['notice'] += 'AlphaCube 表明画幅可能经过裁切或变换，不能直接套用原始整景足迹。'
    return result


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
