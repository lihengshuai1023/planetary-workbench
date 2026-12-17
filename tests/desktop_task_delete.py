"""离线任务回收站桌面回归。全部文件、工作台配置和数据库均在临时目录。"""

import argparse
import os
from pathlib import Path
import tempfile
from unittest.mock import patch

from desktop_appearance import snapshots
from desktop_archive import run_window
from planetary_workbench.task_files import TRASH
from test_data_cleanup import DataCleanupTests
from test_task_files import Files


def run(case, args):
    import gi

    gi.require_version("Gtk", "3.0")
    gi.require_version("WebKit2", "4.1")
    from gi.repository import Gtk

    if not Gtk.init_check()[0]:
        raise RuntimeError("需要桌面图形会话")
    service = case.service
    service.basemaps.save_preferences({"source": "2k", "opacity": 1.0, "show_grid": True})
    task = service.store.update_task(case.tid, {
        "revision": service.store.get_task(case.tid)["revision"],
        "task": {"name": "月球南极 · ShadowCam"}, "region": None,
    })
    case.download(labels=True)
    downloads = {case.output, case.output.with_suffix(".xml")}
    helper = DataCleanupTests()
    helper.root = case.state
    shared, spice = helper.kernel(), helper.kplo_kernel()
    assert service.inventory.record_use([spice, shared], case.tid)
    assert service.inventory.record_use(shared, case.other)
    local = case.root / "外部原件.IMG"
    local.write_bytes(b"local original")
    service.catalog.import_path(case.tid, str(local))
    files = {p: p.read_bytes() for p in downloads | {local, spice, shared}}
    capture, errors = snapshots(args.capture) if args.capture else (None, [])
    checks = []

    def checkpoint(view, name, done):
        # 由界面到达各阶段后触发，逐个核实磁盘上的原件和回收站副本。
        checks.append(name)
        try:
            moved = {"task-moved": downloads | {spice}, "task-confirm": downloads}.get(name, set())
            removed = downloads if name == "task-purged" else set()
            for path, original in files.items():
                archived = list((path.parent / TRASH).glob("*/" + path.name))
                assert len(archived) == int(path in moved), (name, path, archived)
                if path in moved or path in removed:
                    assert not path.exists(), (name, path)
                if path not in removed:
                    assert (archived[0] if archived else path).read_bytes() == original, (name, path)
            active = {t["id"] for t in service.store.list_tasks()}
            visible = name in {"task-home", "task-options", "task-restored"}
            assert case.other in active and (case.tid in active) == visible, (name, active)
            history = service.task_delete.history()
            if visible:
                assert not history, (name, history)
            else:
                item, = history
                assert item["task_id"] == case.tid and item["moved_count"] == len(moved), (name, item)
                assert item["purged_count"] == len(removed), (name, item)
        except Exception as exc:
            errors.append((name, repr(exc)))
        if capture:
            capture(view, name, done)
        else:
            done()

    Gtk.Settings.get_default().set_property("gtk-application-prefer-dark-theme", args.dark)
    size = Gtk.Window.set_default_size
    forbidden = AssertionError("任务回收站测试禁止联网或启动生产")
    with (
        patch.object(Gtk.Window, "set_default_size", lambda win, w, h: size(win, args.width, args.height)),
        patch.object(service.tiles, "tile", side_effect=forbidden) as tiles,
        patch.object(service.production, "start", side_effect=forbidden) as production,
        patch("urllib.request.urlopen", side_effect=forbidden) as online,
    ):
        run_window(service, {"name": task["name"]}, checkpoint, script_name="desktop_task_delete.js")
        tiles.assert_not_called()
        production.assert_not_called()
        online.assert_not_called()
    assert checks == ["task-home", "task-options", "task-default", "task-moved",
                      "task-restored", "task-confirm", "task-purged"]
    assert not errors, errors
    print("WebKit 临时任务回收站通过。已核对只删除任务、分类移入、还原、确认清空及共享核文件和本地原件保护。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture", type=Path)
    parser.add_argument("--width", type=int, default=1280)
    parser.add_argument("--height", type=int, default=800)
    parser.add_argument("--dark", action="store_true")
    with tempfile.TemporaryDirectory(prefix="workbench-trash-") as home:
        with patch.dict(os.environ, HOME=home, WORKBENCH_RENDERER="software", ISISDATA=""):
            fixture = Files()
            try:
                fixture.setUp()
                run(fixture, parser.parse_args())
            finally:
                fixture.doCleanups()
