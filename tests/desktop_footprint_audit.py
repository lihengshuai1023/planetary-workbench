"""临时库和七条离线目录记录验证旧版核验及新检索。"""

import json
import os
from pathlib import Path
import tempfile
from unittest.mock import patch

from desktop_archive import FIXTURES, WorkbenchService, online_search, run_window
from planetary_workbench import footprint_audit, footprint_labels


def run(root):
    from shapely.geometry import Polygon

    service = WorkbenchService(root / "state")
    service.basemaps.save_preferences({"source": "2k", "opacity": 1.0, "show_grid": False})
    task = service.store.create_task({"name": "足迹核验与外接范围"})
    bounds = dict(west=10, east=14, south=-88, north=-87)
    service.store.update_task(task["id"], {
        "revision": task["revision"],
        "task": {key: task[key] for key in ("name", "goal", "notes")},
        "region": {"kind": "rectangle", "bounds": bounds},
    })
    response = json.loads((FIXTURES / "ser_shadowcam.json").read_text())
    sample = response[0]["data"][0]
    corners = [(11, -87.2), (13, -87.2), (13, -87.8), (11, -87.8)]
    valid = Polygon(corners).wkb_hex
    crossed = Polygon([corners[i] for i in (0, 2, 1, 3)]).wkb_hex
    rows = []
    for i, target in enumerate("MMMMCES"):
        scene = f"{target}01304998{i}S"
        rows.append(dict(sample, identifier=scene+"E", image_name=scene,
                         center_latitude="-87.5", center_longitude="70" if i == 2 else "12",
                         pgg_search={1: crossed, 2: crossed, 3: None}.get(i, valid)))
    response[0].update(data=rows, total_count=len(rows))

    def fetch(url):
        if rows[3]["identifier"] in url:
            return [dict(response[0], data=[dict(rows[3], pgg_search=valid)], total_count=1)], "single"
        return response, "fixture"

    forbidden = AssertionError("核验不得下载影像、联网或启动生产")
    with (
        patch.object(footprint_labels, "lookup", return_value=dict(bounds=bounds, version="1.0")),
        patch.object(service.tiles, "tile", side_effect=forbidden) as tiles,
        patch.object(service.transfers, "start", side_effect=forbidden) as transfers,
        patch.object(service.production, "start", side_effect=forbidden) as production,
    ):
        # 模拟未实施核验时的历史检索。复核和新查询走真实核验逻辑。
        with (
            patch.object(online_search, "fetch", side_effect=fetch),
            patch.object(footprint_audit.Audit, "apply", side_effect=lambda groups: groups),
            patch.object(footprint_audit.Audit, "finish", return_value=None),
        ):
            service.searches.search(task["id"], {"source": "shadowcam"})
        result = run_window(service, {"task": task["id"]}, script_name="desktop_footprint_audit.js",
                            response=fetch, timeout=20)
        for action in (tiles, transfers, production):
            action.assert_not_called()
    print("WebKit 足迹核验通过", result)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="workbench-audit-") as folder:
        with patch.dict(os.environ, HOME=folder, WORKBENCH_RENDERER="software", ISISDATA=""):
            run(Path(folder))
