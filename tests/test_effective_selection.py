"""有效成像、智能组合及本地优先的离线验收，使用独立临时任务和极小标签样例。"""
from datetime import datetime,timedelta
from pathlib import Path
import io
import json
import tempfile
import time
import unittest
from unittest.mock import patch

from planetary_workbench import effective_coverage as ec, online_search, download_manifest as archive
from planetary_workbench import stereo_pairs as pairs, coverage_grid as cg
from planetary_workbench.coverage_cog import Ranges
from planetary_workbench.domain import validate_region, ValidationError,ConflictError
from planetary_workbench.selection_solver import Candidate, solve
from planetary_workbench.selection_precision import expected_height_error
from planetary_workbench.selection_bridges import topology, compact_anchors
from planetary_workbench.selection_apply import saved
from planetary_workbench.service import WorkbenchService
from test_production_rasters import REGION, PREFIX, run_gdal
from test_production import nac
from test_online_search import FIXTURE
from test_stereo_pairs import rows, search
from test_shapefiles import AVAILABLE


def examples(count=2):
    sample=rows()[0]
    for i in range(count):
        t=datetime.fromisoformat("2010-01-01T23:16:45.646")+timedelta(days=i)
        yield dict(sample,identifier=f"M{117027072+i}RE",start_time=t.isoformat()+"Z",
                   sub_spacecraft_longitude=(.6 if i%2 else -.6),line_samples=256,image_lines=128,
                   sample_bits=8,url="/mds/lroc_published/"+str(700+i))


def catalog(row):
    source=row["source_url"]
    html=(Path(__file__).parent/"fixtures/file_links_lroc.html").read_text().replace("M117027072R",row["product_id"][:-1])
    return dict(source_url=source,page_sha256="0"*64,discovered_at="2026-01-01",files=archive.parse_files(html,source,row))


class RangeTests(unittest.TestCase):
    def test_ignore_range_and_bad_header_read_no_body(self):
        product=dict(instrument="ShadowCam",product_id="M013049982SE")
        url="https://pds.shadowcam.im-ldi.com/observation/2023/003/M013049982S/M013049982S_map_raw.tif"
        for code,response in ((200,"bytes 10-19/100"),(206,"bytes 9-19/100")):
            stream=io.BytesIO(b"x"*100)
            stream.status=code
            stream.headers={"Content-Range":response,"ETag":"good"}
            with patch.object(archive,"request",return_value=stream),patch.object(stream,"read",side_effect=AssertionError),self.assertRaises(ValidationError):
                Ranges(product,url).read(10,10)
            self.assertTrue(stream.closed)

    def test_graph_single_bridge_and_substitute(self):
        report=topology("ABCDE",["AB","BC","CD","CE","DE"])
        self.assertEqual(report["articulations"],["B","C"])
        self.assertEqual(len(report["weak_edges"]),2)
        target,extension=compact_anchors([["A","B"],["D","E"]],{"A":1200,"B":1100,"E":1500})
        self.assertEqual((target,extension),(["B","E"],1500))
        self.assertEqual(topology("ABCD",["AB","AC","BD","CD"])["articulations"],[])


@unittest.skipUnless(AVAILABLE,"需要 NumPy 和投影依赖")
class MaskTests(unittest.TestCase):
    def test_selected_analysis_rejects_same_count_replacement_before_read(self):
        first, second = [i["id"] for i in self.page["items"]]
        def mark(key, checked):
            self.svc.searches.select(self.tid, self.sid, dict(ids=[key], selected=checked))
        mark(first, True)
        reviewed = self._page()
        mark(first, False)
        mark(second, True)
        self.assertEqual(reviewed["selected_count"], self._page()["selected_count"])
        with patch.object(ec, "analyze", side_effect=AssertionError("旧范围不应读取影像")) as analyze:
            for scope in ("selected", "retry_selected"):
                with self.assertRaisesRegex(ConflictError, "勾选范围已变化"):
                    self.svc.effective.request(self.tid, self.sid, dict(
                        scope=scope, expected_area_key=reviewed["area_key"],
                        expected_selection_key=reviewed["selection_key"]))
            analyze.assert_not_called()
        self.assertFalse(self.svc.effective.status(self.tid, self.sid)["running"])

    def test_changed_task_area_rejected_before_reading_old_preview(self):
        page = self.svc.searches.page(self.tid, self.sid)
        task = self.svc.store.get_task(self.tid)
        self.svc.store.update_task(self.tid, {"revision": task["revision"], "task": {"name": task["name"]},
                                               "region": None})
        self.assertNotEqual(page["area_key"], self.svc.searches.page(self.tid, self.sid)["area_key"])
        with self.assertRaisesRegex(ConflictError, "研究区已变化"):
            self.svc.effective.request(self.tid, self.sid, dict(scope="all", expected_area_key=page["area_key"]))
        self.assertFalse(self.svc.effective.status(self.tid, self.sid)["running"])

    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.svc=WorkbenchService(self.root/"state")
        self.addCleanup(self.svc.downloads.close)
        self.tid=self.svc.store.create_task({"name":"有效选片"})["id"]
        self.svc.store.update_task(self.tid,{"revision":1,"task":{"name":"有效选片"},"region":REGION})
        self.page=search(self.svc,self.tid,list(examples()))
        self.sid=self.page["id"]
        self.grid=cg.Grid(self.svc.store.get_task(self.tid)["region"])
        self.whole=self.grid.inside
        self.half=self.whole & ((1<<(self.grid.w*self.grid.h//2))-1)
        self.a,self.b=(ec.scene_id(i["id"]) for i in self.page["items"])

    def mask(self,scene,bits):
        ec.save(self.svc.searches,self.tid,self.grid,scene,dict(status="estimated",source="测试",sample_m=1),
                bits,None,dict(texture=bits,signal=bits))

    def _page(self,**kwargs):
        return self.svc.searches.page(self.tid,self.sid,**kwargs)

    def local(self,index=0,task=None,damage=False):
        name=list(examples(index+1))[index]["identifier"]
        file=nac(self.root/(name+".IMG"),product=name)
        data=file.read_bytes()
        if index:
            data=data.replace(b"2010-01-01",f"2010-01-{index+1:02d}".encode())
        if damage:
            data=data[:-1]+b"x"
        file.write_bytes(data)
        self.svc.catalog.import_path(task or self.tid,str(file))
        return file

    def recommend(self,**kwargs):
        result=self.svc.smart.run(self.tid,self.sid,kwargs)
        json.dumps(result,allow_nan=False)
        return result

    def apply(self,result):
        return self.svc.smart.apply(self.tid,self.sid,{"token":result["token"],"strategy":"local"})

    def test_source_flag_names_bad_scene_only_for_a_small_candidate_set(self):
        a,b,c=examples(3)
        bad=dict(b,dqi_missing_data=True)
        self.mask(self.a,self.whole)
        def recommend(rows):
            sid=search(self.svc,self.tid,rows)["id"]
            return self.svc.smart.run(self.tid,sid,dict(mode="stereo",mask="texture"))
        result=recommend([a,bad])
        self.assertEqual(result["records"],1)
        self.assertEqual(result["source_issues"],["M117027073RE 已排除，数据源提示影像数据缺失"])
        self.assertNotIn("source_issues",recommend([a,bad,c]))
        with self.assertRaisesRegex(ValidationError,"M117027073RE.*补选"):
            recommend([bad,dict(a,status_corrupt="t")])

    def test_partition_union_restricts_singles_pairs_and_recovery(self):
        from planetary_workbench import partitions, effective_partitions as ep
        ids=["R1C1","R2C2"]
        scope=dict(grid_key=self.grid.key,tile_ids=ids,options={"mode":"grid"})
        _,bits=ep.target_for(ep.plan_grid(self.grid,partitions.validate(scope["options"])),ids)
        self.mask(self.a,bits)
        self.mask(self.b,self.whole^bits)
        full=self.recommend()
        self.assertEqual(full["plans"][0]["count"],2)
        cropped=self.recommend(partition_scope=scope,min_effective=99.)
        self.assertEqual(cropped["grid"]["cells"],bits.bit_count())
        self.assertEqual(cropped["plans"][0]["coverage"],100.)
        self.assertEqual([s["scene"] for s in cropped["plans"][0]["items"]],[self.a])
        self.mask(self.b,bits)
        opts=dict(mode="stereo",filters={"min_effective":99})
        self.assertEqual(self.recommend(**opts)["eligible"],0)
        pair=self.recommend(partition_scope=scope,**opts)
        self.assertFalse(pair["geometry_reused"])
        self.assertEqual(pair["eligible"],1)
        self.assertEqual(pair["plans"][0]["coverage"],100.)
        with patch.object(archive,"discover",side_effect=catalog):
            plan=self.apply(pair)
        self.assertEqual(saved(self.svc,self.tid)["options"]["partition_scope"]["tile_ids"],ids)
        self.assertEqual(plan["snapshot"]["grid"]["cells"],bits.bit_count())
        for bad in [dict(scope,tile_ids=[]),dict(scope,tile_ids=["R9C1"]),dict(scope,grid_key="0"*64)]:
            with self.assertRaises(ValidationError):
                self.recommend(partition_scope=bad)

    def test_checked_tiles_allow_partial_mask_but_not_unseen_cells(self):
        import numpy as np
        import zlib
        from planetary_workbench import partitions, effective_partitions as ep
        ids=["R1C1"]
        scope=dict(grid_key=self.grid.key,tile_ids=ids,options={"mode":"grid"})
        _,bits=ep.target_for(ep.plan_grid(self.grid,partitions.validate(scope["options"])),ids)
        values=np.random.default_rng(42).standard_normal(bits.bit_count()).astype("<f4")
        planes=dict(examined=bits,samples=zlib.compress(values.tobytes()))
        ec.save(self.svc.searches,self.tid,self.grid,self.a,dict(status="partial"),bits,None,planes)
        self.assertEqual(self.recommend()["eligible"],0)
        self.assertEqual(self.recommend(partition_scope=scope)["plans"][0]["coverage"],100.)
        self.assertEqual(self.recommend(partition_scope=dict(scope,tile_ids=["R1C1","R2C1"]))["eligible"],0)
        self.recommend(partition_scope=scope,mask="texture")
        self.assertEqual(self.recommend()["eligible"],0)
        dry=self.recommend(partition_scope=scope)
        _,_,_,frozen=self.svc.smart.verification(self.tid,self.sid,dry["token"],self.grid.key,[],2,include_scope=True)
        self.assertEqual(frozen["tile_ids"],ids)

    def test_split_smart_receipts_and_reopen_each_part(self):
        from planetary_workbench import selection_apply as sa
        self.assertFalse(any(item.get("has_smart_plan") for item in self.svc.searches.history(self.tid)))
        self.mask(self.a,self.whole)
        self.mask(self.b,self.whole)
        with patch.object(sa,"MAX_FILES",1),patch.object(archive,"discover",side_effect=catalog):
            plan=self.apply(self.recommend(mode="stereo"))
        self.assertEqual((len(plan["manifest_ids"]),len(plan["groups"])),(2,1))
        self.assertEqual([item["id"] for item in self.svc.searches.history(self.tid)
                          if item.get("has_smart_plan")], [self.sid])
        self.assertEqual(self.svc.downloads.cart(self.tid,self.sid)["file_count"],0)
        history=self.svc.downloads.history(self.tid,self.sid)
        self.assertEqual({r["part"] for r in history},{1,2})
        for r in history:
            self.assertEqual(r["plan"]["manifest_id"],r["id"])
            snap=saved(self.svc,self.tid,manifest_id=r["id"])
            self.assertEqual(snap["manifest_ids"],plan["manifest_ids"])
        files=[self.svc.downloads.get(self.tid,self.sid,r["id"])["files"][0]["id"] for r in history]
        self.assertEqual(len(set(files)),2)

    def test_retry_only_unresolved_scene_and_preserve_first_manifest(self):
        from planetary_workbench import selection_apply as sa
        self.mask(self.a,self.whole)
        self.mask(self.b,self.whole)
        def first(row):
            if ec.scene_id(row["id"])==self.a:
                raise ValidationError("未列所需产品")
            return catalog(row)
        with patch.object(archive,"discover",side_effect=first):
            result=self.recommend(mode="stereo")
            plan=self.svc.smart.apply(self.tid,self.sid,dict(token=result["token"],strategy="local",isolate=True))
        self.assertEqual([e["scene"] for e in plan["manifest_errors"]],[self.a])
        self.assertEqual(plan["manifest_files"],1)
        self.assertCountEqual(plan["pending"],[self.a,self.b])
        with patch.object(archive,"discover",side_effect=catalog) as discover:
            updates=self.svc.smart.apply(self.tid,self.sid,dict(token="retry",retry=plan["version"]))
            self.assertEqual(discover.call_count,1)
            self.assertEqual(ec.scene_id(discover.call_args.args[0]["id"]),self.a)
            with self.assertRaises(ConflictError):
                sa.retry_manifests(self.svc,self.tid,self.sid,plan["version"])
        self.assertEqual(updates["manifest_files"],2)
        self.assertEqual(updates["manifest_id"],plan["manifest_id"])
        self.assertEqual(updates["manifest_errors"],[])
        self.assertEqual(len(saved(self.svc,self.tid,version=1)["manifest_ids"]),1)
        self.assertEqual({r["plan"]["version"] for r in self.svc.downloads.history(self.tid,self.sid)},{2})

    def test_edr_index_allows_cdr_budget_selection_and_manifest(self):
        self.mask(self.a,self.whole)
        result=self.recommend(q=self.a+"C",variant="calibrated",budget=256*128*2)
        choice=result["plans"][0]
        self.assertEqual((choice["downloads"],choice["bytes"]),(1,256*128*2))
        with patch.object(archive,"discover",side_effect=catalog):
            plan=self.apply(result)
        manifest=self.svc.downloads.get(self.tid,self.sid,plan["manifest_id"])
        file,=manifest["files"]
        self.assertEqual(file["filename"],self.a+"C.IMG")
        self.assertEqual(file["role"],"calibrated")

    def test_pair_map_requires_evidence_and_current_result(self):
        query=dict(source="online",search_id=self.sid)
        result=self.svc.pairs.run(self.tid,query)
        body=dict(token=result["selection_token"],indices=[0],mask="texture")
        def preview():
            return self.svc.pairs.coverage(self.tid,body)
        self.assertEqual(preview()["areas"]["unknown"],100)
        self.mask(self.a,self.half)
        self.assertEqual(preview()["areas"]["unknown"],self.grid.percent(self.half))
        self.mask(self.b,self.whole)
        ready=preview()
        self.assertEqual(ready["areas"]["dem"],self.grid.percent(self.half))
        self.assertEqual(ready["areas"]["unknown"],0)
        self.assertFalse(ready["pending"])
        self.assertIn("gap",ready["layers"])
        self.assertFalse(self._page()["selected_count"])
        self.svc.pairs.run(self.tid,query)
        with self.assertRaises(ConflictError):
            preview()

    def test_union_of_explicit_pairs_and_smart_map(self):
        page=search(self.svc,self.tid,list(examples(4)))
        scenes=[ec.scene_id(i["id"]) for i in page["items"]]
        # 两对都覆盖上半区，另两景虽覆盖全区，未选择它们之间的像对。
        for scene,bits in zip(scenes,[self.whole,self.half,self.half,self.whole]):
            self.mask(scene,bits)
        result=self.svc.pairs.run(self.tid,dict(source="online",search_id=page["id"]))
        keys=[{scenes[0],scenes[1]},{scenes[2],scenes[3]}]
        indices=[i for i,p in enumerate(result["items"]) if {p["left"]["scene"],p["right"]["scene"]} in keys]
        self.assertEqual(len(indices),2)
        body=dict(token=result["selection_token"],indices=indices,mask="mask")
        out=self.svc.pairs.coverage(self.tid,body)
        self.assertEqual(out["areas"]["dem"],self.grid.percent(self.half))
        self.assertEqual(out["areas"]["redundant"],out["areas"]["dem"])
        self.assertEqual(out["contributions"][1]["gain"],0)
        with self.assertRaises(ValidationError):
            self.svc.pairs.coverage(self.tid,dict(body,indices=[0,0]))
        key="+".join(scenes[:2])
        smart=self.svc.smart.run(self.tid,page["id"],dict(mode="stereo",locked=[key],mask="texture"))
        self.assertEqual(smart["plans"][0]["coverage"],100)
        layers=self.svc.smart.pair_map(self.tid,page["id"],dict(token=smart["token"],key=key))
        import base64,io
        from PIL import Image
        for name,bits in [("dem",self.half),("gap",self.whole ^ self.half)]:
            alpha=Image.open(io.BytesIO(base64.b64decode(layers[name]))).getchannel("A")
            self.assertEqual(alpha.width*alpha.height-alpha.histogram()[0],bits.bit_count())

    def test_manual_target_roundtrip_and_legacy_default(self):
        self.mask(self.a,self.whole)
        self.mask(self.b,self.half)
        pairs=self.svc.pairs.run(self.tid,dict(source="online",search_id=self.sid))
        request=dict(token=pairs["selection_token"],indices=[0],mask="texture")
        coverage=self.svc.pairs.coverage(self.tid,request)["areas"]["dem"]
        self.assertTrue(0<coverage<100)
        legacy=self.recommend(combination=request,variant="raw")
        self.assertEqual(legacy["options"]["target"],100)
        self.assertFalse(legacy["plans"][0]["satisfied"])
        for value in (None,True,"50",0,-1,101,float("nan")):
            with self.subTest(target=value),self.assertRaises(ValidationError):
                self.recommend(combination=request,variant="raw",target=value)
        for target,met in ((coverage+.001,False),(coverage,True),(coverage-.001,True)):
            proposal=self.recommend(combination=request,variant="raw",target=target)
            self.assertEqual(proposal["plans"][0]["satisfied"],met)
        with patch.object(archive,"discover",side_effect=catalog):
            applied=self.svc.smart.apply(self.tid,self.sid,dict(token=proposal["token"],strategy="manual"))
        for plan in (applied,saved(self.svc,self.tid),saved(self.svc,self.tid,version=applied["version"])):
            self.assertEqual(plan["options"]["target"],target)
            self.assertTrue(plan["satisfied"])
        rerun=self.recommend(**applied["options"])
        self.assertTrue(rerun["plans"][0]["satisfied"])
        self.assertEqual(len(rerun["plans"][0]["groups"]),1)

    def test_manual_pair_plan_keeps_order_reuses_local_and_isolates_cart(self):
        page=search(self.svc,self.tid,list(examples(4)))
        self.sid=page["id"]
        scenes=[ec.scene_id(i["id"]) for i in page["items"]]
        self.local(0)
        for s in scenes[:3]:
            self.mask(s,self.whole)
        result=self.svc.pairs.run(self.tid,dict(source="online",search_id=self.sid))
        indices=[i for i,p in enumerate(result["items"]) if scenes[0] in (p["left"]["scene"],p["right"]["scene"])
                 and scenes[3] not in (p["left"]["scene"],p["right"]["scene"])][::-1]
        self.assertEqual(len(indices),2)
        request=dict(token=result["selection_token"],indices=indices,mask="texture")
        with self.assertRaises(ValidationError):
            self.recommend(combination=dict(request,indices=[indices[0]]*2),variant="raw")
        with patch.object(archive,"discover",side_effect=catalog) as discover:
            for n in (0,1):
                if n:
                    self.svc.searches.select(self.tid,self.sid,{"ids":[page["items"][-1]["id"]],"selected":True})
                    preview=self.svc.downloads.batch_preview(self.tid,self.sid)
                    self.svc.downloads.batch(self.tid,self.sid,dict(variant="raw",include_labels=True,
                        offset=0,count=1,expected_revision=0,selection_sha256=preview["selection_sha256"]))
                before=self.svc.downloads.cart(self.tid,self.sid)
                self.assertEqual(before["file_count"],n)
                discover.reset_mock()
                proposal=self.recommend(combination=request,variant="raw")
                plan=self.svc.smart.apply(self.tid,self.sid,dict(token=proposal["token"],strategy="manual"))
                self.assertEqual(plan["groups"],saved(self.svc,self.tid)["groups"])
                self.assertEqual([g["scenes"] for g in plan["groups"]],
                                 [[result["items"][i][side]["scene"] for side in ("left","right")] for i in indices])
                self.assertEqual(len(plan["input_ids"]),1)
                self.assertEqual(len(plan["items"]),3)
                self.assertEqual(self._page()["selected_count"],n)
                self.assertEqual(before,self.svc.downloads.cart(self.tid,self.sid))
                manifest=self.svc.downloads.get(self.tid,self.sid,plan["manifest_id"])
                self.assertTrue(manifest["manual_pairs"])
                self.assertEqual(sorted(f["filename"] for f in manifest["files"]),sorted(s+"E.IMG" for s in scenes[1:3]))
                self.assertEqual(discover.call_count,2)
            discover.reset_mock()
            self.local(1)
            self.local(2)
            proposal=self.recommend(combination=request,variant="raw")
            plan=self.svc.smart.apply(self.tid,self.sid,dict(token=proposal["token"],strategy="manual"))
            self.assertFalse(plan["manifest_id"])
            self.assertEqual(len(plan["input_ids"]),3)
            discover.assert_not_called()

    def test_disjoint_masks_geometrically_overlapping(self):
        query=dict(source="online",search_id=self.sid)
        self.mask(self.a,self.half)
        self.assertIsNone(self.svc.pairs.run(self.tid,query)["items"][0]["effective"].get("coverage"))
        self.mask(self.b,self.whole ^ self.half)
        pair=self.svc.pairs.run(self.tid,query)["items"][0]
        self.assertGreater(pair["coverage"],90)
        self.assertEqual(pair["effective"]["coverage"],0)
        self.assertEqual(self.svc.pairs.run(self.tid,dict(query,filters={"min_effective":.01}))["matched"],0)
        self.assertEqual(self.recommend(mode="stereo")["plans"][0]["count"],0)
        self.assertEqual(self.recommend()["plans"][0]["coverage"],100)
        result=self.svc.effective.view(self.tid,self.sid,{"ids":[i["id"] for i in self.page["items"]]})
        self.assertEqual(result["common"],0)
        self.assertIn("common",result["layers"])

    def test_filter_before_paging_and_pair_limit(self):
        page=search(self.svc,self.tid,list(examples(65)))
        self.sid=page["id"]
        for index,row in enumerate(examples(65)):
            self.mask(pairs.identity(row["identifier"]),self.whole if index>=63 else 0)
        self.assertEqual(self._page(min_effective=1)["matched"],2)
        self.assertEqual(self._page(order="effective_desc")["items"][0]["product_id"],"M117027135RE")
        query=dict(source="online",search_id=self.sid)
        self.assertGreater(self.svc.pairs.run(self.tid,query)["matched"],100)
        self.assertEqual(self.svc.pairs.run(self.tid,dict(query,order="effective_desc"))["items"][0]["effective"]["coverage"],100)
        self.assertEqual(self.svc.pairs.run(self.tid,dict(query,filters={"min_effective":1}))["matched"],1)
        result=self.recommend(mode="stereo")
        self.assertEqual(result["plans"][0]["groups"][0]["scenes"],["M117027135R","M117027136R"])

    def test_zero_unknown_cache_and_region_change(self):
        self.mask(self.a,0)
        self.assertEqual(self._page(min_effective=0)["matched"],1)
        self.assertEqual(self._page(effective_status="unknown")["matched"],1)
        self.assertEqual(self._page(effective_status="zero")["matched"],1)
        for order in ("effective_asc","effective_desc"):
            self.assertEqual(self._page(order=order)["items"][0]["effective"]["coverage"],0)
        self.svc.store.update_task(self.tid,{"revision":2,"task":{"name":"切换"},"region":dict(REGION,holes=[])})
        self.assertEqual(self._page(effective_status="pending")["matched"],2)

    def test_two_sources_are_indexed_and_analysis_reused(self):
        response=[{"dataset":"luna_lroc_pds_nac_edrcdr","data":list(examples()),"total_count":2}]
        with patch.object(online_search,"fetch",side_effect=[(FIXTURE,"test"),(response,"test")]):
            page=self.svc.searches.search(self.tid,{"source":"combined","rim_m":1250})
        self.sid=page["id"]
        self.assertEqual(set(i["instrument"] for i in page["items"]),{"LROC NAC","ShadowCam"})
        self.assertEqual(self.svc.searches.review_region(self.tid,self.sid)["total_loaded"],page["total_loaded"])
        self.mask(self.a,0)
        self.mask(self.b,self.whole)
        self.assertEqual(self._page(order="effective_desc")["items"][0]["product_id"],self.b+"E")
        self.assertEqual(self._page(min_effective=0)["matched"],2)
        self.assertEqual(self._page(effective_status="pending")["matched"],page["total_loaded"]-2)

    def verify_fixture(self,body):
        seen=[]
        def analyze(grid,row,*args):
            seen.append(row["id"])
            return dict(status="estimated",coverage=100),grid.inside,None,dict(texture=grid.inside)
        with patch.object(self.svc,"environment",return_value={}),patch.object(ec,"analyze",side_effect=analyze):
            job=self.svc.effective.request(self.tid,self.sid,body)
            until=time.monotonic()+5
            while job["running"] and time.monotonic()<until:
                time.sleep(.02)
                job=self.svc.effective.status(self.tid,self.sid)
            self.assertFalse(job["running"])
            self.assertNotIn("error",job)
            self.assertEqual(set(job["checked"]),set(seen))
        return seen

    def test_smart_bounded_check_excludes_failures_reuses_and_scopes_selection(self):
        page=search(self.svc,self.tid,list(examples(11)))
        self.sid=page["id"]
        ids=[r["id"] for r in page["items"]]
        self.svc.searches.select(self.tid,self.sid,dict(ids=ids,selected=True))
        for key in ids[:2]:
            ec.save(self.svc.searches,self.tid,self.grid,ec.scene_id(key),dict(status="failed",reason="断流"))
        initial=self.recommend(selected=True)
        self.assertEqual(initial["plans"][0]["coverage"],0)
        self.assertEqual(initial["verification"]["batch"],9)
        self.assertEqual(initial["verification"]["retry"],2)
        body=dict(scope="smart",token=initial["token"],limit=4)
        with self.assertRaises(ValidationError):
            self.svc.effective.request(self.tid,self.sid,dict(body,limit=50))
        seen=self.verify_fixture(body)
        self.assertEqual(len(set(seen)),4)
        self.assertFalse(set(seen)&set(ids[:2]))
        after=self.recommend(selected=True)
        self.assertTrue(after["plans"][0]["satisfied"])
        self.assertEqual(after["verification"]["batch"],5)
        again=self.verify_fixture(dict(body,token=after["token"],limit=8))
        self.assertEqual(len(again),5)
        self.assertFalse(set(seen)&set(again))
        self.assertTrue(self.recommend(selected=True)["verification"]["retry_only"])
        self.svc.searches.select(self.tid,self.sid,dict(ids=ids[:1],selected=False))
        with self.assertRaises(ConflictError):
            self.svc.effective.request(self.tid,self.sid,body)

    def test_forecast_prioritizes_gap_keeps_unlocated_unknown_and_ignores_outside(self):
        import numpy as np
        from shapely.geometry import box
        candidates=list(examples(5))
        # 第 1 景已有左半幅，第 2 景重复。第 3 景补右半幅，第 4 景在区外，第 5 景无足迹。
        for i,extent in enumerate([(-.02,0),(-.02,0),(0,.02),(.03,.04)]):
            candidates[i]["pgg_search"]=box(extent[0],-.02,extent[1],.02).wkb_hex
        candidates[4].pop("pgg_search")
        page=search(self.svc,self.tid,candidates)
        self.sid=page["id"]
        ids=[r["id"] for r in page["items"]]
        left=cg.pack(self.grid.expand(self.whole) & (np.arange(self.grid.w)<self.grid.w//2))
        self.mask(ec.scene_id(ids[0]),left)
        preview=self.recommend()
        v=preview["verification"]
        self.assertEqual((v["batch"],v["unlocated"],v["outside"]),(2,1,1))
        self.assertEqual(preview["evidence"], {"known": 1, "missing_mask": 4})
        self.assertEqual(preview["records"], preview["evidence"]["known"] + preview["unknown"])
        self.assertEqual(preview["unknown"], sum(v[key] for key in
            ("count", "unlocated", "outside", "over_budget", "unscheduled")))
        self.assertLessEqual(v["retry"], v["count"])
        self.assertGreater(preview["plans"][0]["areas"]["unknown"],49)
        self.assertEqual(self.verify_fixture(dict(scope="smart",token=preview["token"],limit=4)),
                         [ids[2],ids[1]])

    def test_pair_specific_and_smart_verification_use_real_intersection(self):
        page=search(self.svc,self.tid,list(examples(6)))
        self.sid=page["id"]
        options=dict(mode="stereo",mask="texture",filters=dict(min_angle=1,min_effective=1))
        pending=self.recommend(**options)
        self.assertEqual(pending["eligible"],0)
        self.assertEqual(pending["verification"]["count"],6)
        seen=self.verify_fixture(dict(scope="smart",token=pending["token"],limit=2))
        self.assertEqual(len(seen),2)
        self.assertEqual(self.recommend(**options)["eligible"],1)
        query=dict(source="online",search_id=self.sid)
        result=self.svc.pairs.run(self.tid,query)
        body=dict(scope="pairs",token=result["selection_token"],mask="texture")
        with self.assertRaises(ValidationError):
            self.svc.effective.request(self.tid,self.sid,dict(body,index=-1))
        for ids in ([],["other-search"],[seen[0],seen[0]]):
            with self.assertRaises(ValidationError):
                self.svc.effective.request(self.tid,self.sid,dict(body,ids=ids))
        for i,item in enumerate(result["items"]):
            pair={item[side]["id"] for side in ("left","right")}
            if not pair.intersection(seen):
                self.assertEqual(set(self.verify_fixture(dict(body,index=i))),pair)
                break
        else:
            self.fail("样本应包含另一组未核验的像对")
        missing=next(r["id"] for r in page["items"] if r["id"] not in (pair|set(seen)))
        self.assertEqual(self.verify_fixture(dict(body,ids=[missing])),[missing])
        self.assertEqual(self._page()["selected_count"],0)

    def test_pair_texture_is_intersection_not_geometry_or_individual_minimum(self):
        for s,bits in ((self.a,self.half),(self.b,self.whole ^ self.half)):
            ec.save(self.svc.searches,self.tid,self.grid,s,dict(status="estimated",source="离线样例"),
                    self.whole,None,dict(texture=bits))
        item=self.svc.pairs.run(self.tid,dict(source="online",search_id=self.sid))["items"][0]
        self.assertEqual(item["effective"]["coverage"],100)
        self.assertEqual(item["effective"]["texture"],0)
        self.assertNotIn("signal",item["effective"])

    def test_mixed_pair_explained_before_masks_and_recoverable_with_other_candidates(self):
        from test_search_batches import Portal
        first,second,third=examples(3)
        shadow=dict(first,identifier="M013049982SE",url="/mds/shadowcam_published/978")
        def load(nac):
            one,two=Portal([shadow]),Portal(nac)
            with patch.object(online_search,"fetch",side_effect=lambda url:(one if "luna_shadowcam_pds" in url else two)(url)):
                return self.svc.searches.search(self.tid,dict(source="combined",use_region=True))
        pair=load([second])
        larger=load([second,third])
        chosen=[r["id"] for r in pair["items"]]
        self.svc.searches.select(self.tid,larger["id"],dict(ids=chosen,selected=True))
        for known in range(3):
            if known:
                self.mask(ec.scene_id(chosen[known-1]),self.whole)
            for page,selected in ((pair,False),(larger,True)):
                self.sid=page["id"]
                result=self.recommend(mode="stereo",mask="texture",selected=selected)
                self.assertEqual((result["records"],result["eligible_images"],result["eligible"]),(2,known,0))
                self.assertEqual(result["exclusion"],{"key":"different_sensors"})
                self.assertFalse(result.get("verification",{}).get("batch"))
        single=self.recommend(mode="single",selected=True)
        self.assertEqual(single["eligible"],2)
        self.assertNotIn("exclusion",single)
        pending=self.recommend(mode="stereo",mask="texture")
        self.assertNotIn("exclusion",pending)
        self.assertEqual(pending["verification"]["batch"],1)
        extra=next(r["id"] for r in larger["items"] if r["id"] not in chosen)
        self.mask(ec.scene_id(extra),self.whole)
        full=self.recommend(mode="stereo",mask="texture")
        self.assertEqual((full["records"],full["eligible"]),(3,1))
        self.assertNotIn("exclusion",full)
        self.assertCountEqual(self.svc.searches.selection(self.tid,self.sid)["selected_ids"],chosen)

    def test_pair_thresholds_explicit_empty_zero_and_previous_defaults(self):
        first=self.recommend(mode="stereo",target=78,explicit_filters=True)
        self.assertEqual(first["options"]["filters"],{})
        self.assertEqual(first["options"]["target"],78)
        filters=dict(min_angle=12,max_angle=35,min_coverage=0,min_overlap=42)
        second=self.recommend(mode="stereo",target=81,explicit_filters=True,filters=filters)
        self.assertEqual(second["options"]["filters"],filters)
        self.assertEqual(second["options"]["target"],81)
        self.assertEqual(self.recommend(mode="stereo")["options"]["filters"],
                         dict(min_angle=10,max_angle=60,min_overlap=20,max_ratio=3))
        with self.assertRaises(ValidationError):
            self.recommend(mode="stereo",explicit_filters=True,filters={"max_angle":181})

    def test_geometry_replay_rechecks_masks_filters_and_incomplete_cache(self):
        opts=dict(mode="stereo",filters=dict(min_effective=50,min_angle=1))
        first=self.recommend(**opts)
        self.assertFalse(first["geometry_reused"])
        self.assertEqual(first["verification"]["count"],2)
        self.mask(self.a,self.whole)
        self.mask(self.b,self.whole)
        with patch.object(pairs,"_candidates",side_effect=AssertionError("不应重复计算几何")):
            full=self.recommend(**opts)
            self.assertTrue(full["geometry_reused"])
            self.assertEqual(full["eligible"],1)
            self.mask(self.a,self.half)
            self.mask(self.b,self.whole ^ self.half)
            empty=self.recommend(**opts)
            self.assertEqual(empty["eligible"],0)
            self.assertTrue(empty["geometry_reused"])
            self.assertEqual(empty["exclusion"],dict(key="min_effective",value=0))
            self.mask(self.a,self.whole)
            self.mask(self.b,self.whole)
            self.assertNotIn("exclusion",self.recommend(**opts))
        angle=self.recommend(mode="stereo",filters=dict(min_angle=40))
        self.assertFalse(angle["geometry_reused"])
        self.assertEqual(angle["exclusion"]["key"],"min_angle")
        replay=self.recommend(mode="stereo",filters=dict(min_angle=40))
        self.assertTrue(replay["geometry_reused"])
        self.assertEqual(replay["exclusion"],angle["exclusion"])
        self.assertNotIn("exclusion",self.recommend(mode="single"))
        self.svc.smart.geometry.maximum=1
        for _ in range(2):
            self.assertFalse(self.recommend(**opts)["geometry_reused"])

    def test_forecast_skips_unaffordable_scenes_and_keeps_local(self):
        plan=self.recommend(budget=0)
        self.assertEqual(plan["verification"]["over_budget"],2)
        self.assertEqual(plan["verification"]["batch"],0)
        self.local()
        plan=self.recommend(budget=0)
        self.assertEqual(plan["verification"]["batch"],1)
        self.assertEqual(self.verify_fixture(dict(scope="smart",token=plan["token"],limit=4)),
                         [self.page["items"][0]["id"]])

    def test_quality_plan_keeps_local_alternative_and_partial_repeat_progress(self):
        self.local()
        for scene,score in ((self.a,.05),(self.b,.95)):
            ec.save(self.svc.searches,self.tid,self.grid,scene,
                    dict(status="estimated",quality=score,texture=90),self.whole)
        local,quality=self.recommend(compare="quality")["plans"]
        self.assertEqual(local["items"][0]["scene"],self.a)
        self.assertEqual(quality["items"][0]["scene"],self.b)
        self.assertEqual((local["downloads"],quality["downloads"]),(0,1))
        partial=self.recommend(repeat=3)["plans"][0]
        self.assertEqual(partial["coverage"],0)
        self.assertAlmostEqual(partial["progress_coverage"],200/3,places=5)

    def test_auto_pairs_deduplicate_full_scope_and_reuse_zero(self):
        # 50 景产生 1225 对。末景也要核验，门槛不能提前排除没有掩膜的像对。
        page=search(self.svc,self.tid,list(examples(51)))
        sid=page["id"]
        ids=[r["id"] for r in page["items"]]
        self.svc.searches.select(self.tid,sid,dict(ids=ids,selected=True))
        self.mask(self.a,0)
        self.mask(self.b,self.whole)
        query=dict(source="online",search_id=sid,selected=True)
        first=self.svc.pairs.run(self.tid,query)
        self.assertEqual((first["matched"],len(first["items"])),(1225,100))
        self.assertEqual(first["pending_counts"]["texture"],48)
        query["filters"]={"min_effective":1}
        gated=self.svc.pairs.run(self.tid,query)
        self.assertEqual((gated["matched"],gated["verification_count"]),(0,50))
        def request(result):
            return self.svc.effective.request(self.tid,sid,dict(scope="pairs",token=result["selection_token"],mask="texture"))
        with self.assertRaises(ConflictError):
            request(first)
        seen=[]
        def analyze(grid,row,*args):
            seen.append(row["id"])
            return dict(status="estimated",coverage=100),grid.inside,None,dict(texture=grid.inside)
        with patch.object(self.svc,"environment",return_value={}),patch.object(ec,"analyze",side_effect=analyze):
            job=request(gated)
            until=time.monotonic()+10
            while job["running"] and time.monotonic()<until:
                time.sleep(.02)
                job=self.svc.effective.status(self.tid,sid)
            self.assertNotIn("error",job)
            self.assertEqual((job["known"],job["cached"],len(seen)),(50,2,48))
            self.assertEqual(set(seen),set(ids[2:]))
        updated=self.svc.pairs.run(self.tid,query)
        self.assertEqual(updated["pending_counts"],dict(texture=0,signal=48,mask=0))
        self.assertEqual(updated["matched"],1176)
        self.assertEqual(self.svc.searches.page(self.tid,sid)["selected_count"],50)
        self.svc.searches.select(self.tid,sid,dict(ids=ids[:1],selected=False))
        with self.assertRaises(ConflictError):
            request(updated)

    def test_auto_pair_stop_keeps_completed_scene(self):
        import threading
        query=dict(source="online",search_id=self.sid)
        body=dict(scope="pairs",token=self.svc.pairs.run(self.tid,query)["selection_token"],mask="texture")
        started=threading.Event()
        calls=[]
        def analyze(grid,row,local,prefix,poll,local_only):
            calls.append(row["id"])
            if len(calls)==2:
                started.set()
                for _ in range(500):
                    poll()
                    time.sleep(.005)
            return dict(status="estimated",coverage=100),grid.inside,None,dict(texture=grid.inside)
        def finish():
            until=time.monotonic()+5
            while time.monotonic()<until:
                job=self.svc.effective.status(self.tid,self.sid)
                if not job["running"]:
                    self.assertNotIn("error",job)
                    return job
                time.sleep(.01)
            self.fail("核验未结束")
        with patch.object(self.svc,"environment",return_value={}),patch.object(ec,"analyze",side_effect=analyze):
            job=self.svc.effective.request(self.tid,self.sid,body)
            self.assertTrue(started.wait(5))
            self.svc.effective.request(self.tid,self.sid,{"stop":job["id"]})
            self.assertTrue(finish()["stopped"])
            self.svc.effective.request(self.tid,self.sid,body)
            self.assertEqual(finish()["cached"],1)
            self.assertEqual(calls,[calls[0],calls[1],calls[1]])
            self.assertNotEqual(calls[0],calls[1])

    def test_effective_queue_retries_only_failed(self):
        def run(scope):
            job=self.svc.effective.request(self.tid,self.sid,dict(scope=scope))
            until=time.monotonic()+10
            while job.get("running") and time.monotonic()<until:
                time.sleep(.02)
                job=self.svc.effective.status(self.tid,self.sid)
            self.assertFalse(job["running"])
            self.assertNotIn("error",job)
            return job
        ok=(dict(status="estimated",coverage=100),self.whole,None,{})
        with patch.object(self.svc,"environment",return_value={}),patch.object(ec,"analyze",side_effect=[ok,ValidationError("断开"),ok]) as fake:
            self.assertEqual(run("all")["failed"],1)
            self.svc.searches.select(self.tid,self.sid,dict(ids=[self.page["items"][0]["id"]],selected=True))
            self.assertEqual(run("retry_selected")["total"],0)
            self.assertEqual(run("retry")["known"],1)
            self.assertEqual(run("all")["cached"],2)
            self.assertEqual(fake.call_count,3)

    def test_prepare_projection_respects_existing_selection(self):
        other=self.svc.store.create_task({"name":"另一任务"})["id"]
        self.local(0,other)
        ids=[row["id"] for row in self.page["items"]]
        fn=self.svc.effective.prepare_projection
        with self.assertRaisesRegex(ValidationError,"缺少可用"):
            fn(self.tid,self.sid,{"ids":ids})
        self.assertFalse(self.svc.catalog.list(self.tid))
        data=fn(self.tid,self.sid,{"ids":ids[:1]})
        self.assertEqual(data["mode"],"geometry")
        self.assertEqual(len(data["ids"]),1)
        self.assertFalse(self.svc.catalog.list(self.tid)[0]["selected"])
        self.assertFalse(self.svc.production.list(self.tid)["items"])
        self.assertEqual(self._page()["selected_count"],0)

    def test_projection_guards_same_count_replacement_before_and_during_file_check(self):
        from planetary_workbench import selection_local as local
        other=self.svc.store.create_task({"name":"本地任务"})["id"]
        self.local(0,other)
        first,second=[i["id"] for i in self.page["items"]]
        def choose(key):
            self.svc.searches.select(self.tid,self.sid,dict(ids=[first,second],selected=False))
            self.svc.searches.select(self.tid,self.sid,dict(ids=[key],selected=True))
        choose(first)
        page=self._page()
        body=dict(ids=[],expected_selection_key=page["selection_key"],expected_area_key=page["area_key"])
        prepare=self.svc.effective.prepare_projection
        choose(second)
        with patch.object(local,"reconcile") as reconcile:
            with self.assertRaisesRegex(ConflictError,"勾选范围已变化"):
                prepare(self.tid,self.sid,body)
            reconcile.assert_not_called()
        choose(first)
        with self.assertRaisesRegex(ConflictError,"研究区已变化"):
            prepare(self.tid,self.sid,dict(body,expected_area_key="old"))
        original=local.reconcile
        def swap(*args):
            found=original(*args)
            choose(second)
            return found
        with patch.object(local,"reconcile",side_effect=swap):
            with self.assertRaisesRegex(ConflictError,"勾选范围已变化"):
                prepare(self.tid,self.sid,body)
        self.assertFalse(self.svc.catalog.list(self.tid))
        choose(first)
        self.assertEqual(len(prepare(self.tid,self.sid,body)["ids"]),1)
        self.assertFalse(self.svc.catalog.list(self.tid)[0]["selected"])

    def test_cross_task_local_sufficient_and_modified_rejected(self):
        other=self.svc.store.create_task({"name":"另一任务"})["id"]
        file=self.local(1,other)
        for scene in (self.a,self.b):
            self.mask(scene,self.whole)
        with patch.object(archive,"discover",side_effect=AssertionError):
            result=self.recommend()
            self.assertEqual(result["plans"][0]["downloads"],0)
            plan=self.apply(result)
            self.assertEqual(len(plan["input_ids"]),1)
            self.assertIsNone(plan["manifest_id"])
            self.assertTrue(self.svc.catalog.list(self.tid)[0]["selected"])
            self.assertFalse(self.svc.catalog.list(other)[0]["selected"])
            file.write_bytes(b"changed")
            with self.assertRaises(ConflictError):
                saved(self.svc,self.tid,refresh=True)

    def test_only_preview_reuses_validated_bytes_and_never_stale_or_failed_digests(self):
        from planetary_workbench import selection_local as local
        import os
        path=self.local()
        self.mask(self.a,self.whole)
        with patch.object(local,"_digest",wraps=local._digest) as digest:
            first=self.recommend()
            self.assertEqual(first["plans"][0]["downloads"],0)
            self.assertEqual(digest.call_count,1)
            self.recommend(compare="quality")
            self.assertEqual(digest.call_count,1)
            self.apply(first)
            self.assertGreater(digest.call_count,1)
            # 文件大小与修改时间相同也不得复用先前的通过结论。
            info=path.stat()
            changed=self.root/"replacement.IMG"
            changed.write_bytes(path.read_bytes()[:-1]+b"x")
            os.utime(changed,ns=(info.st_atime_ns,info.st_mtime_ns))
            changed.replace(path)
            for _ in range(2):
                before=digest.call_count
                hit=self.recommend()["plans"][0]["items"][0]["local"]
                self.assertEqual(hit["state"],"invalid")
                self.assertEqual(digest.call_count,before+1)

    def test_label_matches_but_bad_pixels_are_not_reused(self):
        self.local(damage=True)
        self.mask(self.a,self.whole)
        recommendation=self.recommend()["plans"][0]
        self.assertEqual(recommendation["downloads"],1)
        self.assertEqual(recommendation["items"][0]["local"]["state"],"invalid")

    def test_legacy_product_selection_uses_the_same_scene_ids_as_page_and_plan(self):
        from planetary_workbench.auditstate import fingerprint
        self.sid=search(self.svc,self.tid)["id"]
        _,doc,_=self.svc.searches._record(self.tid,self.sid)
        ids=[item["id"] for item in doc["items"]]
        self.assertEqual(len(ids),3)
        with self.svc.searches.connection() as db:
            db.execute("UPDATE searches SET selection=? WHERE id=?",(json.dumps(ids),self.sid))
        page=self._page()
        previous,_=self._page(_ids_only=True)
        self.assertEqual(len(previous),2)
        key=fingerprint(sorted(previous))
        self.assertEqual(page["selection_key"],key)
        for scene in previous:
            self.mask(ec.scene_id(scene),self.whole)
        result=self.recommend(selected=True,selection_key=key)
        self.assertEqual(result["selection_key"],key)
        self.assertEqual(result["records"],2)
        self.svc.searches.mark_pair_scenes(self.tid,self.sid,ids[:1],True)
        self.assertEqual(self._page()["selection_key"],key)

    def test_replacing_one_checked_scene_expires_the_proposal_even_with_same_count(self):
        page=search(self.svc,self.tid,list(examples(3)))
        self.sid=page["id"]
        a,b,c=[item["id"] for item in page["items"]]
        for scene in (a,b,c):
            self.mask(ec.scene_id(scene),self.whole)
        def mark(ids,selected):
            self.svc.searches.select(self.tid,self.sid,dict(ids=ids,selected=selected))
        mark([a,b],True)
        key=self._page()["selection_key"]
        opts=dict(mode="stereo",selected=True,target=20,explicit_filters=True)
        proposal=self.recommend(**opts,selection_key=key)
        self.assertEqual(proposal["selection_key"],key)
        self.assertEqual({i["id"] for i in proposal["plans"][0]["items"]},{a,b})
        mark([a],False)
        with patch.object(archive,"discover",side_effect=AssertionError("过期方案不得读取产品页")):
            with self.assertRaisesRegex(ConflictError,"勾选已变化"):
                self.apply(proposal)
            mark([c],True)
            self.assertEqual(self._page()["selected_count"],2)
            with self.assertRaisesRegex(ConflictError,"勾选已变化"):
                self.apply(proposal)
            with self.assertRaisesRegex(ConflictError,"勾选已变化"):
                self.recommend(**opts,selection_key=key)
        new=self.recommend(**opts,selection_key=self._page()["selection_key"])
        with patch.object(archive,"discover",side_effect=catalog):
            plan=self.apply(new)
        self.assertEqual(({i["id"] for i in plan["items"]},plan["version"]),({b,c},1))
        self.assertEqual({i["id"] for i in self._page()["items"] if i["selected"]},{b,c})

    def test_selection_changed_during_product_read_aborts_commit_including_all_scope(self):
        for scene in (self.a,self.b):
            self.mask(scene,self.whole)
        ids=[i["id"] for i in self.page["items"]]
        self.svc.searches.mark_pair_scenes(self.tid,self.sid,ids,True)
        result=self.recommend(mode="stereo",selected=False)
        def changed(row):
            self.svc.searches.mark_pair_scenes(self.tid,self.sid,ids[:1],False)
            return catalog(row)
        with patch.object(archive,"discover",side_effect=changed):
            with self.assertRaisesRegex(ConflictError,"勾选已变化"):
                self.apply(result)
        self.assertEqual([i["id"] for i in self._page()["items"] if i["selected"]],ids[1:])
        with self.svc.searches.connection() as db:
            for table in ("selection_history","download_manifests","smart_plans","download_carts","file_catalogs"):
                self.assertEqual(db.execute(f"SELECT COUNT(*) FROM {table} WHERE task_id=?",(self.tid,)).fetchone()[0],0)

    def test_apply_rolls_back_both_databases(self):
        from planetary_workbench import selection_local
        self.local()
        for scene in (self.a,self.b):
            self.mask(scene,self.whole)
        result=self.recommend(mode="stereo")
        original=selection_local.link_db

        def interrupted(*args):
            original(*args)
            raise ValidationError("模拟写入末尾的异常")

        with patch.object(archive,"discover",side_effect=catalog),patch.object(selection_local,"link_db",interrupted):
            with self.assertRaisesRegex(ValidationError,"模拟"):
                self.apply(result)
        with self.svc.searches.connection() as db:
            for table in ("selection_history","download_manifests","smart_plans","download_carts"):
                self.assertEqual(db.execute(f"SELECT COUNT(*) FROM {table} WHERE task_id=?",(self.tid,)).fetchone()[0],0)
        self.assertFalse(self.svc.catalog.list(self.tid)[0]["selected"])
        self.assertEqual(self._page()["selected_count"],0)
        with patch.object(archive,"discover",side_effect=catalog):
            self.assertEqual(self.apply(result)["manifest_files"],1)

    def test_saving_plan_stop_before_commit_preserves_selection_and_retry(self):
        for scene in (self.a,self.b):
            self.mask(scene,self.whole)
        result=self.recommend(mode="stereo")
        status=self.svc.smart.saving_status
        def stop_at_first(*args,**kwargs):
            running=status(self.tid,self.sid)
            self.assertEqual((running["total"],running["completed"]),(2,0))
            self.assertFalse(status(self.tid,"other")["running"])
            self.assertFalse(running["committing"])
            with self.assertRaises(ConflictError):
                status(self.tid,self.sid,dict(stop="old"))
            self.assertTrue(status(self.tid,self.sid,dict(stop=result["token"]))["stopping"])
            return catalog(*args,**kwargs)
        with patch.object(archive,"discover",side_effect=stop_at_first) as discover:
            with self.assertRaisesRegex(ConflictError,"已停止保存"):
                self.apply(result)
            self.assertEqual(discover.call_count,1)
        self.assertFalse(status(self.tid,self.sid)["running"])
        self.assertEqual(self._page()["selected_count"],0)
        with patch.object(archive,"discover",side_effect=catalog):
            self.assertEqual(self.apply(result)["manifest_files"],2)

    def test_only_one_missing_image_and_preserved_pair(self):
        self.local()
        for scene in (self.a,self.b):
            self.mask(scene,self.whole)
        with patch.object(archive,"discover",side_effect=catalog) as discover:
            result=self.recommend(mode="stereo")
            self.assertEqual(result["plans"][0]["downloads"],1)
            plan=self.apply(result)
            self.assertEqual(discover.call_count,1)
        self.assertEqual(plan["manifest_files"],1)
        manifest=self.svc.downloads.get(self.tid,self.sid,plan["manifest_id"])
        self.assertEqual([v["filename"] for v in manifest["files"]],[self.b+"E.IMG"])
        self.assertEqual(manifest["execution_status"],"not_started")
        self.local(1)
        refreshed=saved(self.svc,self.tid,refresh=True)
        self.assertFalse(refreshed["pending"])
        self.assertEqual(refreshed["groups"][0]["scenes"],[self.a,self.b])
        self.assertEqual(len(refreshed["input_ids"]),2)

    def test_optional_batch_settings_roundtrip_is_passive(self):
        from planetary_workbench.smart_selection import options
        self.local()
        self.mask(self.a,self.whole)
        cfg=dict(policy="refine",size=4,rounds=6)
        with (patch.object(self.svc.effective,"request",side_effect=AssertionError("恢复时不能核验")),
              patch.object(archive,"discover",side_effect=AssertionError("恢复时不能联网"))):
            baseline=self.recommend(compare="quality")
            self.apply(baseline)
            run=self.recommend(compare="quality",batch_settings=cfg)
            self.assertEqual(run["plans"],baseline["plans"])
            self.apply(run)
            self.assertNotIn("batch_settings",saved(self.svc,self.tid,version=1)["options"])
            reopened=saved(self.svc,self.tid)["options"]
            self.assertEqual(reopened["batch_settings"],cfg)
            proposal=self.recommend(**reopened)
            self.assertEqual(proposal["options"],reopened)
            payload=dict(token=proposal["token"],strategy="local")
            with self.assertRaises(ValidationError):
                self.svc.smart.apply(self.tid,self.sid,dict(payload,batch_settings=dict(cfg,policy="quick")))
            adjusted=dict(cfg,size=8,rounds=1)
            self.svc.smart.apply(self.tid,self.sid,dict(payload,batch_settings=adjusted))
            self.assertEqual(saved(self.svc,self.tid)["options"]["batch_settings"],adjusted)
        quick=dict(policy="quick",size=12,rounds=1)
        self.assertEqual(options(dict(batch_settings=quick))["batch_settings"],quick)
        for value in (None,[],{},dict(cfg,start=True),dict(cfg,policy="auto"),dict(cfg,size=40),
                      dict(cfg,size=4.0),dict(cfg,rounds=True),dict(cfg,rounds="3")):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                options(dict(batch_settings=value))

    def test_history_roundtrip_and_renamed_camera(self):
        from planetary_workbench.selection_apply import history
        image=nac(self.root/"renamed.IMG",product=self.a+"E")
        self.svc.catalog.import_path(self.tid,str(image))
        self.mask(self.a,self.half)
        self.mask(self.b,self.whole^self.half)
        a=self.apply(self.recommend(target=45))
        self.assertEqual(a["version"],1)
        self.assertEqual(a["pending"],[])
        self.assertEqual(a["items"][0]["local"]["path"],str(image))
        with patch.object(archive,"discover",side_effect=catalog):
            b=self.apply(self.recommend(target=88))
        self.assertEqual(b["version"],2)
        self.assertEqual([v["version"] for v in history(self.svc,self.tid)],[2,1])
        old=saved(self.svc,self.tid,version=1)
        self.assertEqual(old["snapshot"],a["snapshot"])
        self.assertTrue(old["historical"])
        self.assertEqual(saved(self.svc,self.tid)["options"]["target"],88)
        with self.assertRaises(ValidationError):
            saved(self.svc,self.tid,version=1,refresh=True)

    def test_bridge_index_is_shared_only_within_this_proposal(self):
        from planetary_workbench import selection_bridges as bridges
        self.mask(self.a,self.half)
        self.mask(self.b,self.whole^self.half)
        with patch.object(bridges,"propose",wraps=bridges.propose) as engine:
            first,second=self.recommend()["plans"]
            self.assertEqual(first["images"],2)
            self.assertEqual(first["bridges"],second["bridges"])
            self.assertEqual(engine.call_count,1)
            self.recommend(rim_m=100)
            self.assertEqual(engine.call_count,2)

    def test_anchors_not_pre_filtered_or_charged_twice(self):
        from planetary_workbench.smart_selection import _allowed
        row={"product_id":self.a,"region_relation":{"status":"disjoint","coverage_percent":0}}
        self.assertTrue(_allowed(row,dict(relation="intersects",min_coverage=50)))
        self.mask(self.a,self.whole)
        self.mask(self.b,0)
        data=self.recommend(anchors=[self.b],min_effective=50)
        p=data["plans"][0]
        self.assertEqual(p["images"],1)
        self.assertEqual(p["count"],2)
        self.assertEqual(p["items"][1]["exclusive"],0)
        first=self.recommend(anchors=[self.a])
        budget=first["plans"][0]["bytes"]
        self.assertGreater(budget,0)
        second=self.recommend(anchors=[self.a],budget=budget)
        self.assertEqual(second["plans"][0]["coverage"],100)

    def test_missing_geometry_does_not_become_known_gap(self):
        raw=list(examples())
        for key in list(raw[0]):
            if "spacecraft" in key:
                del raw[0][key]
        self.sid=search(self.svc,self.tid,raw)["id"]
        for s in (self.a,self.b):
            self.mask(s,self.whole)
        result=self.recommend(mode="stereo")
        self.assertEqual(result["plans"][0]["areas"]["unknown"],100)
        self.assertEqual(result["plans"][0]["gap"]["known_gap_m2"],0)

    def test_no_silent_target_change_or_source_switch(self):
        from planetary_workbench import production_targets as tg
        self.local()
        self.mask(self.a,self.whole)
        settings=dict(tg.presets()["standard"]["values"],budget=0,coverage=70)
        tg.save(self.svc.store,self.tid,dict(version=0,settings=settings))
        plan=self.recommend(target_version=1,compare="quality")
        self.assertEqual(plan["options"]["budget"],0)
        self.assertEqual(plan["options"]["target"],70)
        tg.save(self.svc.store,self.tid,dict(version=1,settings=None))
        with self.assertRaises(ConflictError):
            self.apply(plan)
        self.assertFalse(self.svc.catalog.list(self.tid)[0]["selected"])

    def test_budget_guidance_for_already_verified_scenes(self):
        self.mask(self.a,self.whole)
        self.mask(self.b,self.whole)
        for mode in ("single","stereo"):
            blocked=self.recommend(mode=mode,budget=0)
            self.assertTrue(blocked["budget_blocked"])
            self.assertTrue(blocked["eligible"])
            self.assertEqual(blocked["plans"][0]["count"],0)
            self.assertNotIn("budget_blocked",self.recommend(mode=mode))
        self.local()
        self.assertNotIn("budget_blocked",self.recommend(budget=0))
        self.assertTrue(self.recommend(mode="stereo",budget=0)["budget_blocked"])
        self.assertNotIn("budget_blocked",self.recommend(mode="stereo",budget=0,filters={"min_angle":65,"max_angle":80}))

    def test_fillable_gap_budget_lock_and_saved_layers(self):
        self.mask(self.a, self.half)
        self.mask(self.b, self.whole ^ self.half)
        self.local()
        proposal=self.recommend(target=40)["plans"][0]
        self.assertEqual(proposal["images"],1)
        self.assertAlmostEqual(proposal["areas"]["fillable"],100-proposal["coverage"])
        self.assertEqual(proposal["areas"]["exhausted"],0)
        addition,=proposal["supplements"]
        sites=proposal["gap"]["sites"]
        self.assertTrue(sites)
        self.assertEqual(sites[0]["cells"],proposal["gap"]["largest_gap_pixels"])
        for site,info in zip(sites,addition["sites"],strict=True):
            self.assertEqual(site["fillable"],site["cells"])
            self.assertEqual(site["unknown"]+site["exhausted"],0)
            self.assertEqual(info,dict(index=site["index"],support=site["cells"],complete=site["cells"]))
        self.assertEqual(addition["key"],self.b)
        self.assertTrue(addition["within_budget"] and addition["highlight"])
        self.assertEqual(addition["new_downloads"],[self.b])
        self.assertEqual(addition["coverage"],100)
        limited=self.recommend(target=40,budget=0)
        offer,=limited["plans"][0]["supplements"]
        self.assertFalse(offer["within_budget"])
        snapshot=self.apply(limited)["snapshot"]
        self.assertEqual(snapshot["areas"]["fillable"],proposal["areas"]["fillable"])
        self.assertEqual(snapshot["gap"]["sites"],sites)
        expanded=self.recommend(target=40,locked=[self.a,self.b])["plans"][0]
        self.assertEqual(expanded["coverage"],100)
        self.assertEqual(expanded["supplements"],[])
        self.assertEqual(expanded["downloads"],1)

    def test_supplement_uses_qualified_cells_distinct_exposures_and_dedup_cost(self):
        from planetary_workbench.selection_alternatives import supplements
        grid=type("Grid",(),{"inside":15,"percent":lambda self,b:25*b.bit_count()})()
        a,b,c,d,e,f = ["M11000000"+s for s in ("1L","2L","2R","3R","1R","4R")]
        masks={a:15,b:3,c:7,d:15,e:7,f:15}
        base=Candidate((a,b),1)
        second=Candidate((a,d),1,qualified=7)
        same=Candidate((a,c),2)
        extension=Candidate((a,f),3,qualified=5)
        result=dict(chosen=[base,second],layers=[7,3],scenes=[a,b,d],reachable=7)
        added=supplements(grid,result,[base,second,same,Candidate((a,e),5),extension],masks,
                          {a,b,c},{d:4,f:8},{f},12,lambda:None)
        self.assertEqual({r["key"] for r in added},{same.key,extension.key})
        for r in added:
            self.assertEqual((r["gain"],r["coverage"],r["footprint"]),(25,75,4))
            self.assertEqual(r["new_downloads"],[])
            self.assertEqual(r["total_bytes"],12)
            self.assertTrue(r["within_budget"])
        self.assertFalse(supplements(grid, result,[Candidate((a,e),5)],masks,set(),{d:4},set(),None,lambda:None))
        # An overlapping candidate from the same exposure pair cannot count a second time.
        result.update(chosen=[base],scenes=[a,b],layers=[3,0],reachable=7)
        item,=supplements(grid,result,[same],masks,{a,b},{},set(),5,lambda:None)
        self.assertEqual((item["gain"],item["support"],item["unknown_sizes"]),(0,25,1))
        self.assertFalse(item["within_budget"])

    def test_supplement_local_window_has_its_own_candidate_before_shortlisting(self):
        from planetary_workbench.selection_alternatives import supplements
        grid=type("Grid",(),{"inside":31,"percent":lambda self,b:20*b.bit_count()})()
        masks={"a":1,"b":14,"c":16}
        base,wide,rare=(Candidate((s,),1) for s in masks)
        plan=dict(chosen=[base],layers=[1],scenes=["a"],reachable=31)
        args=grid,plan,[base,wide,rare],masks,{"a"},{"b":3,"c":4},set(),None,lambda:None
        self.assertEqual([r["key"] for r in supplements(*args)],["b"])
        rows=supplements(*args,sites=[14,16,0])
        self.assertEqual([r["key"] for r in rows],["b","c"])
        self.assertEqual([r["complete"] for r in rows[1]["sites"]],[0,1,0])
        self.assertEqual(plan["scenes"],["a"])

    def test_backup_is_optional_uses_ticket_and_downloads_only_one_scene(self):
        from planetary_workbench.selection_alternatives import with_backups
        self.sid=search(self.svc,self.tid,list(examples(4)))["id"]
        for row in self._page()["items"]:
            self.mask(ec.scene_id(row["id"]),self.whole)
        self.local(0);self.local(1)
        data=self.recommend(mode="stereo")
        choice=data["plans"][0]
        main=choice["groups"][0]
        self.assertEqual(choice["downloads"],0)
        alt=next(row for row in choice["alternatives"][0]["alternatives"] if row["shared"])
        req=dict(primary=main["key"],pair=alt["key"],below=71.25)
        def apply(backup):
            return self.svc.smart.apply(self.tid,self.sid,dict(token=data["token"],strategy="local",backups=backup))
        with patch.object(archive,"discover",side_effect=catalog) as remote:
            for bad in ([dict(req,pair="unknown")],[dict(req,primary="outside")],[dict(req,below=True)],
                        [dict(req,below=101)],[dict(req,scenes=[])],[req,req],None):
                with self.assertRaises(ValidationError):
                    apply(bad)
            import copy
            original=copy.deepcopy(choice)
            with self.assertRaises(ValidationError):
                with_backups(choice,[req],0)
            self.assertEqual(choice,original)
            draft=with_backups(choice,[req],None)
            for item in draft["items"]:
                item["roles"].append("改动")
            self.assertEqual(choice,original)
            self.assertFalse(remote.called)
            doc=apply([req])
            self.assertEqual(remote.call_count,1)
        self.assertEqual(len(doc["items"]),3)
        self.assertEqual(doc["pending"],alt["new_downloads"])
        self.assertEqual(doc["groups"],choice["groups"])
        self.assertEqual(doc["coverage"],choice["coverage"])
        self.assertEqual(doc["snapshot"]["downloads"],1)
        self.assertEqual(doc["manifest_files"],1)
        self.assertEqual(doc["backups"][0]["below"],71.25)
        self.assertEqual(len(doc["backups"][0]["shared"]),1)
        self.assertEqual(doc["backups"][0]["outages"],alt["outages"])
        self.assertEqual(sorted(o["remaining"] for o in alt["outages"]),[0,100])
        self.assertEqual(sum("备用" in i["roles"] for i in doc["items"]),2)
        self.assertTrue(all("备用" not in v["roles"] for v in choice["items"]))
        self.assertEqual(saved(self.svc,self.tid,refresh=True)["backups"],doc["backups"])

        # 在独立临时目录里走真实的下载登记流程，仅替换归档响应。
        from planetary_workbench import transfer_worker
        from test_transfers import Body
        scene=doc["pending"][0]
        index=int(scene[1:-1])-117027072
        data=nac(self.root/"source.IMG",product=scene+"E").read_bytes()
        data=data.replace(b"2010-01-01",f"2010-01-{index+1:02d}".encode())
        manager=self.svc.transfers
        with patch.object(manager,"_spawn",side_effect=lambda jid,lock:transfer_worker.execute(manager.store,jid)), \
             patch.object(archive,"request",side_effect=lambda url,**kw:Body(url,data)):
            job=manager.start(self.tid,dict(search_id=self.sid,manifest_id=doc["manifest_id"],
                                            target_directory=str(self.root/"delivery")))
        self.assertEqual(job["status"],"completed",job["error"])
        self.assertEqual(job["stereo_plan"]["pending"],[])
        linked=saved(self.svc,self.tid)
        self.assertEqual(len(linked["input_ids"]),3)
        self.assertEqual(linked["backups"],doc["backups"])
        self.assertEqual(linked["groups"],doc["groups"])
        self.assertEqual(saved(self.svc,self.tid,version=doc["version"])["pending"],[scene])
        from planetary_workbench.workflow_board import _acquisition
        def inspect_links():
            state = manager.get(self.tid,job["id"])["stereo_plan"]
            self.assertEqual(_acquisition(self.svc,self.tid)["selection"]["stereo"]["pending"],state["pending"])
            return state
        self.assertEqual(inspect_links()["linked"],3)
        absent=[]
        for item in sorted(linked["items"],key=lambda i:i["scene"]!=scene):
            path=Path(item["local"]["path"])
            path.rename(path.with_suffix(".moved"))
            absent.append(item["scene"])
            state=inspect_links()
            self.assertEqual(state["linked"],3-len(absent))
            self.assertEqual(state["backup_missing"],[scene])
            self.assertCountEqual(state["primary_missing"],absent[1:])

    def test_backup_local_must_be_rechecked_before_apply(self):
        self.sid=search(self.svc,self.tid,list(examples(4)))["id"]
        for row in self._page()["items"]:
            self.mask(ec.scene_id(row["id"]),self.whole)
        files={ec.scene_id(row["id"]):self.local(i) for i,row in enumerate(self._page()["items"])}
        data=self.recommend(mode="stereo")
        choice=data["plans"][0]
        alt=next(row for row in choice["alternatives"][0]["alternatives"] if not row["shared"])
        files[alt["scenes"][0]].write_bytes(b"damaged")
        req=dict(primary=choice["groups"][0]["key"],pair=alt["key"],below=0)
        with patch.object(archive,"discover",side_effect=AssertionError("不应启动下载")):
            with self.assertRaises(ConflictError):
                self.svc.smart.apply(self.tid,self.sid,dict(token=data["token"],strategy="local",backups=[req]))
            self.assertFalse(self.apply(data)["pending"])

    def test_replacement_from_other_pair_and_workload(self):
        self.sid=search(self.svc,self.tid,list(examples(4)))["id"]
        for row in self._page()["items"]:
            self.mask(ec.scene_id(row["id"]),self.whole)
        data=self.recommend(mode="stereo",compare="compute")
        p=data["plans"][1]
        self.assertEqual(p["strategy"],"compute")
        self.assertGreater(p["workload"]["stereo_mpx"],0)
        self.assertEqual(p["pairs"],1)
        options=p["alternatives"][0]["alternatives"]
        self.assertEqual(len(options),3)
        self.assertEqual({tuple(v["shared"]) for v in options},{(),*((s,) for s in p["groups"][0]["scenes"])})
        self.assertTrue(all(v["replace_percent"]==100 for v in options))
        old=p["groups"][0]["key"]
        new=options[0]["key"]
        data=self.recommend(mode="stereo",excluded=[old],locked=[new],compare="stability")
        self.assertEqual(data["plans"][1]["groups"][0]["key"],new)

    def test_precision_missing_assumptions_and_weak_angle(self):
        import numpy as np
        self.mask(self.a,self.whole)
        self.mask(self.b,self.whole)
        params=dict(spacing=4,rmse=5)
        bad=self.recommend(mode="precision",precision=params)
        self.assertEqual(bad["plans"][0]["areas"]["unknown"],100)
        good=self.recommend(mode="precision",precision=dict(params,pose=.1,disparity=.5))
        self.assertEqual(good["plans"][0]["coverage"],100)
        errors=expected_height_error(2*np.tan(np.radians(np.array([.82,25]))/2),1,.5,.1)
        self.assertGreater(errors[0],30)
        self.assertLess(errors[1],2)

    def test_nac_simultaneous_strips_do_not_double_count(self):
        masks={"M110000001R":0b110,"M110000001L":0b011,"M110000009R":0b010}
        candidates=[Candidate((s,),2) for s in masks]
        result=solve(candidates[:2],masks,set(masks),7,100,2)
        self.assertEqual(result["layers"],[7,0])
        self.assertEqual(result["existing"],0)
        full=solve(candidates,masks,set(masks),7,100,2)
        self.assertEqual(full["layers"][-1],2)
        self.assertAlmostEqual(full["exclusive"]["M110000009R"],100/3)
        one=solve(candidates[:2],masks,[],7)
        self.assertTrue(one["satisfied"])
        self.assertEqual(sum(v["exclusive"] for v in one["contributions"]),200/3)

    def test_exposure_pair_strips_extend_extent_but_not_multiplicity(self):
        from planetary_workbench.selection_alternatives import substitutes
        a,b,c,d,e = ["M11000000"+tail for tail in ("1L","2L","2R","3R","1R")]
        masks = {a:7,b:3,c:6,d:7,e:7}
        combos = [Candidate(pair,1) for pair in ((a,b),(a,c),(a,d),(e,b),(a,e))]
        result = solve(combos[:2], masks, set(masks), 7, 100, 2)
        self.assertEqual(result["layers"], [7,0])
        result = solve(combos, masks, set(masks), 7, 100, 2, locked=[v.key for v in combos[:3]])
        self.assertTrue(result["satisfied"])
        self.assertEqual(set(result["scenes"]), {a,b,c,d})
        self.assertEqual(result["exclusive"][a],100)
        self.assertAlmostEqual(result["exclusive"][b],100/3)
        self.assertAlmostEqual(result["exclusive"][c],100/3)
        self.assertEqual(result["exclusive"][d],100)
        self.assertIn(c,result["contributions"][1]["shared"])
        grid=type("Grid",(),{"percent":lambda self,bits:bits.bit_count()*100/3})()
        options=substitutes(grid,result,combos[:4],masks,set(masks),{},set(),None,lambda:None)
        self.assertNotIn(combos[2].key,[row["key"] for row in options])
        self.assertIn(combos[0].key,[row["key"] for row in options])
        # 只有一组曝光，左右条带组合任意多也不能增加立体次数。
        single = solve(combos[-1:],masks,set(masks),7,100,1)
        self.assertEqual(single["layers"],[0])

    def test_backup_exposure_failure_is_not_an_isolated_pair_failure(self):
        from planetary_workbench.selection_alternatives import substitutes
        # 同一曝光左右片参与两个主对，若整次观测不可用，单个备对补不回两次。
        a,b,c,d,e,f=["M11000000"+s for s in ("1L","1R","2L","3L","4L","5L")]
        masks={s:15 for s in (a,b,c,d,e,f)}
        grid=type("Grid",(),{"percent":lambda self,bits:bits.bit_count()*25})()
        combos=[Candidate(p,1) for p in ((a,c),(b,d),(e,f),(b,e),(c,a),(a,b))]
        chosen=solve(combos[:2],masks,set(masks),15,repeat=2)
        row=next(item for item in substitutes(grid,chosen,combos,masks,set(),{},set(),None,lambda:None)
                 if item["key"]==combos[0].key)
        choices={v["key"]:v for v in row["alternatives"]}
        self.assertEqual(set(choices),{combos[2].key,combos[3].key})
        independent=choices[combos[2].key]
        self.assertEqual(independent["remaining_loss"],0)
        self.assertEqual(independent["outages"],[
            dict(exposure=a[:-1],affected=2,blocked=False,loss=100,remaining=100),
            dict(exposure=c[:-1],affected=1,blocked=False,loss=100,remaining=0)])
        self.assertTrue(choices[combos[3].key]["outages"][0]["blocked"])

    def test_shared_image_not_charged_twice_and_no_false_repeat(self):
        edges=[Candidate(("a","b"),1),Candidate(("b","c"),2),Candidate(("c","b"),4)]
        masks={"a":3,"b":15,"c":12}
        result=solve(edges,masks,{"b"},15,100,1,prefer_local=True,sizes={"a":100,"c":100},budget=200)
        self.assertTrue(result["satisfied"])
        self.assertEqual(len(result["scenes"]),3)
        self.assertEqual([v["shared"] for v in result["contributions"]],[["b"],["b"]])
        self.assertEqual(result["exclusive"],{"a":50,"b":100,"c":50})
        self.assertEqual(len(result["chosen"]),2)
        two=solve(edges,masks,set(),15,100,2)
        self.assertEqual(two["layers"][-1],0)
        self.assertFalse(two["satisfied"])
        self.assertFalse(solve(edges,masks,set(),15,100,1,sizes={"a":10,"b":10,"c":10},budget=20)["satisfied"])

    def test_projection_holes_and_wrap(self):
        self.assertFalse(self.grid.expand(self.whole)[self.grid.h//2,self.grid.w//2])
        for region in ({"kind":"polar_rectangle","pole":"south","extent":[-1000,-2000,1000,2000]},
                       {"kind":"rectangle","bounds":{"west":179.9,"east":-179.9,"south":1,"north":1.1}}):
            grid=cg.Grid(validate_region(region))
            self.assertEqual(grid.percent(grid.inside),100)
            self.assertLess(grid.scale,30)

    @unittest.skipUnless(PREFIX,"需要 GDAL 科研环境")
    def test_asp_orthos_need_consistent_headers_and_are_not_camera_or_production_inputs(self):
        from planetary_workbench.production_grid import make_grid
        from test_production_rasters import BUILD
        grid=make_grid(self.svc.store.get_task(self.tid)["region"],30)
        source="""tags=dict(INPUT_IMAGE_FILE='/archived/M117027072RE.cub', CAMERA_MODEL_TYPE='csm',
              CAMERA_FILE='/moved/M117027072RE.json', DEM_FILE='terrain.tif')
    if name=='right': tags['CAMERA_FILE']='other/M117027073RE.json'
    if name=='wrong': del tags['DEM_FILE']
    if name=='elevation': tags['WORKBENCH_PRODUCT']='dem'
    if name=='empty': tags={}
    ds.SetMetadata(tags)"""
        run_gdal(self.root,PREFIX,BUILD.replace("ds.SetMetadataItem('WORKBENCH_PRODUCT',tag)",source),json.dumps(grid))
        # The bare file has the exact product name. Only the renamed file has two matching embedded identities.
        (self.root/"empty.tif").rename(self.root/"M117027072RE.tif")
        for path in self.root.glob("*.tif"):
            self.svc.catalog.import_path(self.tid,str(path))
        local=ec.local_rasters(self.svc,self.tid,PREFIX)
        self.assertEqual(set(local),{self.a})
        self.assertEqual([i["name"] for i in local[self.a]],["left.tif"])
        data=ec.analyze(self.grid,self.page["items"][0],local,PREFIX,lambda:None,True)
        self.assertEqual(data[0]["product_kind"],"asp_ortho")
        self.assertIn("ASP",data[0]["source"])
        self.assertTrue(0<data[0]["coverage"]<100)
        self.assertNotIn("/archived/",json.dumps(data[0]))
        ec.save(self.svc.searches,self.tid,self.grid,self.a,*data)
        for mode in ("single","stereo"):
            with self.subTest(mode=mode):
                result=self.recommend(mode=mode,mask="mask",target=20)
                self.assertEqual(result["existing"],0)
                self.assertIn(self.a,result["rejected"])
        with self.assertRaisesRegex(ValidationError,"来源"):
            cg.sample(self.grid,self.root/"left.tif",self.root,PREFIX,expected=self.b)

    @unittest.skipUnless(PREFIX,"需要 GDAL 科研环境")
    def test_registered_local_mask_and_actual_preview(self):
        from planetary_workbench.production_grid import make_grid
        grid=make_grid(self.svc.store.get_task(self.tid)["region"],5)
        from test_production_rasters import BUILD
        code=BUILD.replace(",30,0",",5,0").replace(",0,-30",",0,-5").replace("ds.SetProjection", "ds.SetMetadataItem('SOURCE_PRODUCT_ID','M117027072RE');ds.SetProjection")
        run_gdal(self.root,PREFIX,code,json.dumps(grid))
        planes={}
        meta,bits,image=cg.sample(self.grid,self.root/"left.tif",self.root,PREFIX,
                                   expected=self.a,planes=planes)
        self.assertTrue(meta["native_check"])
        self.assertTrue(90<self.grid.percent(bits)<100)
        self.assertTrue(image.startswith(b"\x89PNG"))
        other=self.svc.store.create_task({"name":"另一任务的成果"})["id"]
        self.svc.catalog.import_path(other,str(self.root/"left.tif"))
        local=ec.local_rasters(self.svc,self.tid,PREFIX,{self.a})
        self.assertIn(self.a,local)
        data=ec.analyze(self.grid,self.page["items"][0],local,PREFIX,lambda:None,True)
        self.assertEqual(data[0]["product_kind"],"ortho")
        ec.save(self.svc.searches,self.tid,self.grid,self.a,*data)
        plan=self.recommend(target=50)["plans"][0]
        self.assertEqual(plan["items"][0]["local"]["level"],"ortho")
        self.assertEqual(plan["downloads"],0)
        with self.assertRaises(ValidationError):
            cg.sample(self.grid,self.root/"left.tif",self.root,PREFIX,expected=self.b)
