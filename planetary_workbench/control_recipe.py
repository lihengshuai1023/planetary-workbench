"""Preserve explicit ordered DEM pairs independently of control-network links."""
from pathlib import Path

from . import production_pairs
from .auditstate import fingerprint
from .domain import ValidationError
from .labels import read_pvl_label
from .production_inputs import describe_camera
from .stereo_trial import METHODS


def validate(recipe, images):
    """Validate the supplied versions against frozen references, never open a client path."""
    if (not isinstance(recipe, dict) or recipe.keys() - {"files", "pairs", "backup_limits"}
            or not isinstance(recipe.get("files"), list)
            or not 2 <= len(recipe["files"]) <= production_pairs.MAX_LOCAL_SCENES):
        raise ValidationError("请带入 2–64 景、1–128 对的本地 DEM 组合")
    sources = {im["id"]: im for im in images}
    ids, files = set(), []
    for item in recipe["files"]:
        if (not isinstance(item, dict) or item.keys() != {"id", "path", "size", "mtime_ns"}
                or not isinstance(item["id"], str) or item["id"] in ids
                or item["id"] not in sources or type(item["size"]) is not int):
            raise ValidationError("原 DEM 组合内的影像重复或缺失，请核对本次输入")
        image = sources[item["id"]]
        if (item["path"] != image["path"] or item["size"] != image["size"]
                or item["mtime_ns"] != str(image["attrs"][3])):
            raise ValidationError("原 DEM 组合的文件版本已变化，请重新筛选像对")
        ids.add(item["id"])
        files.append(dict(item))
    return dict(files=files, **validate_pairs({k:v for k,v in recipe.items() if k!="files"}, ids))


def validate_pairs(value, ids):
    # Keep the production planner's main/backup rules, including reverse duplicates.
    if (not isinstance(value, dict) or value.keys() - {"pairs", "backup_limits"}
            or not isinstance(value.get("pairs"), list)
            or not 1 <= len(value["pairs"]) <= production_pairs.MAX_PAIRS
            or not isinstance(ids, (list, set)) or not all(isinstance(i, str) and i for i in ids)
            or len(set(ids)) != len(ids)):
        raise ValidationError("请带入 2–64 景、1–128 对的本地 DEM 组合")
    rows = []
    for pair in value["pairs"]:
        if (not isinstance(pair, dict) or not all(isinstance(pair.get(k), str) for k in ("left", "right"))
                or "method" in pair and (not isinstance(pair["method"], str) or pair["method"] not in METHODS)):
            raise ValidationError("原 DEM 组合的左右片或逐对匹配方法无效")
        rows.append({k: v for k, v in pair.items() if k != "method"})
    opts = dict(mode="dem", image_ids=ids, auto_margin=64)
    raw = dict(pair_mode="local", pairs=rows)
    if "backup_limits" in value:
        raw["backup_limits"] = value["backup_limits"]
    production_pairs.settings(raw, opts)
    for row, pair in zip(opts["pairs"], value["pairs"], strict=True):
        if "method" in pair:
            row["method"] = pair["method"]
    return {k: opts[k] for k in ("pairs", "backup_limits") if k in opts}


def for_network(recipe, images):
    """All control images, including optional bridge scenes, must support joint adjustment."""
    recipe = validate(recipe, images)
    cameras = []
    for image in images:
        path = Path(image["path"])
        if path.suffix.lower() != ".cub" or read_pvl_label(path).get("alpha_window"):
            raise ValidationError(f"{path.name} 需使用未裁切的相机 CUB，请先完成相机初始化")
        meta = describe_camera(path, declared=True, geometry_only=True)
        if not meta["attached_camera"]:
            raise ValidationError(f"{path.name} 缺少相机表，请先完成相机初始化")
        cameras.append(dict(meta, id=image["id"]))
    production_pairs.identify(dict(pair_mode="local", pairs=recipe["pairs"]), cameras)
    return recipe


def restore(run, state, net, result):
    """Trust only the recipe in this run's plan and bound to this exact saved network."""
    from .production import document
    plan = document(run / "plan.json")
    recipe = plan.get("dem_recipe")
    if (plan.get("id") != run.name or plan.get("task_id") != state["task_id"]
            or fingerprint(plan) != state["plan_sha256"] or not recipe
            or fingerprint(recipe) != state.get("dem_recipe_sha256")
            or net.get("dem_recipe_sha256") != state.get("dem_recipe_sha256")):
        raise ValidationError("原 DEM 组合与构网计划或量测版本不一致")
    recipe = validate(recipe, plan["images"])
    images = net["images"]
    if (len(images) != len(plan["images"]) or
            any(any(a[k] != b[k] for k in ("id", "path", "attrs")) for a, b in zip(images, plan["images"]))):
        raise ValidationError("原 DEM 组合与控制网影像版本不一致")

    wanted = {f["id"] for f in recipe["files"]}
    cameras = [c for c in result["cameras"] if c["image_id"] in wanted]
    if len(cameras) != len(wanted) or {c["image_id"] for c in cameras} != wanted:
        raise ValidationError("原 DEM 组合有影像未参与本版平差或相机记录重复，请核对孤立景和连接")
    if len({c["group"] for c in cameras}) != 1:
        raise ValidationError("原 DEM 组合跨越不同解算组，请补足连接并做整网联合平差")
    # A bridge may be absent or solved separately. When present, its camera
    # must not alias a stereo scene or contradict the saved group membership.
    membership = {}
    for group, entry in enumerate(result["groups"]):
        for i in entry["ids"]:
            if type(i) is not int or not 0 <= i < len(images) or i in membership:
                raise ValidationError("相机解中的分网记录重复或不完整，请核对平差版本")
            membership[i] = group
    seen = set()
    for c in result["cameras"]:
        i, group = c["index"], c["group"]
        if (type(i) is not int or type(group) is not int or membership.get(i) != group
                or c["image_id"] in seen or c["image_id"] != images[i]["id"]
                or not images[i]["sha256"] or c["input_sha256"] != images[i]["sha256"]):
            raise ValidationError("原 DEM 组合的相机与平差输入不符，请核对版本")
        seen.add(c["image_id"])
    return recipe
