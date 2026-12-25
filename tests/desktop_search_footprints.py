"""临时库中回归 WebKit 在线勾选足迹。501 幅合成轮廓，不请求外部服务或影像。"""
import json
import os
from pathlib import Path
import tempfile
from unittest.mock import patch

from desktop_archive import FIXTURES, WorkbenchService, run_window
from planetary_workbench import search_footprints
from planetary_workbench.polar_rectangle import lonlat


def prepare(service):
    from shapely.geometry import Polygon

    task = service.store.create_task({"name": "足迹分批加载 · 南极"})
    service.store.update_task(task["id"], {
        "revision": task["revision"],
        "task": {k: task[k] for k in ("goal", "name", "notes")},
        "region": {"kind": "polar_rectangle", "pole": "south",
                   "extent": [-23500, 65000, 23500, 85000]},
    })
    response = json.loads((FIXTURES / "ser_shadowcam.json").read_text())
    sample = response[0]["data"][0]
    rows = []
    # 第一批集中在西侧，第二批仅一景且在东侧，读图可直接发现遗漏。
    for i in range(501):
        x = -17000 + i % 17 * 100 if i < 500 else 16000
        ring = [(x + u, 75000 + v) for u, v in
                [(-1800, -4500), (1800, -4500), (1800, 4500), (-1800, 4500)]]
        shape = Polygon([lonlat(u, v, "south") for u, v in ring])
        rows.append(dict(sample, identifier=f"M{17000000 + i:09d}SE", pgg_search=shape.wkb_hex))
    response[0].update(data=rows, total_count=len(rows))
    with patch("planetary_workbench.online_search.fetch", return_value=(response, "fixture")):
        service.searches.search(task["id"], {"source": "shadowcam", "use_region": True})
    return {"task": task["id"], "last": rows[-1]["identifier"][:-1]}


def run(root):
    import gi
    gi.require_version("Gtk", "3.0")
    gi.require_version("WebKit2", "4.1")
    from gi.repository import Gtk

    if not Gtk.init_check()[0]:
        raise RuntimeError("需要桌面图形会话")
    service = WorkbenchService(root / "state")
    service.basemaps.save_preferences({"source": "2k", "opacity": 1.0, "show_grid": False})
    fixture = prepare(service)
    forbidden = AssertionError("离线测试不允许请求在线瓦片、下载或生产")
    with (
        patch.object(search_footprints, "page", wraps=search_footprints.page) as pages,
        patch.object(service.tiles, "tile", side_effect=forbidden) as tiles,
        patch.object(service.transfers, "start", side_effect=forbidden) as transfers,
        patch.object(service.production, "start", side_effect=forbidden) as production,
    ):
        result = run_window(service, fixture, script_name="desktop_search_footprints.js", timeout=35)
        for action in (tiles, transfers, production):
            action.assert_not_called()
        offsets = [call.args[3] for call in pages.call_args_list]
        assert offsets == [0, 500, 0], offsets  # 跨页沿用缓存，取消末景后才重读
    print("WebKit 分批足迹、定位及缩放回归通过", result)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="workbench-footprints-") as folder:
        with patch.dict(os.environ, HOME=folder, WORKBENCH_RENDERER="software", ISISDATA=""):
            run(Path(folder))
