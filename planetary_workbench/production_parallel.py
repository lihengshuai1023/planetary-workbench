"""Run two independent, single-threaded camera projections in separate processes.

Only the coordinator publishes (in frozen plan order). Losing the worker or a
failed projection can never create a hole in the resumable prefix of results.
"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from copy import copy
from threading import Event, RLock

from . import compute_resources
from .domain import ValidationError
from .production import artifact, directory
from .run_scratch import workspace

RAM_MIB = 4096
MODES = ("ortho", "dom", "geometry")


def independent(steps):
    if len(steps) != 2:
        return False
    first, second = steps
    return (first["kind"] in ("ortho", "geometry") and second["kind"] == first["kind"]
            and first["id"] != second["id"] and first["index"] != second["index"]
            and first.get("batch") == second.get("batch")
            and all(not s.get("pair") and s["dependencies"] and
                    set(s["tools"]) == {"mapproject_single", "python"} for s in steps)
            and first["dependencies"][0] != second["dependencies"][0])


def candidate(plan):
    opts = plan["options"]
    if (opts["mode"] not in MODES or plan.get("refresh") or plan.get("upstream")
            or any(opts.get(k) for k in ("pairs", "bundle", "trace_m", "sun_m"))
            or plan["budget"].get("threads", 1) < 2
            or "tiling" in plan.get("grids", {}).get("output", {})):
        return False
    steps = plan["steps"]
    return any(independent(steps[i:i+2]) for i in range(len(steps)-1))


def admitted(ctx, steps):
    if not independent(steps) or ctx.state.get("checkpoint"):
        return False
    slot = ctx.state.get("compute") or {}
    if slot.get("remote"):
        return False
    ready = {item["id"]: item for item in ctx.state["completed"]}
    if any(name not in ready for step in steps for name in step["dependencies"]):
        return False
    # Both workspaces own their camera and terrain copies, raw output, and
    # validated product. Do not count another worker's reservation as ours.
    copies = sum(f["size"] for step in steps for name in step["dependencies"]
                 for f in ready[name]["files"] if f["role"] in ("product", "camera_adjustment"))
    need = copies + 2 * ctx.grid["width"] * ctx.grid["height"] * 12 + 512 * compute_resources.MIB
    mib = (need + compute_resources.MIB - 1) // compute_resources.MIB
    if slot:
        spec = slot.get("resources", {})
        if (spec.get("cpu", 0) < 2 or spec.get("ram_mib", 0) < RAM_MIB
                or spec.get("scratch_mib", 0) < mib):
            return False
    host = compute_resources.capacity(ctx.run)
    return (host["cpu"] >= 2 and host["available_mib"] >= RAM_MIB + 512
            and host["free_mib"] >= mib + 512)


def _pair(ctx, steps):
    """Drain both started scenes for pause. Cancel and fatal errors stop peers."""
    lock, abort = RLock(), Event()
    active = {s["id"]: (s["label"], None) for s in steps}
    group = list(active)

    def progress():
        if active:
            times = [t for _, t in active.values() if t]
            ctx.save(active_step=next(iter(active)), projection_steps=list(active),
                     activity="并行投影 · " + " ｜ ".join(text for text, _ in active.values()),
                     command_started_at=min(times, default=None))

    def stage(step, space):
        worker = copy(ctx)
        sid = step["id"]
        with lock:
            worker.state = dict(ctx.state, completed=list(ctx.state["completed"]))
        poll = worker.poll

        def check(boundary=False):
            worker.stop = ctx.stop or abort.is_set()
            poll(boundary)

        def save(**changes):
            if changes.keys() - {"activity", "command_started_at", "active_step"}:
                raise ValidationError("投影步骤请求共享断点，需改为顺序运行")
            worker.state.update(changes)
            with lock:
                active[sid] = (changes.get("activity", step["label"]), changes.get("command_started_at"))
                progress()

        def log(text):
            with lock:
                ctx.log(f"[{sid}] {text}")

        worker.poll, worker.save, worker.log = check, save, log
        check()
        report = worker.prepare(step, space)
        report["parallel_projections"] = group
        save(activity=step["label"] + " · 等待按序保存")
        return report, worker.out

    with ExitStack() as stack:
        spaces = [stack.enter_context(workspace(ctx.run)) for _ in steps]
        pool = stack.enter_context(ThreadPoolExecutor(max_workers=2, thread_name_prefix="projection"))
        try:
            progress()
            jobs = [pool.submit(stage, step, space) for step, space in zip(steps, spaces)]
            for step, job in zip(steps, jobs):
                report, out = job.result()
                with lock:
                    ctx.last_check = 0
                    ctx.poll()
                    # A fast projection can spend time waiting for the first
                    # one. Reject stale inputs or modified work before rename.
                    for parent in ctx.state["completed"]:
                        if parent["id"] in step["dependencies"]:
                            folder = directory(ctx.run / "results", parent["id"])
                            for item in parent["files"]:
                                artifact(folder, item)
                    for item in report["files"]:
                        artifact(out, item, full=True, poll=ctx.poll)
                    del active[step["id"]]
                    ctx.state["projection_steps"] = list(active)
                    ctx.publish(step, report, out)
                    progress()
        finally:
            abort.set()
            pool.shutdown(wait=True, cancel_futures=True)
            ctx.state.pop("projection_steps", None)


def run_ordered(ctx, pending):
    enabled = candidate(ctx.plan)
    i = 0
    while i < len(pending):
        ctx.poll(True)
        if enabled and admitted(ctx, pending[i:i+2]):
            _pair(ctx, pending[i:i+2])
            i += 2
        else:
            ctx.execute(pending[i])
            i += 1
