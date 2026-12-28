"""同一双景试窗的读数对照，独立于排序、正式方案和绝对精度判定。"""
import re

from .auditstate import fingerprint


def hint(state):
    """列表只读现有状态，不为历史下拉框打开快照或栅格。"""
    if state.get("status") != "succeeded":
        return {}
    try:
        steps = state["completed"]
        sites = [s["result"]["site"] for s in steps if s["kind"] == "trial_site"]
        if len(sites) != 1 or not sites[0].get("windows"):
            return {}
        trials = [s["result"]["trial"] for s in steps if s["kind"] == "trial"]
        adjusted = sum(s["kind"] == "bundle" for s in steps)
        if not trials or adjusted > 1 or any(
            t.get("success") is not True or t.get("relative_adjustment") is not bool(adjusted)
            or t.get("windows") != sites[0]["windows"] for t in trials
        ):
            return {}
        group = fingerprint([state["task_id"], state["revision"], state["input_hashes"],
                             sites[0], [t["method"] for t in trials]])
        return dict(trial_window=group, trial_bundle=bool(adjusted))
    except (AttributeError, KeyError, TypeError, ValueError, RecursionError):
        return {}


def context(state):
    """只有两次详情分别通过已有步骤复核才给对照依据。缺证据时不猜测。"""
    if state.get("invalid_steps") != {} or not (label := hint(state)):
        return {}
    try:
        snap = state["snapshot"]
        opts = snap["options"]
        trial = opts["trial"]
        ids = opts["image_ids"]
        if (opts["bundle"] is not label["trial_bundle"] or len(ids) != 2 or len(set(ids)) != 2
                or ids != [im["id"] for im in snap["images"]] or "zones" in trial
                or opts["mode"] not in ("dem", "stereo_dom") or "custom" in trial["methods"]
                or any(k in opts or k in snap for k in ("camera_solution", "control_network", "pairs", "trial_pairs"))
                or any(not re.fullmatch(r"[a-f0-9]{64}", state["input_hashes"][key]) for key in ids)):
            return {}
        cameras = [s["result"] for s in state["completed"] if s["kind"] == "camera"]
        if len(cameras) != 2 or any(
            c["sampling"]["status"] != "measured" or not c["sampling"]["points"]
            or not c["camera_method"] or not re.fullmatch(r"[a-f0-9]{64}", c["label_sha256"]) for c in cameras
        ):
            return {}
        rows = [s["result"]["trial"] for s in state["completed"] if s["kind"] == "trial"]
        if [t["method"] for t in rows] != trial["methods"]:
            return {}
        # 平差另调用裁片和 bundle_adjust。除此之外要求相同的软件、处理参数与实测窗口。
        env = snap["environment"]
        tools = {k: v for k, v in env["tools"].items() if k not in ("bundle_adjust", "crop")}
        conditions = dict(window=label["trial_window"], images=snap["images"], reference=snap["reference"],
                          grids=snap["grids"], region=snap["region"], version=snap["version"],
                          environment=dict(env, tools=tools), cameras=cameras,
                          options={k: v for k, v in opts.items() if k != "bundle"},
                          methods=[(t["method"], t["algorithm"], t["alignment"], t["mapping"]) for t in rows])
        return dict(trial_context=fingerprint(conditions))
    except (AttributeError, KeyError, TypeError, ValueError, RecursionError):
        return {}
