"""五景离线测试，覆盖旧检索快照、按景索引和 WebKit 返回原筛选。"""
import tempfile
from pathlib import Path
from unittest.mock import patch

from desktop_archive import WorkbenchService, run_window
from planetary_workbench import effective_coverage as ec, online_search
from test_stereo_pairs import rows, search


def check_page(service, tid, page):
    searches, sid = service.searches, page["id"]
    ids = [item["id"] for item in page["items"]]
    assert len(ids) == 5
    searches.select(tid, sid, dict(selected=True, ids=[ids[1]]))
    filters = dict(min_effective=50, min_scene_rate=50, conditions={"max_resolution": 2})
    with patch.object(ec, "read", return_value=estimates(ids)):
        original = searches.page(tid, sid, **filters)
        assert original["matched"] == 0
        assert original["excluded_by_threshold"] == dict(unknown=3, below=1)
        view = dict(filters, threshold_view="unknown")
        unknown = searches.page(tid, sid, **view, order="product_desc")
        assert unknown["matched"] == 3
        assert [r["id"] for r in unknown["items"]] == [ids[3], ids[2], ids[0]]
        assert unknown["outside_selection"] == [ids[1]]
        assert searches.page(tid, sid, **filters) == original
        assert searches.page(tid, sid, **view, effective_status="known")["matched"] == 1
        assert searches.page(tid, sid, **view, q="M101500739")["matched"] == 1
        assert searches.page(tid, sid, min_effective=0, threshold_view="unknown")["matched"] == 3
        assert searches.page(tid, sid, min_scene_rate=0, threshold_view="unknown")["matched"] == 3
        assert searches.select_matching(tid, sid, dict(operation="count", filters=view))["matched"] == 3
        assert searches._record(tid, sid)[2] == {ids[1]}
    return ids


def estimates(ids):
    return {ec.scene_id(ids[1]): dict(status="estimated", coverage=0, scene_rate=0),
            ec.scene_id(ids[2]): dict(status="estimated", coverage=75),
            ec.scene_id(ids[3]): dict(status="unknown", scene_rate=80)}


def main():
    with tempfile.TemporaryDirectory() as tmp:
        service = WorkbenchService(Path(tmp)/"state")
        try:
            service.basemaps.save_preferences({"source":"2k","opacity":1.0,"show_grid":True})
            task = service.store.create_task({"name":"未知项筛选"})
            tid = task["id"]
            # 区域覆盖阈值需有实际分析范围。不按区域找片，使用另存的任务边界做分析。
            service.store.update_task(tid, {
                "task": {"name": task["name"]}, "revision": task["revision"],
                "bounds": {"west": -.01, "east": .01, "south": -.01, "north": .01},
            })
            records = rows()
            records += [dict(records[0], identifier=f"M10150074{i}RE", resolution=i) for i in (1,2,3)]
            inline = search(service, tid, records)
            assert "storage" not in inline
            check_page(service, tid, inline)
            fixtures = [([dict(dataset=online_search.DATASETS[k][0], total_count=len(data), data=data)], "fixture")
                        for k, data in (("shadowcam", []), ("lroc_nac", records))]
            with patch.object(online_search, "fetch", side_effect=fixtures):
                page = service.searches.search(tid, {"source":"combined", "text":"M1015", "use_region":False})
            assert page["storage"] == "scenes"
            ids = check_page(service, tid, page)
            service.searches.select(tid, page["id"], dict(selected=True, ids=[ids[0], ids[3]]))
            selected = sorted([ids[0], ids[1], ids[3]])
            forbidden = AssertionError("不应核验、下载或运行生产")
            with (patch.object(ec, "read", return_value=estimates(ids)),
                  patch.object(service.effective, "request", side_effect=forbidden) as analyze,
                  patch.object(service.tiles, "tile", side_effect=forbidden) as tiles,
                  patch.object(service.transfers, "start", side_effect=forbidden) as downloads,
                  patch.object(service.production, "start", side_effect=forbidden) as production):
                run_window(service, dict(task=tid, sid=page["id"], selected=selected),
                           script_name="desktop_threshold_unknown.js")
                for guard in (analyze, tiles, downloads, production):
                    guard.assert_not_called()
            assert service.searches._record(tid, page["id"])[2] == set(ids)
            print("两种检索快照、未知指标去重、返回原筛选与单独勾选未知项通过")
        finally:
            service.downloads.close()


if __name__ == "__main__":
    main()
