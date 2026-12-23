"""WebKit smoke test of the entire point-acquisition and whole-orbit review."""
from pathlib import Path
from unittest.mock import patch
import argparse
import os
import tempfile

from desktop_archive import WorkbenchService,run_window


def main():
    import gi
    gi.require_version("Gtk","3.0")
    gi.require_version("WebKit2","4.1")
    from gi.repository import Gtk
    from desktop_appearance import snapshots
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--capture",type=Path)
    p.add_argument("--width",type=int,default=1220)
    p.add_argument("--height",type=int,default=840)
    p.add_argument("--dark",action="store_true")
    p.add_argument("--sample",type=Path)
    args=p.parse_args()
    if not Gtk.init_check()[0]:
        raise RuntimeError("需要本机图形会话")
    size=Gtk.Window.set_default_size
    Gtk.Settings.get_default().set_property("gtk-application-prefer-dark-theme",args.dark)
    capture,failed=snapshots(args.capture) if args.capture else (None,[])
    with (tempfile.TemporaryDirectory() as temp,patch.dict(os.environ,HOME=temp,WORKBENCH_RENDERER="software"),
          patch.object(Gtk.Window,"set_default_size",lambda win,w,h:size(win,args.width,args.height))):
        app=WorkbenchService(Path(temp)/"app")
        task=app.store.create_task({"name":"极区轨道"})
        domain=dict(west=100,south=-89.35,east=100.25,north=-89.34)
        app.store.update_task(task["id"],dict(task=dict(name=task["name"]),revision=1,bounds=domain))
        ref=dict(task=task["id"])
        if args.sample:
            folder=args.sample.resolve()
            ref.update(csv=str(next(folder.rglob("spots.csv"))),nrb=str(next(folder.rglob("orbits.nrb"))),
                       index=str(next(folder.rglob("rdrindex.tab"))),count=110,orbits=28)
        else:
            path=Path(temp)/"极区轨道.csv"
            path.write_text("point_id,longitude,latitude,height_m,orbit,quality\n"+"".join(
                f"{i}-{j},{100+i*.02},{-89.35+j*.001},{i+j},{i},0\n" for i in range(1,13) for j in range(1,10)))
            ref.update(csv=str(path),count=108,orbits=12)
            child=app.store.create_task({"name":"极区小范围"})
            app.store.update_task(child["id"],dict(task=dict(name=child["name"]),revision=1,
                                  bounds=dict(west=100.03,east=100.22,south=-89.348,north=-89.342)))
            ref.update(subset=child["id"])
        result=run_window(app,ref,capture,script_name="desktop_laser.js",timeout=80)
        print(result)
        saved=WorkbenchService(Path(temp)/"app")
        item=saved.laser.history(task["id"])["collections"][0]
        assert item["frozen"] and item["stats"]["core"]==ref["count"] and item["stats"]["core_orbits"]==ref["orbits"]
        if ref.get("subset"):
            clipped=saved.laser.history(ref["subset"])["collections"][0]
            assert clipped["parent"]["reviewed"]==item["frozen"]
            assert clipped["source_hash"]==item["source_hash"]
            assert 0<clipped["stats"]["core"]<ref["count"]
        assert not failed,failed


if __name__=="__main__":
    main()

