"""临时任务中的四个小文件。只检查 GDAL 头部，不启动生产。"""

import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

from desktop_archive import run_window
from planetary_workbench.domain import ValidationError
from planetary_workbench.service import WorkbenchService
from test_production_rasters import run_gdal


def main():
    gdal_prefix = os.environ.get("PLANETARY_TEST_GDAL_PREFIX") or sys.prefix
    with tempfile.TemporaryDirectory() as temp, patch("urllib.request.urlopen", side_effect=AssertionError("offline")):
        root = Path(temp)
        service = WorkbenchService(root / "state")
        service.dependencies.configure({"prefix": gdal_prefix, "isisdata": None})
        service.basemaps.save_preferences({"source": "2k", "opacity": 1.0, "show_grid": True})
        task = service.store.create_task({"name": "模拟镶嵌检查"})["id"]
        ids = []
        for name in ("1-bad", "2-good", "3-tool", "4-unchecked"):
            path = root / (name + ".tif")
            if name == "1-bad":
                path.write_bytes(b"invalid TIFF header")
            else:
                run_gdal(root, gdal_prefix, """
import sys
from osgeo import gdal
gdal.UseExceptions()
ds = gdal.GetDriverByName("GTiff").Create(sys.argv[1], 3, 2, 1, gdal.GDT_Byte)
ds = None
""", path)
            service.catalog.import_path(task, str(path), imported_ids=ids)
        service.catalog.select_all(task, True)
        # 载入后才发现的错误应保留原位置。已知异常的自动跳过见 desktop_production_inputs。
        for key, prefix in zip(ids[1:], (gdal_prefix, None)):
            try:
                service.catalog.inspect_raster(task, key, prefix)
            except ValidationError:
                assert key == ids[2]
        fixture = {"task": task, "bad": ids[0], "tool": ids[2]}
        run_window(service, fixture, script_name="desktop_production_readability.js", timeout=15)
        assert all(i["selected"] for i in service.catalog.references(task))
        assert not service.production.list(task)["items"]
        print("WebKit 栅格检查状态与确认移除通过")


if __name__ == "__main__":
    main()
