"""Revalidate a byte-identical primary image after a metadata-only change.

Unlinking an external hard link changes st_ctime_ns, even though the registered
file itself is untouched. Original snapshots and all step hashes stay frozen.
The worker must re-read every byte and verify stable attributes before it may
use the current signature. A proposal alone never validates a previous step.
"""
from pathlib import Path
import re

from .archive_files import attrs
from .auditstate import fingerprint
from .domain import ConflictError, ValidationError
from .production_inputs import check_source


def proposal(frozen, state, current):
    """Return a restricted set of new ctimes, or reject the new plan."""
    mismatch = "原任务、输入或科研环境已变化，请检查新方案，旧成果保留"
    if any(k in frozen for k in ("camera_solution", "upstream", "control_network")):
        raise ConflictError(mismatch)
    old = frozen.get("images")
    new = current.get("images")
    if not old or not new or len(old) != len(new) or fingerprint(frozen) != state["hash"]:
        raise ConflictError(mismatch)
    times = {}
    restored = []
    for original, after in zip(old, new, strict=True):
        key = original["id"]
        if original["attrs"] != after["attrs"]:
            a, b = original["attrs"], after["attrs"]
            sha = state.get("input_hashes", {}).get(key)
            if (len(a) != 5 or len(b) != 5 or a[:4] != b[:4] or type(b[4]) is not int
                    or not isinstance(sha, str) or not re.fullmatch("[0-9a-f]{64}", sha)):
                raise ConflictError(mismatch)
            times[key] = b[4]
        restored.append({**after, "attrs": original["attrs"]})
    if not times or fingerprint({**current, "images": restored}) != state["hash"]:
        raise ConflictError(mismatch)
    return times


def changed(snapshot, state):
    """Cheap UI hint, never an authorization to reuse or skip a re-read."""
    if any(k in snapshot for k in ("camera_solution", "upstream", "control_network")):
        return 0
    try:
        images = []
        for image in snapshot["images"]:
            path = Path(image["path"])
            if path.resolve(strict=True) != path or not path.is_file():
                return 0
            images.append(dict(image, attrs=attrs(path.stat())))
        current = dict(snapshot, images=images)
        if current == verified(snapshot, state):
            return 0
        return len(proposal(snapshot, state, current))
    except (ConflictError, ValidationError, OSError, ValueError, RuntimeError, KeyError, TypeError):
        return 0


def with_times(snapshot, times):
    """Construct a runtime view. Never edit the on-disk snapshot."""
    if not times:
        return snapshot
    images = []
    for image in snapshot["images"]:
        key = image["id"]
        if key in times:
            image = dict(image, attrs=[*image["attrs"][:4], times[key]])
        images.append(image)
    return dict(snapshot, images=images)


def pending(snapshot, state):
    """Bound to this specific resume. Only for the worker's full hash pass."""
    pending = state.get("recheck_pending")
    if not pending:
        return snapshot
    current = with_times(snapshot, pending["times"])
    if (pending["plan"] != fingerprint(current) or pending["attempt"] != state["attempt"]
            or pending["times"] != proposal(snapshot, state, current)):
        raise ValidationError("输入复核的文件或方案发生变化，请重新检查")
    return current


def receipt(current, state, stamp):
    """Called only after Worker.inputs has verified every source digest."""
    request = state["recheck_pending"]
    checked = {}
    for image in current["images"]:
        key = image["id"]
        if key in request["times"]:
            check_source(image)
            checked[key] = state["input_hashes"][key]
    return dict(**request, hashes=checked, at=stamp, frozen=state["hash"])


def verified(snapshot, state):
    """Permit readback only for the exact files successfully rechecked."""
    check = state.get("rechecked_inputs")
    if not check:
        return snapshot
    current = with_times(snapshot, check["times"])
    if (check["frozen"] != state["hash"] or check["plan"] != fingerprint(current)
            or check["hashes"] != {k: state["input_hashes"].get(k) for k in check["times"]}
            or check["times"] != proposal(snapshot, state, current)):
        raise ValidationError("输入复核记录与原方案或文件摘要不一致，请检查原运行")
    return current
