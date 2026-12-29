"""Exercise the real update dialog against a small offline signed release."""
import os
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from desktop_archive import WorkbenchService, run_window
from desktop_appearance import snapshots
from test_software_updates import SoftwareUpdates


def main():
    import gi
    gi.require_version("Gtk","3.0")
    gi.require_version("WebKit2","4.1")
    from gi.repository import Gtk
    if not Gtk.init_check()[0]:
        raise RuntimeError("需要图形会话")
    case = SoftwareUpdates()
    try:
        case.setUp()
        def slow_first_range(url, interval=None):
            if interval and not case.calls:
                deadline = time.monotonic()+7
                while not case.manager.status().get("pausing") and time.monotonic()<deadline:
                    time.sleep(.04)
            return case.request(url, interval)
        case.mock.side_effect = slow_first_range
        cap, errors = snapshots(Path(sys.argv[1])) if len(sys.argv)>1 else (None, [])
        service = WorkbenchService(case.base/"workbench")
        service.basemaps.save_preferences({"source":"2k", "opacity":1.0, "show_grid":True})
        try:
            with patch("planetary_workbench.server.UpdateManager",return_value=case.manager):
                result = run_window(service, {}, cap, script_name="desktop_updates.js", timeout=40)
            assert not errors and not case.manager.status()["auto"]
            assert not case.manager.status()["pending"]
            print("WebKit 更新提示、跳过、手动检查、暂停续传和取消切换通过", result)
        finally:
            service.downloads.close()
    finally:
        case.doCleanups()


if __name__=="__main__":
    with TemporaryDirectory() as home, patch.dict(os.environ, HOME=home, WORKBENCH_RENDERER="software"):
        main()
