"""Offline WebKit handoff. Real catalog and drafts, simulated camera solution and preflight."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from desktop_archive import run_window
from planetary_workbench.production_inputs import reference
from planetary_workbench.production_plan import options
from planetary_workbench.service import WorkbenchService
from test_production import shadow


def check(root, capture=None):
    svc = WorkbenchService(root / "state")
    svc.basemaps.save_preferences({"source": "2k", "opacity": 1.0, "show_grid": True})
    task = {"name": "三景主备组与本地输入", "goal": "stereo_dem"}
    tid = svc.store.create_task(task)["id"]
    region = dict(kind="rectangle", bounds=dict(west=15, east=15.02, south=-10, north=-9.98))
    svc.store.update_task(tid, dict(revision=1, task=task, region=region))
    revision = svc.store.get_task(tid)["revision"]
    cameras, scenes, ids = [], [], []
    for n in range(3):
        scene = f"M{13142801+n:09d}S"
        path = shadow(root / (scene + "E.cub"), product=scene + "E", raw=False)
        # Three different synthetic observation dates. No camera kernels or pixel processing.
        path.write_bytes(path.read_bytes().replace(b"2023-01-04", f"2023-01-0{4+n}".encode()))
        result = svc.catalog.import_path(tid, str(path), imported_ids=ids)
        assert not result["errors"] and len(ids) == n + 1, result
        scenes.append(scene)
        cameras.append(dict(image_id=ids[-1], product_id=scene+"E", group=0, sensor="shadowcam"))
    svc.catalog.select(tid, ids)
    binding = dict(id="1"*32, version="2"*32, run_id="3"*32, solution_sha256="4"*64)
    selection = dict(version=3, options=dict(mode="stereo"), pending=[],
                     groups=[dict(key="p", scenes=scenes[:2])],
                     backups=[dict(primary="p", scenes=scenes[1:], below=76.5)],
                     items=[dict(scene=s, local=dict(id=i, available=True)) for s, i in zip(scenes, ids)])
    plans = []

    def preflight(task_id, body):
        assert task_id == tid
        opts = options(body)
        plans.append(opts)
        images = [reference(svc.catalog.detail(tid, i)) for i in opts["image_ids"]]
        snap = dict(revision=revision, title="离线合成方案", options=opts, images=images,
                    steps=[], grids={}, environment=dict(prefix="模拟环境", tools={}),
                    budget=dict(estimated_bytes=1024), warnings=[])
        if "camera_solution" in opts:
            snap["camera_solution"] = dict(binding=binding, updated=cameras, surface=dict(name="模拟基准"))
        return dict(snapshot=snap, hash="a"*64, runnable=True, blockers=[], free_bytes=2**30)

    fixture = dict(task=tid, ids=ids, cameras=cameras, selection=selection, binding=binding)
    # Opening a task refreshes the queue badge without submitting a job.
    request = svc.compute.request
    def badge_only(task, action, payload):
        assert task == tid and action == "badge" and payload == {}, "禁止提交队列"
        return request(task, action, payload)

    with (patch.object(svc.production, "plan", side_effect=preflight),
          patch.object(svc.production, "start", side_effect=AssertionError("禁止启动生产")) as start,
          patch.object(svc.compute, "request", side_effect=badge_only) as queue):
        result = run_window(svc, fixture, capture, script_name="desktop_catalog_pairs.js", timeout=40)
        start.assert_not_called()
        assert all(call.args == (tid, "badge", {}) for call in queue.call_args_list)
    before, after_cancel, after_switch = plans
    assert before == after_cancel and before["camera_solution"] == binding
    assert before["image_ids"] == ids and before["selection_version"] == 3
    assert before["pairs"] == [dict(left=ids[0], right=ids[1]),
                               dict(left=ids[1], right=ids[2], backup_for=0, backup_below=76.5)]
    assert before["pair_methods"] == [None, "asp_mgm"] and before["backup_limits"] == {"min_direct": 64}
    assert after_switch["image_ids"] == ids[:2] and after_switch["mode"] == "dem"
    assert not {"pairs", "pair_methods", "camera_solution", "selection_version", "backup_limits"} & after_switch.keys()
    print("主备方案转本地双景，三次预检与取消前后核对通过", result)


def main(capture=None):
    with TemporaryDirectory(prefix="catalog-pairs-") as tmp, patch.dict(
        os.environ, HOME=tmp, TMPDIR=tmp, WORKBENCH_RENDERER="software", ISISDATA="", PROJ_NETWORK="OFF"
    ):
        check(Path(tmp).resolve(), capture)


if __name__ == "__main__":
    main()
