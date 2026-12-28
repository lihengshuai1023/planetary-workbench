"""从原图零基坐标构建多景同名点图。筛选只依赖冻结的匹配记录。"""
import hashlib
import math
from collections import Counter, defaultdict
from itertools import combinations
from statistics import median

from .domain import ValidationError

GRID = 8
MAX_IMAGES = 64
MAX_MATCHES = 6000
DEFAULT_OPTIONS = {"features": 4000, "model": "affine", "tolerance": 4.0}
DEFAULT_FILTERS = {"ratio": .78, "error": 4.0, "min_pair": 12, "min_views": 2, "cell_limit": 20}


def _number(value, low, high, integer=False):
    return (type(value) is int if integer else type(value) in (int, float)) and low <= value <= high


def options(raw):
    if not isinstance(raw, dict) or raw.keys() - DEFAULT_OPTIONS.keys():
        raise ValidationError("控制网匹配选项无效")
    opts = {**DEFAULT_OPTIONS, **raw}
    if not _number(opts["features"], 500, 12000, True):
        raise ValidationError("每景特征上限应为 500–12000 的整数")
    if opts["model"] not in ("affine", "homography"):
        raise ValidationError("请选择仿射或单应模型")
    if not _number(opts["tolerance"], .25, 100):
        raise ValidationError("几何拟合容差应为 0.25–100 原图像素")
    return opts


def filters(raw, count, *, guided=False):
    if not isinstance(raw, dict) or raw.keys() - DEFAULT_FILTERS.keys():
        raise ValidationError("控制网筛选参数无效")
    limits = {**DEFAULT_FILTERS, **raw}
    for key, name, low, high in (
        ("ratio", "近邻比上限", .1, .95), ("error", "几何偏差上限", .1, 100),
        ("min_pair", "每对最少匹配数", 3 if guided else 4, 500), ("min_views", "每点最少观测景数", 2, count),
        ("cell_limit", "单格点数上限", 0, 500),
    ):
        integer = key in ("min_pair", "min_views", "cell_limit")
        if not _number(limits[key], low, high, integer):
            raise ValidationError(f"{name}应在 {low} 到 {high} 之间" + ("且为整数" if integer else ""))
    return limits


def validate(raw, count, opts, edges=None):
    """检查科学子进程输出的完整性和特征跨像对的一致性。"""
    if not isinstance(raw, dict) or not isinstance(raw.get("algorithm"), str):
        raise ValidationError("匹配程序未提供算法信息")
    images = raw.get("images")
    if not isinstance(images, list) or len(images) != count:
        raise ValidationError("匹配影像数与选定输入不符")
    for image in images:
        if (not isinstance(image, dict) or not _number(image.get("features"), 0, opts["features"], True)
                or not all(_number(image.get(key), 1, 10000000, True) for key in ("width", "height"))):
            raise ValidationError("影像尺寸或特征数量无效")
    pairs = raw.get("pairs")
    expected = set(combinations(range(count), 2)) if edges is None else {tuple(e) for e in edges}
    if edges is not None and (len(expected)!=len(edges) or
            any(len(e)!=2 or not all(type(i) is int for i in e) or not 0<=e[0]<e[1]<count for e in expected)):
        raise ValidationError("冻结像对表错误")
    if not isinstance(pairs, list) or len(pairs) != len(expected):
        raise ValidationError("像对记录不完整")
    locations = {}
    for pair in pairs:
        if not isinstance(pair, dict):
            raise ValidationError("匹配记录无效")
        a, b = pair.get("left"), pair.get("right")
        if type(a) is not int or type(b) is not int or (a, b) not in expected:
            raise ValidationError("像对顺序或索引不正确")
        expected.remove((a, b))
        if (pair.get("model") != opts["model"] or "matrix" not in pair
                or not isinstance(pair.get("note", ""), str)):
            raise ValidationError("像对几何模型记录与构建参数不符")
        matrix = pair.get("matrix")
        if matrix is not None and (not isinstance(matrix, list) or len(matrix) != 3 or not all(
                isinstance(row, list) and len(row) == 3 and all(_number(v, -1e20, 1e20) for v in row)
                for row in matrix)):
            raise ValidationError("几何模型矩阵异常")
        matches = pair.get("matches")
        if not isinstance(matches, list) or len(matches) > MAX_MATCHES:
            raise ValidationError("像对匹配数量无效")
        for m in matches:
            if (not isinstance(m, list) or len(m) != 8 or not _number(m[6], 0, 1)
                    or m[7] is not None and (matrix is None or not _number(m[7], 0, 1e20))):
                raise ValidationError("同名点匹配质量值无效")
            for i, feature, x, y in ((a, m[0], m[2], m[3]), (b, m[1], m[4], m[5])):
                img = images[i]
                if (not _number(feature, 0, img["features"]-1, True)
                        or not _number(x, 0, img["width"]-1) or not _number(y, 0, img["height"]-1)):
                    raise ValidationError("同名点坐标或特征索引超出影像范围")
                if locations.setdefault((i, feature), (x, y)) != (x, y):
                    raise ValidationError("同一特征在不同像对中的原图坐标不一致")
    return raw


def _cell(image, x, y):
    return (int(GRID * (x+.5) / image["width"]), int(GRID * (y+.5) / image["height"]))


def _coverage(cells):
    return round(100 * len(cells) / (GRID * GRID), 2)


def _priority(match):
    return match[4], match[5], match[0], match[1], match[2], match[3]


def _screen(pair, images, limits, removed):
    a, b = pair["left"], pair["right"]
    matches = []
    for _, _, x, y, u, v, ratio, error in pair["matches"]:
        reason = ""
        if (a, x, y) in removed or (b, u, v) in removed:
            reason = "手动排除"
        elif error is None:
            reason = "未能拟合几何模型"
        elif ratio > limits["ratio"]:
            reason = "近邻比过高"
        elif error > limits["error"]:
            reason = "几何偏差过大"
        matches.append([x, y, u, v, ratio, error, None, reason])
    # 同一位置的不同 SIFT 主方向可能给出多次重复匹配，每对只取最可信的一条。
    used = set()
    counts = Counter()
    for m in sorted((row for row in matches if not row[7]), key=_priority):
        endpoints = ((a, m[0], m[1]), (b, m[2], m[3]))
        cells = [(i, _cell(images[i], x, y)) for i, x, y in endpoints]
        if any(p in used for p in endpoints):
            m[7] = "重复量测"
        elif limits["cell_limit"] and any(counts[key] >= limits["cell_limit"] for key in cells):
            m[7] = "网格过密"
        else:
            used.update(endpoints)
            counts.update(cells)
    return {"left": a, "right": b, "model": pair["model"], "matrix": pair["matrix"],
            "note": pair.get("note", ""), "matches": matches, "total": len(matches),
            "failed": bool(pair.get("failed")), "observed":pair.get("observed",len(matches))}


class _Tracks:
    """每个连通分量在一幅图中最多有一次量测。允许闭合，不强行合并矛盾轨迹。"""

    def __init__(self):
        self.groups = {}

    def group(self, p):
        if p not in self.groups:
            self.groups[p] = {p[0]: p}
        return self.groups[p]

    def connect(self, p, q):
        left, right = self.group(p), self.group(q)
        if left is right:
            return True
        if not left.keys().isdisjoint(right):
            return False
        if len(left) < len(right):
            left, right = right, left
        left.update(right)
        for point in right.values():
            self.groups[point] = left
        return True


def _edges(pair):
    for m in pair["matches"]:
        if not m[7]:
            yield m, (pair["left"], m[0], m[1]), (pair["right"], m[2], m[3])


def _link(pairs, limits, poll, identifiers=None):
    # 删除弱边可能把多景轨迹拆成双景，拆分又可能使其他像对达不到最少点数。
    # 每轮至少移除一条弱像对，直到两个约束均满足。
    while True:
        poll()
        for pair in pairs:
            active = [row for row in pair["matches"] if not row[7]]
            if len(active) < limits["min_pair"]:
                for row in active:
                    row[7] = "像对支持不足"
        tracks = _Tracks()
        edges = sorted((e for pair in pairs for e in _edges(pair)), key=lambda e: (_priority(e[0]), e[1], e[2]))
        for m, p, q in edges:
            if not tracks.connect(p, q):
                m[7] = "同景量测冲突"
        repeat = False
        for pair in pairs:
            kept = 0
            for m, p, _ in _edges(pair):
                if len(tracks.group(p)) < limits["min_views"]:
                    m[7] = "观测景数不足"
                else:
                    kept += 1
            if 0 < kept < limits["min_pair"]:
                repeat = True
        if not repeat:
            break

    points, ids = {}, {}
    for pair in pairs:
        for m, p, _ in _edges(pair):
            if p not in ids:
                measures = sorted(tracks.group(p).values())
                # 新网只在特征表上分配一次编号。兼容旧网按初始位置生成的编号。
                identity = measures if identifiers is None else [(i, identifiers[i, x, y]) for i, x, y in measures]
                code = "P"+hashlib.sha256(repr(identity).encode("ascii")).hexdigest()[:16 if identifiers is not None else 10].upper()
                if code in points:
                    raise ValidationError("控制点编号冲突，请更改匹配参数后重建")
                points[code] = {"id": code, "measures": [list(v) for v in measures]}
                for measure in measures:
                    ids[measure] = code
            m[6] = ids[p]
    return sorted(points.values(), key=lambda item: item["id"])


def _components(size, pairs):
    components = [{i} for i in range(size)]
    for pair in pairs:
        if not pair["kept"]:
            continue
        a, b = pair["left"], pair["right"]
        group = components[a] | components[b]
        for i in group:
            components[i] = group
    return [sorted(group) for i, group in enumerate(components) if min(group) == i]


def _stats(values):
    if not values:
        return {"median_px": None, "p95_px": None, "rms_px": None}
    values.sort()
    return {"median_px": round(median(values), 4),
            "p95_px": round(values[math.ceil(.95*len(values))-1], 4),
            "rms_px": round(math.sqrt(sum(v*v for v in values) / len(values)), 4)}


def _summarize(images, pairs, points, excluded):
    all_errors = []
    for pair in pairs:
        left, right = images[pair["left"]], images[pair["right"]]
        rows = [m for m in pair["matches"] if m[6]]
        errors = [m[5] for m in rows if m[5] is not None]
        all_errors.extend(errors)
        coverage = min(_coverage({_cell(left, m[0], m[1]) for m in rows}),
                       _coverage({_cell(right, m[2], m[3]) for m in rows}))
        pair.update(**_stats(errors), kept=len(rows), coverage=coverage,
                    rejected=dict(Counter(row[7] for row in pair["matches"] if row[7])))
    cells = [set() for _ in images]
    for image in images:
        image["measures"] = 0
    for point in points:
        for i, x, y in point["measures"]:
            images[i]["measures"] += 1
            cells[i].add(_cell(images[i], x, y))
    warnings = []
    for i, img in enumerate(images):
        img["coverage"] = _coverage(cells[i])
        if not img["measures"]:
            warnings.append(f"{img['name']} 没有连入控制网")
        elif img["coverage"] < 20:
            warnings.append(f"{img['name']} 的同名点集中在不足 20% 的网格中")
    if len(images) == 2 and all(img["measures"] and img["coverage"] < 20 for img in images):
        warnings = ["两景的同名点各覆盖不足 20% 的网格，请核对重叠区内的点位分布"]
    groups = _components(len(images), pairs)
    if len(groups) > 1:
        warnings.insert(0, f"控制网分成 {len(groups)} 组，无法建立整网约束")
    if len(images) == 2 and not points:
        warnings = ["两景间未保留同名点，无法建立连接。请核对影像重叠、纹理和筛选条件"]
    elif not points:
        warnings.insert(0, "未保留同名点，请核对影像重叠、纹理和筛选条件")
    elif len(images) > 2 and not any(len(p["measures"]) > 2 for p in points):
        warnings.append("目前只有双景同名点，缺少三景及以上的共同量测")
    return dict(points=len(points), measures=sum(i["measures"] for i in images), excluded=excluded,
                candidates=sum(p["total"] for p in pairs), kept=sum(p['kept'] for p in pairs),
                modeled=len(all_errors), components=groups,
                connected=len(groups) == 1, warnings=warnings, **_stats(all_errors))


def build(raw, limits, base=None, excluded=(), poll=lambda: None, *, reserved=()):
    """从冻结的原始匹配重筛。手动排除记录跟随版本分支，永不改变原始结果。"""
    images = [dict(i) for i in raw["images"]]
    # Terrain-guided observations have already passed the native back-projection
    # and spatial checks. Their own minimum can be three, unlike image-only fits.
    guided = bool((raw.get("schedule") or {}).get("guided"))
    limits = filters(limits, len(images), guided=guided)
    removed = set()
    previous = 0
    if base:
        removed.update(tuple(m) for m in base["excluded_measures"])
        previous = base["summary"]["excluded"]
    if excluded:
        if not base or limits != base["filters"]:
            raise ValidationError("请先保存筛选条件，再按该版本的点号排除")
        points = {p["id"]: p["measures"] for p in base["points"]}
        if len(set(excluded)) != len(excluded) or set(excluded) - points.keys():
            raise ValidationError("排除列表有重复或不属于当前版本的点号")
        for code in excluded:
            removed.update(tuple(m) for m in points[code])
    # 同一阈值下只从当前版本删除，不能让网格空位自动补进先前淘汰的点。
    preserve = base is not None and limits == base["filters"]
    discarded = set(excluded)
    masked = removed.union(reserved)
    pairs = []
    for pair in (base if preserve else raw)["pairs"]:
        poll()
        if preserve:
            rows = [[*m[:6], None, "手动排除" if m[6] in discarded else m[7]] for m in pair["matches"]]
            pairs.append({**pair, "matches": rows})
        else:
            pairs.append(_screen(pair, images, limits, masked))
    identifiers = None
    if raw.get("identity") == "scene_feature":
        identifiers = {}
        for pair in raw["pairs"]:
            a, b = pair["left"], pair["right"]
            for i, j, x, y, u, v, *_ in pair["matches"]:
                identifiers.setdefault((a, x, y), i)
                identifiers.setdefault((b, u, v), j)
    points = _link(pairs, limits, poll, identifiers)
    summary = _summarize(images, pairs, points, previous + len(excluded))
    return dict(algorithm=raw["algorithm"], filters=limits, images=images, pairs=pairs, points=points,
                summary=summary, excluded=list(excluded), excluded_measures=[list(m) for m in sorted(removed)],
                base_version=base["version"] if base else None, coordinate_origin="pixel_center_zero_based")
