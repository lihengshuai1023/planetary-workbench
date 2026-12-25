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

    def test_label_matches_but_bad_pixels_are_not_reused(self):
        self.local(damage=True)
        self.mask(self.a,self.whole)
        recommendation=self.recommend()["plans"][0]
        self.assertEqual(recommendation["downloads"],1)
        self.assertEqual(recommendation["items"][0]["local"]["state"],"invalid")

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
