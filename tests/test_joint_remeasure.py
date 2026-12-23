"""Fine-grid optical review must stay a diagnostic of held-out observations."""
import csv
import io
import json
import math
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from planetary_workbench import control_ground, control_partition, joint_replay
from planetary_workbench import joint_fine_report as report, joint_fine_source as source, joint_remeasure as review
from planetary_workbench.auditstate import fingerprint
from planetary_workbench.dependencies import child_environment
from planetary_workbench.domain import ValidationError
from test_control_match import PREFIX


RUN="f"*32
REQUEST=dict(run=RUN,radius_m=28.,secondary_m=40.,search_m=16.)
SETTINGS=dict(radius_px=28,second_px=40,reach_px=16)


def grid(res=1):
    return dict(extent=[0,0,3072,3072],width=int(3072/res),height=int(3072/res),
                proj="moon",resolution_m=res)


def source_plan(role="tune"):
    opts=control_ground.options(dict(block=384,holdout=role,stride=3,seed=0))
    spec=dict(region_sha256=fingerprint({"r":1}),grid=grid(2),options=opts)
    snap=dict(images=[{"product_id":p} for p in ("A","B")],options=dict(mode="ortho"),
              grids=dict(output=grid()),region={"r":1})
    return spec,snap


def qualify(k,err=2,eligible="used"):
    row=dict(point=k,a=0,b=1,sensor="cross",eligibility=eligible)
    if err is not None:
        row["adjusted"]=[err,0]
    return row


def base(key="one",**kw):
    return dict(track=key,edge=[0,1],support="supported",xy=[[10,20],[13,20]],first={"score":.8},**kw)


class FineOptions(unittest.TestCase):
    def test_parameters(self):
        self.assertEqual(source.settings(REQUEST,1),SETTINGS)
        self.assertEqual(source.settings(REQUEST,3),dict(radius_px=9,second_px=13,reach_px=6))
        for changed in [dict(run="../../"),dict(run=None),dict(run=""),dict(radius_m=True),
                        dict(radius_m=float("nan")),dict(search_m=float("inf")),dict(radius_m="6"),
                        dict(radius_m=0),dict(secondary_m=28.01),dict(radius_m=40),
                        dict(secondary_m=161),dict(search_m=96.1),dict(search_m=4),dict(path="x")]:
            with self.subTest(changed=changed),self.assertRaises(ValidationError):
                source.settings(REQUEST|changed,1)

    def test_require_same_task_nominal_finer_and_lattice(self):
        spec,snap=source_plan()
        ok=dict(status="succeeded")
        self.assertEqual(source._selected(snap,ok,spec,["B","A"])["grid"]["block"],768)
        for changed in [dict(camera_solution={"id":"old"}),dict(upstream={}),dict(options=dict(mode="geometry")),
                        dict(images=[{"product_id":"A"}]*2),dict(images=[{"product_id":"A"}]),
                        dict(region={"r":2}),dict(grids=dict(output=grid(2))),dict(grids=dict(output=grid(1.1))),
                        dict(grids=dict(output=grid()|{"proj":"earth"}))]:
            with self.subTest(changed=changed),self.assertRaises(ValidationError):
                source._selected(snap|changed,ok,spec,["B","A"])
        with self.assertRaises(ValidationError):
            source._selected(snap,dict(status="running"),spec,["A","B"])
        with self.assertRaisesRegex(ValidationError,"终检"):
            source._selected(snap,ok,source_plan("both")[0],["A","B"])

    def test_list_finer_and_explain_rejected_runs(self):
        target,snap=source_plan()
        target.update(run="0"*32,camera=[{},{}])
        service=Mock()
        prod=service.production
        prod._run.side_effect=lambda task,key:Path(key)
        runs={str(i)*32:r for i,r in enumerate((snap,snap,snap|{"camera_solution":{"v":1}},
              snap|{"region":{"r":2}},snap|{"grids":{"output":grid(.8+0.01)}},
              snap,snap|{"options":{"mode":"calibrate"}},snap|{"images":[{"product_id":"B"}]},
              snap|{"grids":{"output":grid(3)}}))}
        prod.list.return_value={"items":[dict(id=k,created_at="now") for k in runs]}
        notes=[]
        with patch.object(source,"snapshot_for",side_effect=lambda p,s:runs[p.name]), \
             patch.object(source,"read_status",side_effect=lambda p:dict(status="paused" if p.name[0]=="5" else "succeeded")):
            result=source.choices(service,"task",target,notes=notes)
        self.assertEqual([x["run"] for x in result],["1"*32])
        self.assertEqual(len(notes),5)
        for reason in ("平差后","内环","整像元","已暂停","全部影像"):
            self.assertIn(reason," ".join(notes))

    def test_do_not_offer_check_only_for_remeasurement(self):
        spec=source_plan("check")[0]|dict(camera=[{},{}])
        notes=[]
        self.assertEqual(source.choices(None,"task",spec,notes=notes),[])
        self.assertIn("没有调参格",notes[0])

    def test_require_unedited_tune_source(self):
        m=[dict(index=i,active=True,sample=i,line=i+1) for i in [0,1]]
        net=dict(overrides=dict(T=dict(status="tune",measures=m)))
        t=dict(T=dict(purpose="tune",edges=[(0,1)],sl={0:(0,1),1:(1,2)}))
        for mode in ("fit","check"):
            with self.assertRaises(ValidationError):
                list(source.anchors(net,{"T":dict(t["T"],purpose=mode)},dict(grid=grid())))
        with patch.object(source.joint_orthos,"observation") as taken:
            m[1]["line"]=2.25
            self.assertEqual(list(source.anchors(net,t,dict(grid=grid()))),[(("T",0,1),None)])
            taken.assert_not_called()

    def test_intersect_full_tune_cell_in_all_grids(self):
        spec,snap=source_plan()
        coarse=control_partition.describe(spec["grid"],spec["options"])
        fine=control_partition.reuse(coarse,snap["grids"]["output"])["grid"]
        self.assertEqual(review.bounds((300,2900),[coarse,fine]),[0,0,768,768])
        with self.assertRaises(ValidationError):
            review.bounds([1300,2900],[coarse,fine])
        for cell in [(0,0),(1,1),(2,2),(3,3)]:
            i,j=cell
            xy=(i*768+200,3072-j*768-200)
            box=review.bounds(xy,[coarse,fine])
            self.assertEqual(box,[i*768+int(i!=0),j*768+int(j!=0),(i+1)*768,(j+1)*768])
            for x in (box[0],box[2]-1):
                for y in (box[1],box[3]-1):
                    for g in [coarse,fine]:
                        self.assertEqual(control_partition.locate(g,[x+.5,3071.5-y]),"tune")
        self.assertEqual(control_partition.locate(coarse,[768.5,3072-768.5]),"tune")
        self.assertNotEqual(control_partition.locate(coarse,[768.5,3072-800.5]),"tune")

    def test_block_moved_seed_before_camera_access(self):
        spec,snap=source_plan()
        coarse=control_partition.describe(spec["grid"],spec["options"])
        fine=control_partition.reuse(coarse,snap["grids"]["output"])["grid"]
        tracks={"one":dict(purpose="tune",edges=[(0,1),(0,2)])}
        seeds=[(("one",0,1),[[120,2950],[125,2950]]),(("one",0,2),[[120,2950],[123,2950]])]
        detail=dict(grid=fine,algorithm=source.fingerprint_method(),thresholds=spec["options"])
        plan=dict(remeasure=detail,source_grid=coarse,target_grid=coarse,pad_m=1.)
        bundle=dict(camera=[],ortho=[],terrain={})
        def measure(runtime,b,opts,items,advance,domain):
            for row in items:
                row.update(first={"score":.9},support="supported")
                xy=[[120,2950],[801,2950]] if row["edge"][1]==2 else row["xy"]
                yield row,dict(forward=dict(xy=xy,xyz=[[1]*3,[2]*3]))
        with (patch.object(source,"verify",return_value=bundle),patch.object(source,"unchanged"),
              patch.object(source,"anchors",return_value=seeds),patch.object(review,"optical",side_effect=measure),
              patch.object(control_ground,"_points") as points):
            runtime=type("Fake",(),{"poll":lambda: None})()
            _,rows,variants=review.propose(None,plan,runtime,None,dict(images=[]),tracks,None,spec,
                                          joint_replay.FitLocations(50),None)
            self.assertFalse(variants)
            self.assertFalse(any(g["points"] for g in points.call_args.args[3].values()))
            out=review.combine(rows,[qualify("one"),qualify("one")|dict(b=2)],[])
            for row in out:
                self.assertEqual(row["status"],"other_group")
                self.assertIsNone(row["xy"])
                self.assertNotIn("first",row)

    def test_quality_is_optical_not_adjusted_error(self):
        limits=control_ground.options({})
        peak=dict(delta=[1.,1.],reverse=[-1.,-1.],score=.9,gap=.2,closure=.01)
        checks=[({}, "supported"),({"missing":["masked"]},"masked"),({"first":None},"no_peak"),
                ({"second":None},"second_scale"),({"first":dict(peak,gap=.01)},"ambiguous"),
                ({"second":dict(peak,score=.3)},"weak"),({"first":dict(peak,closure=1.3)},"reciprocal"),
                ({"second":dict(peak,reverse=[-1,2.5])},"unstable"),({"outside":True},"outside")]
        for delta,name in checks:
            self.assertEqual(review.quality(dict(first=peak,second=peak)|delta,1,limits),name)

    def test_paired_only_and_nonselected_direction(self):
        inputs={"a":(2,[2.,1.,1.]),"b":(0,[0.,.5,.25]),"c":(3,[3.,2.,4.]),
                "d":(2,[2.,None,.1]),"e":(1,[1.,1.,1.]),"f":(None,[2.,2.,2.])}
        rows,old,new={},[],[]
        for x,(err,values) in inputs.items():
            rows[x,0,1]=base(x)
            old.append(qualify(x,err))
            new.extend(qualify((x,0,1,k),v) for k,v in zip(review.VARIANTS,values))
        out=review.combine(rows,old,new)
        self.assertEqual([r["change"] for r in out],["better","worse","mixed","missing","unchanged","missing"])
        g=report.group(out)
        self.assertEqual((g["total"],g["paired"],g["paired_tracks"]),(6,4,4))
        self.assertEqual(g["errors"]["original"]["rmse"],math.sqrt(14/4))
        self.assertEqual(g["errors"]["forward"]["n"],4)
        self.assertEqual(report.group([out[3]])["errors"]["same"],dict(n=0))

    def test_completed_prefix_keeps_multiview_track_intact(self):
        from lunar_tie_isolation import complete_tracks
        rows={"p":dict(purpose="tune",sl={0:[],1:[],3:[]},edges=[(0,1),(1,3)]),
              "q":dict(purpose="tune",sl={0:[],2:[]},edges=[(0,2)])}
        ready,waiting=complete_tracks(rows,1,3)
        self.assertEqual(list(ready),["q"])
        self.assertEqual(waiting,[dict(track="p",ready=[[0,1]],awaiting=[4])])
        complete,waiting=complete_tracks(rows,4,4)
        self.assertEqual(complete,{"p":rows["p"]})
        self.assertFalse(waiting)
        self.assertEqual(complete_tracks(rows,1,4,["q"])[0],{"q":rows["q"]})
        with self.assertRaises(ValidationError):
            complete_tracks({"q":rows["q"]|{"purpose":"check"}},1,4)

    def test_one_failed_isolation_masks_entire_multiview_track(self):
        rows={("one",0,1):base(native={"same":[[1,1],[3,3]]}),("one",0,2):base()|dict(edge=[0,2])}
        records=review.combine(rows,[qualify("one"),qualify("one")|dict(b=2)],
                               [qualify(("one",0,1,"reverse"),1,"other_group")])
        for row in records:
            self.assertEqual(row["change"],"missing")
            self.assertIsNone(row["xy"])
            self.assertTrue(set(["native","first",*review.METHODS]).isdisjoint(row))


class ReportTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work=Path(tmp.name)
        self.plan=dict(scene_map=[{"product":"NAC-A"},{"product":"Shadow-B"}],network_sha256="n",
                       source=dict(solution_sha256="v"),remeasure=dict(grid=grid(),base_run="coarse",
                       request=REQUEST,settings=SETTINGS))
        self.plan.update(task_id="task",run_id="net",version="v")
        rows=[]
        for i in range(43):
            r=base("p"+str(i))|dict(sensor="cross",change="worse",status="common",original=[0.,1.],same=[0.,1.],
                                    forward=[0.,i+2.],reverse=[0.,i+3.])
            r.pop("first")
            r["positions"]={k:[[i,-88],[i+.1+j*.01,-88.05]] for j,k in enumerate(review.METHODS)}
            rows.append(r)
        rows.append(dict(track=" =bad",edge=[0,1],support="masked",status="masked",sensor="cross",change="missing"))
        summary=report.write(self.work,self.plan,rows,lambda:None)
        self.body=dict(token="ok",group="all",change="all",page=0,search="")
        data=dict(plan=self.plan,state=dict(result_sha256="ok"),result=dict(remeasure=summary,region=None))
        self.data,self.rows=data,rows
        p=patch("planetary_workbench.joint_transfer_jobs.detail",return_value=data)
        p.start()
        self.addCleanup(p.stop)

    def test_filter_before_paging_and_csv(self):
        page=report.page(self.work,self.body)
        self.assertEqual((page["total"],page["pages"],len(page["items"])),(44,3,20))
        self.assertEqual(page["items"][0]["track"],"p42")
        hit=report.page(self.work,dict(self.body,group="cross",search="P0",page=5))
        self.assertEqual((hit["total"],hit["items"][0]["index"],hit["page"]),(1,0,0))
        self.assertEqual(report.page(self.work,dict(self.body,group="supported",search="nac"))["total"],43)
        missing=report.page(self.work,dict(self.body,change="missing"))
        self.assertIsNone(missing["items"][0]["errors"]["original"])
        table=list(csv.DictReader(io.StringIO(report.export(self.work,"ok").decode("utf-8-sig"))))
        self.assertEqual(len(table),44)
        self.assertEqual(table[-1]["track"],"' =bad")
        self.assertEqual(table[-1]["reverse_length_m"],"")
        self.assertEqual(table[-1]["absolute_accuracy"],"not_evaluated")
        self.assertTrue(all(r["purpose"]=="tune" and r["fine_run"]==RUN for r in table))

    def test_map_coordinates_follow_direction_and_not_page(self):
        args=dict(token="ok",group="all",change="all",variant="forward",search="",location="A",
                  options=dict(purpose="tune",solution_sha256="ok"))
        self.assertEqual(report.page(self.work,dict(self.body,group="attention"))["paired"],0)
        one=report.spatial(None,self.work,args)
        two=report.spatial(None,self.work,dict(args,location="B"))
        self.assertEqual(one["summary"]["used"],43)
        self.assertEqual(one["summary"],two["summary"])
        self.assertEqual(one["summary"]["longer"],43)
        self.assertEqual(len(one["markers"]),43)
        for a,b in zip(one["markers"],two["markers"],strict=True):
            self.assertEqual(a["coords"][0],b["coords"][0])
            self.assertNotEqual(a["coords"][1],b["coords"][1])
            self.assertEqual(a["measurement"]["index"],b["measurement"]["index"])
            self.assertEqual(b["delta"],b["measurement"]["index"]+1)
            self.assertNotIn("native",a["measurement"])
        x=report.spatial(None,self.work,dict(args,search="p42",variant="same"))
        self.assertEqual(len(x["markers"]),1)
        self.assertEqual(x["markers"][0]["delta"],0)
        for bad in [dict(group="fit"),dict(location="C"),dict(variant="original"),dict(path="x"),
                    dict(options=dict(args["options"],purpose="check"))]:
            with self.assertRaises(ValidationError):
                report.spatial(None,self.work,args|bad)

    def test_fine_neighborhood_uses_frozen_reference_and_not_page_or_map_limit(self):
        from types import SimpleNamespace
        from planetary_workbench import joint_support, joint_transfer, joint_neighborhood, production
        from test_joint_neighborhood import fixture
        self.work=self.work/"local"
        self.work.mkdir()
        for r in self.rows[:-1]:
            r["native"]={name:[[9,10,0,0],[40,31,0,0]] for name in review.VARIANTS}
        self.data["result"]["remeasure"]=report.write(self.work,self.plan,self.rows,lambda:None)
        self.plan["prior_sha256"]="fit"
        template=dict(sensor="cross",zone="inside",eligibility="used",a=0,b=1,
                      coords=[(310,-89.),(311,-89.1)],before=(3,4),adjusted=(0,1))
        tracks={f"p{i}":dict(sl={0:(9,10),1:(0,0)}) for i in range(43)}
        path=self.work/"tune.csv"
        joint_transfer.export_rows(path,[dict(template,point=k) for k in tracks],tracks,
                                   self.plan["scene_map"],lambda:None)
        self.data["result"].update(csv_sha256=production.digest(path),projection=dict(mode="south",radius=1737400))
        opts=dict(purpose="tune",solution_sha256="ok",nearby=dict(radius=5,group="direct"))
        args=dict(token="ok",group="all",change="worse",variant="forward",search="",location="A",options=opts)
        service=SimpleNamespace(control=SimpleNamespace(root=self.work))
        with (patch.object(joint_support,"SHOW_LIMIT",1),
              patch.object(joint_neighborhood,"load",return_value=fixture(group="direct"))):
            a=report.spatial(service,self.work,args)
            b=report.spatial(service,self.work,args|dict(location="B"))
            self.assertEqual(a["nearby"],b["nearby"])
            self.assertEqual(a["nearby"]["changed_group"],43)
            self.assertEqual(len(a["markers"]),1)
            hit=a["markers"][0]["nearby"]
            self.assertEqual((hit["count"],hit["comparison"]["count"]),(2,0))
            self.assertIsNone(hit["comparison"]["departure_m"])
            self.assertEqual(hit["comparison"]["displacement_px"][0],0)
            blob=report.spatial(service,self.work,args|dict(location="B"),export_local=True)
            rows=list(csv.DictReader(io.StringIO(blob.decode("utf-8-sig"))))
            self.assertEqual(len(rows),43)
            self.assertTrue(all(r["nearby_group"]=="direct" and r["B_direct_within_radius"]=="0"
                                and r["grid_location"]=="B" and r["B_line_b_1based"]=="32"
                                and r["line_b_1based"]=="1.0" and r["absolute_accuracy"]=="not_evaluated"
                                for r in rows))
            with self.assertRaises(ValidationError):
                report.spatial(service,self.work,args|dict(options=dict(opts,nearby={"radius":True,"group":"all"})))
            path.write_bytes(b"changed")
            with self.assertRaises(ValidationError):
                report.spatial(service,self.work,args)

    def test_reject_changed_records_and_external_coordinates(self):
        for change in [dict(token="other"),dict(group="check"),dict(page=True),dict(page=-1),dict(path="/"),
                       dict(change="preferred"),dict(search="x"*129)]:
            with self.assertRaises(ValidationError):
                report.page(self.work,self.body|change)
        windows=dict(token="ok",variant="forward",index=0,side=129,space="native")
        for change in [dict(xy=[1,1]),dict(path="path"),dict(index=True),dict(index=88),dict(variant="check"),
                       dict(space="fake"),dict(side=3),{}]:
            with self.assertRaises(ValidationError):
                report.windows(None,self.work,windows|change)
        (self.work/"remeasure.jsonl").write_bytes(b"wrong")
        with self.assertRaises(ValidationError):
            report.export(self.work,"ok")


# A georeferenced pattern with negative radiance and an independently shifted
# second image. Only the two observed coordinates can recover the known motion.
EXPERIMENT="""
import cv2 as cv
import numpy as np
import runpy,sys,json
from osgeo import gdal,osr
gdal.UseExceptions()
osr.UseExceptions()
cv.setNumThreads(1)
worker=runpy.run_path(sys.argv[1])
s=osr.SpatialReference()
s.SetFromUserInput("+proj=stere +lat_0=-90 +lon_0=0 +R=1737400 +units=m +type=crs")
def save(name,a,kind="ortho",x=10000):
    h,w=a.shape
    with gdal.GetDriverByName("GTiff").Create(name+".tif",w,h,1,gdal.GDT_Float32) as ds:
        ds.SetSpatialRef(s)
        ds.SetGeoTransform((x,2,0,1000,0,-2))
        ds.SetMetadata(dict(WORKBENCH_PRODUCT=kind,WORKBENCH_RUN="orig",LUNAR_RADIUS_M="1737400",
                            SURFACE="reference_dem",HEIGHT_REFERENCE="sphere_1737400",
                            SOURCE_PRODUCT_ID=name,PIXEL_VALUES="radiance"))
        b=ds.GetRasterBand(1)
        b.SetNoDataValue(-9999.)
        if kind=="reference":b.SetUnitType("m")
        b.WriteArray(a)
size=385
rng=np.random.default_rng(710)
img=cv.GaussianBlur(rng.normal(size=(size,size)).astype("f4"),(0,0),1.25)
terrain=np.full_like(img,-900.)
other=np.roll(img,(4,-5),axis=(0,1))*.0005-.003
save("ref",terrain,"reference")
save("a",img)
save("b",other)
def xy(x,y):
    return [10001+2*x,999-2*y]
grid=dict(extent=[10000,1000-size*2,10000+size*2,1000],resolution_m=2,width=size,height=size)
views={str(i):dict(path=name+".tif",product=name,unit="radiance") for i,name in enumerate("ab")}
args=dict(run="orig",grid=grid,ortho=views,terrain=dict(path="ref.tif"),radius_px=17,second_px=25,reach_px=10)
def measure(box=(0,0,size,size),points=None):
    entry=dict(edge=[0,1],xy=points or [xy(175,200),xy(174,201)],bounds=[box,box])
    result=worker["measure"](dict(args,items=[entry]))[0]
    json.dumps(result,allow_nan=False)
    return result
t=measure()
assert all(t[k] and t[k]["score"]>.93 for k in ("first","second")),t
np.testing.assert_allclose(t["first"]["delta"],[-8,-6],atol=.22)
np.testing.assert_allclose(t["first"]["reverse"],[8,6],atol=.22)
v=t["positions"]
assert v["forward"]["xy"][0]==v["same"]["xy"][0] and v["reverse"]["xy"][1]==v["same"]["xy"][1]
assert all(z["xyz"][0]!=z["xyz"][1] for z in v.values())
assert all(abs(np.linalg.norm(p)-1736500)<.0001 for z in v.values() for p in z["xyz"])
# Same visible data, completely different invalid or withheld neighbourhood.
limit=(0,0,230,360)
comparison=measure(limit)
assert comparison["first"]
new=img.copy()
new[:,230:]=rng.normal(2e4,1e4,new[:,230:].shape)
save("a",new)
assert measure(limit)==comparison
edge=measure((0,0,198,360))
assert edge["first"] is None and "window_boundary" in edge["missing"] and set(edge["positions"])=={"same"}
corners=img.copy()
corners[200+30,175+30]=-9999.
save("a",corners)
masked=measure()
assert masked["first"] is None and "masked" in masked["missing"] and set(masked["positions"])=={"same"}
save("a",np.ones_like(img))
assert "low_texture" in measure()["missing"]
save("a",img)
terrain[200,175]=-9999.
save("ref",terrain,"reference")
assert "forward" not in measure()["positions"]
assert measure(points=[xy(-1,0),xy(170,201)])["outside"]
save("a",img,x=10000.5)
try:measure()
except ValueError:pass
else:raise AssertionError("wrong grid")
"""


@unittest.skipUnless(PREFIX,"requires GDAL, OpenCV and NumPy")
class OpticalWindows(unittest.TestCase):
    def test_registration_independent_views_support_and_mask(self):
        with tempfile.TemporaryDirectory() as tmp:
            env=child_environment(PREFIX)
            env.update(HOME=tmp,TMPDIR=tmp,GDAL_PAM_ENABLED="NO",PROJ_NETWORK="OFF")
            p=subprocess.run([str(Path(PREFIX)/"bin/python"),"-I","-B","-c",EXPERIMENT,str(source.WORKER)],
                             cwd=tmp,env=env,timeout=45,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True)
            self.assertEqual(p.returncode,0,p.stdout[-1400:])
