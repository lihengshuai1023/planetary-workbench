"""临时 HOME 的基础配置 WebKit 回归。用假补齐任务，无下载、安装或科学运算。"""
import argparse
import os
from pathlib import Path
import tempfile
from unittest.mock import patch

from desktop_appearance import snapshots
from desktop_archive import WorkbenchService, run_window
from test_environment import base_data, populate


def run(root, args):
    import gi
    gi.require_version("Gtk", "3.0")
    gi.require_version("WebKit2", "4.1")
    from gi.repository import Gtk, WebKit2

    service = WorkbenchService(root / "workbench")
    service.setup_started = args.auto_start
    service.basemaps.save_preferences({"source":"2k", "opacity":1.0, "show_grid":True})
    task = service.store.create_task({"name":"静海测试"})
    prefix, aux, bundle = root/"已有环境", root/"用户数据", root/"扩展包"
    populate(prefix)
    base_data(aux)
    for path in (prefix/"bin/gdalinfo", bundle/"bin/MatchCrater", bundle/"yolo/bin/python",
                 *(bundle/"02_extract"/f for f in ("crater.py", "utils.py", "v8x.pt"))):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"NOT FOR EXECUTION")
        if not path.suffix:
            path.chmod(0o755)
    manager = service.dependencies
    starts, plans = [], []
    if args.low_space:
        original=service.environment
        def environment():
            report=original()
            # Only the explicit recheck after opening the plan sees adequate space.
            report["storage"]=dict(report["storage"],free_bytes=(50 if plans else .1)*1024**3)
            return report
        service.environment=environment

    def plan(kind):
        assert kind == "setup"
        value = dict(id=str(len(plans)+1), title="补齐摄影测量环境", kind=kind,
                     source="离线测试组件", destination=str(root/"临时目录"),
                     steps=["复用本机已有环境", "补齐月球基础文件", "验证并接入"],
                     estimated_bytes=200000000, minimum_free_bytes=1024**3)
        plans.append(value)
        return value

    def start(job_id):
        assert job_id == plans[-1]["id"]
        starts.append(job_id)
        return {}

    ticks = 0

    def active():
        nonlocal ticks
        if args.auto_start:
            return dict(plan={"id":"0","title":"离线补齐基础配置"},
                        state={"status":"running","stage":"核验并安装独立科研环境"},log="离线测试")
        if not starts:
            return None
        ticks += 1
        if ticks == 1:
            state = dict(status="running", stage="核验文件")
        elif len(starts) == 1:
            state = dict(status="interrupted", error="测试中断")
        else:
            state = dict(status="completed", notice="测试补齐完成")
        return dict(plan=plans[-1], log="离线测试日志", state=state)

    def verify():
        report = manager.report()
        manager.report = lambda: report
        for tool in report["tools"]:
            if tool["path"]:
                tool["runtime_status"] = "passed"

    capture, failed = snapshots(args.capture) if args.capture else (None, [])
    Gtk.Settings.get_default().set_property("gtk-application-prefer-dark-theme", args.dark)
    size, add = Gtk.Window.set_default_size, Gtk.Window.add

    def add_view(window, view):
        if isinstance(view, WebKit2.WebView):
            view.get_settings().set_zoom_text_only(True)
            view.set_zoom_level(args.zoom)
        add(window, view)

    forbidden = AssertionError("基础配置界面测试不得安装或启动处理程序")
    with (
        patch.object(Gtk.Window, "set_default_size", lambda self,w,h:size(self,args.width,args.height)),
        patch.object(Gtk.Window, "add", add_view),
        patch.object(manager, "plan", side_effect=plan),
        patch.object(manager, "start", side_effect=start),
        patch.object(manager, "active", side_effect=active),
        patch.object(manager, "verify", side_effect=verify),
        patch.object(manager, "execute", side_effect=forbidden) as install,
        patch.object(service.commands, "start", side_effect=forbidden) as commands,
        patch.object(service.production, "start", side_effect=forbidden) as production,
        patch.object(service.tiles, "tile", side_effect=forbidden) as tiles,
    ):
        result = run_window(service, dict(task=task["id"], prefix=str(prefix), data=str(aux),
                            bundle=str(bundle), auto=args.auto_start, low_space=args.low_space),
                            capture, script_name="desktop_setup.js")
        for job in (install, commands, production, tiles):
            job.assert_not_called()
    if args.auto_start:
        assert not starts and not plans
    else:
        assert starts == ["2","2"] and len(plans)==2, (starts, plans)
    assert not failed, failed
    print("WebKit 基础配置与扩展组件通过", result)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture",type=Path)
    parser.add_argument("--dark",action="store_true")
    parser.add_argument("--auto-start",action="store_true")
    parser.add_argument("--low-space",action="store_true")
    parser.add_argument("--width",type=int,default=1320)
    parser.add_argument("--height",type=int,default=820)
    parser.add_argument("--zoom",type=float,default=1.0)
    with tempfile.TemporaryDirectory(prefix="workbench-setup-") as home:
        with patch.dict(os.environ, HOME=home, WORKBENCH_RENDERER="software", ISISROOT="", ISISDATA="",
                        CONDA_PREFIX="", PATH="/usr/bin:/bin", ISISTESTDATA=""):
            run(Path(home),parser.parse_args())
