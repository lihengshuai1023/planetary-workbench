"""WebKit 实算交互回归。在临时库构造小型正射 GeoTIFF，经真实 GDAL 镶嵌。"""

import os
import tempfile
from pathlib import Path

from desktop_archive import run_window
from test_production_rasters import prepare, wait_for


def main(capture=None):
    prefix = os.environ.get("PLANETARY_TEST_GDAL_PREFIX")
    if not prefix:
        raise SystemExit("请指定 PLANETARY_TEST_GDAL_PREFIX 运行实算桌面验收")
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        service, tid, ids = prepare(root, prefix)
        alias = root / "extra_link.tif"
        alias.hardlink_to(root / "left.tif")
        opts = dict(mode="mosaic", image_ids=ids, resolution_m=30, confirm_ortho=True)
        jobs = service.production
        plan = jobs.plan(tid, opts)
        prior = jobs.start(tid, dict(options=opts, hash=plan["hash"]))["id"]
        done = wait_for(jobs, tid, prior, timeout=25)
        assert done["status"] == "succeeded", done["error"]
        alias.unlink()
        assert jobs.detail(tid, prior)["recheck_count"] == 1
        other = service.store.create_task({"name": "未启动处理的任务"})["id"]
        result = run_window(
            service, {"task": tid, "other": other, "prior": prior}, capture, script_name="desktop_production.js"
        )
        checked = jobs.detail(tid, prior)
        assert checked["attempt"] == 2 and not checked["invalid_steps"]
        assert checked["completed"] == done["completed"]
        print("WebKit 实算验收通过", result)


if __name__ == "__main__":
    main()
