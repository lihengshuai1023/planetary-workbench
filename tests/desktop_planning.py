"""Check workflow provenance and transitions in an existing isolated three-scene test run."""
import argparse
import json
import os
from pathlib import Path
import tempfile
from unittest.mock import patch

from desktop_archive import WorkbenchService,run_window


def main():
    import gi
    from desktop_appearance import snapshots
    gi.require_version("Gtk","3.0")
    gi.require_version("WebKit2","4.1")
    from gi.repository import Gtk
    cli=argparse.ArgumentParser()
    cli.add_argument("scratch",type=Path)
    cli.add_argument("--width",type=int,default=1070)
    cli.add_argument("--height",type=int,default=740)
    cli.add_argument("--capture",type=Path)
    cli.add_argument("--dark",action="store_true")
    args=cli.parse_args()
    root=args.scratch.resolve()
    assert root.is_relative_to((Path(__file__).resolve().parents[1]/"tmp/v025-check").resolve())
    ref=json.loads((root/"pair-batch.json").read_text())
    for name in ("terrain_fusion", "final_ortho", "dom_fusion"):
        item = json.loads((root / f"flow1-{name}.json").read_text())
        assert item["task"] == ref["task"]
        ref[name] = item["id"]
    app=WorkbenchService(root/"app")
    size=Gtk.Window.set_default_size
    Gtk.Settings.get_default().set_property("gtk-application-prefer-dark-theme",args.dark)
    capture,failed=snapshots(args.capture) if args.capture else (None,[])
    app.basemaps.save_preferences({"source":"2k","opacity":1.0,"show_grid":True})
    with (patch.object(app.production,"start",side_effect=AssertionError("不得自动计算")),
          patch.object(app.transfers,"start",side_effect=AssertionError("不得自动下载")),
          tempfile.TemporaryDirectory() as temp,patch.dict(os.environ,HOME=temp,WORKBENCH_RENDERER="software"),
          patch.object(Gtk.Window,"set_default_size",lambda win,w,h:size(win,args.width,args.height))):
        print(run_window(app,ref,capture,script_name="desktop_planning.js",timeout=115))
    assert not failed,failed


if __name__=="__main__":
    main()

