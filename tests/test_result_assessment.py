"""Offline, bounded product diagnosis. No existing tasks or external imagery."""
import math
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch
from tempfile import TemporaryDirectory

import test_production_rasters as fixtures
from planetary_workbench import delivery_plan, planar_check as xy, result_assessment as qa, result_issues, result_review
from planetary_workbench.auditstate import fingerprint
from planetary_workbench.domain import ValidationError


def example(root):
    # One border notch, a two-cell interior hole, and the original excluded ring.
    code = fixtures.BUILD.replace("    band.WriteArray(data)",
        "    data[:4,7]=-9999\n    data[5,5:7]=-9999\n    band.WriteArray(data)")
    with patch.object(fixtures,"BUILD",code):
        service,tid,ids = fixtures.prepare(root,fixtures.PREFIX)
    try:
        opts = dict(mode="mosaic",image_ids=ids,resolution_m=30,confirm_ortho=True,blend="first")
        jobs = service.production
        plan = jobs.plan(tid,opts)
        rid = jobs.start(tid,dict(options=opts,hash=plan["hash"]))["id"]
        run = fixtures.wait_for(jobs,tid,rid,timeout=25)
        if run["status"]!="succeeded":
            raise AssertionError(run.get("error"))
        return service,tid,rid
    except BaseException:
        service.results.close()
        raise


def raster(n,area=100):
    return dict(area_pixels=area,valid_pixels=n,resolution_m=5)


def book(kind="dem",valid=98,mode="dem",**extra):
    key = "final"
    layer = dict(kind=kind,step=key,role="product",sha256="b"*64,id=key+"/product",
                 grid="output",step_title="主成果",type="elevation" if kind=="dem" else "image")
    record = dict(id=key,kind=kind,result=dict(raster=raster(valid),**extra))
    state = dict(task_id="t",id="r",hash="abc",revision=1,status="succeeded",attempt=1,
                 updated_at="stamp",completed=[record])
    grid = dict(width=10,height=10,resolution_m=5)
    return SimpleNamespace(tid="t",rid="r",version="c"*64,state=state,steps={key:record},invalid={},
        layers={layer["id"]:layer},grids={"output":grid},snap=dict(options=dict(mode=mode),
        steps=[dict(id=key,kind=kind,label="主成果")],images=[]),layer=lambda k:layer,
        file=Mock(),verify=Mock())


def query(b):
    return dict(steps=["final"],**{k:b.state.get(k) for k in ("status","attempt","updated_at")})


def proof(**items):
    return dict(incomplete=[],vertical=[],planar=[])|items


def inspect(b,d=None,checks=None):
    views = Mock()
    views.issues.overview.return_value = (d,"spatial" if d else "deferred")
    with patch.object(result_review,"quality",return_value=checks or proof()):
        return qa.assess(views,b,query(b))["products"][0]


def diag(**totals):
    return dict(pixels=100,valid=98,missing=2,valid_risk=0,clipped=False,totals=totals,
                gap=dict(count=2,interior=1,interior_cells=1,largest=1))


class Assessment(TestCase):
    def test_screening_requires_matching_files_and_a_small_single_parent(self):
        b=book(valid=96,triangulation_cutoff_m=.31)
        b.steps["parent"]=dict(kind="stereo",result=dict(cloud=dict(width=20,height=24,inside_points=96)),
            files=[dict(name="stereo-PC.tif",role="product",size=128,attrs=[],sha256="f"*64)])
        b.snap["steps"][0]["dependencies"]=["parent"]
        b.layers["parent/direct_count"]=dict(grid="output",size=48)
        b.layers["final/product"]["size"]=64
        source=lambda:qa._screening_source(b,b.steps["final"])
        self.assertEqual(source()["cutoff"],.31)
        del b.steps["final"]["result"]["triangulation_cutoff_m"]
        self.assertIsNone(source()["cutoff"])
        for value in [True,0,-.2,float('nan'),"0.31"]:
            b.steps["final"]["result"]["triangulation_cutoff_m"]=value
            self.assertIsNone(source())
        b.steps["final"]["result"]["triangulation_cutoff_m"]=.31
        actual=dict(version=b.version,step="final",sha256="b"*64,attempt=1,updated_at="stamp")
        bad=[dict(version="stale"),dict(sha256="a"*64),dict(attempt=2),dict(step="parent"),
             dict(updated_at="later"),dict(path="other.tif")]
        for diff in bad:
            with self.assertRaises(ValidationError):
                qa.screening(None,b,{**actual,**diff})
        b.layers["parent/direct_count"]["grid"]="other"
        self.assertIsNone(source())
        b.layers["parent/direct_count"]["grid"]="output"
        b.invalid["parent"]="stale"
        self.assertIsNone(source())
        b.invalid={}
        b.snap["steps"][0]["dependencies"]=["parent","parent"]
        self.assertIsNone(source())
        b.snap["steps"][0]["dependencies"]=["parent"]
        b.grids["output"]["tiling"]={}
        self.assertIsNone(source())
        del b.grids["output"]["tiling"]
        b.steps["parent"]["result"]["cloud"]["width"]=2000000
        self.assertIsNone(source())
        b.steps["parent"]["result"]["cloud"]["width"]=20
        cloud=b.steps["parent"]["result"]["cloud"]
        cloud.update(width=3461,height=2429,inside_points=400000)
        file=b.steps["parent"]["files"][0]
        file["size"]=102250000
        self.assertEqual(source()["shape"],[2429,3461])
        self.assertEqual(source()["bytes"],file["size"]+48+64)
        for n in (None,True,0,3461*2429+1):
            cloud["inside_points"]=n
            self.assertIsNone(source())
        cloud.update(width=4096,height=3073,inside_points=1200)
        self.assertIsNone(source())
        cloud["height"]=3072
        file["size"]=160*1024**2-112
        self.assertIsNotNone(source())
        file["size"]+=1
        self.assertIsNone(source())
        with self.assertRaises(ValidationError):
            result_review.request(None,"t","r","quality",dict(hash="abc",assessment={},screening=actual))

    def test_one_track_many_points_cannot_prove_multitrack_coverage(self):
        check=dict(step="final",n=20,total=20,orbits=1,rmse=.08,purpose="check",status="held_out",
                   repeated=False,related=[])
        p=inspect(book(valid=100),checks=proof(vertical=[check]))
        self.assertTrue(p["inspection"]["single_track"])
        self.assertFalse(p["inspection"]["external"])
        external=dict(check,external=True,external_independent=True,status="external_samples")
        q=inspect(book(valid=100),checks=proof(vertical=[external]))["inspection"]
        self.assertTrue(q["single_group"])
        self.assertFalse(q["single_track"])
        self.assertTrue(inspect(book(),checks=proof(vertical=[dict(check,orbits=None)]))["inspection"]["unknown_groups"])

    def test_gridding_limit_is_an_observation_not_an_acceptance_rule(self):
        from planetary_workbench.production_tools import _gridding_limit
        line="Triangulation error cutoff is 3.81e-01 meters."
        self.assertEqual(_gridding_limit("Status. "+line+"\rprogress"),.381)
        for value in (None, "", line+line, line.replace("meters","pixels"),line.replace("3.81e-01","1e309"),
                      line.replace("3.81e-01","-1"),line.replace("3.81e-01","0")):
            self.assertIsNone(_gridding_limit(value))

    def test_ray_error_is_not_a_height_check_and_uses_the_correct_pair(self):
        b=book(valid=96,intersection_error_m=dict(raster(96),mean=.37))
        b.steps["parent"]=dict(kind="stereo",result=dict(cloud=dict(region_cells=100,occupied_cells=97,
            inside_points=232,intersection_m=dict(mean=.82,count=232))))
        b.steps["other"]=dict(kind="stereo",result=dict(cloud=dict(region_cells=100,occupied_cells=99)))
        b.snap["steps"][0]["dependencies"]=["parent"]
        d=dict(diag(rejected=2,no_points=1,indirect=1,unknown=1),direct="record",direct_unknown=1,
               valid=96,missing=4,gap=dict(count=2,interior=1,interior_cells=2,largest=2))
        p=inspect(b,d)
        self.assertEqual(p["measurements"],dict(with_points=2,without_points=1,unknown=1,indirect=1,
                                                occupied=97,point_mean_m=.82,grid_mean_m=.37))
        self.assertEqual(p["inspection"]["usable"],0)
        self.assertNotIn("with_points",inspect(b)["measurements"])
        gap=dict(n=2,minimum=.4,maximum=.5)
        d["ungridded_ray_m"]=gap
        b.steps["final"]["result"]["triangulation_cutoff_m"]=.38
        extra=inspect(b,d)
        self.assertEqual(extra["measurements"]["ungridded_ray_m"],gap)
        self.assertEqual(extra["measurements"]["triangulation_cutoff_m"],.38)
        self.assertEqual(extra["status"],p["status"])
        for change in (dict(n=3),dict(n=0),dict(n=True),dict(minimum=.9),dict(maximum=float("inf"))):
            other=inspect(b,dict(d,ungridded_ray_m=gap|change))
            self.assertNotIn("ungridded_ray_m",other["measurements"])
        self.assertNotIn("ungridded_ray_m",inspect(b,dict(d,direct="cloud"))["measurements"])
        b.invalid["parent"]="已失效"
        self.assertNotIn("point_mean_m",inspect(b)["measurements"])
        self.assertNotIn("ungridded_ray_m",inspect(b,d)["measurements"])
        self.assertNotIn("triangulation_cutoff_m",inspect(b,d)["measurements"])

    def test_coverage_target_and_partial_extent_use_frozen_snapshot(self):
        b=book(valid=93)
        b.snap["targets"]=dict(version=1,settings=qa.production_targets.presets()["standard"]["values"])
        b.grids["output"]["partition_scope"]={"tile_ids":["R4C2"]}
        p=inspect(b)
        self.assertEqual(p["goal"]["below"],["coverage_ok"])
        self.assertEqual(p["status"],"覆盖不足")
        self.assertTrue(p["partitioned"])
        self.assertFalse(p["inspection"]["records"])

    def test_pure_stereo_reference_and_review_are_separate(self):
        b=book(mode="terrain_fusion",fusion=dict(stereo=raster(71),fill=dict(interpolation=5,lola=20),
               reviewed=dict(nac=1,shadowcam=1),direct=69))
        p=inspect(b,diag(fill=25,conflict=2))
        self.assertEqual(p["basis"],dict(type="stereo",valid=71,interpolation=5,lola=20,reviewed=2,direct=69))
        self.assertEqual(p["counts"]["valid"],98)
        self.assertEqual(p["spatial"]["edge_cells"],1)
        self.assertEqual(p["findings"][0]["code"],"conflict")
        b.steps["final"]["result"]["fusion"]["fill"]["lola"]=22
        self.assertEqual(inspect(b)["status"],"来源待核对")
        del b.steps["final"]["result"]["fusion"]
        self.assertNotIn("valid",inspect(b)["basis"])

    def test_fallback_is_not_usable_support(self):
        b=book("dom_fusion",100,display=dict(eligible=raster(40),counts=dict(fallback=60,displacement=2)))
        p=inspect(b)
        self.assertEqual(p["basis"],dict(type="usable",valid=40,fallback=60))
        self.assertEqual(p["findings"][0]["code"],"registration")
        self.assertIsNone(p["spatial"])
        b.steps["final"]["result"]["display"]["eligible"]=raster(0)
        self.assertEqual(inspect(b)["status"],"来源待核对")
        b.steps["final"]["result"]["display"]["counts"]["fallback"]=100
        self.assertEqual(inspect(b)["status"],"仅有回退显示")

    def test_stale_or_incomplete_statistics_cannot_establish_success(self):
        for n in [None,False,101,-1]:
            b=book(valid=n)
            self.assertIsNone(inspect(b)["counts"])
            self.assertEqual(inspect(b,diag())["counts"]["valid"],98)
        self.assertIsNone(inspect(book(valid=100),diag())["counts"])
        self.assertIsNone(inspect(book(),dict(diag(),clipped=True))["spatial"])
        self.assertIsNone(inspect(book(),dict(diag(),missing=0))["spatial"])
        self.assertEqual(inspect(book(valid=0))["status"],"研究区没有有效值")
        self.assertIn("球面",inspect(book("geometry",100))["status"])

    def test_proximity_is_not_reported_as_cause_or_repair(self):
        d=diag(centre=1,unknown=1)
        d["near_missing_height"]=1
        p=inspect(book("ortho"),d)
        self.assertIn("周围两格内有高程缺口"," ".join(p["warnings"]))
        self.assertEqual({a["code"] for a in p["findings"]},{"unknown","centre"})
        for override in (dict(near_missing_height=True),dict(near_missing_height=2),dict(kernel=4)):
            self.assertNotIn("周围两格"," ".join(inspect(book("ortho"),dict(d,**override))["warnings"]))
        self.assertNotIn("周围两格"," ".join(inspect(book(),d)["warnings"]))

    def test_edge_only_and_terrain_risks_do_not_imply_missing_images(self):
        d=diag(neighbour=2,centre=1)
        d.update(kernel=4,kernel_verified=False)
        d["gap"].update(interior=0,interior_cells=0)
        p=inspect(book("ortho"),d)
        self.assertEqual(p["spatial"]["edge"],2)
        self.assertEqual(p["counts"]["missing"],2)
        self.assertIn("疑似",p["findings"][0]["title"])
        self.assertIn("邻域",p["advice"])
        self.assertEqual(inspect(book("ortho"),dict(d,totals={}))["status"],"缺口均触边")
        q=inspect(book("ortho"),dict(diag(registration=7),review={"registration":dict(reason="registration",windows=2)}))
        self.assertEqual(q["findings"][0]["category"],"registration")

    def test_accuracy_stays_bound_to_the_step_not_the_best_error(self):
        item=dict(step="final",n=3,total=7,rmse=1.25,purpose="check",status="external_samples",
                  external_independent=True,related=[],repeated=False,target_m=1,sample_target=False)
        check=lambda *rows:inspect(book(valid=100),checks=proof(vertical=list(rows)))
        p=check(item,dict(item,step="wrong"))
        self.assertEqual(p["inspection"]["sample"]["n"],3)
        self.assertIn("超出目标",p["status"])
        q=check(item,dict(item,rmse=.1,sample_target=True))["inspection"]
        self.assertNotIn("sample",q)
        self.assertEqual((q["exceeded"],q["external"]),(1,2))
        for change in [dict(repeated=True),dict(related=["共享控制"]),dict(external_independent=None),
                       dict(purpose="tune"),dict(rmse=float("nan")),dict(n=0),dict(n=True),dict(n=8)]:
            with self.subTest(change=change):
                q=check(item|change)["inspection"]
                self.assertFalse(q["external"] or q["exceeded"])
        item.update(status="held_out")
        self.assertEqual(check(item)["inspection"]["held"],1)

    def test_multiple_checks_count_runs_without_selecting_or_pooling_them(self):
        base=dict(step="final",n=20,total=20,orbits=1,rmse=17**.5,purpose="tune",status="tuning",
                  comparison_only=True,diameter_m=0,sampling_source="matched",peak=dict(magnitude=5,share=25/340),
                  tendency=dict(title="样本处 DEM 平均低 4 m",bias=-4))
        one=dict(base,id="1"*32)
        two=dict(base,id="2"*32)
        peak=dict(base,id="3"*32,diameter_m=5,rmse=(225/20)**.5,peak=dict(magnitude=15,share=1))
        for rows in ([one,two,peak],[peak,two,one]):
            p=inspect(book(valid=100),checks=proof(vertical=rows))
            q=p["inspection"]
            self.assertNotIn("sample",q)
            self.assertEqual((q["usable"],q["comparisons"],q["concentrated"],q["trends"]),(3,3,1,2))
            self.assertTrue(q["single_track"])
            self.assertIn("单点占比",p["advice"])
        q=inspect(book(valid=100),checks=proof(vertical=[one,dict(peak,stats_conflict=True)]))["inspection"]
        self.assertTrue(q["incomplete"])
        self.assertEqual(q["concentrated"],0)

    def test_conflict_total_does_not_zoom_to_first_sensor_or_an_unmapped_statistic(self):
        d=diag(conflict=2)
        d["review"]={k:dict(reason="conflict",windows=1,pixels=1) for k in ("nac","cross")}
        p=inspect(book(),d)
        self.assertTrue(p["findings"][0]["mapped"])
        self.assertIsNone(p["findings"][0]["category"])
        del d["review"]["nac"]
        self.assertIsNone(inspect(book(),d)["findings"][0]["category"])
        d["review"]["cross"]["pixels"]=2
        self.assertEqual(inspect(book(),d)["findings"][0]["category"],"cross")
        legacy=book("dom_fusion",display=dict(eligible=raster(95),counts=dict(fallback=3,displacement=4)))
        self.assertFalse(inspect(legacy,diag())["findings"][0]["mapped"])

    def test_partial_legacy_goals_and_bad_indexes_leave_coverage_but_no_positive_verdict(self):
        b=book(valid=100)
        b.snap["targets"]={"settings":{}}
        p=inspect(b,dict(diag(),clipped=True))
        self.assertEqual(p["counts"]["valid"],100)
        self.assertEqual(p["status"],"依据不全")
        self.assertTrue(p["goal"]["unknown"])
        self.assertTrue(p["warnings"])

    def test_check_report_bound_to_exact_product_role_file_and_sample_count(self):
        views,b=Mock(),book()
        top=dict(role="product",sha256="b"*64,valid=20,count=22,stats=dict(n=20,orbits=1,rmse=2.0))
        for change in ({},{"role":"stereo"},{"sha256":"a"*64},{"stats":dict(n=22,orbits=1,rmse=2.0)}):
            v=dict(layers=[top|change],repeated=False,related=[])
            step=dict(result=dict(validation=v))
            parent=SimpleNamespace(steps={"residuals":step},invalid={},
                state=dict(completed=[step],hash="p",status="succeeded"))
            info=dict(id="1"*32,step="final",status="held_out",purpose="check",version="p",
                      record=fingerprint([step]))
            views.books.get.return_value=parent
            with self.subTest(change=change),patch.object(delivery_plan,"checks",return_value=[info]):
                summary=qa._inspection(result_review.quality(views,b,{"final"}),b.steps["final"])
                self.assertEqual(summary["incomplete"],bool(change))
                self.assertEqual(summary["single_track"],not change)
                self.assertEqual(summary["usable"],int(not change))

    def test_reject_running_trials_candidates_invalid_and_mixed_versions(self):
        views=Mock()
        b=book()
        for obj in (dict(attempt=2),dict(status="partial"),dict(updated_at="wrong"),dict(steps=["final"]*2),
                    dict(steps=["candidate"]),dict(steps=["final",{}]),dict(extra="/path")):
            with self.assertRaises(ValidationError):
                qa.assess(views,b,query(b)|obj)
        b.state.update(status="running")
        with self.assertRaises(ValidationError):
            qa.assess(views,b,query(b))
        b.state.update(status="partial")
        b.snap["options"]["trial"]={}
        with self.assertRaises(ValidationError):
            qa.assess(views,b,query(b))
        del b.snap["options"]["trial"]
        b.steps["final"]["result"]["candidate"]=True
        with self.assertRaises(ValidationError):
            qa.assess(views,b,query(b))
        b.steps["final"]["result"]["candidate"]=False
        b.invalid["final"]="已失效"
        with self.assertRaises(ValidationError):
            qa.assess(views,b,query(b))
        views.issues.overview.assert_not_called()

    def test_dem_and_dom_are_assessed_separately_in_same_run(self):
        b=book("dem",82,mode="stereo_dom")
        dem=b.steps["final"]
        image=dict(id="image",kind="mosaic",result=dict(raster=raster(56)))
        b.steps["image"]=image
        b.state["completed"].append(image)
        b.snap["steps"].append(dict(id="image",kind="mosaic",dependencies=["final"]))
        b.layers["image/product"]=dict(b.layers["final/product"],id="image/product",kind="mosaic",
                                      type="image",step="image",sha256="e"*64)
        b.layer=b.layers.__getitem__
        b.snap["options"]["bundle"]=True
        camera=dict(initial=dict(count=22,median_px=2),final=dict(count=20,median_px=.15))
        refs=[dict(role=k,sha256="c"*64) for k in ("left_adjust","right_adjust")]
        b.state["completed"].insert(0,dict(id="bundle",kind="bundle",files=refs,result=dict(adjustment=[camera,camera])))
        views=Mock()
        views.issues.overview.return_value=(None,"deferred")
        proof_pair=proof(planar=[dict(step="image",id="a"*64,n=12,total=13,rmse=2.5,status="dependent")])
        with patch.object(result_review,"quality",return_value=proof_pair):
            result=qa.assess(views,b,query(b)|dict(steps=[dem["id"],image["id"]]))
        a,c=result["products"]
        self.assertEqual([a["counts"]["valid"],c["counts"]["valid"]],[82,56])
        self.assertEqual(a["inspection"]["usable"],0)
        self.assertEqual(c["inspection"]["sample"]["id"],"a"*64)
        self.assertEqual(result["adjustment"]["pairs"][0]["after"],.15)
        b.invalid["bundle"]="过期"
        self.assertIsNone(qa._relative_adjustment(b))

    def test_bounded_scans_do_not_read_raw_or_evict_manual_work(self):
        views,b=Mock(),book()
        views.analysis.lock.locked.return_value=False
        store=result_issues.IssueStore(views)
        with patch.object(result_issues,"evidence") as evidence:
            b.grids["output"]["width"]=result_issues.AUTO_CELLS
            self.assertIsNone(store.overview(b,"final/product")[0])
            evidence.assert_not_called()
            b.grids["output"]["width"]=10
            evidence.return_value=({"cloud":{"path":"legacy"}},[])
            self.assertIsNone(store.overview(b,"final/product")[0])
            store.data.update({i:dict(automatic=False) for i in range(3)})
            self.assertIsNone(store.overview(b,"final/product")[0])
            self.assertEqual(list(store.data),[0,1,2])
        views.analysis.run.assert_not_called()


@skipUnless(fixtures.PREFIX and fixtures.AVAILABLE,"需要本地 GDAL 小样环境")
class RasterAssessment(TestCase):
    def test_area_real_holes_cache_and_read_only(self):
        with TemporaryDirectory() as wd:
            svc,tid,rid=example(Path(wd))
            self.addCleanup(svc.results.close)
            v=svc.results
            b=v.books.get(tid,rid)
            versions=svc.production.list(tid).get("versions")
            index=b.file("mosaic/product")
            before=index.read_bytes()
            body=dict(hash=b.state["hash"],assessment=query(b)|{"steps":["mosaic"]})
            p=v.request(tid,rid,"quality",body)["products"][0]
            self.assertEqual(p["counts"]["area"],384)
            self.assertEqual((p["spatial"]["interior"],p["spatial"]["edge"]),(1,1))
            self.assertEqual(p["spatial"]["interior_cells"],2)
            self.assertFalse(p["inspection"]["records"])
            with patch.object(v.analysis,"run",side_effect=AssertionError("重复计算")),patch.object(result_issues,"AUTO_CELLS",1):
                self.assertEqual(v.request(tid,rid,"quality",body)["products"][0],p)
                v.issues.ensure(b,"mosaic/product",None)
            self.assertTrue(all(not rec["automatic"] for rec in v.issues.data.values()))
            key="mosaic/product"
            win=result_issues.scope(b.grids["output"],None)
            old=fingerprint([tid,rid,b.version,key,win,2])
            self.assertNotEqual(v.issues.ensure_window(b,key,win),old)
            self.assertEqual(v.issues.ensure_window(b,key,win,old),old)
            with self.assertRaises(ValidationError):
                v.issues.ensure_window(b,key,[0,0,5,5],old)
            # Attach a controlled 3 m east, 4 m north measurement only in this
            # disposable task. The next summary must reflect the same check.
            x0,_,_,y1=b.grids["output"]["extent"]
            ref=math.degrees(120/1737400)
            point=dict(id="test",lon_deg=ref,lat_deg=ref,sigma_xy_m=.5,light="light",
                       column=(120-x0)/30-.5+.1,row=(y1-120)/30-.5-4/30)
            spec=dict(layer=key,version=b.version,purpose="dependent",source="模拟已知差",
                      source_version="v1",rows=[point],limit_m=4,frame=xy.survey.FRAME)
            report=v.request(tid,rid,"xy_run",spec)
            info=v.request(tid,rid,"quality",body)["products"][0]["inspection"]
            self.assertEqual(info["external"],0)
            self.assertEqual(info["sample"]["id"],report["id"])
            self.assertAlmostEqual(info["sample"]["rmse"],5,places=5)
            self.assertEqual(index.read_bytes(),before)
            self.assertEqual(svc.production.list(tid).get("versions"),versions)
            index.rename(index.with_suffix(".gone"))
            with self.assertRaises(ValidationError):
                v.request(tid,rid,"quality",body)
