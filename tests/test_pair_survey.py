"""相机复核的几何、采样、去重与证据隔离。合成样例没有外部精度含义。"""
import json
import math
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from planetary_workbench import coverage_grid as cg, pair_geometry as geometry, pair_survey as survey
from planetary_workbench.auditstate import fingerprint,atomic_json
from planetary_workbench.domain import ValidationError,ConflictError,validate_region
from planetary_workbench.production_plan import options
from planetary_workbench.selection_solver import Candidate, solve, union
from planetary_workbench.service import WorkbenchService
from test_production_pairs import make
from test_production_rasters import REGION
from test_shapefiles import AVAILABLE


def scene(idx,sensor="shadowcam",side="L"):
    key=f"M{100000000+idx}"+("S" if sensor=="shadowcam" else side)
    return dict(id=key,sensor=sensor,scene=key,observation=str(idx),start=str(idx),samples=2048,lines=1024)


def rays(count,degrees,flag=5):
    import numpy as np
    a=math.radians(degrees)
    point=np.array([1737400.,0.,0.])
    gradient=np.array([[-math.sin(a),math.cos(a),0],[0,0,1.]])
    centre=point+100000*np.array([math.cos(a),math.sin(a),0])
    return dict(states=np.full(count,flag,dtype="u1"),clear=np.zeros(count,dtype="u1"),
                gsd=np.ones(count),rt_m=np.zeros(count),
                origin=np.broadcast_to(centre,(count,3)),jacobian=np.broadcast_to(gradient,(count,2,3)))


class Settings(unittest.TestCase):
    def test_actionable_distance_bounds(self):
        for requested,pixel,target in [(200,236.913,236.92),(1000,5,960),(10,None,None)]:
            with self.assertRaises(geometry.SightRangeError) as caught:
                geometry.check_sight(requested,pixel)
            self.assertEqual(caught.exception.suggested,target)
            geometry.check_sight(target or 0,pixel)

    def test_goals_and_unknown_velocity(self):
        goals=dict(settings=dict(dem_m=8,repeat=2,coverage=90,vertical_m=5),version=2)
        result=geometry.options(dict(coverage=100),goals)
        self.assertEqual((result["coverage"],result["repeat"],result["spacing"],result["rmse"]),(90,2,8,5))
        self.assertIsNone(result["position_sigma"])
        self.assertIsNone(result["pixel_sigma"])
        for wrong in (dict(surface="remote"),dict(locked=["X"],excluded=["X"]),dict(rmse=5,mask="valid"),
                      dict(position_sigma=-.1),dict(visibility_m=1,surface="height"),dict(step=64),
                      dict(repeat=True),dict(step=8.),dict(min_angle=40,max_angle=35),dict(extra=1),
                      dict(pixel_sigma=0),dict(coverage=float("nan")),dict(locked=[False])):
            with self.subTest(data=wrong),self.assertRaises(ValidationError):
                geometry.options(wrong)

    def test_review_only_on_versioned_multi_batch(self):
        valid=make(camera_review="d"*64)
        self.assertEqual(valid,options(valid))
        for wrong in (False,["x"],"abc","a"*63,"../"+"1"*61):
            with self.assertRaises(ValidationError):
                make(camera_review=wrong)
        with self.assertRaises(ValidationError):
            options({**valid,"image_ids":["a","b"],"pairs":[]})
        with self.assertRaises(ValidationError):
            options(dict(mode="dem",image_ids=["a","b"],resolution_m=5,camera_review="0"*64))

    def test_only_same_sensor_different_exposure(self):
        images=[scene(1,"nac",v) for v in "LR"]+[scene(2,"nac"),scene(3),scene(4)]
        self.assertEqual([(a["id"],b["id"]) for a,b in geometry.pairs(images)],
                         [(images[i]["id"],images[j]["id"]) for i,j in ((0,2),(1,2),(3,4))])
        images[4]["start"]=images[3]["start"]
        self.assertEqual(len(list(geometry.pairs(images))),2)

    def test_shared_exposure_can_add_area_but_not_repeats(self):
        a,b,c,d,e=["M10000000"+str(n)+s for n,s in [(1,"L"),(1,"R"),(2,"L"),(2,"R"),(3,"R")]]
        masks={a:3,b:6,c:7,d:7,e:5}
        candidates=[Candidate(k,1.) for k in ((a,c),(d,b),(c,b),(d,a),(d,e))]
        for sequence in [candidates,candidates[::-1]]:
            result=solve(sequence,masks,{a,b,c,d},7,repeat=2,prefer_local=True)
            self.assertEqual(result["reachable"],5)
            self.assertEqual(result["existing"],0)
            self.assertEqual(union(result["chosen"],masks,2)[1],5)
            self.assertIn(e,result["scenes"])
            other=solve(sequence,masks,{b,d,e},7,repeat=2)
            self.assertEqual(other["existing"],4)
            self.assertEqual(other["reachable"],5)


@unittest.skipUnless(AVAILABLE,"需投影和数组依赖")
class NativeSamples(unittest.TestCase):
    def setUp(self):
        import numpy as np
        from planetary_workbench import pair_pixels
        self.np=np
        self.px=pair_pixels
        self.grid=cg.Grid(validate_region(REGION))
        self.cells=geometry.Cells(self.grid,16)
        self.n=len(self.cells.weight)
        self.xyz=np.tile([1737400.,0,0],(self.n,1))
        self.images=[scene(1),scene(2),scene(3)]
        self.records={i["scene"]:rays(self.n,angle) for i,angle in zip(self.images,(0,23,.82))}
        self.a,self.b,self.c=self.records.values()

    def run_solution(self,**settings):
        opts=geometry.options(dict(step=16,**settings))
        report=geometry.recommend(self.cells,self.xyz,self.images,self.records,opts)
        json.dumps(report,allow_nan=False)
        return report

    def test_equal_area_polar_hole_seam_and_weighted_summary(self):
        np=self.np
        from planetary_workbench.meridian_regions import polar_polygon
        rect=validate_region({"kind":"rectangle","bounds":dict(west=179.95,east=-179.95,south=-1,north=-.99)})
        outer=[[-7800,-6400],[5800,-6800],[6200,6300],[-7100,5300]]
        hole=[[-800,-800],[800,-800],[800,800],[-800,800]]
        for region in [rect,*(polar_polygon(pole,[dict(vertices=outer,holes=[hole])]) for pole in ("south","north"))]:
            grid=cg.Grid(region)
            cells=geometry.Cells(grid,8)
            self.assertEqual(cells.weight.sum(),grid.n)
            self.assertEqual(cells.mask(np.ones(len(cells.weight),bool)),grid.inside)
            self.assertTrue(np.isfinite(cells.lon).all() and np.isfinite(cells.lat).all())
            keep=cells.lon>0
            self.assertAlmostEqual(cells.percent(keep),grid.percent(cells.mask(keep)))
            self.assertGreater(cells.percent(keep),5)
            self.assertLess(cells.percent(keep),95)
            self.assertEqual(cells.stats(cells.lat)["n"],len(keep))

    def test_weak_overlap_is_not_height(self):
        report=self.run_solution(rmse=10,pixel_sigma=.5,position_sigma=.25,repeat=2)
        self.assertEqual(report["unique"],3)
        self.assertEqual(len(report["groups"]),2)
        self.assertEqual(report["coverage"],100)
        self.assertEqual(report["support"]["sufficient"],0)
        self.assertEqual(report["areas"]["sharedRisk"],100)
        weak=report["candidates"][1]
        self.assertEqual((weak["status"],weak["texture"],weak["angle_fail"]),("geometry",100,100))
        self.assertAlmostEqual(weak["angle"]["median"],.82,5)
        self.assertGreater(weak["sigma"]["median"],40)
        self.assertAlmostEqual(report["groups"][0]["angle"],23,4)
        self.assertLess(report["groups"][0]["sigma_m"],3)
        self.assertEqual(len({s for g in report["groups"] for s in g["shared"]}),1)

    def test_unknown_and_zero(self):
        self.images=self.images[:2]
        missing=self.run_solution(rmse=1,pixel_sigma=1)
        self.assertTrue(missing["missing_assumptions"])
        self.assertEqual(missing["areas"]["unknown"],100)
        self.assertFalse(missing["groups"])
        self.assertEqual(missing["areas"]["gap"],0)
        weak=self.run_solution(rmse=.1,pixel_sigma=1,position_sigma=0)
        self.assertEqual((weak["areas"]["weak"],weak["areas"]["unknown"]),(100,0))
        self.a["states"][:]=self.px.OUTSIDE
        self.b["states"][:]=self.px.MISSING
        none=self.run_solution()
        self.assertEqual(none["areas"]["gap"],100)
        self.assertEqual(none["areas"]["unknown"],0)
        self.a["states"][:]=self.px.TEXTURE
        self.assertEqual(self.run_solution()["areas"]["unknown"],100)

    def test_disjoint_texture_partial_visibility_and_area(self):
        self.images=self.images[:2]
        a,b=self.a,self.b
        n=self.n//2
        a["states"][:n]=self.px.VALID
        b["states"][n:]=self.px.SIGNAL
        r=self.run_solution()
        self.assertEqual(r["candidates"][0]["valid"],100)
        self.assertEqual(r["areas"]["poor"],100)
        self.assertEqual(self.run_solution(mask="valid")["coverage"],100)
        r=self.run_solution(mask="signal",min_common=75)
        self.assertFalse(r["groups"])
        self.assertEqual(r["areas"]["rejected"],self.cells.percent(a["states"]>=self.px.SIGNAL))
        a["clear"][:n]=self.px.BLOCKED
        a["clear"][n:]=self.px.CLEAR
        b["clear"][:]=self.px.CLEAR
        b["clear"][n:n+5]=self.px.INCOMPLETE
        r=self.run_solution(mask="valid",visibility_m=500)
        self.assertGreater(r["areas"]["unknown"],0)
        self.assertAlmostEqual(sum(r["areas"][name] for name in ("usablePair","blocked","unknown")),100)
        a["clear"][:]=self.px.CLEAR
        r=self.run_solution(mask="valid",visibility_m=500)
        self.assertLess(r["coverage"],100)

    def test_no_collapsing_unshared_combinations(self):
        self.images.extend((scene(4,"nac"),scene(5,"nac")))
        for i,angle in zip(self.images[3:],(-23,0)):
            self.records[i["scene"]]=rays(self.n,angle)
        plan=self.run_solution(repeat=2,strategy="stability")
        self.assertEqual(plan["support"]["sufficient"],100)
        self.assertEqual(plan["areas"]["both"],100)
        self.assertEqual(len(plan["candidates"]),4)
        self.b["gsd"][:]=5
        plan=self.run_solution(repeat=2)
        self.assertEqual(plan["areas"]["thin"],100)
        self.assertFalse(plan["satisfied"])
        self.assertEqual(len(plan["groups"]),1)

    def test_reverify_online_standby_in_new_camera_order(self):
        plan=self.run_solution()
        plan["surface"]={"label":"测试"}
        main=plan["groups"][0]
        opt=plan["alternatives"][0]["alternatives"][0]
        earlier=dict(key="+".join(reversed(main["scenes"])),scenes=main["scenes"][::-1])
        previous=dict(groups=[earlier],coverage=100.,version=9,options=dict(mode="stereo"),
                      backups=[dict(primary=earlier["key"],scenes=opt["scenes"][::-1],below=64.25)])
        keep=survey.prior_reserves(previous)
        adjusted=geometry.recommend(self.cells,self.xyz,self.images,self.records,plan["options"],keep=keep)
        adjusted["surface"]=plan["surface"]
        adjusted["prior"]=survey.comparison(None,None,adjusted,previous)
        self.assertEqual(adjusted["prior"]["backups"][0]["status"],"eligible")
        self.assertEqual(adjusted["alternatives"][0]["alternatives"][0]["prior_below"],64.25)
        req=dict(primary=main["key"],pair=opt["key"],below=64.25)
        signed=survey._record(dict(provenance={}),adjusted,[req])
        self.assertEqual(len(signed["pairs"]),2)
        self.assertEqual(signed["pairs"][1]["backup_for"],0)
        self.assertEqual(signed["pairs"][1]["backup_below"],64.25)
        self.assertEqual(len(signed["report"]["details"]),2)
        self.assertEqual(signed["report"]["groups"],[main])
        self.assertEqual(signed["report"]["coverage"],plan["coverage"])
        self.assertNotIn("backups",survey._record(dict(provenance={}),adjusted)["report"])
        changed=self.run_solution(excluded=[opt["key"]])
        changed["surface"]=plan["surface"]
        self.assertEqual(survey.comparison(None,None,changed,previous)["backups"][0]["status"],"excluded")
        with self.assertRaises(ValidationError):
            survey._record(dict(provenance={}),changed,[req])
        self.assertFalse(survey.prior_reserves(dict(previous,stale=True)))

    def test_lock_exclude_and_fallback(self):
        key="+".join(i["scene"] for i in self.images[1:])
        plan=self.run_solution(locked=[key])
        self.assertEqual(plan["groups"][0]["key"],key)
        self.assertEqual(len(plan["alternatives"]),1)
        self.assertEqual(plan["alternatives"][0]["alternatives"][0]["replace_percent"],100)
        plan=self.run_solution(excluded=[key])
        self.assertNotIn(key,{row["key"] for row in plan["groups"]})
        with self.assertRaises(ValidationError):
            self.run_solution(locked=[key],min_angle=45)
        with self.assertRaises(ValidationError):
            self.run_solution(excluded=["me"])

    def test_projection_is_checked_before_using_signal(self):
        np=self.np
        class Image:
            RasterXSize=80
            RasterYSize=80
        class Camera:
            def evaluate(self,operation,ids,xyz,**kw):
                if operation=="D":
                    data=np.tile([10.,12.,0,0,1.,0,0,1.],(len(ids),1))
                    data[0,0]=-1.
                    data[1,0]=np.nan
                    data[2,0]=80.-.5
                    data[3,0]=-.5
                    data[4,0]=79.49
                    return data
                rays=np.tile([1837400.,0,0,-1.,0,0],(len(ids),1))
                rays[2,1]=5.
                return rays
        with patch.object(self.px,"quality",side_effect=lambda ds,xy:(np.full(len(xy),5),np.full(len(xy),-.5))):
            d=self.px.camera_samples(Camera(),Image(),self.xyz[:6],np.zeros(3))
        self.assertEqual(d["states"].tolist(),[1,0,1,5,5,0])
        self.assertAlmostEqual(d["rt_m"][5],5.)
        self.assertAlmostEqual(d["gsd"][3],1.)
        self.assertEqual(d["intensity"][3],-.5)
        self.assertTrue(np.isnan(d["intensity"][5]))

    def test_local_visibility_obstruction_incomplete_and_vertical(self):
        np=self.np
        p=self.xyz[:5]
        c=p+np.array([[100,100,0],[100,100,0],[100,100,0],[100,0,0],[-100,50,0]])
        class Heights:
            pixel=5.
            def read(_,lon,lat):
                return np.array([1737490.,1737400.,np.nan])[-len(lon):]
        flags=self.px.trace(Heights(),p,c,10.)
        self.assertEqual(flags.tolist(),[self.px.BLOCKED,self.px.CLEAR,self.px.INCOMPLETE,self.px.CLEAR,self.px.INCOMPLETE])

    def test_decline_non_registered_inputs(self):
        with tempfile.TemporaryDirectory() as folder:
            app=WorkbenchService(Path(folder))
            self.addCleanup(app.downloads.close)
            tid=app.store.create_task({"name":"复核"})["id"]
            with self.assertRaises(ValidationError):
                app.smart.cameras.run(tid,dict(ids=["A","B"],revision=1,path="/file.cub"))
            self.assertFalse(app.smart.cameras.status(tid)["running"])
            with self.assertRaises(ConflictError):
                app.smart.cameras.run(tid,dict(ids=["A","B"],revision=0))
            with self.assertRaises(ConflictError):
                app.smart.cameras.view(tid,dict(token="old",key="AB"))
            with self.assertRaises(ValidationError):
                app.smart.cameras.apply(tid,dict(token="old",pairs=[]))
            self.assertFalse(app.smart.cameras.status(tid)["running"])

    def test_validation_receipt_binds_area_target_and_terrain(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            fake=SimpleNamespace(store=SimpleNamespace(data_dir=root))
            task=dict(id="task",revision=4,region=validate_region(REGION))
            opts=make()
            solution=dict(binding=opts["camera_solution"],network_sha256="network",surface=dict(kind="ellipsoid"),
                          updated=[dict(image_id=k,sha256="sha"+k,attrs=[1,2,3]) for k in opts["image_ids"]])
            selection=geometry.options(dict(spacing=opts["resolution_m"]))
            base=dict(task="task",revision=4,binding=solution["binding"],network="network",
                      area=cg.key(task["region"]),surface=fingerprint(dict(kind="height",height_m=0.)),
                      sources=[[v["image_id"],v["sha256"],v["attrs"]] for v in solution["updated"]])
            doc=dict(schema=1,provenance=base,pairs=opts["pairs"],report=dict(options=selection,target_version=2))
            key=fingerprint(doc)
            run=root/"control"/"task"/solution["binding"]["run_id"]
            run.mkdir(parents=True)
            path=survey._file(root,"task",solution["binding"],key,True)
            atomic_json(path,doc)
            opts.update(camera_review=key,target_version=2)
            self.assertEqual(survey.certified(fake,task,opts,solution)["hash"],key)
            historical=dict(doc,provenance=dict(base,area=cg.key(task["region"],version=2)))
            previous=fingerprint(historical)
            atomic_json(survey._file(root,"task",solution["binding"],previous,True),historical)
            self.assertEqual(survey.certified(fake,task,dict(opts,camera_review=previous),solution)["hash"],previous)
            for change in (dict(target_version=3),dict(pairs=opts["pairs"][::-1]),dict(resolution_m=2),
                           dict(partition_scope={"tile_ids":["R1C1"]})):
                with self.assertRaises((ConflictError,ValidationError)):
                    survey.certified(fake,task,dict(opts,**change),solution)
            with self.assertRaises(ConflictError):
                survey.certified(fake,dict(task,revision=5),opts,solution)
            with self.assertRaises(ConflictError):
                survey.certified(fake,dict(task,region=None),opts,solution)
            with self.assertRaises(ConflictError):
                survey.certified(fake,task,opts,dict(solution,surface=dict(kind="radius_cube",path="dummy")))
            with self.assertRaises(ConflictError):
                survey.certified(fake,task,opts,dict(solution,updated=[dict(solution["updated"][0],sha256="tampered")]))
            atomic_json(path,dict(doc,pairs=[]))
            with self.assertRaises(ValidationError):
                survey.certified(fake,task,opts,solution)


class GridDatum(unittest.TestCase):
    def setUp(self):
        try:
            from osgeo import gdal,osr
            import numpy as np
            from planetary_workbench import pair_pixels as px
        except ImportError:
            self.skipTest("需要本机 GDAL 与 NumPy")
        if hasattr(gdal,"ExceptionMgr"):
            self.enterContext(gdal.ExceptionMgr())
        self.gdal,self.osr,self.np,self.px=gdal,osr,np,px

    def test_negative_scaled_special(self):
        gdal,np=self.gdal,self.np
        ds=gdal.GetDriverByName("MEM").Create("",6,1,1,gdal.GDT_Int16)
        b=ds.GetRasterBand(1)
        b.SetScale(.5);b.SetOffset(10.)
        b.WriteArray(np.array([[-32768,-32764,-32752,-28,0,100]],np.int16))
        out=self.px.values(b,0,0,6,1)[0]
        np.testing.assert_allclose(out,[np.nan,np.nan,-16366,-4,10,60])

    def test_metre_elevation_and_seam(self):
        gdal,np=self.gdal,self.np
        with tempfile.TemporaryDirectory() as folder:
            file=Path(folder)/"moon.tif"
            ds=gdal.GetDriverByName("GTiff").Create(str(file),4,3,1,gdal.GDT_Float32)
            srs=self.osr.SpatialReference()
            srs.SetGeogCS("Moon","Moon","Moon",1737400.,0)
            ds.SetSpatialRef(srs)
            ds.SetGeoTransform([178.,1.,0.,1.5,0.,-1.])
            a=np.array([[2,2,-3,-3],[2,2,-3,-3],[2,2,-3,-9999]],np.float32)
            b=ds.GetRasterBand(1);b.WriteArray(a);b.SetNoDataValue(-9999)
            b=None;ds=None
            model=self.px.Surface(dict(kind="reference",path=str(file)))
            r=model.read(np.array([-179.5,179.,-179.,180.,20.]),np.array([0.,0.,-.5,0.,0.]))
            np.testing.assert_allclose(r-1737400,[-3,2,np.nan,-.5,np.nan],atol=1.e-6)

