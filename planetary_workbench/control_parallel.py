"""Bounded terrain-matching workers. The coordinator owns all published files."""
from collections import deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import closing
import sqlite3
from threading import Event

from . import compute_resources
from .domain import ValidationError


def limit(value):
    if type(value) is not int or not 1 <= value <= 4:
        raise ValidationError("同时匹配像对数须为 1 至 4 的整数")
    return value


def admitted(root, requested):
    """Sizing affects only independent optical proposals, never the camera fit.

    This is one foreground control job, separate from queued production. Don't
    start *additional* tools when the queue has no headroom, or if budget or
    real-time host data are unavailable. Keep the original serial path.
    """
    if requested == 1:
        return 1
    from . import compute_queue
    try:
        host = compute_resources.capacity(root, probe_gpu=False)
        db_uri = (root / "workbench.sqlite3").resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(db_uri, uri=True, timeout=.15)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            budget = compute_queue.settings(db, host)
            occupied = compute_queue.active_jobs(db)
        for n in range(requested, 1, -1):
            # Includes per-process GDAL/OpenCV scratch space. Already-started
            # members may still reach their peak after the next dispatch.
            spec = dict(cpu=n, ram_mib=2048*n, scratch_mib=128*n, gpu=False)
            reason, _ = compute_resources.allocate(spec, host, budget, occupied)
            if not reason:
                return n
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError):
        pass
    return 1


def schedule(root, pairs, requested, evaluate, commit, poll, announce):
    """Keep no backlog inside the executor. Stop dispatch immediately on cancel.

    The caller inserts successful pair records into its cache on completion,
    then assembles tracks in the original plan order, independent of timing.
    """
    maximum = min(limit(requested), len(pairs))
    if maximum <= 1:
        for pair in pairs:
            poll()
            announce([pair])
            commit(pair, evaluate(pair, poll))
        return
    pending = deque(pairs)
    running = {}
    abort = Event()

    def check():
        if abort.is_set():
            raise InterruptedError("构网协调进程已停止")
        poll()

    def run_one(pair):
        check()
        return evaluate(pair, check)

    with ThreadPoolExecutor(max_workers=maximum, thread_name_prefix="control") as pool:
        try:
            while pending or running:
                poll()
                if pending:
                    room = admitted(root, maximum)
                    while pending and len(running) < room:
                        poll()
                        pair = pending.popleft()
                        running[pool.submit(run_one, pair)] = pair
                announce(list(running.values()))
                while True:
                    done, _ = wait(running, timeout=.2, return_when=FIRST_COMPLETED)
                    if done:
                        break
                    poll()
                for future in done:
                    pair = running.pop(future)
                    commit(pair, future.result())
        finally:
            abort.set()
            for future in running:
                future.cancel()
