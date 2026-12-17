"""临时任务库中的真实 OpenLayers 编辑、视图切换与保存回归。"""
from pathlib import Path
import tempfile

from desktop_archive import WorkbenchService, run_window


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        service = WorkbenchService(Path(folder))
        service.basemaps.save_preferences({"source":"2k","opacity":1.0,"show_grid":True})
        first = service.store.create_task({"name":"跨缝区域"})
        second = service.store.create_task({"name":"环极区域"})
        result = run_window(service, {"task":first["id"],"other":second["id"]}, script_name="desktop_meridian.js")
        print("WebKit 跨缝与环极区域通过", result)
