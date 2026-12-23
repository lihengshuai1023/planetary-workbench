"""在临时工作台验证数据管理页面，所有源文件和可删除缓存均来自夹具。"""
from pathlib import Path
from unittest.mock import patch

from desktop_archive import WorkbenchService, run_window
from test_production import shadow
from test_data_cleanup import DataCleanupTests
from test_run_scratch import lost
from planetary_workbench import auxiliary_files
from planetary_workbench.auxiliary_files import CAL_FILES


def main(capture=None):
    fixture = DataCleanupTests()
    fixture.setUp()
    try:
        root = fixture.root
        service = WorkbenchService(root)
        service.basemaps.save_preferences({"source": "2k", "opacity": 1.0, "show_grid": True})
        task = service.store.create_task({"name": "南极 · ShadowCam"})
        (root / "tools/bin").mkdir(parents=True)
        data = root / "ISIS_DATA"
        (data / "base/kernels/lsk").mkdir(parents=True)
        (data / "base/kernels/lsk/naif0012.tls").write_text("calibration fixture")
        (data / "base/kernels/lsk/kernels.0001.db").write_text("End")
        service.dependencies.configure({"prefix": str(root / "tools"), "isisdata": str(data)})
        other = root / "新数据"
        (other / "kplo/calibration").mkdir(parents=True)
        for filename in CAL_FILES:
            (other / "kplo/calibration" / filename).write_text("1,2")
        image = shadow(root / "M013142801SE.cub")
        service.catalog.import_path(task["id"], str(image))
        product = service.catalog.references(task["id"])[0]
        service.catalog.select_one(task["id"], product["id"], True)
        tile = fixture.tile(days=70)
        abandoned, scratch = lost(root, task["id"])
        # 首次仅能找到一项，复查时远端才列出剩余定标文件。模拟工具只写入临时文件。
        listing = {name: len(name) for name in CAL_FILES}
        config = root / "tools/etc/isis/rclone.conf"
        config.parent.mkdir(parents=True)
        config.write_text("offline")
        tool = root / "tools/bin/rclone"
        tool.write_text("""#!/usr/bin/python3 -B
import sys
from pathlib import Path
action, source, target = sys.argv[-3:]
assert action == 'copyto' and source.startswith('kplo:calibration/')
name = source.split('/')[-1]
Path(target).write_text(name)
with Path(__file__).with_name('downloads.log').open('a') as log:
    print(name, file=log)
""")
        tool.chmod(0o700)
        options = dict(task=task["id"], root=str(other), original=str(data), missing=len(CAL_FILES))
        with (patch.object(auxiliary_files, "remote_files",
                           side_effect=[{CAL_FILES[0]: listing[CAL_FILES[0]]}, listing]) as lookup,
              patch.object(service.tiles, "tile", side_effect=AssertionError("禁止真实下载瓦片"))):
            result = run_window(service, options, capture, script_name="desktop_data.js")
        assert lookup.call_count == 2
        assert all(c.args == (root / "tools", "kplo/calibration") for c in lookup.call_args_list)
        downloaded = tool.with_name("downloads.log").read_text().splitlines()
        assert downloaded[0] == CAL_FILES[0] and sorted(downloaded) == sorted(CAL_FILES)
        current = Path(service.dependencies.profile()["isisdata"])
        assert current != data
        assert all((current / "kplo/calibration" / name).read_text() == name for name in CAL_FILES)
        assert not tile.exists() and image.is_file() and (other / "kplo/calibration/radiance.csv").exists()
        assert not scratch.exists() and (abandoned / "pending/keep.tif").exists()
        assert (abandoned / "results/keep.tif").exists()
        print("桌面离线数据管理回归通过", result)
    finally:
        fixture.doCleanups()


if __name__ == "__main__":
    main()
