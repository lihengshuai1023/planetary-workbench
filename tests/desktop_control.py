"""在临时任务中对三种单波段影像和一景纯色影像运行控制网桌面回归。"""
from pathlib import Path
import subprocess
import tempfile

from desktop_archive import WorkbenchService, run_window
from test_control_match import BUILD, child_environment


def main(capture=None):
    with tempfile.TemporaryDirectory() as folder:
        root=Path(folder)
        service=WorkbenchService(root/"app")
        service.basemaps.save_preferences({"source":"2k","opacity":1.0,"show_grid":True})
        tid=service.store.create_task({"name":"月球同名点检查"})["id"]
        other=service.store.create_task({"name":"空白任务"})["id"]
        cubes=service.store.create_task({"name":"双景平差接口"})["id"]
        prefix=service.environment()["selected_prefix"]
        env=child_environment(prefix)
        env.update(HOME=folder,TMPDIR=folder,GDAL_PAM_ENABLED="NO",PROJ_NETWORK="OFF")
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
    main()
