"""Offline, two tiny groups. No production, no external requests."""
import os
from pathlib import Path
import tempfile
from unittest.mock import patch

from desktop_archive import run_window,WorkbenchService


def main():
    with tempfile.TemporaryDirectory() as tmp,patch.dict(os.environ,HOME=tmp,WORKBENCH_RENDERER="software"):
        svc=WorkbenchService(Path(tmp)/"state")
        svc.basemaps.save_preferences({"source":"2k","opacity":1.0,"show_grid":True})
        task=svc.store.create_task({"name":"离线分组测试","goal":"stereo_dem"})["id"]
        with (patch.object(svc.production,"start",side_effect=AssertionError("禁止生产")) as run,
              patch.object(svc.transfers,"start",side_effect=AssertionError("禁止下载")) as fetch,
              patch.object(svc.tiles,"tile",side_effect=AssertionError("禁止地图瓦片")) as tiles):
            print(run_window(svc,dict(task=task),script_name="desktop_group_review.js",timeout=30))
            run.assert_not_called()
            fetch.assert_not_called()
            tiles.assert_not_called()


if __name__=="__main__":
    main()
