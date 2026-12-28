"""隔离 WebKit 窗口复核待选文件、任务批次、本地选择与镶嵌草稿。"""
import json
import os
import tempfile
from pathlib import Path
from unittest.mock import patch

from desktop_archive import FIXTURES, RAW_NAME, fixture_request, run_window
from planetary_workbench import download_manifest, online_search, production_draft
from test_production_rasters import prepare


def downloads(service, task, root):
    # 两次离线检索，只有第二次选择影像及标签。批次直接写入终态，不启动下载进程。
    rows = json.loads((FIXTURES / "ser_shadowcam.json").read_text())
    with patch.object(online_search, "fetch", return_value=(rows, "fixture")):
        empty, full = [service.searches.search(task, {"use_region": False, "text": "M013049982"})
                       for _ in range(2)]
    sid, planner = full["id"], service.downloads
    with patch.object(download_manifest, "request", side_effect=fixture_request):
        catalog = planner.catalog(task, sid, full["items"][0]["id"])
    raw = next(f["id"] for f in catalog["files"] if f["filename"] == RAW_NAME)
    cart = planner.select(task, sid, dict(catalog_id=catalog["id"], file_ids=[raw], include_labels=True,
                                         expected_revision=planner.cart(task, sid)["revision"]))
    assert cart["file_count"] == 2
    manifest = planner.create(task, sid, dict(target_directory="", expected_revision=cart["revision"]))
    states = iter(["paused", "interrupted", "failed", "paused", "cancelled"])
    manager = service.transfers
    with patch.object(manager, "_spawn", side_effect=lambda key, lock: manager.store.finish(key, next(states))):
        for _ in range(5):
            manager.start(task, dict(search_id=sid, manifest_id=manifest["id"], target_directory=str(root / "out")))
    return {"empty": empty["id"], "full": sid}


def main():
    import gi
    gi.require_version("Gtk", "3.0")
    from gi.repository import Gtk

    size = Gtk.Window.set_default_size
    with tempfile.TemporaryDirectory() as folder, patch("urllib.request.urlopen", side_effect=AssertionError("offline")):
        root = Path(folder)
        service, task, ids = prepare(root, os.environ["PLANETARY_TEST_GDAL_PREFIX"])
        for name in ("elevation.tif", "wrong.tif"):
            service.catalog.import_path(task, str(root / name))
        service.basemaps.save_preferences(dict(source="2k", opacity=1.0, show_grid=True))
        fixture = dict(task=task, other=service.store.create_task({"name": "空任务"})["id"],
                       **downloads(service, task, root))
        with (patch.object(Gtk.Window, "set_default_size", lambda win, w, h: size(win, 1024, 720)),
              patch.object(service.production, "start", side_effect=AssertionError("禁止运行")),
              patch.object(service.transfers, "start", side_effect=AssertionError("禁止下载"))):
            for stage in ("write", "read"):
                print(run_window(service, fixture | {"stage": stage}, script_name="desktop_catalog_flow.js", timeout=28))
                saved = production_draft.load(service.store, task)
                assert not saved["invalid"] and saved["form"]["values"]["res"] == "7.5"
                assert [row[0] for row in saved["form"]["order"]] == ids[::-1]
        assert (root / "elevation.tif").is_file()
        assert not service.production.list(task)["items"]


if __name__ == "__main__":
    main()
