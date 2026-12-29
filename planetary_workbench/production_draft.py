"""每个任务保存一份可编辑的处理表单。草稿不能代替已检查方案或运行快照。"""

import json
import re

from .auditstate import fingerprint
from .domain import ConflictError, ValidationError
from .filechecks import inspect_reference
from .production_grid import TILE_SIZES
from .store import now

_METHODS = ("asp_bm", "asp_mgm", "local_mgm", "map_bm", "map_mgm", "custom")
_FIELDS = {
    "mode": ("calibrate", "camera", "geometry", "ortho", "dem", "dom", "stereo_dom", "mosaic"),
    "matching": _METHODS, "blend": ("first", "mean"), "crop-mode": ("manual", "auto", "full"),
    "zone": ("area", "center", "dark", "weak", "flat", "steep", "many"),
    "bias": ("", "MEAN", "MEDIAN"), "dark": ("", "PAIR", "NEAREST"),
    **dict.fromkeys(("res", "dem-res", "size-m", "map-m", "ref-sun", "ref-trace",
                     "margin", "delta", "rows", "batch-size")),
}
_FLAGS = {"bundle", "tiling", "trial", "resEdited", "binding"}


def _local_batch(form):
    """Only record editable scene labels and links. Production re-reads the files."""
    from .production_pairs import BACKUP_LIMITS, MAX_LOCAL_SCENES, MAX_PAIRS, settings

    batch = form["local_batch"]
    order = form["order"]
    if (form["binding"] or form["windows"] or form["values"]["mode"] != "dem"
            or form["values"]["crop-mode"] != "auto" or not 2 <= len(order) <= MAX_LOCAL_SCENES
            or not isinstance(batch, dict)
            or batch.keys() != {"products", "rows", "limits", "trial_picks", "picks_stale"}):
        return False
    products, rows, limits = batch["products"], batch["rows"], batch["limits"]
    if (not isinstance(products, list) or len(products) != len(order)
            or any(not isinstance(p, str) or not re.fullmatch(r"M[0-9]{9,10}[LRS][EC]?", p) for p in products)
            or not isinstance(rows, list) or len(rows) > MAX_PAIRS
            or type(batch["picks_stale"]) is not bool or not isinstance(batch["trial_picks"], str)
            or not re.fullmatch(r"[0-9，,\s]{0,1024}", batch["trial_picks"])
            or not isinstance(limits, dict) or limits.keys() - BACKUP_LIMITS.keys()
            or any(type(v) not in (float, int) or not 0 <= v <= BACKUP_LIMITS[k] for k, v in limits.items())):
        return False
    scenes = {item[0]: p.rstrip("EC") for item, p in zip(order, products)}
    if len(set(scenes.values())) != len(order):
        return False
    links = []
    for row in rows:
        if (not isinstance(row, dict) or "method" in row and row["method"] not in _METHODS
                or any(not isinstance(row.get(k), str) or row[k] not in scenes for k in ("left", "right"))):
            return False
        a, b = scenes[row["left"]], scenes[row["right"]]
        if (a.endswith("S") != b.endswith("S")) or a[:-1] == b[:-1]:
            return False
        links.append({k: v for k, v in row.items() if k != "method"})
    # Editors may have removed all pairs, or only the last use of a scene.
    # Validate the remaining main/backup links exactly as the planner would.
    if links:
        used = {p[side] for p in links for side in ("left", "right")}
        try:
            settings(dict(pair_mode="local", pairs=links), dict(mode="dem", image_ids=used, auto_margin=64))
        except ValidationError:
            return False
    return True


def _valid(form):
    # 允许保留尚未填完的数值。联网、定标和单位确认、外部程序参数不在白名单内。
    if (not isinstance(form, dict) or type(form.get("follow_partition", False)) is not bool
            or form.get("follow_partition") and (not form.get("tiling") or form.get("tile") is not None)
            or type(form.get("fixed_tile", False)) is not bool
            or form.get("fixed_tile") and (not form.get("tiling") or form.get("tile") is None)
            or "output_scope" in form and (form["output_scope"] not in ("images", "task") or "partition_scope" in form)
            or set(form) - {"follow_partition", "fixed_tile", "partition_scope", "grid", "trial_zones", "local_batch", "camera_pairs", "output_scope", "camera_return"} != _FLAGS | {
        "values", "target", "tile", "methods", "order", "windows", "reference"
    }):
        return False
    if "grid" in form:
        # 旧草稿只有当前表单值。新草稿的 null 表示该用途继续采用生产指标。
        grid = form["grid"]
        if (not isinstance(grid, dict) or grid.keys() != {"image", "dem"}
                or any(v is not None and (not isinstance(v, str) or len(v) > 64) for v in grid.values())):
            return False
    if "partition_scope" in form:
        from .production_scope import validate
        try:
            validate(form["partition_scope"])
        except ValidationError:
            return False
    values = form["values"]
    if not isinstance(values, dict) or values.keys() != _FIELDS.keys():
        return False
    for key, value in values.items():
        if not isinstance(value, str) or len(value) > 64 or _FIELDS[key] and value not in _FIELDS[key]:
            return False
    if "trial_zones" in form or values["zone"]=="many":
        zones=form.get("trial_zones")
        # A partially edited set may still be saved. Require two on planning.
        if (values["zone"]!="many" or not isinstance(zones,list) or len(zones)>5 or
                any(z not in ("center","flat","steep","dark","weak") for z in zones) or
                len(set(zones))!=len(zones)):
            return False
    if (any(type(form[k]) is not bool for k in _FLAGS)
            or type(form["target"]) is not int or form["target"] < 0
            or form["tile"] is not None and (type(form["tile"]) is not int or form["tile"] not in TILE_SIZES)
            or not isinstance(form["methods"], list) or len(form["methods"]) > len(_METHODS)
            or any(m not in _METHODS for m in form["methods"])):
        return False
    order, windows = form["order"], form["windows"]
    if (not isinstance(order, list) or len(order) > 240 or not isinstance(windows, list)
            or len(windows) > 2 or any(not isinstance(w, str) or len(w) > 256 for w in windows)):
        return False
    if not all(isinstance(row, list) and len(row) == 3 and isinstance(row[0], str) and len(row[0]) <= 64
               and type(row[1]) is int and isinstance(row[2], str) and len(row[2]) <= 24 for row in _files(form)):
        return False
    if "camera_return" in form:
        target = form["camera_return"]
        if (values["mode"] != "camera" or form["binding"] or "camera_pairs" in form or not order
                or target not in ("dem", "stereo_dom", "dom", "ortho", "geometry")
                or target in ("dem", "stereo_dom") and len(order) != 2):
            return False
    if "camera_pairs" in form:
        from .production_pairs import camera_pairs
        if form["binding"] or form["windows"] or values["mode"] != "camera":
            return False
        try:
            if camera_pairs(form["camera_pairs"], [r[0] for r in order])["inputs"] != order:
                return False
        except ValidationError:
            return False
    return (len({r[0] for r in order}) == len(order)
            and ("local_batch" not in form or _local_batch(form)))


def _files(form):
    return form["order"] + ([] if form["reference"] is None else [form["reference"]])


def _members(db, task_id, form):
    ids = [r[0] for r in _files(form)]
    if not ids:
        return {}
    marks = ",".join("?" for _ in ids)
    return {r["id"]: r for r in db.execute(f"""
        SELECT p.id, p.path, p.size, p.mtime_ns, p.metadata_signature, p.availability,
               json_extract(p.metadata, '$.raster_failure.read_error') AS raster_read_error
        FROM products p JOIN task_products t ON t.product_id=p.id
        WHERE t.task_id=? AND p.id IN ({marks})""", [task_id, *ids])}


def _identity(row):
    return fingerprint([row["path"], row["metadata_signature"]])


def _blocked(row):
    return row["raster_read_error"] or row["availability"] in (
        "changed", "metadata_changed", "missing", "not_file", "inaccessible")


def load(store, task_id):
    with store.connection() as db:
        db.execute("BEGIN")
        store._active_task(db, task_id)
        row = db.execute("SELECT * FROM production_drafts WHERE task_id=?", (task_id,)).fetchone()
        if row is None or row["form"] is None:
            return {"version": row["version"] if row else 0, "form": None}
        try:
            record = json.loads(row["form"])
            if (not isinstance(record, dict) or not _valid(record.get("settings"))
                    or not isinstance(record.get("sources"), dict)):
                raise ValueError()
            form = record["settings"]
        except (ValueError, RecursionError):
            return {"version": row["version"], "form": None, "damaged": True}
        members = _members(db, task_id, form)
    # 只按本任务已登记的路径检查，不接受客户端传入的文件路径，不读影像内容。
    invalid = []
    for key, size, stamp in _files(form):
        item = members.get(key)
        if (not item or _blocked(item) or size != item["size"] or stamp != str(item["mtime_ns"])
                or record["sources"].get(key) != _identity(item)
                or inspect_reference(item, include_metadata=True)["status"] != "attributes_match"):
            invalid.append(key)
    return dict(version=row["version"], revision=row["revision"], saved_at=row["saved_at"],
                form=form, invalid=invalid)


def save(store, task_id, body):
    if (not isinstance(body, dict) or set(body) != {"version", "revision", "form"}
            or type(body["version"]) is not int or type(body["revision"]) is not int
            or body["form"] is not None and not _valid(body["form"])):
        raise ValidationError("处理草稿内容无效，请核对参数和输入")
    form = body["form"]
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        task = store._active_task(db, task_id)
        row = db.execute("SELECT version FROM production_drafts WHERE task_id=?", (task_id,)).fetchone()
        if (row[0] if row else 0) != body["version"]:
            raise ConflictError("其他窗口已保存或清除处理草稿，请重新读取")
        if task["revision"] != body["revision"]:
            raise ConflictError("任务版本已更新，请重新打开任务")
        record = None
        if form is not None:
            members = _members(db, task_id, form)
            if any(key not in members or members[key]["size"] != size or str(members[key]["mtime_ns"]) != stamp
                   for key, size, stamp in _files(form)):
                raise ConflictError("处理输入已变化，请刷新本地输入后重试")
            if any(_blocked(row) for row in members.values()):
                raise ConflictError("输入或参考地形异常，请复查或移除后再保存草稿")
            record = json.dumps({"settings": form, "sources": {k: _identity(v) for k, v in members.items()}},
                                ensure_ascii=False)
        # 清除时也推进版本，防止先前窗口的延迟写入把草稿重新建出来。
        version, stamp = body["version"] + 1, now()
        db.execute("INSERT OR REPLACE INTO production_drafts VALUES (?,?,?,?,?)",
                   (task_id, version, task["revision"], stamp, record))
    return {"version": version, "saved_at": stamp}
