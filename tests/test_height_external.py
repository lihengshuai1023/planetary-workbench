"""Very small synthetic external surveys, no camera data or external files."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from planetary_workbench import height_check, height_external, laser, production_derived, result_report
from planetary_workbench.domain import rectangle, ValidationError
from planetary_workbench.production_grid import make_grid
from test_production_rasters import PREFIX, run_gdal
from test_meridian_regions import AVAILABLE


FIXTURE=r"""
import sys,json
import numpy as np
from osgeo import gdal
gdal.UseExceptions()
req=json.loads(sys.argv[1])
sys.path.insert(0,req["code"])
import height_residuals as h,result_spots
g=req["grid"]
ds=h.tr.layer("dem.tif",g,"dem","test")
z=np.full((g["height"],g["width"]),20.)
h.tr.write(ds,0,0,z,np.ones_like(z,bool))
ds=None
r=h.evaluate(req)["validation"]
assert r["status"]=="external_samples" and r["absolute"]=="not_evaluated" and r["meets_sample_target"]
assert abs(r["layers"][0]["stats"]["rmse"]-2)<1e-8
assert abs(r["layers"][0]["stats"]["bias"]-2)<1e-8
pair=result_spots.compare(dict(tables=[dict(path="spot-residuals.csv")]*2,n=2,orbits=2,purpose="check",diameter=0))
assert pair["external"] and pair["layers"][0]["common"]==2
assert gdal.Open("mean-height-residual.tif").GetMetadataItem("RESIDUAL_DEFINITION")=="DEM-EXTERNAL"
assert abs(r["external"]["max_projected_sigma_m"]-.2)<1.e-6
req["validation"]["target_m"]=.1
assert h.evaluate(req)["validation"]["meets_sample_target"] is None
req["validation"]["target_m"]=3
for field,value,state in [("related",["shared"],"correlated"),("repeated",True,"reused")]:
    req["validation"][field]=value
    a=h.evaluate(req)["validation"]
    assert a["status"]==state and a["meets_sample_target"] is None
print(json.dumps(r))
"""


@unittest.skipUnless(AVAILABLE,"需要空间组件")
class External(unittest.TestCase):
    def setUp(self):
        root=tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root=Path(root.name)
        self.tid="a"*32
        self.region=rectangle(dict(west=-.01,east=.01,south=-.01,north=.01))
        self.task=dict(revision=1,id=self.tid,region=self.region)
        store=SimpleNamespace(data_dir=self.root,get_task=lambda tid:self.task)
        self.l=laser.Laser(SimpleNamespace(store=store))
        self.body=dict(revision=1,source="模拟",version="v1",independent=True,
                       frame="MOON_ME_DE421",reference="sphere_1737400",
                       csv=",".join(height_external.HEADER)+"\nA,G,0,0,18,1,0.2\nB,H,.002,.002,18,1,0.2\nC,I,1,1,18,1,0.2\n")
        self.item=self.l.submit(self.tid,"external",self.body)
        self.grid=make_grid(self.region,30)
        self.opts=production_derived.options(dict(mode="height_check",parent_id="b"*32,step_id="dem",external=True,
            collection=self.item["id"],reviewed=self.item["frozen"],purpose="check",confirm_final=True))
        self.folder,self.data,self.proof=height_check._proof(self.root,self.tid,self.opts,self.region,self.grid)

    def test_isolation_history_and_receipts(self):
        self.assertEqual(self.l.history(self.tid)["surveys"],[self.item])
        self.assertEqual(self.l.history(self.tid)["collections"],[])
        self.assertEqual(self.proof["outside"],1)
        self.assertEqual(self.proof["orbits"],2)
        self.assertEqual(self.l.submit(self.tid,"external",self.body),self.item)
        self.assertFalse(self.l.submit(self.tid,"external",dict(self.body,version=""))["independent"])
        self.assertFalse(height_external.exposure(self.root,self.data,"A"))
        height_external.exposure(self.root,self.data,"A",True)
        for row in [dict(id="C",group="J"),dict(id="D",lon=.003)]:
            altered=dict(self.data,points=[self.data["points"][0]|row])
            self.assertTrue(height_external.exposure(self.root,altered,"B"))
            with self.assertRaises(ValidationError):
                height_external.exposure(self.root,altered,"B",True)
        reasons=height_external.lineage(self.root,dict(task_id=self.tid,options={},camera_solution=None),self.data)
        self.assertTrue(any("控制网" in r for r in reasons))
        self.task["region"]=None
        self.assertTrue(self.l.history(self.tid)["surveys"][0]["previous"])

    def test_bad_datum_duplicates_and_tampering(self):
        for change in (dict(frame="Earth"),dict(reference="km"),dict(revision=2),
                       dict(csv=self.body["csv"]+"D,J,0,0,18,1,0.2\n"),
                       dict(csv=self.body["csv"].replace("18,1","1737418,1"))):
            with self.assertRaises(ValidationError):
                self.l.submit(self.tid,"external",self.body|change)
        for change in [dict(diameter_m=1),dict(purpose="tune",confirm_final=False),dict(confirm_final=False)]:
            with self.assertRaises(ValidationError):
                production_derived.options(self.opts|change)
        path=self.folder/"survey.json"
        path.write_text(path.read_text().replace('18.0','19.0'))
        with self.assertRaises(ValidationError):
            height_check._proof(self.root,self.tid,self.opts,self.region,self.grid)

    def test_queued_assessment_checks_before_reveal(self):
        run=self.root/"production"/self.tid/("c"*32)
        run.mkdir(parents=True)
        work=run/"work"
        work.mkdir()
        ctx=SimpleNamespace(work=work,run=run,opts=self.opts,save=lambda **kw:None)
        source=dict(task_id=self.tid,grids=dict(dem=self.grid),options={},camera_solution=None)
        result=dict(unit="m",height_reference="sphere_1737400")
        state=dict(status="succeeded",completed=[dict(id="dem",kind="dem",result=result)])
        def make():
            spec=dict(id="m",role="product",sha256="a"*64)
            catalog=SimpleNamespace(store=self.l.store)
            with (patch.object(production_derived,"registered",return_value=spec),
                  patch.object(production_derived,"freeze_parent",return_value=dict(files=[spec]))):
                p=height_check.prepare(catalog,self.task,{},self.opts,run,state,source,[])
            return dict(p,options=self.opts,task_id=self.tid,region=self.region)
        ctx.plan=make()
        self.assertTrue(ctx.plan["validation"]["related"])
        self.assertFalse(ctx.plan["validation"]["repeated"])
        self.assertFalse(height_external.exposure(self.root,self.data,"other"))
        payload,script=height_check.request(ctx,{"m":"dem.tif"})
        self.assertTrue(height_external.exposure(self.root,self.data,"other"))
        self.assertTrue((work/"spots.csv").is_file())
        self.assertEqual(payload["laser"]["kind"],"external")
        self.assertEqual(script,"height_residuals.py")
        self.assertFalse(make()["validation"]["repeated"])
        self.opts=dict(self.opts,alert_m=3)
        self.assertTrue(make()["validation"]["repeated"])

    @unittest.skipUnless(PREFIX,"需要 GDAL")
    def test_dem_sampling_same_points_and_eligibility(self):
        height_external.export(self.data,self.root/"spots.csv")
        req=dict(grid=self.grid,options=self.opts,code=str(Path(height_check.__file__).parent),run_id="test",
                 laser=self.proof,files=dict(product="dem.tif"),layers=[dict(role="product",label="DEM")],
                 validation=dict(related=[],repeated=False,target_m=3))
        r=json.loads(run_gdal(self.root,PREFIX,FIXTURE,json.dumps(req)))
        published=result_report.validation(r)
        self.assertTrue(published["meets_sample_target"])
        self.assertEqual(published["external"]["outside"],1)
        self.assertNotIn("模拟",str(published))
