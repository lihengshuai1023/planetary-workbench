"""850 × 650 离线 WebKit。空任务开始，确认研究区后只检查真实 GeoTIFF 方案。"""

import os
import shutil
import tempfile
from pathlib import Path
from unittest.mock import patch

from desktop_archive import run_window
from planetary_workbench import production_draft
from test_production_rasters import prepare


def main():
    import gi

    gi.require_version("Gtk", "3.0")
    from gi.repository import Gtk

    prefix = os.environ["PLANETARY_TEST_GDAL_PREFIX"]
    size = Gtk.Window.set_default_size
    with tempfile.TemporaryDirectory() as tmp, patch("urllib.request.urlopen", side_effect=AssertionError("offline")):
        root = Path(tmp)
        app, _, _ = prepare(root, prefix)
        app.basemaps.save_preferences(dict(source="2k", opacity=1.0, show_grid=True))
        task = app.store.create_task({"name": "首次导入影像"})["id"]
        terrain = app.store.create_task({"name": "已知高程"})["id"]
        ids = []
        app.catalog.import_path(terrain, str(root / "elevation.tif"), imported_ids=ids)
        app.catalog.inspect_raster(terrain, ids[0], prefix)
        app.catalog.select_all(terrain, True)
        empty = root / "空目录"
        empty.mkdir()
        folder = root / "影像 第一批"
        folder.mkdir()
        for name in ("left.tif", "right.tif"):
            shutil.copy2(root / name, folder / name)
        fixture = dict(task=task, terrain=terrain, empty=str(empty), source=str(folder))
        with (patch.object(Gtk.Window, "set_default_size", lambda w, x, y: size(w, 850, 650)),
              patch.object(app.production, "start", side_effect=AssertionError("禁止运行")) as start,
              patch.object(app.transfers, "start", side_effect=AssertionError("禁止下载")) as download):
            for stage in ("first", "reopen"):
                print(run_window(app, fixture | {"stage": stage}, script_name="desktop_local_handoff.js", timeout=35))
                saved = production_draft.load(app.store, task)
                assert not saved["invalid"] and saved["revision"] == 2
                assert saved["form"]["grid"]["image"] == "7.5"
                assert len(saved["form"]["order"]) == 2
            start.assert_not_called()
            download.assert_not_called()


if __name__ == "__main__":
    main()
