"""离线像对勾选与地图回归。可加 --dark --width 900 --height 650 --capture /tmp/pair-ui。"""
import argparse
import json
import os
from pathlib import Path
import tempfile
from unittest.mock import patch

from desktop_appearance import snapshots
from desktop_archive import FIXTURES, WorkbenchService, run_window
from planetary_workbench.domain import MOON_CRS
from planetary_workbench.polar_rectangle import lonlat


def prepare(service, local):
    """前三景在南极研究区内两两重叠，另有 48 景在区外，末景须翻页勾选。"""
    from shapely.geometry import Polygon, mapping

    task = service.store.create_task({"name": "南极 · 立体像对", "goal": "stereo_dem"})
    service.store.update_task(task["id"], {
        "revision": task["revision"],
        "task": {k: task[k] for k in ("goal", "name", "notes")},
        "region": {"kind": "polar_rectangle", "pole": "south",
                   "extent": [-14500, 64000, 14500, 94000]},
    })
    response = json.loads((FIXTURES / "ser_shadowcam.json").read_text())
    base = response[0]["data"][0]
    rows = []
    local.mkdir()
    for i in range(51):
        x = 2500 * (i - 1) if i < 3 else 45000
        tilt = 4500 * (i - 1) if i < 3 else 0
        corners = [(x + a + b * tilt, 79000 + b * 22000)
                   for a, b in [(-9000, -1), (9000, -1), (9000, 1), (-9000, 1)]]
        footprint = Polygon([lonlat(u, v, "south") for u, v in corners])
        day = f"2023-02-{i % 28 + 1:02d}"
        rows.append(dict(base, identifier=f"M{16000000 + i:09d}SE", dqi_under_saturated="f",
                         start_time=day + "T01:00:00Z", stop_time=day + "T01:01:00Z",
                         sub_spacecraft_longitude=(i % 3 - 1) * 30,
                         pgg_search=footprint.wkb_hex))
        if i < 3:
            image = local / (rows[-1]["identifier"] + ".cub")
            image.write_bytes(b"offline fixture")
            # 前两景有本地足迹，第三景通过同任务已保存的检索补充。
            if i < 2:
                meta = dict(product_id=image.stem, coordinate_system=MOON_CRS, footprint=mapping(footprint))
                Path(str(image) + ".meta.json").write_text(json.dumps(meta))
    response[0].update(data=rows, total_count=len(rows))
    with patch("planetary_workbench.online_search.fetch", return_value=(response, "fixture")):
        # 区外备选景仍在外扩检索范围内，核心区的相交和覆盖率保持不变。
        service.searches.search(task["id"], {"source": "shadowcam", "use_region": True, "rim_m": 50000})
    return {"task": task["id"], "other": rows[-1]["identifier"][:-1],
            "local": str(local), "first": rows[0]["identifier"]}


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
    from planetary_workbench import effective_coverage as ec
    grid = ec.active_grid(service.searches,fixture["task"],service.store.get_task(fixture["task"])["region"])
    with service.searches.connection() as db:
        sid = db.execute("SELECT id FROM searches").fetchone()[0]
    for item in service.searches.page(fixture["task"],sid)["items"][:3]:
        bits = grid.footprint(item["footprint"])
        ec.save(service.searches,fixture["task"],grid,ec.scene_id(item["id"]),
                dict(status="estimated",source="离线样例"),bits,planes=dict(texture=bits))
    Gtk.Settings.get_default().set_property("gtk-application-prefer-dark-theme", args.dark)
    size = Gtk.Window.set_default_size
    capture, failed = snapshots(args.capture) if args.capture else (None, [])
    forbidden = AssertionError("离线像对回归禁止下载瓦片或启动影像处理")
    links = (FIXTURES / "file_links_shadowcam.html").read_bytes()

    def product_page(url, canonical):
        # 三景各自使用对应编号的离线产品页，保留实际的文件选择、去重和清单保存流程。
        scene = canonical.rsplit("/", 1)[-1]
        return canonical, links.replace(b"M013049982S", scene.encode())

    def analyze(grid,row,*args):
        bits=grid.footprint(row["footprint"])
        return dict(status="estimated",source="离线核验",coverage=grid.percent(bits)),bits,None,dict(texture=bits,signal=bits)

    with (
        patch.object(ec,"analyze",side_effect=analyze) as verify,
        patch.object(Gtk.Window, "set_default_size", lambda win, w, h: size(win, args.width, args.height)),
        patch("planetary_workbench.download_manifest.read_product_page", side_effect=product_page),
        patch.object(service.tiles, "tile", side_effect=forbidden) as tiles,
        patch.object(service.production, "start", side_effect=forbidden) as production,
    ):
        result = run_window(service, fixture, capture, script_name="desktop_pair_selection.js",
                            checkpoint="pair-target-recomputed")
        assert verify.call_count==3,verify.call_count
        tiles.assert_not_called()
        production.assert_not_called()
    if failed:
        raise RuntimeError("截图失败 " + str(failed))
    print("WebKit 离线像对勾选与地图回归通过", result)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture", type=Path)
    parser.add_argument("--width", type=int, default=1440)
    parser.add_argument("--height", type=int, default=900)
    parser.add_argument("--dark", action="store_true")
    with tempfile.TemporaryDirectory(prefix="workbench-pairs-") as folder:
        with patch.dict(os.environ, HOME=folder, WORKBENCH_RENDERER="software", ISISDATA=""):
            run(Path(folder), parser.parse_args())
