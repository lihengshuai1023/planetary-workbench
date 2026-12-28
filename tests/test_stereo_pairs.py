"""无联网、无大影像的像对评价回归，保留真实的检索入库和景号归并。"""
import json
import math
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from planetary_workbench import stereo_pairs as sp
from planetary_workbench.domain import ConflictError, MOON_CRS, ValidationError
from planetary_workbench.service import WorkbenchService
from test_production_rasters import REGION
from test_shapefiles import AVAILABLE


def rows():
    from shapely.geometry import box
    base = dict(identifier="M101500739RE", start_time="2020-01-01T00:00:00Z", resolution=1,
                pgg_search=box(-.02,-.02,.02,.02).wkb_hex, incidence_angle=40, emission_angle=5,
                sub_spacecraft_longitude=-.5,sub_spacecraft_latitude=0,target_center_distance=1837.4,
                sub_solar_latitude=0,sub_solar_longitude=40,edr_cdr_indicator="EDR")
    other = dict(base,identifier="M101500740RE",start_time="2020-01-03T00:00:00Z",resolution=1.5,
                 sub_spacecraft_longitude=.5,incidence_angle=42,sub_solar_longitude=42)
    return [base, dict(base,identifier="M101500739RC",edr_cdr_indicator="CDR"),other]


def search(service, tid, candidates=None):
    candidates = candidates if candidates is not None else rows()
    response = [{"dataset":"luna_lroc_pds_nac_edrcdr","data":candidates,"total_count":len(candidates)}]
    with patch("planetary_workbench.online_search.fetch", return_value=(response,"test")):
        return service.searches.search(tid,{"source":"lroc_nac","text":"M1015","use_region":False})


def add_local(service,tid,root,footprint=True,*,suffix=".IMG"):
    from shapely.geometry import mapping, box
    for raw in rows()[::2]:
        file = root/(raw["identifier"]+suffix)
        file.write_bytes(b"test image")
        meta = dict(product_id=file.stem,observed_at=raw["start_time"],resolution_m=raw["resolution"])
        if footprint:
            meta.update(footprint=mapping(box(-.02,-.02,.02,.02)),coordinate_system=MOON_CRS,
                        sub_spacecraft_longitude=raw["sub_spacecraft_longitude"],sub_spacecraft_latitude=0,
                        spacecraft_altitude_m=100000,incidence_deg=raw["incidence_angle"])
        Path(str(file)+".meta.json").write_text(json.dumps(meta))
        service.catalog.import_path(tid,str(file))


@unittest.skipUnless(AVAILABLE,"需要投影和几何依赖")
class StereoPairTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.service = WorkbenchService(self.root/"state")
        self.tid = self.service.store.create_task({"name":"像对评价"})["id"]
        self.service.store.update_task(self.tid,{"revision":1,"task":{"name":"像对评价"},"region":REGION})
        self.page = search(self.service,self.tid)
        self.query = {"source":"online","search_id":self.page["id"]}

    def review(self,**kw):
        return self.service.pairs.run(self.tid,{**self.query,**kw})

    def test_stop_or_revision_change_during_final_counts_keeps_previous_preview(self):
        review=self.service.pairs
        previous=self.review()
        before=(review.last_selection,review.last_preview,review.last_verification)
        def interrupt(*args):
            active=review.status(self.tid)
            self.assertTrue(review.stop(self.tid,{"id":active["id"]})["stopping"])
            return {}
        with patch.object(sp.ec,"pending_counts",interrupt),self.assertRaisesRegex(ValidationError,"已停止"):
            self.review()
        self.assertEqual(before,(review.last_selection,review.last_preview,review.last_verification))
        data,_=review.preview(self.tid,dict(token=previous["selection_token"],indices=[0],mask="texture"))
        self.assertEqual(data["matched"],1)
        self.assertFalse(review.status(self.tid)["running"])
        self.assertNotEqual(previous["selection_token"],self.review()["selection_token"])
        def edit(*args):
            self.service.store.update_task(self.tid,{"revision":previous["revision"],"task":{"name":"变更任务"},"region":REGION})
            return {}
        with patch.object(sp.ec,"pending_counts",edit),self.assertRaisesRegex(ConflictError,"任务已变更"):
            self.review()

    def test_local_selected_members_allow_reorder_but_not_replacement(self):
        add_local(self.service,self.tid,self.root)
        add_local(self.service,self.tid,self.root,suffix=".cub")
        refs=self.service.catalog.references(self.tid)
        # 每景两个产品。保持总数不变，改选同一景的另一个本地文件。
        ids=[r["id"] for r in refs if r["path"].endswith(".IMG")]
        self.service.catalog.select(self.tid,ids)
        opts=dict(source="local",selected=True,selected_ids=list(reversed(ids)))
        self.assertEqual(self.review(**opts)["matched"],1)
        original=sp.evaluate
        def replace(*args,**kwargs):
            result=original(*args,**kwargs)
            self.service.catalog.select(self.tid,[r["id"] for r in refs if r["path"].endswith(".cub")])
            return result
        with patch.object(sp,"evaluate",replace),self.assertRaisesRegex(ConflictError,"本地勾选"):
            self.review(**opts)
        with self.assertRaisesRegex(ConflictError,"本地勾选"):
            self.review(**opts)
        self.assertEqual(self.review(source="local",selected=True)["read"],2)

    def test_inclusive_pair_limits_allow_roundoff_but_not_rounded_display_values(self):
        a,_,b=rows()
        a.update(resolution=.7,incidence_angle=45)
        b.update(resolution=2.1,incidence_angle=45.1)
        sid=search(self.service,self.tid,[a,b])["id"]
        self.assertEqual(self.review(search_id=sid,filters={"max_ratio":3,"max_incidence":.1})["matched"],1)
        for key,limit in [("max_ratio",2.999999),("max_incidence",.099999)]:
            self.assertEqual(self.review(search_id=sid,filters={key:limit})["matched"],0)
        for key,limit,sign in [("min_angle",10,-1),("max_angle",60,1),("max_sun",30,1)]:
            with self.subTest(key=key):
                self.assertTrue(sp._within_limit(key,math.nextafter(limit,sign*math.inf),limit))
                self.assertFalse(sp._within_limit(key,limit+sign*1e-6,limit))
                self.assertFalse(sp._within_limit(key,float("nan"),limit))
        self.assertFalse(sp._within_limit("max_days",1e-6/86400,0))

    def test_selected_pair_rejects_changed_members_before_and_during_screening(self):
        a,_,b=rows()
        page=search(self.service,self.tid,[a,b,dict(b,identifier="M101500741RE")])
        sid=page["id"]
        def set_member(idx,checked):
            self.service.searches.select(self.tid,sid,dict(ids=[page["items"][idx]["id"]],selected=checked))
        set_member(0,True)
        set_member(1,True)
        data=self.service.searches.page(self.tid,sid)
        query=dict(search_id=sid,selected=True,selection_key=data["selection_key"],expected_area_key=data["area_key"])
        self.assertEqual(self.review(**query)["matched"],1)
        with self.assertRaisesRegex(ConflictError,"研究区"):
            self.review(**{**query,"expected_area_key":"other"})
        original=sp.evaluate
        def replace_member(*args,**kwargs):
            result=original(*args,**kwargs)
            set_member(1,False)
            set_member(2,True)
            return result
        with patch.object(sp,"evaluate",replace_member),self.assertRaisesRegex(ConflictError,"勾选"):
            self.review(**query)
        with self.assertRaisesRegex(ConflictError,"勾选"):
            self.review(**query)
        self.assertEqual(self.review(search_id=sid,selected=False)["read"],3)

    def test_overlap_convergence_and_filters(self):
        result = self.review(filters={"min_coverage":100,"min_overlap":100})
        json.dumps(result,allow_nan=False)
        self.assertEqual((result["read"],result["usable"],result["matched"]),(2,2,1))
        pair = result["items"][0]
        self.assertTrue(pair["terrain_ready"])
        self.assertAlmostEqual(pair["angle"],18.23,delta=.1)
        self.assertEqual((pair["ratio"],pair["days"],pair["sun_angle"],pair["incidence_delta"]),(1.5,2,2,2))
        self.assertAlmostEqual(pair["common_m2"],353080,delta=2000)
        self.assertEqual(pair["left"]["product"],rows()[0]["identifier"])
        self.assertEqual(result["footprints"],{v["id"]:v["footprint"] for v in self.page["items"]})
        self.assertNotIn("footprint",pair["left"])
        for key,value in dict(min_angle=30,max_angle=10,max_ratio=1.2,max_days=1,max_incidence=1).items():
            self.assertFalse(self.review(filters={key:value})["items"])
        with self.assertRaises(ValidationError):
            self.review(filters={"min_angle":40,"max_angle":20})
        empty = self.review(selected=True)
        self.assertFalse(empty["items"])
        self.assertEqual(empty["footprints"],{})
        self.service.searches.select(self.tid,self.page["id"],{"ids":[pair[k]["id"] for k in ("left","right")],"selected":True})
        self.assertEqual(self.review(selected=True)["matched"],1)

    def test_missing_metadata_and_same_exposure(self):
        a,_,b = rows()
        b.pop("sub_spacecraft_latitude")
        candidates = [a,dict(a,identifier="M101500739LE"),b,dict(b,identifier="M101500742LE",pgg_search="FF"),
                      dict(b,identifier="M101500743LE",dqi_missing_spice=True)]
        page = search(self.service,self.tid,candidates)
        result = self.review(search_id=page["id"])
        self.assertEqual((result["matched"],result["usable"]),(2,3))
        self.assertNotIn("source_issues",result)
        self.assertIsNone(result["items"][0]["angle"])
        self.assertFalse(result["items"][0]["terrain_ready"])
        self.assertFalse(self.review(search_id=page["id"],filters={"min_angle":0})["items"])

    def test_two_scene_source_flags_name_the_excluded_product(self):
        a,_,b=rows()
        page=search(self.service,self.tid,[a,dict(b,dqi_missing_spice=True,status_corrupt="t")])
        result=self.review(search_id=page["id"])
        self.assertEqual((result["read"],result["usable"],result["matched"]),(2,1,0))
        self.assertEqual(result["skipped"],{"数据源标记异常":1})
        self.assertEqual(result["source_issues"],["M101500740RE 已排除，数据源提示缺少定位或姿态辅助数据、数据损坏"])
        self.assertNotIn("exclusion",result)

    def test_only_pair_explains_first_filter_without_admitting_rejected_members(self):
        passing = self.review()
        self.assertNotIn("exclusion", passing)
        for name, limit, measured in [
            ("max_days", 1, 2), ("max_ratio", 1, 1.5), ("max_incidence", 0, 2),
            ("min_angle", 30, passing["items"][0]["angle"]), ("max_angle", 5, passing["items"][0]["angle"]),
            ("max_sun", 1, 2), ("min_effective", 0, None),
        ]:
            with self.subTest(name=name):
                result = self.review(filters={name:limit})
                self.assertEqual(result["exclusion"], {"key":name, "value":measured})
                self.assertEqual((result["matched"], result["matched_scenes"], result["items"]), (0,0,[]))
                json.dumps(result, allow_nan=False)
        self.assertEqual(self.review(filters={"max_ratio":1, "min_angle":40})["exclusion"]["key"], "max_ratio")
        self.assertEqual(self.review(effective_status="known")["exclusion"], {"key":"effective_status","value":None})
        self.assertNotIn("exclusion", self.review(effective_status="unknown"))

    def test_only_pair_unknown_angle_and_observation_conflicts(self):
        a,_,b = rows()
        b.pop("sub_spacecraft_latitude")
        sid = search(self.service, self.tid, [a,b])["id"]
        result = self.review(search_id=sid, filters={"min_angle":0})
        self.assertEqual(result["exclusion"], {"key":"min_angle","value":None})
        json.dumps(result, allow_nan=False)
        sid = search(self.service, self.tid, [a,dict(b,identifier="M101500739LE")])["id"]
        self.assertEqual(self.review(search_id=sid)["exclusion"]["key"], "same_observation")
        sid = search(self.service, self.tid, [a,dict(b,start_time=a["start_time"])])["id"]
        self.assertEqual(self.review(search_id=sid)["exclusion"]["key"], "same_observation")
        sid = search(self.service, self.tid, [a,b,dict(a,identifier="M101500739LE")])["id"]
        self.assertNotIn("exclusion", self.review(search_id=sid, filters={"min_angle":60}))

    def test_batch_rejections_count_first_failure_only(self):
        a,_,b=rows()
        candidates=[a,b,dict(a,identifier="M101500741RE",resolution=3,start_time="2020-01-05"),
                    dict(b,identifier="M101500742RE",resolution=6,start_time="2020-01-07")]
        sid=search(self.service,self.tid,candidates)["id"]
        result=self.review(search_id=sid,filters={"max_ratio":1.8,"min_angle":60})
        self.assertEqual(result["matched"],0)
        self.assertEqual(result["exclusions"],[dict(key="max_ratio",count=5,missing=0),
                                               dict(key="min_angle",count=1,missing=0)])
        self.assertNotIn("exclusion",result)
        json.dumps(result,allow_nan=False)
        passed=self.review(search_id=sid,filters={"max_ratio":1.8})
        self.assertEqual(passed["matched"],1)
        self.assertEqual(passed["exclusions"],result["exclusions"][:1])
        self.assertNotIn("exclusions",self.review(search_id=sid))

    def test_batch_unknown_fields_and_effective_status_are_distinct(self):
        a,_,b=rows()
        c=dict(b,identifier="M101500741RE",start_time="2020-01-04")
        c.pop("sub_spacecraft_latitude")
        sid=search(self.service,self.tid,[a,b,c])["id"]
        result=self.review(search_id=sid,filters={"min_angle":0,"min_effective":0})
        self.assertEqual(result["exclusions"],[dict(key="min_angle",count=2,missing=2),
                                               dict(key="min_effective",count=1,missing=1)])
        result=self.review(search_id=sid,effective_status="known")
        self.assertEqual(result["exclusions"],[dict(key="effective_status",count=3,missing=3)])
        self.assertEqual(result["verification_count"],3)
        self.assertEqual(self.review(search_id=sid,effective_status="unknown")["matched"],3)
        # The smart solver keeps its own rules for unverified candidates.
        streamed=sp.evaluate(self.service,self.tid,dict(self.query,search_id=sid,filters={"min_angle":0}),
                             visitor=lambda *args:None)
        self.assertNotIn("exclusions",streamed)
        self.assertEqual(streamed["matched"],1)

    def test_batch_disjoint_and_same_exposure_account_for_all_combinations(self):
        from shapely.geometry import box
        a,_,b=rows()
        a["pgg_search"]=box(-.02,-.02,-.002,.02).wkb_hex
        b["pgg_search"]=box(.002,-.02,.02,.02).wkb_hex
        c=dict(a,identifier="M101500739LE")
        sid=search(self.service,self.tid,[a,b,c])["id"]
        result=self.review(search_id=sid)
        self.assertEqual(result["matched"],0)
        self.assertEqual(result["exclusions"],[dict(key="no_common_area",count=2,missing=0),
                                               dict(key="same_observation",count=1,missing=0)])

    def test_batch_observation_reasons_are_independent_of_footprint_intersection(self):
        from collections import Counter
        from itertools import combinations
        from shapely.geometry import box
        a,_,b=rows()
        a["pgg_search"]=box(-.02,-.02,-.002,.02).wkb_hex
        b["pgg_search"]=box(.002,-.02,.02,.02).wkb_hex
        c=dict(b,identifier="M101500739LE",start_time=a["start_time"])
        d=dict(a,identifier="M101500744RE")
        batch=[a,b,c,d]
        result=self.review(search_id=search(self.service,self.tid,batch)["id"])
        expected=Counter()
        for pair in combinations(batch,2):
            one=self.review(search_id=search(self.service,self.tid,list(pair))["id"])
            if "exclusion" in one:
                expected[one["exclusion"]["key"]]+=1
        self.assertEqual({r["key"]:r["count"] for r in result["exclusions"]},dict(expected))
        self.assertEqual(result["matched"]+sum(expected.values()),6)
        self.assertEqual(sp._pair_counts(["A","A","B"],["x","y","y"],[float("nan")]*3),
                         Counter(different_sensors=2,no_common_area=1))

    def test_only_pair_spatial_exclusions(self):
        from shapely.geometry import box
        a,_,b = rows()
        a["pgg_search"] = box(-.02,-.02,.002,.02).wkb_hex
        b["pgg_search"] = box(-.002,-.02,.02,.02).wkb_hex
        sid = search(self.service, self.tid, [a,b])["id"]
        for name in ("min_coverage","min_overlap"):
            result = self.review(search_id=sid, filters={name:95})
            self.assertEqual(result["exclusion"]["key"], name)
            self.assertLess(result["exclusion"]["value"], 95)
        b["pgg_search"] = box(.003,-.02,.02,.02).wkb_hex
        sid = search(self.service, self.tid, [a,b])["id"]
        self.assertEqual(self.review(search_id=sid)["exclusion"]["key"], "no_common_area")

    def test_local_supplement_and_changed_input(self):
        add_local(self.service,self.tid,self.root,False)
        local = dict(source="local",search_id=None)
        self.assertEqual(self.review(**local)["skipped"],{"缺少足迹":2})
        result = self.review(source="local")
        self.assertEqual(result["supplemented"],2)
        self.assertEqual(set(result["footprints"]),{v["id"] for v in self.service.catalog.list(self.tid)})
        for side, item in zip(("left","right"), self.page["items"]):
            self.assertEqual(result["footprints"][result["items"][0][side]["id"]],item["footprint"])
        (self.root/"M101500740RE.IMG").write_bytes(b"changed")
        self.assertFalse(self.review(source="local")["items"])

    def test_processing_inputs_do_not_expand_or_write_catalog_selection(self):
        add_local(self.service,self.tid,self.root)
        catalog=self.service.catalog
        pair=[v["id"] for v in catalog.list(self.tid)][::-1]
        # 其余文件只作目录记录，不参与影像分析。勾选项与本次输入刻意不交。
        for i in range(18):
            path=self.root/f"M1089000{i:02d}RE.IMG"
            path.write_bytes(b"fixture")
            catalog.import_path(self.tid,str(path))
        marked=[v["id"] for v in catalog.list(self.tid) if v["id"] not in pair][:5]
        catalog.select(self.tid,marked)
        def local(**kwargs):
            return self.review(source="local",search_id=None,**kwargs)
        self.assertEqual(local()["read"],20)
        self.assertEqual(local(selected=True)["read"],5)
        self.assertEqual(local(input_ids=[])["read"],0)
        self.assertEqual(local(input_ids=pair[:1])["read"],1)
        result=local(input_ids=pair+pair)
        self.assertEqual((result["read"],result["matched"],result["input_ids"]),(2,1,pair))
        self.assertEqual(set(result["footprints"]),set(pair))
        with self.assertRaises(ConflictError):
            self.service.pairs.mark(self.tid,dict(token=result["selection_token"],selected=True))
        self.assertEqual({v["id"] for v in catalog.list(self.tid) if v["selected"]},set(marked))
        for args in (dict(input_ids=pair,selected=True),dict(input_ids="all"),dict(input_ids=[1]),
                     dict(input_ids=pair+["unknown"]),dict(input_ids=None)):
            with self.assertRaises(ValidationError):
                local(**args)
        with self.assertRaises(ValidationError):
            self.review(input_ids=pair)
        other=self.service.store.create_task({"name":"另一任务"})["id"]
        with self.assertRaises(ValidationError):
            self.service.pairs.run(other,dict(source="local",input_ids=pair))

    def test_local_metadata_alone_and_stop(self):
        add_local(self.service,self.tid,self.root)
        result = self.review(source="local",search_id=None)
        self.assertTrue(result["items"][0]["terrain_ready"])
        pairs = self.service.pairs
        def long_run(service, task, body, progress):
            current = pairs.status(task)
            self.assertTrue(current["running"])
            self.assertFalse(pairs.status("other")["running"])
            with self.assertRaises(ConflictError):
                pairs.stop(task,{"id":"old"})
            pairs.stop(task,current)
            progress(stage="compute")
        with patch.object(sp,"evaluate",long_run),self.assertRaisesRegex(ValidationError,"已停止"):
            self.review()
        self.assertFalse(pairs.status(self.tid)["running"])

    def test_local_map_supplements_selected_same_scene_only_without_modifying_catalog(self):
        from shapely.geometry import box
        catalog = self.service.catalog
        for name in ("M101500739RC.IMG","M101500739LE.IMG","M101500739RE_copy.IMG",
                     "M101500740RE.IMG","M101500739RE.tif","M101500739RE.cub"):
            path = self.root/name
            path.write_bytes(b"fixture")
            if name=="M101500740RE.IMG":
                Path(str(path)+".meta.json").write_text(json.dumps({"observed_at":"2024-01-01T00:00:00Z"}))
            if name.endswith(".cub"):
                Path(str(path)+".meta.json").write_text(json.dumps({"instrument":"ShadowCam"}))
            catalog.import_path(self.tid,str(path))
        self.assertEqual(catalog.footprints(self.tid),[])
        catalog.select_all(self.tid,True)
        match, = catalog.footprints(self.tid)
        self.assertEqual(match["metadata"],dict(product_id="M101500739RC",footprint_source="search",
            search_id=self.page["id"],footprint=self.page["items"][0]["footprint"]))
        self.assertNotIn("footprint",catalog.detail(self.tid,match["id"])["metadata"])
        new = search(self.service,self.tid,[dict(rows()[0],pgg_search=box(-1,-1,1,1).wkb_hex)])
        self.assertEqual(catalog.footprints(self.tid)[0]["metadata"]["search_id"],new["id"])
        self.assertEqual(catalog.footprints(self.tid,self.page["id"]),[match])
        other = self.service.store.create_task({"name":"任务隔离"})["id"]
        path = self.root/"M101500739RC.IMG"
        catalog.import_path(other,str(path))
        catalog.select_all(other,True)
        self.assertEqual(catalog.footprints(other,self.page["id"]),[])
        path.write_bytes(b"changed input")
        self.assertEqual(catalog.footprints(self.tid),[])

    def test_local_footprints_take_precedence(self):
        add_local(self.service,self.tid,self.root)
        self.service.catalog.select_all(self.tid,True)
        local = self.service.catalog.footprints(self.tid)
        self.assertEqual([r["metadata"]["footprint_source"] for r in local],["local","local"])

    def test_same_scene_prefers_valid_geometry_before_file_order(self):
        add_local(self.service,self.tid,self.root)
        path = self.root/"M101500739RC.IMG"
        path.write_bytes(b"CDR")
        meta = json.loads((self.root/"M101500739RE.IMG.meta.json").read_text())
        meta.pop("spacecraft_altitude_m")
        meta["product_id"]=path.stem
        Path(str(path)+".meta.json").write_text(json.dumps(meta))
        self.service.catalog.import_path(self.tid,str(path))
        result = self.review(source="local",search_id=None,filters={"min_angle":1})
        self.assertEqual(result["skipped"]["同景重复产品"],1)
        self.assertEqual(result["items"][0]["left"]["product"],"M101500739RE")

    def test_dateline_split_and_antipodal_rejection(self):
        from shapely.geometry import box, mapping, MultiPolygon, Polygon
        from pyproj import Transformer
        split=mapping(MultiPolygon([box(179.98,-.01,180,.01),box(-180,-.01,-179.98,.01)]))
        ring=mapping(Polygon([(179.98,-.01),(-179.98,-.01),(-179.98,.01),(179.98,.01)]))
        def projection(lon,kind):
            return Transformer.from_crs(sp.GEO,f"+proj={kind} +lat_0=0 +lon_0={lon} +R={sp.RADIUS}",always_xy=True)
        with self.assertRaises(ValueError):
            sp.projected(ring,projection(0,"eqc"),[0,0])
        for kind,center in [("laea",None),("eqc",[180,0])]:
            forward=projection(180,kind)
            self.assertAlmostEqual(sp.projected(split,forward,center).area,
                                   sp.projected(ring,forward,center).area,delta=.1)

    def test_dateline_pair_and_selection_preserve_original_outline(self):
        from shapely.geometry import Polygon, mapping
        ring = Polygon([(179.98,-.01),(-179.98,-.01),(-179.98,.01),(179.98,.01)])
        tid = self.service.store.create_task({"name":"跨缝"})["id"]
        candidates = [dict(raw,pgg_search=ring.wkb_hex) for raw in rows()]
        current = search(self.service,tid,candidates)
        self.assertEqual(current["items"][0]["footprint_audit"]["status"], "recovered")
        self.assertEqual(current["items"][0]["footprint"], json.loads(json.dumps(mapping(ring))))
        # 旧快照没有自动核验。仍须能从 WKB 恢复并用于立体预览。
        with patch("planetary_workbench.footprint_audit.Audit.apply", side_effect=lambda groups: groups):
            page = search(self.service,tid,candidates)
        self.assertIsNone(page["items"][0]["footprint"])
        result = self.service.pairs.run(tid,dict(source="online",search_id=page["id"]))
        ids = [row["id"] for row in page["items"]]
        self.assertEqual(result["footprints"],dict.fromkeys(ids,mapping(ring)))
        self.service.searches.select(tid,page["id"],dict(ids=ids,selected=True))
        chosen = self.service.searches.selection(tid,page["id"])
        self.assertEqual({v["id"]:v["footprint"] for v in chosen["items"]},result["footprints"])

    def test_only_return_unique_outlines_for_displayed_pairs(self):
        candidates = [dict(rows()[0], identifier=f"M101500{i:03d}RE", start_time=f"2020-01-{i:02d}",
                           resolution=100 if i==17 else 1) for i in range(1,18)]
        page = search(self.service,self.tid,candidates)
        result = self.review(search_id=page["id"])
        self.assertEqual((result["matched"],len(result["items"])),(136,100))
        filtered=self.review(search_id=page["id"],filters={"max_ratio":2})
        self.assertEqual((filtered["matched"],len(filtered["items"])),(120,100))
        self.assertEqual(filtered["exclusions"],[dict(key="max_ratio",count=16,missing=0)])
        ids = {p[side]["id"] for p in result["items"] for side in ("left","right")}
        self.assertEqual(set(result["footprints"]),ids)
        self.assertNotIn(page["items"][-1]["id"],ids)

    def test_scoring_in_chunks_retains_full_count(self):
        import numpy as np
        import shapely as sh
        from shapely.geometry import box
        clips=np.array([box(0,0,1,1)]*1026)
        chunks=sp._candidates(np,sh.STRtree(clips),clips,np.ones(len(clips)),np.arange(len(clips)),
                              np.arange(len(clips)),{"matched":0},lambda **kw: None)
        self.assertEqual([len(next(chunks)[2]) for _ in range(3)],[512,512,1])
