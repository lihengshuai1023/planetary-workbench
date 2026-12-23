"""相机版预览只使用受当前任务约束的同版原图，不影响面积统计。"""
import base64
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from planetary_workbench import coverage_grid as cg, pair_geometry, pair_survey as survey
from planetary_workbench.domain import ConflictError, ValidationError, validate_region
from planetary_workbench.service import WorkbenchService
from test_production_rasters import REGION
from test_shapefiles import AVAILABLE


@unittest.skipUnless(AVAILABLE,"需投影和数组依赖")
class Pictures(unittest.TestCase):
    def setUp(self):
        import numpy as np
        self.np=np
        self.grid=g=cg.Grid(validate_region(REGION))
        self.cells=pair_geometry.Cells(g,16)
        self.n=len(self.cells.weight)
        self.values=np.linspace(-1.,-.05,self.n)
        self.values[1]=np.nan

    def test_raw_value_scale_and_hole(self):
        from PIL import Image
        np,g=self.np,self.grid
        pic=survey._picture("A",self.cells,dict(intensity=self.values))
        img=np.asarray(Image.open(io.BytesIO(base64.b64decode(pic["image"]))))
        self.assertEqual(pic["valid"],self.n-1)
        self.assertEqual(img.shape,(g.h,g.w,4))
        self.assertFalse(img[g.h//2,g.w//2,3])
        np.testing.assert_array_equal(img[:,:,3]!=0,g.expand(self.cells.mask(np.isfinite(self.values))))
        self.assertGreater(np.count_nonzero(img[:,:,3]),0)
        self.assertGreater(len(np.unique(img[:,:,0])),40)
        self.values[:]=np.nan
        pic=survey._picture("A",self.cells,dict(intensity=self.values))
        self.assertFalse(pic["valid"])
        self.assertFalse(np.array(Image.open(io.BytesIO(base64.b64decode(pic["image"])))).any())
        with self.assertRaises(ValidationError):
            survey._picture("A",self.cells,dict(intensity=[]))

    def test_overlay_projection_translation_outside_or_bad_reverse_ray(self):
        import numpy as np
        from planetary_workbench.pair_pixels import project
        class Camera:
            def evaluate(inner,op,ids,xyz,**kw):
                if op=="P":
                    self.assertTrue(np.all(xyz==[1737390.,0,0]))
                    return np.array([[0.,0.],[-.5,-.5],[39.5,0],[1,2],[2,3],[np.nan,np.nan]])
                self.assertEqual(op,"R")
                rays=np.tile([1837390.,0,0,-1.,0,0],(len(ids),1))
                rays[2,1]=3.
                rays[3,3]=1.
                return rays
        class Scene:
            RasterXSize=RasterYSize=40
        pos=np.tile([1737400.,0,0],(7,1))
        pos[-1]=np.nan
        states,err,ids,xy,centres=project(Camera(),Scene(),pos,np.array([10.,0,0]),derivatives=False)
        self.assertEqual(ids.tolist(),[0,1])
        self.assertTrue(np.all(centres[:,0]==1837400.))
        self.assertEqual(states[2],1)
        self.assertAlmostEqual(err[3],3.)
        self.assertEqual(xy.tolist(),[[0.,0.],[-.5,-.5]])

    def test_scoped_request_cache_and_score_isolation(self):
        root=tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        service=WorkbenchService(Path(root.name))
        self.addCleanup(service.downloads.close)
        task=service.store.create_task(dict(name="预览测试"))
        engine=service.smart.cameras
        src=dict(solution=dict(updated=[{"id":"a"},{"id":"b"}]),images=[dict(scene="A"),dict(scene="B")],
                 task=task,grid=self.grid,opts=dict(step=16,visibility_m=600))
        records={"A":dict(intensity=self.values),"B":dict(intensity=self.values)}
        tid=task["id"]
        engine.last=(src,self.cells,None,records,dict(token="one",task_id=tid,revision=1))
        body=dict(token="one",scene="B",level="medium")
        with self.assertRaises(ConflictError):
            engine.picture(tid,dict(body,token="old"))
        with self.assertRaises(ConflictError):
            engine.picture("other",body)
        for extra in (dict(path="/tmp/other.cub"),dict(level="raw"),dict(scene="C")):
            with self.assertRaises(ValidationError):
                engine.picture(tid,dict(body,**extra))
        self.assertFalse(engine.status(tid)["running"])
        with patch.object(survey,"_check"),patch.object(survey,"_sample",return_value=(self.cells,None,None,records)) as sample:
            engine.picture(tid,dict(body,level="sample"))
            sample.assert_not_called()
            pic=engine.picture(tid,body)
            self.assertEqual(engine.picture(tid,body),dict(pic,reused=True))
            sample.assert_called_once()
            config=sample.call_args.args[1]
            self.assertEqual(config["opts"],dict(step=2,visibility_m=0))
            self.assertEqual(config["solution"]["updated"],[dict(id="b")])
            self.assertEqual(config["images"],[dict(scene="B")])
            self.assertEqual(len(src["images"]),2)
            self.assertEqual(src["opts"],dict(step=16,visibility_m=600))
        with patch.object(survey,"_check",side_effect=ConflictError("stale")),self.assertRaises(ConflictError):
            engine.picture(tid,body)
        self.assertFalse(engine.status(tid)["running"])
