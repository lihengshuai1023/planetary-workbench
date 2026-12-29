import argparse
import json
import logging
import os
import signal
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from .service import WorkbenchService
from .server import LocalServer


def data_root():
    root = Path(__file__).resolve().parents[1]
    if (root / "components" / "distribution").is_file():
        user = Path(os.environ.get("XDG_DATA_HOME") or Path.home()/".local/share")
        return (user if user.is_absolute() else Path.home()/".local/share") / "planetary-workbench"
    return root / ".state"


def run_browser(server):
    import webbrowser
    server.browser_mode = True
    server.close_after = time.monotonic() + 180
    if not webbrowser.open(server.launch_url, new=2):
        print("请在本机浏览器中打开以下临时链接，请勿分享。", flush=True)
        print(server.launch_url, flush=True)
    while time.monotonic() < server.close_after:
        time.sleep(1)
    return 0


def parser():
    p = argparse.ArgumentParser(description="Linux 行星摄影测量桌面工作台")
    modes = p.add_mutually_exclusive_group()
    modes.add_argument("--headless", action="store_true", help="仅运行本地后台服务")
    modes.add_argument("--browser", action="store_true", help="在本机默认浏览器中打开工作台")
    modes.add_argument("--diagnose", action="store_true", help="输出只读基础配置报告（JSON）后退出")
    modes.add_argument("--smoke-test", action="store_true", help="临时库桌面验收，常规集成最长 90 秒，外部区域首次同步最长 15 分钟")
    p.add_argument("--data-dir", type=Path, default=data_root(), help="指定工作台数据库、配置和科研环境目录")
    p.add_argument("--tool-bin", action="append", default=[], help="额外的 ISIS/ASP 可执行文件目录，可重复")
    p.add_argument("--port", type=int, default=0, help="本地接口端口；默认系统分配")
    return p


def main():
    args = parser().parse_args()
    if not 0 <= args.port <= 65535:
        parser().error("端口必须在 0–65535 之间")
    logging.basicConfig(level=logging.WARNING)
    with TemporaryDirectory(prefix="planetary-smoke-") as scratch:
        service = WorkbenchService(scratch if args.smoke_test else args.data_dir, args.tool_bin)
        if args.diagnose:
            print(json.dumps(service.configuration(), ensure_ascii=False, indent=2))
            service.downloads.close()
            return 0
        server = LocalServer(service, args.port)
        server.updates.enabled = not (args.smoke_test or args.headless)
        server.start()
        try:
            if args.headless:
                print("本地后台已启动。下列链接包含本次会话凭证，请勿分享：", flush=True)
                print(server.launch_url, flush=True)
                print("Ctrl+C 停止本地接口。后台下载、文件审计和影像处理会继续执行。", flush=True)
                signal.pause()
                return 0
            from .desktop import DesktopUnavailable, run_desktop
            if not args.smoke_test:
                from .basic_setup import prepare_first_run
                prepare_first_run(service)
            if args.browser:
                return run_browser(server)
            try:
                return run_desktop(server, args.smoke_test)
            except DesktopUnavailable:
                if args.smoke_test or not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
                    raise
                return run_browser(server)
        except KeyboardInterrupt:
            return 0
        finally:
            server.shutdown()
            server.server_close()
            service.laser.close()
            service.lola.close()
            service.downloads.close()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (RuntimeError, OSError) as exc:
        print(f"工作台启动失败：{exc}", file=sys.stderr)
        sys.exit(1)
