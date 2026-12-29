"""离线 WebKit 回归。独立窗口与服务端口共用临时任务库。"""

import tempfile
from pathlib import Path
from unittest.mock import patch

from desktop_archive import run_window
from planetary_workbench import production_targets
from planetary_workbench.service import WorkbenchService
from planetary_workbench.production_draft import load


def main():
    with tempfile.TemporaryDirectory() as temp, patch("urllib.request.urlopen", side_effect=AssertionError("offline")):
        root = Path(temp)
        service = WorkbenchService(root)
        service.basemaps.save_preferences({"source": "2k", "opacity": 1.0, "show_grid": True})
        tid = service.store.create_task({"name": "临时草稿"})["id"]
        production_targets.save(service.store, tid,
                                {"version": 0, "settings": production_targets.presets()["standard"]["values"]})
        other = service.store.create_task({"name": "另一个任务"})["id"]
        ids = []
        for name in ("left.cub", "right.cub"):
            path = root / name
            path.write_bytes(b"CUB")
            service.catalog.import_path(tid, str(path), imported_ids=ids)
        for stage in ("write", "missing", "relink", "read"):
            service = WorkbenchService(root)
            if stage == "missing":
                service.catalog.select_all(tid, True)
                (root / "left.cub").rename(root / "missing.cub")
            fixture = {"task": tid, "other": other, "stage": stage}
            if stage == "relink":
                service.catalog.unlink(tid, [ids[0]])
                fixture["original"] = str(root / "left.cub")
                assert load(service.store, tid)["invalid"] == [ids[0]]
            run_window(service, fixture, script_name="desktop_production_draft.js", timeout=15)
            saved = load(service.store, tid)
            if stage == "missing":
                assert saved["invalid"] == [ids[0]]
                (root / "missing.cub").rename(root / "left.cub")
                service.catalog.select_all(tid, False)
            elif stage in ("write", "relink"):
                assert saved["invalid"] == []
                assert [r[0] for r in saved["form"]["order"]] == ids[::-1]
                assert saved["form"]["values"]["res"] == "7"
            else:
                assert saved["form"] is None
            assert load(service.store, other)["form"] is None
            assert not service.production.list(tid)["items"]
        print("WebKit 处理草稿离线重开通过")


if __name__ == "__main__":
    main()
