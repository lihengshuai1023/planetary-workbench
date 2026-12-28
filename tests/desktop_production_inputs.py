"""临时月球 GeoTIFF。跨窗口核对输入、格距与实际检查快照，不启动生产或下载。"""

import os
import tempfile
from pathlib import Path
from unittest.mock import patch

from desktop_archive import run_window
from planetary_workbench import production_draft, production_targets
from planetary_workbench.domain import ValidationError
from test_production_rasters import prepare, run_gdal


def main():
    prefix = os.environ["PLANETARY_TEST_GDAL_PREFIX"]
    with tempfile.TemporaryDirectory() as tmp, patch("urllib.request.urlopen", side_effect=AssertionError("offline")):
        root = Path(tmp)
        service, tid, ids = prepare(root, prefix)
        service.basemaps.save_preferences({"source": "2k", "opacity": 1.0, "show_grid": True})
        production_targets.save(service.store, tid,
                                dict(version=0, settings=production_targets.presets()["standard"]["values"]))
        run_gdal(root, prefix, """
from osgeo import gdal
gdal.UseExceptions()
raster = gdal.GetDriverByName("GTiff").CreateCopy("middle.tif", gdal.Open("left.tif"))
raster.GetRasterBand(1).Fill(17)
raster = None
""", "")
        service.catalog.import_path(tid, str(root / "middle.tif"), imported_ids=ids)
        for key in ids:
            service.catalog.inspect_raster(tid, key, prefix)
        service.catalog.select_all(tid, True)
        bad = root / "bad.tif"
        bad.write_bytes(b"invalid TIFF header")
        invalid = []
        service.catalog.import_path(tid, str(bad), imported_ids=invalid)
        try:
            service.catalog.inspect_raster(tid, invalid[0], prefix)
        except ValidationError:
            pass
        assert any(row["raster_read_error"] for row in service.catalog.references(tid))
        # 目录允许保留异常引用。进入镶嵌时不得把它加入处理草稿。
        service.catalog.select_all(tid, True)
        with (patch.object(service.production, "start", side_effect=AssertionError("禁止运行")),
              patch.object(service.transfers, "start", side_effect=AssertionError("禁止下载"))):
            for stage in ("write", "read"):
                if stage == "read":
                    late = root / "late.tif"
                    late.write_bytes(b"invalid TIFF header")
                    service.catalog.import_path(tid, str(late))
                result = run_window(service, dict(task=tid, stage=stage),
                                    script_name="desktop_production_inputs.js", timeout=30)
                print(result)
                saved = production_draft.load(service.store, tid)
                assert not saved["invalid"]
                assert [row[0] for row in saved["form"]["order"]] == [ids[0], ids[2]]
                assert saved["form"]["grid"] == {"image": "7.5", "dem": "15"}
        assert not service.production.list(tid)["items"]


if __name__ == "__main__":
    main()
