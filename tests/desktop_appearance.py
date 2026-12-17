"""离线 WebKit 界面检查。例：.venv/bin/python -B tests/desktop_appearance.py --dark --width 850 --height 650 --capture /tmp/ui"""
import argparse
import ctypes
import json
import os
from pathlib import Path
import tempfile
from unittest.mock import patch


def snapshots(directory):
    """由 WebKit 截取本窗口可见内容。系统未必安装 python3-gi-cairo。"""
    from gi.repository import WebKit2

    directory.mkdir(parents=True, exist_ok=True)
    ptr = ctypes.c_void_p
    pointer = ctypes.PYFUNCTYPE(ptr, ctypes.py_object, ctypes.c_char_p)(
        ("PyCapsule_GetPointer", ctypes.pythonapi))
    finish = ctypes.CDLL("libwebkit2gtk-4.1.so.0").webkit_web_view_get_snapshot_finish
    finish.argtypes = (ptr, ptr, ptr)
    finish.restype = ptr
    cairo = ctypes.CDLL("libcairo.so.2")
    cairo.cairo_surface_write_to_png.argtypes = (ptr, ctypes.c_char_p)
    cairo.cairo_surface_destroy.argtypes = (ptr,)
    cairo.cairo_surface_destroy.restype = None
    failed = []

    def capture(view, name, done):
        dest = directory / (name + ".png")

        def complete(web, result, _):
            surface = finish(pointer(web.__gpointer__, None), pointer(result.__gpointer__, None), None)
            try:
                if not surface or cairo.cairo_surface_write_to_png(surface, os.fsencode(dest)):
                    failed.append(name)
            finally:
                if surface:
                    cairo.cairo_surface_destroy(surface)
                done()

        view.get_snapshot(WebKit2.SnapshotRegion.VISIBLE, WebKit2.SnapshotOptions.NONE, None, complete, None)

    return capture, failed


def mock_observations(fixtures):
    """构造少量不同覆盖率的 NAC 观测，供检索列表、勾选和地图联动使用。"""
    from shapely.geometry import Polygon

    response = json.loads((fixtures / "ser_lroc.json").read_text())
    row = response[0]["data"][0]
    rows = []
    for i in range(9):
        lon = -24 + 2 * i
        footprint = Polygon([(lon, 24+i), (lon+2, 24+i), (lon+6, 48+i), (lon+4, 48+i)])
        key = f"M1000000{i:02d}RC"
        day = f"2010-01-{i+1:02d}"
        rows.append(dict(row, identifier=key, pgg_search=footprint.wkb_hex, url=row["url"].rsplit("/", 1)[0]+"/"+key,
                         start_time=day+" 23:16:45.646+00", stop_time=day+" 23:17:19.472+00", resolution=f"{0.89+i/100:.2f}",
                         incidence_angle=77+i, emission_angle=1+i/10, image_lines=53160+104*i))
    response[0].update(data=rows, total_count=len(rows))
    return response


def run(root, args):
    import gi
    gi.require_version("Gtk", "3.0")
    gi.require_version("WebKit2", "4.1")
    from gi.repository import Gtk, WebKit2
    from desktop_archive import FIXTURES, WorkbenchService, run_window
    from planetary_workbench import yolo_crater

    if not Gtk.init_check()[0]:
        raise RuntimeError("需要桌面图形会话")
    service = WorkbenchService(root / "state")
    service.basemaps.save_preferences({"source":"2k", "opacity":1.0, "show_grid":True})
    for name, goal in (("哥白尼环形山", "catalog"), ("静海着陆区", "dom"), ("南极永久阴影区", "reference_ortho")):
        service.store.create_task({"name":name, "goal":goal})
    task = service.store.create_task({"name":"雨海盆地", "goal":"stereo_dem"})
    service.store.update_task(task["id"], {"revision":task["revision"],
        "task":{k:task[k] for k in ("goal", "name", "notes")},
        "bounds":{"west":-28, "east":-5, "south":24, "north":43}})
    service.dependencies.report = lambda:dict(selected_prefix=None, storage={"warning":""}, tools=[],
                                              auxiliary=[{"name":"ISISDATA", "path":None}])
    # 提供可编辑的参数定义，不接入本机模型，不允许调用处理程序。
    detector = dict(yolo_crater.detail(), runnable=True, reason="")
    forbidden = AssertionError("离线界面测试不能获取瓦片或启动处理作业")
    Gtk.Settings.get_default().set_property("gtk-application-prefer-dark-theme", args.dark)
    size, add = Gtk.Window.set_default_size, Gtk.Window.add

    def add_view(window, child):
        if isinstance(child, WebKit2.WebView):
            child.get_settings().set_zoom_text_only(True)
            child.set_zoom_level(args.zoom)
        add(window, child)

    capture, failed = snapshots(args.capture) if args.capture else (None, [])
    with (
        patch.object(Gtk.Window, "set_default_size", lambda self,w,h:size(self,args.width,args.height)),
        patch.object(Gtk.Window, "add", add_view),
        patch.object(yolo_crater, "detail", return_value=detector),
        patch.object(service.commands, "start", side_effect=forbidden) as commands,
        patch.object(service.production, "start", side_effect=forbidden) as production,
        patch.object(service.control, "start", side_effect=forbidden) as control,
        patch.object(service.tiles, "tile", side_effect=forbidden) as tiles,
    ):
        result = run_window(service, {"task":task["id"], "dark":args.dark}, capture, response=mock_observations(FIXTURES),
                            script_name="desktop_appearance.js")
        for job in (tiles, commands, production, control):
            job.assert_not_called()
    if failed:
        raise RuntimeError("截图失败 " + str(failed))
    print("WebKit 离线界面通过", result)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture", type=Path)
    parser.add_argument("--width", type=int, default=1440)
    parser.add_argument("--height", type=int, default=900)
    parser.add_argument("--dark", action="store_true")
    parser.add_argument("--zoom", type=float, default=1.0, help="仅缩放文字")
    with tempfile.TemporaryDirectory(prefix="workbench-appearance-") as folder:
        with patch.dict(os.environ, HOME=folder, WORKBENCH_RENDERER="software", ISISDATA=""):
            run(Path(folder), parser.parse_args())
