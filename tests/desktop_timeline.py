"""跨来源记录桌面回归。只读取小型临时库，不创建实际运行。"""
import os
from pathlib import Path
import tempfile
from unittest.mock import patch

from desktop_archive import WorkbenchService, run_window
from test_timeline import broken_neighbors, sample


def main():
    import gi
    gi.require_version("Gtk","3.0")
    from gi.repository import Gtk
    size=Gtk.Window.set_default_size
    with (tempfile.TemporaryDirectory() as tmp,patch.dict(os.environ,HOME=tmp,WORKBENCH_RENDERER="software"),
          patch("urllib.request.urlopen",side_effect=AssertionError("offline")),
          patch.object(Gtk.Window,"set_default_size",lambda win,w,h:size(win,1024,720))):
        service=WorkbenchService(Path(tmp)/"state")
        service.basemaps.save_preferences({"source":"2k","opacity":1.0,"show_grid":True})
        fixture=sample(service)
        broken_neighbors(service,fixture)
        print(run_window(service,fixture,script_name="desktop_timeline.js",timeout=28))


if __name__=="__main__":
    main()
