"""Read-only ray separation checks for one directly calculated stereo pair.

Only compare sampling and stereo geometry, never rank DEMs or infer an
absolute height correction. Menu hints cannot authorize a comparison.
"""
import math
import re

from .auditstate import fingerprint
from .camera_sampling import grid_points

_ERRORS = (AttributeError, IndexError, KeyError, OSError, OverflowError,
           RecursionError, TypeError, ValueError)


def _direct_method(stereo):
    # The MGM executables report the same algorithm for two distinct alignments.
    # Only the direct (unprojected) methods have this camera chain.
    from .stereo_trial import METHODS
    if stereo.get("mapping") is not None:
        return None
    actual = (stereo.get("algorithm"), stereo.get("alignment"))
    return next((key for key in ("asp_bm", "asp_mgm", "local_mgm")
                 if METHODS[key][1:] == actual), None)


def menu_key(state):
    """Cheap preselection using only the state already in the run list."""
    if not isinstance(state, dict) or state.get("status") != "succeeded":
        return None
    try:
        if state.get("trial") or any(s["kind"] == "trial" for s in state["completed"]):
            return None
        inputs = state["input_hashes"]
        if len(inputs) != 2 or any(not re.fullmatch("[0-9a-f]{64}", v) for v in inputs.values()):
            return None
        stereo, = [s["result"] for s in state["completed"] if s["kind"] == "stereo"]
        method = _direct_method(stereo)
        if not method or type(stereo.get("relative_adjustment")) is not bool:
            return None
        windows = stereo["windows"]
        if windows is not None and (
                not isinstance(windows, list) or len(windows) != 2 or
                any(not isinstance(w, list) or len(w) != 4 or
                    not all(type(n) is int and n >= 0 for n in w) or min(w[2:]) < 1 for w in windows)):
            return None
        # Grid membership is fixed by the plan. Never group by valid coverage,
        # camera errors or other quantities that can change after adjustment.
        products = sorted((s for s in state["completed"] if s["kind"] in ("dem", "ortho", "mosaic")),
                          key=lambda s:s["id"])
        base = fingerprint([state["task_id"], state["revision"], inputs, method, windows,
                            stereo["cloud"]["region_cells"], [s["kind"] for s in products]])
        grids = []
        for step in products:
            raster = step["result"].get("raster", {})
            if not _positive(raster.get("resolution_m")):
                return base  # Older records without spacing still need the frozen setup check.
            grids.append([float(raster["resolution_m"]), raster.get("width"), raster.get("height"),
                          raster.get("projection"), step["result"].get("blend")])
        return base + ":" + fingerprint(grids)
    except _ERRORS:
        return None


def _positive(n):
    return type(n) in (int, float) and 0 < n < math.inf


def _camera_scale(record, image):
    """Require the full measured 5x5 image sample and matching extrema."""
    sampling = record["result"]["sampling"]
    points = sampling["points"]
    raster = record["result"]["raster"]
    shape = raster["width"], raster["height"]
    if (sampling["status"] != "measured" or sampling["requested"] != 25 or
            sampling["measured"] != 25 or len(points) != 25 or
            shape != (image["samples"], image["lines"]) or
            any(p.get("error") or not all(_positive(p[k]) for k in ("sample","line")) for p in points) or
            [(p["sample"], p["line"]) for p in points] != grid_points(*shape)):
        return None
    sizes = [p[k] for p in points for k in ("sample_resolution_m", "line_resolution_m")]
    if not all(map(_positive, sizes)) or max(sizes) != sampling["max_resolution_m"] or min(sizes) != sampling["min_resolution_m"]:
        return None
    return max(sizes)


def _record(book, dem):
    from .result_report import run_adjustment

    snap, state = book.snap, book.state
    options = snap["options"]
    bundle = options["bundle"]
    key = menu_key(state)
    if (not key or book.invalid or snap.get("camera_solution") or snap.get("binding") or
            state["task_id"] != book.tid or snap["task_id"] != book.tid or
            state["id"] != book.rid or state["revision"] != snap["revision"] or
            type(state["revision"]) is not int or type(bundle) is not bool or
            snap.get("ortho_bindings") or snap.get("control_network") or
            options.get("mode") not in ("dem", "stereo_dom") or
            any(k in options for k in ("trial", "trial_pairs", "control_network", "camera_solution", "pairs")) or
            [a["id"] for a in snap["images"]] != options["image_ids"] or
            set(options["image_ids"]) != set(state["input_hashes"]) or dem["kind"] != "dem" or
            dem["result"].get("fusion") or dem["result"].get("candidate")):
        return None
    # The map index omits cameras and bundle records. Its validation covers
    # the whole completed chain, which is the source for those two stages.
    records = {s["id"]: s for s in state["completed"]}
    if len(records) != len(state["completed"]) or records.get(dem["id"]) != dem:
        return None
    stages = {s["id"]: s for s in snap["steps"]}
    sid, = stages[dem["id"]]["dependencies"]
    parent = book.steps[sid]
    data = parent["result"]
    if (parent["kind"] != "stereo" or parent != records[sid] or
            stages[sid]["kind"] != "stereo" or stages[dem["id"]]["kind"] != "dem" or
            data["relative_adjustment"] is not bundle or
            options["matching"] != _direct_method(data) or bool(records.get("bundle")) != bundle):
        return None
    if options.get("auto_margin"):
        if options.get("windows") or not data["windows"]:
            return None
    elif options.get("windows") != data["windows"]:
        return None
    cameras = stages[sid]["dependencies"]
    if bundle:
        if cameras != ["bundle"] or not run_adjustment(book):
            return None
        cameras = stages["bundle"]["dependencies"]
    if ([stages[c]["index"] for c in cameras] != [0, 1] or
            any(records[c]["kind"] != "camera" or stages[c]["kind"] != "camera" for c in cameras)):
        return None
    scales = [_camera_scale(records[c], image) for c,image in zip(cameras, snap["images"], strict=True)]
    if None in scales:
        return None
    cloud = data["cloud"]
    ray = cloud["intersection_m"]
    median, mean, count = ray["median"], ray["mean"], ray["count"]
    area = dem["result"]["raster"]["area_pixels"]
    if (type(count) is not int or count <= 0 or type(area) is not int or area <= 0 or
            type(cloud["inside_points"]) is not int or type(cloud["region_cells"]) is not int or
            count != cloud["inside_points"] or area != cloud["region_cells"] or
            not all(type(n) in (int,float) and 0 <= n < math.inf for n in (median,mean,ray["p95"])) or
            median > ray["p95"]):
        return None
    # This is a review cue, not an accuracy requirement. Use the coarser
    # measured scale, and require the mean and approximate median to agree.
    threshold = 2 * max(scales)
    return dict(matching=options["matching"], count=count, median_m=median, mean_m=mean, pixel_m=max(scales),
                review=count >= 30 and min(mean,median) >= threshold, adjusted=bundle)


def _same_setup(current, peer):
    a, b = current.snap, peer.snap
    left, _, grid_a = (menu_key(current.state) or "").partition(":")
    right, _, grid_b = (menu_key(peer.state) or "").partition(":")
    if (current.tid != peer.tid or current.rid == peer.rid or
            current.state["input_hashes"] != peer.state["input_hashes"] or
            not left or left != right or (grid_a and grid_b and grid_a != grid_b)):
        return False
    # Compare tool identities for all shared processing. The adjusted plan
    # additionally references crop and bundle_adjust.
    def setup(s):
        env = s["environment"]
        tools = {k: v for k,v in env["tools"].items() if k not in ("crop", "bundle_adjust")}
        if (not all(tools.get(k) for k in ("point2dem", "stereo_tri")) or
                not (tools.get("stereo") or tools.get("parallel_stereo"))):
            raise ValueError("missing shared stereo tools")
        return fingerprint([s["task_id"],s["revision"],s["region"],s["images"],s["grids"],
                            s.get("reference"),dict(s["options"],bundle=None),dict(env,tools=tools)])
    def cameras(book):
        return [(r["id"],r["result"]) for r in book.state["completed"] if r["kind"] in ("calibrate","camera")]
    return setup(a) == setup(b) and cameras(current) == cameras(peer)


def candidates(value):
    """Accept the original single ID or a bounded, ordered list of menu hints."""
    ids = value if isinstance(value, list) else [value]
    if (1 <= len(ids) <= 4 and all(isinstance(k, str) and re.fullmatch("[a-f0-9]{32}", k) for k in ids)
            and len(ids) == len(set(ids))):
        return ids
    return []


def inspect(views, book, dem, candidate=None, *, evidence=None):
    """An invalid candidate must not hide a verified current measurement."""
    try:
        result = _record(book,dem)
    except _ERRORS:
        return None
    if not result or not candidate:
        return result
    from . import height_pair
    step = dem["id"]
    check = height_pair.eligible(evidence, step)
    peers = {}
    for rid in candidates(candidate):
        if rid == book.rid:
            continue
        try:
            peer = views.books.get(book.tid, rid)
            if peer.rid != rid or not _same_setup(book, peer):
                continue
            other = _record(peer,peer.steps[step])
            if not other or other["adjusted"] == result["adjusted"]:
                continue
            peer.verify()
        except _ERRORS:
            continue
        peers[rid] = peer, dict(id=rid, count=other["count"], median_m=other["median_m"],
                                adjusted=other["adjusted"])
        if not check:
            break
    if not peers:
        return result
    # The menu order, never the magnitude or sign of an error, decides ties.
    # A geometrically valid run without a check remains the fallback.
    chosen = next(iter(peers))
    if check:
        try:
            if pair := height_pair.first_pair(views, book, [p for p,_ in peers.values()],
                                              step, evidence, result["adjusted"]):
                chosen, result["heights"] = pair
        except _ERRORS:
            pass
        # A fallback can have changed while we checked another run's samples.
        if "heights" not in result:
            for chosen, (peer, _) in peers.items():
                try:
                    peer.verify()
                except _ERRORS:
                    continue
                break
            else:
                return result
    result["peer"] = peers[chosen][1]
    return result
