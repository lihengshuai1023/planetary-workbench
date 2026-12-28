"""离线桌面专项。三景微型 CUB 和模拟几何，仅验证筛选、组合与生产草稿。"""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from desktop_archive import WorkbenchService, run_window
from planetary_workbench import production_draft
from test_processed_pairs import ProcessedPairs, cube
from test_stereo_pairs import rows


def fixture(svc, root):
    from shapely.geometry import box

    svc.basemaps.save_preferences({"source":"2k", "opacity":1.0, "show_grid":True})
    task = {"name":"三景本地像对组合", "goal":"stereo_dem"}
    tid = svc.store.create_task(task)["id"]
    region = dict(kind="rectangle", bounds=dict(west=-.02, east=.02, south=-.01, north=.01))
    svc.store.update_task(tid, dict(revision=1, task=task, region=region))
    raw, candidates = [], []
    # A 与 C 无交集，B 分别与 A、C 重叠。
    for i, (west, east) in enumerate(((-.02,-.001), (-.02,.02), (.001,.02))):
        name = f"M{13142801+i:09d}SE"
        path = cube(root/(name+".cub"), i, "raw")
        entry = svc.catalog.import_path(tid, str(path), imported_ids=raw)
        assert not entry["errors"] and len(raw) == i+1, entry
        candidates.append(dict(rows()[0], identifier=name, pgg_search=box(west,-.01,east,.01).wkb_hex,
                               sub_spacecraft_longitude=i-1, start_time=f"2023-01-0{4+i}T01:54:42Z"))
    mock = ProcessedPairs()
    mock.service, mock.catalog, mock.tid = svc, svc.catalog, tid
    calibrated = mock.publish(raw, "calibrate")
    ids = mock.publish(calibrated, "camera")
    fake = [dict(dataset="luna_shadowcam_pds", data=candidates, total_count=3)]
    with patch("planetary_workbench.online_search.fetch", return_value=(fake, "fixture")):
        svc.searches.search(tid, dict(source="shadowcam", text="M01314", use_region=False))
    svc.catalog.select(tid, raw + calibrated + ids)
    return dict(task=tid, ids=ids)


def main():
    with TemporaryDirectory(prefix="local-pairs-") as temp, patch.dict(
        os.environ, HOME=temp, TMPDIR=temp, WORKBENCH_RENDERER="software", ISISDATA="", PROJ_NETWORK="OFF"
    ):
        root = Path(temp)
        svc = WorkbenchService(root/"state")
        try:
            data = fixture(svc, root)
            forbidden = AssertionError("禁止远程底图、下载和启动生产")
            request = svc.compute.request

            def badge_only(task, action, payload):
                assert action == "badge" and task == data["task"] and not payload
                return request(task, action, payload)

            with (patch.object(svc.tiles, "tile", side_effect=forbidden) as tiles,
                  patch.object(svc.transfers, "start", side_effect=forbidden) as transfer,
                  patch.object(svc.production, "start", side_effect=forbidden) as start,
                  patch.object(svc.production, "plan", side_effect=forbidden) as plan,
                  patch.object(svc.compute, "request", side_effect=badge_only) as queue):
                result = run_window(svc, data, script_name="desktop_local_pairs.js", timeout=25)
                for guard in (tiles, transfer, start, plan):
                    guard.assert_not_called()
                assert all(call.args[1]=="badge" for call in queue.call_args_list)
            assert sum(x["selected"] for x in svc.catalog.list(data["task"])) == 9
            saved = production_draft.load(svc.store, data["task"])
            assert not saved["invalid"] and not saved["form"]["binding"]
            assert {r[0] for r in saved["form"]["order"]} == set(data["ids"])
            assert len(saved["form"]["local_batch"]["rows"]) == 2
            print("本地三景两对推荐、整表加入及带入批量 DEM 草稿通过", result)
        finally:
            svc.downloads.close()


if __name__ == "__main__":
    main()
