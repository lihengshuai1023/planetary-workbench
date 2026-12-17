"""真实 ShadowCam 正射影像，经桌面命令库检测后直接匹配。仅使用临时库和影像副本。"""
import os
from pathlib import Path
import shutil
import tempfile

from desktop_archive import WorkbenchService, run_window
from planetary_workbench.production import digest


def main(capture=None):
    pair = os.environ.get("PLANETARY_TEST_YOLO_EXAMPLE")
    if not pair:
        raise SystemExit("请在 PLANETARY_TEST_YOLO_EXAMPLE 指定包含 orthos 的双景样例目录")
    with tempfile.TemporaryDirectory(prefix="desktop-yolo-") as folder:
        root = Path(folder)
        service = WorkbenchService(root / "state")
        service.basemaps.save_preferences({"source":"2k","opacity":1.0,"show_grid":True})
        task = service.store.create_task({"name":"ShadowCam 撞击坑检测与匹配"})["id"]
        sources = {}
        for name in ("M046527657SC.tif", "M046534678SC.tif"):
            image = root/name
            shutil.copyfile(Path(pair)/"orthos"/name, image)
            sources[name] = digest(image)
            service.catalog.import_path(task, str(image))
        result = run_window(service, {"task":task, "images":list(sources)}, capture,
                            script_name="desktop_yolo.js", timeout=130)
        assert all(digest(root/name)==checksum for name,checksum in sources.items())
        runs = {v["name"]:v for v in service.commands.history(task)}
        detected, matched = runs["yolo_crater"], runs["matchcrater"]
        assert matched["params"]["DETECTIONS"] == [detected["id"]]
        assert len(detected["detections"])==2 and all(d["count"]>10 for d in detected["detections"])
        table = service.commands.table(task, matched["id"], "crater-summary.csv")
        assert len(table["rows"])==1 and int(table["rows"][0][-1])>10
        print("WebKit YOLO → MatchCrater 实算通过",detected["message"],matched["message"],result)


if __name__=="__main__":
    main()
