"""WebKit 实算交互回归。在临时库构造小型正射 GeoTIFF，经真实 GDAL 镶嵌。"""

import os
import tempfile
from pathlib import Path

from desktop_archive import run_window
from test_production_rasters import prepare


def main(capture=None):
    prefix = os.environ.get("PLANETARY_TEST_GDAL_PREFIX")
    if not prefix:
        raise SystemExit("请指定 PLANETARY_TEST_GDAL_PREFIX 运行实算桌面验收")
    with tempfile.TemporaryDirectory() as temp:
        service, tid, _ = prepare(Path(temp), prefix)
        other = service.store.create_task({"name": "未启动处理的任务"})["id"]
        result = run_window(
            service, {"task": tid, "other": other}, capture, script_name="desktop_production.js"
        )
        print("WebKit 实算验收通过", result)


if __name__ == "__main__":
    main()
