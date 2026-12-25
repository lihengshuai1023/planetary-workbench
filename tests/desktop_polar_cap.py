"""全经度南极研究区与跨接缝 ShadowCam 足迹。仅使用离线夹具和临时任务。"""

import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from desktop_archive import FIXTURES, WorkbenchService, online_search, run_window
from planetary_workbench import search_spatial


def main():
    from shapely.geometry import Polygon

    response = json.loads((FIXTURES / "ser_shadowcam.json").read_text())
    # 在经纬平面中看似自交，实际是跨过 ±180° 的南极窄条带。
    strip = Polygon([(-176.93, -84.95), (-175.72, -84.96), (174.94, -87.96), (172.11, -87.93)])
    response[0]["data"][0]["pgg_search"] = strip.wkb_hex
    with tempfile.TemporaryDirectory() as folder:
        service = WorkbenchService(Path(folder))
        service.basemaps.save_preferences({"source": "2k", "opacity": 1.0, "show_grid": True})
        task = service.store.create_task({"name": "南极全经度足迹"})
        service.store.update_task(task["id"], {
            "revision": task["revision"],
            "task": {key: task[key] for key in ("name", "goal", "notes")},
            "region": {"kind": "rectangle", "bounds": {"west": -180, "east": 180, "south": -90, "north": -80}},
        })
        # 模拟升级前已保存的未检查结果，先复用旧记录，再新建一次检索。
        review = search_spatial.review
        with patch.object(online_search.search_window, "needs_local", return_value=False), \
                patch.object(online_search, "fetch", return_value=(response, "fixture")), \
                patch.object(search_spatial, "review", side_effect=lambda items, _: review(items, None)):
            service.searches.search(task["id"], {"source": "shadowcam"})
        new = dict(response[0]["data"][0], identifier="M200000001SE",
                   pgg_search=Polygon([(12,-81),(13,-81),(13,-82),(12,-82)]).wkb_hex)
        more = [dict(response[0], data=response[0]["data"]+[new], total_count=2)]
        replies = iter([(response, "repeat"), (more, "supplement")])
        result = run_window(service, {"task": task["id"]}, script_name="desktop_polar_cap.js",
                            response=lambda url: next(replies))
        print("WebKit 南极全经度足迹通过", result)


if __name__ == "__main__":
    main()
