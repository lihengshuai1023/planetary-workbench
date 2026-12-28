"""Offline checks for the lab scripts. No real task or production worker is used."""
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
import runpy
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import lunar_joint
import lunar_split
from test_production_rasters import PREFIX, run_gdal


class AcceptanceChecks(unittest.TestCase):
    def setUp(self):
        self.job = dict(id="solution", task_id="task", run_id="net", version="v2", status="succeeded",
                        options={"mode": "joint"}, network_sha256="network", solution_sha256="solution-hash")
        self.api = Mock()
        binding = {k: self.job[k] for k in ("run_id", "version", "id", "solution_sha256")}
        self.api.detail.return_value = dict(self.job, binding=binding, stale=False)

    def test_match_exact_network_and_version(self):
        wrong = [dict(self.job, **change) for change in (dict(run_id="other"), dict(version="v1"),
                 dict(task_id="other"), dict(options={"mode": "sensor"}), dict(status="failed"))]
        args = self.api, "task", "net", "v2", "joint"
        self.api.history.return_value = wrong
        with self.assertRaisesRegex(ValueError, "没有匹配"):
            lunar_joint.verified_solution(*args)
        self.api.detail.assert_not_called()
        self.api.history.return_value = wrong + [self.job]
        self.assertEqual(lunar_joint.verified_solution(*args)[0], self.job)
        self.api.detail.return_value["binding"]["version"] = "v1"
        with self.assertRaisesRegex(ValueError, "不一致"):
            lunar_joint.verified_solution(*args)

    def test_split_rejects_different_measurements_before_using_residuals(self):
        app = Mock(adjustments=self.api)
        self.api.history.return_value = [self.job]
        app.control.history.return_value = [dict(id="net", status="succeeded", guided=True,
                                                versions=[dict(id="v2", sha256="different")])]
        app.control.detail.return_value = dict(version="v2", stale=False, overrides={},
            summary=dict(connected=True, reviewed=dict(fit=2, tune=1, check=1)))
        with patch.object(lunar_split, "WorkbenchService", return_value=app), \
             patch.object(lunar_split, "document", return_value={"task": "task"}), \
             self.assertRaisesRegex(ValueError, "摘要"):
            lunar_split.verify(Path("."), SimpleNamespace(run="net", start=False))
        self.api.export.assert_not_called()

    def test_missing_crater_fixtures(self):
        with tempfile.TemporaryDirectory() as root, patch.object(sys, "argv", ["crater", root]), \
             redirect_stderr(StringIO()) as error, self.assertRaises(SystemExit) as caught:
            runpy.run_module("lunar_crater_pixels", run_name="__main__")
        self.assertEqual(caught.exception.code, 2)
        self.assertIn("result.json", error.getvalue())

    @unittest.skipUnless(PREFIX, "需要配套 GDAL 科研解释器")
    def test_raster_inputs_and_comparisons(self):
        with tempfile.TemporaryDirectory() as root:
            out = run_gdal(root, PREFIX, RASTER_CHECK, Path(__file__).resolve().parent)
        self.assertIn("equal 4 values in 1 TIFFs", out)
        self.assertIn("shadow/clear_view not evaluated", out)


RASTER_CHECK = """
from pathlib import Path
from contextlib import redirect_stderr
from io import StringIO
import sys, runpy, json
from osgeo import gdal, osr
sys.path.insert(0,sys.argv[1])
import lunar_rework_compare as audit
from lunar_transition import check_edges
import numpy as np

empty=dict(before=None,after=None,edges=0,increased=0,reduced=0,changed=0)
counts=dict(edges=0,worse=0,over32=0)
z=np.array([1.,2.])
valid=np.array([True,False])
check_edges(empty,counts,z,np.array([1.,0.]),valid)
for summary,values in [(empty,z+1),(dict(empty,after=dict(over32=0)),z)]:
    try:
        check_edges(summary,counts,z,values,valid)
    except AssertionError:
        pass
    else:
        raise AssertionError("无跨源接缝时不可修改有效值或提供跳变统计")
check_edges(dict(empty,edges=1,after=dict(over32=1)),dict(counts,edges=1,over32=1),z,z+1,valid)

def run(script,*args):
    sys.argv=[script, ".", *args]
    runpy.run_module(script,run_name="__main__")

def reject(fn,text):
    with redirect_stderr(StringIO()) as error:
        try:
            fn()
        except (SystemExit,ValueError) as exc:
            assert text in str(exc)+error.getvalue(), (exc,error.getvalue())
        else:
            raise AssertionError(text)

reject(lambda: run("lunar_rematch_check"), "fixtures")
reject(lambda: audit.compare({},{},{}), "图层为空")
def dump(p,obj):
    p.write_text(json.dumps(obj))
def make(name,value,dtype=gdal.GDT_Byte):
    ref=dict(task="task",id=name,hash="same-settings")
    dump(Path(name+".json"),ref)
    root=Path("app/production/task")/name
    folder=root/"results/display"
    folder.mkdir(parents=True)
    dump(root/"snapshot.json",dict(steps=[dict(id="display")],options=dict(mode="dom_fusion"),
                                  grids=dict(output=dict(width=2,height=2))))
    dump(root/"state.json",dict(id=name,task_id="task",hash=ref["hash"],status="succeeded"))
    dump(folder/"step.json",dict(files=[dict(name="out.tif",role="product")]))
    path=folder/"out.tif"
    ds=gdal.GetDriverByName("GTiff").Create(str(path),2,2,1,dtype)
    crs=osr.SpatialReference()
    crs.SetGeogCS("Moon","Moon","Moon",1737400,0)
    ds.SetSpatialRef(crs)
    ds.SetGeoTransform([0,1,0,0,0,-1])
    ds.GetRasterBand(1).Fill(value)
    ds=None
    return path

left,right=make("a",1),make("b",1)
def pair(label):
    run("lunar_rework_compare","a","--reference",label)
pair("b")
Path("alias.json").write_bytes(Path("a.json").read_bytes())
reject(lambda: pair("alias"),"同一运行")
alias=Path("linked.tif")
alias.hardlink_to(left)
reject(lambda: audit.compare({"p":left},{"p":alias},{}),"同一组")
dump(right.parent/"step.json",dict(files=[]))
reject(lambda: pair("b"),"没有可对照")
make("different",2)
try:
    pair("different")
except AssertionError:
    pass
else:
    raise AssertionError("different values were accepted")

# 日照估算可以单独运行。不得要求通视层，也不能把未检查的通视算作无遮挡。
import lunar_sun
solar={"positions":2,"checked":2,"codes":{"lit":1},"counts":{"lit":4}}
frozen=dict(steps=[dict(kind="ortho",id="o",index=0)],images=[dict(product_id="test")],
            options=dict(sun_m=60,trace_m=0))
artifacts={name:str(make(name,1)) for name in ("product","illumination","sun_margin")}
artifacts["support"]=str(make("support",0,gdal.GDT_UInt16))
base=Path(artifacts["product"]).parent
dump(base/"step.json",dict(files=[],result=dict(terrain_support=dict(available=4,solar=solar))))
(base/"sun-samples.csv").write_text("ephemeris_time_s,sun_x_m,sun_y_m,sun_z_m\\n0,150000000000,0,0\\n1,150000000000,0,0\\n")
grid=dict(width=2,height=2,extent=[0,-2,2,0],resolution_m=1,wkt=gdal.Open(artifacts["product"]).GetProjection())
layers={"o/"+k:v for k,v in artifacts.items()}
lunar_sun.solar_checks(frozen,layers,grid)
try:
    lunar_sun.solar_checks(frozen,dict(layers,**{"o/visibility":layers["o/product"]}),grid)
except AssertionError:
    pass
else:
    raise AssertionError("unexpected visibility layer was accepted")
"""
