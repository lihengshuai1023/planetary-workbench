"""Open the result summary on an isolated 20x20 synthetic mosaic in WebKit."""
import argparse
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from desktop_archive import run_window
from desktop_appearance import snapshots
from test_result_assessment import example,book,inspect,proof,diag,raster


def multi():
    # Rendering-only fixture. No stereo, calibration or real task involved.
    dem=book("dem",98,mode="terrain_fusion",fusion=dict(stereo=raster(71),fill=dict(interpolation=5,lola=20),
             reviewed=dict(nac=1,shadowcam=1),direct=69))
    check=dict(step="final",n=20,total=20,orbits=1,rmse=.8,purpose="check",status="held_out",
               repeated=False,related=[])
    z=inspect(dem,diag(fill=25,conflict=2),proof(vertical=[check]))
    dom=inspect(book("dom_fusion",100,display=dict(eligible=raster(90),counts=dict(fallback=10))))
    single=inspect(book("ortho",98),diag(neighbour=2))
    return [dict(p,id=k,label=label) for p,k,label in (
        (z,"merged","高程"), (dom,"display","判读镶嵌"), (single,"o2","第二幅正射"))]


def check(root,opts):
    import gi
    gi.require_version("Gtk", "3.0")
    gi.require_version("WebKit2", "4.1")
    from gi.repository import Gtk, WebKit2

    service,tid,rid=example(root)
    try:
        service.basemaps.save_preferences({"source":"2k","opacity":1.0,"show_grid":True})
        before=service.production.list(tid).get("versions")
        Gtk.Settings.get_default().set_property("gtk-application-prefer-dark-theme",opts.dark)
        size,add=Gtk.Window.set_default_size,Gtk.Window.add
        def view(w,child):
            if isinstance(child,WebKit2.WebView):
                child.get_settings().set_zoom_text_only(True)
                child.set_zoom_level(opts.zoom)
            add(w,child)
        capture,errors=snapshots(opts.capture) if opts.capture else (None,[])
        forbidden=AssertionError("只读诊断不应发起生产、下载或访问在线底图")
        with (patch.object(Gtk.Window,"set_default_size",lambda w,a,b:size(w,opts.width,opts.height)),
              patch.object(Gtk.Window,"add",view),
              patch.object(service.production,"start",side_effect=forbidden) as prod,
              patch.object(service.tiles,"tile",side_effect=forbidden) as tiles):
            state=run_window(service,dict(task=tid,run=rid,examples=multi()),capture,
                             script_name="desktop_result_assessment.js",timeout=45)
            prod.assert_not_called()
            tiles.assert_not_called()
        assert not errors,errors
        assert service.production.list(tid).get("versions")==before
        print("成图诊断、定位、过期回执和任务切换", state)
    finally:
        service.results.close()


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--dark",action="store_true")
    p.add_argument("--width",type=int,default=1024)
    p.add_argument("--height",type=int,default=720)
    p.add_argument("--zoom",type=float,default=1.)
    p.add_argument("--capture",type=Path)
    with TemporaryDirectory(prefix="pwb-diagnosis-") as wd,patch.dict(os.environ,HOME=wd,ISISDATA="",WORKBENCH_RENDERER="software"):
        check(Path(wd),p.parse_args())
