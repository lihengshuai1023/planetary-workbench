"""在临时任务中对三种单波段影像和一景纯色影像运行控制网桌面回归。"""
from pathlib import Path
import subprocess
import tempfile

from desktop_archive import WorkbenchService, run_window
from test_control_match import BUILD, PREFIX, child_environment


def main(capture=None,large=False):
    with tempfile.TemporaryDirectory() as folder:
        root=Path(folder)
        service=WorkbenchService(root/"app")
        service.basemaps.save_preferences({"source":"2k","opacity":1.0,"show_grid":True})
        tid=service.store.create_task({"name":"月球同名点检查"})["id"]
        other=service.store.create_task({"name":"空白任务"})["id"]
        cubes=service.store.create_task({"name":"双景平差接口"})["id"]
        if PREFIX:
            service.dependencies.configure({"prefix":str(PREFIX),"isisdata":None})
        prefix=service.environment()["selected_prefix"]
        env=child_environment(prefix)
        env.update(HOME=folder,TMPDIR=folder,GDAL_PAM_ENABLED="NO",PROJ_NETWORK="OFF")
        if large:
            cmd=BUILD+"""
for i in range(35):
    save(f"view-{i:02}.tif",np.roll(base,-i,axis=1))
"""
            subprocess.run([str(Path(prefix)/"bin/python"),"-I","-B","-c",cmd],cwd=root,env=env,check=True)
            for i in range(35):
                service.catalog.import_path(tid,str(root/f"view-{i:02}.tif"))
            ids=[p["id"] for p in service.catalog.list(tid)]
            service.catalog.select(tid,ids)
            result=run_window(service,{"task":tid,"ids":ids},capture,script_name="desktop_control_large.js",timeout=130)
            print("WebKit 35 景控制网",result)
            return
        subprocess.run([str(Path(prefix)/"bin/python"),"-I","-B","-c",BUILD+'\nsave("second.cub",c)'],
                       cwd=root,env=env,check=True)
        for name in ("原图.tif","dark.cub","nac.img","flat.tif"):
            service.catalog.import_path(tid,str(root/name))
        entries=service.catalog.list(tid)
        assert len(entries)==4
        service.catalog.select(tid,[p["id"] for p in entries])
        for name in ("dark.cub","second.cub"):
            service.catalog.import_path(cubes,str(root/name))
        fixture={"task":tid,"other":other,"pair":[p["id"] for p in entries if p["path"].endswith((".img",".cub"))],
                 "cubes":cubes,"cub_ids":[p["id"] for p in service.catalog.list(cubes)]}
        try:
            result=run_window(service,fixture,capture,script_name="desktop_control.js")
        except RuntimeError:
            for log in root.glob("app/control/*/*/worker.log"):
                print(log.read_text(errors="replace")[-1200:])
            raise
        print("WebKit 控制网 · 单波段 TIFF / CUB / IMG 实际匹配及版本复筛通过",result)


if __name__=="__main__":
    import argparse
    import os
    import gi
    from unittest.mock import patch
    from desktop_appearance import snapshots
    gi.require_version("Gtk","3.0")
    gi.require_version("WebKit2","4.1")
    from gi.repository import Gtk
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture",type=Path)
    parser.add_argument("--width",type=int,default=1320)
    parser.add_argument("--height",type=int,default=900)
    parser.add_argument("--dark",action="store_true")
    parser.add_argument("--large",action="store_true")
    args=parser.parse_args()
    if not Gtk.init_check()[0]:
        raise RuntimeError("需要桌面图形会话")
    size=Gtk.Window.set_default_size
    Gtk.Settings.get_default().set_property("gtk-application-prefer-dark-theme",args.dark)
    capture,failed=snapshots(args.capture) if args.capture else (None,[])
    with (tempfile.TemporaryDirectory() as temp,
          patch.dict(os.environ,WORKBENCH_RENDERER="software",**({"HOME":temp} if PREFIX else {})),
          patch.object(Gtk.Window,"set_default_size",lambda win,w,h:size(win,args.width,args.height))):
        main(capture,args.large)
    assert not failed,failed
