"""实算试验库的 WebKit 回归。仅读入临时测试库，全程禁用生产和下载。"""
import argparse
import os
from pathlib import Path
import tempfile
from unittest.mock import patch

from desktop_appearance import snapshots
from desktop_archive import WorkbenchService, run_window


def verify(svc, task, args):
    import gi
    gi.require_version("Gtk","3.0")
    gi.require_version("WebKit2","4.1")
    from gi.repository import Gtk
    if not Gtk.init_check()[0]:
        raise RuntimeError("需要桌面环境")
    size = Gtk.Window.set_default_size
    Gtk.Settings.get_default().set_property("gtk-application-prefer-dark-theme",args.dark)
    capture,failed=snapshots(args.capture) if args.capture else (None,[])
    with (
        patch.object(Gtk.Window,"set_default_size",lambda win,w,h:size(win,args.width,args.height)),
        patch.object(svc.production,"start",side_effect=AssertionError("不应启动正式生产")) as jobs,
        patch.object(svc.transfers,"start",side_effect=AssertionError("不应启动下载")) as transfers,
    ):
        result=run_window(svc,{"task":task},capture,script_name="desktop_trial.js")
        jobs.assert_not_called()
        transfers.assert_not_called()
        assert not failed, failed
        print("试验对比与采用参数通过",result)


if __name__=="__main__":
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("run",type=Path,help="隔离试验目录中的 production/任务/运行 目录")
    ap.add_argument("--width",type=int,default=1320)
    ap.add_argument("--height",type=int,default=900)
    ap.add_argument("--capture",type=Path)
    ap.add_argument("--dark",action="store_true")
    args=ap.parse_args()
    run=args.run.resolve(strict=True)
    library=run.parents[2]
    if run.parents[1].name!="production" or not library.name.startswith(("pilot-","lunar-acceptance-")):
        raise SystemExit("只允许复核独立的试验副本")
    with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ,HOME=temp,WORKBENCH_RENDERER="software"):
        service=WorkbenchService(library)
        task=run.parent.name
        check=service.production.detail(task,run.name)
        assert "trial" in check["snapshot"]["options"] and check["status"]=="succeeded"
        verify(service,task,args)
