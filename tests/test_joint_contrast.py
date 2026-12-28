"""Only a common target's screened tune observations can compare camera replays."""
from copy import deepcopy
import csv
import io
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from planetary_workbench import joint_contrast as contrast, joint_transfer as transfer
from planetary_workbench.desktop import export_name
from planetary_workbench.domain import ConflictError, ValidationError, validate_region
from planetary_workbench.polar_rectangle import lonlat
from planetary_workbench import joint_transfer_jobs as jobs


class SameMeasurements(unittest.TestCase):
    def setUp(self):
        mapping = [dict(target=i,product=s,raw="input-"+s,current="cub-"+s)
                   for i,s in enumerate(("A","B","C"))]
        self.first = dict(plan=dict(source={"id":"a"*32}, task_id="t",run_id="r",version="v",
            network_sha256="frozen",target_grid={"shape":[11,10]},scene_map=mapping),
            result=dict(projection={"radius":1737400},region={"type":"Polygon"},scope="relative_tune_only",
                        locations="adjusted_endpoints",screened={"groups":{"all":{"total":1}}}),
            surface=("radius_cube","moon"))
        self.second = deepcopy(self.first)
        self.second["plan"]["source"]["id"] = "b"*32
        rows = [dict(point="one",purpose="tune",a=0,b=1,eligibility="used",sensor="cross",
                     zone="inside",coords=[(0,-89),(2,-89)],before=(1.,2.),adjusted=(3.,4.))]
        tracks = {"one":dict(sl={0:(2.,2.5),1:(3.,4.)})}
        with TemporaryDirectory() as tmp:
            path = Path(tmp)/"tune.csv"
            transfer.export_rows(path,rows,tracks,mapping,lambda:None)
            self.raw = path.read_bytes()
        self.a = contrast.read(self.raw,self.first)
        self.b = deepcopy(self.a)
        self.identity = ("one",0,1)

    def test_project_camera_surface_and_solution_binding(self):
        contrast.compatible(self.first,self.second)
        for key in ("version","task_id","run_id","network_sha256","target_grid","scene_map","source"):
            other = deepcopy(self.second)
            other["plan"][key] = self.first["plan"][key] if key=="source" else (list(reversed(other["plan"][key]))
                    if key=="scene_map" else None)
            with self.subTest(key), self.assertRaises(ValidationError):
                contrast.compatible(self.first,other)
        for key in ("scope","locations","projection","region","surface"):
            other = deepcopy(self.second)
            (other if key=="surface" else other["result"])[key] = "other"
            with self.subTest(key), self.assertRaises(ValidationError):
                contrast.compatible(self.first,other)

    def test_pairwise_common_sample_only_missing_and_zero(self):
        original = self.a[self.identity]
        self.a["single-a",0,1] = dict(original,adjusted=(0.,50.))
        self.a["both-missing",0,1] = dict(original,status="boundary",adjusted=None)
        self.b["both-missing",0,1] = dict(original,adjusted=None)
        self.b["single-b",0,1] = dict(original,adjusted=(50.,0.))
        self.b[self.identity].update(adjusted=(0.,0.),zone="outside")
        rows = list(contrast.match(self.a,self.b))
        info = contrast.report(rows,3)
        g = info["groups"]["all"]
        self.assertEqual([g[k] for k in ("total","common","only_first","only_second","neither")],[4,1,1,1,1])
        self.assertEqual(g["first"]["rmse"],5.)
        self.assertEqual(g["second"]["rmse"],0.)
        self.assertEqual(g["delta_rmse"],-5.)
        self.assertEqual((g["shorter"],g["longer"]),(1,0))
        self.assertEqual(info["scenes"][2]["common"],0)
        self.assertNotIn("rmse",info["scenes"][2]["first"])
        self.assertEqual(info["zones"]["changed"]["common"],1)
        self.assertEqual(info["exclusions"],[{"boundary":1,"omitted":1},{"missing_adjusted":1,"omitted":1}])
        self.assertEqual(info["absolute_accuracy"],"not_evaluated")
        self.assertEqual(info["shorter"][0]["track"],"one")
        self.assertEqual(info["shorter"][0]["edge"],(0,1))
        exported = contrast.export(rows,self.first["plan"],self.second["plan"])
        table = list(csv.DictReader(io.StringIO(exported.decode("utf-8-sig"))))
        self.assertEqual(len(table),4)
        self.assertEqual([v["common_delta_length_B_minus_A_m"] for v in table if v["track"]=="one"],["-5.0"])
        self.assertTrue(all(not v["common_delta_length_B_minus_A_m"] for v in table if v["track"]!="one"))

    def test_unknown_not_perfect_and_improvement_swaps_direction(self):
        info = contrast.report(list(contrast.match({},self.a)),3)
        self.assertIsNone(info["groups"]["all"]["delta_rmse"])
        self.assertFalse(info["longer"])
        self.b[self.identity]["adjusted"] = (-6.,8.)
        f = contrast.report(list(contrast.match(self.a,self.b)),3)
        r = contrast.report(list(contrast.match(self.b,self.a)),3)
        self.assertEqual(f["longer"][0]["delta"],5.)
        self.assertEqual(r["shorter"][0]["delta"],-5.)

    def test_common_points_grouped_by_support_in_both_solves(self):
        self.a[self.identity]["envelope"]="both_within"
        self.b[self.identity]["envelope"]="one_beyond"
        for d in [self.a,self.b]:
            d["old",1,2]=dict(d[self.identity],envelope="")
        result=contrast.report(list(contrast.match(self.a,self.b)),3)
        self.assertEqual(set(result["envelopes"]),{"inside_outside","unknown"})
        self.assertEqual(result["envelopes"]["inside_outside"]["common"],1)
        self.assertEqual(result["sensitivity"]["tracks"],2)
        self.assertEqual(result["sensitivity"]["no_sample"],[1])

    def test_duplicate_moved_out_of_order_or_wrong_role(self):
        for field,value in (("sensor","nac"),("positions",(0.,1.,0.,2.)),("before",(1.,1.))):
            other = deepcopy(self.b)
            other[self.identity][field] = value
            with self.subTest(field), self.assertRaises(ValidationError):
                list(contrast.match(self.a,other))
        for raw in (self.raw+self.raw.splitlines(True)[1], self.raw.replace(b",tune,",b",check,"),
                    self.raw.replace(b",A,B,",b",B,A,"), self.raw.replace(b",used,",b",near_fit,"),
                    self.raw.replace(b",3.0,4.0,",b",nan,4.0,")):
            self.assertNotEqual(raw,self.raw)
            with self.assertRaises(ValidationError):
                contrast.read(raw,self.first)

    def test_map_locations_are_swappable_but_delta_and_pair_order_are_fixed(self):
        region = validate_region(dict(kind="polar_polygon",pole="south",parts=[
            dict(vertices=[[-400,-300],[400,-300],[400,300],[-400,300]],
                 holes=[[[-50,-50],[50,-50],[50,50],[-50,50]]])]))
        inside = lonlat(137,136,"south")
        outside = lonlat(8,8,"south")
        self.a[self.identity]["coords"] = [inside,lonlat(138,135,"south")]
        self.b[self.identity].update(coords=[inside,outside],adjusted=(6.,8.))
        self.a["missing",1,2] = dict(self.a[self.identity])
        rows = list(contrast.match(self.a,self.b))
        opts = dict(group="cross",focus=[1],divisions=16)
        def locate(location,**changes):
            return contrast.spatial(rows,list("ABC"),dict(opts,**changes),region,location)
        a,b = locate("A"),locate("B")
        for name,view in zip("AB",(a,b)):
            self.assertEqual(view["contrast"],name)
            marker, = view["markers"]
            self.assertEqual((marker["location"],marker["edge"],marker["delta"]),(name,(0,1),5.))
            self.assertEqual([s["used"] for s in view["by_scene"]],[1,1,0])
            self.assertEqual([s["edge"] for s in view["edges"]],[(0,1)])
            s = view["summary"]
            self.assertEqual((s["longer"],s["shorter"],s["previous"]["rmse"],s["adjusted"]["rmse"]),(1,0,5.,10.))
        self.assertEqual((a["summary"]["inside"],b["summary"]["boundary"]),(1,1))
        self.assertEqual((a["spatial"]["tested"],b["spatial"]["tested"]),(1,0))
        selected, = [e for e in a["spatial"]["metrics"] if e["used"]]
        self.assertEqual((selected["previous"],selected["rmse"],selected["delta"]),(5.,10.,5.))
        self.assertEqual((selected["longer"],selected["shorter"]),(1,0))
        self.assertEqual(locate("A",cell=selected["id"])["markers"],a["markers"])
        self.assertEqual(locate("B",cell=selected["id"])["markers"],[])
        for filters in (dict(focus=[2]),dict(group="nac")):
            empty = locate("B",**filters)
            self.assertEqual(empty["markers"],[])
            self.assertEqual(empty["spatial"]["tested"],0)
            self.assertEqual(empty["summary"]["adjusted"],{"n":0})

    def test_compare_rejects_stale_versions_and_terminal_check_access(self):
        for data,k in ((self.first,"a"),(self.second,"b")):
            data["state"] = dict(id=k*32,result_sha256=k*64)
        a,b = "a"*64,"b"*64
        wrong = "c"*64
        body = dict(baseline="a"*32,token=jobs.fingerprint([a,b]))
        options = dict(solution_sha256=body["token"],purpose="tune")
        def source(run,key):
            return self.first if key=="a"*32 else self.second
        with patch.object(jobs,"_comparison_input",side_effect=source), patch.object(jobs,"checked_bytes") as read:
            def compare(params=body,**extra):
                return jobs.compare(Path("run"),"b"*32,params,**extra)
            for x,y in ((a,wrong),(wrong,b),(b,a)):
                with self.assertRaises(ValidationError):
                    compare(dict(baseline="a"*32,a_sha256=x,b_sha256=y))
            with self.assertRaises(ValidationError):
                compare(dict(body,token=wrong),export=True)
            for changes,location in ((dict(purpose="check"),"A"),(dict(scope="all"),"B"),
                                     (dict(group="fit"),"B"),({},"C")):
                with self.subTest(changes), self.assertRaises(ValidationError):
                    compare(spatial=(None,dict(options,**changes),location))
            with self.assertRaises(ConflictError):
                compare(spatial=(None,dict(options,solution_sha256=wrong),"A"))
            read.assert_not_called()

    def test_versioned_export_name_is_strict(self):
        name="camera-contrast-dad300cc-dd998bad.csv"
        self.assertEqual(export_name(name),name)
        self.assertNotEqual(export_name("../"+name),name)
