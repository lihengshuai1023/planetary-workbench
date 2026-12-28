"""离线模拟 SER，目录数据只写临时目录。"""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from planetary_workbench import footprint_labels, online_search as search, search_batches
from planetary_workbench.domain import ValidationError
from planetary_workbench.search_window import Window
from planetary_workbench.store import TaskStore
from test_polar_repair import CAP, DAY, image
from test_search_batches import Portal
from test_search_window import quad


class DirectoryTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store=TaskStore(tmp.name)
        self.task=self.store.create_task({"name":"目录"})["id"]
        self.client=search.OnlineSearch(self.store)
        self.payload=dict(use_region=False,query_bounds=CAP,directory_mode="auto")
        self.enterContext(patch.object(search,"metadata_request",side_effect=AssertionError("禁止真实网络请求")))
        self.enterContext(patch.object(footprint_labels,"lookup",side_effect=AssertionError("禁止访问标签")))

    def run_query(self,rows,limit=5000,**changes):
        with patch.object(search,"fetch",side_effect=Portal(rows,limit=limit)):
            return self.client.search(self.task,self.payload | changes)

    def test_cross_task_reuse_spherical_prefilter_and_filters(self):
        rows=[image(1,1,-83),image(2,27,55),image(3,178,-82),
              image(5,47,-80)|dict(pgg_search=None),image(6,-20,-85)|
              quad((104.995128,-87.496954),(100.894012,-87.553049),
                   (-108.404145,-87.252163),(-112.138243,-87.201602))]
        rows[0]['resolution']=1.5
        page=self.run_query(rows,limit=2)
        self.assertGreater(page["batch_count"],1)
        self.assertLess(page["directory"][0]["checked"],len(rows))
        self.client.select(self.task,page["id"],dict(ids=[page["items"][0]["id"]],selected=True))
        task=self.store.create_task({"name":"第二任务"})["id"]
        new=search.OnlineSearch(self.store)
        with patch.object(search,"fetch",side_effect=AssertionError("不应再次获取目录")):
            repeat=new.search(task,self.payload)
            self.assertEqual(repeat["batch_count"],0)
            self.assertEqual(repeat["selected_count"],0)
            self.assertGreater(repeat["footprint_audit"]["reused"],0)
            for w,e,s,n in [(126,132,-89.01,-88.92),(177,-176,-86,-80),(-180,180,-90,-80),(0,40,45,67)]:
                bounds=dict(west=w,east=e,south=s,north=n)
                query=self.payload | dict(query_bounds=bounds)
                result=new.search(task,query)
                expected={r["identifier"] for r in rows if Window(bounds).intersects(r) is not False}
                self.assertEqual({v["product_id"] for v in result["items"]},expected)
            self.assertEqual(new.search(task,self.payload|DAY|dict(max_resolution=2))["total_loaded"],1)
            self.assertEqual(new.search(task,self.payload|dict(directory_mode="offline",text="00001SE"))["total_loaded"],1)

    def test_combined_shares_directory_and_indexes_edr_only(self):
        rows=[image(1,0,-82)]
        self.run_query(rows)
        nac=Portal([image(2,12,-80,"LE"),image(2,12,-80,"LC"),image(2,11,-80,"RE")])
        with patch.object(search,"fetch",side_effect=nac):
            page=self.client.search(self.task,self.payload|dict(source="combined"))
        self.assertEqual(len(nac.queries),1)
        self.assertEqual(nac.queries[0]["luna_lroc_pds_nac_edrcdr-selectval-edr_cdr_indicator"], "EDR")
        self.assertEqual(page["source_counts"],dict(shadowcam=1,lroc_nac=2))
        self.assertEqual(page["total_loaded"],3)
        self.assertEqual(self.client.search(self.task,self.payload|dict(source="lroc_nac"))["total_loaded"],2)
        offline=self.payload|dict(source="lroc_nac",directory_mode="offline",text="M000000002LC.IMG")
        self.assertEqual(self.client.search(self.task,offline)["items"][0]["product_id"],"M000000002LE")

    def test_nac_existing_mixed_directory_skips_cdr_before_loading_blobs(self):
        from planetary_workbench.image_directory import Directory
        self.run_query([image(1,0,-82,"RE")|dict(edr_cdr_indicator="EDR")], source="lroc_nac")
        directory=Directory(self.store,"lroc_nac")
        with closing(sqlite3.connect(directory.path)) as db, db:
            db.execute("""INSERT INTO products(product,day,kind,data)
                          VALUES('M000000001RC','2024-04-05','CDR',?)""",(b"must not decompress",))
            db.execute("UPDATE stats SET n=2")
        page=self.client.search(self.task,dict(source="lroc_nac",directory_mode="offline",use_region=False,**DAY))
        self.assertEqual(page["directory"][0]["checked"],1)
        self.assertEqual([r["product_id"] for r in page["items"]],["M000000001RE"])
        self.assertEqual(directory.info()["count"],2)

    def test_nac_legacy_checkpoint_resumes_then_publishes_only_edr(self):
        from planetary_workbench import image_directory as index
        directory=index.Directory(self.store,"lroc_nac")
        old_url=index._url
        rows=[image(i,0,-82,side) for i in range(1,4) for side in ("LE","LC")]
        portal=Portal(rows,limit=2)
        def pause(url):
            if portal.queries:
                self.client.progress(self.task,self.client.progress(self.task)["request_id"])
            return portal(url)
        with patch.object(index,"_url",side_effect=lambda *args:old_url(*args,legacy=True)), \
                patch.object(search,"fetch",side_effect=pause), self.assertRaisesRegex(ValidationError,"已停止"):
            self.client.directory(self.task,dict(source="lroc_nac",action="rebuild"))
        self.assertTrue(directory.info()["pending"])
        with patch.object(search,"fetch",side_effect=portal):
            self.client.directory(self.task,dict(source="lroc_nac",action="resume"))
        self.assertEqual(directory.info()["count"],3)
        self.assertIsNone(directory.info()["pending"])
        self.assertEqual(portal.queries.count(portal.queries[0]),1)

    def test_missing_intervals_offline_and_incremental(self):
        rows=[image(1,0,-82),image(3,3,-81)|dict(start_time="2024-04-06T02:00:00Z")]
        self.run_query(rows,**DAY)
        with self.assertRaisesRegex(ValidationError,"未覆盖"):
            self.client.search(self.task,self.payload|dict(directory_mode="offline"))
        portal=Portal(rows)
        with patch.object(search,"fetch",side_effect=portal):
            result=self.client.search(self.task,self.payload|dict(start_date="2024-04-05",end_date="2024-04-06"))
        self.assertEqual(result["total_loaded"],2)
        self.assertEqual(len(portal.queries),1)
        self.assertIn("rng,2024-04-06",next(iter(portal.queries[0].values())))
        self.assertEqual(self.client.directory(self.task)[0]["ranges"],[["2024-04-05","2024-04-06"]])
        update=Portal(rows[1:]+[image(4,8,-89)])
        with patch.object(search,"fetch",side_effect=update):
            state=self.client.directory(self.task,dict(source="shadowcam",action="update"))
        self.assertEqual(state[0]["count"],2)
        self.assertEqual(self.client.search(self.task,self.payload|DAY)["items"][0]["product_id"],image(4,8,-89)["identifier"])
        self.assertEqual(self.client.page(self.task,result["id"])["total_loaded"],2)

    def test_pause_resume_and_atomic_rebuild(self):
        rows=[image(i,3,-85) for i in range(1,8)]
        self.run_query(rows[:1])
        portal=Portal(rows,limit=2)
        def interrupted(url):
            if portal.queries:
                self.client.progress(self.task,self.client.progress(self.task)["request_id"])
            return portal(url)
        with patch.object(search,"fetch",side_effect=interrupted),self.assertRaisesRegex(ValidationError,"已停止"):
            self.client.directory(self.task,dict(source="shadowcam",action="rebuild"))
        state=self.client.directory(self.task)[0]
        self.assertGreaterEqual(state["pending"]["count"],2)
        self.assertEqual(state["count"],1)
        self.assertEqual(self.client.search(self.task,self.payload|dict(directory_mode="offline"))["total_loaded"],1)
        with patch.object(search,"fetch",side_effect=portal):
            info=self.client.directory(self.task,dict(source="shadowcam",action="resume"))[0]
        self.assertEqual(portal.queries.count(portal.queries[0]),1)
        self.assertIsNone(info["pending"])
        self.assertEqual(info["count"],len(rows))
        self.assertEqual(self.client.search(self.task,self.payload)["total_loaded"],len(rows))

    def test_incomplete_never_marks_range_complete(self):
        rows=[image(i,0,-85) for i in range(3)]
        with patch.object(search,"fetch",side_effect=Portal(rows,limit=1,unavailable=True)),self.assertRaises(ValidationError):
            self.client.search(self.task,self.payload)
        self.assertFalse(self.client.directory(self.task)[0]["ranges"])
        with self.assertRaisesRegex(ValidationError,"未覆盖"):
            self.client.search(self.task,self.payload|dict(directory_mode="offline"))
        self.assertEqual(self.run_query(rows)["total_loaded"],3)

    def test_timeout_splits_complete_utc_span_then_resumes_only_missing_intervals(self):
        times = ["2001-03-01T00:00:00Z", "2021-12-31T23:59:59.999999Z",
                 "2022-01-01T00:00:00Z", "2024-02-29T12:34:56Z", "2098-01-01T00:00:00Z"]
        rows = [image(i,0,-82) | dict(start_time=t) for i,t in enumerate(times)]
        portal = Portal(rows)
        def delayed(url):
            if not portal.queries:
                portal(url)
                raise search_batches.MetadataTimeout("响应超时")
            progress = self.client.progress(self.task)
            self.assertTrue(progress["time_batches"])
            if len(portal.queries)==2:
                self.client.progress(self.task,progress["request_id"])
            return portal(url)
        with patch.object(search,"fetch",side_effect=delayed), self.assertRaisesRegex(ValidationError,"已停止"):
            self.client.search(self.task,self.payload)
        state = self.client.directory(self.task)[0]
        self.assertFalse(state["ranges"])
        self.assertGreater(state["pending"]["count"],0)
        with patch.object(search,"fetch",side_effect=portal):
            state = self.client.directory(self.task,dict(source="shadowcam",action="resume"))[0]
        self.assertEqual(state["count"],len(times))
        self.assertIsNone(state["pending"])
        self.assertEqual(state["ranges"],[["0001-01-01","9999-12-31"]])
        boundaries = [next(iter(q.values())).split(",")[1:] for q in portal.queries[1:]]
        gap = timedelta(microseconds=1)
        prev = datetime.min.replace(tzinfo=timezone.utc)
        for i,(a,b) in enumerate(boundaries):
            self.assertEqual(datetime.fromisoformat(a),prev if not i else prev+gap)
            prev = datetime.fromisoformat(b)
        self.assertEqual(prev,datetime.max.replace(tzinfo=timezone.utc))
        page = self.client.search(self.task,self.payload|dict(directory_mode="offline"))
        self.assertFalse(page["truncated"])
        self.assertEqual(page["batch_count"],0)
        self.assertEqual({r["product_id"] for r in page["items"]},{r["identifier"] for r in rows})

    def test_descending_batches_retain_equal_time_siblings_and_revisit_partial_middle(self):
        # 第 5、6 条恰好同一时刻且分属两批。批次之间只需重复边界时刻。
        rows = [image(i,0,-82) for i in reversed(range(1,18))]
        rows[5]["start_time"] = rows[4]["start_time"]
        portal = Portal(rows,limit=5)
        with patch.object(search,"fetch",side_effect=portal):
            result = self.client.search(self.task,self.payload)
        self.assertEqual({r["product_id"] for r in result["items"]},{r["identifier"] for r in rows})
        self.assertLessEqual(len(portal.queries),5)
        # 服务首批内部虽按降序，但跳过中间一条。不能把该段当成已全部取得。
        rows = [image(i,0,-82) for i in (9,8,6,5,4,3,2,1,7,10)]
        portal = Portal(rows,limit=4)
        with patch.object(search,"fetch",side_effect=portal):
            state = self.client.directory(self.task,dict(source="shadowcam",action="rebuild"))[0]
        self.assertEqual(state["count"],len(rows))
        self.assertIsNone(state["pending"])

    def test_persistent_timeout_stops_after_one_split_and_allows_shorter_dates(self):
        with patch.object(search,"metadata_request",side_effect=URLError(TimeoutError())) as request:
            with self.assertRaisesRegex(ValidationError,"响应超时"):
                self.client.search(self.task,self.payload)
            self.assertEqual(request.call_count,2)
        self.assertFalse(self.client.directory(self.task)[0]["ranges"])
        self.assertEqual(self.run_query([image(1,0,-83)],**DAY)["total_loaded"],1)
        self.assertEqual(self.client.directory(self.task)[0]["ranges"],[list(DAY.values())])

    def test_short_period_and_rate_limit_do_not_split(self):
        for criteria,exc,msg in ((DAY,TimeoutError(),"超时"), ({},HTTPError("test",429,"",{},None),"过于频繁")):
            with self.subTest(msg=msg),patch.object(search,"metadata_request",side_effect=exc) as request:
                with self.assertRaisesRegex(ValidationError,msg):
                    self.client.search(self.task,self.payload|criteria)
                self.assertEqual(request.call_count,1)
        self.assertFalse(self.client.directory(self.task)[0]["ranges"])

    def test_timeout_with_unreliable_time_filter_does_not_publish_partial_catalog(self):
        portal = Portal([image(1,0,-82)],ignore_time=True)
        def delayed(url):
            response = portal(url)
            if len(portal.queries)==1:
                raise search_batches.MetadataTimeout("响应超时")
            return response
        with patch.object(search,"fetch",side_effect=delayed), self.assertRaisesRegex(ValidationError,"数量|时间"):
            self.client.search(self.task,self.payload)
        self.assertFalse(self.client.directory(self.task)[0]["ranges"])

    def test_official_outline_cache_is_rechecked_for_new_window(self):
        from test_footprint_audit import row,STRIP
        from planetary_workbench.search_spatial import raw_outline
        xml=dict(geometry=raw_outline(STRIP),version="6.0",url="https://example.invalid/outline.xml")
        with patch.object(footprint_labels,"lookup",return_value=xml) as lookup:
            first=self.run_query([row(1)])
            lookup.assert_called_once()
        self.assertEqual(first["total_loaded"],1)
        other=CAP|dict(west=20,east=50)
        page=self.client.search(self.task,self.payload|dict(query_bounds=other,directory_mode="offline"))
        self.assertEqual(page["total_loaded"],0)
        self.assertEqual(page["footprint_audit"]["outside"],1)
        self.assertEqual(page["footprint_audit"]["reused"],1)

    def test_offline_reuses_only_public_location_hints_without_promoting_or_blocking_refresh(self):
        from test_footprint_audit import row,BOUNDS,STRIP
        from planetary_workbench.search_spatial import raw_outline
        rows=[row(1),row(2)]
        xml=dict(bounds=BOUNDS,version="6.0",url="https://example.invalid/map.xml")
        ambiguous=footprint_labels.MultipleTargets("标签同时列出月球和地球")
        day="2023-02-25"
        with patch.object(footprint_labels,"lookup",side_effect=[xml,ambiguous]):
            first=self.run_query(rows,start_date=day,end_date=day)
        cached=self.client.search(self.task,self.payload|dict(directory_mode="offline",start_date=day,end_date=day))
        for page in (first,cached):
            audit=page["footprint_audit"]
            self.assertEqual([audit[k] for k in ("remaining","bounds_only","multiple_targets","errors","reused")],
                             [2,1,1,0,0])
            self.assertTrue(all(not r["footprint"] for r in page["items"]))
            self.assertEqual(page["items"][0]["footprint_audit"]["bounds"],BOUNDS)
            self.assertIn("月球和地球",page["items"][1]["footprint_audit"]["reason"])
        new=dict(geometry=raw_outline(STRIP),version="6.1",url="https://example.invalid/outline.xml")
        with patch.object(footprint_labels,"lookup",return_value=new) as lookup:
            # 扩大到两天。旧提示不会掩盖本次联网查到的轮廓。
            verified=self.run_query(rows,start_date=day,end_date="2023-02-26")
            self.assertEqual(lookup.call_count,2)
        self.assertEqual(verified["footprint_audit"]["recovered"],2)
        self.assertEqual(self.client.page(self.task,cached["id"])["footprint_audit"]["remaining"],2)

    def test_full_catalog_fill_uses_only_missing_periods(self):
        rows=[image(1,0,-82),image(2,5,-83)|dict(start_time="2024-06-01T01:00:00Z")]
        self.run_query(rows,**DAY)
        portal=Portal(rows)
        with patch.object(search,"fetch",side_effect=portal):
            state=self.client.directory(self.task,dict(source="shadowcam",action="fill"))[0]
        self.assertEqual(len(portal.queries),2)
        self.assertEqual(state["ranges"],[["0001-01-01","9999-12-31"]])
        self.assertEqual(self.client.search(self.task,self.payload)["total_loaded"],2)
