"""独立临时库，使用 ASP 和 GDAL 对两幅小型月球测试地形进行真实桌面回归。"""
import hashlib
import json
import os
from pathlib import Path
import tempfile

from desktop_archive import run_window
from test_production_rasters import prepare, run_gdal


def main(capture=None):
    prefix = os.environ.get("PLANETARY_TEST_ASP_PREFIX")
    if not prefix:
        raise SystemExit("请指定 PLANETARY_TEST_ASP_PREFIX，需包含 ASP 与 GDAL")
    with tempfile.TemporaryDirectory(prefix="desktop-asp-") as folder:
        root = Path(folder)
        service, tid, _ = prepare(root, prefix)
        # 两幅地形高差恒为 5，另一对同纹理影像有 7 像元水平视差。
        run_gdal(root, prefix, """
from osgeo import gdal
import numpy as np
gdal.UseExceptions()
src = gdal.Open("elevation.tif")
for i in (1,2):
    ds = gdal.GetDriverByName("GTiff").CreateCopy(f"terrain{i}.tif", src)
    band = ds.GetRasterBand(1)
    grid = band.ReadAsArray()
    grid[:8,:8] += np.arange(8)*10
    band.WriteArray(grid+5*i)
    ds = None
texture = np.random.default_rng(2058).integers(0,256,(512,520),np.uint8)
for i in (1,2):
    offset = (i-1)*7
    ds = gdal.GetDriverByName("GTiff").Create(f"texture{i}.tif",512,512,1,gdal.GDT_Byte)
    ds.GetRasterBand(1).WriteArray(texture[:,offset:offset+512])
    ds = None
""", "")
        originals = {}
        for name in ("terrain1.tif", "terrain2.tif", "texture1.tif", "texture2.tif"):
            path = root / name
            originals[path] = hashlib.sha256(path.read_bytes()).digest()
            service.catalog.import_path(tid, str(path))
        result = run_window(service, {"task":tid}, capture, script_name="desktop_asp.js")
        files = {v["name"]:v["path"] for job in service.commands.history(tid) for v in job["outputs"]}
        assert Path(files["points-input-001__input-002.match"]).stat().st_size > 16
        run_gdal(root, prefix, """
from osgeo import gdal
import sys,json
import numpy as np
gdal.UseExceptions()
paths = json.loads(sys.argv[1])
shade = gdal.Open(paths["shade.tif"]).ReadAsArray()
diff = gdal.Open(paths["change-diff.tif"]).ReadAsArray()
assert np.ptp(shade) > 0 and np.allclose(diff,5)
""", json.dumps(files))
        assert all(hashlib.sha256(path.read_bytes()).digest() == checksum for path,checksum in originals.items())
        print("WebKit + ASP 实际调参、预设、晕渲、高程差、特征提取与匹配、影像登记及 GDAL 回读通过", result)


if __name__ == "__main__":
    main()
