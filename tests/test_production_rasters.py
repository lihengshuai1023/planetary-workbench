"""独立临时库中使用真实 GDAL，像元与几何均为明确构造的测试数据。"""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from test_production import wait_for
from test_shapefiles import AVAILABLE

from planetary_workbench.dependencies import child_environment
from planetary_workbench.domain import ValidationError, rectangle
from planetary_workbench.production_grid import make_grid
from planetary_workbench.service import WorkbenchService

PREFIX = os.environ.get("PLANETARY_TEST_GDAL_PREFIX")
REGION = {
    "kind": "polygon",
    "vertices": [[-0.01, -0.01], [0.01, -0.01], [0.01, 0.01], [-0.01, 0.01]],
    "holes": [[[-0.002, -0.002], [0.002, -0.002], [0.002, 0.002], [-0.002, 0.002]]],
}
BUILD = """from osgeo import gdal
import numpy as np,sys,json
gdal.UseExceptions()
grid=json.loads(sys.argv[1])
for name,value,tag in [('left',-4,'ortho'),('right',12,'ortho'),('empty',-9999,'ortho'),
                       ('wrong',0,'geometry'),('elevation',20,'dem')]:
    ds=gdal.GetDriverByName('GTiff').Create(name+'.tif',grid['width'],grid['height'],1,gdal.GDT_Float32)
    ds.SetGeoTransform([grid['extent'][0],30,0,grid['extent'][3],0,-30])
    ds.SetProjection(grid['wkt'])
    ds.SetMetadataItem('WORKBENCH_PRODUCT',tag)
    band=ds.GetRasterBand(1)
    band.SetNoDataValue(-9999)
    data=np.full((grid['height'],grid['width']),value,np.float32)
    if name=='left':
        data[:,:3]=-9999
    if name=='right':
        data[:,-3:]=-9999
    band.WriteArray(data)
    ds=None
"""
READ = """from osgeo import gdal
import sys,json
gdal.UseExceptions()
ds=gdal.Open(sys.argv[1])
band=ds.GetRasterBand(1)
values=band.ReadAsArray()
y,x=[n//2 for n in values.shape]
print(json.dumps([float(values[y,x])==band.GetNoDataValue() or abs(float(values[y,x]))>1e29,
    float(values[y,1]),float(values[y,4]),float(values[y,-2]),ds.GetMetadataItem("WORKBENCH_PRODUCT"),
    ds.GetSpatialRef().GetSemiMajor()]))
"""


def run_gdal(root, prefix, code, arg):
    env = child_environment(prefix)
    env.update(HOME=str(root), TMPDIR=str(root), GDAL_PAM_ENABLED="NO", PROJ_NETWORK="OFF")
    return subprocess.check_output(
        [str(Path(prefix) / "bin/python"), "-I", "-B", "-c", code, str(arg)],
        cwd=root,
        env=env,
        timeout=20,
        text=True,
    )


def prepare(root, prefix):
    service = WorkbenchService(root / "state")
    service.dependencies.configure({"prefix": str(prefix), "isisdata": None})
    task = service.store.create_task({"name": "极区与月球成果测试"})
    tid = task["id"]
    task = service.store.update_task(tid, {"revision": 1, "task": {"name": "月球 DOM"}, "region": REGION})
    grid = make_grid(task["region"], 30)
    run_gdal(root, prefix, BUILD, json.dumps(grid))
    for name in ("left", "right"):
        service.catalog.import_path(tid, str(root / (name + ".tif")))
    ids = [p["id"] for p in service.catalog.references(tid)]
    return service, tid, ids


@unittest.skipUnless(PREFIX and AVAILABLE, "需要已安装 GDAL 的科研环境和区域依赖")
class ProductionRasterTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.service, self.tid, self.ids = prepare(self.root, PREFIX)
        self.jobs = self.service.production
        self.options = {"mode": "mosaic", "image_ids": self.ids, "resolution_m": 30, "confirm_ortho": True}

    def execute(self, **updates):
        opts = self.options | updates
        plan = self.jobs.plan(self.tid, opts)
        self.assertTrue(plan["runnable"], plan["blockers"])
        run = self.jobs.start(self.tid, {"options": opts, "hash": plan["hash"]})
        return wait_for(self.jobs, self.tid, run["id"], timeout=25)

    def test_mosaic_mask_preserves_holes_and_has_correct_overlap_and_order(self):
        for blend, target in (("mean", 4), ("first", -4)):
            with self.subTest(blend=blend):
                state = self.execute(blend=blend)
                self.assertEqual(state["status"], "succeeded", state["error"])
                stats = state["completed"][0]["result"]["raster"]
                self.assertEqual(stats["coverage_percent"], 100)
                self.assertLess(stats["area_pixels"], stats["width"] * stats["height"])
                self.assertGreater(stats["overlap_pixels"], 0)
                self.assertEqual(stats["valid_pixels"] + stats["overlap_pixels"], sum(stats["input_pixels"]))
                folder = Path(state["directory"]) / "mosaic"

                def read(filename, base=folder):
                    return json.loads(run_gdal(self.root, PREFIX, READ, base / filename))

                self.assertEqual(read("DOM.tif"), [True, 12, target, -4, "mosaic", 1737400])
                self.assertEqual(read("coverage-count.tif"), [True, 1, 2, 1, "count", 1737400])
                self.assertTrue(self.jobs.preview(self.tid, state["id"], "mosaic").startswith(b"\x89PNG"))
                product = self.jobs.register(self.tid, state["id"], "mosaic")
                record = self.service.catalog.inspect_raster(self.tid, product["product_id"], PREFIX)
                self.assertFalse(record["metadata"]["raster_metadata"]["candidate"])
        state = self.execute(image_ids=self.ids[::-1], blend="first")
        self.assertEqual(state["status"], "succeeded")
        path = Path(state["directory"]) / "mosaic" / "DOM.tif"
        self.assertEqual(json.loads(run_gdal(self.root, PREFIX, READ, path))[2], 12)

    def add(self, name):
        path = self.root / (name + ".tif")
        self.service.catalog.import_path(self.tid, str(path))
        return next(r["id"] for r in self.service.catalog.references(self.tid) if r["path"] == str(path))

    def test_cloud_support_uses_lunar_grid_and_real_point_offset(self):
        templates = []
        for lat in (-89, 0, 89):
            region = rectangle({"west": 19.9, "east": 20.1, "south": lat - 0.01, "north": lat + 0.01})
            templates.append(make_grid(region, 10))
        code = """import json,sys,numpy as np
sys.path.insert(0,json.loads(sys.argv[1])[0])
import production_raster as helper
from osgeo import gdal,ogr,osr
gdal.UseExceptions()
ogr.UseExceptions()
osr.UseExceptions()
for i,grid in enumerate(json.loads(sys.argv[1])[1]):
    lon,lat=map(np.radians,grid['center_lonlat'])
    center=1737400*np.array([np.cos(lat)*np.cos(lon),np.cos(lat)*np.sin(lon),np.sin(lat)])
    # Two local points, one on the other side of the Moon and a null vector.
    path=f'pc{i}.tif'
    d=gdal.GetDriverByName('GTiff').Create(path,4,1,4,gdal.GDT_Float64)
    d.SetMetadataItem('POINT_OFFSET',' '.join(map(str,center)))
    points=np.array([[.1,.1,.1,1],[.2,.2,.2,2],[*(-2*center),3],[0,0,0,0]])
    for j in range(4):d.GetRasterBand(j+1).WriteArray(points[:,j].reshape(1,4))
    d=None
    result=helper.point_cloud(path,grid)
    print(result['valid_pixels'],result['inside_points'])
"""
        source = Path(__file__).resolve().parents[1] / "planetary_workbench"
        data = run_gdal(self.root, PREFIX, code, json.dumps([str(source), templates]))
        self.assertEqual(data.strip().splitlines(), ["3 2"] * 3)

    def test_empty_pixels_are_not_published_as_success(self):
        state = self.execute(image_ids=[self.add("empty")])
        self.assertEqual(state["status"], "failed")
        self.assertIn("有效像元", state["error"])
        self.assertEqual(state["completed"], [])

    def test_mosaic_declared_ortho_cannot_override_known_kind(self):
        with self.assertRaises(ValidationError):
            self.jobs.plan(self.tid, self.options | {"confirm_ortho": False})
        for name in ("wrong", "elevation"):
            pid = self.add(name)
            with self.subTest(name=name), self.assertRaisesRegex(ValidationError, "正射影像"):
                self.jobs.plan(self.tid, self.options | {"image_ids": [pid]})


if __name__ == "__main__":
    unittest.main()
