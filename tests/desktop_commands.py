"""临时库中的命令库交互回归，--real 可使用已配置的 ISIS 生成和裁剪小型测试影像。"""
from pathlib import Path
import sys
import tempfile

from desktop_archive import WorkbenchService, run_window


def main(real=False):
    with tempfile.TemporaryDirectory() as folder:
        service = WorkbenchService(Path(folder))
        service.basemaps.save_preferences({"source":"2k","opacity":1.0,"show_grid":True})
        first = service.store.create_task({"name":"命令库测试"})
        second = service.store.create_task({"name":"空任务"})
        result = run_window(service, {"task":first["id"],"other":second["id"],"queue":"--queue" in sys.argv},
                            script_name="desktop_commands_real.js" if real else "desktop_commands.js")
        print("WebKit + ISIS 生成、登记、裁剪通过" if real else "WebKit 命令库调参、预设与任务隔离通过", result)


if __name__ == "__main__":
    main("--real" in sys.argv)
