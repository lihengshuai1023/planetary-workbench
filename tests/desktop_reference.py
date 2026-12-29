"""离线 WebKit 专用参考 DEM 回归。例：--dark --capture /tmp/pwb-ref-check。"""
import argparse
import os
from pathlib import Path
import struct
import tempfile
from unittest.mock import patch

from desktop_appearance import snapshots
from desktop_archive import WorkbenchService, run_window
from test_lola_catalog import label
from test_transfers import Body
from planetary_workbench import lola_catalog, lola_download
from planetary_workbench.production_grid import polar_projection


def prepare(service, root):
    from osgeo import gdal

    gdal.UseExceptions()
    task = service.store.create_task({"name": "南极 · 参考地形", "goal": "reference_ortho"})
    tid = task["id"]
    service.store.update_task(tid, {
        "revision": task["revision"],
        "task": {key: task[key] for key in ("goal", "name", "notes")},
        "region": {"kind": "polar_rectangle", "pole": "south", "extent": [-1750, 1000, 1750, 3750]},
    })
    photo = root / "M108544428RE.IMG"
    photo.write_bytes(b"simulated camera file")
    service.catalog.import_path(tid, str(photo))
    row, = service.catalog.list(tid)
    service.catalog.select(tid, [row["id"]])
    local = root / "月球南极高程.tif"
    raster = gdal.GetDriverByName("GTiff").Create(str(local), 64, 64, 1, gdal.GDT_Float32)
    raster.SetGeoTransform([-5120, 160, 0, 5120, 0, -160])
    raster.SetProjection(polar_projection("south")[2])
    raster.GetRasterBand(1).SetUnitType("m")
    raster.GetRasterBand(1).Fill(24.5)
    raster = None
    free = service.store.create_task({"name": "无研究区 · 参考地形", "goal": "reference_ortho"})["id"]
    service.catalog.import_path(free, str(photo))
    other, = service.catalog.list(free)
    service.catalog.select(free, [other["id"]])
    return dict(task=tid, free=free, free_photo=other["id"], photo=row["id"], image=photo.name, imagePath=str(photo),
                local=str(local), localName=local.name,
                output=str(root / "模拟 LOLA 下载"), product="LDEM_80S_80M")


def fake_archive(url, **kwargs):
    for kind, base in lola_catalog.DIRECTORIES.items():
        if url == base:
            names = ["ldem_80s_20m", "ldem_80s_40m", "ldem_80s_80m"] if kind == "polar" else ["ldem_128", "ldem_16"]
            page = "".join(f'<a href="{name}.{ext}">{name}.{ext}</a>' for name in names for ext in ["img", "lbl"])
            return Body(url, page.encode())
    chosen = lola_catalog.DIRECTORIES["polar"] + "ldem_80s_80m."
    if url == chosen + "lbl":
        return Body(url, label(True, side=128, latitude=80, mpp=80))
    if url == chosen + "img":
        return Body(url, struct.pack("<h", -11) * 128 * 128)
    raise AssertionError("不应访问的模拟地址 " + url)


def run(root, args):
    import gi
    gi.require_version("Gtk", "3.0")
    gi.require_version("WebKit2", "4.1")
    from gi.repository import Gtk
    from osgeo import gdal

    if not Gtk.init_check()[0]:
        raise RuntimeError("需要桌面图形会话")
    service = WorkbenchService(root / "state")
    service.basemaps.save_preferences({"source": "2k", "opacity": 1.0, "show_grid": True})
    fixture = prepare(service, root)
    Gtk.Settings.get_default().set_property("gtk-application-prefer-dark-theme", args.dark)
    size = Gtk.Window.set_default_size
    capture, failed = snapshots(args.capture) if args.capture else (None, [])
    forbidden = AssertionError("参考地形回归禁止下载瓦片或启动科学处理")
    with (
        patch.object(Gtk.Window, "set_default_size", lambda win, w, h: size(win, args.width, args.height)),
        patch.object(lola_catalog, "POLAR", ((80, 128 * 80, (20, 40, 80)),)),
        patch.object(lola_catalog, "request", side_effect=fake_archive),
        patch.object(lola_download, "request", side_effect=fake_archive) as transfer,
        patch.object(service.tiles, "tile", side_effect=forbidden) as tiles,
        patch.object(service.production, "start", side_effect=forbidden) as production,
    ):
        try:
            result = run_window(service, fixture, capture, script_name="desktop_reference.js")
        finally:
            service.lola.close()
        tiles.assert_not_called()
        production.assert_not_called()
        transfer.assert_called_once()
    assert not failed, failed
    expected = Path(fixture["output"]) / (fixture["product"] + ".tif")
    binding = service.store.get_task(fixture["task"])["reference_dem"]
    assert service.catalog.detail(fixture["task"], binding["product_id"])["path"] == str(expected)
    free = service.store.get_task(fixture["free"])
    assert free["region"] is None
    assert service.catalog.detail(fixture["free"], free["reference_dem"]["product_id"])["path"] == fixture["local"]
    assert Path(fixture["local"]).exists()
    raster = gdal.Open(str(expected))
    assert struct.unpack("f", raster.ReadRaster(0, 0, 1, 1))[0] == -5.5
    print("WebKit 离线本地参考地形与 LOLA 查询、模拟下载、转换、绑定回归通过", result)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture", type=Path)
    parser.add_argument("--width", type=int, default=1320)
    parser.add_argument("--height", type=int, default=900)
    parser.add_argument("--dark", action="store_true")
    with tempfile.TemporaryDirectory(prefix="workbench-reference-") as folder:
        with patch.dict(os.environ, HOME=folder, WORKBENCH_RENDERER="software", ISISDATA=""):
            run(Path(folder), parser.parse_args())
