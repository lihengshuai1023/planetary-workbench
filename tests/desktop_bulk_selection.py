"""WebKit integration with offline fixtures for multi-page lists and reversible kernel cleanup."""
from pathlib import Path
import argparse
import tempfile
from unittest.mock import patch

from desktop_appearance import snapshots
from desktop_archive import WorkbenchService, run_window
from desktop_pair_selection import prepare
from test_data_inventory import write


def run(root, args):
    import gi
    gi.require_version("Gtk", "3.0")
    gi.require_version("WebKit2", "4.1")
    from gi.repository import Gtk

    service = WorkbenchService(root / "state")
    service.basemaps.save_preferences({"source":"2k","opacity":1.0,"show_grid":True})
    local = root / "本地影像"
    fixture = prepare(service, local)
    for i in range(111):
        write(local / f"M{110000000+i}RE.IMG", b"image")
    service.catalog.import_path(fixture["task"], str(local))
    data = root / "ISIS_DATA"
    planet = write(data / "base/kernels/spk/de405.bsp", b"DAF/SPK" + bytes(1200))
    kernel = write(data / "kplo/kernels/ck/kplo_sc_20230101_20230201_v03.bc", b"DAF/CK"+bytes(2048))
    blocked = write(data / "lro/kernels/spk/lrorg_2023001_2023006_v01.bsp", b"DAF/SPK"+bytes(2048))
    holder = service.store.create_task({"name":"暂停的摄影测量任务"})
    paused = root / "state/production" / holder["id"] / ("a"*32)
    write(paused / "snapshot.json", {"environment":{"isisdata":str(data),"auxiliary":{"lro/kernels/spk":{}}}})
    write(paused / "state.json", {"status":"paused","completed":[]})
    for i in range(512):
        write(data / "kplo/calibration" / f"calibration-{i:03d}.csv", b"1,2")
    write(root / "state/dependencies/profile.json", {"isisdata":str(data)})
    size = Gtk.Window.set_default_size
    Gtk.Settings.get_default().set_property("gtk-application-prefer-dark-theme",args.dark)
    capture, failed = snapshots(args.capture) if args.capture else (None, [])
    forbidden = AssertionError("禁止下载或启动处理")
    with (
        patch.object(Gtk.Window,"set_default_size",lambda win,w,h: size(win,args.width,args.height)),
        patch.object(service.tiles,"tile",side_effect=forbidden),
        patch.object(service.production,"start",side_effect=forbidden),
        patch.object(service.transfers,"start",side_effect=forbidden)
    ):
        result = run_window(service,fixture,capture,script_name="desktop_bulk_selection.js")
    assert not failed, failed
    assert kernel.exists() and planet.exists() and blocked.exists()
    assert service.catalog.page(fixture["task"])["selected"]==0
    assert service.inventory.page(cleanup="locked")["matched"]==0
    print("跨页全选、组合条件与回收站交互通过",result)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture", type=Path)
    parser.add_argument("--width",type=int,default=1320)
    parser.add_argument("--height",type=int,default=900)
    parser.add_argument("--dark",action="store_true")
    with tempfile.TemporaryDirectory(prefix="workbench-bulk-") as folder:
        run(Path(folder),parser.parse_args())
