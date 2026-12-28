"""离线检查控制网与平差的用户操作。只用模拟记录和内存中的预览图。"""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import tempfile
from unittest.mock import patch

from desktop_archive import WorkbenchService, run_window
from desktop_appearance import snapshots


def run(folder, args):
    import gi
    gi.require_version("Gtk", "3.0")
    gi.require_version("WebKit2", "4.1")
    from gi.repository import Gtk
    if not Gtk.init_check()[0]:
        raise RuntimeError("需要桌面图形会话")
    service = WorkbenchService(folder/"app")
    service.basemaps.save_preferences({"source":"2k","opacity":1.0,"show_grid":True})
    task = service.store.create_task({"name":"控制网操作检查","goal":"stereo_dem"})["id"]
    capture, failed = snapshots(args.capture) if args.capture else (None, [])
    size = Gtk.Window.set_default_size
    Gtk.Settings.get_default().set_property("gtk-application-prefer-dark-theme",args.dark)
    with ExitStack() as stack:
        stack.enter_context(patch.object(Gtk.Window,"set_default_size",lambda win,w,h:size(win,args.width,args.height)))
        guards = [stack.enter_context(patch.object(owner,name,side_effect=AssertionError("禁止启动 "+name)))
                  for owner,name in ((service.control,"start"),(service.control,"start_import"),
                                     (service.adjustments,"start"),(service.production,"start"),
                                     (service.transfers,"start"))]
        result = run_window(service, {"task":task}, capture, script_name="desktop_control_flow.js", timeout=80)
        for guard in guards:
            guard.assert_not_called()
    assert not failed, failed
    if args.capture:
        (args.capture/"observations.json").write_text(json.dumps(result,indent=2,ensure_ascii=False))
    print("WebKit 控制网选择与平差状态",result)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--width",type=int,default=1360)
    parser.add_argument("--height",type=int,default=800)
    parser.add_argument("--dark",action="store_true")
    parser.add_argument("--capture",type=Path)
    args=parser.parse_args()
    with tempfile.TemporaryDirectory() as folder:
        with patch.dict(os.environ,HOME=folder,TMPDIR=folder,WORKBENCH_RENDERER="software",ISISDATA="",PROJ_NETWORK="OFF"):
            run(Path(folder),args)
