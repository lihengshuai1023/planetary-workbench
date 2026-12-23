"""End-to-end isolated QA map to scoped scene selection, no remote data."""
import argparse
from pathlib import Path
import tempfile
from unittest.mock import patch
import os
from desktop_archive import run_window
from desktop_appearance import snapshots
from desktop_effective import examples,masks,nac
from test_production_rasters import prepare,PREFIX,wait_for
from test_stereo_pairs import search


def main(root,args):
    import gi
    gi.require_version("Gtk","3.0")
    gi.require_version("WebKit2","4.1")
    from gi.repository import Gtk
    assert Gtk.init_check()[0]
    app,tid,ids=prepare(root,PREFIX)
    task=app.store.get_task(tid)
    opts=dict(mode="mosaic",image_ids=ids,resolution_m=30,confirm_ortho=True,blend="first")
    plan=app.production.plan(tid,opts)
    run=app.production.start(tid,dict(options=opts,hash=plan["hash"]))
    state=wait_for(app.production,tid,run["id"],timeout=25)
    assert state["status"]=="succeeded"
    step=state["completed"][-1]
    data=list(examples())
    search(app,tid,data)
    masks(app,tid,[r["identifier"][:-1] for r in data])
    for r in data:
        image=nac(root/(r["identifier"]+".IMG"),product=r["identifier"])
        image.write_bytes(image.read_bytes().replace(b"2010-01-01",r["start_time"][:10].encode()))
        app.catalog.import_path(tid,str(image))
    spec=dict(task=tid,run=run["id"],step=step["id"],kind="image",smart=True)
    size=Gtk.Window.set_default_size
    capture,failed=snapshots(args.capture) if args.capture else (None,[])
    app.basemaps.save_preferences({"source":"2k","opacity":1.0,"show_grid":True})
    denied=AssertionError("补选不可触发任何下载或生产")
    with (patch.object(Gtk.Window,"set_default_size",lambda win,w,h:size(win,args.width,args.height)),
          patch.object(app.tiles,"tile",side_effect=denied),patch.object(app.transfers,"start",side_effect=denied),
          patch.object(app.production,"start",side_effect=denied),
          patch("planetary_workbench.download_manifest.discover",side_effect=denied)):
        print(run_window(app,spec,capture,script_name="desktop_result.js",timeout=100))
    assert not failed
    assert task["region"]==app.store.get_task(tid)["region"]


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--width",type=int,default=1130)
    p.add_argument("--height",type=int,default=750)
    p.add_argument("--capture",type=Path)
    with tempfile.TemporaryDirectory() as folder:
        with patch.dict(os.environ,HOME=folder,WORKBENCH_RENDERER="software"):
            main(Path(folder),p.parse_args())
