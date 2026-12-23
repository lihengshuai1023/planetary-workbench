"""流程编辑与自动执行的离线桌面回归。仅在临时目录用两份合成 CUB 和假 crop 工具。"""

import argparse
import os
import tempfile
from pathlib import Path
from unittest.mock import patch

from desktop_appearance import snapshots
from desktop_archive import WorkbenchService, run_window
from planetary_workbench.pipelines import templates
from test_command_jobs import XML


def prepare(service, root):
    prefix = root / "tools"
    xml = prefix / "bin/xml/crop.xml"
    xml.parent.mkdir(parents=True)
    xml.write_text(XML)
    tool = prefix / "bin/crop"
    tool.write_text("""#!/usr/bin/python3 -B
from pathlib import Path
import sys
args = dict(item.split("=", 1) for item in sys.argv[1:])
image = Path(args["FROM"]).read_bytes()
Path(args["TO"]).write_bytes(image + b"@" + args["SAMPLE"].encode())
""")
    tool.chmod(0o755)
    group = prefix / "bin/automos"
    (xml.parent / "automos.xml").write_text(
        XML.replace('name="crop"', 'name="automos"').replace('name="FROM"', 'name="FROMLIST"'))
    group.write_text("""#!/usr/bin/python3 -B
from pathlib import Path
import sys
args = dict(item.split("=", 1) for item in sys.argv[1:])
names = Path(args["FROMLIST"]).read_text().splitlines()
assert len(names) == 2
Path(args["TO"]).write_bytes(b"+".join(Path(name).read_bytes() for name in names))
""")
    group.chmod(0o755)
    service.dependencies.configure({"prefix": str(prefix), "isisdata": None})
    task = service.store.create_task({"name": "自定义流程测试"})
    folder = root / "合成影像"
    folder.mkdir()
    for name in ("A", "B"):
        (folder / (name + ".cub")).write_bytes(b"IsisCube " + name.encode())
    return {"task": task["id"], "folder": str(folder), "title": "按景连续裁剪"}


def verify(service, fixture):
    task = fixture["task"]
    jobs = service.commands.history(task)
    assert len(jobs) == 3 and all(job["status"]=="succeeded" for job in jobs)
    job, = (run for run in jobs if run["step_count"]==4 and run["input_names"][0]=="B.cub")
    merged, = (run for run in jobs if run["step_count"]==5)
    automatic, = (run for run in jobs if run["input_names"][0]=="A.cub")
    assert automatic["recipe"] == job["recipe"] and automatic["step_count"] == 4
    assert Path(automatic["outputs"][-1]["path"]).read_bytes() == b"IsisCube B@2@4"
    assert merged["status"] == "succeeded" and merged["step_count"] == 5
    output, = (item for item in merged["outputs"] if item["batch"] == 0)
    assert Path(output["path"]).read_bytes() == b"IsisCube B@2@4+IsisCube A@2@4"
    assert job["status"] == "succeeded" and job["engine"] == "pipeline", job["message"]
    saved, = templates(service.store)
    assert saved["recipe"] == job["recipe"]
    assert str(fixture["folder"]) not in str(saved["recipe"])
    assert job["step_count"] == 4 and job["input_names"] == ["B.cub", "A.cub"]
    assert len(job["outputs"]) == 4
    for n, letter in enumerate(("B", "A"), 1):
        original = Path(fixture["folder"]) / (letter + ".cub")
        data = b"IsisCube " + letter.encode()
        assert original.read_bytes() == data
        for index, sample in enumerate((2, 4), 1):
            data += b"@" + str(sample).encode()
            item, = [o for o in job["outputs"] if o["batch"] == n and o["step_no"] == index]
            assert item["importable"] and Path(item["path"]).read_bytes() == data
            assert item["original_name"] == ("first.cub" if index == 1 else "result.cub")
    refs = service.catalog.references(task)
    assert len(refs) == 3 and not any(row["selected"] for row in refs)
    assert {row["path"] for row in refs} & {item["path"] for item in job["outputs"]}


def run(root, args):
    import gi

    gi.require_version("Gtk", "3.0")
    gi.require_version("WebKit2", "4.1")
    from gi.repository import Gtk

    if not Gtk.init_check()[0]:
        raise RuntimeError("需要桌面图形会话")
    service = WorkbenchService(root / "state")
    service.basemaps.save_preferences({"source": "2k", "opacity": 1.0, "show_grid": True})
    fixture = prepare(service, root)
    fixture['queue']=args.queue
    Gtk.Settings.get_default().set_property("gtk-application-prefer-dark-theme", args.dark)
    size = Gtk.Window.set_default_size
    capture, failed = snapshots(args.capture) if args.capture else (None, [])
    forbidden = AssertionError("离线流程回归禁止联网或启动真实生产")
    with (
        patch.object(Gtk.Window, "set_default_size", lambda win, w, h: size(win, args.width, args.height)),
        patch.object(service.tiles, "tile", side_effect=forbidden) as tiles,
        patch.object(service.production, "start", side_effect=forbidden) as production,
        patch("urllib.request.urlopen", side_effect=forbidden) as online,
    ):
        run_window(service, fixture, capture, script_name="desktop_pipelines.js")
        tiles.assert_not_called()
        production.assert_not_called()
        online.assert_not_called()
    verify(service, fixture)
    if failed:
        raise RuntimeError("截图失败 " + str(failed))
    print("WebKit 临时流程通过。两景按顺序执行两步，已验证中间文件、登记、复用和整组汇总结果。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture", type=Path)
    parser.add_argument("--width", type=int, default=1440)
    parser.add_argument("--height", type=int, default=900)
    parser.add_argument("--queue", action="store_true")
    parser.add_argument("--dark", action="store_true")
    with tempfile.TemporaryDirectory(prefix="workbench-pipeline-") as directory:
        with patch.dict(os.environ, HOME=directory, WORKBENCH_RENDERER="software", ISISDATA=""):
            run(Path(directory), parser.parse_args())
