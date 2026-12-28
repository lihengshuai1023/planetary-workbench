"""复核本任务已登记的整幅 CUB。只读标签、步骤记录和保存的采样，不读取像元。"""

from pathlib import Path

from . import production, production_catalog, stereo_pairs as pairs
from .camera_sampling import grid_axis
from .domain import ValidationError
from .filechecks import inspect_reference
from .labels import read_pvl_label
from .production_inputs import check_source, describe_camera
from .production_recheck import verified


class Unusable(ValidationError):
    """给像对筛选汇总的简短原因，单个坏文件不应阻塞同批其它影像。"""


def _outline(grid, width, height):
    """按 campt 原本的采样次序取四条边，不以经纬极值围成矩形。"""
    if not grid or grid.get("status") != "measured":
        return None
    xs, ys = grid_axis(width), grid_axis(height)
    try:
        points = {}
        order = [(x, y) for y in ys for x in xs]
        for key, p in zip(order, grid["points"], strict=True):
            if p.get("error") or key != (p["sample"], p["line"]):
                return None
            points[key] = [p["longitude"], p["latitude"]]
        ring = ([points[x, ys[0]] for x in xs] + [points[xs[-1], y] for y in ys[1:]]
                + [points[x, ys[-1]] for x in xs[-2::-1]] + [points[xs[0], y] for y in ys[-2::-1]])
        outline = dict(type="Polygon", coordinates=[ring])
        pairs.validate_outline(outline, polar=True)
        return outline
    except (ValueError, KeyError, TypeError, AttributeError):
        return None


def _metadata(service, task_id, row, *, parent=False):
    meta = row["metadata"]
    origin = "上游输入" if parent else "本地影像"
    if meta.get("label_conflicts"):
        raise Unusable(origin+"标签冲突，请核对元数据")
    status = inspect_reference(row, include_metadata=True)["status"]
    if status == "metadata_changed":
        raise Unusable(origin+"的伴随元数据已变化，请重新导入")
    if status != "attributes_match":
        raise Unusable(origin+"文件缺失或版本已变化，请核对路径")
    if meta.get("metadata_status") == "user_sidecar_unverified":
        meta = service.catalog.detail(task_id, row["id"])["metadata"]
    return meta


def _check_image(data, image):
    expected = 3072 if image["sensor"] == "shadowcam" and image["level"] == "edr" else image["samples"]
    if (any(data[k] != image[k] for k in ("product_id", "sensor", "instrument", "lines"))
            or data["samples"] != expected or data["level"] != "calibrated"
            or any(pairs.utc(data[k]) != pairs.utc(image[k]) for k in ("start", "stop"))):
        raise Unusable("成果的景号、相机、时刻或尺寸与输入不符")


class LocalReview:
    def __init__(self, service, task_id, products):
        self.service, self.task_id = service, task_id
        self.refs = {r["id"]: r for r in products}
        self.index = {r["id"]: r for r in production_catalog.inputs(service.store, task_id)}
        self.runs = {}

    def _run(self, run_id):
        if run_id not in self.runs:
            self.runs[run_id] = None
            run = self.service.production._run(self.task_id, run_id)
            state = production.document(run / "state.json")
            frozen = production.snapshot_for(run, state)
            invalid = production.invalid_steps(run, state, frozen)
            snapshot = verified(frozen, state)
            specs = {s["id"]: s for s in snapshot["steps"]}
            steps = {s["id"]: s for s in state["completed"]}
            self.runs[run_id] = (run, snapshot, specs, steps, invalid)
        return self.runs[run_id]

    def _step(self, row, meta):
        hint = self.index[row["id"]]
        if not hint["source_run"]:
            raise Unusable("缺少可核实的成果来源，请核对原运行")
        run, snapshot, specs, steps, invalid = self._run(hint["source_run"])
        key = hint["source_step"]
        if key not in steps or key not in specs:
            raise Unusable("来源步骤尚未完成或已失效")
        step, spec = steps[key], specs[key]
        if step["kind"] not in ("camera", "calibrate", "cdr") or step["kind"] != spec["kind"]:
            raise Unusable("成果不属于定标或相机步骤")
        source = production.product_source(run.name, snapshot, step, spec)
        stored = meta.get("production_source")
        if stored and (any(stored.get(k) != source[k] for k in ("role", "step", "run_id", "revision", "inputs"))
                       or any(k in stored and stored[k] != source.get(k) for k in ("width","height"))):
            raise Unusable("成果来源与冻结步骤不一致")
        image = snapshot["images"][spec["index"]]
        try:
            check_source(image)
        except (OSError, ValidationError) as exc:
            raise Unusable("上游输入缺失或已变化，来源失效") from exc
        if key in invalid:
            raise Unusable("成果、步骤记录或上游依赖失效，请复核原运行")
        result = step["result"]
        if (snapshot.get("camera_solution") or result.get("camera_solution")
                or result.get("camera_method") in ("asp_translation", "embedded_jigsaw")
                or any(f["role"] == "camera_adjustment" for f in step["files"])):
            raise Unusable("改正相机需从原平差版本复核")
        primary, = (f for f in step["files"] if f["role"] == "product")
        path = run / "results" / key / primary["name"]
        if str(path) != row["path"] or [row["size"], row["mtime_ns"]] != primary["attrs"][2:4]:
            raise Unusable("成果文件版本与运行记录不符")
        data = describe_camera(path, declared=True)
        raster = result.get("raster", {})
        if (result.get("label_sha256",data["label_sha256"]) != data["label_sha256"]
                or (raster.get("width"),raster.get("height")) != (data["samples"],data["lines"])
                or raster.get("valid_pixels") == 0):
            raise Unusable("成果标签、尺寸或有效像元检查未通过")
        if step["kind"] == "camera" and not data["attached_camera"]:
            raise Unusable("相机表不完整")
        if read_pvl_label(path).get("alpha_window"):
            raise Unusable("裁片或变换影像未沿用原幅几何")
        _check_image(data, image)
        return image, result

    def _processed(self, row, meta):
        # 相机检查可以使用另一次运行的定标成果。沿冻结输入逐级核对，
        # 不把本次筛选扩为所有原图，也不改变交给后续处理的文件 ID。
        image, result = self._step(row, meta)
        item = pairs.compact(dict(id=row["id"], product_id=image["product_id"], observed_at=image["start"]), True)
        grid = result.get("sampling")
        if grid:
            raster = result["raster"]
            item["footprint"] = _outline(grid, raster["width"], raster["height"])
            item["sampled_outline"] = bool(item["footprint"])
        seen = {row["id"]}
        while True:
            pid = image["id"]
            if pid in seen:
                raise Unusable("成果来源存在循环")
            seen.add(pid)
            label = read_pvl_label(image["path"])
            if label["sha256"] != image.get("label_sha256",label["sha256"]):
                raise Unusable("冻结输入的影像标签已变化")
            if label.get("alpha_window"):
                raise Unusable("裁片或变换影像未沿用原幅几何")
            if pid not in self.index:
                raise Unusable("上游输入不在当前任务，请核对登记")
            if pid not in self.refs:
                parent, = self.service.catalog.list(self.task_id, ids=[pid])
                self.refs[pid] = parent
            parent = self.refs[pid]
            if parent["path"] != image["path"] or [parent["size"], parent["mtime_ns"]] != image["attrs"][2:4]:
                raise Unusable("原始输入版本已变化")
            original = _metadata(self.service, self.task_id, parent, parent=True)
            if self._derived(parent, original):
                image, _ = self._step(parent, original)
                continue
            # 列表省略伴随文件的原始几何字段；只对已核实的上游景取详情。
            if original.get("metadata_status") == "label_fields_unverified":
                original = self.service.catalog.detail(self.task_id,pid)["metadata"]
            other = pairs.compact({**original, "id":pid}, True)
            if other:
                if (other["scene"] != item["scene"] or (original.get("target") or "Moon").upper() != "MOON"
                        or (other["observed_at"] is not None and
                            abs(pairs.utc(item["observed_at"])-pairs.utc(other["observed_at"]))>2)):
                    raise Unusable("原始标签与成果景号、天体或时刻不符")
                pairs.supplement(item, other, strict=True)
            break
        item.update(verified_scene=True, frame_lines=image["lines"], frame_samples=image["samples"])
        return item

    def _derived(self, row, meta):
        return (meta.get("production_source") or self.index[row["id"]]["source_run"]
                or Path(row["path"]).is_relative_to(self.service.store.data_dir / "production"))

    def resolve(self, row, stage):
        version = dict(path=row["path"], size=row["size"], mtime_ns=str(row["mtime_ns"]))
        try:
            hint = self.index[row["id"]]
            if any(hint[k] != v for k,v in version.items()):
                raise Unusable("目录文件版本已变化")
            meta = _metadata(self.service, self.task_id, row)
            if self._derived(row, meta):
                item = self._processed(row, meta)
                supplement = True
            else:
                item = pairs.compact({**meta, "id":row["id"]}, True)
                if not item:
                    raise Unusable("缺少可识别的观测编号")
                supplement = True
                if Path(row["path"]).suffix.lower() == ".cub":
                    item["windowed"] = bool(meta.get("label_metadata", {}).get("alpha_window"))
                    supplement = not item["windowed"] and bool(pairs.local_scene({
                        "path": row["path"], "product_id": item["product"], "conflicts": False,
                        "target": meta.get("target"), "instrument": meta.get("instrument")}))
                if (supplement and stage in ("raw","cdr") and item["observed_at"] is not None
                        and (meta.get("target") or "").upper() == "MOON"):
                    item.update(verified_scene=True, frame_lines=meta.get("lines"), frame_samples=meta.get("samples"))
            item.update(input_stage=stage, file_version=version)
            return item, supplement
        except Unusable:
            raise
        except (KeyError, IndexError, TypeError, AttributeError, OSError, ValueError, RuntimeError) as exc:
            raise Unusable("成果来源、输入或步骤文件失效，请复核原运行") from exc
