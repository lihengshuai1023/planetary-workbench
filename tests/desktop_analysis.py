"""隔离任务中的检索、本地像对选择和真实地形预览。"""
import tempfile
from pathlib import Path
from desktop_archive import run_window
from test_terrain_analysis import setup_dem, PREFIX
from test_stereo_pairs import search, add_local


def main(capture=None):
    if not PREFIX:
        raise SystemExit("请设置 PLANETARY_TEST_GDAL_PREFIX")
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp)
        service,tid,_=setup_dem(root,PREFIX)
        service.basemaps.save_preferences({"source":"2k","opacity":1.0,"show_grid":True})
        search(service,tid)
        add_local(service,tid,root,False)
        result=run_window(service,dict(task=tid),capture,script_name="desktop_analysis.js")
        print("桌面观测分析回归通过",result)


if __name__=="__main__":
    main()
