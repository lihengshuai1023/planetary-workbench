"""Exercise the queue UI in a fresh local project with two real GDAL runs."""
import argparse
import os
from pathlib import Path
import tempfile
from unittest.mock import patch

from desktop_archive import run_window
from test_production_rasters import prepare
from planetary_workbench.production_grid import make_grid


def main():
    import gi
    from desktop_appearance import snapshots
    gi.require_version("Gtk","3.0")
    gi.require_version("WebKit2","4.1")
    from gi.repository import Gtk
    cli=argparse.ArgumentParser()
    cli.add_argument("--dark",action="store_true")
    cli.add_argument("--capture",type=Path)
    cli.add_argument("--width",type=int,default=1024)
    cli.add_argument("--height",type=int,default=722)
    args=cli.parse_args()
    size=Gtk.Window.set_default_size
    Gtk.Settings.get_default().set_property("gtk-application-prefer-dark-theme",args.dark)
    capture,failed=snapshots(args.capture) if args.capture else (None,[])
    with (tempfile.TemporaryDirectory() as temp,patch.dict(os.environ,HOME=temp,WORKBENCH_RENDERER="software"),
          patch.object(Gtk.Window,"set_default_size",lambda win,w,h:size(win,args.width,args.height))):
        svc,tid,_=prepare(Path(temp),os.environ["PLANETARY_TEST_GDAL_PREFIX"])
        other=svc.store.create_task({"name":"没有调度的任务"})["id"]
        svc.basemaps.save_preferences({"source":"2k","opacity":1.0,"show_grid":True})
        extent=make_grid(svc.store.get_task(tid)["region"],30)["extent"]
        destination=Path(temp)/"仅预演"
        destination.mkdir()
        print(run_window(svc,dict(task=tid,other=other,extent=extent,delivery=str(destination)),
                         capture,script_name="desktop_compute.js",timeout=92))
        assert not list(destination.iterdir())
        runs=svc.production.list(tid)["items"]
        assert len(runs)==2
        verified=[svc.production.detail(tid,r["id"])["completed"][0].get("node") for r in runs]
        assert sum(bool(v and v["checked"] and v["transport"]=="isolated") for v in verified)==1
        assert not svc.compute.status(other)["items"]
        assert len(svc.compute.status(tid)["items"])==1  # the UI removed one queue entry
        for r in runs:
            job=svc.production.detail(tid,r["id"])["compute"]
            if job.get("remote"):
                assert "guard" not in job
            else:
                assert job["guard"]["memory"]==768
    assert not failed,failed


if __name__=="__main__":
    main()
