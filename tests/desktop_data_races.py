"""用临时工作台验证索引、清理和连续导入在慢响应下的一致性。"""
import argparse
from pathlib import Path
from unittest.mock import patch

from desktop_appearance import snapshots
from desktop_archive import WorkbenchService, run_window
from test_data_cleanup import DataCleanupTests
from test_data_inventory import write
from test_production import shadow


def main(args):
    import gi

    gi.require_version("Gtk", "3.0")
    gi.require_version("WebKit2", "4.1")
    from gi.repository import Gtk
    if args.dark:
        Gtk.Settings.get_default().set_property("gtk-application-prefer-dark-theme", True)

    fixture = DataCleanupTests()
    fixture.setUp()
    try:
        root = fixture.root
        service = WorkbenchService(root)
        service.basemaps.save_preferences({"source": "2k", "opacity": 1.0, "show_grid": True})
        write(root / "dependencies/profile.json", {"isisdata": str(root / "isis-data")})
        first, second, empty = [service.store.create_task({"name": name})["id"]
                                for name in ("先前任务", "最后选择", "连续导入")]
        original = []
        for task, key in ((first, "M013142801SE"), (second, "M013142802SE")):
            image = shadow(root / (key + ".cub"), key)
            original.append(image)
            service.catalog.import_path(task, str(image))
        tile = fixture.tile(days=70)
        paths = [root / "第一批", root / "补导"]
        for i, folder in enumerate(paths):
            folder.mkdir()
            for j in range(2):
                key = "M0131429%02dSE" % (i * 2 + j)
                original.append(shadow(folder / (key + ".cub"), key))
        # 伴随元数据损坏，另外两景仍可登记。第一次提交后应留在原导入框。
        write(paths[0] / "异常.cub", b"sample")
        write(paths[0] / "异常.cub.meta.json", b"[]")
        capture, errors = snapshots(args.capture) if args.capture else (None, [])
        size = Gtk.Window.set_default_size
        data = dict(first=first, second=second, empty=empty, paths=list(map(str, paths)))
        with (patch.object(Gtk.Window, "set_default_size", lambda win, w, h: size(win, args.width, args.height)),
              patch.object(service.tiles, "tile", side_effect=AssertionError("禁止联网下载")),
              patch.object(service.production, "start", side_effect=AssertionError("禁止启动生产"))):
            result = run_window(service, data, capture, script_name="desktop_data_races.js")
        assert not errors, errors
        assert all(p.is_file() for p in original) and not tile.exists()
        assert service.catalog.page(empty)["total"] == 4
        assert service.inventory.page(cleanup="locked")["matched"] == 0
        print("索引、清理、切换任务与连续补导通过", result)
    finally:
        fixture.doCleanups()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--width", type=int, default=1024)
    parser.add_argument("--height", type=int, default=720)
    parser.add_argument("--dark", action="store_true")
    parser.add_argument("--capture", type=Path)
    main(parser.parse_args())
