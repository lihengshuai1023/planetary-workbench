"""用指定已定标相机 CUB 在隔离任务中检查原像质量图。不联网、不更新源图。"""
import argparse
import os
import tempfile
from pathlib import Path
from unittest.mock import patch

from desktop_archive import WorkbenchService, run_window
from desktop_appearance import snapshots
from test_production import wait_for
from planetary_workbench.production import digest
from planetary_workbench.production_inputs import describe_camera


def run(path, args):
    import gi
    gi.require_version("Gtk", "3.0")
    gi.require_version("WebKit2", "4.1")
    from gi.repository import Gtk

    if not Gtk.init_check()[0]:
        raise RuntimeError("需要可用的桌面")
    svc = WorkbenchService(path)
    svc.dependencies.configure({"prefix": str(args.prefix), "isisdata": str(args.isisdata)})
    task = svc.store.create_task({"name": "原像质量检查"})["id"]
    files = {p.resolve(strict=True): digest(p) for p in args.cubes}
    for cube in files:
        svc.catalog.import_path(task, str(cube))
    ids = [item["id"] for item in svc.catalog.references(task)]
    jobs = svc.production
    opts = {"mode": "camera", "image_ids": ids, "confirm_calibrated": True, "nac_spice": False}
    if not all(describe_camera(p, declared=True)["attached_camera"] for p in files):
        raise ValueError("请使用已有相机表的定标 CUB")
    plan = jobs.plan(task, opts)
    rid = jobs.start(task, {"options": opts, "hash": plan["hash"]})["id"]
    status = wait_for(jobs, task, rid, timeout=240)
    assert status["status"] == "succeeded", status.get("error")
    assert len(status["completed"]) == len(files)
    pairs = []
    for i,step in enumerate(status["completed"]):
        assert step["result"]["sampling"]["trace"]["table_id"]
        clone = jobs.register(task, rid, step["id"])["product_id"]
        pairs.append([ids[i],clone])
        for key in pairs[-1]:
            svc.catalog.read_label(task,key)
        qa = jobs.quality(task, rid, step["id"])
        assert sum(qa["special"].values()) + step["result"]["raster"]["valid_pixels"] == qa["width"] * qa["height"]
    Gtk.Settings.get_default().set_property("gtk-application-prefer-dark-theme", args.dark)
    size = Gtk.Window.set_default_size
    capture, failed = snapshots(args.capture) if args.capture else (None, [])
    with patch.object(Gtk.Window, "set_default_size", lambda win,w,h: size(win,args.width,args.height)):
        outcome = run_window(svc, {"task": task, "count": len(files), "pairs":pairs}, capture, script_name="desktop_quality.js",timeout=125)
    assert not failed, failed
    assert all(digest(p) == before for p, before in files.items())
    print("原像质量检查通过", outcome)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cubes", nargs="+", type=Path)
    parser.add_argument("--prefix", required=True, type=Path)
    parser.add_argument("--isisdata", required=True, type=Path)
    parser.add_argument("--capture", type=Path)
    parser.add_argument("--width", type=int, default=1320)
    parser.add_argument("--height", type=int, default=900)
    parser.add_argument("--dark", action="store_true")
    with tempfile.TemporaryDirectory(prefix="quality-") as folder:
        with patch.dict(os.environ, HOME=folder, WORKBENCH_RENDERER="software", ISISDATA=""):
            run(Path(folder), parser.parse_args())
