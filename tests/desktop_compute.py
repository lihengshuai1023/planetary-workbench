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
    cli.add_argument("--study-crop",action="store_true",help="按研究区裁切，同时复测旧版出图格网")
    cli.add_argument("--width",type=int,default=1024)
    cli.add_argument("--height",type=int,default=722)
    args=cli.parse_args()
    size=Gtk.Window.set_default_size
    Gtk.Settings.get_default().set_property("gtk-application-prefer-dark-theme",args.dark)
    capture,failed=snapshots(args.capture) if args.capture else (None,[])
    with (tempfile.TemporaryDirectory() as temp,patch.dict(os.environ,HOME=temp,WORKBENCH_RENDERER="software"),
          patch.object(Gtk.Window,"set_default_size",lambda win,w,h:size(win,args.width,args.height))):
        svc,tid,ids=prepare(Path(temp),os.environ["PLANETARY_TEST_GDAL_PREFIX"])
        other=svc.store.create_task({"name":"没有调度的任务"})["id"]
        svc.basemaps.save_preferences({"source":"2k","opacity":1.0,"show_grid":True})
        extent=make_grid(svc.store.get_task(tid)["region"],30)["extent"]
        if not args.study_crop:
            # 检查点列行号基于成图格网。按影像并集成图时原点还有一格边界余量。
            opts=dict(mode="mosaic",image_ids=ids,confirm_ortho=True,resolution_m=30,output_scope="images")
            grid=svc.production.plan(tid,opts)["snapshot"]["grids"]["output"]
            assert grid["center_lonlat"]==[0,0] and grid["extent"]!=extent
            extent=grid["extent"]
        destination=Path(temp)/"仅预演"
        destination.mkdir()
        print(run_window(svc,dict(task=tid,other=other,extent=extent,delivery=str(destination),study=args.study_crop),
                         capture,script_name="desktop_compute.js",timeout=92))
        assert not list(destination.iterdir())
        runs=svc.production.list(tid)["items"]
        assert len(runs)==2
        for r in runs:
            snapshot=svc.production.detail(tid,r["id"])["snapshot"]
            assert snapshot["grids"]["output"]["extent"]==extent
            assert (snapshot.get("output_scope")=="images") is not args.study_crop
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
