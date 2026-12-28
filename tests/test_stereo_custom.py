"""密集匹配适配器只接受已登记且由用户选定的程序，影像与视差由工作台提供。"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from planetary_workbench import custom_library, stereo_custom
from planetary_workbench.domain import ValidationError
from planetary_workbench.production_plan import options, processing_steps
from planetary_workbench.store import TaskStore

from test_production_rasters import PREFIX, run_gdal
from test_stereo_trial import BASE,IMAGES


class DenseTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.store=TaskStore(self.root/"state")
        self.spec=stereo_custom.example(self.root)
        self.spec.update(python=sys.executable,prefix="")
        self.save(self.spec)
        d=stereo_custom.available(self.store,"")[0]
        self.raw=dict(name=d["name"],spec_id=d["spec_id"],lr_px=1,params={"RADIUS":"48"})
        self.opts=dict(BASE,matching="custom",custom_match=self.raw)

    def save(self,spec):
        return custom_library.save(self.store,dict(spec=spec,replace=True))

    def test_required_contract_and_frozen_preview(self):
        opts=options(self.opts)
        self.assertEqual(opts,options(opts))
        with patch("planetary_workbench.command_jobs.CommandJobs.disabled_reason",return_value=""):
            plan=stereo_custom.freeze(self.store,opts["custom_match"])
            self.assertEqual(plan["argv"][-9:],["left.tif","right.tif","disparity.tif","--radius","48","--block","5","--uniqueness","10"])
            self.assertEqual(len(plan["sha256"]),2)
            for params,message in (({"RADIUS":"11"},"8 的倍数"),({"BLOCK":"4"},"奇数")):
                with self.assertRaisesRegex(ValidationError,message):
                    stereo_custom.freeze(self.store,dict(self.raw,params=params))
            for params in ({"DISPARITY":"different.tif"},{"RADIUS":"900"},{"LEFT":"hi"},{"BLOCK":"5.6"}):
                with self.assertRaises(ValidationError):
                    stereo_custom.freeze(self.store,dict(self.raw,params=params))
            self.save(dict(self.spec,brief="new version"))
            with self.assertRaisesRegex(ValidationError,"变化"):
                stereo_custom.freeze(self.store, self.raw)
            self.save(dict(self.spec,stereo=False))
            self.assertFalse(stereo_custom.available(self.store,""))
            with self.assertRaises(ValidationError):
                stereo_custom.freeze(self.store,self.raw)

    def test_external_threshold_cannot_win_by_lower_reported_consistency(self):
        from planetary_workbench.stereo_trial import compare
        def row(name,lr,p95):
            cloud=dict(direct_percent=85,intersection_m={"p95":p95},disparity={"left_right_px":{"mean":lr}})
            return dict(kind="trial",id=name,result=dict(trial=dict(success=True,cloud=cloud,method=name,seconds=2)))
        outcome=compare([row("custom",0,.25),row("asp_bm",.4,.2)],{})
        self.assertEqual(outcome["metrics"],["p95"])
        self.assertEqual(outcome["method"],"asp_bm")

    def test_input_order_and_scope(self):
        fields=self.spec["parameters"]
        for changes in ({"multiple":True},{"type":"file"},{"suffixes":[".cub"]},{"type":"output"}):
            with self.assertRaises(ValidationError):
                self.save(dict(self.spec,parameters=[dict(fields[0],**changes),*fields[1:]]))
        for invalid in (dict(self.opts,custom_match=None),dict(self.opts,auto_margin=None),
                        dict(self.opts,custom_match=dict(self.raw,lr_px=0)),dict(self.opts,matching="asp_bm")):
            with self.assertRaises(ValidationError): options(invalid)
        trial=options(dict(BASE,trial=dict(methods=["custom","asp_mgm"]),custom_match=self.raw))
        self.assertEqual([s["id"] for s in processing_steps(trial,IMAGES)[-2:]],["trial-custom","trial-asp_mgm"])
        with patch("planetary_workbench.command_jobs.CommandJobs.disabled_reason",return_value="不可用"):
            with self.assertRaisesRegex(ValidationError,"不可用"):
                stereo_custom.freeze(self.store,self.raw)

    @unittest.skipUnless(PREFIX,"需要 GDAL 科研环境")
    def test_reverse_subpixel_boundary_and_opposite_direction(self):
        code="""import sys,json,numpy as np
sys.path.insert(0,sys.argv[1])
from pathlib import Path
from osgeo import gdal
import matcher_io as io
gdal.UseExceptions()
Path("pair").mkdir()
def make(name,rows):
    d=io.output(name,(1,6),len(rows))
    for k,row in enumerate(rows): d.GetRasterBand(k+1).WriteArray(np.array([row],dtype='f4'))
make("pair/run-lMask.tif",[[1,1,1,1,0,1]])
make("pair/run-rMask.tif",[[1,1,1,0,1,1]])
z=[0]*6
a=[1]*6
make("f.tif",[[.5,.5,.5,1,0,1],z,a])
make("r.tif",[[0,-1,.5,-1,1,0],z,a])
result=io.convert("f.tif","r.tif",.25)
assert result==dict(proposed=5,compared=3,accepted=2,limit_px=.25),result
out=gdal.Open("pair/run-F.tif").ReadAsArray()
assert out[2,0].tolist()==[1,1,0,0,0,0]
assert out[0,0].tolist()==[.5,.5,0,0,0,0]
diff=gdal.Open("pair/run-L-R-disp-diff.tif").ReadAsArray()
assert diff[0,0]==0 and diff[0,1]==.25 and diff[0,2]<0
for rows in [[[1]*6,z,a],[z,z,[255]*6],[z,z],[[float('nan')]*6,z,a]]:
    make("r.tif",rows)
    try: io.convert("f.tif","r.tif",.25)
    except ValueError:pass
    else:raise AssertionError("错误视差不得交会")
"""
        run_gdal(self.root,PREFIX,code,str(Path(__file__).resolve().parents[1]/"planetary_workbench"))
