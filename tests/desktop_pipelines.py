"""流程编辑与自动执行的离线桌面回归。仅在临时目录用两份合成 CUB 和假 crop 工具。"""

import argparse
import json
import os
import tempfile
from pathlib import Path
from unittest.mock import patch

from desktop_appearance import snapshots
from desktop_archive import WorkbenchService, run_window
from planetary_workbench.pipelines import templates
from test_command_jobs import XML
from test_pipelines import crop, previous, recipe
from planetary_workbench import pipeline_files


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
    assert len(refs) == 8 and not any(row["selected"] for row in refs)
    paths = {row["path"] for row in refs}
    for run in (job, automatic, merged):
        assert run["auto_register"]["added"] == (1 if run is merged else 2), run["auto_register"]
        for item in run["outputs"]:
            expected = item["step_no"] == len(run["recipe"]["steps"]) or (run is job and item["step"] == 1)
            assert (item["path"] in paths) == expected, item


def prepare_exchange(service, root, fixture):
    flow = recipe(crop({"kind": "each"}, "2", "first.cub"), crop(previous("first.cub"), "4", "result.cub"))
    source = root / "example.json"
    source.write_text(json.dumps(flow))
    script = root / "sample.py"
    script.write_text('raise AssertionError("never run")\nimport subprocess\n'
                      'subprocess.run(["crop","from=demo.cub","to=check.cub","sample=5"])')
    definition = root / "sample.interface.json"
    definition.write_text(json.dumps({"id":"sample", "title":"自定义示例", "entry":"scripts/sample.py",
                                      "parameters":[{"name":"FROM", "type":"input", "position":1, "required":True},
                                                    {"name":"TRAIN_INFO", "type":"string", "position":None, "flag":None}]}))
    draft = dict(format="pwf-draft", version=1, title="混合草稿", targets=["final"],
                 inputs=[{"id":"raw"}], fragments=[], issues=[], steps=[
        dict(id="s01", name="crop", scope="each", kind="builtin", status="unverified", params=flow["steps"][0]["params"],
             inputs={"FROM":"raw"}, outputs={"part":"first.cub"}),
        dict(id="s02", name="sample.py", scope="each", kind="script", status="needs_registration", params={},
             source="scripts/sample.py", interface="commands/sample.interface.json", depends_on=["s01"],
             inputs={"source":"part"}, outputs={"final":"result.cub"})])
    dest = root / "example.zip"
    pipeline_files.dispatch(service, fixture["task"], "write-file", dict(
        path=str(dest), draft=draft, fragments=[dict(file="fragments/example.pwf.json", recipe=flow)],
        attachments=[dict(path=str(script), file="scripts/sample.py"),
                     dict(path=str(definition), file="commands/sample.interface.json")]))
    fixture["directory"] = str(root)


def verify_exchange(service, root, fixture):
    task = fixture["task"]
    second, first = service.commands.history(task)
    assert first["requested_steps"] == [0] and second["requested_steps"] == [1]
    assert second["step_roles"] == ["reuse", "selected"] * 2, second["step_roles"]
    assert {Path(out["path"]).read_bytes() for out in second["outputs"]} == {b"IsisCube A@2@4", b"IsisCube B@2@4"}
    assert json.loads((root / "copy.json").read_text()) == first["recipe"]
    def read(name):
        return pipeline_files.dispatch(service, task, "read-file", {"path":str(root/name)})
    if not (root / "AI_GUIDE.md").is_file():
        assert not any((root / name).exists() for name in ("AI.zip", "copy.zip", "revised.zip"))
        return
    info = read("copy.zip")
    assert info["verified"] and info["recipe"] == first["recipe"]
    assert any(f["path"]=="scripts/sample.py" for f in info["files"])
    edited = read("revised.zip")
    assert edited["verified"] and len(edited["fragments"]) == 1
    assert edited["draft"]["steps"][0]["review_note"] == "保留原始参数"
    assert edited["draft"]["steps"][1]["input_names"] == {"source": "FROM"}
    assert edited["draft"]["steps"][1]["inputs"] == {"source": "part"}
    assert "review_note" not in read("example.zip")["draft"]["steps"][0]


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
    if args.inspect_package:
        fixture["inspectPackage"] = str(args.inspect_package.resolve(strict=True))
        info = pipeline_files.dispatch(service, fixture["task"], "read-file", {"path":fixture["inspectPackage"]})
        assert info["draft"] and info["verified"] and info["fragments"]
        fixture.update(nSteps=len(info["draft"]["steps"]), nParts=len(info["fragments"]), nFiles=len(info["files"]))
    elif args.exchange:
        prepare_exchange(service, root, fixture)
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
        run_window(service, fixture, capture, script_name="desktop_pipeline_exchange.js" if args.exchange or args.inspect_package else "desktop_pipelines.js")
        tiles.assert_not_called()
        production.assert_not_called()
        online.assert_not_called()
    if args.inspect_package:
        assert service.commands.history(fixture["task"]) == [] and not templates(service.store)
        assert not service.catalog.references(fixture["task"])
    elif args.exchange:
        verify_exchange(service, root, fixture)
    else:
        verify(service, fixture)
    if failed:
        raise RuntimeError("截图失败 " + str(failed))
    print("WebKit 离线测试通过。", "只读查看流程包" if args.inspect_package else "流程交换与选步" if args.exchange else "逐景流程与整组汇总")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture", type=Path)
    parser.add_argument("--width", type=int, default=1440)
    parser.add_argument("--height", type=int, default=900)
    parser.add_argument("--queue", action="store_true")
    parser.add_argument("--exchange", action="store_true")
    parser.add_argument("--inspect-package", type=Path, help="只读查看含标准片段和附件的混合包，禁止执行及登记")
    parser.add_argument("--dark", action="store_true")
    with tempfile.TemporaryDirectory(prefix="workbench-pipeline-") as directory:
        with patch.dict(os.environ, HOME=directory, WORKBENCH_RENDERER="software", ISISDATA=""):
            run(Path(directory), parser.parse_args())
