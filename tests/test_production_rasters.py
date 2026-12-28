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


def run_gdal(root, prefix, code, arg, *, timeout=20):
    env = child_environment(prefix)
    env.update(HOME=str(root), TMPDIR=str(root), GDAL_PAM_ENABLED="NO", PROJ_NETWORK="OFF")
    return subprocess.check_output(
        [str(Path(prefix) / "bin/python"), "-I", "-B", "-c", code, str(arg)],
        cwd=root,
        env=env,
        timeout=timeout,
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

    def test_buffer_crop_preserves_heights_and_real_resampling(self):
        """同格距外扩裁切应保持原值，非整数偏移和真正的缩放仍要插值。"""
        from planetary_workbench.production_grid import interpolation_grid, polar_projection
        grid = make_grid(rectangle(dict(west=15.303,east=15.323,south=-9.625,north=-9.605)),4)
        polar = dict(grid,wkt=polar_projection("south")[2])
        code = """
import sys,json,runpy
import numpy as np
from osgeo import gdal
gdal.UseExceptions()
path,pairs=json.loads(sys.argv[1])
geo=runpy.run_path(path)
for k,(grid,large) in enumerate(pairs):
    rows,cols=large['height'],large['width']
    yy,xx=np.indices((rows,cols))
    data=((yy*29+xx*157)%139).astype(np.float32)
    data[21,25]=-9999
    name=f"source{k}.tif"
    ds=gdal.GetDriverByName("GTiff").Create(name,cols,rows,1,gdal.GDT_Float32)
    ds.SetGeoTransform(geo["geotransform"](large))
    ds.SetProjection(large["wkt"].replace("D_Moon_2000","D_MOON").replace("Moon 2000","GCS_MOON"))
    ds.GetRasterBand(1).SetNoDataValue(-9999)
    ds.GetRasterBand(1).WriteArray(data)
    ds=None
    target=geo['align'](name,grid,f"crop{k}")
    h,w=grid['height'],grid['width']
    values,mask=geo['pixels'](target,(0,0,w,h))
    raw=data[4:-4,4:-4]
    assert np.array_equal(mask,raw!=-9999)
    assert np.array_equal(values[mask],raw[mask]),np.max(np.abs(values[mask]-raw[mask]))
    west,south,east,north=grid["extent"]
    shifted=dict(grid,extent=[west+2,south,east+2,north])
    interp=geo['align'](name,shifted,f"shift{k}").ReadAsArray()
    assert np.allclose(interp[5:10,:-1],(raw[5:10,:-1]+raw[5:10,1:])/2)
    src=geo["open_raster"](name)
    assert geo["_aligned_warp"](src,pairs[1-k][0]) is None
    coarse=dict(grid,width=w//2,height=h//2,extent=[west,north-8*(h//2),west+8*(w//2),north])
    scales=geo["_aligned_warp"](src,coarse)["warpOptions"]
    assert scales==["XSCALE=0.5","YSCALE=0.5"],scales
    old=geo['align'](name,grid,f"old{k}",legacy=True)
    ref=gdal.Warp(f"ref{k}.vrt",src,format="VRT",dstSRS=grid["wkt"],width=w,height=h,
                  outputBounds=grid["extent"],outputType=gdal.GDT_Float32,dstNodata=geo["NODATA"],
                  resampleAlg="bilinear",errorThreshold=0.0,multithread=False,warpMemoryLimit=64)
    assert np.array_equal(old.ReadAsArray(),ref.ReadAsArray())
"""
        source=Path(__file__).resolve().parents[1]/"planetary_workbench/production_raster.py"
        run_gdal(self.root,PREFIX,code,json.dumps([str(source),[(g,interpolation_grid(g)) for g in (grid,polar)]]))

    def test_legacy_alignment_reproduces_old_snapshot_only_for_resume(self):
        from planetary_workbench.production_plan import make_plan
        from planetary_workbench.auditstate import fingerprint
        new=self.jobs.plan(self.tid,self.options)
        self.assertEqual(new["snapshot"]["raster_alignment"],"pixel_spacing_v1")
        old=make_plan(self.service.catalog,self.service.dependencies.report(),self.tid,self.options,legacy_alignment=True)
        frozen=new["snapshot"].copy()
        frozen.pop("raster_alignment")
        self.assertEqual(old["hash"],fingerprint(frozen))
        self.assertNotEqual(old["hash"],new["hash"])

    def test_mosaic_uses_actual_input_dimensions_for_preflight_time(self):
        import math
        from planetary_workbench import production_targets as targets
        from planetary_workbench.auditstate import fingerprint
        settings=targets.presets()["standard"]["values"]|dict(dom_m=60,seconds_per_mpx=3600)
        record=targets.save(self.service.store,self.tid,dict(version=0,settings=settings))
        opts=self.options|dict(resolution_m=60,target_version=record["version"])
        plan=self.jobs.plan(self.tid,opts)
        self.assertTrue(plan["runnable"],plan["blockers"])
        # Inputs were made at 30 m. The output is coarser and has a hole.
        grid=make_grid(self.service.store.get_task(self.tid)["region"],30)
        mpx=2*grid["width"]*grid["height"]/1e6
        self.assertEqual(plan.get("input_timing"),dict(input_mpx=round(mpx,5),
                                                      estimated_seconds=math.ceil(mpx*3600)))
        self.assertEqual(fingerprint(plan["snapshot"]),plan["hash"])
        self.assertEqual(self.jobs.plan(self.tid,opts)["hash"],plan["hash"])
        self.assertNotIn("input_timing",plan["snapshot"])
        self.assertNotIn("samples",plan["snapshot"]["images"][0])

    def test_mosaic_outside_and_source_tracking(self):
        state = self.execute()
        product = self.jobs.register(self.tid, state["id"], "mosaic")["product_id"]
        meta = self.service.catalog.detail(self.tid, product)["metadata"]
        self.assertEqual(meta["production_source"]["inputs"], self.ids)
        preview = self.service.control.preview(self.tid, dict(ids=[self.ids[0],product]))
        self.assertIn("同源", preview["lineage_warning"])
        with self.service.store.connection() as db:
            db.execute("UPDATE products SET metadata=json_remove(metadata,'$.production_source') WHERE id=?",(product,))
        page=self.service.catalog.page(self.tid)
        old=next(v for v in page["items"] if v["id"]==product)
        self.assertEqual(old["inferred_source"]["inputs"],self.ids)
        self.assertIn("同源",self.service.control.preview(self.tid,dict(ids=[self.ids[0],product]))["lineage_warning"])
        self.service.store.update_task(self.tid, {"revision":2, "task":{"name":"南极"},
            "region":{"kind":"rectangle","bounds":dict(west=-15,east=15,south=-85,north=-75)}})
        self.assertEqual(self.jobs.detail(self.tid,state["id"])["registered_steps"], ["mosaic"])
        with self.assertRaisesRegex(ValidationError, "不相交"):
            self.jobs.plan(self.tid, self.options | dict(resolution_m=500))

    def test_polar_mosaic_check_and_uncertain_bounds_do_not_change_checkpoint(self):
        from unittest.mock import patch
        from planetary_workbench.production_plan import mosaic_overlap
        grid=make_grid(rectangle(dict(west=-15,east=15,south=-85,north=-75)),100)
        native=make_grid(rectangle(dict(west=26.86,east=29.27,south=-89.12,north=-89.08)),100)
        header=dict(wkt=native["wkt"],width=native["width"],height=native["height"],
                    geotransform=[native["extent"][0],100,0,native["extent"][3],0,-100])
        self.assertIs(mosaic_overlap(header,grid),False)
        self.assertIs(mosaic_overlap(header,native),True)
        self.assertIsNone(mosaic_overlap(header|dict(geotransform=None),grid))
        normal=self.jobs.plan(self.tid,self.options)
        with patch("planetary_workbench.production_plan.mosaic_overlap",side_effect=[None,False]):
            uncertain=self.jobs.plan(self.tid,self.options)
        self.assertEqual(normal["hash"],uncertain["hash"])
        self.assertIn("待核验","".join(uncertain["extent_warnings"]))
        self.assertIn("不相交","".join(uncertain["extent_warnings"]))

    def test_unreadable_header_persists_after_file_check(self):
        path=self.root/"unreadable.tif"
        path.write_bytes(b"tiff invalid")
        catalog=self.service.catalog
        catalog.import_path(self.tid,str(path))
        key=next(i["id"] for i in catalog.references(self.tid) if i["path"]==str(path))
        with self.assertRaises(ValidationError):
            catalog.inspect_raster(self.tid,key,PREFIX)
        catalog.check(self.tid,[key])
        self.assertTrue(catalog.detail(self.tid,key)["metadata"]["raster_failure"]["read_error"])
        with self.assertRaisesRegex(ValidationError,"上次读取栅格失败"):
            self.service.control.preview(self.tid,dict(ids=[self.ids[0],key]))

    def test_contributor_boundary_with_two_tiny_rasters(self):
        # Reuse both small fixtures so the bit at input 16 is carried by
        # the second band, also where none of the first 15 slots is valid.
        code = """import json,sys
from osgeo import gdal
gdal.UseExceptions()
args=json.loads(sys.argv[1])
sys.path.insert(0,args["path"])
import production_raster as r
req=dict(grid=args["grid"],kind="mosaic",run_id="two-rasters",blend="mean",
         sources=["left.tif"]*15+["right.tif"],surface="moon",unit="radiance")
stats=r.render(req)
ds=gdal.Open("contributors.tif")
bands=ds.ReadAsArray()
_,rows,cols=bands.shape
print(json.dumps([stats["contributors"]["bands"],bands[:,rows//2,[1,4,cols//2,-2]].tolist()]))
"""
        args=dict(path=str(Path(__file__).resolve().parents[1]/"planetary_workbench"),
                  grid=make_grid(self.service.store.get_task(self.tid)["region"],30))
        self.assertEqual(json.loads(run_gdal(self.root,PREFIX,code,json.dumps(args))),
                         [2,[[0,32767,65535,32767],[1,1,65535,0]]])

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
                self.assertEqual(read("mosaic-contributors.tif"),
                                 [True,2,3 if blend=="mean" else 1,1,"contributors",1737400])
                info=stats["contributors"]
                self.assertEqual(info["blend"],blend)
                self.assertEqual(sum(info["used"]),sum(stats["input_pixels"]) if blend=="mean" else stats["valid_pixels"])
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

    def test_target_checked_on_real_grid_with_hole_and_frozen_after_change(self):
        from planetary_workbench import production_targets as goals
        settings = dict(goals.presets()["standard"]["values"], dom_m=15, max_gap_m2=0, repeat=2)
        version = goals.save(self.service.store, self.tid, dict(version=0,settings=settings))["version"]
        state = self.execute(target_version=version)
        self.assertEqual(state["status"],"succeeded",state["error"])
        goals.save(self.service.store,self.tid,dict(version=version,settings=None))
        state = self.jobs.detail(self.tid, state["id"])
        self.assertEqual(state["target_report"]["settings"], settings)
        report = state["target_report"]["results"][0]
        self.assertTrue(report["gap_ok"])
        self.assertFalse(report["spacing_ok"])
        self.assertIsNone(report["repeat_coverage"])  # 无法确认两块影像为独立观测
        self.assertEqual(report["accuracy_status"], "not_evaluated")
        stats = state["completed"][0]["result"]["raster"]
        self.assertEqual(sum(stats["source_count_histogram"]),stats["area_pixels"])
        self.assertEqual(stats["largest_gap_pixels"],0)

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
    result=helper.point_cloud(path,grid,diagnostics=True)
    counts=gdal.Open("direct-count.tif")
    n=counts.ReadAsArray()
    void=counts.GetRasterBand(1).GetNoDataValue()
    mask=gdal.Open("area.tif").ReadAsArray()>0
    assert np.array_equal(n!=void,mask)
    assert n[mask].sum()==2 and (n[mask]==0).sum()==result["region_cells"]-result["occupied_cells"]
    errors=gdal.Open("ray-error.tif").ReadAsArray()
    assert np.all(errors[n==0]==np.float32(helper.NODATA))
    assert np.isclose((n[mask]*errors[mask]).sum(),3)
    assert result["intersection_m"]["count"]==2 and result["intersection_m"]["mean"]==1.5
    assert result["disparity"]=={}
    counts=None
    print(result['valid_pixels'],result['inside_points'])
"""
        source = Path(__file__).resolve().parents[1] / "planetary_workbench"
        data = run_gdal(self.root, PREFIX, code, json.dumps([str(source), templates]))
        self.assertEqual(data.strip().splitlines(), ["3 2"] * 3)

    def test_preserve_valid_zero_disparity_and_require_camera_grid_provenance(self):
        grid = make_grid(rectangle({"west":19.98,"east":20.02,"south":-89.001,"north":-88.999}),5)
        other = make_grid(rectangle({"west":19.98,"east":20.02,"south":88.999,"north":89.001}),5)
        code = """import sys,json,numpy as np
from pathlib import Path
source,grid,other=json.loads(sys.argv[1])
sys.path.insert(0,source)
from osgeo import gdal,osr
gdal.UseExceptions()
osr.UseExceptions()
import production_raster as helper, map_headers, match_quality
def write(key,values):
    ds=gdal.GetDriverByName("GTiff").Create("run-"+key+".tif",5,1,len(values),gdal.GDT_Float32)
    for i,val in enumerate(values):
        b=ds.GetRasterBand(i+1)
        b.SetNoDataValue(-1)
        b.WriteArray(np.array([val],dtype="f4"))
    ds=None
stats=lambda:match_quality.disparity(".",helper.windows)
write("F",[[0]*5,[0]*5,[1,1,0,1,1]])
write("L-R-disp-diff",[[0,2,99,-1,4]])
assert stats()["filtered"]==4 and stats()["retained_percent"] is None
write("lMask",[[255,255,255,255,0]])
d=stats()
assert d["valid_left"]==4 and d["filtered"]==3 and d["retained_percent"]==75
assert d["left_right_px"]["count"]==2 and d["left_right_px"]["above_one_px"]==1 and d["left_right_px"]["mean"]==1
write("lMask",[[0]*5])
assert stats()["valid_left"]==0 and stats()["left_right_px"] is None
meta=dict(INPUT_IMAGE_FILE="left.cub",CAMERA_MODEL_TYPE="isis",DEM_FILE="terrain.tif",BUNDLE_ADJUST_PREFIX="NONE",
          ADJUSTMENT_TRANSLATION="0,0,0",ADJUSTMENT_QUATERNION="1,0,0,0")
def validate(success,bundle=False,template=grid,**kw):
    ds=helper.make_tiff("proj.tif",grid)
    ds.SetProjection(template["wkt"])
    ds.SetMetadata(dict(meta,**kw))
    ds=None
    try:map_headers.check("proj.tif","left",grid,bundle)
    except ValueError:
        if success:raise
    else:assert success,kw
validate(True)
validate(False,INPUT_IMAGE_FILE="right.cub")
validate(False,DEM_FILE="wrong.tif")
validate(False,template=other)
validate(False,ADJUSTMENT_TRANSLATION="1,0,0")
validate(False,BUNDLE_ADJUST_PREFIX="ba")
Path("ba-left.adjust").write_text("1 2 3 1 0 0 0")
validate(True,True,BUNDLE_ADJUST_PREFIX="ba",ADJUSTMENT_TRANSLATION="1,2,3")
validate(False,True,BUNDLE_ADJUST_PREFIX="ba",ADJUSTMENT_TRANSLATION="1,2,4")
"""
        source = Path(__file__).resolve().parents[1] / "planetary_workbench"
        run_gdal(self.root, PREFIX, code, json.dumps([str(source),grid,other]))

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
