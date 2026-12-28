"""从空任务库开始的离线 WebKit 回归。检索使用归档样本，禁止下载和处理。"""

import os
import tempfile
from pathlib import Path
from unittest.mock import patch

from desktop_archive import WorkbenchService, run_window


def main():
    import gi
    gi.require_version("Gtk", "3.0")
    from gi.repository import Gtk

    size = Gtk.Window.set_default_size
    with (tempfile.TemporaryDirectory() as tmp,
          patch.dict(os.environ, HOME=tmp, PROJ_NETWORK="OFF"),
          patch("urllib.request.urlopen", side_effect=AssertionError("offline"))):
        service = WorkbenchService(Path(tmp) / "state")
        service.basemaps.save_preferences(dict(source="2k", opacity=1.0, show_grid=True))
        try:
            with (patch.object(Gtk.Window, "set_default_size", lambda w, x, y: size(w, 850, 650)),
                  patch.object(Gtk.MessageDialog, "run", return_value=Gtk.ResponseType.YES),
                  patch.object(service.production, "start", side_effect=AssertionError("禁止运行")) as production,
                  patch.object(service.transfers, "start", side_effect=AssertionError("禁止下载")) as transfers):
                result = run_window(service, {}, script_name="desktop_first_use.js", timeout=40)
                production.assert_not_called()
                transfers.assert_not_called()
                task = service.store.get_task(result["task"])
                assert task["goal"] == "stereo_dem" and task["revision"] == 3
                assert task["region"]["kind"] == "polygon"
                print(result)
        finally:
            service.downloads.close()


if __name__ == "__main__":
    main()
