"""Read-only hints for choosing inputs. Production still verifies the actual files."""

import json
from pathlib import Path
import re

from .domain import ValidationError
from .raster_metadata import non_ortho
from .production import directory, document, identify_products, snapshot_for


_PRODUCTS = {"calibrate": "calibrated", "cdr": "calibrated", "camera": "camera",
             "ortho": "ortho", "mosaic": "mosaic"}
_ARCHIVE = {"EDR": "raw", "CDR": "cdr"}


def _indexed_stage(item, meta):
    """Use extracted declarations, never the filename or a user sidecar alone."""
    suffix = Path(item["path"]).suffix.lower()
    if suffix in (".tif", ".tiff"):
        kind = item["workbench_product"]
        return kind if kind in ("ortho", "mosaic") else "unknown"
    if suffix not in (".img", ".cub"):
        return "unknown"
    if meta["format"] == "pds4":
        return _ARCHIVE.get(meta["level"], "unknown")
    if not meta["attached"] or meta["target"] != "MOON":
        return "unknown"
    product = meta["product"] or ""
    if suffix == ".img" and meta["format"] == "pds3" and meta["instrument"] == "LROC":
        # PROCESSING_LEVEL_ID is often numeric or absent on NAC products.
        if re.fullmatch(r"M[0-9]{9,10}[LR][EC]", product):
            level = {"E": "EDR", "C": "CDR"}[product[-1]]
            if meta["level"] in _ARCHIVE and meta["level"] != level:
                return "unknown"
            if meta["bits"] == (8 if level == "EDR" else 16):
                return _ARCHIVE[level]
    if suffix == ".cub" and meta["format"] == "isis_pvl":
        if (meta["instrument"] in ("NACL", "NACR") and meta["type"] == "REAL" and meta["bands"] == 1
                and re.fullmatch(r"M[0-9]{9,10}" + meta["instrument"][-1] + "[EC]", product)
                and meta.get("nac_hint") in ("camera", "calibrated")):
            return meta["nac_hint"]
        # A calibrated ShadowCam CUB may retain its EDR identifier. Require
        # the raw bias columns and unsigned bytes, never infer from SE alone.
        if (meta["instrument"] == "SHADOWCAM" and re.fullmatch(r"M[0-9]{9}SE", product)
                and meta["samples"] == 3144 and meta["type"] == "UNSIGNEDBYTE" and meta["bands"] == 1):
            return "raw"
    return "unknown"


def _original_stages(root, task_id, groups, unlabelled):
    """Directory imports may not have labels. Read one verified snapshot per
    relevant run, without opening each image. IDs alone survive re-imports."""
    for run_id, links in groups.items():
        candidates = [(step, role, unlabelled[key]) for step, role, key in links if key in unlabelled]
        if not candidates:
            continue
        try:
            run = directory(directory(directory(root, "production"), task_id), run_id)
            state = document(run / "state.json")
            snapshot = snapshot_for(run, state)
            specs = {s["id"]: s for s in snapshot["steps"]}
            for step, role, item in candidates:
                spec = specs.get(step)
                if (not spec or spec["kind"] != role or type(spec.get("index")) is not int
                        or not 0 <= spec["index"] < len(snapshot["images"])):
                    continue
                image = snapshot["images"][spec["index"]]
                if (image["id"] == item["id"] and image["path"] == item["path"]
                        and list(image["attrs"][2:4]) == [item["size"], item["mtime_ns"]]
                        and image["level"] == ("edr" if role == "calibrate" else "cdr")):
                    item["input_stage"] = _ARCHIVE[image["level"].upper()]
        except (KeyError, IndexError, TypeError, AttributeError, OSError, ValueError, ValidationError):
            # Missing or incompatible historical evidence cannot identify an input.
            continue


def inputs(store, task_id, *, selected_tiffs_only=False):
    store.get_task(task_id)
    with store.connection() as db:
        # Exclude raw PVL, XML trees, traces and large coordinate arrays.
        items = [dict(row) for row in db.execute("""
            SELECT p.id, p.path, p.size, t.selected, p.mtime_ns,
                   p.availability, p.availability_detail, p.availability_checked_at,
                   json_extract(p.metadata, '$.raster_metadata.checked_at') AS raster_checked_at,
                   json_extract(p.metadata, '$.raster_failure.checked_at') AS raster_failed_at,
                   json_extract(p.metadata, '$.raster_failure.read_error') AS raster_read_error,
                   json_extract(p.metadata, '$.raster_failure.check_incomplete') AS raster_incomplete,
                   json_extract(p.metadata, '$.raster_failure.detail') AS raster_issue,
                   json_extract(p.metadata, '$.raster_metadata.workbench_product') AS workbench_product,
                   json_object(
                       'workbench_role', json_extract(p.metadata, '$.raster_metadata.workbench_role'),
                       'height_reference', json_extract(p.metadata, '$.raster_metadata.height_reference'),
                       'production_source', json_extract(p.metadata, '$.production_source'),
                       'conflict', json_array_length(p.metadata, '$.label_conflicts'),
                       'format', json_extract(p.metadata, '$.label_metadata.format'),
                       'attached', json_extract(p.metadata, '$.label_metadata.attached'),
                       'nac_hint', json_extract(p.metadata, '$.label_metadata.nac_hint'),
                       'target', upper(json_extract(p.metadata, '$.label_metadata.fields.target')),
                       'level', upper(json_extract(p.metadata, '$.label_metadata.fields.level')),
                       'product', upper(json_extract(p.metadata, '$.label_metadata.fields.product_id')),
                       'instrument', upper(json_extract(p.metadata, '$.label_metadata.fields.instrument')),
                       'samples', json_extract(p.metadata, '$.label_metadata.fields.samples'),
                       'bands', json_extract(p.metadata, '$.label_metadata.fields.bands'),
                       'bits', json_extract(p.metadata, '$.label_metadata.fields.sample_bits'),
                       'type', upper(json_extract(p.metadata, '$.label_metadata.fields.pixel_type'))
                   ) AS metadata
            FROM products p JOIN task_products t ON p.id=t.product_id
            WHERE t.task_id=? AND (NOT ? OR (t.selected=1 AND
                (lower(p.path) LIKE '%.tif' OR lower(p.path) LIKE '%.tiff')))
            ORDER BY p.path""", (task_id, selected_tiffs_only))]
    for item in items:
        item["metadata"] = json.loads(item["metadata"])
    identify_products(store.data_dir, task_id, items)
    groups, unlabelled = {}, {}
    for item in items:
        meta = item.pop("metadata")
        source = meta["production_source"] or item.pop("inferred_source", None)
        item.update(input_stage="unknown", source_run="", source_step="")
        if item["path"].lower().endswith((".tif", ".tiff")):
            # 旧交付可能仅有图层角色和高程基准。保留原声明，候选筛选与检查方案共用判据。
            meta["workbench_product"] = item["workbench_product"]
            if non_ortho(meta) or (isinstance(source, dict) and source.get("role") in ("dem", "geometry")):
                item["non_ortho"] = True
        if (meta["conflict"] or meta["target"] not in (None, "", "MOON")
                or item["availability"] not in ("not_checked", "attributes_match") or item["raster_read_error"]):
            continue
        if source:
            if not isinstance(source, dict):
                continue
            run, step, role = source.get("run_id"), source.get("step"), source.get("role")
            if (not isinstance(run, str) or not re.fullmatch("[a-f0-9]{32}", run)
                    or not isinstance(step, str) or not step or not isinstance(role, str)
                    or Path(item["path"]).parent.parts[-3:] != (run, "results", step)):
                continue
            if item["workbench_product"] and item["workbench_product"] != role:
                continue
            # A registered terrain/sphere product is not an orthophoto even
            # before the first GDAL header probe. Never override a checked type.
            if role in ("dem", "geometry") and not item["workbench_product"]:
                item["workbench_product"] = role
            item.update(input_stage=_PRODUCTS.get(role, "unknown"), source_run=run, source_step=step)
            refs = source.get("inputs")
            if (role in ("calibrate", "cdr") and isinstance(refs, list)
                    and len(refs) == 1 and isinstance(refs[0], str)):
                groups.setdefault(run, []).append((step, role, refs[0]))
        else:
            if not item.get("non_ortho"):
                item["input_stage"] = _indexed_stage(item, meta)
            if (item["input_stage"] == "unknown" and Path(item["path"]).suffix.lower() in (".img", ".cub")
                    and (not meta["format"] or meta["format"] == "isis_pvl"
                         and meta["instrument"] in ("NACL", "NACR") and not meta.get("nac_hint"))):
                unlabelled[item["id"]] = item
    _original_stages(store.data_dir, task_id, groups, unlabelled)
    for item in unlabelled.values():
        if item["input_stage"] == "unknown":
            item["can_read_label"] = True
    for item in items:
        item["mtime_ns"] = str(item["mtime_ns"])
    return items
