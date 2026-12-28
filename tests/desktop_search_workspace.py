"""离线检索工作区回归。用 --capture 或 WORKBENCH_SEARCH_CAPTURE 指定截图目录。"""
import argparse
import os
from pathlib import Path
import tempfile
from unittest.mock import patch

from desktop_appearance import snapshots
from desktop_archive import WorkbenchService, run_window
from desktop_effective import masks
from desktop_pair_selection import prepare
from planetary_workbench import coverage_grid as cg, effective_coverage as ec


def run(root, args):
    import gi
    gi.require_version("Gtk", "3.0")
    gi.require_version("WebKit2", "4.1")
    from gi.repository import Gtk

    if not Gtk.init_check()[0]:
        raise RuntimeError("需要桌面图形会话")
    service = WorkbenchService(root / "state")
    service.basemaps.save_preferences({"source": "2k", "opacity": 1.0, "show_grid": True})
    fixture = prepare(service, root / "本地影像")
    fixture["empty"] = service.store.create_task({"name":"空任务校验"})["id"]
    fixture["scenes"] = ["M016000000S", "M016000001S"]
    masks(service, fixture["task"], fixture["scenes"])
    # 第三景只查了四分之一，不能混进完整、未分析或确认为零的结果。
    import numpy as np
    import zlib
    grid = cg.Grid(service.store.get_task(fixture["task"])["region"])
    block = np.zeros((grid.h, grid.w), dtype=bool)
    block[:grid.h//2, :grid.w//2] = True
    checked = cg.pack(block) & grid.inside
    samples = zlib.compress(np.ones(checked.bit_count(), dtype="<f4").tobytes())
    ec.save(service.searches, fixture["task"], grid, "M016000002S", dict(status="partial"),
            checked, planes=dict(examined=checked, samples=samples))

    Gtk.Settings.get_default().set_property("gtk-application-prefer-dark-theme", args.dark)
    size = Gtk.Window.set_default_size
    capture, failed = snapshots(args.capture) if args.capture else (None, [])
    forbidden = AssertionError("应复用有效区缓存，禁止重新采样、下载或生产")
    with (
        patch.object(Gtk.Window, "set_default_size", lambda win, w, h: size(win, args.width, args.height)),
        patch("planetary_workbench.effective_coverage.analyze", side_effect=forbidden) as analyze,
        patch.object(service.tiles, "tile", side_effect=forbidden) as tiles,
        patch.object(service.transfers, "start", side_effect=forbidden) as transfers,
        patch.object(service.production, "start", side_effect=forbidden) as production,
    ):
        result = run_window(service, fixture, capture, script_name="desktop_search_workspace.js")
        for action in (analyze, tiles, transfers, production):
            action.assert_not_called()
        job = service.effective.status(fixture["task"], result["search"])
        assert not job["running"] and job["total"] == job["cached"] == job["known"] == 2, job
    assert not failed, failed
    print("WebKit 在线检索工作区回归通过", result)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture", type=Path, default=os.environ.get("WORKBENCH_SEARCH_CAPTURE"))
    parser.add_argument("--width", type=int, default=1440)
    parser.add_argument("--height", type=int, default=900)
    parser.add_argument("--dark", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="workbench-search-") as folder:
        with patch.dict(os.environ, HOME=folder, WORKBENCH_RENDERER="software", ISISDATA=""):
            run(Path(folder), args)
